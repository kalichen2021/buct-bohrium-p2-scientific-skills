#!/usr/bin/env python3
"""Runtime plan resolution. No dataset values or prepared answers live here."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from common import PipelineError, VERSION, read_json

DATA_SUFFIXES = {".csv", ".json", ".db", ".sqlite", ".sqlite3"}
EXCLUDED_JSON_NAMES = {"case.json", "output_contract.json", "analysis_plan.json", "result.json"}


def default_plan() -> dict[str, Any]:
    return {
        "plan_version": VERSION,
        "source": {"type": "auto", "path": None, "table": None, "query": None,
                   "encodings": ["utf-8-sig", "utf-8", "gb18030"]},
        "fields": {},
        "cleaning": {
            "missing_tokens": ["", "NA", "N/A", "null", "None", "NaN"],
            "required": [],
            "missing_policy": "retain",
            "non_finite_policy": "error",
            "duplicate_policy": "flag",
            "outlier_policy": "flag",
            "outlier_iqr_multiplier": 1.5,
        },
        "analysis": {"kind": "auto", "group": None, "outcome": None,
                     "outcomes": None, "predictors": None,
                     "alpha": 0.05, "bootstrap_resamples": 300},
    }


def merge_plan(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = merge_plan(result[key], value)
        else:
            result[key] = value
    return result


def discover_sources(materials: Path) -> list[Path]:
    if not materials.exists():
        raise PipelineError("MISSING_MATERIALS", f"Materials directory not found: {materials}",
                            stage="import", recoverable=False)
    if materials.is_file():
        return [materials] if materials.suffix.lower() in DATA_SUFFIXES else []
    found: list[Path] = []
    for path in sorted(materials.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in DATA_SUFFIXES:
            continue
        if path.name.lower() in EXCLUDED_JSON_NAMES:
            continue
        # JSON plans/results are resources, not default tabular inputs.
        if path.suffix.lower() == ".json":
            try:
                value = read_json(path)
                if isinstance(value, dict) and not any(k in value for k in ("data", "records", "rows")):
                    continue
            except PipelineError:
                # Let import report the actual malformed JSON if it is the only candidate.
                pass
        found.append(path)
    return found


def resolve_plan(materials: Path, plan_path: Path | None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    plan = default_plan()
    if plan_path:
        supplied = read_json(plan_path)
        if not isinstance(supplied, dict):
            raise PipelineError("INVALID_PLAN", "Analysis plan must be a JSON object", stage="import")
        plan = merge_plan(plan, supplied)
    candidates = discover_sources(materials)
    inventory = [{"path": str(path), "suffix": path.suffix.lower()} for path in candidates]
    source = plan["source"]
    if not source.get("path"):
        if len(candidates) != 1:
            raise PipelineError(
                "SOURCE_AMBIGUOUS" if candidates else "SOURCE_NOT_FOUND",
                ("Multiple data sources found; provide --plan with source.path/type/table/query."
                 if candidates else "No CSV/JSON/SQLite source found; provide an explicit source path."),
                stage="import", details={"candidates": inventory})
        source["path"] = candidates[0].name if candidates[0].parent == materials else str(candidates[0])
    path = Path(str(source["path"]))
    if not path.is_absolute():
        path = materials / path
    source["path"] = str(path.resolve())
    if source.get("type") == "auto":
        suffix = path.suffix.lower()
        source["type"] = {".csv": "csv", ".json": "json", ".db": "sqlite",
                          ".sqlite": "sqlite", ".sqlite3": "sqlite"}.get(suffix)
        if not source["type"]:
            raise PipelineError("UNSUPPORTED_SOURCE", f"Unsupported source suffix: {suffix}", stage="import")
    if source["type"] not in {"csv", "json", "sqlite"}:
        raise PipelineError("UNSUPPORTED_SOURCE", f"Unsupported source type: {source['type']}", stage="import")
    if plan["analysis"]["kind"] not in {"auto", "descriptive", "group", "regression"}:
        raise PipelineError("INVALID_PLAN", f"Unknown analysis kind: {plan['analysis']['kind']}", stage="statistics")
    if plan["cleaning"]["non_finite_policy"] not in {"error", "to_missing"}:
        raise PipelineError("INVALID_PLAN", "non_finite_policy must be error or to_missing", stage="clean")
    if plan["cleaning"]["duplicate_policy"] not in {"flag", "drop_exact", "error"}:
        raise PipelineError("INVALID_PLAN", "duplicate_policy must be flag, drop_exact or error", stage="clean")
    if plan["cleaning"]["missing_policy"] not in {"retain", "drop_required", "median"}:
        raise PipelineError("INVALID_PLAN", "missing_policy must be retain, drop_required or median", stage="clean")
    if plan["cleaning"]["outlier_policy"] not in {"flag", "exclude"}:
        raise PipelineError("INVALID_PLAN", "outlier_policy must be flag or exclude", stage="clean")
    return plan, inventory


def load_output_contract(case: dict[str, Any], materials: Path) -> tuple[Any, str | None]:
    contract = case.get("output_contract")
    origin = "case.json:output_contract" if contract is not None else None
    external = materials / "output_contract.json" if materials.is_dir() else None
    if external and external.exists():
        contract = read_json(external)
        origin = str(external)
    if isinstance(contract, str):
        try:
            contract = json.loads(contract)
        except json.JSONDecodeError:
            # A free-form contract is still retained verbatim.
            pass
    return contract, origin
