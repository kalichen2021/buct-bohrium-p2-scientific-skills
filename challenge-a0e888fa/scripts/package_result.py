#!/usr/bin/env python3
"""Create, merge, and validate case result.json without dropping contract fields.

The cleaner's real exit code is supplied explicitly. This tool's exit 0 means that
packaging/validation succeeded; it never turns a failed cleaning run into success.
Standard library only.
"""
from __future__ import annotations

import argparse
import csv
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
from typing import Any

from clean_fields import TOOL_VERSION, json_dumps, json_loads, sha256_file

PACKAGER_VERSION = "1.0.2"
FINAL_STATUSES = {"success", "partial", "failed"}
EXIT_STATUS = {0: "success", 2: "partial", 1: "failed", 3: "failed", 4: "failed"}


class ContractFailure(Exception):
    pass


def load_json(path: Path) -> Any:
    try:
        return json_loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, ValueError) as exc:
        raise ContractFailure(f"cannot read JSON {path}: {exc}") from exc


def load_case(path: Path) -> dict[str, Any]:
    case = load_json(path)
    if not isinstance(case, dict) or "case_id" not in case:
        raise ContractFailure("case.json must be an object containing case_id")
    if isinstance(case["case_id"], (dict, list)) or case["case_id"] is None:
        raise ContractFailure("case_id must be a non-null scalar")
    contract = case.get("output_contract")
    if not isinstance(contract, dict):
        raise ContractFailure("case.output_contract must be an object")
    contract_id = contract.get("case_id")
    if contract_id not in (None, "", case["case_id"]):
        raise ContractFailure("output_contract.case_id conflicts with case.case_id")
    return case


def json_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, dict):
        return "object"
    if isinstance(value, list):
        return "array"
    if isinstance(value, str):
        return "string"
    # clean_fields.json_loads represents every JSON number as Decimal.
    if isinstance(value, (int, float)) or type(value).__name__ == "Decimal":
        return "number"
    raise ContractFailure(f"unsupported value type: {type(value).__name__}")


def merge_preserving(original: Any, update: Any, path: str) -> Any:
    """Recursively merge objects, including objects held inside template arrays."""
    if isinstance(original, dict) and isinstance(update, dict):
        merged = deepcopy(original)
        for key, value in update.items():
            if key in merged:
                merged[key] = merge_preserving(merged[key], value, f"{path}.{key}")
            else:
                merged[key] = deepcopy(value)
        return merged
    if isinstance(original, list) and isinstance(update, list):
        if not original:
            return deepcopy(update)
        # A nonempty contract array describes required positional entries. Do not guess
        # how to replicate a locator/template onto a different number of actual records.
        if len(original) != len(update):
            raise ContractFailure(
                f"contract nonempty array length mismatch at {path}: "
                f"{len(original)} -> {len(update)}"
            )
        return [
            merge_preserving(old, new, f"{path}[{index}]")
            for index, (old, new) in enumerate(zip(original, update))
        ]
    # Null contract values are nullable placeholders. Opaque null fields receive no
    # update and therefore remain null; a known nullable field may be populated.
    if original is not None and json_type(original) != json_type(update):
        raise ContractFailure(
            f"contract type mismatch at {path}: {json_type(original)} -> {json_type(update)}"
        )
    return deepcopy(update)


def apply_updates(result: dict[str, Any], updates: dict[str, Any]) -> dict[str, Any]:
    """Do not invent unrelated root fields; case_id/status are runtime essentials."""
    merged = deepcopy(result)
    for key, value in updates.items():
        if key not in merged and key not in {"case_id", "status"}:
            continue
        merged[key] = merge_preserving(merged[key], value, key) if key in merged else deepcopy(value)
    return merged


