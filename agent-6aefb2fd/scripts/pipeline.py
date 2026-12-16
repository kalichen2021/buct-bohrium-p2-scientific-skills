#!/usr/bin/env python3
"""Executable five-stage pipeline with verified checkpoints and structured failures.

Only explicit runtime inputs are read. No formal case values or answers are embedded.
"""
from __future__ import annotations

import argparse
import math
import os
import platform
import shutil
import sys
import tempfile
import traceback
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

import matplotlib
import numpy as np
import pandas as pd
import scipy

from common import (PASS_STATUSES, RULE_VERSION, STAGES, VERSION, PipelineError,
                    append_jsonl, canonical_json, file_record, hash_value, normalized_json,
                    read_json, sha256_file, utc_now, write_json)
from plan import load_output_contract, resolve_plan
from stage_output import report_stage, visualization_stage
from stage_statistics import statistics_stage
from stages_import_clean import clean_stage, import_stage

STAGE_DIRS = {"import": "01_import", "clean": "02_clean", "statistics": "03_statistics",
              "visualization": "04_visualization", "report": "05_report"}


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Five-stage scientific tabular analysis with resumable checkpoints")
    p.add_argument("--case", default="/input/case.json", help="Actual runtime case.json")
    p.add_argument("--task", default="/input/task.md", help="Actual runtime task.md")
    p.add_argument("--materials", default="/input", help="Actual material directory or data file")
    p.add_argument("--work", default="/app/work", help="Checkpoint/work directory; new or --resume")
    p.add_argument("--output", default="/app/output", help="Final output directory")
    p.add_argument("--plan", help="UTF-8 JSON analysis plan; optional only for unambiguous auto discovery")
    p.add_argument("--resume", action="store_true", help="Reuse only verified passed checkpoints; never restart silently")
    p.add_argument("--template", default=str(Path(__file__).parent.parent / "assets" / "report_template.md"))
    return p


def _input_records(paths: dict[str, Path]) -> list[dict[str, Any]]:
    return [{"name": name, **file_record(path, role="input")} for name, path in sorted(paths.items())]


def _code_bundle_hash() -> str:
    return hash_value({path.name: sha256_file(path) for path in sorted(Path(__file__).parent.glob("*.py"))})


def _verify_resume(manifest: dict[str, Any], inputs: dict[str, Path], params: dict[str, Any]) -> None:
    if manifest.get("code_bundle_sha256") != _code_bundle_hash():
        raise PipelineError("CHECKPOINT_CODE_CHANGED",
                            "Pipeline code differs from checkpoint; use a new work directory", recoverable=False)
    expected = _input_records(inputs)
    if manifest.get("inputs") != expected:
        raise PipelineError("CHECKPOINT_INPUT_CHANGED",
                            "Input bytes/paths differ from checkpoint; use a new work directory instead of overwriting history",
                            details={"expected": expected, "checkpoint": manifest.get("inputs")})
    if manifest.get("parameters_sha256") != hash_value(params):
        raise PipelineError("CHECKPOINT_RULES_CHANGED",
                            "Rules/parameters differ from checkpoint; use a new work directory", recoverable=False)
    for output in manifest.get("outputs", []):
        path = Path(output["path"])
        if not path.exists() or sha256_file(path) != output["sha256"]:
            raise PipelineError("CHECKPOINT_ARTIFACT_CHANGED",
                                f"Checkpoint artifact missing/modified: {path}; use a new run or restore exact bytes")


def _outputs(stage_dir: Path) -> list[dict[str, Any]]:
    records = []
    for path in sorted(stage_dir.rglob("*")):
        if path.is_file() and path.name != "manifest.json":
            records.append(file_record(path))
    return records


def _archive_failure(work: Path, stage: str, stage_dir: Path) -> None:
    manifest = stage_dir / "manifest.json"
    if manifest.exists():
        archive = work / "failure_history"
        archive.mkdir(parents=True, exist_ok=True)
        target = archive / f"{stage}_{utc_now().replace(':', '-')}.json"
        shutil.copy2(manifest, target)


