#!/usr/bin/env python3
"""Deterministic, audited scientific plotting from CSV/TSV/JSON/SQLite.

All scientific choices are supplied in an explicit JSON specification.  This
program does not infer p-values, silently drop outliers, or silently truncate
categories.  See assets/spec.schema.json and SKILL.md.
"""
from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import sqlite3
import sys
import traceback
import warnings
from datetime import datetime, timezone

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib import ft2font
from matplotlib.colors import to_rgb
import numpy as np
import pandas as pd
from PIL import Image
from scipy import stats

VERSION = "1.0.3"
SVG_HASH_SALT = "audited-scientific-plot-v1"
PALETTE = ["#0072B2", "#D55E00", "#009E73", "#CC79A7", "#E69F00",
           "#56B4E9", "#F0E442", "#000000", "#7F7F7F", "#332288",
           "#88CCEE", "#882255"]
MARKERS = ["o", "s", "^", "D", "v", "P", "X", "<", ">", "h", "8", "p"]
LINESTYLES = ["-", "--", "-.", ":", (0, (5, 1)), (0, (3, 1, 1, 1)),
              (0, (1, 1)), (0, (7, 2)), (0, (2, 2)), (0, (4, 2, 1, 2)),
              (0, (6, 1, 1, 1)), (0, (3, 2))]
EXIT_CODES = {
    "usage": 2, "schema": 3, "empty": 4, "categories": 5,
    "transform": 6, "export": 7, "permission": 8, "validation": 9,
    "font": 10, "data": 11, "internal": 70,
}


class PlotError(Exception):
    def __init__(self, message: str, kind: str = "data"):
        super().__init__(message)
        self.kind = kind


def fail(message: str, kind: str = "data"):
    raise PlotError(message, kind)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def json_dump(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2,
                              default=json_default) + "\n", encoding="utf-8")


def json_default(value):
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return None if not np.isfinite(value) else float(value)
    if isinstance(value, (np.bool_,)):
        return bool(value)
    if isinstance(value, (pd.Timestamp, datetime)):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"Not JSON serializable: {type(value).__name__}")


def safe_id(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        fail("Every figure needs a non-empty string id.", "schema")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", value):
        fail(f"Unsafe figure id {value!r}; use 1-80 ASCII letters, digits, ._-", "schema")
    return value


def load_spec(path: Path) -> dict:
    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        fail(f"Specification not found: {path}", "usage")
    except (UnicodeError, json.JSONDecodeError) as exc:
        fail(f"Specification must be UTF-8 JSON: {exc}", "schema")
    if not isinstance(spec, dict) or not isinstance(spec.get("figures"), list) or not spec["figures"]:
        fail("Specification must be an object with a non-empty figures array.", "schema")
    ids = [safe_id(f.get("id")) for f in spec["figures"] if isinstance(f, dict)]
    if len(ids) != len(spec["figures"]) or len(set(ids)) != len(ids):
        fail("Figure entries must be objects with unique valid ids.", "schema")
    return spec


def validate_select(query: str) -> None:
    stripped = query.strip()
    if not re.match(r"^(SELECT|WITH)\b", stripped, re.I):
        fail("SQLite input requires a read-only SELECT or WITH query.", "schema")
    # A trailing semicolon is accepted; additional statements are not.
    if ";" in stripped.rstrip(";"):
        fail("Only one SQLite statement is allowed.", "schema")
    if re.search(r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|ATTACH|DETACH|PRAGMA|VACUUM)\b",
                 re.sub(r"'([^']|'')*'", "''", stripped), re.I):
        fail("Query contains a forbidden non-read-only keyword.", "schema")


