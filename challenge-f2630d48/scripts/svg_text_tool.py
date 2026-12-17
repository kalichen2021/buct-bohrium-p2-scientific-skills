#!/usr/bin/env python3
"""Apply unique whole-SVG-text patches and audit them; stdlib only."""
import argparse
import hashlib
import json
import os
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path


def read(path):
    return Path(path).read_bytes().decode("utf-8")


def dump(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def publish_no_overwrite(path, data):
    """Atomically publish without replacing an existing path."""
    path = Path(path)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
        os.link(temporary, path)
    finally:
        os.unlink(temporary)


def text_element(snippet, expected_id):
    node = ET.fromstring(snippet)
    if node.tag.rsplit("}", 1)[-1] != "text" or node.get("id") != expected_id:
        raise ValueError(f"patch {expected_id!r} must be one complete <text> with that id")
    for child in node.iter():
        if child is not node and child.tag.rsplit("}", 1)[-1] != "tspan":
            raise ValueError(f"patch {expected_id!r} may contain only <tspan> children")


def text_nodes(root):
    values = {}
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1] == "text" and node.get("id"):
            values[node.get("id")] = "".join(node.itertext())
    return values


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source")
    parser.add_argument("plan")
    parser.add_argument("output")
    parser.add_argument("--audit", required=True)
    parser.add_argument("--labels", required=True)
    args = parser.parse_args()
    source = read(args.source)
    plan_text = read(args.plan)
    plan = json.loads(plan_text)
    patches = plan["patches"]
    if not patches:
        raise ValueError("patches must be non-empty")
    ids = [p["id"] for p in patches]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate patch id")
    corrected = source
    for patch in patches:
        old, new = patch["old"], patch["new"]
        if not old or old == new:
            raise ValueError(f"invalid old/new snippet for {patch['id']}")
        text_element(old, patch["id"])
        text_element(new, patch["id"])
        if source.count(old) != 1 or corrected.count(old) != 1:
            raise ValueError(f"old snippet for {patch['id']} is not unique")
        corrected = corrected.replace(old, new, 1)

    restored = corrected
    for patch in reversed(patches):
        if restored.count(patch["new"]) != 1:
            raise ValueError(f"new snippet for {patch['id']} is not unique")
        restored = restored.replace(patch["new"], patch["old"], 1)
    non_target_unchanged = restored == source

    root = ET.fromstring(corrected)
    nodes = {}
    duplicates = []
    for node in root.iter():
        node_id = node.get("id")
        if node_id:
            if node_id in nodes:
                duplicates.append(node_id)
            nodes[node_id] = node
    source_text = text_nodes(ET.fromstring(source))
    output_text = text_nodes(root)
    non_target_ids = sorted((set(source_text) | set(output_text)) - set(ids))
    changed_non_target_text = [i for i in non_target_ids if source_text.get(i) != output_text.get(i)]
    checks = []
    forbidden_checks = []
    for patch in patches:
        node = nodes.get(patch["id"])
        if node is None:
            raise ValueError(f"missing output id {patch['id']}")
        actual_text = "".join(node.itertext())
        spans = [c for c in list(node) if c.tag.rsplit("}", 1)[-1] == "tspan"]
        actual_lines = ["".join(c.itertext()) for c in spans] if spans else [actual_text]
        errors = []
        if "expected_text" in patch and actual_text != patch["expected_text"]:
            errors.append("expected_text mismatch")
        if "expected_lines" in patch and actual_lines != patch["expected_lines"]:
            errors.append("expected_lines mismatch")
        patch_forbidden_checks = []
        for forbidden in patch.get("forbidden", []):
            if not isinstance(forbidden, str) or not forbidden:
                raise ValueError(f"forbidden entries for {patch['id']} must be non-empty strings")
            locations = []
            start = corrected.find(forbidden)
            while start != -1:
                locations.append({"offset": start,
                                  "line": corrected.count("\n", 0, start) + 1,
                                  "column": start - corrected.rfind("\n", 0, start)})
                start = corrected.find(forbidden, start + len(forbidden))
            check = {"id": patch["id"], "forbidden": forbidden,
                     "forbidden_absent": not locations, "occurrence_count": len(locations),
                     "locations": locations}
            patch_forbidden_checks.append(check)
            forbidden_checks.append(check)
            if locations:
                where = ", ".join(f"line {p['line']}, column {p['column']}" for p in locations)
                errors.append(f"forbidden text remains in final SVG: {forbidden} ({where})")
        checks.append({"id": patch["id"], "expected_text": patch.get("expected_text"),
                       "expected_lines": patch.get("expected_lines"), "actual_text": actual_text,
                       "actual_lines": actual_lines, "forbidden": patch.get("forbidden", []),
                       "forbidden_absent": all(c["forbidden_absent"] for c in patch_forbidden_checks),
                       "forbidden_checks": patch_forbidden_checks,
                       "passed": not errors, "errors": errors})
    forbidden_absent = all(c["forbidden_absent"] for c in forbidden_checks)
    validation_passed = (non_target_unchanged and not changed_non_target_text and not duplicates
                         and forbidden_absent and all(c["passed"] for c in checks))
    output_path = Path(args.output)
    output_preexisted = output_path.exists() or output_path.is_symlink()
    output_written = False
    output_error = None
    if output_preexisted:
        output_error = "output path already exists; refusing to overwrite or delete it"
    elif validation_passed:
        try:
            publish_no_overwrite(output_path, corrected.encode("utf-8"))
            output_written = True
        except FileExistsError:
            output_preexisted = True
            output_error = "output path appeared during publishing; refused to overwrite or delete it"
        except OSError as exc:
            output_error = f"atomic publish failed: {exc}"
    all_passed = validation_passed and output_written
    dump(args.audit, {"case_id": plan["case_id"], "source_sha256": sha(source),
                      "output_sha256": sha(corrected) if output_written else None,
                      "plan_sha256": sha(plan_text),
                      "patch_count": len(patches), "non_target_svg_unchanged": non_target_unchanged,
                      "non_target_text_ids_checked": non_target_ids,
                      "changed_non_target_text_ids": changed_non_target_text,
                      "duplicate_output_ids": duplicates,
                      "forbidden_absent": forbidden_absent,
                      "forbidden_scope": "entire_final_svg",
                      "forbidden_checks": forbidden_checks,
                      "output_preexisted": output_preexisted, "output_error": output_error,
                      "output_written": output_written, "all_passed": all_passed,
                      "method": "unique exact patches; entire-final-SVG forbidden scan; non-target DOM text; reverse-patch byte equality; atomic no-overwrite publish"})
    dump(args.labels, {"case_id": plan["case_id"], "requested_language": plan["language"],
                       "method": "SVG DOM text compared with input-provided expectations; every forbidden string scanned in the entire final SVG; no OCR",
                       "forbidden_absent": forbidden_absent, "forbidden_scope": "entire_final_svg",
                       "all_passed": all(c["passed"] for c in checks), "labels": checks})
    return 0 if all_passed else 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, ET.ParseError, json.JSONDecodeError) as exc:
        print(f"svg_text_tool: {exc}", file=sys.stderr)
        sys.exit(2)
