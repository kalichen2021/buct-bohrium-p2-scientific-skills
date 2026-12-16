#!/usr/bin/env python3
"""Runtime wrapper: preserve case/output_contract and deliver audited artifacts.

The caller must inspect the real case/task/materials and supply an explicit data
file, plotting specification, and (for SQLite) read-only query.  This wrapper
never fills scientific answers from dataset names.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
from pathlib import Path
import shutil
import sys
import traceback

import visualize


def read_json(path: Path, required=True):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if required:
            raise visualize.PlotError(f"Required JSON file not found: {path}", "usage")
        return None
    except Exception as exc:
        raise visualize.PlotError(f"Cannot read UTF-8 JSON {path}: {exc}", "schema")


def sha256(path: Path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def inventory(root: Path):
    if not root.is_dir():
        raise visualize.PlotError(f"Input directory not found: {root}", "usage")
    records = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            records.append({"path": str(path), "type": "symlink", "action": "not_followed"})
        elif path.is_file():
            try:
                records.append({"path": str(path.resolve()), "relative_path": str(path.relative_to(root)),
                                "bytes": path.stat().st_size, "sha256": sha256(path),
                                "suffix": path.suffix.lower()})
            except PermissionError as exc:
                records.append({"path": str(path), "error": f"Permission denied: {exc}"})
    return records


def get_contract(case: dict, contract_path: Path | None, input_dir: Path):
    if contract_path:
        return read_json(contract_path), str(contract_path)
    candidate = input_dir / "output_contract.json"
    if candidate.is_file():
        return read_json(candidate), str(candidate)
    if isinstance(case, dict) and "output_contract" in case:
        value = case["output_contract"]
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                # Preserve a non-JSON contract verbatim rather than guessing.
                pass
        return value, "case.json:output_contract"
    return {}, "not provided; additive fields only"


def base_result(case, contract, task_path, input_data, query):
    # A dict contract is copied key-for-key.  A non-dict contract is also kept verbatim.
    result = copy.deepcopy(contract) if isinstance(contract, dict) else {}
    if not isinstance(contract, dict):
        result["original_output_contract"] = copy.deepcopy(contract)
    case_id = case.get("case_id", case.get("id")) if isinstance(case, dict) else None
    result["case_id"] = case_id
    result["status"] = "running"
    result["sources"] = [{"path": str(task_path.resolve()), "role": "task statement",
                          "sha256": sha256(task_path)},
                         {"path": str(input_data.resolve()), "role": "scientific source data",
                          "exists": input_data.is_file()}]
    if input_data.is_file():
        result["sources"][1]["sha256"] = sha256(input_data)
    else:
        result["sources"][1]["error"] = "Selected input does not exist as a file; plotting will fail explicitly."
    if query:
        result["sources"][1]["query"] = query
    result["uncertainty"] = ["Not finalized; execution is running."]
    result["change_records"] = [{"stage": "initialization", "changes": "No scientific values changed yet."}]
    return result


def uncertainty_text(value) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def write_result(output_dir: Path, result):
    visualize.json_dump(output_dir / "result.json", result)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True, type=Path, help="Actual /input/case.json")
    parser.add_argument("--task", required=True, type=Path, help="Actual /input/task.md")
    parser.add_argument("--input-dir", required=True, type=Path, help="Actual materials directory")
    parser.add_argument("--input-data", required=True, type=Path, help="Selected actual CSV/TSV/JSON/SQLite")
    parser.add_argument("--spec", required=True, type=Path, help="Case-specific JSON, normally under /app/work")
    parser.add_argument("--work-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--output-contract", type=Path, help="Optional standalone output_contract JSON")
    parser.add_argument("--task-status", choices=["success", "partial"], default="success",
                        help="Use partial when plotting succeeded but any requested task component remains incomplete")
    parser.add_argument("--query", help="Explicit read-only SELECT/WITH for SQLite")
    args = parser.parse_args(argv)
    result = None
    try:
        args.work_dir.mkdir(parents=True, exist_ok=True)
        args.output_dir.mkdir(parents=True, exist_ok=True)
        case = read_json(args.case)
        if not isinstance(case, dict):
            raise visualize.PlotError("case.json must contain an object.", "schema")
        task_text = args.task.read_text(encoding="utf-8")
        if not task_text.strip():
            raise visualize.PlotError("task.md is empty.", "schema")
        contract, contract_origin = get_contract(case, args.output_contract, args.input_dir)
        result = base_result(case, contract, args.task, args.input_data, args.query)
        result["sources"].insert(0, {"path": str(args.case.resolve()), "role": "case definition",
                                     "sha256": sha256(args.case)})
        result["sources"].append({"path": contract_origin, "role": "output contract origin"})
        write_result(args.output_dir, result)  # early honest partial result
        visualize.json_dump(args.output_dir / "output_contract_snapshot.json",
                            {"origin": contract_origin, "content": contract})
        files = inventory(args.input_dir)
        visualize.json_dump(args.output_dir / "material_inventory.json", files)
        shutil.copyfile(args.case, args.output_dir / "case_snapshot.json")
        shutil.copyfile(args.task, args.output_dir / "task_snapshot.md")
        shutil.copyfile(Path(__file__), args.output_dir / "run_case_code.py")
        audit = visualize.run(args.input_data, args.spec, args.output_dir, args.query)
        result["status"] = "partial" if audit["status"] == "partial" else args.task_status
        result["analysis_results"] = {
            "figure_count": len(audit["figures"]),
            "cleaning": audit["cleaning"],
            "figure_summaries": [{"figure_id": f["id"], "chart": f["chart"],
                                  "status": f.get("status", "success"),
                                  "n": f["sample_size"], "data": f["data_snapshot"],
                                  "warnings": f.get("warnings", []),
                                  "caption": f["caption"], "exports": f["exports"]}
                                 for f in audit["figures"]],
        }
        result["figures"] = result["analysis_results"]["figure_summaries"]
        result["quality_checks"] = {"audit": "audit.json", "manifest": "manifest.json",
                                    "validation": audit["validation"],
                                    "font": audit["font"],
                                    "material_inventory": "material_inventory.json"}
        result["reproduction"] = {"code": ["plotting_code.py", "run_case_code.py"],
                                  "specification": "executed_spec.json",
                                  "source_snapshot": audit["source_snapshot"],
                                  "task_snapshot": "task_snapshot.md",
                                  "case_snapshot": "case_snapshot.json",
                                  "output_contract_snapshot": "output_contract_snapshot.json"}
        spec = read_json(args.spec)
        uncertainties = spec.get("uncertainty", [])
        if isinstance(uncertainties, str):
            uncertainties = [uncertainties]
        if not isinstance(uncertainties, list):
            raise visualize.PlotError("spec.uncertainty must be a string or array.", "schema")
        if spec.get("case_id") != result.get("case_id"):
            uncertainties.append(f"Specification case_id {spec.get('case_id')!r} differs from actual case_id {result.get('case_id')!r}; result.json uses the actual case_id.")
        limitations = [f.get("limitations") for f in spec.get("figures", []) if f.get("limitations")]
        result["uncertainty"] = (uncertainties + limitations +
                                 [uncertainty_text(w) for w in audit.get("warnings", [])] +
                                 audit.get("partial_reasons", []))
        if audit["status"] == "partial" and args.task_status == "success":
            result["uncertainty"].append("Plotting and structural validation completed, but overall status was forced to partial for the audited data/font/KDE reasons listed above.")
        if args.task_status == "partial":
            result["uncertainty"].append("Caller marked the overall task partial: plotting succeeded, but one or more requested components remain incomplete as declared above.")
        if not result["uncertainty"]:
            result["uncertainty"] = ["No additional uncertainty was declared by the caller; interpret only within the actual task and source data."]
        result["change_records"] = [
            {"stage": "input", "changes": "Original case, task, and selected source were snapshotted; no source mutation."},
            {"stage": "cleaning", "changes": audit["cleaning"]},
            {"stage": "visualization", "changes": "Only the explicit mappings, filters, aggregations, transforms, and tests in executed_spec.json were applied."},
            {"stage": "validation", "changes": "Exports were checked for existence, non-empty content, dimensions/format and provenance metadata."},
        ]
        result["output_contract_preservation"] = {
            "origin": contract_origin,
            "original_keys": list(contract.keys()) if isinstance(contract, dict) else None,
            "all_original_keys_retained": all(k in result for k in contract) if isinstance(contract, dict) else True,
        }
        write_result(args.output_dir, result)
        label = "PARTIAL" if result["status"] == "partial" else "SUCCESS"
        print(f"{label}: case result and figures written to {args.output_dir.resolve()}")
        return 0
    except visualize.PlotError as exc:
        code = visualize.EXIT_CODES.get(exc.kind, 1)
        message = f"ERROR[{exc.kind}]: {exc}"
        print(message, file=sys.stderr)
    except PermissionError as exc:
        code = visualize.EXIT_CODES["permission"]
        message = f"ERROR[permission]: {exc}"
        print(message, file=sys.stderr)
    except Exception as exc:
        code = visualize.EXIT_CODES["internal"]
        message = f"ERROR[internal]: {type(exc).__name__}: {exc}"
        print(message, file=sys.stderr)
        if __import__("os").environ.get("PLOT_DEBUG") == "1":
            traceback.print_exc()
    if result is not None:
        result["status"] = "failed"
        result["uncertainty"] = [message, "Partial artifacts, if any, are not a complete scientific answer."]
        result.setdefault("change_records", []).append({"stage": "failure", "changes": message})
        try:
            write_result(args.output_dir, result)
        except Exception as write_exc:
            print(f"ERROR[permission]: could not write failure result: {write_exc}", file=sys.stderr)
            return visualize.EXIT_CODES["permission"]
    return code


if __name__ == "__main__":
    sys.exit(main())