def preservation_errors(contract: Any, result: Any, path: str = "output_contract") -> list[str]:
    """Recheck required keys/types at every object and array depth after re-reading."""
    errors: list[str] = []
    if isinstance(contract, dict):
        if not isinstance(result, dict):
            return [f"type changed at {path}: object -> {json_type(result)}"]
        for key, old in contract.items():
            location = f"{path}.{key}"
            if key not in result:
                errors.append(f"missing {location}")
            else:
                errors.extend(preservation_errors(old, result[key], location))
    elif isinstance(contract, list):
        if not isinstance(result, list):
            return [f"type changed at {path}: array -> {json_type(result)}"]
        if contract and len(contract) != len(result):
            errors.append(
                f"nonempty array length changed at {path}: {len(contract)} -> {len(result)}"
            )
        for index, old in enumerate(contract[:len(result)]):
            errors.extend(preservation_errors(old, result[index], f"{path}[{index}]"))
    elif contract is not None and json_type(contract) != json_type(result):
        errors.append(f"type changed at {path}: {json_type(contract)} -> {json_type(result)}")
    return errors


def read_changes(path: Path) -> list[Any]:
    changes = []
    try:
        for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if line.strip():
                try:
                    changes.append(json_loads(line))
                except ValueError as exc:
                    raise ContractFailure(f"invalid changes.jsonl line {line_number}: {exc}") from exc
    except OSError as exc:
        raise ContractFailure(f"cannot read {path}: {exc}") from exc
    return changes


def existing_file(path: Path) -> str | None:
    return str(path.resolve()) if path.is_file() else None


def collect_success_artifacts(cleaning_dir: Path, cleaning: dict[str, Any]) -> tuple[dict[str, str], list[str]]:
    artifacts: dict[str, str] = {}
    checked: list[str] = []
    raw = cleaning.get("artifacts")
    if not isinstance(raw, dict):
        raise ContractFailure("cleaning_result.artifacts must be an object")
    for name, metadata in raw.items():
        if not isinstance(name, str) or not isinstance(metadata, dict):
            raise ContractFailure("invalid cleaning artifact metadata")
        relative = metadata.get("path")
        expected_hash = metadata.get("sha256")
        if not isinstance(relative, str) or not isinstance(expected_hash, str):
            raise ContractFailure(f"artifact {name!r} lacks path/sha256")
        path = cleaning_dir / relative
        if not path.is_file():
            raise ContractFailure(f"declared artifact is missing: {path}")
        actual_hash = sha256_file(path)
        if actual_hash != expected_hash:
            raise ContractFailure(f"artifact SHA-256 mismatch: {path}")
        artifacts[name] = str(path.resolve())
        checked.append(name)
    for name in ("cleaning_result.json", "manifest.json", "run.log"):
        path = cleaning_dir / name
        if not path.is_file():
            raise ContractFailure(f"required run evidence is missing: {path}")
        artifacts[name] = str(path.resolve())
        # These three paths are required evidence, but cleaning_result.json does not
        # declare their hashes.  Existence is not falsely reported as SHA-256 verification.
    return artifacts, checked


