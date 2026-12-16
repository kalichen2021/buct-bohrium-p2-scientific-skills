#!/usr/bin/env python3
"""Stage 1 (import) and stage 2 (schema/cleaning)."""
from __future__ import annotations

import json
import re
import shutil
import sqlite3
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd

from common import (PipelineError, RULE_VERSION, append_jsonl, read_json, require_columns,
                    safe_name, stable_quantile, write_json)

RESERVED = {"__source_row", "__source_locator", "__source_rowid__", "__duplicate_flag"}


def log(stage_dir: Path, event: str, **details: Any) -> None:
    append_jsonl(stage_dir / "log.jsonl", {"event": event, **details})


def _read_csv(path: Path, encodings: list[str], stage_dir: Path) -> tuple[pd.DataFrame, str, list[dict[str, str]]]:
    attempts: list[dict[str, str]] = []
    for encoding in encodings:
        try:
            frame = pd.read_csv(path, encoding=encoding, dtype=object, keep_default_na=False)
            return frame, encoding, attempts
        except UnicodeDecodeError as exc:
            attempts.append({"encoding": encoding, "error": str(exc)})
        except pd.errors.EmptyDataError as exc:
            raise PipelineError("EMPTY_TABLE", f"CSV has no header or rows: {path}", stage="import") from exc
        except pd.errors.ParserError as exc:
            raise PipelineError("CSV_PARSE_ERROR", f"Cannot parse CSV {path}: {exc}", stage="import") from exc
        except PermissionError as exc:
            raise PipelineError("PERMISSION_DENIED", f"Cannot read CSV {path}: {exc}",
                                stage="import", recoverable=False) from exc
    raise PipelineError("ENCODING_ERROR", f"No declared encoding could decode {path}",
                        stage="import", details=attempts)


def _read_json_records(path: Path) -> pd.DataFrame:
    try:
        with path.open("r", encoding="utf-8") as handle:
            value = json.load(handle, parse_float=Decimal)
    except UnicodeDecodeError as exc:
        raise PipelineError("ENCODING_ERROR", f"JSON is not UTF-8: {path}", stage="import") from exc
    except json.JSONDecodeError as exc:
        raise PipelineError("INVALID_JSON", f"Invalid JSON {path}: {exc}", stage="import") from exc
    if isinstance(value, dict):
        for key in ("data", "records", "rows"):
            if key in value:
                value = value[key]
                break
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise PipelineError("JSON_SCHEMA_ERROR", "JSON input must be records, or an object with data/records/rows list",
                            stage="import")
    return pd.DataFrame(value, dtype=object)


def _validate_query(query: str) -> None:
    stripped = query.strip()
    if not re.match(r"^(select|with)\b", stripped, flags=re.I):
        raise PipelineError("UNSAFE_QUERY", "Only SELECT/WITH read queries are allowed", stage="import")
    if ";" in stripped.rstrip(";") or re.search(
            r"\b(insert|update|delete|drop|alter|attach|detach|pragma|vacuum|replace|create)\b", stripped, re.I):
        raise PipelineError("UNSAFE_QUERY", "Multiple statements or write/PRAGMA tokens are not allowed", stage="import")


