#!/usr/bin/env python3
"""Deterministic, field-level cleaning for published aggregate transcriptions.

Standard library only. Source files are opened read-only and outputs are written to
an empty directory. Exit 0 means completed (QC flags may remain); exit 2 means
partial output with unresolved items; other nonzero exits indicate failure.
"""
from __future__ import annotations

import argparse
import codecs
import csv
import datetime as dt
import decimal
import hashlib
import io
import json
import math
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import traceback
from collections import OrderedDict
from decimal import Decimal, localcontext
from fractions import Fraction
from typing import Any, Iterable

TOOL_VERSION = "1.0.3"
AUDIT_FIELDS = [
    "record_id", "row_number", "source_location", "column", "original_value",
    "cleaned_value", "action", "reason", "status", "rule_source",
    "included_in_output", "qualifier", "detection_limit", "target_unit",
    "roundtrip_verified",
]


class CleanFailure(Exception):
    def __init__(self, code: str, message: str, exit_code: int = 1, details: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code
        self.details = details


def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key: {key!r}")
        result[key] = value
    return result


def json_loads(text: str) -> Any:
    return json.loads(
        text, parse_float=Decimal, parse_int=Decimal,
        object_pairs_hook=reject_duplicate_keys,
    )


def decimal_text(value: Decimal) -> str:
    """Exact JSON/CSV number text without context rounding or huge cosmetic zeros."""
    sign, digits, exponent = value.as_tuple()
    # Arithmetic with a large alignment precision can leave a million trailing
    # coefficient zeros.  Strip them directly in the tuple only for very large
    # coefficients; this is exact, does not invoke a 28-digit default context,
    # and leaves ordinary representations such as 1.2300 untouched.
    if len(digits) > 10000:
        keep = len(digits)
        while keep > 1 and digits[keep - 1] == 0:
            keep -= 1
        if keep != len(digits):
            value = Decimal((sign, digits[:keep], exponent + len(digits) - keep))
    # Scientific notation is a JSON number too and avoids expanding extreme
    # negative exponents into gigabytes of leading zeroes.
    return str(value)


def json_dumps(value: Any, *, indent: int | None = 2) -> str:
    """JSON serializer retaining Decimal values as JSON numbers, not floats/strings."""
    if indent is None:
        separator = ","
        colon = ":"
    else:
        separator = ",\n"
        colon = ": "

    def encode(obj: Any, level: int) -> str:
        pad = "" if indent is None else " " * (indent * level)
        child_pad = "" if indent is None else " " * (indent * (level + 1))
        if obj is None:
            return "null"
        if obj is True:
            return "true"
        if obj is False:
            return "false"
        if isinstance(obj, Decimal):
            if not obj.is_finite():
                raise ValueError("non-finite Decimal is not valid JSON")
            return decimal_text(obj)
        if isinstance(obj, int):
            return str(obj)
        if isinstance(obj, float):
            if not math.isfinite(obj):
                raise ValueError("non-finite float is not valid JSON")
            return json.dumps(obj, allow_nan=False)
        if isinstance(obj, str):
            return json.dumps(obj, ensure_ascii=False)
        if isinstance(obj, (list, tuple)):
            if not obj:
                return "[]"
            body = separator.join(child_pad + encode(v, level + 1) for v in obj)
            closing = ("\n" + pad if indent is not None else "") + "]"
            return "[" + ("\n" if indent is not None else "") + body + closing
        if isinstance(obj, dict):
            if not obj:
                return "{}"
            items = []
            for key, val in obj.items():
                if not isinstance(key, str):
                    raise TypeError("JSON object keys must be strings")
                items.append(child_pad + json.dumps(key, ensure_ascii=False) + colon + encode(val, level + 1))
            closing = ("\n" + pad if indent is not None else "") + "}"
            return "{" + ("\n" if indent is not None else "") + separator.join(items) + closing
        raise TypeError(f"unsupported JSON value: {type(obj).__name__}")

    return encode(value, 0) + ("\n" if indent is not None else "")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def to_text(value: Any) -> str:
    if value is None:
        return ""
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, Decimal):
        return decimal_text(value)
    if isinstance(value, (dict, list, tuple)):
        return json_dumps(value, indent=None).rstrip("\n")
    return str(value)


def write_text_new(path: Path, text: str) -> None:
    with path.open("x", encoding="utf-8", newline="") as handle:
        handle.write(text)


def write_json_new(path: Path, value: Any) -> None:
    write_text_new(path, json_dumps(value))