def build_result(case: dict[str, Any], cleaning_dir: Path | None, run_exit: int,
                 command: str, stderr: str) -> dict[str, Any]:
    if run_exit not in EXIT_STATUS:
        raise ContractFailure("run exit code must be one of 0, 2, 1, 3, 4")
    case_id = case["case_id"]
    status = EXIT_STATUS[run_exit]
    result = deepcopy(case["output_contract"])
    result["case_id"] = case_id
    result["status"] = status
    cleaning: dict[str, Any] | None = None
    artifacts: dict[str, str] = {}
    checked: list[str] = []
    uncertainty: list[str] = []
    updates: dict[str, Any] = {}

    if run_exit in (0, 2):
        if cleaning_dir is None:
            raise ContractFailure("--cleaning-dir is required for run exit 0 or 2")
        cleaning_path = cleaning_dir / "cleaning_result.json"
        loaded = load_json(cleaning_path)
        if not isinstance(loaded, dict):
            raise ContractFailure("cleaning_result.json must be an object")
        cleaning = loaded
        if cleaning.get("case_id") != case_id:
            raise ContractFailure("cleaning_result.case_id does not match case.case_id")
        if cleaning.get("status") != status:
            raise ContractFailure(f"cleaning status {cleaning.get('status')!r} conflicts with run exit {run_exit}")
        self_check = cleaning.get("self_check")
        if not isinstance(self_check, dict) or not isinstance(self_check.get("passed"), bool):
            raise ContractFailure("cleaning_result.self_check.passed must be boolean")
        unresolved = cleaning.get("unresolved")
        if not isinstance(unresolved, list):
            raise ContractFailure("cleaning_result.unresolved must be an array")
        if status == "success" and (not self_check["passed"] or unresolved):
            raise ContractFailure("success requires self_check.passed=true and no unresolved items")
        artifacts, checked = collect_success_artifacts(cleaning_dir, cleaning)
        changes_path = cleaning_dir / "changes.jsonl"
        if not changes_path.is_file():
            raise ContractFailure(f"required change log is missing: {changes_path}")
        changes = read_changes(changes_path)
        uncertainty = [str(cleaning.get("uncertainty", ""))]
        uncertainty.extend(json_dumps(item, indent=None).strip() for item in unresolved)
        updates = {
            "analysis_result": {
                "cleaned_table": str((cleaning_dir / "cleaned.csv").resolve()),
                "cleaned_json": str((cleaning_dir / "cleaned.json").resolve()),
                "statistics": cleaning.get("field_statistics", {}),
                "record_counts": cleaning.get("record_counts", {}),
                "unit_statistics": cleaning.get("unit_statistics", {}),
                "duplicate_statistics": cleaning.get("duplicate_statistics", {}),
            },
            "artifacts": artifacts,
            "uncertainty": uncertainty,
            "unresolved": unresolved,
            "review_items": cleaning.get("review_items", []),
            "change_records": changes,
            "quality_checks": {
                "self_check": self_check,
                "contract_fields_preserved": True,
                "artifact_paths_exist": True,
                "artifact_sha256_verified": checked,
                "status_matches_run_exit": True,
            },
        }
        input_info = cleaning.get("input", {})
        rules_info = cleaning.get("rules", {})
        source_path = input_info.get("path")
        snapshot_name = input_info.get("snapshot")
        if not isinstance(source_path, str) or not isinstance(snapshot_name, str):
            raise ContractFailure("cleaning input path/snapshot metadata is incomplete")
        snapshot_path = cleaning_dir / snapshot_name
        if not snapshot_path.is_file() or sha256_file(snapshot_path) != input_info.get("sha256"):
            raise ContractFailure("input snapshot is missing or its SHA-256 differs")
        rules_snapshot = cleaning_dir / "rules_snapshot.json"
        if not rules_snapshot.is_file() or sha256_file(rules_snapshot) != rules_info.get("sha256"):
            raise ContractFailure("rules snapshot is missing or its SHA-256 differs")
        updates["evidence"] = {
            "sources": [{"path": source_path, "sha256": input_info.get("sha256"),
                         "snapshot": str(snapshot_path.resolve())}],
            "rules": {"path": rules_info.get("path"), "sha256": rules_info.get("sha256"),
                      "snapshot": str(rules_snapshot.resolve())},
            "logs": [str((cleaning_dir / "run.log").resolve())],
            "manifest": str((cleaning_dir / "manifest.json").resolve()),
        }
        # Also populate root-level sources/rules/logs when the original contract declares them.
        updates["sources"] = updates["evidence"]["sources"]
        updates["rules"] = updates["evidence"]["rules"]
        updates["logs"] = updates["evidence"]["logs"]
    else:
        error_path = cleaning_dir / "error.json" if cleaning_dir is not None else None
        error: Any = None
        if error_path is not None and error_path.is_file():
            error = load_json(error_path)
            error_errors = error_evidence_errors(error, case_id, run_exit, "error.json")
            if error_errors:
                raise ContractFailure("; ".join(error_errors))
            artifacts["error"] = str(error_path.resolve())
            uncertainty.append(json_dumps(error, indent=None).strip())
        if stderr.strip():
            uncertainty.append(stderr.strip())
        if not uncertainty:
            uncertainty.append(f"Cleaning exited {run_exit}; no error.json or stderr was available.")
        updates = {
            "artifacts": artifacts,
            "uncertainty": uncertainty,
            "unresolved": [{"code": "cleaning_run_failed", "exit_code": run_exit}],
            "review_items": [],
            "change_records": [],
            "quality_checks": {
                "self_check": {"passed": False, "reason": "cleaning run did not complete"},
                "contract_fields_preserved": True,
                "artifact_paths_exist": True,
                "artifact_sha256_verified": [],
                "status_matches_run_exit": True,
                "error_artifact_present": error is not None,
            },
            "evidence": {"error": error, "logs": []},
            "error": error,
        }

    updates["reproducibility"] = {
        "command": command,
        "exit_code": run_exit,
        "python": sys.executable,
        "clean_fields_version": TOOL_VERSION,
        "clean_fields_sha256": sha256_file(Path(__file__).with_name("clean_fields.py")),
        "result_packager_version": PACKAGER_VERSION,
    }
    result = apply_updates(result, updates)
    validate_result(case, result, require_final=True)
    return result