def run_stage(stage: str, work: Path, inputs: dict[str, Path], params: dict[str, Any],
              function: Callable[[], dict[str, Any]], resume: bool) -> dict[str, Any]:
    stage_dir = work / "stages" / STAGE_DIRS[stage]
    manifest_path = stage_dir / "manifest.json"
    if resume and manifest_path.exists():
        previous = read_json(manifest_path)
        if previous.get("status") in PASS_STATUSES:
            _verify_resume(previous, inputs, params)
            append_jsonl(work / "pipeline_log.jsonl", {"time": utc_now(), "stage": stage,
                         "event": "checkpoint_reused", "manifest": str(manifest_path)})
            return previous
        _archive_failure(work, stage, stage_dir)
        # Only a failed stage is rebuilt; passed upstream directories are untouched.
        shutil.rmtree(stage_dir)
    elif stage_dir.exists():
        raise PipelineError("WORKDIR_NOT_EMPTY",
                            f"Stage directory exists without --resume: {stage_dir}", stage=stage, recoverable=False)
    stage_dir.mkdir(parents=True, exist_ok=True)
    started = utc_now()
    append_jsonl(work / "pipeline_log.jsonl", {"time": utc_now(), "stage": stage, "event": "started"})
    base = {"stage": stage, "rule_version": RULE_VERSION, "pipeline_version": VERSION,
            "code_bundle_sha256": _code_bundle_hash(), "started_at": started,
            "inputs": _input_records(inputs), "parameters_sha256": hash_value(params),
            "parameters": normalized_json(params)}
    try:
        injected = os.environ.get("MDA_TEST_FAIL_STAGE")
        if injected == stage:
            raise PipelineError("INJECTED_TEST_FAILURE",
                                f"Synthetic test injected failure at {stage}; unset MDA_TEST_FAIL_STAGE and resume",
                                stage=stage, details={"synthetic_test_only": True})
        result = function()
        warnings = result.get("warnings", [])
        status = "passed_with_warnings" if warnings else "passed"
        manifest = {**base, "status": status, "finished_at": utc_now(), **result,
                    "outputs": _outputs(stage_dir)}
        write_json(manifest_path, manifest)
        append_jsonl(work / "pipeline_log.jsonl", {"time": utc_now(), "stage": stage,
                     "event": "passed", "status": status, "warnings": warnings})
        return manifest
    except Exception as exc:
        if isinstance(exc, PipelineError):
            error = exc.as_dict()
        elif isinstance(exc, PermissionError):
            error = PipelineError("PERMISSION_DENIED", str(exc), stage=stage, recoverable=False).as_dict()
        elif isinstance(exc, OSError):
            error = PipelineError("OS_FAILURE", str(exc), stage=stage).as_dict()
        else:
            error = PipelineError("INTERNAL_ERROR", f"{type(exc).__name__}: {exc}", stage=stage,
                                  details={"traceback": traceback.format_exc()}).as_dict()
        error["stage"] = stage
        manifest = {**base, "status": "failed", "finished_at": utc_now(), "error": error,
                    "outputs": _outputs(stage_dir)}
        write_json(manifest_path, manifest)
        append_jsonl(work / "pipeline_log.jsonl", {"time": utc_now(), "stage": stage,
                     "event": "failed", "error": error})
        raise PipelineError(error["code"], error["message"], stage=stage,
                            recoverable=error.get("recoverable", True), details=error.get("details")) from exc


