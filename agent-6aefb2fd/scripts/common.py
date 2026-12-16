#!/usr/bin/env python3
"""Shared, deterministic utilities for the multistep analysis pipeline."""
from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable

VERSION = "1.4.0"
RULE_VERSION = "research-tabular-rules-1.4.0"
PASS_STATUSES = {"passed", "passed_with_warnings"}
STAGES = ("import", "clean", "statistics", "visualization", "report")


class PipelineError(RuntimeError):
    """An expected, structured pipeline failure."""

    def __init__(self, code: str, message: str, *, stage: str | None = None,
                 recoverable: bool = True, details: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.stage = stage
        self.recoverable = recoverable
        self.details = details

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "stage": self.stage,
            "recoverable": self.recoverable,
            "details": self.details,
        }


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_safe(value: Any) -> Any:
    """Recursively normalize numpy containers and non-finite Python floats.

    json.dumps' default hook is not called for built-in float NaN/Infinity.
    Normalizing before encoding therefore prevents a diagnostic value from
    aborting an otherwise recoverable analysis. Tokens are explicit strings,
    never silently converted to zero; estimability is handled by the analysis.
    """
    import numpy as np
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, np.ndarray):
        return _json_safe(value.tolist())
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, Decimal):
        if value.is_nan():
            return "NaN"
        if value.is_infinite():
            return "Infinity" if value > 0 else "-Infinity"
        # Decimal is used only up to the numeric boundary. Published numeric
        # artifacts retain the pipeline's explicit float64 representation.
        return float(value)
    if isinstance(value, (float, np.floating)):
        number = float(value)
        if math.isnan(number):
            return "NaN"
        if math.isinf(number):
            return "Infinity" if number > 0 else "-Infinity"
        return number
    if isinstance(value, np.bool_):
        return bool(value)
    return value


def canonical_json(value: Any) -> str:
    return json.dumps(_json_safe(value), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False, default=json_default)


def json_default(value: Any) -> Any:
    # Imports are local to keep this small utility module dependency-light.
    import numpy as np
    import pandas as pd
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        value = float(value)
    if isinstance(value, float):
        if math.isnan(value):
            return None
        if math.isinf(value):
            return "Infinity" if value > 0 else "-Infinity"
        return value
    if isinstance(value, (np.bool_,)):
        return bool(value)
    if isinstance(value, (pd.Timestamp, datetime)):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, np.ndarray):
        return value.tolist()
    raise TypeError(f"Not JSON serializable: {type(value).__name__}")


def normalized_json(value: Any) -> Any:
    """Round-trip through canonical JSON to remove numpy values and NaN."""
    return json.loads(canonical_json(value))


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(normalized_json(value), ensure_ascii=False, indent=2,
                      sort_keys=True, allow_nan=False) + "\n"
    atomic_write_text(path, text)


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def read_json(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8") as handle:
            # Keep decimal plan literals exact until their explicit numeric
            # conversion; unit conversion must not pass through binary float twice.
            return json.load(handle, parse_float=Decimal)
    except FileNotFoundError as exc:
        raise PipelineError("MISSING_FILE", f"JSON file not found: {path}", details=str(path)) from exc
    except UnicodeError as exc:
        raise PipelineError("ENCODING_ERROR", f"JSON is not UTF-8: {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise PipelineError("INVALID_JSON", f"Invalid JSON {path}: {exc}") from exc
    except PermissionError as exc:
        raise PipelineError("PERMISSION_DENIED", f"Cannot read {path}: {exc}", recoverable=False) from exc


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
    except FileNotFoundError as exc:
        raise PipelineError("MISSING_FILE", f"Required input disappeared: {path}") from exc
    except PermissionError as exc:
        raise PipelineError("PERMISSION_DENIED", f"Cannot hash {path}: {exc}", recoverable=False) from exc
    return digest.hexdigest()


def hash_value(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def file_record(path: Path, *, role: str = "artifact") -> dict[str, Any]:
    return {
        "role": role,
        "path": str(path),
        "sha256": sha256_file(path),
        "bytes": path.stat().st_size,
    }


def safe_name(value: Any) -> str:
    text = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in str(value))
    return text.strip("_")[:100] or "unnamed"


def finite(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def stable_quantile(values: Any, probability: float, *, stage: str = "statistics") -> float:
    """NumPy ``linear`` quantile without overflow in endpoint interpolation.

    Selecting the two order statistics first preserves NumPy's convention and
    ordinary-data results. Direct interpolation is retained when the endpoint
    difference is finite (important for small increments on a large offset);
    an opposite-sign overflow falls back to a common-scale interpolation. A
    non-finite published result is an explicit stage failure, never success.
    """
    import numpy as np
    array = np.asarray(values, dtype=float).reshape(-1)
    q = float(probability)
    if not len(array):
        raise ValueError("quantile requires at least one value")
    if not math.isfinite(q) or not 0 <= q <= 1:
        raise PipelineError("INVALID_QUANTILE", "Quantile probability must be finite and in [0,1]",
                            stage=stage, details={"probability": q})
    if not np.isfinite(array).all():
        raise PipelineError("NON_FINITE", "Non-finite values reached quantile computation",
                            stage=stage, details={"probability": q})
    ordered = np.sort(array)
    position = (len(ordered) - 1) * q
    lower_index = int(math.floor(position))
    upper_index = int(math.ceil(position))
    fraction = position - lower_index
    lower = float(ordered[lower_index])
    upper = float(ordered[upper_index])
    if lower_index == upper_index or lower == upper:
        return lower
    with np.errstate(over="ignore", invalid="ignore"):
        difference = upper - lower
        interpolated = lower + fraction * difference
    if not math.isfinite(interpolated):
        scale = max(abs(lower), abs(upper))
        if scale == 0:
            return 0.0
        scaled_lower = lower / scale
        scaled_upper = upper / scale
        with np.errstate(over="ignore", invalid="ignore"):
            interpolated = scale * (scaled_lower + fraction * (scaled_upper - scaled_lower))
        if not math.isfinite(interpolated):
            interpolated = scale * ((1 - fraction) * scaled_lower + fraction * scaled_upper)
    if not math.isfinite(interpolated):
        raise PipelineError("QUANTILE_NOT_FINITE", "Stable quantile interpolation is not representable",
                            stage=stage, details={"probability": q, "lower": lower, "upper": upper})
    # The exact convex interpolation lies between its endpoints. Clamp only a
    # possible last-bit floating-point excursion, never a non-finite value.
    return float(min(upper, max(lower, interpolated)))


def format_number(value: Any, digits: int = 6) -> str:
    if value is None:
        return "NA"
    if isinstance(value, str):
        return value
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if not math.isfinite(number):
        return "NA"
    if number == 0:
        return "0"
    if abs(number) < 0.001 or abs(number) >= 1_000_000:
        return f"{number:.{digits}e}"
    return f"{number:.{digits}g}"


def stable_seed(*parts: Any) -> int:
    digest = hashlib.sha256(canonical_json(parts).encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big")


def append_jsonl(path: Path, event: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(canonical_json(event) + "\n")


def require_columns(columns: Iterable[str], required: Iterable[str], stage: str) -> None:
    missing = sorted(set(required) - set(columns))
    if missing:
        raise PipelineError("MISSING_COLUMNS", f"Required columns absent: {missing}",
                            stage=stage, details={"missing": missing, "available": sorted(columns)})