def artifact_path(value: Any) -> str | None:
    candidate = value.get("path") if isinstance(value, dict) else value
    return candidate if isinstance(candidate, str) and candidate else None


def checked_self_check(value: Any, label: str, errors: list[str]) -> bool | None:
    """Recompute passed from detailed checks instead of trusting the summary boolean."""
    if not isinstance(value, dict) or not isinstance(value.get("passed"), bool):
        errors.append(f"{label}.passed must be boolean")
        return None
    passed = value["passed"]
    checks = value.get("checks")
    if checks is not None:
        if not isinstance(checks, dict) or any(not isinstance(item, bool) for item in checks.values()):
            errors.append(f"{label}.checks must contain only booleans")
        elif passed != all(checks.values()):
            errors.append(f"{label}.passed contradicts recomputed all(checks)")
    return passed


def error_evidence_errors(error: Any, case_id: Any, exit_code: int, label: str) -> list[str]:
    errors: list[str] = []
    if not isinstance(error, dict):
        return [f"{label} must be an object"]
    if error.get("case_id") != case_id:
        errors.append(f"{label}.case_id does not match case.case_id")
    expected_status = EXIT_STATUS[exit_code]
    if error.get("status") != expected_status:
        errors.append(
            f"{label}.status {error.get('status')!r} contradicts actual exit {exit_code} "
            f"status {expected_status!r}"
        )
    if "exit_code" in error:
        raw_exit = error["exit_code"]
        numeric_exit = isinstance(raw_exit, int) and not isinstance(raw_exit, bool)
        numeric_exit = numeric_exit or type(raw_exit).__name__ == "Decimal"
        if not numeric_exit:
            errors.append(f"{label}.exit_code must be an integer")
        else:
            try:
                candidate = int(raw_exit)
            except (ValueError, OverflowError):
                errors.append(f"{label}.exit_code must be a finite integer")
            else:
                if raw_exit != candidate or candidate != exit_code:
                    errors.append(f"{label}.exit_code contradicts actual exit {exit_code}")
    if expected_status == "failed":
        detail = error.get("error")
        if not isinstance(detail, dict):
            errors.append(f"{label}.error must be an object for a failed run")
        else:
            if not isinstance(detail.get("code"), str) or not detail["code"].strip():
                errors.append(f"{label}.error.code must be a nonempty string")
            if not isinstance(detail.get("message"), str) or not detail["message"].strip():
                errors.append(f"{label}.error.message must be a nonempty string")
    return errors