def _contract_schema(contract: Any) -> dict[str, Any] | None:
    """Normalize legacy field lists while retaining nested JSON Schema keywords."""
    if isinstance(contract, list):
        properties = {str(item["name"]): dict(item) for item in contract
                      if isinstance(item, dict) and item.get("name")}
        properties.update({str(item): {} for item in contract if not isinstance(item, dict)})
        return {"type": "object", "properties": properties,
                "required": [name for name, spec in properties.items() if spec.get("required")]}
    if not isinstance(contract, dict):
        return None
    if isinstance(contract.get("properties"), dict):
        return dict(contract)
    if isinstance(contract.get("fields"), dict):
        return {**contract, "type": contract.get("type", "object"), "properties": contract["fields"]}
    if isinstance(contract.get("fields"), list):
        properties = {str(v["name"]): dict(v) for v in contract["fields"]
                      if isinstance(v, dict) and v.get("name")}
        properties.update({str(v): {} for v in contract["fields"] if not isinstance(v, dict)})
        required = list(contract.get("required", []))
        required += [name for name, spec in properties.items() if spec.get("required") and name not in required]
        return {**contract, "type": contract.get("type", "object"), "properties": properties, "required": required}
    if isinstance(contract.get("required"), list) and all(isinstance(v, str) for v in contract["required"]):
        properties = {name: {} for name in contract["required"]}
        return {**contract, "type": contract.get("type", "object"), "properties": properties}
    if "type" in contract and contract.get("type") != "object":
        return dict(contract)
    ignored = {"title", "description", "$schema", "version", "type", "items", "additionalProperties"}
    return {"type": "object", "properties": {k: v for k, v in contract.items() if k not in ignored},
            "required": []}


def _contract_fields(contract: Any) -> tuple[list[str], dict[str, Any], list[str]]:
    schema = _contract_schema(contract)
    if not schema or not isinstance(schema.get("properties"), dict):
        return [], {}, list(schema.get("required", [])) if schema else []
    properties = schema["properties"]
    return list(properties), properties, list(schema.get("required", []))


def _empty_for_schema(spec: Any) -> Any:
    kind = spec.get("type") if isinstance(spec, dict) else None
    if isinstance(kind, list):
        kind = next((v for v in kind if v != "null"), None)
    return {"object": {}, "array": [], "string": "", "boolean": False, "number": None, "integer": None}.get(kind)


def _is_json_number(value: Any) -> bool:
    """Accept every finite numeric representation produced by the JSON boundary.

    ``read_json`` deliberately uses ``parse_float=Decimal``; JSON Schema's
    ``number`` is a data-model constraint, not a Python ``float`` constraint.
    Booleans remain excluded even though Python bool subclasses int.
    """
    if isinstance(value, (bool, np.bool_)):
        return False
    if isinstance(value, Decimal):
        return value.is_finite()
    if isinstance(value, (int, np.integer)):
        return True
    if isinstance(value, (float, np.floating)):
        return math.isfinite(float(value))
    return False


def _is_json_integer(value: Any) -> bool:
    """JSON Schema integer: a JSON number with zero fractional part."""
    if not _is_json_number(value):
        return False
    if isinstance(value, Decimal):
        return value == value.to_integral_value()
    if isinstance(value, (float, np.floating)):
        return float(value).is_integer()
    return True


def _type_matches(value: Any, kind: str) -> bool:
    if kind == "object":
        return isinstance(value, dict)
    if kind == "array":
        return isinstance(value, list)
    if kind == "string":
        return isinstance(value, str)
    if kind == "boolean":
        return isinstance(value, (bool, np.bool_))
    if kind == "integer":
        return _is_json_integer(value)
    if kind == "number":
        return _is_json_number(value)
    if kind == "null":
        return value is None
    return True