def load_data(path: Path, query: str | None, sheet: str | None = None) -> tuple[pd.DataFrame, dict]:
    if not path.exists() or not path.is_file():
        fail(f"Input data not found or not a file: {path}", "usage")
    suffix = path.suffix.lower()
    try:
        if suffix in {".sqlite", ".sqlite3", ".db"}:
            if not query:
                fail("SQLite input requires --query with an explicit SELECT.", "schema")
            validate_select(query)
            uri = path.resolve().as_uri() + "?mode=ro"
            con = sqlite3.connect(uri, uri=True)
            try:
                df = pd.read_sql_query(query, con)
                tables = [r[0] for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type IN ('table','view') ORDER BY name")]
            finally:
                con.close()
            source = {"kind": "sqlite", "query": query, "objects": tables}
        elif suffix in {".csv", ".txt"}:
            df = pd.read_csv(path)
            source = {"kind": "csv", "delimiter": ","}
        elif suffix in {".tsv", ".tab"}:
            df = pd.read_csv(path, sep="\t")
            source = {"kind": "tsv", "delimiter": "\\t"}
        elif suffix == ".json":
            df = pd.read_json(path)
            source = {"kind": "json"}
        else:
            fail(f"Unsupported input extension {suffix!r}; use CSV, TSV, JSON, SQLite, or convert explicitly.", "schema")
    except PlotError:
        raise
    except PermissionError as exc:
        fail(f"Permission denied reading input: {exc}", "permission")
    except Exception as exc:
        fail(f"Could not read input data: {type(exc).__name__}: {exc}", "data")
    if df.columns.empty or len(df.columns) == 0:
        fail("Input has no columns.", "empty")
    if df.columns.duplicated().any():
        fail("Input contains duplicate column names; rename them explicitly before plotting.", "schema")
    source.update({"path": str(path.resolve()), "sha256": sha256_file(path),
                   "bytes": path.stat().st_size, "rows": int(len(df)),
                   "columns": [str(c) for c in df.columns]})
    return df, source


def audit_cell_value(value):
    """Return a strict-JSON value without turning infinity into a number."""
    if value is None or pd.isna(value):
        return None
    if isinstance(value, (float, np.floating)) and not np.isfinite(value):
        return "inf" if value > 0 else "-inf"
    if isinstance(value, np.generic):
        return value.item()
    return value


def source_record_reference(index) -> dict:
    """Stable source-location evidence for the dataframe readers used here."""
    try:
        position = int(index)
        return {"source_row_index_0based": position,
                "source_record_number_1based": position + 1}
    except (TypeError, ValueError, OverflowError):
        return {"source_index": str(index)}


def missing_nonfinite_inventory(df: pd.DataFrame) -> tuple[list[dict], dict]:
    """Inventory every NaN and +/-inf cell before any row is silently dropped.

    Object columns are coerced only to recognize infinities; ordinary category
    strings are not misclassified as numeric missing values.
    """
    records_by_index = {}
    summary = {}
    for col in df.columns:
        series = df[col]
        missing = series.isna()
        converted = pd.to_numeric(series, errors="coerce")
        nonfinite = series.notna() & converted.notna() & ~np.isfinite(converted.astype(float))
        count = int((missing | nonfinite).sum())
        if not count:
            continue
        summary[str(col)] = {"missing_nan": int(missing.sum()),
                             "positive_infinity": int((nonfinite & (converted > 0)).sum()),
                             "negative_infinity": int((nonfinite & (converted < 0)).sum())}
        for idx in df.index[missing | nonfinite]:
            record = records_by_index.setdefault(idx, {**source_record_reference(idx), "fields": []})
            for field_mask, reason in ((missing, "missing_nan"), (nonfinite, "nonfinite_infinity")):
                if bool(field_mask.loc[idx]):
                    value = converted.loc[idx] if reason == "nonfinite_infinity" else series.loc[idx]
                    if reason == "nonfinite_infinity":
                        reason = "positive_infinity" if value > 0 else "negative_infinity"
                    record["fields"].append({"field": str(col), "reason": reason,
                                             "value": audit_cell_value(value)})
    records = [records_by_index[idx] for idx in df.index if idx in records_by_index]
    for record in records:
        record["global_action"] = "inventoried; actual figure-specific disposition is recorded under figures[].excluded_records"
    return records, summary


def apply_cleaning(df: pd.DataFrame, spec: dict) -> tuple[pd.DataFrame, dict]:
    cleaning = spec.get("cleaning", {})
    if not isinstance(cleaning, dict):
        fail("cleaning must be an object.", "schema")
    original = df.copy(deep=True)
    missing_tokens = cleaning.get("missing_tokens", [])
    if not isinstance(missing_tokens, list) or not all(isinstance(x, str) for x in missing_tokens):
        fail("cleaning.missing_tokens must be an array of strings.", "schema")
    if missing_tokens:
        df = df.copy(deep=True)
        for col in df.columns:
            mask = df[col].isin(missing_tokens)
            if mask.any():
                df[col] = df[col].mask(mask, np.nan)
    nonfinite_records, nonfinite_summary = missing_nonfinite_inventory(df)
    normalized_missing_counts = {str(c): int(df[c].isna().sum()) for c in df.columns}
    duplicate_mask = df.duplicated(keep="first")
    duplicate_all_mask = df.duplicated(keep=False)
    duplicate_action = cleaning.get("duplicates", "flag")
    if duplicate_action not in {"flag", "drop_exact", "retain"}:
        fail("cleaning.duplicates must be flag, drop_exact, or retain.", "schema")
    duplicate_keys = cleaning.get("duplicate_keys", [])
    if duplicate_keys:
        require_columns(df, duplicate_keys, "cleaning.duplicate_keys")
        key_mask = df.duplicated(duplicate_keys, keep=False)
    else:
        key_mask = pd.Series(False, index=df.index)
    dropped_duplicates = 0
    if duplicate_action == "drop_exact":
        dropped_duplicates = int(duplicate_mask.sum())
        df = df.loc[~duplicate_mask].copy()
    filters = cleaning.get("filters", [])
    if not isinstance(filters, list):
        fail("cleaning.filters must be an array.", "schema")
    filter_records = []
    for rule in filters:
        if not isinstance(rule, dict):
            fail("Each filter must be an object.", "schema")
        col, op = rule.get("column"), rule.get("op", "in")
        require_columns(df, [col], "filter")
        before = len(df)
        values = rule.get("values")
        if op in {"in", "not_in"}:
            if not isinstance(values, list):
                fail("Filter values must be an array for in/not_in.", "schema")
            mask = df[col].isin(values)
            if op == "not_in":
                mask = ~mask
        elif op in {"eq", "ne", "gt", "ge", "lt", "le"}:
            if "value" not in rule:
                fail(f"Filter {op} requires value.", "schema")
            value = rule["value"]
            mask = {"eq": df[col] == value, "ne": df[col] != value,
                    "gt": df[col] > value, "ge": df[col] >= value,
                    "lt": df[col] < value, "le": df[col] <= value}[op]
        elif op == "not_missing":
            mask = df[col].notna()
        else:
            fail(f"Unsupported filter operator {op!r}.", "schema")
        df = df.loc[mask.fillna(False)].copy()
        filter_records.append({"rule": rule, "before": before, "after": len(df),
                               "removed": before - len(df)})
    outlier_rule = cleaning.get("outliers", "flag_iqr")
    if outlier_rule not in {"flag_iqr", "none"}:
        fail("cleaning.outliers must be flag_iqr or none; exclusion must be an explicit audited filter.", "schema")
    outlier_columns = cleaning.get("outlier_columns", [])
    require_columns(df, outlier_columns, "cleaning.outlier_columns")
    outlier_records = {}
    outlier_mask_any = pd.Series(False, index=df.index)
    for col in outlier_columns:
        values = pd.to_numeric(df[col], errors="coerce")
        finite = values.notna() & np.isfinite(values.astype(float))
        valid = values.loc[finite]
        nonfinite_count = int((values.notna() & ~finite).sum())
        if outlier_rule == "flag_iqr" and len(valid) >= 4:
            q1, q3 = valid.quantile([0.25, 0.75])
            iqr = q3 - q1
            lower, upper = q1 - 1.5 * iqr, q3 + 1.5 * iqr
            mask = finite & ((values < lower) | (values > upper))
            outlier_records[col] = {"rule": "1.5*IQR", "q1": q1, "q3": q3,
                                    "lower_fence": lower, "upper_fence": upper,
                                    "count": int(mask.sum()), "action": "retained_and_flagged",
                                    "nonfinite_values_excluded_from_fence_estimation": nonfinite_count}
            outlier_mask_any |= mask.fillna(False)
        else:
            outlier_records[col] = {"rule": outlier_rule, "count": 0,
                                    "action": "not_assessed" if len(valid) < 4 else "none",
                                    "nonfinite_values_excluded_from_fence_estimation": nonfinite_count}
    record = {
        "input_rows": int(len(original)), "output_rows": int(len(df)),
        "missing_tokens_replaced": missing_tokens,
        "missing_by_column_after_token_replacement": normalized_missing_counts,
        "missing_or_nonfinite_by_column": nonfinite_summary,
        "missing_or_nonfinite_records": nonfinite_records,
        "missing_or_nonfinite_record_count": len(nonfinite_records),
        "missing_or_nonfinite_policy": "Every source record is inventoried. Required-field NaN and +/-inf rows are excluded per figure with row-level dispositions and force partial; unused fields remain unchanged in the cleaned snapshot.",
        "exact_duplicate_rows_beyond_first": int(duplicate_mask.sum()),
        "rows_in_exact_duplicate_groups": int(duplicate_all_mask.sum()),
        "rows_in_key_duplicate_groups": int(key_mask.sum()),
        "duplicate_keys": duplicate_keys, "duplicate_action": duplicate_action,
        "exact_duplicates_removed": dropped_duplicates,
        "filters": filter_records, "outliers": outlier_records,
        "note": "Missing values are handled per figure using only required fields; no silent imputation. Outliers are retained unless an explicit filter is supplied.",
    }
    df.attrs["outlier_rows"] = int(outlier_mask_any.sum())
    return df, record


def require_columns(df: pd.DataFrame, columns, context: str) -> None:
    if not isinstance(columns, (list, tuple)):
        fail(f"{context}: column reference must be a list or string column.", "schema")
    missing = [c for c in columns if not isinstance(c, str) or c not in df.columns]
    if missing:
        fail(f"{context}: missing column(s) {missing}; available columns: {list(map(str, df.columns))}", "schema")


def numeric(df: pd.DataFrame, col: str, context: str) -> pd.Series:
    require_columns(df, [col], context)
    converted = pd.to_numeric(df[col], errors="coerce")
    invalid = df[col].notna() & converted.isna()
    if invalid.any():
        examples = df.loc[invalid, col].astype(str).head(5).tolist()
        fail(f"{context}: {col!r} contains {int(invalid.sum())} non-numeric values, examples {examples}.", "data")
    nonfinite = converted.notna() & ~np.isfinite(converted.astype(float))
    if nonfinite.any():
        locations = [source_record_reference(idx) for idx in converted.index[nonfinite]]
        fail(f"{context}: {col!r} contains non-finite values outside the audited per-figure filter; records={locations}.", "data")
    return converted


def ordered_categories(series: pd.Series, order, context: str, max_categories: int) -> list:
    values = series.dropna()
    categories = list(dict.fromkeys(values.astype(str).tolist()))
    if order is not None:
        if not isinstance(order, list) or not all(isinstance(x, str) for x in order):
            fail(f"{context}: order must be an array of strings.", "schema")
        unknown = sorted(set(categories) - set(order))
        if unknown:
            fail(f"{context}: data categories absent from explicit order: {unknown}. Filter explicitly or extend order.", "categories")
        categories = [x for x in order if x in set(categories)]
    if len(categories) > max_categories:
        fail(f"{context}: {len(categories)} categories exceeds max_categories={max_categories}. "
             "Use an explicit filter/order or facet; no automatic top-N selection is performed.", "categories")
    return categories


def prepare_figure_data(df: pd.DataFrame, fig: dict) -> tuple[pd.DataFrame, dict]:
    chart = fig.get("chart")
    supported = {"point", "bar", "histogram", "box", "violin", "scatter", "line", "heatmap"}
    if chart not in supported:
        fail(f"Figure {fig['id']}: unsupported chart {chart!r}; supported={sorted(supported)}. Pie and dual-axis charts are intentionally unsupported.", "schema")
    if fig.get("secondary_y") or fig.get("dual_axis"):
        fail(f"Figure {fig['id']}: dual axes are not supported; use facets or normalized values with an explicit definition.", "schema")
    if chart in {"histogram", "box", "violin"} and fig.get("group"):
        fail(f"Figure {fig['id']}: {chart} does not accept group; use facet for readable, comparable panels.", "schema")
    max_categories = int(fig.get("max_categories", 12))
    if max_categories < 1 or max_categories > 100:
        fail("max_categories must be between 1 and 100.", "schema")
    fields = [fig.get(k) for k in ("x", "y", "group", "facet", "value") if fig.get(k)]
    if chart == "heatmap" and fig.get("mode", "correlation") == "correlation":
        fields = fig.get("columns", [])
        if not isinstance(fields, list) or len(fields) < 2:
            fail("Correlation heatmap requires at least two columns.", "schema")
    require_columns(df, fields, f"figure {fig['id']}")
    required = list(dict.fromkeys(fields))
    work = pd.DataFrame(index=df.index)
    for col in required:
        work[col] = df[col]
    missing_counts = {c: int(work[c].isna().sum()) for c in required}

    # Convert numeric fields before complete-case filtering so NaN and infinity
    # have distinct, row-level dispositions. Non-numeric text remains an error.
    numeric_fields = []
    if chart in {"point", "bar", "box", "violin"}:
        numeric_fields = [fig.get("y")]
    elif chart == "histogram":
        numeric_fields = [fig.get("x")]
    elif chart in {"scatter", "line"}:
        numeric_fields = [fig.get("y")] + ([fig.get("x")] if chart == "scatter" or fig.get("x_type") != "datetime" else [])
    elif chart == "heatmap":
        numeric_fields = fields if fig.get("mode", "correlation") == "correlation" else [fig.get("value")]
    numeric_fields = list(dict.fromkeys(c for c in numeric_fields if c))
    for col in numeric_fields:
        converted = pd.to_numeric(work[col], errors="coerce")
        invalid = work[col].notna() & converted.isna()
        if invalid.any():
            examples = work.loc[invalid, col].astype(str).head(5).tolist()
            fail(f"Figure {fig['id']}: {col!r} contains {int(invalid.sum())} non-numeric values, examples {examples}.", "data")
        work[col] = converted

    missing_masks = {c: work[c].isna() for c in required}
    nonfinite_masks = {c: work[c].notna() & ~np.isfinite(work[c].astype(float))
                       for c in numeric_fields}
    excluded_records = []
    for idx in work.index:
        fields_audit = []
        for col in required:
            if bool(missing_masks[col].loc[idx]):
                fields_audit.append({"field": str(col), "reason": "missing_nan",
                                     "value": None, "action": "excluded_from_this_figure"})
            if col in nonfinite_masks and bool(nonfinite_masks[col].loc[idx]):
                value = float(work.loc[idx, col])
                fields_audit.append({"field": str(col),
                                     "reason": "positive_infinity" if value > 0 else "negative_infinity",
                                     "value": "inf" if value > 0 else "-inf",
                                     "action": "excluded_from_this_figure"})
        if fields_audit:
            excluded_records.append({"figure_id": fig["id"], **source_record_reference(idx),
                                     "fields": fields_audit,
                                     "action": "excluded_from_this_figure",
                                     "status_effect": "partial"})
    exclude_mask = pd.Series(False, index=work.index)
    for mask in missing_masks.values():
        exclude_mask |= mask
    for mask in nonfinite_masks.values():
        exclude_mask |= mask
    work = work.loc[~exclude_mask].copy()
    meta = {"chart": chart, "required_fields": required,
            "rows_before_complete_case": int(len(df)),
            "rows_complete_case": int(len(work)),
            "rows_excluded_missing_required": int(sum(any(f["reason"] == "missing_nan" for f in r["fields"]) for r in excluded_records)),
            "rows_excluded_nonfinite_required": int(sum(any(f["reason"] in {"positive_infinity", "negative_infinity"} for f in r["fields"]) for r in excluded_records)),
            "rows_excluded_required_total": len(excluded_records),
            "missing_before_complete_case": missing_counts,
            "excluded_records": excluded_records,
            "exclusion_policy": "Complete and finite required fields only; NaN and +/-inf are distinct; no imputation; every excluded source row is listed.",
            "status": "partial" if excluded_records else "success",
            "warnings": [],
            "max_categories": max_categories, "mappings": {}, "categories": {}}
    if work.empty:
        error = PlotError(f"Figure {fig['id']}: zero samples after excluding missing/non-finite required fields {required}.", "empty")
        error.figure_audit = meta
        raise error
    if chart in {"point", "bar", "box", "violin"}:
        if not fig.get("x") or not fig.get("y"):
            fail(f"{chart} requires x (categorical) and y (numeric).", "schema")
        work[fig["y"]] = numeric(work, fig["y"], fig["id"])
        cats = ordered_categories(work[fig["x"]], fig.get("x_order"), "x", max_categories)
        work[fig["x"]] = work[fig["x"]].astype(str)
        meta["categories"]["x"] = cats
        meta["mappings"].update({"x_position": fig["x"], "y_position": fig["y"]})
    elif chart == "histogram":
        if not fig.get("x"):
            fail("histogram requires numeric x.", "schema")
        work[fig["x"]] = numeric(work, fig["x"], fig["id"])
        meta["mappings"].update({"x_position": fig["x"], "bin_count": "count of observations"})
    elif chart in {"scatter", "line"}:
        if not fig.get("x") or not fig.get("y"):
            fail(f"{chart} requires x and y.", "schema")
        if chart == "scatter" or fig.get("x_type") != "datetime":
            work[fig["x"]] = numeric(work, fig["x"], fig["id"])
            work[fig["y"]] = numeric(work, fig["y"], fig["id"])
        else:
            converted = pd.to_datetime(work[fig["x"]], errors="coerce", utc=False)
            invalid = converted.isna()
            if invalid.any():
                fail(f"Figure {fig['id']}: invalid datetime x values: {work.loc[invalid, fig['x']].astype(str).head(5).tolist()}", "data")
            work[fig["x"]] = converted
            work[fig["y"]] = numeric(work, fig["y"], fig["id"])
        work = work.sort_values(fig["x"], kind="mergesort") if chart == "line" else work
        meta["mappings"].update({"x_position": fig["x"], "y_position": fig["y"]})
    elif chart == "heatmap":
        if fig.get("mode", "correlation") == "correlation":
            for col in fields:
                work[col] = numeric(work, col, fig["id"])
            meta["mappings"].update({"row_column": fields, "color": fig.get("method", "pearson") + " correlation"})
        else:
            if not all(fig.get(k) for k in ("x", "y", "value")):
                fail("Matrix heatmap requires x, y, value.", "schema")
            work[fig["value"]] = numeric(work, fig["value"], fig["id"])
            for axis in ("x", "y"):
                cats = ordered_categories(work[fig[axis]], fig.get(f"{axis}_order"), axis, max_categories)
                work[fig[axis]] = work[fig[axis]].astype(str)
                meta["categories"][axis] = cats
            meta["mappings"].update({"x_position": fig["x"], "y_position": fig["y"], "color": fig["value"]})
    for kind, col in (("group", fig.get("group")), ("facet", fig.get("facet"))):
        if col:
            limit = int(fig.get("max_facets", 12)) if kind == "facet" else max_categories
            cats = ordered_categories(work[col], fig.get(f"{kind}_order"), kind, limit)
            work[col] = work[col].astype(str)
            meta["categories"][kind] = cats
            meta["mappings"]["color_marker_line" if kind == "group" else "panel"] = col
    transform = fig.get("y_transform", "linear")
    if transform not in {"linear", "log10"}:
        fail("y_transform must be linear or log10.", "transform")
    if transform == "log10":
        if chart not in {"point", "bar", "box", "violin", "scatter", "line"}:
            fail("y_transform=log10 is only valid for charts with numeric y.", "transform")
        if chart == "bar":
            fail("Bars on a transformed axis are disallowed; use points to avoid a misleading length baseline.", "transform")
        y = work[fig["y"]]
        if (y <= 0).any():
            fail(f"Figure {fig['id']}: log10 requested but {int((y <= 0).sum())} y values are <= 0. Filter explicitly or use linear/symlog outside this tool.", "transform")
        work["__plotted_y"] = np.log10(y)
        meta["y_transform"] = {"method": "log10", "axis_label": f"log10({fig['y']})", "nonpositive_rows": 0}
    else:
        if fig.get("y"):
            work["__plotted_y"] = work[fig["y"]]
        meta["y_transform"] = {"method": "linear"}
    if chart in {"scatter", "line"} and fig.get("x_type") != "datetime":
        x_values = work[fig["x"]].astype(float).to_numpy()
        x_min, x_max = float(np.min(x_values)), float(np.max(x_values))
        positive = x_values[x_values > 0]
        positive_ratio = (float(np.max(positive) / np.min(positive))
                          if len(positive) == len(x_values) and len(np.unique(positive)) >= 2 else None)
        nonzero_abs = np.abs(x_values[x_values != 0])
        span_ratio = (float((x_max - x_min) / np.min(nonzero_abs))
                      if len(nonzero_abs) and x_max > x_min else None)
        threshold = float(fig.get("linear_x_dynamic_range_warning", 1e4))
        if not math.isfinite(threshold) or threshold < 10:
            fail("linear_x_dynamic_range_warning must be finite and >= 10.", "schema")
        x_scale = fig.get("x_scale", "linear")
        if x_scale not in {"linear", "auto"}:
            fail("x_scale must be linear or auto for numeric scatter/line figures.", "schema")
        extreme_positive = positive_ratio is not None and positive_ratio >= threshold
        extreme_span = span_ratio is not None and span_ratio >= threshold ** 2
        auto_log10 = x_scale == "auto" and extreme_positive
        if auto_log10:
            # Preserve the source column; only the explicitly requested plotted
            # coordinate changes. This also keeps regression/data audits traceable.
            work["__plotted_x"] = np.log10(x_values)
            decision = "auto_log10_extreme_positive_dynamic_range"
        elif x_scale == "auto" and np.any(x_values <= 0) and extreme_span:
            decision = "auto_linear_nonpositive_extreme_dynamic_range_warning"
        elif x_scale == "auto":
            decision = "auto_linear_dynamic_range_below_threshold"
        else:
            decision = "explicit_linear"
        if auto_log10:
            meta["mappings"]["x_position"] = f"__plotted_x = log10({fig['x']}); original {fig['x']} retained"
        meta["x_transform"] = {
            "requested_scale": x_scale, "method": "log10" if auto_log10 else "linear",
            "decision": decision, "source_field": fig["x"],
            "plotted_field": "__plotted_x" if auto_log10 else fig["x"],
            "source_values_unchanged": True,
            "original_x_min": x_min, "original_x_max": x_max,
            "positive_dynamic_range": positive_ratio,
            "span_to_smallest_nonzero_abs": span_ratio,
            "positive_ratio_threshold": threshold, "span_ratio_threshold": threshold ** 2,
            "nonpositive_retained_count": int(np.sum(x_values <= 0)),
            "plotted_x_min": float(np.min(work["__plotted_x"])) if auto_log10 else x_min,
            "plotted_x_max": float(np.max(work["__plotted_x"])) if auto_log10 else x_max,
        }
        if extreme_positive or extreme_span:
            if auto_log10:
                recommendation = ("x_scale='auto' selected a log10 x coordinate because every retained x is positive and the dynamic range reached the threshold. "
                                  "Original x values are unchanged; the axis and data snapshot distinguish source x from __plotted_x=log10(x).")
                action = "auto_log10_x_axis_applied_source_values_unchanged"
                code = "extreme_x_dynamic_range_auto_log10"
            elif np.all(x_values > 0):
                recommendation = ("Set x_scale='auto' to apply an audited log10 x coordinate for an extreme all-positive range, or use facets/local-range panels. "
                                  "This run leaves x linear and unchanged because x_scale='linear' is the default.")
                action = "warning_only_no_data_or_axis_transformation"
                code = "extreme_linear_x_dynamic_range"
            else:
                recommendation = (("x_scale='auto' did not apply log10 because zero/negative x values are present. "
                                   if x_scale == "auto" else "") +
                                  "Use facets or local-range panels to reveal compressed observations. Log10 x is invalid for nonpositive values; x remains linear and unchanged.")
                action = "warning_only_no_data_or_axis_transformation"
                code = "extreme_linear_x_dynamic_range"
            warning = {"code": code, "figure_id": fig["id"],
                       "axis": "x", "x_min": x_min, "x_max": x_max,
                       "positive_dynamic_range": positive_ratio, "span_to_smallest_nonzero_abs": span_ratio,
                       "positive_ratio_threshold": threshold, "span_ratio_threshold": threshold ** 2,
                       "requested_x_scale": x_scale, "applied_x_transform": "log10" if auto_log10 else "linear",
                       "nonpositive_retained_count": int(np.sum(x_values <= 0)),
                       "action": action, "recommendation": recommendation}
            meta["warnings"].append(warning)
            meta["linear_x_readability"] = warning
    elif fig.get("x_scale", "linear") != "linear":
        fail("x_scale is only valid for numeric scatter/line figures; datetime and categorical axes remain unchanged.", "schema")
    meta["units"] = fig.get("units", {})
    if meta.get("x_transform"):
        meta["x_transform"]["axis_label"] = label_for(fig, "x", meta)
    return work, meta


def resolve_font(export: dict, texts: list[str]) -> dict:
    requested = export.get("font_family", ["DejaVu Sans"])
    if isinstance(requested, str):
        requested = [requested]
    if not requested or not all(isinstance(x, str) and x.strip() for x in requested):
        fail("export.font_family must be a string or non-empty string array.", "font")
    strict = bool(export.get("strict_fonts", False))
    required_chars = sorted({c for text in texts for c in text if ord(c) > 127 and not c.isspace()})
    candidates = requested + (["DejaVu Sans"] if "DejaVu Sans" not in requested else [])
    attempts = []
    resolved = []
    for family in candidates:
        try:
            path = font_manager.findfont(font_manager.FontProperties(family=family), fallback_to_default=False)
            font = ft2font.FT2Font(path)
            missing = [c for c in required_chars if font.get_char_index(ord(c)) == 0]
            attempt = {"family": family, "resolved_path": path,
                       "is_requested_primary": family == requested[0],
                       "missing_non_ascii_glyphs": missing}
            attempts.append(attempt)
            resolved.append(attempt)
            if not missing:
                break
        except Exception as exc:
            attempts.append({"family": family, "is_requested_primary": family == requested[0],
                             "error": str(exc), "resolved_path": None,
                             "missing_non_ascii_glyphs": required_chars})
    if not resolved:
        fail("No requested font and no DejaVu Sans fallback could be resolved.", "font")
    # Prefer the first candidate with complete coverage. If none covers every
    # glyph, use the first resolvable candidate and report a partial delivery.
    selected = next((item for item in resolved if not item["missing_non_ascii_glyphs"]), resolved[0])
    selected_family = selected["family"]
    unresolved = selected["missing_non_ascii_glyphs"]
    fallback_used = selected_family != requested[0]
    primary = next((item for item in attempts if item["family"] == requested[0]), None)
    if not unresolved:
        selection_reason = "primary_full_coverage" if not fallback_used else "fallback_full_coverage"
    else:
        selection_reason = ("primary_resolved_with_unresolved_glyphs" if not fallback_used
                            else "fallback_resolved_with_unresolved_glyphs")
    result = {"requested": requested, "requested_primary": requested[0],
              "selected": selected_family, "resolved_path": selected["resolved_path"],
              "fallback_used": fallback_used, "fallback_definition": "selected family differs from requested primary",
              "selection_reason": selection_reason, "strict": strict,
              "primary_attempt": primary, "unresolved_non_ascii_glyphs": unresolved,
              "required_non_ascii_glyph_count": len(required_chars), "attempts": attempts,
              "possible_visual_manifestations": (["tofu_boxes", "blank_or_missing_glyphs", "entire_text_line_not_visible"]
                                                  if unresolved else []),
              "visual_manifestation_observation": ("Not inferred from glyph coverage; inspect the actual PNG and externally rendered PDF/SVG."
                                                    if unresolved else "No unresolved non-ASCII glyphs in collected canvas text."),
              "font_repair": ("Install a font covering the required characters (for Simplified Chinese, for example Noto Sans CJK SC or Source Han Sans SC), "
                              "set export.font_family to that installed family, rerun with strict_fonts=true, and inspect actual rendered output. "
                              "If a newly installed font is not found, rebuild the Matplotlib font cache in a writable MPLCONFIGDIR and rerun.")
                             if unresolved else None,
              "warning": ("Unresolved glyphs may render as boxes, blank/missing characters, or an entirely invisible text line depending on the renderer; "
                          "delivery is partial. Install an appropriate covering font, rerun with strict_fonts=true, and inspect the rendered output.")
                         if unresolved else None}
    if strict and (unresolved or fallback_used):
        # Include the complete audit record in the exception so the outer run
        # handler can preserve it even though no figure has been drawn yet.
        error = PlotError(f"Strict font check failed. Selected={selected_family}; "
                          f"fallback_used={fallback_used}; unresolved glyphs={unresolved}; attempts={attempts}", "font")
        error.font_audit = result
        raise error
    return result


def stats_summary(frame: pd.DataFrame, x: str, y: str, group: str | None,
                  aggregation: str, error: str) -> pd.DataFrame:
    keys = [x] + ([group] if group else [])
    rows = []
    for key_values, part in frame.groupby(keys, sort=False, dropna=False):
        if not isinstance(key_values, tuple):
            key_values = (key_values,)
        values = part["__plotted_y"].astype(float)
        n = int(values.notna().sum())
        center = values.mean() if aggregation == "mean" else values.median()
        sd = values.std(ddof=1) if n >= 2 else np.nan
        se = sd / math.sqrt(n) if n >= 2 else np.nan
        if error == "ci95" and n >= 2:
            half_width = stats.t.ppf(0.975, n - 1) * se
        elif error == "sd":
            half_width = sd
        elif error == "se":
            half_width = se
        else:
            half_width = np.nan
        row = dict(zip(keys, key_values))
        row.update({"n": n, "center": center, "sd": sd, "se": se,
                    "error": error, "error_half_width": half_width,
                    "min": values.min(), "max": values.max()})
        rows.append(row)
    return pd.DataFrame(rows)


def compute_significance(frame: pd.DataFrame, fig: dict) -> list[dict]:
    cfg = fig.get("significance")
    if cfg is None:
        return []
    if fig["chart"] not in {"point", "bar", "box", "violin"} or fig.get("group") or fig.get("facet"):
        fail("Significance is supported only for a single, ungrouped, unfacetted categorical x comparison.", "schema")
    if not isinstance(cfg, dict) or cfg.get("test") not in {"welch_t", "mannwhitney"}:
        fail("significance requires test=welch_t or mannwhitney; stars without a computed test are forbidden.", "schema")
    comparisons = cfg.get("comparisons")
    if not isinstance(comparisons, list) or not comparisons:
        fail("significance.comparisons must be a non-empty array of [categoryA, categoryB].", "schema")
    alpha = float(cfg.get("alpha", 0.05))
    if not 0 < alpha < 1:
        fail("significance.alpha must be between 0 and 1.", "schema")
    x, y = fig["x"], "__plotted_y"
    results = []
    for pair in comparisons:
        if not isinstance(pair, list) or len(pair) != 2 or pair[0] == pair[1]:
            fail("Each significance comparison must contain two different categories.", "schema")
        a, b = map(str, pair)
        va = frame.loc[frame[x] == a, y].dropna().astype(float)
        vb = frame.loc[frame[x] == b, y].dropna().astype(float)
        if len(va) < 2 or len(vb) < 2:
            fail(f"Cannot test {a} vs {b}: both groups need n>=2.", "data")
        if cfg["test"] == "welch_t":
            test = stats.ttest_ind(va, vb, equal_var=False, nan_policy="raise")
            statistic, p = float(test.statistic), float(test.pvalue)
        else:
            test = stats.mannwhitneyu(va, vb, alternative="two-sided")
            statistic, p = float(test.statistic), float(test.pvalue)
        if not math.isfinite(p):
            fail(f"Test {a} vs {b} returned non-finite p-value; no mark drawn.", "data")
        results.append({"a": a, "b": b, "n_a": len(va), "n_b": len(vb),
                        "test": cfg["test"], "statistic": statistic,
                        "p_raw": p, "two_sided": True})
    m = len(results)
    order = sorted(range(m), key=lambda i: results[i]["p_raw"])
    adjusted = [None] * m
    running = 0.0
    for rank, idx in enumerate(order):
        running = max(running, min(1.0, (m - rank) * results[idx]["p_raw"]))
        adjusted[idx] = running
    for i, result in enumerate(results):
        result["p_holm"] = adjusted[i]
        result["alpha"] = alpha
        p = adjusted[i]
        # The configured alpha is an absolute gate, not merely the threshold
        # for a single star. Equality is not significant under the strict rule.
        result["mark"] = ("ns" if not p < alpha else
                          "***" if p < 0.001 else "**" if p < 0.01 else "*")
        result["mark_rule"] = "ns unless p_holm < alpha; among significant results: *** if p_holm < 0.001, ** if p_holm < 0.01, otherwise *"
        result["is_significant"] = bool(p < alpha)
        result["adjustment"] = "Holm across configured comparisons"
    return results


def label_for(fig: dict, axis: str, meta: dict | None = None) -> str:
    col = fig.get(axis, "")
    units = fig.get("units", {})
    label = fig.get(f"{axis}_label") or str(col)
    unit = units.get(axis) or units.get(col)
    if unit:
        label += f" ({unit})"
    if axis == "x" and meta and meta.get("x_transform", {}).get("method") == "log10":
        label = f"log10({label})"
    if axis == "y" and fig.get("y_transform") == "log10":
        label = f"log10({label})"
    return label


def style_axis(ax, fig: dict, export: dict, xlabel=True, ylabel=True, meta=None):
    if xlabel:
        ax.set_xlabel(label_for(fig, "x", meta), fontsize=export["font_size"])
    if ylabel:
        default_y = "Count" if fig["chart"] == "histogram" else label_for(fig, "y")
        ax.set_ylabel(fig.get("y_label") or default_y, fontsize=export["font_size"])
    ax.tick_params(labelsize=export["tick_size"], width=0.8, length=3)
    if fig["chart"] != "heatmap":
        ax.grid(axis="y", color="#D9D9D9", linewidth=0.6, alpha=0.8)
        ax.set_axisbelow(True)
    for spine in ("top", "right"):
        ax.spines[spine].set_visible(False)


def draw_significance(ax, frame, fig, summaries, results):
    if not results:
        return
    x = fig["x"]
    cats = summaries[x].astype(str).tolist() if x in summaries else ordered_categories(frame[x], fig.get("x_order"), "x", 12)
    positions = {cat: i for i, cat in enumerate(cats)}
    values = frame["__plotted_y"].astype(float)
    low, high = values.min(), values.max()
    span = high - low if high > low else max(abs(high), 1.0)
    for i, result in enumerate(results):
        if result["a"] not in positions or result["b"] not in positions:
            fail(f"Significance category missing from plotted summaries: {result}", "schema")
        y = high + span * (0.08 + i * 0.10)
        xa, xb = positions[result["a"]], positions[result["b"]]
        ax.plot([xa, xa, xb, xb], [y - span * .02, y, y, y - span * .02], color="black", lw=.8)
        ax.text((xa + xb) / 2, y, result["mark"], ha="center", va="bottom", fontsize=8)
    ax.set_ylim(top=high + span * (0.18 + len(results) * .10))


def plot_one(work: pd.DataFrame, fig: dict, meta: dict, export: dict,
             out_dir: Path, source_hash: str, spec_hash: str) -> dict:
    chart = fig["chart"]
    plotted_x = "__plotted_x" if meta.get("x_transform", {}).get("method") == "log10" else fig.get("x")
    group, facet = fig.get("group"), fig.get("facet")
    facets = meta["categories"].get("facet", [None])
    ncols = min(3, len(facets))
    nrows = math.ceil(len(facets) / ncols)
    base_w, base_h = float(export["width_in"]), float(export["height_in"])
    width = base_w * ncols if facet else base_w
    height = base_h * nrows if facet else base_h
    fig_obj, axes = plt.subplots(nrows, ncols, figsize=(width, height), squeeze=False,
                                 sharex=bool(facet), sharey=bool(facet))
    axes_flat = axes.ravel()
    summary_frames = []
    all_stats = []
    try:
        for fi, facet_value in enumerate(facets):
            ax = axes_flat[fi]
            part = work if facet is None else work.loc[work[facet] == facet_value].copy()
            if part.empty:
                fail(f"Figure {fig['id']}: facet {facet_value!r} has zero rows.", "empty")
            groups = meta["categories"].get("group", [None])
            if chart in {"point", "bar"}:
                aggregation = fig.get("aggregation", "mean")
                error = fig.get("error", "none")
                if aggregation not in {"mean", "median"}:
                    fail("point/bar aggregation must be mean or median.", "schema")
                if error not in {"none", "sd", "se", "ci95"}:
                    fail("error must be none, sd, se, or ci95.", "schema")
                if aggregation == "median" and error == "ci95":
                    fail("ci95 here is a mean t interval and cannot be paired with median.", "schema")
                if chart == "bar" and not fig.get("zero_baseline", True):
                    fail("Bar charts require zero_baseline=true; use point for a non-zero focus.", "schema")
                if chart == "point" and not fig.get("zero_baseline", False) and not fig.get("baseline_rationale"):
                    fail("Non-zero point y baseline requires baseline_rationale in the specification.", "schema")
                summaries = []
                for gi, group_value in enumerate(groups):
                    gpart = part if group is None else part.loc[part[group] == group_value]
                    if gpart.empty:
                        continue
                    summary = stats_summary(gpart, fig["x"], fig["y"], group, aggregation, error)
                    if group:
                        summary["__group_order"] = gi
                    summaries.append(summary)
                if not summaries:
                    fail("No group summaries available.", "empty")
                summary = pd.concat(summaries, ignore_index=True)
                summary["__facet"] = facet_value if facet else ""
                summary_frames.append(summary)
                cats = meta["categories"]["x"]
                pos = {cat: i for i, cat in enumerate(cats)}
                n_groups = max(1, len(groups))
                for gi, group_value in enumerate(groups):
                    s = summary if group is None else summary.loc[summary[group] == group_value]
                    if s.empty:
                        continue
                    offset = 0 if group is None else (gi - (n_groups - 1) / 2) * 0.8 / n_groups
                    xp = np.array([pos[str(v)] + offset for v in s[fig["x"]]])
                    yp = s["center"].to_numpy(float)
                    err = s["error_half_width"].to_numpy(float)
                    err = None if error == "none" else np.nan_to_num(err, nan=0.0)
                    color = PALETTE[gi % len(PALETTE)]
                    label = f"{group_value} (n={int(s['n'].sum())})" if group is not None else None
                    if chart == "bar":
                        ax.bar(xp, yp, width=.8 / n_groups, yerr=err, capsize=3,
                               color=color, edgecolor="black", linewidth=.6, label=label,
                               hatch=[None, "//", "..", "xx", "\\\\", "--"][gi % 6])
                    else:
                        ax.errorbar(xp, yp, yerr=err, fmt=MARKERS[gi % len(MARKERS)],
                                    markersize=6, markerfacecolor=color, markeredgecolor="black",
                                    ecolor=color, elinewidth=1.2, capsize=3, linestyle="none", label=label)
                x_tick_labels = [f"{cat}\n(n={int((part[fig['x']].astype(str) == str(cat)).sum())})" for cat in cats]
                ax.set_xticks(range(len(cats)), x_tick_labels)
                if fig.get("raw_points", False):
                    rng = np.random.default_rng(int(fig.get("jitter_seed", 20261214)))
                    for gi, group_value in enumerate(groups):
                        p = part if group is None else part.loc[part[group] == group_value]
                        offset = 0 if group is None else (gi - (n_groups - 1) / 2) * 0.8 / n_groups
                        xp = np.array([pos[str(v)] + offset for v in p[fig["x"]]], dtype=float)
                        xp += rng.uniform(-.07, .07, len(xp))
                        ax.scatter(xp, p["__plotted_y"], s=10, facecolors="none",
                                   edgecolors="#555555", linewidths=.5, alpha=.65, zorder=1)
                if chart == "bar":
                    ax.set_ylim(bottom=0)
                if fi == 0:
                    all_stats = compute_significance(part, fig)
                    draw_significance(ax, part, fig, summary, all_stats)
                meta["aggregation"] = aggregation
                meta["error_definition"] = {"none": "No error bars", "sd": "Sample SD (ddof=1)",
                                             "se": "SE = sample SD / sqrt(n)",
                                             "ci95": "Two-sided 95% t CI: mean ± t(0.975,n-1)*SE"}[error]
            elif chart in {"box", "violin"}:
                cats = meta["categories"]["x"]
                values = [part.loc[part[fig["x"]] == cat, "__plotted_y"].astype(float).to_numpy() for cat in cats]
                if any(len(v) == 0 for v in values):
                    fail("A requested category has no observations.", "empty")
                distribution_tick_labels = [f"{cat}\n(n={len(vals)})" for cat, vals in zip(cats, values)]
                if chart == "box":
                    artist = ax.boxplot(values, labels=distribution_tick_labels, patch_artist=True, showmeans=False)
                    for i, patch in enumerate(artist["boxes"]):
                        patch.set_facecolor(PALETTE[i % len(PALETTE)])
                        patch.set_alpha(.75)
                else:
                    kde_eligible = [len(vals) >= 2 and float(np.ptp(vals)) > 0 for vals in values]
                    eligible_positions = [i + 1 for i, ok in enumerate(kde_eligible) if ok]
                    eligible_values = [vals for vals, ok in zip(values, kde_eligible) if ok]
                    if eligible_values:
                        artist = ax.violinplot(eligible_values, positions=eligible_positions,
                                               showmeans=False, showmedians=True, showextrema=True)
                        for position, patch in zip(eligible_positions, artist["bodies"]):
                            patch.set_facecolor(PALETTE[(position - 1) % len(PALETTE)])
                            patch.set_alpha(.65)
                            patch.set_edgecolor("black")
                    fallback_indices = [i for i, ok in enumerate(kde_eligible) if not ok]
                    panel_key = str(facet_value) if facet is not None else "overall"
                    for i, vals in enumerate(values):
                        reason = None if kde_eligible[i] else ("n_lt_2" if len(vals) < 2 else "zero_variance")
                        record = {"panel": panel_key, "category": cats[i], "n": len(vals),
                                  "unique_values": int(len(np.unique(vals))),
                                  "variance_ddof1": float(np.var(vals, ddof=1)) if len(vals) >= 2 else None,
                                  "kde_estimable": kde_eligible[i],
                                  "representation": "kde_violin_median_extrema" if kde_eligible[i] else "raw_points_and_median_no_kde"}
                        meta.setdefault("violin_kde", []).append(record)
                        if reason:
                            ax.hlines(float(np.median(vals)), i + 1 - .24, i + 1 + .24,
                                      color=PALETTE[i % len(PALETTE)], linewidth=3, zorder=2)
                            warning = {"code": "violin_kde_unavailable", "figure_id": fig["id"],
                                       "panel": panel_key, "category": cats[i], "n": len(vals),
                                       "unique_values": int(len(np.unique(vals))), "reason": reason,
                                       "action": "degraded_to_raw_points_and_median_no_kde",
                                       "status_effect": "partial"}
                            meta["warnings"].append(warning)
                            meta["status"] = "partial"
                    ax.set_xticks(range(1, len(cats) + 1), distribution_tick_labels)
                if fig.get("raw_points", True) or (chart == "violin" and fallback_indices):
                    rng = np.random.default_rng(int(fig.get("jitter_seed", 20261214)))
                    for i, vals in enumerate(values):
                        xp = np.full(len(vals), i + 1) + rng.uniform(-.07, .07, len(vals))
                        ax.scatter(xp, vals, s=10, facecolors="none", edgecolors="#444444", linewidths=.5)
                for cat in cats:
                    vals = part.loc[part[fig["x"]] == cat, "__plotted_y"].astype(float)
                    summary_frames.append(pd.DataFrame([{fig["x"]: cat, "__facet": facet_value or "",
                                                         "n": len(vals), "min": vals.min(), "median": vals.median(),
                                                         "max": vals.max(), "mean": vals.mean(),
                                                         "sd": vals.std(ddof=1) if len(vals) > 1 else np.nan}]))
                if fi == 0:
                    all_stats = compute_significance(part, fig)
                    draw_significance(ax, part, fig, pd.DataFrame({fig["x"]: cats}), all_stats)
                meta["aggregation"] = "raw distributions; median shown"
                meta["error_definition"] = "No error bars; box/violin statistics are described in caption"
            elif chart == "histogram":
                bins = int(fig.get("bins", 20))
                if bins < 1 or bins > 500:
                    fail("histogram bins must be 1-500.", "schema")
                vals = part[fig["x"]].astype(float).to_numpy()
                if len(np.unique(vals)) == 1:
                    low, high = vals[0] - .5, vals[0] + .5
                    bin_edges = np.linspace(low, high, bins + 1)
                else:
                    bin_edges = np.histogram_bin_edges(vals, bins=bins)
                ax.hist(vals, bins=bin_edges, color=PALETTE[0], edgecolor="black", linewidth=.5)
                panel_key = str(facet_value) if facet is not None else "overall"
                histogram_meta = {"bin_edges": bin_edges.tolist(),
                                  "counts": np.histogram(vals, bins=bin_edges)[0].tolist(),
                                  "density": False, "n": len(vals)}
                meta.setdefault("histogram_by_panel", {})[panel_key] = histogram_meta
                if facet is None:
                    meta["histogram"] = histogram_meta  # backward-compatible unfacetted key
                summary_frames.append(pd.DataFrame({"bin_left": bin_edges[:-1], "bin_right": bin_edges[1:],
                                                     "count": np.histogram(vals, bins=bin_edges)[0],
                                                     "__facet": facet_value or ""}))
            elif chart == "scatter":
                for gi, group_value in enumerate(groups):
                    p = part if group is None else part.loc[part[group] == group_value]
                    ax.scatter(p[plotted_x], p["__plotted_y"], s=float(fig.get("point_size", 32)),
                               color=PALETTE[gi % len(PALETTE)], marker=MARKERS[gi % len(MARKERS)],
                               edgecolor="black", linewidth=.35, alpha=float(fig.get("alpha", .8)),
                               label=f"{group_value} (n={len(p)})" if group else None)
                if fig.get("trendline", False):
                    if group is not None:
                        fail("Automatic trendline with groups is not supported; create explicit facets or separate figures.", "schema")
                    x = part[plotted_x].astype(float).to_numpy()
                    y = part["__plotted_y"].astype(float).to_numpy()
                    if len(x) < 3 or np.std(x) == 0:
                        fail("Trendline requires n>=3 and non-constant x.", "data")
                    fit = stats.linregress(x, y)
                    grid = np.linspace(x.min(), x.max(), 100)
                    ax.plot(grid, fit.intercept + fit.slope * grid, color="black", lw=1.1, linestyle="--")
                    meta["trendline"] = {"method": "ordinary least squares", "n": len(x),
                                         "slope": fit.slope, "intercept": fit.intercept,
                                         "r": fit.rvalue, "p_value": fit.pvalue,
                                         "x_coordinate": plotted_x,
                                         "note": "Descriptive fit on the delivered plotted coordinates; not causal and no significance symbol is drawn."}
                summary_frames.append(part.assign(__facet=facet_value or ""))
            elif chart == "line":
                aggregation = fig.get("aggregation", "raw")
                error = fig.get("error", "none")
                if aggregation not in {"raw", "mean", "median"} or error not in {"none", "sd", "se", "ci95"}:
                    fail("line aggregation must be raw/mean/median; error none/sd/se/ci95.", "schema")
                if aggregation == "raw" and error != "none":
                    fail("Raw line cannot have error bars; choose mean/median aggregation.", "schema")
                panel_key = str(facet_value) if facet is not None else "overall"
                for gi, group_value in enumerate(groups):
                    p = part if group is None else part.loc[part[group] == group_value]
                    group_key = str(group_value) if group is not None else "all"
                    panel_n = meta.setdefault("line_n_by_group", {}).setdefault(panel_key, {})
                    if p.empty:
                        panel_n[group_key] = 0
                        continue
                    if aggregation == "raw":
                        if p[fig["x"]].duplicated().any() and not fig.get("allow_duplicate_x", False):
                            fail("Raw line has duplicate x values. Set aggregation or explicitly allow_duplicate_x after reviewing meaning.", "data")
                        x, y = p[plotted_x], p["__plotted_y"]
                        n = len(p)
                        summary = p.assign(__facet=facet_value or "", n=1, center=y, error="none")
                    else:
                        summary = stats_summary(p, fig["x"], fig["y"], None, aggregation, error)
                        summary["__facet"] = facet_value or ""
                        if meta.get("x_transform", {}).get("method") == "log10":
                            summary["__plotted_x"] = np.log10(summary[fig["x"]].astype(float))
                        if group:
                            summary[group] = group_value
                        x, y = summary[plotted_x], summary["center"]
                        n = int(summary["n"].sum())
                        err = summary["error_half_width"].to_numpy(float)
                        if error != "none":
                            ax.errorbar(x, y, yerr=np.nan_to_num(err, nan=0.0), color=PALETTE[gi % len(PALETTE)],
                                        lw=1.2, capsize=3, linestyle="none", zorder=2)
                    ax.plot(x, y, color=PALETTE[gi % len(PALETTE)], marker=MARKERS[gi % len(MARKERS)],
                            linestyle=LINESTYLES[gi % len(LINESTYLES)], lw=1.4, markersize=4.5,
                            label=f"{group_value} (n={n})" if group else None)
                    summary_frames.append(summary)
                    panel_n[group_key] = n
                meta["aggregation"] = aggregation
                meta["error_definition"] = {"none": "No error bars", "sd": "Sample SD (ddof=1)",
                                             "se": "SE = sample SD / sqrt(n)",
                                             "ci95": "Two-sided 95% t CI: mean ± t(0.975,n-1)*SE"}[error]
            elif chart == "heatmap":
                if len(facets) > 1:
                    fail("Heatmap facets are not implemented; create one explicit figure per facet.", "schema")
                if fig.get("mode", "correlation") == "correlation":
                    columns = fig["columns"]
                    method = fig.get("method", "pearson")
                    if method not in {"pearson", "spearman"}:
                        fail("Heatmap method must be pearson or spearman.", "schema")
                    values = part[columns].astype(float)
                    min_n = int(fig.get("min_pairwise_n", 3))
                    corr = values.corr(method=method, min_periods=min_n)
                    counts = values.notna().astype(int).T.dot(values.notna().astype(int))
                    matrix = corr.to_numpy()
                    if np.isnan(matrix).all():
                        fail("Heatmap has no finite correlations at required pairwise n.", "empty")
                    image = ax.imshow(matrix, cmap="RdBu_r", vmin=-1, vmax=1)
                    ax.set_xticks(range(len(columns)), columns, rotation=45, ha="right")
                    ax.set_yticks(range(len(columns)), columns)
                    for i in range(len(columns)):
                        for j in range(len(columns)):
                            value = matrix[i, j]
                            ax.text(j, i, "NA" if not np.isfinite(value) else f"{value:.2f}",
                                    ha="center", va="center", fontsize=export["tick_size"],
                                    color="white" if np.isfinite(value) and abs(value) > .55 else "black")
                    cbar = fig_obj.colorbar(image, ax=ax, fraction=.046, pad=.04)
                    cbar.set_label(f"{method.capitalize()} r [-1, 1]", fontsize=export["font_size"])
                    meta["color_scale"] = {"min": -1, "max": 1, "center": 0, "cmap": "RdBu_r",
                                           "missing": "NA when complete-case correlation is undefined or n < min_pairwise_n"}
                    meta["complete_case_n_matrix"] = counts.to_dict()
                    meta["correlation_observation_rule"] = "Complete cases across all heatmap columns; counts therefore use this same complete-case set."
                    summary_frames.append(corr.reset_index(names="variable").assign(__facet=""))
                else:
                    aggregation = fig.get("aggregation", "mean")
                    if aggregation not in {"mean", "median"}:
                        fail("Matrix heatmap aggregation must be mean or median.", "schema")
                    pivot = part.pivot_table(index=fig["y"], columns=fig["x"], values=fig["value"], aggfunc=aggregation)
                    pivot = pivot.reindex(index=meta["categories"]["y"], columns=meta["categories"]["x"])
                    matrix = pivot.to_numpy(float)
                    finite = matrix[np.isfinite(matrix)]
                    if finite.size == 0:
                        fail("Heatmap matrix is entirely missing.", "empty")
                    constant_value = float(finite[0]) if finite.size and np.all(finite == finite[0]) else None
                    auto_scale = None
                    if constant_value is not None and "vmin" not in fig and "vmax" not in fig:
                        half_width = max(abs(constant_value) * .05, .5)
                        vmin, vmax = constant_value - half_width, constant_value + half_width
                        auto_scale = {"reason": "all_finite_aggregated_cells_are_constant",
                                      "constant_value": constant_value, "half_width": half_width,
                                      "action": "expanded_color_limits_only_data_unchanged"}
                    else:
                        vmin = float(fig.get("vmin", finite.min()))
                        vmax = float(fig.get("vmax", finite.max()))
                    if not math.isfinite(vmin) or not math.isfinite(vmax):
                        fail("Heatmap color limits must be finite.", "schema")
                    if not vmin < vmax:
                        fail("Heatmap requires finite vmin < vmax; omit both for audited constant-matrix expansion or provide an explicit informative scale.", "schema")
                    image = ax.imshow(matrix, cmap="viridis", vmin=vmin, vmax=vmax, aspect="auto")
                    ax.set_xticks(range(len(pivot.columns)), pivot.columns)
                    ax.set_yticks(range(len(pivot.index)), pivot.index)
                    cbar = fig_obj.colorbar(image, ax=ax, fraction=.046, pad=.04)
                    unit = fig.get("units", {}).get("value", "")
                    cbar.set_label(f"{fig['value']} ({unit})" if unit else fig["value"], fontsize=export["font_size"])
                    count_pivot = part.pivot_table(index=fig["y"], columns=fig["x"], values=fig["value"], aggfunc="count")
                    count_pivot = count_pivot.reindex(index=meta["categories"]["y"], columns=meta["categories"]["x"]).fillna(0).astype(int)
                    count_path = out_dir / f"{fig['id']}.cell_n.csv"
                    count_pivot.to_csv(count_path, encoding="utf-8")
                    meta["cell_n_snapshot"] = count_path.name
                    meta["cell_n"] = count_pivot.to_dict()
                    meta["color_scale"] = {"min": vmin, "max": vmax, "cmap": "viridis", "aggregation": aggregation,
                                           "constant_input": constant_value is not None,
                                           "automatic_expansion": auto_scale}
                    summary_frames.append(pivot.reset_index().assign(__facet=facet_value or ""))
            correlation_heatmap = chart == "heatmap" and fig.get("mode", "correlation") == "correlation"
            style_axis(ax, fig, export, xlabel=not correlation_heatmap, ylabel=not correlation_heatmap, meta=meta)
            if facet_value is not None:
                panel_letter = chr(ord("a") + fi) if fi < 26 else f"p{fi + 1}"
                ax.set_title(f"({panel_letter}) {facet} = {facet_value}", fontsize=export["font_size"], loc="left")
            if group and chart != "histogram":
                ax.legend(title=group, fontsize=export["tick_size"], title_fontsize=export["tick_size"],
                          frameon=False, loc="best")
        for ax in axes_flat[len(facets):]:
            ax.set_visible(False)
        title = fig.get("title", fig["id"])
        fig_obj.suptitle(title, fontsize=export["title_size"], y=.995)
        fig_obj.tight_layout(rect=(0, 0, 1, .96))
        summaries = pd.concat(summary_frames, ignore_index=True, sort=False) if summary_frames else pd.DataFrame()
        summary_path = out_dir / f"{fig['id']}.data.csv"
        summaries.to_csv(summary_path, index=False, encoding="utf-8")
        def luminance(color):
            rgb = np.array(to_rgb(color))
            linear = np.where(rgb <= .04045, rgb / 12.92, ((rgb + .055) / 1.055) ** 2.4)
            return float(np.dot(linear, [.2126, .7152, .0722]))
        used_count = max(1, len(meta["categories"].get("group", meta["categories"].get("x", []))))
        used_colors = PALETTE[:min(used_count, len(PALETTE))]
        if chart in {"scatter", "line"} and group:
            redundant = "Color is redundant with distinct marker shapes; line also uses distinct dash patterns."
        elif chart == "bar" and group:
            redundant = "Color is redundant with x position, legend, and group hatch patterns."
        elif chart == "heatmap":
            redundant = "Continuous values use a labeled colorbar; correlation cells also print numeric values/NA."
        else:
            redundant = "Category identity is redundant with axis position and text labels; raw points use dark outlines."
        meta["accessibility"] = {"palette_name": "Okabe-Ito-derived plus neutral/extensions",
                                 "colors": used_colors,
                                 "relative_luminance": {c: luminance(c) for c in used_colors},
                                 "non_color_redundancy": redundant,
                                 "scope": "Encoding audit, not a substitute for final-size human or grayscale proof review."}
        # Export after all scientific calculations and data snapshots are complete.
        export_records = export_figure(fig_obj, fig["id"], out_dir, export, source_hash, spec_hash)
        meta["significance_results"] = all_stats
        meta["sample_size"] = int(len(work))
        meta["figure_canvas_inches"] = [width, height]
        meta["exports"] = export_records
        meta["data_snapshot"] = summary_path.name
        return meta
    finally:
        plt.close(fig_obj)


def export_figure(fig_obj, figure_id: str, out_dir: Path, export: dict,
                  source_hash: str, spec_hash: str) -> list[dict]:
    records = []
    for fmt in export["formats"]:
        path = out_dir / f"{figure_id}.{fmt}"
        try:
            common = {"dpi": export["dpi"], "facecolor": "white", "bbox_inches": "tight"}
            if fmt == "png":
                metadata = {"Software": f"audited-scientific-plot {VERSION}",
                            "FigureID": figure_id, "SourceSHA256": source_hash, "SpecSHA256": spec_hash}
            elif fmt == "svg":
                metadata = {"Creator": f"audited-scientific-plot {VERSION}", "Date": None,
                            "Description": f"figure={figure_id}; source_sha256={source_hash}; spec_sha256={spec_hash}"}
            elif fmt == "pdf":
                metadata = {"Creator": f"audited-scientific-plot {VERSION}", "CreationDate": None,
                            "Subject": f"figure={figure_id}; source_sha256={source_hash}; spec_sha256={spec_hash}"}
            else:
                fail(f"Unsupported export format {fmt}; use png/svg/pdf.", "schema")
            fig_obj.savefig(path, format=fmt, metadata=metadata, **common)
        except PlotError:
            raise
        except PermissionError as exc:
            fail(f"Permission denied exporting {path}: {exc}", "permission")
        except Exception as exc:
            fail(f"Export failed for {path}: {type(exc).__name__}: {exc}", "export")
        records.append(validate_export(path, fmt, export["dpi"]))
    return records


def validate_export(path: Path, fmt: str, requested_dpi: int) -> dict:
    try:
        if not path.is_file() or path.stat().st_size < 100:
            fail(f"Export missing or too small: {path}", "validation")
        record = {"path": path.name, "format": fmt, "bytes": path.stat().st_size,
                  "sha256": sha256_file(path), "exists": True, "nonempty": True}
        if fmt == "png":
            with Image.open(path) as im:
                im.load()
                record["pixels"] = list(im.size)
                record["dpi"] = list(im.info.get("dpi", (0, 0)))
                record["mode"] = im.mode
                record["metadata"] = {k: im.info.get(k) for k in ("Software", "FigureID", "SourceSHA256", "SpecSHA256")}
                extrema = im.convert("RGB").getextrema()
                record["channel_extrema"] = [list(x) for x in extrema]
                if min(im.size) < 100 or im.size[0] < requested_dpi or im.size[1] < requested_dpi:
                    fail(f"PNG dimensions too small for a publication figure: {im.size}", "validation")
                if not any(lo != hi for lo, hi in extrema):
                    fail(f"PNG appears blank: {path}", "validation")
                if not record["dpi"] or abs(record["dpi"][0] - requested_dpi) > 1:
                    fail(f"PNG DPI metadata mismatch: {record['dpi']} vs {requested_dpi}", "validation")
                if record["metadata"].get("FigureID") is None:
                    fail("PNG provenance metadata is missing.", "validation")
        elif fmt == "svg":
            text = path.read_text(encoding="utf-8")
            if "<svg" not in text or "</svg>" not in text or len(text) < 500:
                fail(f"Invalid or empty SVG: {path}", "validation")
            record["contains_svg_root"] = True
            record["contains_text_elements"] = "<text" in text
        elif fmt == "pdf":
            with path.open("rb") as f:
                header = f.read(8)
                f.seek(max(0, path.stat().st_size - 2048))
                tail = f.read()
            if not header.startswith(b"%PDF-") or b"%%EOF" not in tail:
                fail(f"Invalid PDF header/trailer: {path}", "validation")
            record["valid_header"] = True
            record["valid_eof"] = True
        return record
    except PlotError:
        raise
    except Exception as exc:
        fail(f"Export validation failed for {path}: {type(exc).__name__}: {exc}", "validation")


def consistency_check(work: pd.DataFrame, fig: dict, meta: dict,
                      snapshot_path: Path) -> dict:
    """Re-read the delivered CSV and compare it with the selected source rows.

    This checks the hand-off from scientific data to the delivered figure data;
    it does not treat successful image encoding as proof of scientific validity.
    """
    chart = fig["chart"]
    saved = pd.read_csv(snapshot_path)
    if len(work) + len(meta.get("excluded_records", [])) != meta.get("rows_before_complete_case"):
        fail(f"Consistency check failed for {fig['id']}: retained + row-level excluded records != input rows.", "validation")
    if work[meta["required_fields"]].isna().any().any():
        fail(f"Consistency check failed for {fig['id']}: retained required fields still contain NaN.", "validation")
    for col in meta["required_fields"]:
        if pd.api.types.is_numeric_dtype(work[col]) and not np.isfinite(work[col].astype(float)).all():
            fail(f"Consistency check failed for {fig['id']}: retained numeric required field {col!r} is non-finite.", "validation")
    checks = ["row-level missing/non-finite exclusions reconcile retained rows with input rows"]
    x_transform = meta.get("x_transform", {})
    if x_transform.get("method") == "log10":
        if "__plotted_x" not in saved.columns:
            fail(f"Consistency check failed for {fig['id']}: log10 x data snapshot lacks __plotted_x.", "validation")
        source_x = saved[fig["x"]].astype(float).to_numpy()
        if np.any(source_x <= 0) or not np.isfinite(source_x).all():
            fail(f"Consistency check failed for {fig['id']}: delivered log10 x source values are not finite and positive.", "validation")
        if not np.allclose(saved["__plotted_x"].astype(float), np.log10(source_x), rtol=1e-9, atol=1e-10):
            fail(f"Consistency check failed for {fig['id']}: delivered __plotted_x differs from log10(source x).", "validation")
        checks += ["delivered __plotted_x=log10(original x) independently recomputed; original x retained"]

    def close(actual, expected, context):
        if pd.isna(expected) and pd.isna(actual):
            return
        try:
            actual_float, expected_float = float(actual), float(expected)
        except (TypeError, ValueError, OverflowError):
            fail(f"Consistency check failed for {fig['id']} {context}: non-numeric saved={actual!r}, recomputed={expected!r}", "validation")
        if not math.isfinite(actual_float) or not math.isfinite(expected_float):
            fail(f"Consistency check failed for {fig['id']} {context}: non-finite saved={actual}, recomputed={expected}", "validation")
        if not np.isclose(actual_float, expected_float, rtol=1e-9, atol=1e-10):
            fail(f"Consistency check failed for {fig['id']} {context}: saved={actual}, recomputed={expected}", "validation")

    def select(frame, row, columns):
        selected = frame
        for col in columns:
            target = col
            if col == fig.get("facet") and col not in row.index and "__facet" in row.index:
                target = "__facet"
            if target and target in row.index:
                selected = selected.loc[selected[col].astype(str) == str(row[target])]
        return selected

    if chart in {"point", "bar"} or (chart == "line" and fig.get("aggregation", "raw") != "raw"):
        keys = [fig["x"]] + ([fig["group"]] if fig.get("group") else [])
        if int(saved["n"].sum()) != len(work):
            fail(f"Consistency check failed for {fig['id']}: summary n sum != source complete-case n.", "validation")
        for _, row in saved.iterrows():
            part = select(work, row, keys + ([fig["facet"]] if fig.get("facet") else []))
            vals = part["__plotted_y"].astype(float)
            n = len(vals)
            close(row["n"], n, "n")
            center = vals.mean() if fig.get("aggregation", "mean") == "mean" else vals.median()
            close(row["center"], center, "center")
            sd = vals.std(ddof=1) if n > 1 else np.nan
            se = sd / math.sqrt(n) if n > 1 else np.nan
            close(row["sd"], sd, "SD")
            close(row["se"], se, "SE")
            error = fig.get("error", "none")
            expected_error = {"none": np.nan, "sd": sd, "se": se,
                              "ci95": stats.t.ppf(.975, n - 1) * se if n > 1 else np.nan}[error]
            close(row["error_half_width"], expected_error, "error")
        checks += ["summary n sum equals source rows", "each center/SD/SE/error recomputed from selected source rows"]
    elif chart == "histogram":
        total = 0
        facets = meta["categories"].get("facet", [None])
        for facet_value in facets:
            selected = saved if facet_value is None else saved.loc[saved["__facet"].astype(str) == str(facet_value)]
            part = work if facet_value is None else work.loc[work[fig["facet"]].astype(str) == str(facet_value)]
            edges = np.r_[selected["bin_left"].to_numpy(float), float(selected["bin_right"].iloc[-1])]
            counts = np.histogram(part[fig["x"]].astype(float), bins=edges)[0]
            if not np.array_equal(counts, selected["count"].to_numpy(int)):
                fail(f"Consistency check failed for {fig['id']}: histogram counts differ from source.", "validation")
            total += int(counts.sum())
        if total != len(work):
            fail(f"Consistency check failed for {fig['id']}: histogram total != source n.", "validation")
        checks += ["every histogram bin count recomputed", "bin counts sum to source n"]
    elif chart in {"box", "violin"}:
        if int(saved["n"].sum()) != len(work):
            fail(f"Consistency check failed for {fig['id']}: distribution n sum differs.", "validation")
        keys = [fig["x"]] + ([fig["facet"]] if fig.get("facet") else [])
        for _, row in saved.iterrows():
            vals = select(work, row, keys)["__plotted_y"].astype(float)
            close(row["n"], len(vals), "n")
            for name, expected in (("min", vals.min()), ("median", vals.median()),
                                   ("max", vals.max()), ("mean", vals.mean()),
                                   ("sd", vals.std(ddof=1) if len(vals) > 1 else np.nan)):
                close(row[name], expected, name)
        checks += ["distribution n/min/median/max/mean/SD recomputed"]
        if chart == "violin":
            kde_records = meta.get("violin_kde", [])
            expected_records = []
            for _, row in saved.iterrows():
                vals = select(work, row, keys)["__plotted_y"].astype(float).to_numpy()
                panel = str(row["__facet"]) if fig.get("facet") else "overall"
                eligible = len(vals) >= 2 and float(np.ptp(vals)) > 0
                expected_records.append((panel, str(row[fig["x"]]), len(vals), int(len(np.unique(vals))), eligible))
            delivered_records = [(str(r["panel"]), str(r["category"]), int(r["n"]),
                                  int(r["unique_values"]), bool(r["kde_estimable"])) for r in kde_records]
            if sorted(delivered_records) != sorted(expected_records):
                fail(f"Consistency check failed for {fig['id']}: violin KDE eligibility metadata differs from source.", "validation")
            if any(not r[-1] for r in expected_records):
                if meta.get("status") != "partial" or not any(w.get("code") == "violin_kde_unavailable" for w in meta.get("warnings", [])):
                    fail(f"Consistency check failed for {fig['id']}: unavailable KDE was not structured as a partial fallback.", "validation")
                checks += ["degenerate violin groups independently reclassified as no-KDE partial fallbacks"]
            else:
                checks += ["every violin group independently satisfies n>=2 and nonzero range"]
    elif chart == "scatter" or (chart == "line" and fig.get("aggregation", "raw") == "raw"):
        columns = [c for c in (fig.get("x"), fig.get("y"), fig.get("group"), fig.get("facet")) if c]
        if len(saved) != len(work):
            fail(f"Consistency check failed for {fig['id']}: delivered raw rows differ from source n.", "validation")
        if fig.get("y_transform") == "linear" and "__plotted_y" in saved.columns:
            if not np.allclose(saved["__plotted_y"].astype(float), saved[fig["y"]].astype(float), rtol=1e-9, atol=1e-10):
                fail(f"Consistency check failed for {fig['id']}: linear plotted y differs from source y.", "validation")
        if fig.get("y_transform") == "log10":
            expected_log = np.log10(saved[fig["y"]].astype(float))
            if not np.allclose(saved["__plotted_y"].astype(float), expected_log, rtol=1e-9, atol=1e-10):
                fail(f"Consistency check failed for {fig['id']}: delivered log10 y differs from source y.", "validation")
            checks += ["delivered log10(y) recomputed from source y"]
        left = work[columns].copy()
        right = saved[columns].copy()
        if fig.get("x_type") == "datetime":
            left[fig["x"]] = pd.to_datetime(left[fig["x"]])
            right[fig["x"]] = pd.to_datetime(right[fig["x"]])
        for frame in (left, right):
            for col in columns:
                frame[col] = frame[col].astype(str)
        left = left.sort_values(columns).reset_index(drop=True)
        right = right.sort_values(columns).reset_index(drop=True)
        try:
            pd.testing.assert_frame_equal(left, right, check_dtype=False)
        except AssertionError as exc:
            fail(f"Consistency check failed for {fig['id']}: raw plotted values differ: {exc}", "validation")
        checks += ["all raw x/y/group/facet values matched after re-reading delivered CSV"]
    elif chart == "heatmap":
        if fig.get("mode", "correlation") == "correlation":
            expected = work[fig["columns"]].astype(float).corr(method=fig.get("method", "pearson"),
                                                               min_periods=int(fig.get("min_pairwise_n", 3)))
            for i, row_name in enumerate(expected.index):
                row = saved.loc[saved["variable"].astype(str) == str(row_name)]
                if len(row) != 1:
                    fail(f"Consistency check failed for {fig['id']}: heatmap row mismatch.", "validation")
                for col in expected.columns:
                    close(row.iloc[0][col], expected.loc[row_name, col], f"correlation {row_name}/{col}")
            checks += ["full correlation matrix recomputed from complete-case source rows"]
        else:
            aggregation = fig.get("aggregation", "mean")
            expected = work.pivot_table(index=fig["y"], columns=fig["x"], values=fig["value"], aggfunc=aggregation)
            expected = expected.reindex(index=meta["categories"]["y"], columns=meta["categories"]["x"])
            for row_name in expected.index:
                row = saved.loc[saved[fig["y"]].astype(str) == str(row_name)]
                if len(row) != 1:
                    fail(f"Consistency check failed for {fig['id']}: matrix row mismatch.", "validation")
                for col in expected.columns:
                    close(row.iloc[0][str(col)], expected.loc[row_name, col], f"matrix {row_name}/{col}")
            expected_n = work.pivot_table(index=fig["y"], columns=fig["x"], values=fig["value"], aggfunc="count")
            expected_n = expected_n.reindex(index=meta["categories"]["y"], columns=meta["categories"]["x"]).fillna(0).astype(int)
            delivered_n = pd.read_csv(snapshot_path.parent / meta["cell_n_snapshot"], index_col=0)
            # CSV re-reading may infer numeric category labels (for example
            # time 0/2/4) while the plotted category model intentionally uses
            # strings. Normalize both axes before label-based indexing.
            delivered_n.index = delivered_n.index.map(str)
            delivered_n.columns = delivered_n.columns.map(str)
            if delivered_n.index.has_duplicates or delivered_n.columns.has_duplicates:
                fail(f"Consistency check failed for {fig['id']}: duplicate normalized matrix labels.", "validation")
            for row_name in expected_n.index:
                for col in expected_n.columns:
                    close(delivered_n.loc[str(row_name), str(col)], expected_n.loc[row_name, col],
                          f"cell n {row_name}/{col}")
            checks += ["full aggregated matrix and every cell n recomputed from source rows"]
            finite_expected = expected.to_numpy(float)
            finite_expected = finite_expected[np.isfinite(finite_expected)]
            scale = meta.get("color_scale", {})
            if finite_expected.size and np.all(finite_expected == finite_expected[0]):
                if not scale.get("constant_input") or not scale["min"] < finite_expected[0] < scale["max"]:
                    fail(f"Consistency check failed for {fig['id']}: constant matrix lacks an interpretable expanded/explicit scale.", "validation")
                checks += ["constant matrix value and expanded/explicit color limits independently checked"]
    for result in meta.get("significance_results", []):
        p, alpha = float(result["p_holm"]), float(result["alpha"])
        if not math.isfinite(p) or not 0 < alpha < 1:
            fail(f"Consistency check failed for {fig['id']}: non-finite p or invalid alpha.", "validation")
        expected_mark = "ns" if not p < alpha else "***" if p < .001 else "**" if p < .01 else "*"
        if result.get("mark") != expected_mark or result.get("is_significant") != (p < alpha):
            fail(f"Consistency check failed for {fig['id']}: significance mark violates configured alpha.", "validation")
    if meta.get("significance_results"):
        checks += ["every Holm-adjusted significance mark independently gated by its configured alpha"]
    if chart in {"scatter", "line"} and fig.get("x_type") != "datetime":
        x_values = work[fig["x"]].astype(float).to_numpy()
        positive = x_values[x_values > 0]
        ratio = float(np.max(positive) / np.min(positive)) if len(positive) == len(x_values) and len(np.unique(positive)) >= 2 else None
        nonzero_abs = np.abs(x_values[x_values != 0])
        span_ratio = (float((np.max(x_values) - np.min(x_values)) / np.min(nonzero_abs))
                      if len(nonzero_abs) and np.max(x_values) > np.min(x_values) else None)
        threshold = float(fig.get("linear_x_dynamic_range_warning", 1e4))
        warning = meta.get("linear_x_readability")
        extreme_positive = ratio is not None and ratio >= threshold
        extreme_span = span_ratio is not None and span_ratio >= threshold ** 2
        if (extreme_positive or extreme_span) and not warning:
            fail(f"Consistency check failed for {fig['id']}: extreme x range was not flagged.", "validation")
        requested_scale = fig.get("x_scale", "linear")
        if requested_scale == "auto" and extreme_positive and x_transform.get("method") != "log10":
            fail(f"Consistency check failed for {fig['id']}: x_scale=auto did not select log10 for an extreme all-positive range.", "validation")
        if np.any(x_values <= 0) and x_transform.get("method") == "log10":
            fail(f"Consistency check failed for {fig['id']}: nonpositive x was silently log-transformed.", "validation")
        if warning:
            checks += ["x dynamic-range decision reconciled with unchanged finite source x values and the declared plotted coordinate"]
    return {"status": "passed", "checks": checks,
            "delivered_data_sha256": sha256_file(snapshot_path),
            "source_complete_case_rows": len(work)}


def caption_text(fig: dict, meta: dict, source: dict) -> str:
    chart_names = {"point": "Point summary", "bar": "Bar summary", "histogram": "Histogram",
                   "box": "Box plot", "violin": "Violin plot", "scatter": "Scatter plot",
                   "line": "Ordered line plot", "heatmap": "Heatmap"}
    lines = [f"# {fig.get('title', fig['id'])}", "",
             f"**合成/正式属性：** {fig.get('data_status', '由调用方在 result.json 中注明；本图仅反映指定源数据')}", "",
             f"{chart_names[fig['chart']]} `{fig['id']}` generated from `{Path(source['path']).name}` (SHA-256 `{source['sha256']}`).", ""]
    mappings = "; ".join(f"{k} = {v}" for k, v in meta["mappings"].items()) or "See specification."
    lines += [f"**Visual mappings.** {mappings}.", ""]
    units = meta.get("units") or {}
    lines += [f"**Axes and units.** x: {label_for(fig, 'x', meta) or 'not applicable'}; y: {label_for(fig, 'y') or meta['chart']}. "
              f"Declared units: {json.dumps(units, ensure_ascii=False)}. x transform: {meta.get('x_transform', {}).get('method', 'not applicable')}; "
              f"y transform: {meta['y_transform']['method']}.", ""]
    lines += [f"**Observations and cleaning.** {meta['rows_complete_case']} of {meta['rows_before_complete_case']} rows had complete and finite required fields; "
              f"{meta['rows_excluded_missing_required']} rows contained missing required fields and {meta['rows_excluded_nonfinite_required']} contained +/-inf required fields "
              f"({meta['rows_excluded_required_total']} unique excluded rows; overlap is possible). No imputation. "
              f"Every excluded row and its field-level reason is in `audit.json` under this figure's `excluded_records`. Any such exclusion makes delivery partial. "
              f"Aggregation: {meta.get('aggregation', 'none/raw values')}. n by category is in `{fig['id']}.data.csv`.", ""]
    if meta.get("line_n_by_group"):
        panel_text = "; ".join(
            f"{panel}: " + ", ".join(f"{group} n={n}" for group, n in groups.items())
            for panel, groups in meta["line_n_by_group"].items())
        lines += [f"**Line sample sizes by panel and group.** {panel_text}. "
                  f"Machine-readable mapping: {json.dumps(meta['line_n_by_group'], ensure_ascii=False)}; "
                  "per-time-point n is in the data snapshot.", ""]
    if meta.get("histogram_by_panel"):
        lines += ["**Histogram bins.** Every panel has its own bin edges, counts and n in "
                  "`audit.json` under `histogram_by_panel`; the delivered data snapshot contains the same per-panel bins.", ""]
    if meta.get("accessibility"):
        lines += [f"**Readable encoding.** {meta['accessibility']['non_color_redundancy']}", ""]
    if "error_definition" in meta:
        error_sentence = f"**Error definition.** {meta['error_definition']}."
        if fig["chart"] in {"point", "bar", "line"} and fig.get("error", "none") != "none":
            error_sentence += " Where n<2 makes variability undefined, a zero-length/non-visible error bar is used; n remains explicit in the data snapshot."
        lines += [error_sentence, ""]
    if meta.get("significance_results"):
        lines += ["**Statistical marks.** " + "; ".join(
            f"{r['a']} vs {r['b']}: {r['test']}, two-sided, n={r['n_a']}/{r['n_b']}, raw p={r['p_raw']:.6g}, Holm-adjusted p={r['p_holm']:.6g}, alpha={r['alpha']:.12g}, significant={str(r['is_significant']).lower()}, mark={r['mark']}"
            for r in meta["significance_results"]) + ". Strict rule: ns unless Holm-adjusted p < alpha (equality is ns); only then *** for p<0.001, ** for p<0.01, otherwise *.", ""]
        test_names = {r["test"] for r in meta["significance_results"]}
        if "welch_t" in test_names:
            lines += ["**Welch t-test assumptions and estimand.** The two-sided Welch test compares group means of independent observations and does not assume equal variances. "
                      "Its mean-based interpretation requires independent sampling and approximately normal within-group distributions, or sufficiently large samples for a central-limit approximation; "
                      "small-sample skew/outliers require scientific review and sensitivity analysis. The software computes the test but does not prove these assumptions.", ""]
        if "mannwhitney" in test_names:
            lines += ["**Mann–Whitney assumptions and estimand.** The two-sided Mann–Whitney U test uses ranks and requires independent observations. "
                      "Without similarly shaped group distributions it assesses rank/stochastic ordering rather than automatically establishing a median difference; "
                      "a location-shift or median interpretation additionally requires comparable distribution shapes. Ties and repeated/paired structure require scientific review.", ""]
        lines += ["**Multiple-comparison and causal scope.** Holm adjustment controls the family-wise error rate only across the comparisons explicitly configured for this figure; "
                  "it does not cover other figures, outcomes or unlisted analyses. Statistical marks do not establish causality.", ""]
    else:
        lines += ["**Statistical marks.** None; no significance test was requested or inferred.", ""]
    if fig["chart"] == "box":
        lines += ["Boxes show median and IQR; whiskers use Matplotlib's 1.5×IQR convention; raw points are overlaid when enabled.", ""]
    if fig["chart"] == "violin":
        kde_records = meta.get("violin_kde", [])
        eligible = [r for r in kde_records if r["kde_estimable"]]
        fallback = [r for r in kde_records if not r["kde_estimable"]]
        if eligible:
            lines += ["KDE violins with median and extrema are drawn only for " +
                      ", ".join(f"{r['panel']}/{r['category']} (n={r['n']})" for r in eligible) +
                      "; violin shape is not a sample-size encoding.", ""]
        if fallback:
            lines += ["**No-KDE fallback (partial).** No kernel density is claimed for " +
                      ", ".join(f"{r['panel']}/{r['category']} (n={r['n']}, unique={r['unique_values']})" for r in fallback) +
                      ". These groups are degraded to raw observations and a median line because n<2 or zero variance; raw points are forced for the affected panel. Structured warnings are in audit.json.", ""]
        if not fallback:
            lines += ["Raw points are overlaid when enabled.", ""]
    if meta.get("linear_x_readability"):
        warning = meta["linear_x_readability"]
        if warning.get("applied_x_transform") == "log10":
            transform = meta["x_transform"]
            lines += [f"**Extreme-x dynamic range; auto log10 applied.** Original x spans {warning['x_min']:.6g} to {warning['x_max']:.6g}; "
                      f"positive dynamic range={warning['positive_dynamic_range']:.6g}, threshold={warning['positive_ratio_threshold']:.6g}. "
                      f"The displayed coordinate is log10(original x), spanning {transform['plotted_x_min']:.6g} to {transform['plotted_x_max']:.6g}; "
                      "the original x column is unchanged and the delivered data snapshot also contains __plotted_x. "
                      f"{warning['recommendation']}", ""]
        else:
            lines += [f"**Linear-x readability warning.** x spans {warning['x_min']:.6g} to {warning['x_max']:.6g}; "
                      f"positive dynamic range={warning['positive_dynamic_range']}; nonpositive retained n={warning['nonpositive_retained_count']}. "
                      f"Requested x_scale={warning['requested_x_scale']}; applied transform=linear. {warning['recommendation']}", ""]
    if meta.get("color_scale"):
        n_location = meta.get("cell_n_snapshot", "audit.json complete-case n matrix")
        lines += [f"**Color scale.** {json.dumps(meta['color_scale'], ensure_ascii=False)}. Cell/complete-case n is recorded in {n_location}.", ""]
        expansion = meta["color_scale"].get("automatic_expansion")
        if expansion:
            lines += [f"**Constant matrix.** Every finite aggregated cell equals {expansion['constant_value']:.12g}. "
                      "The color limits were expanded symmetrically only to make the single color interpretable; values and cell counts were not changed, and the uniform color must not be read as a gradient.", ""]
    if meta.get("baseline_rationale") or fig.get("baseline_rationale"):
        lines += [f"**Baseline rationale.** {fig.get('baseline_rationale')}", ""]
    lines += ["**Reproduction.** Run `plotting_code.py` with `executed_spec.json` and the recorded source snapshot. "
              f"Export validation and environment are in `audit.json`; requested canvas was {meta['figure_canvas_inches'][0]} × {meta['figure_canvas_inches'][1]} inches before tight bounding-box export.", ""]
    limitations = fig.get("limitations") or "Observational patterns do not establish causality; interpret within the case task and data dictionary."
    lines += [f"**Limitations.** {limitations}", ""]
    return "\n".join(lines)


def normalize_export(spec: dict) -> dict:
    export = spec.get("export", {})
    formats = export.get("formats", ["png", "svg", "pdf"])
    if not isinstance(formats, list) or not formats or any(f not in {"png", "svg", "pdf"} for f in formats):
        fail("export.formats must be a non-empty subset of png/svg/pdf.", "schema")
    dpi = int(export.get("dpi", 300))
    if dpi < 300:
        fail("export.dpi must be >= 300.", "schema")
    width, height = float(export.get("width_in", 7.2)), float(export.get("height_in", 4.8))
    if not (2 <= width <= 30 and 2 <= height <= 30):
        fail("Canvas width/height must each be 2-30 inches.", "schema")
    return {"formats": formats, "dpi": dpi, "width_in": width, "height_in": height,
            "font_family": export.get("font_family", ["DejaVu Sans"]),
            "strict_fonts": bool(export.get("strict_fonts", False)),
            "font_size": max(8, float(export.get("font_size", 9))),
            "tick_size": max(7, float(export.get("tick_size", 8))),
            "title_size": max(9, float(export.get("title_size", 11))),
            "svg_hashsalt": SVG_HASH_SALT}


def run(input_path: Path, spec_path: Path, output_dir: Path, query: str | None) -> dict:
    # Initialize provenance before font resolution and plotting. Any failure,
    # including strict-font rejection, gets a best-effort failed audit.
    audit = {"tool": "audited-scientific-plot", "version": VERSION, "status": "running",
             "case_id": None, "input_path": str(input_path), "spec_path": str(spec_path),
             "figures": [], "warnings": [], "partial_reasons": [],
             "environment": {"python": sys.version, "platform": platform.platform(),
                             "numpy": np.__version__, "pandas": pd.__version__,
                             "scipy": stats.__name__ + " " + __import__("scipy").__version__,
                             "matplotlib": matplotlib.__version__, "Pillow": Image.__version__}}
    try:
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
        except PermissionError as exc:
            fail(f"Cannot create output directory: {exc}", "permission")
        spec = load_spec(spec_path)
        audit["case_id"] = spec.get("case_id")
        audit["spec_sha256"] = sha256_file(spec_path)
        export = normalize_export(spec)
        audit["export_configuration"] = export
        df, source = load_data(input_path, query)
        audit["source"] = source
        df, cleaning = apply_cleaning(df, spec)
        audit["cleaning"] = cleaning
        if cleaning.get("missing_or_nonfinite_record_count", 0):
            count = cleaning["missing_or_nonfinite_record_count"]
            audit["warnings"].append({"code": "input_missing_or_nonfinite_detected", "record_count": count,
                                      "records": "audit.json:cleaning.missing_or_nonfinite_records",
                                      "dispositions": "audit.json:figures[].excluded_records",
                                      "message": "NaN and +/-inf are never silently accepted; affected figures are partial or the run is failed."})
            audit["partial_reasons"].append(f"Input contains {count} source record(s) with missing/non-finite cells; required-field exclusions and unused-field retention are audited per record.")
        if df.empty:
            fail("Zero rows remain after declared filters/deduplication.", "empty")
        all_text = [str(c) for c in df.columns]
        for fig in spec["figures"]:
            # Check only text that can be rendered in the canvas, not caption-only
            # limitations/provenance prose which need not exist in the figure font.
            for key in ("title", "x_label", "y_label", "x", "y", "value", "group", "facet"):
                if isinstance(fig.get(key), str):
                    all_text.append(fig[key])
            units = fig.get("units", {})
            if isinstance(units, dict):
                all_text.extend(str(v) for v in units.values())
            for key in ("x", "group", "facet"):
                col = fig.get(key)
                if col in df.columns and (key != "x" or fig.get("chart") not in {"histogram", "scatter", "line"}):
                    all_text.extend(df[col].dropna().astype(str).unique().tolist())
            if fig.get("chart") == "heatmap":
                if fig.get("mode", "correlation") == "matrix" and fig.get("y") in df.columns:
                    all_text.extend(df[fig["y"]].dropna().astype(str).unique().tolist())
                all_text.extend(str(c) for c in fig.get("columns", []))
        try:
            font = resolve_font(export, all_text)
        except PlotError as exc:
            if hasattr(exc, "font_audit"):
                audit["font"] = exc.font_audit
            raise
        audit["font"] = font
        if font["warning"]:
            audit["warnings"].append(font["warning"])
            audit["partial_reasons"].append("Unresolved non-ASCII glyphs may appear as boxes, blank/missing characters, or an entirely invisible text line; figures are not publication-complete. Install a covering font, rerun in strict mode, and inspect rendered output.")
        plt.rcParams.update({"font.family": font["selected"], "font.size": export["font_size"],
                             "axes.linewidth": .8, "pdf.fonttype": 42, "ps.fonttype": 42,
                             "svg.fonttype": "none", "svg.hashsalt": SVG_HASH_SALT,
                             "savefig.dpi": export["dpi"], "axes.unicode_minus": False})
        source_hash, spec_hash = source["sha256"], audit["spec_sha256"]
        snapshot = output_dir / ("source_snapshot" + input_path.suffix.lower())
        cleaned_path = output_dir / "cleaned_table.csv"
        try:
            df.to_csv(cleaned_path, index=False, encoding="utf-8")
            if input_path.resolve() != snapshot.resolve():
                shutil.copyfile(input_path, snapshot)
            shutil.copyfile(spec_path, output_dir / "executed_spec.json")
            shutil.copyfile(Path(__file__), output_dir / "plotting_code.py")
        except PermissionError as exc:
            fail(f"Permission denied preserving source/spec/code: {exc}", "permission")
        if sha256_file(snapshot) != source_hash or sha256_file(output_dir / "executed_spec.json") != spec_hash:
            fail("Source or specification snapshot hash differs from the executed input.", "validation")
        audit.update({"source_snapshot": snapshot.name,
                      "cleaned_table": {"path": cleaned_path.name, "rows": len(df),
                                        "sha256": sha256_file(cleaned_path)}})
        for fig in spec["figures"]:
            try:
                work, meta = prepare_figure_data(df, fig)
            except PlotError as exc:
                if hasattr(exc, "figure_audit"):
                    failed_meta = exc.figure_audit
                    audit["figures"].append({"id": fig["id"], "title": fig.get("title"), **failed_meta})
                raise
            figure_audit = plot_one(work, fig, meta, export, output_dir, source_hash, spec_hash)
            if figure_audit.get("excluded_records"):
                count = len(figure_audit["excluded_records"])
                warning = {"code": "required_rows_excluded", "figure_id": fig["id"],
                           "record_count": count, "records": f"audit.json:figures[{fig['id']}].excluded_records",
                           "action": "complete_finite_required_rows_only", "status_effect": "partial"}
                figure_audit["warnings"].append(warning)
            for warning in figure_audit.get("warnings", []):
                audit["warnings"].append(warning)
            if figure_audit.get("status") == "partial":
                reason = f"Figure {fig['id']} is partial: "
                details = []
                if figure_audit.get("excluded_records"):
                    details.append(f"{len(figure_audit['excluded_records'])} missing/non-finite required-field row(s) excluded")
                if any(w.get("code") == "violin_kde_unavailable" for w in figure_audit.get("warnings", [])):
                    details.append("one or more groups lack an estimable KDE and use the no-KDE raw-point/median fallback")
                audit["partial_reasons"].append(reason + "; ".join(details or ["see structured figure warnings"]))
            figure_audit["consistency_check"] = consistency_check(
                work, fig, figure_audit, output_dir / figure_audit["data_snapshot"])
            caption = caption_text(fig, figure_audit, source)
            caption_path = output_dir / f"{fig['id']}.caption.md"
            caption_path.write_text(caption, encoding="utf-8")
            figure_audit["caption"] = caption_path.name
            figure_audit["caption_sha256"] = sha256_file(caption_path)
            audit["figures"].append({"id": fig["id"], "title": fig.get("title"), **figure_audit})
            json_dump(output_dir / "audit.json", audit)  # honest running checkpoint
        delivery_status = "partial" if audit["partial_reasons"] else "success"
        audit["status"] = delivery_status
        audit["completed_utc"] = datetime.now(timezone.utc).isoformat()
        audit["validation"] = {"all_requested_exports_checked": True,
                               "png_checked_with_pillow": True,
                               "svg_root_and_text_checked": True,
                               "svg_fixed_hashsalt": SVG_HASH_SALT,
                               "pdf_header_and_eof_checked": True,
                               "data_snapshots_written": True,
                               "source_snapshot_hash_matches": True,
                               "source_to_figure_data_consistency": "passed for every figure",
                               "nonfinite_required_value_policy": "NaN and +/-inf row-level exclusions reconciled; any exclusion forces partial",
                               "significance_alpha_gate": "p_holm < alpha required before any star; checked for every comparison",
                               "violin_kde_eligibility": "n>=2 and nonzero range required; no-KDE fallbacks force partial",
                               "constant_matrix_scale": "automatic symmetric expansion audited when both limits are omitted",
                               "x_scale_auto_policy": "Only extreme all-positive numeric scatter/line x uses log10; original x is retained. Nonpositive extreme x stays linear with a structured warning.",
                               "publication_font_check": ("failed_unresolved_glyphs" if font["unresolved_non_ascii_glyphs"]
                                                          else "passed_for_collected_canvas_text"),
                               "scope": "Structural and source-data checks do not replace visual, scientific-assumption, or final-size review."}
        json_dump(output_dir / "audit.json", audit)
        json_dump(output_dir / "manifest.json", {"case_id": spec.get("case_id"), "status": delivery_status,
                  "partial_reasons": audit["partial_reasons"],
                  "figures": [{"id": f["id"], "status": f.get("status", "success"),
                               "warnings": f.get("warnings", []), "exports": f["exports"], "caption": f["caption"],
                               "data": f["data_snapshot"]} for f in audit["figures"]],
                  "audit": "audit.json", "spec": "executed_spec.json", "code": "plotting_code.py",
                  "source_snapshot": snapshot.name, "cleaned_table": cleaned_path.name})
        return audit
    except Exception as exc:
        audit["status"] = "failed"
        audit["failure"] = {"type": type(exc).__name__, "message": str(exc),
                            "kind": exc.kind if isinstance(exc, PlotError) else "internal",
                            "exit_code": EXIT_CODES.get(exc.kind, 1) if isinstance(exc, PlotError) else EXIT_CODES["internal"]}
        try:
            if output_dir.is_dir():
                audit["partial_artifacts"] = sorted(p.name for p in output_dir.iterdir()
                                                     if p.name != "audit.json")
            output_dir.mkdir(parents=True, exist_ok=True)
            json_dump(output_dir / "audit.json", audit)
        except Exception as audit_exc:
            print(f"WARNING: best-effort failed audit could not be written: {audit_exc}", file=sys.stderr)
        raise


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="CSV/TSV/JSON/SQLite source")
    parser.add_argument("--spec", required=True, type=Path, help="Explicit UTF-8 JSON plotting specification")
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--query", help="Read-only SELECT/WITH query, required for SQLite")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        audit = run(args.input, args.spec, args.output_dir, args.query)
        if audit["status"] == "partial":
            print(f"PARTIAL: figures written to {args.output_dir.resolve()}, with declared data/font/KDE limitations; see audit.json partial_reasons")
        else:
            print(f"SUCCESS: audited figures written to {args.output_dir.resolve()}")
        return 0
    except PlotError as exc:
        print(f"ERROR[{exc.kind}]: {exc}", file=sys.stderr)
        return EXIT_CODES.get(exc.kind, 1)
    except PermissionError as exc:
        print(f"ERROR[permission]: {exc}", file=sys.stderr)
        return EXIT_CODES["permission"]
    except Exception as exc:
        print(f"ERROR[internal]: {type(exc).__name__}: {exc}", file=sys.stderr)
        if os.environ.get("PLOT_DEBUG") == "1":
            traceback.print_exc()
        return EXIT_CODES["internal"]


if __name__ == "__main__":
    sys.exit(main())