def run_evidence_errors(case: dict[str, Any], result: dict[str, Any], exit_code: int) -> list[str]:
    """Re-read cleaner/error evidence and independently cross-check the final copies."""
    errors: list[str] = []
    case_id = case["case_id"]
    status = EXIT_STATUS[exit_code]
    artifacts = result.get("artifacts", {})
    if not isinstance(artifacts, dict):
        return errors
    quality = result.get("quality_checks")
    final_self: bool | None = None
    if isinstance(quality, dict) and "self_check" in quality:
        final_self = checked_self_check(quality["self_check"], "quality_checks.self_check", errors)
    final_unresolved: list[Any] | None = None
    if "unresolved" in result:
        if not isinstance(result["unresolved"], list):
            errors.append("result.unresolved must be an array")
        else:
            final_unresolved = result["unresolved"]

    evidence = result.get("evidence")
    evidence_error = evidence.get("error") if isinstance(evidence, dict) else None
    root_error = result.get("error")
    error_from_artifact: Any = None
    error_artifact = artifact_path(artifacts.get("error")) if "error" in artifacts else None
    if error_artifact is not None:
        error_path = Path(error_artifact)
        if error_path.is_file():
            error_from_artifact = load_json(error_path)
            errors.extend(error_evidence_errors(error_from_artifact, case_id, exit_code, "error artifact"))
    for label, copy in (("error", root_error), ("evidence.error", evidence_error)):
        if copy is not None:
            errors.extend(error_evidence_errors(copy, case_id, exit_code, label))
            if error_from_artifact is not None and copy != error_from_artifact:
                errors.append(f"{label} differs from the re-read error artifact")

    if status == "failed":
        if final_self is not False:
            errors.append("failed requires quality_checks.self_check.passed=false")
        if final_unresolved is not None and not final_unresolved:
            errors.append("failed requires a nonempty unresolved/failure scope")
        if any(name in artifacts for name in ("cleaning_result.json", "cleaned.json", "cleaned.csv", "audit.csv")):
            errors.append("failed must not carry success/partial cleaning evidence")
        if isinstance(quality, dict):
            if "artifact_sha256_verified" in quality and quality["artifact_sha256_verified"] != []:
                errors.append("failed cannot claim cleaner artifact SHA-256 verification")
            if "error_artifact_present" in quality:
                reported = quality["error_artifact_present"]
                if not isinstance(reported, bool) or reported != (error_from_artifact is not None):
                    errors.append("quality_checks.error_artifact_present contradicts the error artifact")
        return errors

    cleaning_value = artifacts.get("cleaning_result.json")
    cleaning_path_text = artifact_path(cleaning_value)
    if cleaning_path_text is None:
        return errors + ["success/partial requires artifacts['cleaning_result.json']"]
    cleaning_path = Path(cleaning_path_text)
    if not cleaning_path.is_file():
        return errors + [f"cleaning_result evidence is missing: {cleaning_path}"]
    cleaning = load_json(cleaning_path)
    if not isinstance(cleaning, dict):
        return errors + ["cleaning_result.json must be an object"]
    cleaning_dir = cleaning_path.parent
    if cleaning.get("case_id") != case_id:
        errors.append("cleaning_result.case_id does not match case.case_id")
    if cleaning.get("status") != status:
        errors.append("cleaning_result.status contradicts result status/actual exit")
    cleaning_unresolved = cleaning.get("unresolved")
    if not isinstance(cleaning_unresolved, list):
        errors.append("cleaning_result.unresolved must be an array")
        cleaning_unresolved = []
    cleaning_self = checked_self_check(cleaning.get("self_check"), "cleaning_result.self_check", errors)
    if final_unresolved is not None and final_unresolved != cleaning_unresolved:
        errors.append("result.unresolved differs from cleaning_result.unresolved")
    if final_self is not None and cleaning_self is not None and final_self != cleaning_self:
        errors.append("result self_check.passed differs from cleaning_result.self_check.passed")
    effective_unresolved = final_unresolved if final_unresolved is not None else cleaning_unresolved
    effective_self = final_self if final_self is not None else cleaning_self
    if status == "success":
        if cleaning_unresolved or effective_unresolved:
            errors.append("success requires empty unresolved in result and cleaning evidence")
        if cleaning_self is not True or effective_self is not True:
            errors.append("success requires self_check.passed=true in result and cleaning evidence")
    else:
        if not cleaning_unresolved or not effective_unresolved:
            errors.append("partial requires a nonempty unresolved/failure scope")

    # Recompute every SHA-256 declared by the cleaner after merge, including both
    # snapshots and cleaned.json.  Existence checks above are not a substitute.
    declared = cleaning.get("artifacts")
    if not isinstance(declared, dict):
        errors.append("cleaning_result.artifacts must be an object")
        declared = {}
    for name, metadata in declared.items():
        if not isinstance(name, str) or not isinstance(metadata, dict):
            errors.append("invalid cleaning artifact metadata")
            continue
        relative = metadata.get("path")
        expected_hash = metadata.get("sha256")
        if not isinstance(relative, str) or not isinstance(expected_hash, str):
            errors.append(f"artifact {name!r} lacks path/sha256")
            continue
        path = cleaning_dir / relative
        if not path.is_file():
            errors.append(f"declared artifact is missing: {path}")
            continue
        if sha256_file(path) != expected_hash:
            errors.append(f"artifact SHA-256 mismatch after merge: {path}")
            continue
        final_path = artifact_path(artifacts.get(name))
        if final_path is None or Path(final_path).resolve() != path.resolve():
            errors.append(f"result artifact path does not bind cleaner declaration: {name}")
    for name in ("cleaning_result.json", "manifest.json", "run.log"):
        path = cleaning_dir / name
        final_path = artifact_path(artifacts.get(name))
        if not path.is_file() or final_path is None or Path(final_path).resolve() != path.resolve():
            errors.append(f"required run evidence/path binding is invalid: {name}")
    if isinstance(quality, dict):
        reported_verified = quality.get("artifact_sha256_verified")
        if not isinstance(reported_verified, list) or any(not isinstance(name, str) for name in reported_verified):
            errors.append("quality_checks.artifact_sha256_verified must be an array of names")
        elif set(reported_verified) != set(declared) or len(reported_verified) != len(declared):
            errors.append("artifact_sha256_verified does not equal the independently checked declarations")

    input_info = cleaning.get("input")
    rules_info = cleaning.get("rules")
    if not isinstance(input_info, dict) or not isinstance(rules_info, dict):
        errors.append("cleaning input/rules metadata must be objects")
    else:
        snapshot_name = input_info.get("snapshot")
        source_name = input_info.get("path")
        input_hash = input_info.get("sha256")
        if not isinstance(snapshot_name, str) or not isinstance(source_name, str) or not isinstance(input_hash, str):
            errors.append("cleaning input path/snapshot/hash metadata is incomplete")
        else:
            snapshot = cleaning_dir / snapshot_name
            source = Path(source_name)
            if not snapshot.is_file() or sha256_file(snapshot) != input_hash:
                errors.append("input snapshot SHA-256 mismatch after merge")
            if not source.is_file() or sha256_file(source) != input_hash:
                errors.append("original input SHA-256 differs from its declaration")
        rules_hash = rules_info.get("sha256")
        rules_source = rules_info.get("path")
        rules_snapshot = cleaning_dir / "rules_snapshot.json"
        if not isinstance(rules_hash, str) or not rules_snapshot.is_file() or sha256_file(rules_snapshot) != rules_hash:
            errors.append("rules snapshot SHA-256 mismatch after merge")
        if not isinstance(rules_source, str) or not Path(rules_source).is_file() or sha256_file(Path(rules_source)) != rules_hash:
            errors.append("original rules SHA-256 differs from its declaration")

    reproducibility = result.get("reproducibility")
    if isinstance(reproducibility, dict) and "clean_fields_sha256" in reproducibility:
        expected_script_hash = reproducibility["clean_fields_sha256"]
        actual_script_hash = sha256_file(Path(__file__).with_name("clean_fields.py"))
        if expected_script_hash != actual_script_hash:
            errors.append("reproducibility.clean_fields_sha256 does not match the installed cleaner")

    # Audit is authoritative for withheld unit conversions.  This blocks the former
    # mixed-column false success even if all summary booleans were tampered together.
    audit_path = cleaning_dir / "audit.csv"
    if audit_path.is_file():
        try:
            with audit_path.open("r", encoding="utf-8", newline="") as handle:
                audit_rows = list(csv.DictReader(handle))
            failure_count = sum(row.get("status") == "roundtrip_failed" for row in audit_rows)
            unit_stats = cleaning.get("unit_statistics")
            reported_failures = unit_stats.get("roundtrip_failures") if isinstance(unit_stats, dict) else None
            if reported_failures != failure_count:
                errors.append("unit_statistics.roundtrip_failures differs from audit.csv")
            issue_count = sum(
                isinstance(issue, dict) and issue.get("code") == "unit_roundtrip_failed"
                for issue in cleaning_unresolved
            )
            if issue_count != failure_count:
                errors.append("unit_roundtrip_failed unresolved count differs from audit.csv")
            if failure_count and (status != "partial" or cleaning_self is not False):
                errors.append("roundtrip_failed audit rows require partial status and failed self-check")
        except (OSError, UnicodeError, csv.Error) as exc:
            errors.append(f"cannot independently re-read audit.csv: {exc}")
    return errors