def _read_sqlite(path: Path, source: dict[str, Any], stage_dir: Path) -> tuple[pd.DataFrame, str, str | None]:
    query = source.get("query")
    table = source.get("table")
    locator = "query"
    try:
        uri = path.resolve().as_uri() + "?mode=ro"
        connection = sqlite3.connect(uri, uri=True)
        connection.execute("PRAGMA query_only=ON")
        try:
            if not query:
                tables = [row[0] for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name")]
                if not table:
                    if len(tables) != 1:
                        raise PipelineError("TABLE_AMBIGUOUS", "SQLite source needs an explicit table",
                                            stage="import", details={"tables": tables})
                    table = tables[0]
                if table not in tables:
                    raise PipelineError("TABLE_NOT_FOUND", f"SQLite table/view not found: {table}",
                                        stage="import", details={"tables": tables})
                quoted = str(table).replace('"', '""')
                query = f'SELECT rowid AS __source_rowid__, * FROM "{quoted}"'
                try:
                    cursor = connection.execute(query)
                    frame = pd.DataFrame(cursor.fetchall(), columns=[d[0] for d in cursor.description], dtype=object)
                except sqlite3.OperationalError as exc:
                    if "rowid" not in str(exc).lower():
                        raise
                    query = f'SELECT * FROM "{quoted}"'
                    cursor = connection.execute(query)
                    frame = pd.DataFrame(cursor.fetchall(), columns=[d[0] for d in cursor.description], dtype=object)
                locator = f"table={table}"
            else:
                _validate_query(query)
                cursor = connection.execute(query)
                frame = pd.DataFrame(cursor.fetchall(), columns=[d[0] for d in cursor.description], dtype=object)
            return frame, query, locator
        finally:
            connection.close()
    except PipelineError:
        raise
    except (sqlite3.Error, OSError, PermissionError) as exc:
        raise PipelineError("DATABASE_FAILURE", f"Read-only SQLite import failed: {exc}",
                            stage="import", details={"database": str(path), "table": table, "query": query}) from exc


def _non_finite_class(value: Any) -> str | None:
    """Classify numeric and textual NaN/±Infinity before CSV serialization."""
    if isinstance(value, Decimal):
        if value.is_nan():
            return "nan"
        if value.is_infinite():
            return "positive_infinity" if value > 0 else "negative_infinity"
        return None
    if isinstance(value, (float, np.floating)):
        number = float(value)
        if np.isnan(number):
            return "nan"
        if np.isposinf(number):
            return "positive_infinity"
        if np.isneginf(number):
            return "negative_infinity"
        return None
    if isinstance(value, str):
        token = value.strip().lower()
        return {
            "nan": "nan", "+nan": "nan", "-nan": "nan",
            "inf": "positive_infinity", "+inf": "positive_infinity",
            "infinity": "positive_infinity", "+infinity": "positive_infinity",
            "-inf": "negative_infinity", "-infinity": "negative_infinity",
        }.get(token)
    return None


def _audit_non_finite(frame: pd.DataFrame) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for column in frame.columns:
        if str(column).startswith("__"):
            continue
        for idx, value in frame[column].items():
            classification = _non_finite_class(value)
            if classification is None:
                continue
            source_row = int(frame.at[idx, "__source_row"])
            records.append({
                "source_row": source_row,
                "source_locator": str(frame.at[idx, "__source_locator"]),
                "column": str(column), "raw_value": str(value),
                "normalized_value": {"nan": "NaN", "positive_infinity": "Infinity",
                                     "negative_infinity": "-Infinity"}[classification],
                "classification": classification,
                "python_type": type(value).__name__,
            })
    return records


def import_stage(plan: dict[str, Any], stage_dir: Path) -> dict[str, Any]:
    source = plan["source"]
    path = Path(source["path"])
    if not path.exists():
        raise PipelineError("SOURCE_NOT_FOUND", f"Source does not exist: {path}", stage="import")
    snapshot = stage_dir / ("source_snapshot" + path.suffix.lower())
    try:
        shutil.copy2(path, snapshot)
    except PermissionError as exc:
        raise PipelineError("PERMISSION_DENIED", f"Cannot snapshot source: {exc}",
                            stage="import", recoverable=False) from exc
    encoding = None
    encoding_attempts: list[dict[str, str]] = []
    query = None
    locator = path.name
    if source["type"] == "csv":
        frame, encoding, encoding_attempts = _read_csv(path, source.get("encodings") or ["utf-8-sig"], stage_dir)
    elif source["type"] == "json":
        frame = _read_json_records(path)
    else:
        frame, query, locator = _read_sqlite(path, source, stage_dir)
        (stage_dir / "query.sql").write_text(query + "\n", encoding="utf-8")
    if frame.shape[0] == 0:
        raise PipelineError("EMPTY_TABLE", "Imported relation has zero rows", stage="import",
                            details={"columns": list(frame.columns)})
    if frame.shape[1] == 0:
        raise PipelineError("EMPTY_SCHEMA", "Imported relation has zero columns", stage="import")
    forbidden = RESERVED - {"__source_rowid__"}  # rowid is added internally by the read-only SQLite query
    if forbidden.intersection(map(str, frame.columns)):
        raise PipelineError("RESERVED_COLUMN", f"Input uses reserved columns: {sorted(forbidden.intersection(frame.columns))}",
                            stage="import")
    frame = frame.copy()
    frame.insert(0, "__source_row", np.arange(1, len(frame) + 1))
    if "__source_rowid__" in frame.columns:
        frame["__source_locator"] = [f"{locator};rowid={v}" for v in frame["__source_rowid__"]]
    else:
        frame["__source_locator"] = [f"{locator};result_row={v}" for v in frame["__source_row"]]
    non_finite_records = _audit_non_finite(frame)
    non_finite_policy = plan["cleaning"].get("non_finite_policy", "error")
    write_json(stage_dir / "non_finite_audit.json", {
        "policy": non_finite_policy, "count": len(non_finite_records),
        "classifications": {name: sum(r["classification"] == name for r in non_finite_records)
                            for name in ("nan", "positive_infinity", "negative_infinity")},
        "cells": non_finite_records,
        "timing": "audited at import before CSV serialization, cleaning, statistics or plotting",
    })
    raw_path = stage_dir / "imported_raw.csv"
    frame.to_csv(raw_path, index=False, na_rep="")
    schema = {
        "source": {"type": source["type"], "path": str(path), "encoding": encoding,
                   "query": query, "locator": locator},
        "rows": len(frame), "fields": [{"name": str(col), "pandas_dtype": str(frame[col].dtype)} for col in frame.columns],
        "encoding_attempts": encoding_attempts,
        "non_finite_audit": {"path": "non_finite_audit.json", "count": len(non_finite_records),
                             "policy": non_finite_policy},
    }
    write_json(stage_dir / "import_schema.json", schema)
    warnings = ([f"Import audited {len(non_finite_records)} non-finite cells; clean policy={non_finite_policy}"]
                if non_finite_records else [])
    log(stage_dir, "imported", rows=len(frame), columns=len(frame.columns), encoding=encoding, query=query,
        non_finite_cells=len(non_finite_records))
    return {
        "row_count": len(frame), "field_count": len(frame.columns),
        "field_changes": {"added": ["__source_row", "__source_locator"], "removed": [], "renamed": {}},
        "sources": [schema["source"]], "warnings": warnings,
        "details": {"encoding": encoding, "encoding_attempts": encoding_attempts,
                    "snapshot": str(snapshot), "query": query,
                    "non_finite_cells": len(non_finite_records), "non_finite_policy": non_finite_policy},
    }


def _is_missing(series: pd.Series, tokens: set[str]) -> pd.Series:
    return series.isna() | series.map(lambda value: isinstance(value, str) and value.strip().lower() in tokens)


def _cell_change(changes: list[dict[str, Any]], row: Any, column: str, before: Any,
                 after: Any, reason: str) -> None:
    changes.append({"source_row": int(row), "column": column, "before": before,
                    "after": after, "reason": reason})


def _decimal_cell(value: Any) -> Decimal:
    """Parse a source cell once, without pandas' intermediate float/uint cast."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (int, np.integer)) and not isinstance(value, (bool, np.bool_)):
        return Decimal(int(value))
    if isinstance(value, (float, np.floating)):
        return Decimal(str(float(value)))
    return Decimal(str(value).strip())


def _decimal_numbers(series: pd.Series) -> tuple[dict[Any, Decimal], list[Any]]:
    values: dict[Any, Decimal] = {}
    bad: list[Any] = []
    for idx, raw in series.items():
        if pd.isna(raw):
            continue
        try:
            values[idx] = _decimal_cell(raw)
        except (InvalidOperation, ValueError, TypeError):
            bad.append(idx)
    return values, bad


def _numeric_examples(frame: pd.DataFrame, column: str, indices: list[Any]) -> list[dict[str, Any]]:
    return [{"source_row": int(frame.at[idx, "__source_row"]),
             "source_locator": str(frame.at[idx, "__source_locator"]),
             "column": column, "value": str(frame.at[idx, column])}
            for idx in indices[:20]]


def clean_stage(plan: dict[str, Any], import_dir: Path, stage_dir: Path) -> dict[str, Any]:
    imported = pd.read_csv(import_dir / "imported_raw.csv", dtype=object, keep_default_na=False)
    original = imported.copy(deep=True)
    fields_plan = plan.get("fields") or {}
    if not isinstance(fields_plan, dict):
        raise PipelineError("INVALID_PLAN", "fields must be an object keyed by canonical name", stage="clean")
    rename: dict[str, str] = {}
    for canonical, spec in fields_plan.items():
        spec = spec if isinstance(spec, dict) else {"source": str(spec)}
        source_name = spec.get("source", canonical)
        require_columns(imported.columns, [source_name], "clean")
        if canonical in imported.columns and source_name != canonical:
            raise PipelineError("FIELD_COLLISION", f"Cannot map {source_name} to existing {canonical}", stage="clean")
        rename[source_name] = canonical
    if len(set(rename.values())) != len(rename.values()):
        raise PipelineError("FIELD_COLLISION", "Multiple source fields map to one canonical field", stage="clean")
    frame = imported.rename(columns=rename)
    source_to_canonical = {str(k): str(v) for k, v in rename.items()}
    specs_by_canonical: dict[str, dict[str, Any]] = {}
    for canonical, spec in fields_plan.items():
        specs_by_canonical[canonical] = spec if isinstance(spec, dict) else {"source": str(spec)}
    data_columns = [c for c in frame.columns if c not in {"__source_row", "__source_locator", "__source_rowid__"}]
    tokens = {str(token).strip().lower() for token in plan["cleaning"]["missing_tokens"]}
    cell_changes: list[dict[str, Any]] = []
    mappings: list[dict[str, Any]] = []
    warnings: list[str] = []
    non_finite_doc = read_json(import_dir / "non_finite_audit.json")
    non_finite_policy = plan["cleaning"].get("non_finite_policy", "error")
    non_finite_records = []
    for original_record in non_finite_doc.get("cells", []):
        record = dict(original_record)
        record["canonical_column"] = rename.get(record["column"], record["column"])
        non_finite_records.append(record)
    if non_finite_records and non_finite_policy == "error":
        raise PipelineError(
            "NON_FINITE", f"Input contains {len(non_finite_records)} NaN/Infinity cells; policy=error",
            stage="clean", details={"policy": non_finite_policy, "count": len(non_finite_records),
                                    "cells": non_finite_records,
                                    "available_results": "import snapshot, raw table and cell-level audit retained; no statistics issued"})
    if non_finite_policy == "to_missing":
        for record in non_finite_records:
            matches = frame.index[frame["__source_row"].astype(int) == int(record["source_row"])]
            column = record["canonical_column"]
            if len(matches) != 1 or column not in frame.columns:
                raise PipelineError("NON_FINITE", "Non-finite audit no longer matches imported rows/columns",
                                    stage="clean", details=record)
            idx = matches[0]
            frame.at[idx, column] = np.nan
            _cell_change(cell_changes, record["source_row"], column,
                         record["normalized_value"], None, "non_finite_to_missing")
        if non_finite_records:
            warnings.append(f"{len(non_finite_records)} audited non-finite cells became missing by explicit plan")
    # Missing tokens are converted explicitly; numeric zero never matches this mask.
    for column in data_columns:
        missing = _is_missing(frame[column], tokens)
        for idx in frame.index[missing]:
            before = frame.at[idx, column]
            if not (isinstance(before, float) and np.isnan(before)):
                _cell_change(cell_changes, frame.at[idx, "__source_row"], column, before, None, "missing_token")
        frame.loc[missing, column] = np.nan
    for column in data_columns:
        spec = specs_by_canonical.get(column, {})
        requested = str(spec.get("dtype", "auto"))
        nonmissing = frame[column].dropna()
        target = requested
        if requested == "auto":
            if len(nonmissing) == 0:
                target = "string"
            else:
                _, invalid = _decimal_numbers(nonmissing)
                target = "float" if not invalid else "string"
        unit_in = spec.get("unit_in", spec.get("unit", "unspecified"))
        unit_out = spec.get("unit_out", unit_in)
        mapping = {"source": spec.get("source", column), "canonical": column,
                   "requested_dtype": requested, "resolved_dtype": target,
                   "unit_in": unit_in, "unit_out": unit_out,
                   "conversion_factor": spec.get("factor", 1), "conversion_offset": spec.get("offset", 0),
                   "on_type_error": spec.get("on_type_error", "error" if requested != "auto" else "to_missing")}
        if target in {"float", "int"}:
            decimal_values, bad_indices = _decimal_numbers(frame[column])
            if bad_indices:
                examples = _numeric_examples(frame, column, bad_indices)
                if mapping["on_type_error"] == "error":
                    raise PipelineError("TYPE_MISMATCH", f"Column {column} has non-numeric values",
                                        stage="clean", details={"column": column, "examples": examples})
                for idx in bad_indices:
                    _cell_change(cell_changes, frame.at[idx, "__source_row"], column,
                                 frame.at[idx, column], None, "invalid_numeric_to_missing")
                warnings.append(f"{column}: {len(bad_indices)} invalid numeric values became missing")
            factor = spec.get("factor", 1)
            offset = spec.get("offset", 0)
            if str(unit_in) != str(unit_out) and ("factor" not in spec and "offset" not in spec):
                raise PipelineError("UNIT_CONVERSION_MISSING",
                                    f"{column}: unit_in != unit_out requires explicit factor and/or offset", stage="clean")
            try:
                factor_decimal, offset_decimal = _decimal_cell(factor), _decimal_cell(offset)
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise PipelineError("INVALID_PLAN", f"Invalid unit conversion for {column}", stage="clean") from exc
            if factor_decimal == 0 or not factor_decimal.is_finite() or not offset_decimal.is_finite():
                raise PipelineError("DIVIDE_BY_ZERO" if factor_decimal == 0 else "INVALID_PLAN",
                                    f"Invalid unit conversion factor/offset for {column}", stage="clean")
            # Decimal arithmetic happens before the sole float64 cast. This avoids
            # pandas to_numeric's underflow/uint64 path and preserves long literals.
            converted_decimal: dict[Any, Decimal] = {}
            with localcontext() as context:
                context.prec = 80
                for idx, value in decimal_values.items():
                    converted_decimal[idx] = value * factor_decimal + offset_decimal
            if factor_decimal != 1 or offset_decimal != 0:
                for idx, value in converted_decimal.items():
                    before_value = decimal_values[idx]
                    _cell_change(cell_changes, frame.at[idx, "__source_row"], column,
                                 str(before_value), str(value), "unit_conversion")
            non_finite_after: list[Any] = []
            float_values: dict[Any, float] = {}
            for idx, value in converted_decimal.items():
                try:
                    number = float(value)
                except (OverflowError, ValueError):
                    number = float("inf") if value > 0 else float("-inf")
                if not np.isfinite(number):
                    non_finite_after.append(idx)
                else:
                    float_values[idx] = number
            if non_finite_after:
                examples = [{"source_row": int(frame.at[idx, "__source_row"]),
                             "column": column, "value": str(converted_decimal[idx]),
                             "source_locator": str(frame.at[idx, "__source_locator"])}
                            for idx in non_finite_after[:20]]
                if non_finite_policy == "error":
                    raise PipelineError("NON_FINITE", f"Column {column} contains non-finite numeric values",
                                        stage="clean", details={"policy": "error", "cells": examples})
                for idx in non_finite_after:
                    _cell_change(cell_changes, frame.at[idx, "__source_row"], column,
                                 str(converted_decimal[idx]), None, "non_finite_after_conversion_to_missing")
                warnings.append(f"{column}: {len(non_finite_after)} non-finite conversion results became missing")
            if target == "int":
                fractional = [idx for idx, value in converted_decimal.items()
                              if idx not in non_finite_after and value != value.to_integral_value()]
                if fractional:
                    raise PipelineError("TYPE_MISMATCH", f"Column {column} has fractional values but dtype=int",
                                        stage="clean", details={"examples": _numeric_examples(frame, column, fractional)})
                int64_min, int64_max = Decimal(-(2 ** 63)), Decimal(2 ** 63 - 1)
                out_of_range = [idx for idx, value in converted_decimal.items()
                                if idx not in non_finite_after and not int64_min <= value <= int64_max]
                if out_of_range:
                    raise PipelineError(
                        "INTEGER_OUT_OF_RANGE", f"Column {column} has integers outside signed Int64 range",
                        stage="clean", details={"column": column, "minimum": str(int64_min),
                        "maximum": str(int64_max), "examples": _numeric_examples(frame, column, out_of_range)})
                frame[column] = pd.array([int(converted_decimal[idx]) if idx in converted_decimal
                                          and idx not in non_finite_after else pd.NA for idx in frame.index], dtype="Int64")
            else:
                frame[column] = pd.Series([float_values.get(idx, np.nan) for idx in frame.index],
                                          index=frame.index, dtype=float)
        elif target in {"string", "category"}:
            frame[column] = frame[column].map(lambda value: value if pd.isna(value) else str(value))
        else:
            raise PipelineError("INVALID_PLAN", f"Unsupported dtype {target} for {column}", stage="clean")
        mappings.append(mapping)
    cleaning = plan["cleaning"]
    required = cleaning.get("required") or []
    require_columns(frame.columns, required, "clean")
    row_changes: list[dict[str, Any]] = []
    remove_indices: set[Any] = set()
    if cleaning["missing_policy"] == "drop_required":
        mask = frame[required].isna().any(axis=1) if required else pd.Series(False, index=frame.index)
        for idx in frame.index[mask]:
            remove_indices.add(idx)
            row_changes.append({"source_row": int(frame.at[idx, "__source_row"]), "action": "drop",
                                "reason": "required_missing", "columns": [c for c in required if pd.isna(frame.at[idx, c])]})
    elif cleaning["missing_policy"] == "median":
        for column in data_columns:
            if column not in frame.columns or not pd.api.types.is_numeric_dtype(frame[column]):
                continue
            mask = frame[column].isna()
            if not mask.any():
                continue
            observed = pd.to_numeric(frame[column], errors="coerce").dropna().to_numpy(dtype=float)
            if not len(observed):
                warnings.append(f"{column}: median imputation skipped because all values are missing")
                continue
            median = stable_quantile(observed, .5, stage="clean")
            for idx in frame.index[mask]:
                _cell_change(cell_changes, frame.at[idx, "__source_row"], column, None, median, "median_imputation")
            frame.loc[mask, column] = median
    # Exact duplicates are based on all analytical columns, never source locators.
    analytical = [c for c in frame.columns if not c.startswith("__")]
    duplicate_mask = frame.duplicated(subset=analytical, keep="first")
    first_seen: dict[tuple[Any, ...], Any] = {}
    duplicate_of: dict[Any, Any] = {}
    for idx, row in frame.iterrows():
        key = tuple(None if pd.isna(value) else str(value) for value in row[analytical])
        if key in first_seen:
            duplicate_of[idx] = frame.at[first_seen[key], "__source_row"]
        else:
            first_seen[key] = idx
    if duplicate_mask.any() and cleaning["duplicate_policy"] == "error":
        raise PipelineError("DUPLICATES_FOUND", f"{int(duplicate_mask.sum())} exact duplicates found",
                            stage="clean", details={"source_rows": [int(v) for v in frame.loc[duplicate_mask, "__source_row"]]})
    if cleaning["duplicate_policy"] == "drop_exact":
        for idx in frame.index[duplicate_mask]:
            remove_indices.add(idx)
            row_changes.append({"source_row": int(frame.at[idx, "__source_row"]), "action": "drop",
                                "reason": "exact_duplicate", "duplicate_of_source_row": int(duplicate_of[idx])})
    elif cleaning["duplicate_policy"] == "flag":
        frame["__duplicate_flag"] = duplicate_mask.astype(int)
    outlier_records: list[dict[str, Any]] = []
    multiplier = float(cleaning.get("outlier_iqr_multiplier", 1.5))
    if not np.isfinite(multiplier) or multiplier <= 0:
        raise PipelineError("INVALID_PLAN", "outlier_iqr_multiplier must be finite and > 0", stage="clean")
    for column in analytical:
        if not pd.api.types.is_numeric_dtype(frame[column]):
            continue
        values = frame[column].dropna().astype(float).to_numpy(dtype=float)
        if len(values) == 0:
            continue
        q1 = stable_quantile(values, .25, stage="clean")
        q3 = stable_quantile(values, .75, stage="clean")
        iqr = q3 - q1
        lower, upper = q1 - multiplier * iqr, q3 + multiplier * iqr
        if iqr == 0:
            # Zero IQR is defined: no values are silently removed on this rule.
            warnings.append(f"{column}: zero IQR; outlier flagging skipped")
            continue
        scaled_fences = None
        comparison = frame[column].astype(float)
        if not all(np.isfinite(value) for value in (iqr, lower, upper)):
            # Opposite-sign finite extremes can have an unrepresentable raw IQR
            # or fence. Compare on a common finite scale instead of publishing
            # infinities or silently changing the outlier rule.
            scale = float(np.max(np.abs(values)))
            scaled_values = values / scale
            scaled_q1 = stable_quantile(scaled_values, .25, stage="clean")
            scaled_q3 = stable_quantile(scaled_values, .75, stage="clean")
            scaled_iqr = scaled_q3 - scaled_q1
            scaled_lower = scaled_q1 - multiplier * scaled_iqr
            scaled_upper = scaled_q3 + multiplier * scaled_iqr
            if not all(np.isfinite(value) for value in (scaled_iqr, scaled_lower, scaled_upper)):
                raise PipelineError("OUTLIER_FENCE_NOT_FINITE", "Scaled IQR outlier fences are not representable",
                                    stage="clean", details={"column": column, "multiplier": multiplier})
            scaled_fences = (scale, scaled_lower, scaled_upper)
            comparison = comparison / scale
            lower, upper = scale * scaled_lower, scale * scaled_upper
            rule_lower, rule_upper = scaled_lower, scaled_upper
        else:
            rule_lower, rule_upper = lower, upper
        mask = frame[column].notna() & ((comparison < rule_lower) | (comparison > rule_upper))
        for idx in frame.index[mask]:
            record = {"source_row": int(frame.at[idx, "__source_row"]), "column": column,
                      "value": frame.at[idx, column],
                      "lower_fence": lower if np.isfinite(lower) else None,
                      "upper_fence": upper if np.isfinite(upper) else None,
                      "rule": f"IQR*{multiplier}"}
            if scaled_fences is not None:
                record.update({"fence_scale": scaled_fences[0], "lower_fence_scaled": scaled_fences[1],
                               "upper_fence_scaled": scaled_fences[2]})
            outlier_records.append(record)
            if cleaning["outlier_policy"] == "exclude":
                remove_indices.add(idx)
                row_changes.append({"source_row": int(frame.at[idx, "__source_row"]), "action": "drop",
                                    "reason": "iqr_outlier", "column": column})
    removed = frame.loc[sorted(remove_indices)].copy()
    if len(removed):
        reasons = pd.Series([";".join(r["reason"] for r in row_changes if r["source_row"] == int(row))
                             for row in removed["__source_row"]], index=removed.index)
        removed["__removal_reason"] = reasons
    cleaned = frame.drop(index=sorted(remove_indices)).copy()
    cleaned.to_csv(stage_dir / "cleaned_data.csv", index=False, na_rep="")
    removed.to_csv(stage_dir / "removed_rows.csv", index=False, na_rep="")
    pd.DataFrame(row_changes, columns=["source_row", "action", "reason", "columns", "duplicate_of_source_row", "column"]).to_csv(
        stage_dir / "row_changes.csv", index=False)
    pd.DataFrame(cell_changes, columns=["source_row", "column", "before", "after", "reason"]).to_csv(
        stage_dir / "cell_changes.csv", index=False)
    pd.DataFrame(outlier_records).to_csv(stage_dir / "outlier_flags.csv", index=False)
    missing_after = {c: int(cleaned[c].isna().sum()) for c in analytical if c in cleaned}
    quality = {"rules": cleaning, "field_mappings": mappings, "missing_after": missing_after,
               "non_finite": {"policy": non_finite_policy, "audited_cells": len(non_finite_records),
                              "converted_to_missing": sum(c["reason"] == "non_finite_to_missing" for c in cell_changes),
                              "audit_artifact": "non_finite_audit.json",
                              "classifications": non_finite_doc.get("classifications", {})},
               "exact_duplicates": int(duplicate_mask.sum()), "outlier_flags": len(outlier_records),
               "rows_before": len(imported), "rows_after": len(cleaned),
               "zero_values_preserved": {c: int((cleaned[c] == 0).sum()) for c in analytical
                                          if c in cleaned and pd.api.types.is_numeric_dtype(cleaned[c])}}
    write_json(stage_dir / "quality.json", quality)
    if cell_changes or row_changes or outlier_records or duplicate_mask.any():
        warnings.append("Cleaning flags/actions are recorded in quality.json and change CSV files")
    log(stage_dir, "cleaned", before=len(imported), after=len(cleaned), removed=len(removed),
        duplicates=int(duplicate_mask.sum()), outliers=len(outlier_records))
    return {"row_count": len(cleaned), "field_count": len(cleaned.columns),
            "field_changes": {"renamed": source_to_canonical, "added": ["__duplicate_flag"] if cleaning["duplicate_policy"] == "flag" else [],
                              "removed": []},
            "sources": [{"artifact": str(import_dir / "imported_raw.csv"), "locator_column": "__source_locator"}],
            "warnings": warnings,
            "details": {"rows_before": len(imported), "rows_after": len(cleaned),
                        "rows_removed": len(removed), "cell_changes": len(cell_changes),
                        "duplicates": int(duplicate_mask.sum()), "outlier_flags": len(outlier_records),
                        "non_finite_cells": len(non_finite_records), "non_finite_policy": non_finite_policy,
                        "field_mappings": mappings}}