def _validate_schema_value(value: Any, schema: Any, path: str,
                           violations: list[dict[str, Any]], unpopulated: list[str]) -> None:
    if not isinstance(schema, dict):
        return
    kind = schema.get("type")
    kinds = kind if isinstance(kind, list) else ([kind] if isinstance(kind, str) else [])
    if kinds and not any(_type_matches(value, item) for item in kinds):
        violations.append({"path": path, "code": "type_mismatch", "expected": kinds,
                           "actual_type": type(value).__name__})
        return
    if isinstance(value, dict):
        required = schema.get("required", [])
        if isinstance(required, list):
            for name in required:
                if not isinstance(name, str):
                    continue
                child_path = f"{path}.{name}"
                display_path = child_path[2:] if child_path.startswith("$.") else child_path
                if name not in value:
                    violations.append({"path": child_path, "code": "required_missing"})
                    unpopulated.append(display_path)
                elif value[name] in (None, "", [], {}):
                    violations.append({"path": child_path, "code": "required_placeholder"})
                    unpopulated.append(display_path)
        properties = schema.get("properties", {})
        if isinstance(properties, dict):
            for name, child_schema in properties.items():
                if name in value:
                    _validate_schema_value(value[name], child_schema, f"{path}.{name}", violations, unpopulated)
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for index, item in enumerate(value):
            _validate_schema_value(item, schema["items"], f"{path}[{index}]", violations, unpopulated)


def _apply_contract(result: dict[str, Any], contract: Any, output: Path) -> dict[str, Any]:
    names, specs, required = _contract_fields(contract)
    aliases = {
        "analysis_result": "main_results", "analysis_results": "main_results", "result": "main_results",
        "evidence": "artifacts", "source": "sources", "change_record": "change_records",
        "changes": "change_records", "logs": "log_files", "uncertainties": "uncertainty",
        "quality": "quality_checks", "checklist": "quality_checks",
        "report_path": str(output / "report.md"), "cleaned_data_path": str(output / "cleaned_data.csv"),
    }
    for name in names:
        if name not in result:
            alias = aliases.get(name)
            if isinstance(alias, str) and alias in result:
                result[name] = result[alias]
            elif name in {"report_path", "cleaned_data_path"}:
                result[name] = alias
            else:
                # Nested scientific values are never fabricated to satisfy a schema.
                result[name] = _empty_for_schema(specs.get(name))
    schema = _contract_schema(contract)
    violations: list[dict[str, Any]] = []
    unpopulated: list[str] = []
    if schema is not None:
        _validate_schema_value(result, schema, "$", violations, unpopulated)
    result["contract_compliance"] = {
        "fields_preserved": names, "required_fields": required,
        "required_fields_unpopulated": unpopulated,
        "schema_valid": not violations if schema is not None else None,
        "schema_subset": "recursive type/properties/required/items; required null/empty placeholders rejected",
        "violations": violations, "unknown_fields_preserved": True,
    }
    return result


def _copy_if_exists(source: Path, output: Path, relative: str, records: list[dict[str, Any]]) -> None:
    if not source.exists() or not source.is_file():
        return
    target = output / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    record = file_record(target)
    record["path"] = relative.replace(os.sep, "/")
    records.append(record)


def _verify_publication_outputs(manifest: dict[str, Any]) -> None:
    if manifest.get("status") not in PASS_STATUSES:
        return
    bad = []
    for record in manifest.get("outputs", []):
        path = Path(record["path"])
        if not path.is_file() or sha256_file(path) != record["sha256"]:
            bad.append(str(path))
    if bad:
        raise PipelineError("PUBLICATION_VERIFICATION_FAILED",
                            "A previously accepted artifact changed before publication; nothing was published",
                            stage=manifest.get("stage"), recoverable=False, details={"artifacts": bad})


def _atomic_publish(staging: Path, output: Path) -> None:
    """Swap a fully staged directory into place; roll back if the second rename fails."""
    output.parent.mkdir(parents=True, exist_ok=True)
    backup = output.parent / f".{output.name}.backup-{uuid.uuid4().hex}"
    had_output = output.exists()
    try:
        try:
            if had_output:
                os.replace(output, backup)
            os.replace(staging, output)
        except Exception:
            if had_output and backup.exists() and not output.exists():
                os.replace(backup, output)
            raise
        if backup.exists():
            shutil.rmtree(backup)
    finally:
        # Only the mkdtemp directory owned by this publication is eligible.
        # Never sweep a prefix glob: similarly named user directories survive.
        if (staging.exists() and staging.parent.resolve() == output.parent.resolve()
                and staging.name.startswith(f".{output.name}.staging-")):
            shutil.rmtree(staging)