def validate_result(case: dict[str, Any], result: Any, require_final: bool) -> None:
    errors = preservation_errors(case["output_contract"], result)
    if not isinstance(result, dict):
        errors.append("result root is not an object")
    else:
        if result.get("case_id") != case["case_id"]:
            errors.append("case_id differs from case.case_id")
        if require_final and result.get("status") not in FINAL_STATUSES:
            errors.append("final status must be success, partial, or failed")
        reproducibility = result.get("reproducibility")
        quality_checks = result.get("quality_checks")
        has_exit_evidence = isinstance(reproducibility, dict) and "exit_code" in reproducibility
        has_match_evidence = isinstance(quality_checks, dict) and "status_matches_run_exit" in quality_checks
        if require_final and (has_exit_evidence or has_match_evidence):
            # Recompute the state relation; never certify the self-reported boolean alone.
            exit_code: int | None = None
            if not isinstance(reproducibility, dict) or "exit_code" not in reproducibility:
                errors.append("status cross-check requires reproducibility.exit_code")
            else:
                raw_exit = reproducibility["exit_code"]
                numeric_exit = isinstance(raw_exit, int) and not isinstance(raw_exit, bool)
                numeric_exit = numeric_exit or type(raw_exit).__name__ == "Decimal"
                if not numeric_exit:
                    errors.append("reproducibility.exit_code must be an integer")
                else:
                    candidate = int(raw_exit)
                    if raw_exit != candidate or candidate not in EXIT_STATUS:
                        errors.append("reproducibility.exit_code must be one of 0, 2, 1, 3, 4")
                    else:
                        exit_code = candidate
            status_consistent = False
            if exit_code is not None:
                expected_status = EXIT_STATUS[exit_code]
                status_consistent = result.get("status") == expected_status
                if not status_consistent:
                    errors.append(
                        f"status {result.get('status')!r} contradicts recomputed exit {exit_code} "
                        f"status {expected_status!r}"
                    )
            if quality_checks is not None:
                if not isinstance(quality_checks, dict) or "status_matches_run_exit" not in quality_checks:
                    errors.append("status cross-check requires quality_checks.status_matches_run_exit")
                else:
                    reported_match = quality_checks["status_matches_run_exit"]
                    if not isinstance(reported_match, bool):
                        errors.append("quality_checks.status_matches_run_exit must be boolean")
                    elif exit_code is not None and reported_match != status_consistent:
                        errors.append("quality_checks.status_matches_run_exit contradicts recomputed status/exit relation")
            if exit_code is not None:
                errors.extend(run_evidence_errors(case, result, exit_code))
        artifacts = result.get("artifacts", {})
        if artifacts is not None:
            if not isinstance(artifacts, dict):
                errors.append("artifacts is not an object")
            else:
                for name, value in artifacts.items():
                    declared_path = artifact_path(value)
                    if declared_path is None or not Path(declared_path).is_file():
                        errors.append(f"artifact does not exist: {name}={declared_path!r}")
                    elif isinstance(value, dict) and "sha256" in value:
                        expected_hash = value["sha256"]
                        if not isinstance(expected_hash, str) or sha256_file(Path(declared_path)) != expected_hash:
                            errors.append(f"final artifact SHA-256 mismatch: {name}")
    if errors:
        raise ContractFailure("; ".join(errors))