def write_csv_new(path: Path, fields: list[str], rows: Iterable[dict[str, Any]]) -> None:
    with path.open("x", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="raise", lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({field: to_text(row.get(field)) for field in fields})


def unique_issue(issues: list[dict[str, Any]], issue: dict[str, Any]) -> None:
    if issue not in issues:
        issues.append(issue)


def decimal_fraction(value: Decimal) -> Fraction:
    return Fraction(value)


def normalize_decimal_places(value: Any, column: str) -> int:
    """Accept JSON integers parsed as Decimal, but never bool/fractional values."""
    if isinstance(value, bool):
        valid = False
    elif isinstance(value, int):
        valid = True
    elif isinstance(value, Decimal):
        valid = value.is_finite() and value == value.to_integral_value()
    else:
        valid = False
    if not valid:
        raise CleanFailure("invalid_rules", f"decimal_places for {column} must be a nonnegative integer")
    places = int(value)
    if places < 0:
        raise CleanFailure("invalid_rules", f"decimal_places for {column} must be a nonnegative integer")
    return places


def normalize_numeric_text(text: str, rule: dict[str, Any]) -> str:
    thousands = rule.get("thousands_separator")
    decimal_separator = rule.get("decimal_separator", ".")
    if thousands is not None and thousands == decimal_separator:
        raise CleanFailure("invalid_rule", "thousands_separator and decimal_separator must differ")
    if thousands:
        text = text.replace(str(thousands), "")
    if decimal_separator != ".":
        text = text.replace(str(decimal_separator), ".")
    return text


def parse_decimal(value: Any, rule: dict[str, Any]) -> Decimal:
    if isinstance(value, bool) or isinstance(value, (dict, list, tuple)) or value is None:
        raise ValueError("not a scalar number")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("non-finite number")
        result = Decimal(str(value))
    elif isinstance(value, str):
        text = normalize_numeric_text(value.strip(), rule)
        if not text:
            raise ValueError("empty numeric value")
        result = Decimal(text)
    else:
        raise ValueError(f"unsupported numeric type {type(value).__name__}")
    if not result.is_finite():
        raise ValueError("non-finite number")
    return result


def token_lookup(value: Any, tokens: Iterable[Any]) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        folded = value.strip().casefold()
        return folded in {str(token).strip().casefold() for token in tokens}
    return any(value == token or to_text(value) == str(token) for token in tokens)


class Processor:
    def __init__(self, args: argparse.Namespace, output_dir: Path):
        self.args = args
        self.output_dir = output_dir
        self.input_path = Path(args.input).resolve()
        self.rules_path = Path(args.rules).resolve()
        self.input_bytes = b""
        self.input_sha = ""
        self.rules_sha = ""
        self.warnings: list[dict[str, Any]] = []
        self.unresolved: list[dict[str, Any]] = []
        self.review_items: list[dict[str, Any]] = []
        self.row_events: list[dict[str, Any]] = []
        self.audit: list[dict[str, Any]] = []
        self.encoding = ""
        self.input_format = ""
        self.columns: list[str] = []
        self.records: list[dict[str, Any]] = []
        self.original_records: list[dict[str, Any]] = []
        self.audit_by_row_col: dict[tuple[int, str], dict[str, Any]] = {}
        self.excluded_rows: set[int] = set()
        self.row_issues: dict[int, list[str]] = {}
        self.exact_group_count = 0
        self.exact_duplicate_rows = 0
        self.business_conflict_groups = 0
        self.business_conflict_rows = 0
        self.duplicate_rows: list[dict[str, Any]] = []
        self.unit_conversions = 0
        self.roundtrip_failures = 0
        self.snapshot_name = ""

    def add_row_issue(self, row_number: int, issue: str) -> None:
        values = self.row_issues.setdefault(row_number, [])
        if issue not in values:
            values.append(issue)

    def load_rules(self) -> dict[str, Any]:
        raw = self.rules_path.read_bytes()
        self.rules_sha = sha256_bytes(raw)
        try:
            text = raw.decode("utf-8-sig")
            rules = json_loads(text)
        except (UnicodeError, ValueError) as exc:
            raise CleanFailure("invalid_rules", f"cannot parse rules JSON: {exc}") from exc
        if not isinstance(rules, dict):
            raise CleanFailure("invalid_rules", "rules root must be an object")

        def ensure_keys(obj: Any, allowed: set[str], where: str) -> None:
            if not isinstance(obj, dict):
                raise CleanFailure("invalid_rules", f"{where} must be an object")
            unknown = sorted(set(obj) - allowed)
            if unknown:
                raise CleanFailure("invalid_rules", f"unknown key(s) at {where}: {', '.join(unknown)}")

        for lossy in ("impute", "imputation", "fill_missing", "cap_outliers"):
            if lossy in rules:
                raise CleanFailure("invalid_rules", f"unsupported lossy operation: {lossy}")
        ensure_keys(rules, {"version", "input", "record_id_column", "missing_tokens", "columns", "duplicates"}, "root")
        ensure_keys(rules.get("input", {}), {"format", "encoding", "delimiter", "records_path", "table"}, "input")
        if str(rules.get("version", "1")) != "1":
            raise CleanFailure("invalid_rules", "only rules version '1' is supported")
        columns = rules.get("columns", {})
        if not isinstance(columns, dict):
            raise CleanFailure("invalid_rules", "columns must be an object")
        column_keys = {
            "type", "missing_tokens", "sentinels", "not_detected_tokens", "below_detection_limit_tokens",
            "below_detection_limit_prefixes", "invalid_action", "out_of_range_action", "valid_range", "unit",
            "thousands_separator", "decimal_separator", "input_formats", "output_format", "assume_timezone",
            "require_timezone", "allowed_values", "normalize",
        }
        for name, rule in columns.items():
            ensure_keys(rule, column_keys, f"columns.{name}")
            if not isinstance(rule, dict):
                raise CleanFailure("invalid_rules", f"column rule {name!r} must be an object")
            if rule.get("type", "string") not in {"string", "number", "date", "datetime"}:
                raise CleanFailure("invalid_rules", f"unsupported type for {name!r}")
            if "unit" in rule and rule.get("type") != "number":
                raise CleanFailure("invalid_rules", f"unit rule on non-number column {name!r}")
            unit = rule.get("unit", {})
            ensure_keys(unit, {"target", "to", "column", "source", "from", "factor", "offset", "mapping", "decimal_places"}, f"columns.{name}.unit")
            if "decimal_places" in unit:
                unit["decimal_places"] = normalize_decimal_places(unit["decimal_places"], name)
            ensure_keys(rule.get("valid_range", {}), {"min", "max", "min_inclusive", "max_inclusive"}, f"columns.{name}.valid_range")
            ensure_keys(rule.get("normalize", {}), {"trim", "casefold"}, f"columns.{name}.normalize")
            sentinels = rule.get("sentinels", {})
            if not isinstance(sentinels, (dict, list)):
                raise CleanFailure("invalid_rules", f"sentinels for {name} must be an object or list")
            if isinstance(sentinels, dict) and any(value != "sentinel_missing" for value in sentinels.values()):
                raise CleanFailure("invalid_rules", f"sentinel meaning for {name} must be sentinel_missing")
            mapping = unit.get("mapping", {})
            if not isinstance(mapping, dict):
                raise CleanFailure("invalid_rules", f"unit mapping for {name} must be an object")
            for unit_name, spec in mapping.items():
                if isinstance(spec, dict):
                    ensure_keys(spec, {"factor", "offset"}, f"columns.{name}.unit.mapping.{unit_name}")
            if unit.get("column") in columns:
                raise CleanFailure(
                    "invalid_rules",
                    f"unit column {unit.get('column')!r} cannot have a separate column rule",
                )
            if rule.get("invalid_action", "null") not in {"null", "keep"}:
                raise CleanFailure("invalid_rules", f"invalid_action for {name!r} must be null or keep")
            if rule.get("out_of_range_action", "flag_keep") not in {"flag_keep", "flag_null"}:
                raise CleanFailure("invalid_rules", f"out_of_range_action for {name!r} is invalid")
        duplicates = rules.get("duplicates", {})
        ensure_keys(duplicates, {"exact_action", "business_key", "key_normalization"}, "duplicates")
        ensure_keys(duplicates.get("key_normalization", {}), {"trim", "casefold"}, "duplicates.key_normalization")
        if duplicates.get("exact_action", "flag") not in {"flag", "exclude"}:
            raise CleanFailure("invalid_rules", "duplicates.exact_action must be flag or exclude")
        return rules

    def snapshot_inputs(self) -> None:
        self.input_bytes = self.input_path.read_bytes()
        self.input_sha = sha256_bytes(self.input_bytes)
        suffix = self.input_path.suffix if self.input_path.suffix else ".bin"
        self.snapshot_name = "input_snapshot" + suffix
        snapshot = self.output_dir / self.snapshot_name
        with snapshot.open("xb") as handle:
            handle.write(self.input_bytes)
        if sha256_file(snapshot) != self.input_sha:
            raise CleanFailure("snapshot_mismatch", "input snapshot SHA-256 differs from source")
        shutil.copyfile(self.rules_path, self.output_dir / "rules_snapshot.json")
        if sha256_file(self.output_dir / "rules_snapshot.json") != self.rules_sha:
            raise CleanFailure("snapshot_mismatch", "rules snapshot SHA-256 differs from source")

    def decode_input(self, rules: dict[str, Any]) -> str:
        requested = self.args.encoding or rules.get("input", {}).get("encoding", "utf-8-sig")
        candidates: list[str]
        if str(requested).lower() == "auto":
            if self.input_bytes.startswith(codecs.BOM_UTF16_LE) or self.input_bytes.startswith(codecs.BOM_UTF16_BE):
                candidates = ["utf-16"]
            elif self.input_bytes.startswith(codecs.BOM_UTF8):
                candidates = ["utf-8-sig"]
            else:
                candidates = ["utf-8"]
        else:
            candidates = [str(requested)]
        errors = []
        for encoding in candidates:
            try:
                codecs.lookup(encoding)
                text = self.input_bytes.decode(encoding, errors="strict")
                self.encoding = encoding
                return text
            except (LookupError, UnicodeError) as exc:
                errors.append(f"{encoding}: {exc}")
        raise CleanFailure(
            "encoding_failure",
            "input did not decode strictly; no legacy encoding was guessed. "
            "Set input.encoding explicitly after checking the data dictionary. " + "; ".join(errors),
        )

    def detect_format(self, rules: dict[str, Any]) -> str:
        fmt = self.args.format or rules.get("input", {}).get("format")
        if not fmt:
            suffix = self.input_path.suffix.lower()
            fmt = {".csv": "csv", ".tsv": "tsv", ".json": "json", ".sqlite": "sqlite", ".db": "sqlite"}.get(suffix)
        if fmt not in {"csv", "tsv", "json", "sqlite"}:
            raise CleanFailure("unknown_format", "format must be csv, tsv, json, or sqlite (use --format)")
        self.input_format = str(fmt)
        return self.input_format

    def load_records(self, rules: dict[str, Any]) -> None:
        fmt = self.detect_format(rules)
        if fmt == "sqlite":
            self.load_sqlite(rules)
        else:
            text = self.decode_input(rules)
            if fmt == "json":
                self.load_json(text, rules)
            else:
                self.load_delimited(text, rules, fmt)
        # Every input format shares the same empty-schema/zero-record state machine.
        if not self.columns:
            raise CleanFailure("empty_table", "input has no columns", exit_code=3)
        if not self.original_records:
            raise CleanFailure("empty_table", "input has a header/schema but zero records", exit_code=3)

    def load_delimited(self, text: str, rules: dict[str, Any], fmt: str) -> None:
        input_rule = rules.get("input", {})
        delimiter = input_rule.get("delimiter", "\t" if fmt == "tsv" else ",")
        if delimiter == "auto":
            try:
                delimiter = csv.Sniffer().sniff(text[:65536], delimiters=[",", "\t", ";", "|"]).delimiter
                self.warnings.append({"code": "delimiter_detected", "delimiter": delimiter})
            except csv.Error as exc:
                raise CleanFailure("delimiter_failure", f"could not detect delimiter: {exc}") from exc
        if not isinstance(delimiter, str) or len(delimiter) != 1:
            raise CleanFailure("invalid_rule", "CSV delimiter must be one character")
        try:
            reader = csv.DictReader(
                io.StringIO(text, newline=""), delimiter=delimiter,
                restkey="__extra_fields__", restval=None, strict=True,
            )
            headers = reader.fieldnames
            if not headers:
                raise CleanFailure("empty_table", "input has no header", exit_code=3)
            if len(headers) != len(set(headers)) or any(h is None or h == "" for h in headers):
                raise CleanFailure("invalid_header", "column names must be nonempty and unique")
            if "__extra_fields__" in headers:
                raise CleanFailure("invalid_header", "reserved column name __extra_fields__")
            self.columns = list(headers)
            for index, row in enumerate(reader, start=1):
                extras = row.pop("__extra_fields__", None)
                if extras:
                    issue = {"code": "row_width_mismatch", "row": index, "extra_fields": to_text(extras)}
                    unique_issue(self.unresolved, issue)
                    self.add_row_issue(index, "row_width_mismatch")
                self.original_records.append(dict(row))
        except csv.Error as exc:
            raise CleanFailure("corrupt_delimited_file", f"CSV/TSV parser failed: {exc}") from exc

    def load_json(self, text: str, rules: dict[str, Any]) -> None:
        try:
            root = json_loads(text)
        except (ValueError, decimal.InvalidOperation) as exc:
            raise CleanFailure("corrupt_json", f"JSON parser failed: {exc}") from exc
        records_path = rules.get("input", {}).get("records_path")
        current = root
        if records_path:
            for part in str(records_path).split("."):
                if not isinstance(current, dict) or part not in current:
                    raise CleanFailure("json_path_missing", f"records_path not found: {records_path}")
                current = current[part]
        elif isinstance(root, dict) and isinstance(root.get("records"), list):
            current = root["records"]
        if not isinstance(current, list):
            raise CleanFailure("invalid_json_records", "JSON input must be a list or records_path must select a list")
        seen: OrderedDict[str, None] = OrderedDict()
        for index, row in enumerate(current, start=1):
            if not isinstance(row, dict):
                raise CleanFailure("invalid_json_record", f"record {index} is not an object")
            self.original_records.append(dict(row))
            for key in row:
                seen.setdefault(str(key), None)
        self.columns = list(seen)

    def load_sqlite(self, rules: dict[str, Any]) -> None:
        table = self.args.table or rules.get("input", {}).get("table")
        if not table or not isinstance(table, str):
            raise CleanFailure("sqlite_table_required", "provide --table or input.table for SQLite")
        self.encoding = "not applicable (SQLite typed storage)"
        uri = self.input_path.as_uri() + "?mode=ro"
        try:
            connection = sqlite3.connect(uri, uri=True)
            connection.execute("PRAGMA query_only=ON")
            exists = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone()
            if not exists:
                raise CleanFailure("sqlite_table_missing", f"table not found: {table}")
            safe_name = '"' + table.replace('"', '""') + '"'
            cursor = connection.execute(f"SELECT * FROM {safe_name}")
            headers = [item[0] for item in cursor.description]
            if len(headers) != len(set(headers)):
                raise CleanFailure("invalid_header", "SQLite result contains duplicate column names")
            self.columns = headers
            for values in cursor:
                self.original_records.append(dict(zip(headers, values)))
            connection.close()
        except sqlite3.Error as exc:
            raise CleanFailure("sqlite_failure", f"read-only SQLite query failed: {exc}") from exc

    def validate_columns(self, rules: dict[str, Any]) -> None:
        for name in rules.get("columns", {}):
            if name not in self.columns:
                raise CleanFailure("rule_column_missing", f"rule column not present in input: {name}")
        key_columns = rules.get("duplicates", {}).get("business_key", [])
        if not isinstance(key_columns, list) or not all(isinstance(item, str) for item in key_columns):
            raise CleanFailure("invalid_rules", "duplicates.business_key must be a list of column names")
        for name in key_columns:
            if name not in self.columns:
                raise CleanFailure("rule_column_missing", f"business key column not present: {name}")
        record_id_column = rules.get("record_id_column")
        if record_id_column and record_id_column not in self.columns:
            raise CleanFailure("rule_column_missing", f"record_id_column not present: {record_id_column}")

    def base_audit(self, row_number: int, record_id: str, column: str, original: Any) -> dict[str, Any]:
        location = f"record {row_number}" if self.input_format in {"json", "sqlite"} else f"data row {row_number}"
        return {
            "record_id": record_id, "row_number": row_number, "source_location": location,
            "column": column, "original_value": original, "cleaned_value": None,
            "action": "", "reason": "", "status": "", "rule_source": "",
            "included_in_output": True, "qualifier": "", "detection_limit": None,
            "target_unit": "", "roundtrip_verified": "",
        }

    def finish_audit(self, audit: dict[str, Any], cleaned: Any, action: str, reason: str,
                     status: str, source: str) -> Any:
        audit.update({
            "cleaned_value": cleaned, "action": action, "reason": reason,
            "status": status, "rule_source": source,
        })
        return cleaned

    def missing_result(self, value: Any, rule: dict[str, Any], global_missing: list[Any]) -> tuple[str, str] | None:
        if value is None:
            return "missing_blank", "JSON/SQLite null or absent field"
        missing_tokens = list(global_missing) + list(rule.get("missing_tokens", []))
        if isinstance(value, str) and not value.strip():
            return "missing_blank", "empty or whitespace-only source field"
        if token_lookup(value, missing_tokens):
            return "missing_blank", "explicit configured missing token"
        sentinel = rule.get("sentinels", {})
        if isinstance(sentinel, list):
            sentinel = {str(item): "sentinel_missing" for item in sentinel}
        if isinstance(sentinel, dict):
            for token, meaning in sentinel.items():
                if token_lookup(value, [token]):
                    return str(meaning), f"configured sentinel {token!r}; no value imputed"
        if token_lookup(value, rule.get("not_detected_tokens", [])):
            return "not_detected", "configured not-detected token; distinct from numeric zero"
        return None

    def convert_unit(self, value: Decimal, unit_rule: dict[str, Any], row: dict[str, Any],
                     row_number: int, column: str) -> tuple[Decimal, str, str, bool]:
        target = unit_rule.get("target", unit_rule.get("to"))
        if not target:
            raise CleanFailure("invalid_rules", f"columns.{column}.unit.target is required")
        mapping = unit_rule.get("mapping")
        offset: Any = unit_rule.get("offset", "0")
        factor: Any = unit_rule.get("factor", "1")
        source = unit_rule.get("source", unit_rule.get("from"))
        unit_column = unit_rule.get("column")
        if mapping is not None:
            if not isinstance(mapping, dict):
                raise CleanFailure("invalid_rules", f"unit mapping for {column} must be an object")
            if unit_column:
                source = row.get(unit_column)
            if source is None or str(source).strip() not in mapping:
                issue = {
                    "code": "unknown_unit", "row": row_number, "column": column,
                    "unit": None if source is None else str(source),
                }
                unique_issue(self.unresolved, issue)
                raise ValueError("unknown unit")
            source = str(source).strip()
            spec = mapping[source]
            if isinstance(spec, dict):
                factor = spec.get("factor", "1")
                offset = spec.get("offset", "0")
            else:
                factor = spec
                offset = "0"
        try:
            factor_decimal = parse_decimal(factor, {})
            offset_decimal = parse_decimal(offset, {})
        except (ValueError, decimal.InvalidOperation) as exc:
            raise CleanFailure("invalid_rules", f"invalid unit factor/offset for {column}") from exc
        if factor_decimal == 0:
            raise CleanFailure("invalid_rules", f"unit factor for {column} cannot be zero")
        # Multiplication needs room for both coefficients. Addition can additionally
        # need every digit between the highest and lowest decimal positions, including
        # a long offset's integer/fractional sides. Derive that span before calculating
        # so an unrounded, exactly representable finite decimal is never pre-truncated.
        value_digits = len(value.as_tuple().digits)
        factor_digits = len(factor_decimal.as_tuple().digits)
        product_exponent = value.as_tuple().exponent + factor_decimal.as_tuple().exponent
        lowest_exponent = min(product_exponent, offset_decimal.as_tuple().exponent)
        product_adjusted_upper = value.adjusted() + factor_decimal.adjusted() + 1
        highest_position = max(product_adjusted_upper, offset_decimal.adjusted())
        addition_span = highest_position - lowest_exponent + 1
        precision = max(80, value_digits + factor_digits, addition_span) + 2
        places = unit_rule.get("decimal_places")
        if places is not None:
            places = normalize_decimal_places(places, column)
            precision = max(precision, highest_position + places + 2)
        # Precision alone is insufficient: Decimal's default Emax/Emin overflow or
        # underflow finite values such as 1E+1000000 even for an identity conversion.
        # Size both exponent bounds for this operation, while rejecting values outside
        # the implementation's representable Decimal range instead of silently nulling.
        required_emax = max(999999, highest_position + 2)
        required_emin = min(-999999, lowest_exponent - precision - 2)
        if precision > decimal.MAX_PREC or required_emax > decimal.MAX_EMAX or required_emin < decimal.MIN_EMIN:
            raise ArithmeticError("unit conversion exceeds the representable Decimal range")
        with localcontext() as context:
            context.prec = precision
            context.Emax = required_emax
            context.Emin = required_emin
            context.clamp = 0
            context.traps[decimal.Overflow] = True
            context.traps[decimal.Underflow] = True
            if places is None:
                # No rounding was requested, so either rounding signal is a failure,
                # not permission to emit an approximate value.
                context.traps[decimal.Inexact] = True
                context.traps[decimal.Rounded] = True
            converted = value * factor_decimal + offset_decimal
            if not converted.is_finite():
                raise ArithmeticError("unit conversion produced a non-finite value")
            if places is not None:
                quantum = Decimal((0, (1,), -places))
                # Quantize needs enough digits for both integer and fractional sides.
                context.prec = max(
                    precision, converted.adjusted() + places + 2,
                    len(converted.as_tuple().digits) + 2,
                )
                converted = converted.quantize(quantum, rounding=decimal.ROUND_HALF_EVEN)
                if not converted.is_finite():
                    raise ArithmeticError("rounded unit conversion produced a non-finite value")
        # Exact rational inverse check on the actual emitted value. Explicit rounding
        # gets an explicit tolerance; all unrounded conversions require exact equality.
        inverse = (decimal_fraction(converted) - decimal_fraction(offset_decimal)) / decimal_fraction(factor_decimal)
        difference = abs(inverse - decimal_fraction(value))
        if places is None:
            tolerance = Fraction(0)
        else:
            tolerance = Fraction(1, 2 * (10 ** places)) / abs(decimal_fraction(factor_decimal))
        verified = difference <= tolerance
        if not verified:
            raise ArithmeticError("unit inverse conversion check failed")
        if factor_decimal != 1 or offset_decimal != 0 or str(source) != str(target):
            self.unit_conversions += 1
            return converted, str(source or ""), str(target), True
        return converted, str(source or ""), str(target), False

    def apply_range(self, value: Decimal, rule: dict[str, Any]) -> bool:
        bounds = rule.get("valid_range")
        if bounds is None:
            return True
        if not isinstance(bounds, dict):
            raise CleanFailure("invalid_rules", "valid_range must be an object")
        try:
            if "min" in bounds:
                minimum = parse_decimal(bounds["min"], {})
                if value < minimum or (value == minimum and bounds.get("min_inclusive", True) is False):
                    return False
            if "max" in bounds:
                maximum = parse_decimal(bounds["max"], {})
                if value > maximum or (value == maximum and bounds.get("max_inclusive", True) is False):
                    return False
        except (ValueError, decimal.InvalidOperation) as exc:
            raise CleanFailure("invalid_rules", "valid_range bounds must be numeric") from exc
        return True

    def process_number(self, value: Any, rule: dict[str, Any], row: dict[str, Any],
                       row_number: int, column: str, audit: dict[str, Any]) -> Any:
        source = f"columns.{column}"
        missing = self.missing_result(value, rule, self.global_missing)
        if missing:
            status, reason = missing
            return self.finish_audit(audit, None, "marked_" + status, reason, status, source)
        bdl_prefixes = rule.get("below_detection_limit_prefixes", [])
        bdl_tokens = rule.get("below_detection_limit_tokens", [])
        is_bdl = False
        numeric_value = value
        if token_lookup(value, bdl_tokens):
            is_bdl = True
            numeric_value = None
        elif isinstance(value, str):
            stripped = value.strip()
            for prefix in bdl_prefixes:
                if stripped.startswith(str(prefix)):
                    is_bdl = True
                    numeric_value = stripped[len(str(prefix)):].strip()
                    audit["qualifier"] = str(prefix)
                    break
        if is_bdl and numeric_value is None:
            return self.finish_audit(
                audit, None, "marked_below_detection_limit",
                "below-detection-limit token; threshold unknown and not imputed",
                "below_detection_limit", source,
            )
        try:
            number = parse_decimal(numeric_value, rule)
        except (ValueError, decimal.InvalidOperation) as exc:
            if rule.get("invalid_action", "null") == "keep":
                return self.finish_audit(
                    audit, value, "flagged_invalid_kept", f"invalid numeric source retained: {exc}",
                    "invalid", source,
                )
            return self.finish_audit(
                audit, None, "marked_invalid", f"invalid numeric source; no value imputed: {exc}",
                "invalid", source,
            )
        converted = number
        target = ""
        changed_unit = False
        if rule.get("unit"):
            try:
                converted, source_unit, target, changed_unit = self.convert_unit(
                    number, rule["unit"], row, row_number, column,
                )
                audit["target_unit"] = target
                audit["roundtrip_verified"] = True
            except ValueError:
                return self.finish_audit(
                    audit, None, "marked_unknown_unit",
                    "unit is absent from the explicit mapping; no conversion guessed",
                    "unknown_unit", source + ".unit.mapping",
                )
            except ArithmeticError as exc:
                # Every arithmetic/withholding path shares one ledger.  In particular,
                # Decimal overflow/underflow must not bypass unresolved and self-check.
                self.roundtrip_failures += 1
                detail = str(exc) or exc.__class__.__name__
                unique_issue(self.unresolved, {
                    "code": "unit_roundtrip_failed", "row": row_number, "column": column,
                    "original": to_text(number), "reason": detail,
                })
                audit["roundtrip_verified"] = False
                return self.finish_audit(
                    audit, None, "marked_roundtrip_failure",
                    "unit conversion or inverse verification failed; value withheld: " + detail,
                    "roundtrip_failed", source + ".unit",
                )
        if is_bdl:
            audit["detection_limit"] = converted
            return self.finish_audit(
                audit, None, "marked_below_detection_limit",
                "censored source retained as a qualifier/threshold in audit; no numeric substitution",
                "below_detection_limit", source,
            )
        if not self.apply_range(converted, rule):
            issue = {
                "code": "out_of_range_review", "row": row_number, "column": column,
                "value": to_text(converted), "unit": target,
            }
            unique_issue(self.review_items, issue)
            if rule.get("out_of_range_action", "flag_keep") == "flag_null":
                return self.finish_audit(
                    audit, None, "marked_out_of_range_null",
                    "outside explicit valid_range; nulled only because workorder rule says flag_null",
                    "out_of_range", source + ".valid_range",
                )
            return self.finish_audit(
                audit, converted, "flagged_out_of_range",
                "outside explicit valid_range; retained without capping or guessing",
                "out_of_range", source + ".valid_range",
            )
        if changed_unit:
            action = "converted_unit"
            reason = "explicit unit factor/offset; exact inverse check passed"
        elif isinstance(value, str):
            action = "parsed_number"
            reason = "numeric text parsed losslessly to a JSON decimal number"
        else:
            action = "kept"
            reason = "valid numeric source retained"
        return self.finish_audit(audit, converted, action, reason, "valid", source)

    def process_date(self, value: Any, rule: dict[str, Any], audit: dict[str, Any],
                     column: str, is_datetime: bool) -> Any:
        source = f"columns.{column}"
        missing = self.missing_result(value, rule, self.global_missing)
        if missing:
            status, reason = missing
            return self.finish_audit(audit, None, "marked_" + status, reason, status, source)
        formats = rule.get("input_formats")
        if not isinstance(formats, list) or not formats:
            raise CleanFailure("invalid_rules", f"columns.{column}.input_formats must be a nonempty list")
        parsed = None
        errors = []
        for format_string in formats:
            try:
                parsed = dt.datetime.strptime(str(value).strip(), str(format_string))
                break
            except (ValueError, TypeError) as exc:
                errors.append(str(exc))
        if parsed is None:
            if rule.get("invalid_action", "null") == "keep":
                return self.finish_audit(
                    audit, value, "flagged_invalid_kept", "date/datetime did not match explicit formats",
                    "invalid", source + ".input_formats",
                )
            return self.finish_audit(
                audit, None, "marked_invalid", "invalid date/datetime; no date guessed or imputed",
                "invalid", source + ".input_formats",
            )
        if is_datetime:
            timezone_name = rule.get("assume_timezone")
            if parsed.tzinfo is None and timezone_name:
                if timezone_name != "UTC":
                    raise CleanFailure("invalid_rules", "assume_timezone currently supports only explicit UTC")
                parsed = parsed.replace(tzinfo=dt.timezone.utc)
            if parsed.tzinfo is None and rule.get("require_timezone", False):
                return self.finish_audit(
                    audit, None, "marked_invalid", "timezone required but absent; no timezone guessed",
                    "invalid", source,
                )
            output = parsed.isoformat(timespec="microseconds" if parsed.microsecond else "seconds")
        else:
            output_format = rule.get("output_format", "%Y-%m-%d")
            output = parsed.strftime(output_format)
        return self.finish_audit(
            audit, output, "standardized_date" if not is_datetime else "standardized_datetime",
            "parsed with explicit input format; output mapping recorded", "valid", source,
        )

    def process_string(self, value: Any, rule: dict[str, Any], audit: dict[str, Any], column: str) -> Any:
        source = f"columns.{column}"
        missing = self.missing_result(value, rule, self.global_missing)
        if missing:
            status, reason = missing
            return self.finish_audit(audit, None, "marked_" + status, reason, status, source)
        if isinstance(value, (dict, list, tuple)):
            return self.finish_audit(
                audit, None, "marked_invalid", "nested value is invalid for scalar string rule",
                "invalid", source,
            )
        output = str(value)
        normalization = rule.get("normalize", {})
        actions = []
        if normalization.get("trim", False):
            updated = output.strip()
            actions.append("trim") if updated != output else None
            output = updated
        if normalization.get("casefold", False):
            updated = output.casefold()
            actions.append("casefold") if updated != output else None
            output = updated
        allowed = rule.get("allowed_values")
        if allowed is not None and output not in {str(item) for item in allowed}:
            if rule.get("invalid_action", "null") == "keep":
                return self.finish_audit(
                    audit, output, "flagged_invalid_kept", "value outside allowed_values; retained",
                    "invalid", source + ".allowed_values",
                )
            return self.finish_audit(
                audit, None, "marked_invalid", "value outside allowed_values; no replacement guessed",
                "invalid", source + ".allowed_values",
            )
        if actions:
            return self.finish_audit(
                audit, output, "normalized_string", "+".join(actions) + " explicitly configured",
                "valid", source + ".normalize",
            )
        if not isinstance(value, str):
            return self.finish_audit(
                audit, output, "cast_string", "scalar source explicitly cast to string by type rule",
                "valid", source,
            )
        return self.finish_audit(audit, value, "kept", "source value retained", "valid", source)

    def process_rows(self, rules: dict[str, Any]) -> None:
        self.global_missing = rules.get("missing_tokens", [""])
        if not isinstance(self.global_missing, list):
            raise CleanFailure("invalid_rules", "missing_tokens must be a list")
        column_rules = rules.get("columns", {})
        record_id_column = rules.get("record_id_column")
        for row_number, original in enumerate(self.original_records, start=1):
            record = dict(original)
            raw_id = original.get(record_id_column) if record_id_column else None
            record_id = to_text(raw_id) if raw_id not in (None, "") else f"row-{row_number}"
            unit_updates: dict[str, tuple[str, str]] = {}
            for column in self.columns:
                value = original.get(column)
                audit = self.base_audit(row_number, record_id, column, value)
                self.audit.append(audit)
                self.audit_by_row_col[(row_number, column)] = audit
                rule = column_rules.get(column)
                if rule is None:
                    self.finish_audit(
                        audit, value, "kept", "no rule for this column; source preserved",
                        "unruled", "source:unmodified",
                    )
                    continue
                kind = rule.get("type", "string")
                if kind == "number":
                    cleaned = self.process_number(value, rule, original, row_number, column, audit)
                elif kind == "date":
                    cleaned = self.process_date(value, rule, audit, column, False)
                elif kind == "datetime":
                    cleaned = self.process_date(value, rule, audit, column, True)
                else:
                    cleaned = self.process_string(value, rule, audit, column)
                record[column] = cleaned
                unit_rule = rule.get("unit")
                unit_column = unit_rule.get("column") if unit_rule else None
                if unit_column and audit["roundtrip_verified"] is True:
                    previous = unit_updates.get(unit_column)
                    update = (audit["target_unit"], column)
                    if previous and previous[0] != update[0]:
                        raise CleanFailure("invalid_rules", f"conflicting target units for shared column {unit_column}")
                    unit_updates[unit_column] = update
            for unit_column, (target, value_column) in unit_updates.items():
                unit_audit = self.audit_by_row_col[(row_number, unit_column)]
                old_unit = original.get(unit_column)
                record[unit_column] = target
                unit_audit.update({
                    "cleaned_value": target, "action": "unit_label_updated" if old_unit != target else "kept",
                    "reason": f"label aligned with cleaned {value_column}; source unit retained in audit",
                    "status": "valid", "rule_source": f"columns.{value_column}.unit",
                })
            self.records.append(record)

    def canonical_raw(self, row: dict[str, Any]) -> str:
        # Presence markers keep an absent JSON field distinct from an explicit null.
        return json_dumps(
            [{"present": column in row, "value": row.get(column)} for column in self.columns],
            indent=None,
        )

    def key_token(self, value: Any, normalization: dict[str, Any]) -> str | None:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        text = to_text(value)
        if normalization.get("trim", True):
            text = text.strip()
        if normalization.get("casefold", True):
            text = text.casefold()
        return text

    def process_duplicates(self, rules: dict[str, Any]) -> None:
        duplicate_rule = rules.get("duplicates", {})
        exact_action = duplicate_rule.get("exact_action", "flag")
        exact_groups: OrderedDict[str, list[int]] = OrderedDict()
        for row_number, row in enumerate(self.original_records, start=1):
            exact_groups.setdefault(self.canonical_raw(row), []).append(row_number)
        for members in exact_groups.values():
            if len(members) < 2:
                continue
            self.exact_group_count += 1
            self.exact_duplicate_rows += len(members) - 1
            group_id = f"E{self.exact_group_count:04d}"
            excluded = members[1:] if exact_action == "exclude" else []
            for row_number in members:
                self.add_row_issue(row_number, "exact_duplicate_excluded" if row_number in excluded else "exact_duplicate_group")
            for row_number in excluded:
                self.excluded_rows.add(row_number)
                for column in self.columns:
                    self.audit_by_row_col[(row_number, column)]["included_in_output"] = False
            self.duplicate_rows.append({
                "group_id": group_id, "kind": "exact_duplicate", "member_rows": members,
                "excluded_rows": excluded, "differing_columns": [],
                "action": "exclude_later_explicit" if exact_action == "exclude" else "flag_only",
                "rule_source": "duplicates.exact_action",
            })
            self.row_events.append({
                "record_scope": "row_group", "group_id": group_id, "action": "exact_duplicate_" + exact_action,
                "original_value": members, "new_value": excluded,
                "reason": "byte-equivalent canonical source field sequence; later rows excluded only if explicit",
                "rule_source": "duplicates.exact_action",
            })
        business_key = duplicate_rule.get("business_key", [])
        if not business_key:
            return
        normalization = duplicate_rule.get("key_normalization", {})
        groups: OrderedDict[tuple[str, ...], list[int]] = OrderedDict()
        for row_number, row in enumerate(self.records, start=1):
            if row_number in self.excluded_rows:
                continue
            tokens = [self.key_token(row.get(column), normalization) for column in business_key]
            if any(token is None for token in tokens):
                self.add_row_issue(row_number, "missing_business_key")
                unique_issue(self.unresolved, {
                    "code": "missing_business_key", "row": row_number, "business_key": business_key,
                })
                continue
            groups.setdefault(tuple(token for token in tokens if token is not None), []).append(row_number)
        for members in groups.values():
            if len(members) < 2:
                continue
            raw_variants = {self.canonical_raw(self.original_records[number - 1]) for number in members}
            if len(raw_variants) == 1:
                continue
            self.business_conflict_groups += 1
            self.business_conflict_rows += len(members)
            group_id = f"B{self.business_conflict_groups:04d}"
            differing = []
            for column in self.columns:
                values = {
                    json_dumps({
                        "present": column in self.original_records[number - 1],
                        "value": self.original_records[number - 1].get(column),
                    }, indent=None)
                    for number in members
                }
                if len(values) > 1:
                    differing.append(column)
            for row_number in members:
                self.add_row_issue(row_number, "business_key_conflict")
            self.duplicate_rows.append({
                "group_id": group_id, "kind": "business_key_conflict", "member_rows": members,
                "excluded_rows": [], "differing_columns": differing,
                "action": "flag_only_no_winner_selected", "rule_source": "duplicates.business_key",
            })
            unique_issue(self.unresolved, {
                "code": "business_key_conflict", "group_id": group_id,
                "rows": members, "differing_columns": differing,
            })
            self.row_events.append({
                "record_scope": "row_group", "group_id": group_id, "action": "business_key_conflict_flagged",
                "original_value": members, "new_value": members,
                "reason": "same normalized business key but different source content; no row silently selected",
                "rule_source": "duplicates.business_key",
            })

    def field_statistics(self) -> dict[str, dict[str, Any]]:
        statuses = [
            "valid", "unruled", "missing_blank", "sentinel_missing", "not_detected",
            "below_detection_limit", "invalid", "out_of_range", "unknown_unit", "roundtrip_failed",
        ]
        result: dict[str, dict[str, Any]] = {}
        for column in self.columns:
            entries = [item for item in self.audit if item["column"] == column]
            retained = [item for item in entries if item["included_in_output"]]
            counts = {status: sum(item["status"] == status for item in entries) for status in statuses}
            unavailable_statuses = {
                "missing_blank", "sentinel_missing", "not_detected", "below_detection_limit",
                "invalid", "unknown_unit", "roundtrip_failed",
            }
            unavailable = sum(
                item["status"] in unavailable_statuses
                or (item["status"] == "out_of_range" and item["cleaned_value"] is None)
                for item in entries
            )
            non_null = sum(item["cleaned_value"] is not None for item in retained)
            converted = sum(item["action"] == "converted_unit" for item in entries)
            changed = sum(item["action"] != "kept" for item in entries)
            stats = {
                "input_records": len(entries), "retained_records": len(retained),
                "cleaned_non_null": non_null, "unavailable_or_censored": unavailable,
                "missing_blank": counts["missing_blank"], "sentinel_missing": counts["sentinel_missing"],
                "not_detected": counts["not_detected"], "below_detection_limit": counts["below_detection_limit"],
                "invalid": counts["invalid"], "out_of_range": counts["out_of_range"],
                "unknown_unit": counts["unknown_unit"], "roundtrip_failed": counts["roundtrip_failed"],
                "valid": counts["valid"], "unruled": counts["unruled"], "unit_conversions": converted,
                "changed_cells": changed,
                "missing_rate": Decimal(unavailable) / Decimal(len(entries)) if entries else Decimal(0),
            }
            result[column] = stats
            if non_null == 0 and retained:
                unique_issue(self.unresolved, {
                    "code": "all_values_unavailable", "column": column,
                    "note": "zero non-null cleaned values in retained rows; no imputation performed",
                })
        return result

    def write_outputs(self, rules: dict[str, Any]) -> dict[str, Any]:
        retained = [row for index, row in enumerate(self.records, start=1) if index not in self.excluded_rows]
        cleaned_payload = {
            "columns": self.columns,
            "records": retained,
            "semantics": "null is unavailable/censored/invalid as resolved by rule; inspect audit.csv to distinguish; no imputation",
        }
        write_json_new(self.output_dir / "cleaned.json", cleaned_payload)
        write_csv_new(self.output_dir / "cleaned.csv", self.columns, retained)
        write_csv_new(self.output_dir / "audit.csv", AUDIT_FIELDS, self.audit)
        row_qc = []
        for row_number in range(1, len(self.records) + 1):
            record_id = self.audit_by_row_col[(row_number, self.columns[0])]["record_id"]
            row_qc.append({
                "record_id": record_id, "row_number": row_number,
                "issues": ";".join(self.row_issues.get(row_number, [])),
                "included_in_output": row_number not in self.excluded_rows,
                "exclusion_reason": "explicit exact_duplicate exclude" if row_number in self.excluded_rows else "",
            })
        write_csv_new(
            self.output_dir / "row_qc.csv",
            ["record_id", "row_number", "issues", "included_in_output", "exclusion_reason"], row_qc,
        )
        write_csv_new(
            self.output_dir / "duplicates.csv",
            ["group_id", "kind", "member_rows", "excluded_rows", "differing_columns", "action", "rule_source"],
            self.duplicate_rows,
        )
        changes = [dict(item, record_scope="cell") for item in self.audit if item["action"] != "kept"]
        changes.extend(self.row_events)
        with (self.output_dir / "changes.jsonl").open("x", encoding="utf-8", newline="\n") as handle:
            for event in changes:
                handle.write(json_dumps(event, indent=None))
                handle.write("\n")
        field_stats = self.field_statistics()
        checks: OrderedDict[str, bool] = OrderedDict()
        checks["retained_row_count"] = len(retained) == len(self.records) - len(self.excluded_rows)
        checks["audit_cell_count"] = len(self.audit) == len(self.records) * len(self.columns)
        checks["snapshot_sha256_matches"] = sha256_file(self.output_dir / self.snapshot_name) == self.input_sha
        checks["rules_snapshot_sha256_matches"] = sha256_file(self.output_dir / "rules_snapshot.json") == self.rules_sha
        audited_roundtrip_failures = sum(item["status"] == "roundtrip_failed" for item in self.audit)
        checks["unit_inverse_checks_passed"] = (
            self.roundtrip_failures == 0
            and audited_roundtrip_failures == 0
            and all(item["roundtrip_verified"] in (True, "") for item in self.audit)
        )
        # Independent re-read of canonical cleaned output, not just in-memory totals.
        reread = json_loads((self.output_dir / "cleaned.json").read_text(encoding="utf-8"))
        reread_records = reread["records"]
        checks["cleaned_json_row_count"] = len(reread_records) == len(retained)
        non_null_recomputed = {
            column: sum(row.get(column) is not None for row in reread_records) for column in self.columns
        }
        checks["field_non_null_matches_cleaned_json"] = all(
            field_stats[column]["cleaned_non_null"] == non_null_recomputed[column] for column in self.columns
        )
        audit_retained_non_null = {
            column: sum(
                item["column"] == column and item["included_in_output"] and item["cleaned_value"] is not None
                for item in self.audit
            ) for column in self.columns
        }
        checks["field_non_null_matches_audit"] = non_null_recomputed == audit_retained_non_null
        expected_change_count = sum(item["action"] != "kept" for item in self.audit) + len(self.row_events)
        actual_change_count = sum(1 for _ in (self.output_dir / "changes.jsonl").open("r", encoding="utf-8"))
        checks["change_log_count"] = actual_change_count == expected_change_count
        checks["duplicate_counts"] = (
            sum(row["kind"] == "exact_duplicate" for row in self.duplicate_rows) == self.exact_group_count
            and sum(row["kind"] == "business_key_conflict" for row in self.duplicate_rows) == self.business_conflict_groups
        )
        if not all(checks.values()):
            unique_issue(self.unresolved, {
                "code": "internal_consistency_failure",
                "failed_checks": [name for name, passed in checks.items() if not passed],
            })
        status = "partial" if self.unresolved else "success"
        artifact_names = [
            self.snapshot_name, "rules_snapshot.json", "cleaned.json", "cleaned.csv", "audit.csv",
            "row_qc.csv", "duplicates.csv", "changes.jsonl",
        ]
        result = {
            "case_id": self.args.case_id,
            "tool": {"name": "clean_fields.py", "version": TOOL_VERSION, "dependencies": "Python standard library only"},
            "status": status,
            "input": {
                "path": str(self.input_path), "sha256": self.input_sha, "bytes": len(self.input_bytes),
                "format": self.input_format, "encoding": self.encoding,
                "snapshot": self.snapshot_name,
            },
            "rules": {"path": str(self.rules_path), "sha256": self.rules_sha, "snapshot": "rules_snapshot.json"},
            "record_counts": {
                "input": len(self.records), "retained": len(retained), "excluded_exact_duplicates": len(self.excluded_rows),
            },
            "field_statistics": field_stats,
            "duplicate_statistics": {
                "exact_groups": self.exact_group_count, "exact_duplicate_rows_beyond_first": self.exact_duplicate_rows,
                "business_conflict_groups": self.business_conflict_groups,
                "business_conflict_rows": self.business_conflict_rows,
                "business_conflicts_removed": 0,
            },
            "unit_statistics": {"successful_value_conversions": self.unit_conversions, "roundtrip_failures": self.roundtrip_failures},
            "warnings": self.warnings,
            "review_items": self.review_items,
            "unresolved": self.unresolved,
            "uncertainty": "Out-of-range retained values and censored/missing semantics require domain review; no population inference or imputation was performed.",
            "self_check": {"passed": all(checks.values()), "checks": checks},
            "artifacts": {name: {"path": name, "sha256": sha256_file(self.output_dir / name)} for name in artifact_names},
            "definitions": {
                "missing_rate": "unavailable_or_censored / input_records, including invalid, unresolved units and nulled out-of-range values; see status counts",
                "changed_cells": "all audit actions other than kept, including flags, parses, missing marks and unit labels",
                "cleaned_non_null": "non-null values among retained rows, recomputed from cleaned.json and audit.csv",
                "unit_statistics.successful_value_conversions": "all successful unit-conversion executions, including BDL thresholds and retained/nulled out-of-range values; it need not equal the sum of field unit_conversions",
                "field_statistics.*.unit_conversions": "only audit rows whose final action is converted_unit; BDL marks and out-of-range actions are counted in their own statuses instead",
            },
        }
        write_json_new(self.output_dir / "cleaning_result.json", result)
        manifest = {
            "tool_version": TOOL_VERSION, "python_version": sys.version.split()[0],
            "random_seed": None, "determinism": "no random operations or timestamps; identical inputs/rules/arguments give identical artifacts",
            "input_sha256": self.input_sha, "rules_sha256": self.rules_sha,
            "source_read_mode": "read-only; SQLite URI mode=ro", "output_mode": "exclusive create in empty directory",
            "record_count": len(self.records), "column_count": len(self.columns), "status": status,
        }
        write_json_new(self.output_dir / "manifest.json", manifest)
        log_lines = [
            f"tool_version={TOOL_VERSION}", f"input_sha256={self.input_sha}", f"rules_sha256={self.rules_sha}",
            f"format={self.input_format}", f"encoding={self.encoding}",
            f"records_in={len(self.records)}", f"records_out={len(retained)}",
            f"audit_cells={len(self.audit)}", f"changes={actual_change_count}",
            f"unresolved={len(self.unresolved)}", f"self_check={all(checks.values())}", f"status={status}",
        ]
        write_text_new(self.output_dir / "run.log", "\n".join(log_lines) + "\n")
        return result


def prepare_output(path: Path) -> Path:
    resolved = path.resolve()
    if resolved.exists():
        if not resolved.is_dir():
            raise CleanFailure("output_not_directory", f"output path exists and is not a directory: {resolved}", exit_code=4)
        if any(resolved.iterdir()):
            raise CleanFailure("output_not_empty", f"refusing to overwrite nonempty output directory: {resolved}", exit_code=4)
    else:
        try:
            resolved.mkdir(parents=True, exist_ok=False)
        except OSError as exc:
            raise CleanFailure("output_write_failure", f"cannot create output directory: {exc}", exit_code=4) from exc
    return resolved


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="source CSV/TSV/JSON/SQLite file (read-only)")
    parser.add_argument("--rules", required=True, help="external UTF-8 JSON rules")
    parser.add_argument("--output-dir", required=True, help="new or empty output directory")
    parser.add_argument("--format", choices=["csv", "tsv", "json", "sqlite"], help="override suffix/rules format")
    parser.add_argument("--encoding", help="input text encoding, or auto for BOM/UTF-8 only")
    parser.add_argument("--table", help="SQLite table name (required for SQLite unless in rules)")
    parser.add_argument("--case-id", help="optional case identifier copied verbatim")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    output_dir: Path | None = None
    context: dict[str, Any] = {"case_id": args.case_id}
    try:
        output_dir = prepare_output(Path(args.output_dir))
        processor = Processor(args, output_dir)
        rules = processor.load_rules()
        processor.snapshot_inputs()
        context.update({"input_sha256": processor.input_sha, "rules_sha256": processor.rules_sha})
        processor.load_records(rules)
        processor.validate_columns(rules)
        processor.process_rows(rules)
        processor.process_duplicates(rules)
        result = processor.write_outputs(rules)
        code = 2 if result["status"] == "partial" else 0
        print(json_dumps({
            "status": result["status"], "exit_code": code,
            "records": result["record_counts"], "unresolved": len(result["unresolved"]),
            "self_check": result["self_check"]["passed"], "output_dir": str(output_dir),
        }, indent=None).strip())
        return code
    except CleanFailure as exc:
        error = {
            "case_id": args.case_id, "status": "failed" if exc.exit_code != 2 else "partial",
            "exit_code": exc.exit_code,
            "error": {"code": exc.code, "message": exc.message, "details": exc.details},
            **context,
        }
        if output_dir is not None and output_dir.is_dir() and not (output_dir / "error.json").exists():
            try:
                write_json_new(output_dir / "error.json", error)
            except OSError:
                pass
        print(f"clean_fields: {exc.code}: {exc.message}", file=sys.stderr)
        return exc.exit_code
    except (OSError, decimal.InvalidOperation, ValueError, TypeError) as exc:
        error = {
            "case_id": args.case_id, "status": "failed", "exit_code": 4 if isinstance(exc, OSError) else 1,
            "error": {"code": "processing_or_write_failure", "message": str(exc)}, **context,
        }
        if output_dir is not None and output_dir.is_dir() and not (output_dir / "error.json").exists():
            try:
                write_json_new(output_dir / "error.json", error)
            except OSError:
                pass
        print(f"clean_fields: processing_or_write_failure: {exc}", file=sys.stderr)
        return 4 if isinstance(exc, OSError) else 1
    except Exception as exc:  # Defensive structured failure, with diagnostic only on stderr.
        if output_dir is not None and output_dir.is_dir() and not (output_dir / "error.json").exists():
            try:
                write_json_new(output_dir / "error.json", {
                    "case_id": args.case_id, "status": "failed", "exit_code": 1,
                    "error": {"code": "unexpected_failure", "message": str(exc)}, **context,
                })
            except OSError:
                pass
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