def finalize(case: dict[str, Any], contract: Any, contract_origin: str | None,
             work: Path, output: Path, plan_snapshot: dict[str, Any] | None,
             error: dict[str, Any] | None = None,
             current_manifests: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Publish only this attempt's verified stages as one isolated generation.

    On an exception the caller supplies only checkpoints actually accepted in this
    attempt (plus the newly failed manifest). Old downstream manifests/artifacts are
    never consulted, so a failed resume cannot mix tampered data with an old pass.
    """
    if current_manifests is None:
        current_manifests = []
        if error is None:
            for stage in STAGES:
                path = work / "stages" / STAGE_DIRS[stage] / "manifest.json"
                if path.exists():
                    current_manifests.append(read_json(path))
    stage_manifests = list(current_manifests)
    for manifest in stage_manifests:
        _verify_publication_outputs(manifest)
    passed_stages = {m["stage"] for m in stage_manifests if m.get("status") in PASS_STATUSES}
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{output.name}.staging-", dir=str(output.parent)))
    publication_id = uuid.uuid4().hex
    case_id = str(case.get("case_id", case.get("id", "unknown")))
    records: list[dict[str, Any]] = []
    directories = {stage: work / "stages" / STAGE_DIRS[stage] for stage in STAGES}
    copies = [
        ("import", directories["import"] / "imported_raw.csv", "imported_raw.csv"),
        ("import", directories["import"] / "import_schema.json", "import_schema.json"),
        ("import", directories["import"] / "non_finite_audit.json", "non_finite_audit.json"),
        ("import", directories["import"] / "query.sql", "query.sql"),
        ("clean", directories["clean"] / "cleaned_data.csv", "cleaned_data.csv"),
        ("clean", directories["clean"] / "quality.json", "quality.json"),
        ("clean", directories["clean"] / "row_changes.csv", "row_changes.csv"),
        ("clean", directories["clean"] / "cell_changes.csv", "cell_changes.csv"),
        ("clean", directories["clean"] / "outlier_flags.csv", "outlier_flags.csv"),
        ("clean", directories["clean"] / "removed_rows.csv", "removed_rows.csv"),
        ("statistics", directories["statistics"] / "descriptive_statistics.csv", "descriptive_statistics.csv"),
        ("statistics", directories["statistics"] / "statistics.json", "statistics.json"),
        ("visualization", directories["visualization"] / "figures.json", "figures.json"),
        ("report", directories["report"] / "report.md", "report.md"),
        ("report", directories["report"] / "report_values.json", "report_values.json"),
        ("report", directories["report"] / "consistency.json", "consistency.json"),
        ("report", directories["report"] / "checklist.json", "checklist.json"),
    ]
    if "import" in passed_stages:
        for source in directories["import"].glob("source_snapshot.*"):
            copies.append(("import", source, source.name))
    if "visualization" in passed_stages:
        for source in directories["visualization"].glob("*"):
            if source.suffix.lower() in {".png", ".csv"}:
                copies.append(("visualization", source, source.name))
    for stage, source, relative in copies:
        if stage in passed_stages:
            _copy_if_exists(source, staging, relative, records)
    if plan_snapshot is not None:
        write_json(staging / "analysis_plan.json", plan_snapshot)
        record = file_record(staging / "analysis_plan.json")
        record["path"] = "analysis_plan.json"
        records.append(record)
    for source in sorted(Path(__file__).parent.glob("*.py")):
        _copy_if_exists(source, staging, f"code/{source.name}", records)
    log_files = []
    if (work / "pipeline_log.jsonl").exists():
        _copy_if_exists(work / "pipeline_log.jsonl", staging, "pipeline_log.jsonl", records)
        log_files.append("pipeline_log.jsonl")
    for stage in STAGES:
        if stage not in {m["stage"] for m in stage_manifests}:
            continue
        source = directories[stage] / "log.jsonl"
        if source.exists():
            relative = f"stage_logs/{stage}.jsonl"
            _copy_if_exists(source, staging, relative, records)
            log_files.append(relative)

    # A failed publication receives a new, explicitly negative consistency document;
    # an old passed=true report is neither copied nor read.
    if error is not None or "report" not in passed_stages:
        failure_consistency = {"passed": False, "publication_id": publication_id,
                               "scope": "current failed/partial publication",
                               "reason": (error or {}).get("code", "REPORT_NOT_COMPLETED"),
                               "checks": []}
        write_json(staging / "consistency.json", failure_consistency)
        record = file_record(staging / "consistency.json")
        record["path"] = "consistency.json"
        records.append(record)

    stats = read_json(staging / "statistics.json") if (staging / "statistics.json").exists() else None
    failed_inferences = sum(1 for i in (stats or {}).get("inferences", []) if i.get("status") == "failed")
    report_done = "report" in passed_stages
    any_passed = bool(passed_stages)
    status = ("failed" if not any_passed else
              "partial" if error or failed_inferences or not report_done else "success")
    sources = []
    schema_path = staging / "import_schema.json"
    if schema_path.exists():
        schema = read_json(schema_path)
        source_info = dict(schema["source"])
        original_path = Path(source_info.get("path", ""))
        if original_path.exists():
            source_info["sha256"] = sha256_file(original_path)
        sources.append(source_info)
    quality = read_json(staging / "quality.json") if (staging / "quality.json").exists() else {}
    uncertainties = []
    if report_done:
        report_manifest = next(m for m in stage_manifests if m["stage"] == "report")
        uncertainties = list(report_manifest.get("details", {}).get("uncertainties", []))
    if error:
        uncertainties.append(f"未完成：{error.get('code')}；{error.get('message')}")
    if case_id == "unknown":
        uncertainties.append("case.json 未提供 case_id/id，使用 unknown。")
    main_results = None
    if stats:
        main_results = {"resolved_design": stats.get("resolved_design"), "rows": stats.get("rows"),
                        "descriptive": stats.get("descriptive"), "inferences": stats.get("inferences")}
    quality_checks = read_json(staging / "consistency.json") if (staging / "consistency.json").exists() else None
    result = {
        "case_id": case_id, "status": status,
        "summary": ("Five-stage analysis completed; see report and evidence." if status == "success" else
                    "Partial/failed analysis; only checkpoints verified in this attempt are published."),
        "main_results": main_results, "sources": sources, "uncertainty": uncertainties,
        "change_records": quality, "artifacts": records,
        "stages": [{"stage": m["stage"], "status": m["status"], "manifest": "checkpoints.json",
                    "error": m.get("error")} for m in stage_manifests],
        "quality_checks": quality_checks, "log_files": log_files, "output_contract": contract,
        "failure": error, "pipeline_version": VERSION, "rule_version": RULE_VERSION,
        "publication_id": publication_id,
    }
    result = _apply_contract(result, contract, output)
    compliance = result["contract_compliance"]
    if (compliance["required_fields_unpopulated"] or compliance["schema_valid"] is False) and result["status"] == "success":
        result["status"] = "partial"
        result["summary"] = "Analysis completed, but recursive output_contract validation failed; see contract_compliance."
        result["uncertainty"].append("output_contract 存在必填占位/缺失或递归类型违规，状态降为 partial；未伪造嵌套主结果。")
    write_json(staging / "checkpoints.json", {"publication_id": publication_id, "stages": stage_manifests})
    write_json(staging / "publication.json", {
        "publication_id": publication_id, "status": result["status"],
        "verified_stages": sorted(passed_stages), "current_stages": [m["stage"] for m in stage_manifests],
        "excluded_stages": [stage for stage in STAGES if stage not in {m["stage"] for m in stage_manifests}],
        "failure": error, "atomic_directory_swap": True,
        "policy": "only outputs whose current-attempt manifest hashes verify are copied; failed and stale downstream artifacts excluded",
    })
    evidence = {"case_id": case_id, "publication_id": publication_id,
                "pipeline_version": VERSION, "rule_version": RULE_VERSION,
                "runtime": {"python": platform.python_version(), "platform": platform.platform(),
                            "numpy": np.__version__, "pandas": pd.__version__, "scipy": scipy.__version__,
                            "matplotlib": matplotlib.__version__},
                "contract_origin": contract_origin, "artifacts": records,
                "checkpoints": "checkpoints.json", "publication": "publication.json"}
    write_json(staging / "evidence_manifest.json", evidence)
    write_json(staging / "result.json", result)
    _atomic_publish(staging, output)
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    case_path, task_path = Path(args.case), Path(args.task)
    materials, work, output = Path(args.materials), Path(args.work), Path(args.output)
    case: dict[str, Any] = {}
    contract = None
    contract_origin = None
    plan_snapshot = None
    current_manifests: list[dict[str, Any]] = []
    try:
        case = read_json(case_path)
        if not isinstance(case, dict):
            raise PipelineError("INVALID_CASE", "case.json must be an object", stage="import")
        if not task_path.exists():
            raise PipelineError("MISSING_TASK", f"task.md not found: {task_path}", stage="import")
        contract, contract_origin = load_output_contract(case, materials)
        if work.exists() and any(work.iterdir()) and not args.resume:
            supplied_plan = Path(args.plan).resolve() if args.plan else None
            unexpected = [path for path in work.iterdir()
                          if supplied_plan is None or path.resolve() != supplied_plan]
            if unexpected:
                raise PipelineError("WORKDIR_NOT_EMPTY",
                                    f"Only the explicit --plan may pre-exist in a new work directory: {work}",
                                    recoverable=False, details=[str(path) for path in unexpected])
        if output.exists() and any(output.iterdir()) and not args.resume:
            raise PipelineError("OUTPUT_NOT_EMPTY", f"Use a new output directory or --resume: {output}", recoverable=False)
        work.mkdir(parents=True, exist_ok=True); output.mkdir(parents=True, exist_ok=True)
        plan, inventory = resolve_plan(materials, Path(args.plan) if args.plan else None)
        plan_snapshot = {"plan": plan, "source_inventory": inventory}
        snapshot_path = work / "analysis_plan.json"
        if args.resume and snapshot_path.exists():
            previous = read_json(snapshot_path)
            if canonical_json(previous) != canonical_json(plan_snapshot):
                raise PipelineError("CHECKPOINT_RULES_CHANGED", "Resolved plan differs; use a new work directory", recoverable=False)
        else:
            write_json(snapshot_path, plan_snapshot)
        shutil.copy2(case_path, work / "input_case.json")
        shutil.copy2(task_path, work / "input_task.md")
        write_json(work / "runtime.json", {"python": platform.python_version(), "numpy": np.__version__,
                   "pandas": pd.__version__, "scipy": scipy.__version__, "matplotlib": matplotlib.__version__,
                   "platform": platform.platform()})
        paths = {stage: work / "stages" / STAGE_DIRS[stage] for stage in STAGES}
        template = Path(args.template)
        source_path = Path(plan["source"]["path"])
        common_inputs = {"case": case_path, "task": task_path, "plan": snapshot_path}
        import_inputs = {**common_inputs, "source": source_path}
        current_manifests.append(run_stage(
            "import", work, import_inputs, plan["source"], lambda: import_stage(plan, paths["import"]), args.resume))
        clean_inputs = {"imported": paths["import"] / "imported_raw.csv",
                        "schema": paths["import"] / "import_schema.json",
                        "non_finite_audit": paths["import"] / "non_finite_audit.json",
                        "upstream_manifest": paths["import"] / "manifest.json", "plan": snapshot_path}
        current_manifests.append(run_stage(
            "clean", work, clean_inputs, {"fields": plan["fields"], "cleaning": plan["cleaning"]},
            lambda: clean_stage(plan, paths["import"], paths["clean"]), args.resume))
        stats_inputs = {"cleaned": paths["clean"] / "cleaned_data.csv", "quality": paths["clean"] / "quality.json",
                        "upstream_manifest": paths["clean"] / "manifest.json", "plan": snapshot_path}
        current_manifests.append(run_stage(
            "statistics", work, stats_inputs, plan["analysis"],
            lambda: statistics_stage(plan, paths["clean"], paths["statistics"]), args.resume))
        viz_inputs = {"statistics": paths["statistics"] / "statistics.json",
                      "descriptive": paths["statistics"] / "descriptive_statistics.csv",
                      "upstream_manifest": paths["statistics"] / "manifest.json", "plan": snapshot_path}
        current_manifests.append(run_stage(
            "visualization", work, viz_inputs, {"plot_version": VERSION},
            lambda: visualization_stage(plan, paths["statistics"], paths["visualization"]), args.resume))
        report_inputs = {"schema": paths["import"] / "import_schema.json", "quality": paths["clean"] / "quality.json",
                         "statistics": paths["statistics"] / "statistics.json", "figures": paths["visualization"] / "figures.json",
                         "import_manifest": paths["import"] / "manifest.json", "clean_manifest": paths["clean"] / "manifest.json",
                         "statistics_manifest": paths["statistics"] / "manifest.json", "viz_manifest": paths["visualization"] / "manifest.json",
                         "template": template, "plan": snapshot_path}
        current_manifests.append(run_stage(
            "report", work, report_inputs, {"template_sha256": sha256_file(template), "report": plan.get("report", {})},
            lambda: report_stage(plan, paths["import"], paths["clean"], paths["statistics"], paths["visualization"],
                                 paths["report"], str(case.get("case_id", case.get("id", "unknown"))), template), args.resume))
        result = finalize(case, contract, contract_origin, work, output, plan_snapshot,
                          current_manifests=current_manifests)
        print(json_message(result["status"], str(output / "result.json")))
        return 0 if result["status"] == "success" else 3
    except Exception as exc:
        if isinstance(exc, PipelineError):
            error = exc.as_dict()
        elif isinstance(exc, PermissionError):
            error = PipelineError("PERMISSION_DENIED", str(exc), recoverable=False).as_dict()
        else:
            error = PipelineError("INTERNAL_ERROR", f"{type(exc).__name__}: {exc}",
                                  details={"traceback": traceback.format_exc()}).as_dict()
        try:
            if not case:
                case = {"case_id": "unknown"}
            failed_stage = error.get("stage")
            if failed_stage in STAGES and failed_stage not in {m.get("stage") for m in current_manifests}:
                failed_manifest_path = work / "stages" / STAGE_DIRS[failed_stage] / "manifest.json"
                if failed_manifest_path.exists():
                    failed_manifest = read_json(failed_manifest_path)
                    if failed_manifest.get("status") == "failed":
                        current_manifests.append(failed_manifest)
            result = finalize(case, contract, contract_origin, work, output, plan_snapshot, error,
                              current_manifests=current_manifests)
            print(json_message(result["status"], str(output / "result.json"), error), file=sys.stderr)
        except Exception as final_exc:
            print(f"FATAL: {error}; finalize failed: {final_exc}", file=sys.stderr)
            return 4
        return 2


def json_message(status: str, result: str, error: dict[str, Any] | None = None) -> str:
    import json
    return json.dumps({"status": status, "result": result, "error": error}, ensure_ascii=False)


if __name__ == "__main__":
    raise SystemExit(main())