def atomic_write(path: Path, value: Any, refuse_existing: bool) -> None:
    if refuse_existing and path.exists():
        raise ContractFailure(f"refusing to overwrite existing skeleton: {path}")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        with temporary.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(json_dumps(value))
        os.replace(temporary, path)
    except OSError as exc:
        raise ContractFailure(f"cannot write {path}: {exc}") from exc


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="action", required=True)
    init = subparsers.add_parser("init", help="write an honest pending contract skeleton")
    init.add_argument("--case", required=True, type=Path)
    init.add_argument("--output", required=True, type=Path)
    merge = subparsers.add_parser("merge", help="merge actual cleaner outputs and real run exit code")
    merge.add_argument("--case", required=True, type=Path)
    merge.add_argument("--output", required=True, type=Path)
    merge.add_argument("--cleaning-dir", type=Path)
    merge.add_argument("--exit-code", required=True, type=int, help="actual clean_fields process exit code")
    merge.add_argument("--command", required=True, help="actual cleaner command line")
    merge.add_argument("--stderr-file", type=Path, help="captured cleaner stderr, if any")
    validate = subparsers.add_parser("validate", help="re-read and validate a final result")
    validate.add_argument("--case", required=True, type=Path)
    validate.add_argument("--result", required=True, type=Path)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        case = load_case(args.case)
        if args.action == "init":
            skeleton = deepcopy(case["output_contract"])
            skeleton["case_id"] = case["case_id"]
            skeleton["status"] = "pending"
            validate_result(case, skeleton, require_final=False)
            atomic_write(args.output, skeleton, refuse_existing=True)
            summary = {"status": "pending", "case_id": case["case_id"], "output": str(args.output.resolve())}
        elif args.action == "merge":
            stderr = ""
            if args.stderr_file is not None:
                try:
                    stderr = args.stderr_file.read_text(encoding="utf-8", errors="replace")
                except OSError as exc:
                    raise ContractFailure(f"cannot read stderr file: {exc}") from exc
            result = build_result(case, args.cleaning_dir, args.exit_code, args.command, stderr)
            atomic_write(args.output, result, refuse_existing=False)
            reread = load_json(args.output)
            validate_result(case, reread, require_final=True)
            summary = {"status": reread["status"], "case_id": reread["case_id"],
                       "run_exit_code": args.exit_code, "output": str(args.output.resolve()),
                       "contract_valid": True}
        else:
            result = load_json(args.result)
            validate_result(case, result, require_final=True)
            summary = {"status": result["status"], "case_id": result["case_id"],
                       "result": str(args.result.resolve()), "contract_valid": True}
        print(json_dumps(summary, indent=None).strip())
        return 0
    except ContractFailure as exc:
        print(f"result_contract: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"result_contract: I/O failure: {exc}", file=sys.stderr)
        return 4


if __name__ == "__main__":
    raise SystemExit(main())
