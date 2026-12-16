#!/usr/bin/env python3
"""Portable adversarial smoke tests using synthetic inputs only (no official cases)."""
from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

import numpy as np
import pandas as pd
from scipy import stats


HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "analyze.py"


def load_module():
    spec = importlib.util.spec_from_file_location("auditable_analyze_self_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-root", help="Optional parent for temporary synthetic test artifacts")
    args = parser.parse_args()
    if args.work_root:
        Path(args.work_root).mkdir(parents=True, exist_ok=True)
    checks = []

    def check(name, condition, detail=None):
        checks.append({"check": name, "passed": bool(condition), "detail": detail})

    with tempfile.TemporaryDirectory(prefix="statistical_self_test_", dir=args.work_root) as temporary:
        root = Path(temporary)
        rows = []
        for exposure, outcome, count in [("x", "no", 1), ("x", "yes", 6), ("y", "no", 5), ("y", "yes", 2)]:
            rows.extend((f"s{len(rows)+1}", exposure, outcome) for _ in range(count))
        pd.DataFrame(rows, columns=["id", "exposure", "outcome"]).to_csv(root / "sparse.csv", index=False)
        pd.DataFrame([
            ("k1", "A", 1.0), ("k1", "A", 1.0), ("k1", "A", 9.0), ("k1", "A", 9.0),
            ("k2", "A", 2.0), ("k2", "A", 2.0), ("k2", "A", 8.0), ("k2", "A", 8.0),
        ], columns=["record_id", "group", "value_mg"]).to_csv(root / "conflict.csv", index=False)
        pd.DataFrame([
            ("k1", "A", "bad-a"), ("k1", "A", "bad-a"), ("k1", "A", "bad-b"), ("k1", "A", "bad-b"),
        ], columns=["record_id", "group", "value_mg"]).to_csv(root / "raw_conflict.csv", index=False)
        pd.DataFrame([
            ("k1", "A", 1.0), ("k1", "A", 1.0), ("k2", "A", 2.0), ("k2", "A", 2.0),
        ], columns=["record_id", "group", "value_mg"]).to_csv(root / "identical.csv", index=False)
        # Raw-text attacks: numeric-looking identifiers must never be normalised.
        (root / "raw_keys.csv").write_text(
            "record_id,group,value_mg,unused_numeric\n"
            "01,A,01,01\n1,A,1.0,1\n1.0,A,1e0,1.0\n01.0,A, 2 ,001\n"
            "1e0,A,3,1e0\n1E0,A,4,01.0\n 1,A,5, 1\n1 ,A,6,1 \n", encoding="utf-8")
        (root / "raw_exact.csv").write_text(
            "record_id,group,value_mg\n01,A,1\n1,A,1.0\n1,A,1.0\n", encoding="utf-8")
        (root / "raw_numeric_conflict.csv").write_text(
            "record_id,group,value_mg\nk,A,1\nk,A,1.0\n", encoding="utf-8")
        (root / "missing_keys.csv").write_text(
            "record_id,group,value_mg\n,A,1\n,A,1\nnull,A,2\nnull,A,2\n"
            "NA,A,3\nNA,A,3\n ,A,4\n ,A,4\n", encoding="utf-8")
        (root / "composite.csv").write_text(
            "record_id,site,group,value_mg\n01,s1,A,1\n01,s2,A,2\n01,s1,A,1\n1,s1,A,3\n", encoding="utf-8")
        with sqlite3.connect(root / "raw_keys.sqlite") as connection:
            connection.execute("CREATE TABLE records(record_id TEXT, grp TEXT, value_mg REAL, unused_numeric TEXT)")
            connection.executemany("INSERT INTO records VALUES(?,?,?,?)", [
                ("01", "A", 1.0, "01"), ("1", "A", 1.0, "1"),
                (None, "A", 2.0, "NULL"), (None, "A", 2.0, "NULL"),
                ("", "A", 3.0, ""), ("", "A", 3.0, ""),
            ])
        connection.close()
        pd.DataFrame([(1, None), (2, None), (3, 2.0)], columns=["id", "value_mg"]).to_csv(root / "missing.csv", index=False)
        # Group-coverage attacks: C has an extra incomplete row, A has an extra
        # incomplete value, and an empty group key must remain missing rather than
        # becoming an unknown substantive group.  Unknown-group row counts are
        # therefore deliberately different from complete-case counts.
        coverage_rows = []
        for label, values in {"A": [1, 2, 3], "B": [2, 3, 5], "C": [3, 5, 8], "D": [4, 6, 10]}.items():
            coverage_rows.extend((label, value) for value in values)
        coverage_rows.extend([("C", None), ("A", None), ("", 30)])
        pd.DataFrame(coverage_rows, columns=["group", "value_mg"]).to_csv(root / "group_coverage.csv", index=False)
        pd.DataFrame([
            ("A", 1), ("A", 2), ("A", 4), ("B", 2), ("B", 3), ("B", 6),
        ], columns=["group", "value_mg"]).to_csv(root / "group_ab.csv", index=False)
        pd.DataFrame([("A", 1), ("A", 2), ("A", 4)], columns=["group", "value_mg"]).to_csv(root / "group_a.csv", index=False)
        boundary_rows = [("A", value) for value in [1, 2, 3, 4, 5, 6, None]]
        boundary_rows += [("B", value) for value in [2, 3, 4, 5, 6, 7]]
        boundary_rows += [("", 20), ("NA", 21)]
        pd.DataFrame(boundary_rows, columns=["group", "value_mg"]).to_csv(root / "group_boundary.csv", index=False)
        (root / "task.md").write_text("# Synthetic adversarial self-test\nUnits: value_mg in mg; descriptive only.\n", encoding="utf-8")
        contract = {
            "case_id": "self-test", "status": "", "sources": [], "uncertainty": [], "change_records": [],
            "nested": {"analysis_results": [], "primary_conclusion": "", "quality": {"status": ""},
                       "deeper": {"primary_analysis": [], "main_conclusion": "", "case_id": "", "quality_status": ""}},
            "constant": {"keep": 17},
        }
        (root / "case.json").write_text(json.dumps({"case_id": "self-test", "output_contract": contract}), encoding="utf-8")
        variables = {"value_mg": {"kind": "numeric", "unit": "mg"}, "exposure": {"kind": "categorical"},
                     "outcome": {"kind": "categorical"}, "group": {"kind": "categorical"},
                     "unused_numeric": {"kind": "numeric", "unit": "unitless"}}

        def execute(name, datasets, analyses, cleaning=None, case_text=None):
            spec = {"datasets": datasets, "variables": variables, "analyses": analyses}
            if cleaning:
                spec["cleaning"] = cleaning
            spec_path = root / f"{name}.json"
            spec_path.write_text(json.dumps(spec), encoding="utf-8")
            output = root / f"out_{name}"
            command = [sys.executable, str(SCRIPT), "--case", str(root / "case.json"), "--task", str(root / "task.md"),
                       "--material-dir", str(root), "--spec", str(spec_path), "--work", str(root / f"work_{name}"),
                       "--output", str(output)]
            if case_text:
                (root / "case.json").write_text(case_text, encoding="utf-8")
            completed = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                       env=dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1"))
            result = json.loads((output / "result.json").read_text(encoding="utf-8"))
            return completed.returncode, result, output

        code, sparse_result, _ = execute(
            "sparse", {"cat": {"type": "csv", "path": "sparse.csv"}},
            [{"id": "fisher", "dataset": "cat", "kind": "categorical", "row": "exposure", "column": "outcome"}])
        check("sparse end-to-end exit", code == 0, code)
        fisher = sparse_result["analysis_results"][0]["fisher_exact"]
        reference = stats.contingency.odds_ratio(np.array([[1, 6], [5, 2]], dtype=int), kind="conditional")
        interval = reference.confidence_interval(0.95)
        check("genuine conditional MLE", np.isclose(fisher["odds_ratio_conditional"], reference.statistic, rtol=1e-12), fisher)
        check("exact conditional CI", np.allclose(fisher["odds_ratio_ci"], [interval.low, interval.high], rtol=1e-12), fisher)
        check("sample OR not substituted", fisher["odds_ratio_sample"] != fisher["odds_ratio_conditional"], fisher)
        check("deep success contract", sparse_result["status"] == "success" and
              sparse_result["nested"]["quality"]["status"] == "success" and
              sparse_result["nested"]["deeper"]["quality_status"] == "success" and
              sparse_result["nested"]["deeper"]["case_id"] == "self-test" and
              bool(sparse_result["nested"]["deeper"]["primary_analysis"]) and
              bool(sparse_result["nested"]["primary_conclusion"]) and sparse_result["constant"] == {"keep": 17})

        code, conflict, conflict_output = execute(
            "conflict", {"d": {"type": "csv", "path": "conflict.csv"}},
            [{"id": "d", "dataset": "d", "kind": "descriptive", "value": "value_mg"}],
            {"duplicate_policy": "key_first", "key": ["record_id"]})
        issue = conflict["issues"][0]
        check("repeated conflict values rejected", code == 2 and conflict["status"] == "failed" and
              issue.get("type") == "duplicate_key_conflict" and issue.get("conflicting_key_groups") == 2 and
              not (conflict_output / "cleaned_d.csv").exists(), {"code": code, "issue": issue})
        check("deep failed contract", conflict["nested"]["quality"]["status"] == "failed" and
              conflict["nested"]["deeper"]["quality_status"] == "failed" and
              bool(conflict["nested"]["primary_conclusion"]) and conflict["constant"] == {"keep": 17})

        code, raw_conflict, raw_output = execute(
            "raw_conflict", {"d": {"type": "csv", "path": "raw_conflict.csv"}},
            [{"id": "d", "dataset": "d", "kind": "descriptive", "value": "value_mg"}],
            {"duplicate_policy": "key_first", "key": ["record_id"]})
        check("raw conflicts detected before numeric coercion", code == 2 and raw_conflict["status"] == "failed" and
              raw_conflict["issues"][0].get("type") == "duplicate_key_conflict" and
              raw_conflict["issues"][0]["conflicts"][0]["distinct_non_key_records"][0]["value_mg"] == "bad-a" and
              not (raw_output / "cleaned_d.csv").exists(), {"code": code, "issue": raw_conflict["issues"][0]})

        code, identical, identical_output = execute(
            "identical", {"d": {"type": "csv", "path": "identical.csv"}},
            [{"id": "d", "dataset": "d", "kind": "descriptive", "value": "value_mg"}],
            {"duplicate_policy": "key_first", "key": ["record_id"]})
        cleaned = pd.read_csv(identical_output / "cleaned_d.csv")
        check("identical key groups are not false conflicts", code == 0 and identical["status"] == "success" and
              len(cleaned) == 2 and cleaned["_source_row"].tolist() == [1, 3], {"code": code, "rows": len(cleaned)})

        expected_raw_keys = ["01", "1", "1.0", "01.0", "1e0", "1E0", " 1", "1 "]
        code, raw_keys, raw_keys_output = execute(
            "raw_keys", {"d": {"type": "csv", "path": "raw_keys.csv"}},
            [{"id": "d", "dataset": "d", "kind": "descriptive", "value": "value_mg"}],
            {"duplicate_policy": "key_first", "key": ["record_id"]})
        with (raw_keys_output / "cleaned_d.csv").open(encoding="utf-8", newline="") as handle:
            raw_key_rows = list(csv.DictReader(handle))
        raw_key_dedup = next(c for c in raw_keys["change_records"] if c.get("stage") == "deduplicate")
        check("leading zero float scientific and whitespace keys remain distinct",
              code == 0 and raw_keys["status"] == "success" and
              [row["record_id"] for row in raw_key_rows] == expected_raw_keys and
              [int(row["_source_row"]) for row in raw_key_rows] == list(range(1, 9)) and
              raw_key_dedup["rows_removed"] == 0 and raw_key_dedup["key_normalization"] == "none",
              {"code": code, "rows": raw_key_rows, "dedup": raw_key_dedup})
        expected_unused = ["01", "1", "1.0", "001", "1e0", "01.0", " 1", "1 "]
        observed_values = [float(row["value_mg"]) for row in raw_key_rows]
        check("only declared analysis numeric variables convert after audit",
              [row["unused_numeric"] for row in raw_key_rows] == expected_unused and
              np.allclose(observed_values, [1, 1, 1, 2, 3, 4, 5, 6]) and
              np.isclose(raw_keys["analysis_results"][0]["descriptives"]["mean"], 2.875) and
              raw_keys["sources"][0]["numeric_variables_converted"] == ["value_mg"],
              {"unused": [row["unused_numeric"] for row in raw_key_rows], "values": observed_values,
               "source": raw_keys["sources"][0]})

        code, raw_exact, raw_exact_output = execute(
            "raw_exact", {"d": {"type": "csv", "path": "raw_exact.csv"}},
            [{"id": "d", "dataset": "d", "kind": "descriptive", "value": "value_mg"}],
            {"duplicate_policy": "exact"})
        with (raw_exact_output / "cleaned_d.csv").open(encoding="utf-8", newline="") as handle:
            raw_exact_rows = list(csv.DictReader(handle))
        exact_change = next(c for c in raw_exact["change_records"] if c.get("stage") == "deduplicate")
        check("exact dedup uses raw cells before numeric conversion",
              code == 0 and [row["record_id"] for row in raw_exact_rows] == ["01", "1"] and
              [int(row["_source_row"]) for row in raw_exact_rows] == [1, 2] and
              exact_change["rows_removed"] == 1 and exact_change["raw_string_audit"],
              {"code": code, "rows": raw_exact_rows, "change": exact_change})

        code, numeric_conflict, numeric_conflict_output = execute(
            "raw_numeric_conflict", {"d": {"type": "csv", "path": "raw_numeric_conflict.csv"}},
            [{"id": "d", "dataset": "d", "kind": "descriptive", "value": "value_mg"}],
            {"duplicate_policy": "key_first", "key": ["record_id"]})
        numeric_issue = numeric_conflict["issues"][0]
        check("raw non-key numeric spellings conflict before coercion",
              code == 2 and numeric_conflict["status"] == "failed" and
              numeric_issue.get("type") == "duplicate_key_conflict" and
              [r["value_mg"] for r in numeric_issue["conflicts"][0]["distinct_non_key_records"]] == ["1", "1.0"] and
              not (numeric_conflict_output / "cleaned_d.csv").exists(),
              {"code": code, "issue": numeric_issue})

        code, missing_keys, missing_keys_output = execute(
            "missing_keys", {"d": {"type": "csv", "path": "missing_keys.csv"}},
            [{"id": "d", "dataset": "d", "kind": "descriptive", "value": "value_mg"}],
            {"duplicate_policy": "key_first", "key": ["record_id"]})
        with (missing_keys_output / "cleaned_d.csv").open(encoding="utf-8", newline="") as handle:
            missing_key_rows = list(csv.DictReader(handle))
        missing_change = next(c for c in missing_keys["change_records"] if c.get("stage") == "deduplicate")
        check("empty and null-like keys are never used to delete unknown identities",
              code == 0 and [row["record_id"] for row in missing_key_rows] == ["", "", "null", "null", "NA", "NA", " "] and
              [int(row["_source_row"]) for row in missing_key_rows] == [1, 2, 3, 4, 5, 6, 7] and
              missing_change["missing_key_rows_preserved"] == 6 and missing_change["rows_removed"] == 1,
              {"code": code, "rows": missing_key_rows, "change": missing_change})

        code, composite, composite_output = execute(
            "composite", {"d": {"type": "csv", "path": "composite.csv"}},
            [{"id": "d", "dataset": "d", "kind": "descriptive", "value": "value_mg"}],
            {"duplicate_policy": "key_first", "key": ["record_id", "site"]})
        with (composite_output / "cleaned_d.csv").open(encoding="utf-8", newline="") as handle:
            composite_rows = list(csv.DictReader(handle))
        check("composite raw keys neither merge nor falsely conflict",
              code == 0 and [(row["record_id"], row["site"]) for row in composite_rows] ==
              [("01", "s1"), ("01", "s2"), ("1", "s1")] and
              [int(row["_source_row"]) for row in composite_rows] == [1, 2, 4], composite_rows)

        code, sqlite_keys, sqlite_keys_output = execute(
            "sqlite_keys", {"d": {"type": "sqlite", "path": "raw_keys.sqlite",
                                  "query": "SELECT record_id, grp, value_mg, unused_numeric FROM records ORDER BY rowid"}},
            [{"id": "d", "dataset": "d", "kind": "descriptive", "value": "value_mg"}],
            {"duplicate_policy": "key_first", "key": ["record_id"]})
        with (sqlite_keys_output / "cleaned_d.csv").open(encoding="utf-8", newline="") as handle:
            sqlite_key_rows = list(csv.DictReader(handle))
        sqlite_change = next(c for c in sqlite_keys["change_records"] if c.get("stage") == "deduplicate")
        check("SQLite raw string audit preserves text identifiers and missing keys",
              code == 0 and len(sqlite_key_rows) == 6 and
              [row["record_id"] for row in sqlite_key_rows[:2]] == ["01", "1"] and
              sqlite_change["rows_removed"] == 0 and sqlite_change["missing_key_rows_preserved"] == 4 and
              np.isclose(sqlite_keys["analysis_results"][0]["descriptives"]["mean"], 2.0),
              {"code": code, "rows": sqlite_key_rows, "change": sqlite_change})

        code, partial, _ = execute(
            "partial", {"d": {"type": "csv", "path": "missing.csv"}},
            [{"id": "d", "dataset": "d", "kind": "descriptive", "value": "value_mg"}])
        check("deep partial contract", code == 0 and partial["status"] == "partial" and
              partial["nested"]["quality"]["status"] == "partial" and
              partial["nested"]["deeper"]["quality_status"] == "partial" and
              bool(partial["nested"]["analysis_results"]) and "partial" in partial["nested"]["primary_conclusion"])

        code, coverage_two, _ = execute(
            "group_coverage_two", {"d": {"type": "csv", "path": "group_coverage.csv"}},
            [{"id": "two", "dataset": "d", "kind": "independent", "value": "value_mg",
              "group": "group", "group_order": ["A", "B"]}])
        coverage_issue = coverage_two["issues"][0]
        check("S4 two-group unlisted C/D fail closed with structured groups",
              code == 2 and coverage_two["status"] == "failed" and not coverage_two["analysis_results"] and
              coverage_issue.get("type") == "group_order_coverage" and coverage_issue.get("analysis_id") == "two" and
              coverage_issue.get("unlisted_groups") == ["C", "D"] and
              coverage_issue.get("unlisted_group_rows") == {"C": 4, "D": 3} and
              coverage_issue.get("unlisted_rows") == 7,
              {"code": code, "issue": coverage_issue})
        check("S4 two-group fatal audit retains all exclusion accounting",
              coverage_issue.get("observed_group_rows") == {"A": 4, "B": 3, "C": 4, "D": 3} and
              coverage_issue.get("unlisted_complete_case_rows") == {"C": 3, "D": 3} and
              coverage_issue.get("complete_case_rows_excluded") == 3 and
              coverage_issue.get("missing_group_rows") == 1 and coverage_issue.get("missing_value_rows") == 2 and
              any(c.get("stage") == "group_coverage" and c.get("unlisted_rows") == 7 and c.get("rows_removed") == 0
                  for c in coverage_two["change_records"]),
              {"issue": coverage_issue, "changes": coverage_two["change_records"]})

        code, coverage_multi, _ = execute(
            "group_coverage_multi", {"d": {"type": "csv", "path": "group_coverage.csv"}},
            [{"id": "multi", "dataset": "d", "kind": "multi", "value": "value_mg",
              "group": "group", "group_order": ["A", "B", "C"]}])
        multi_issue = coverage_multi["issues"][0]
        check("S4 multi-group unlisted D fails closed with row counts and exclusions",
              code == 2 and coverage_multi["status"] == "failed" and not coverage_multi["analysis_results"] and
              multi_issue.get("type") == "group_order_coverage" and multi_issue.get("analysis_id") == "multi" and
              multi_issue.get("unlisted_groups") == ["D"] and multi_issue.get("unlisted_group_rows") == {"D": 3} and
              multi_issue.get("unlisted_complete_case_rows") == {"D": 3} and
              multi_issue.get("complete_case_rows_excluded") == 3,
              {"code": code, "issue": multi_issue})

        code, legal_two, _ = execute(
            "group_coverage_legal_two", {"d": {"type": "csv", "path": "group_ab.csv"}},
            [{"id": "legal_two", "dataset": "d", "kind": "independent", "value": "value_mg",
              "group": "group", "group_order": ["B", "A"]}])
        legal_two_result = legal_two["analysis_results"][0]
        check("legal complete two-group order preserves B minus A direction",
              code == 0 and legal_two["status"] == "success" and legal_two_result["groups"] == ["B", "A"] and
              legal_two_result["n"] == [3, 3] and
              np.isclose(legal_two_result["primary_test"]["mean_difference_x_minus_y"], 4 / 3) and
              legal_two_result["group_coverage"]["unlisted_groups"] == [] and
              legal_two_result["group_coverage"]["observed_group_rows"] == {"A": 3, "B": 3},
              {"code": code, "result": legal_two_result})

        code, legal_multi, _ = execute(
            "group_coverage_legal_multi", {"d": {"type": "csv", "path": "group_coverage.csv"}},
            [{"id": "legal_multi", "dataset": "d", "kind": "multi", "value": "value_mg",
              "group": "group", "group_order": ["D", "C", "B", "A"]}])
        legal_multi_result = legal_multi["analysis_results"][0]
        check("legal complete multi-group order covers A/B/C/D and directs contrasts",
              code == 0 and legal_multi["status"] == "success" and
              legal_multi_result["groups"] == ["D", "C", "B", "A"] and legal_multi_result["n"] == [3, 3, 3, 3] and
              legal_multi_result["complete_case_rows_excluded"] == 3 and
              legal_multi_result["posthoc"]["comparisons"][0]["contrast"] == "D - C" and
              np.isclose(legal_multi_result["posthoc"]["comparisons"][0]["mean_difference"], 4 / 3) and
              legal_multi_result["group_coverage"]["unlisted_groups"] == [],
              {"code": code, "result": legal_multi_result})

        code, group_boundary, _ = execute(
            "group_missing_empty_boundary", {"d": {"type": "csv", "path": "group_boundary.csv"}},
            [{"id": "boundary", "dataset": "d", "kind": "independent", "value": "value_mg",
              "group": "group", "group_order": ["A", "B"]}])
        boundary_result = group_boundary["analysis_results"][0]
        check("empty and NA group keys are missing not unknown and all exclusions are counted",
              code == 0 and group_boundary["status"] == "success" and boundary_result["n"] == [6, 6] and
              boundary_result["complete_case_rows_excluded"] == 3 and
              boundary_result["group_coverage"]["missing_group_rows"] == 2 and
              boundary_result["group_coverage"]["observed_group_rows"] == {"A": 7, "B": 6} and
              boundary_result["group_coverage"]["unlisted_groups"] == [],
              {"code": code, "result": boundary_result})

        code, missing_declared, _ = execute(
            "group_declared_missing", {"d": {"type": "csv", "path": "group_a.csv"}},
            [{"id": "missing_declared", "dataset": "d", "kind": "independent", "value": "value_mg",
              "group": "group", "group_order": ["A", "B"]}])
        missing_declared_result = missing_declared["analysis_results"][0]
        check("declared but absent group remains structured blocked not fabricated or fatal coverage",
              code == 0 and missing_declared["status"] == "partial" and
              missing_declared_result["status"] == "blocked" and "缺少组" in missing_declared_result["block_reason"] and
              missing_declared["issues"][0]["type"] == "analysis_blocked",
              {"code": code, "result": missing_declared_result})

        # Simulate a library failure without changing production code or substituting sample OR.
        module = load_module()
        frame = pd.DataFrame({"exposure": [r[1] for r in rows], "outcome": [r[2] for r in rows]})
        original = module.stats.contingency.odds_ratio
        try:
            def fail_conditional(*args, **kwargs):
                raise RuntimeError("synthetic conditional-MLE failure")
            module.stats.contingency.odds_ratio = fail_conditional
            degraded = module.categorical_analysis(frame, {"row": "exposure", "column": "outcome"}, variables, 0.05, 0.95)
        finally:
            module.stats.contingency.odds_ratio = original
        degraded_fisher = degraded["fisher_exact"]
        check("conditional failure structured degradation", degraded["status"] == "partial" and
              degraded_fisher["status"] == "degraded" and degraded_fisher["odds_ratio_conditional"] is None and
              degraded_fisher["odds_ratio_ci"] == [None, None] and degraded_fisher["ci_method"] == "unavailable" and
              degraded["analysis_issues"][0]["type"] == "conditional_odds_ratio_degraded", degraded_fisher)
        try:
            class EstimateOnly:
                statistic = reference.statistic
                def confidence_interval(self, confidence_level):
                    raise RuntimeError("synthetic exact-CI-only failure")
            module.stats.contingency.odds_ratio = lambda *args, **kwargs: EstimateOnly()
            ci_degraded = module.categorical_analysis(frame, {"row": "exposure", "column": "outcome"}, variables, 0.05, 0.95)
        finally:
            module.stats.contingency.odds_ratio = original
        ci_fisher = ci_degraded["fisher_exact"]
        check("CI-only failure retains MLE but degrades", ci_degraded["status"] == "partial" and
              ci_fisher["conditional_mle_status"] == "ok" and ci_fisher["ci_status"] == "failed" and
              np.isclose(ci_fisher["odds_ratio_conditional"], reference.statistic) and
              ci_fisher["odds_ratio_ci"] == [None, None] and ci_fisher["ci_method"] == "unavailable" and
              ci_degraded["analysis_issues"][0]["type"] == "conditional_odds_ratio_degraded", ci_fisher)

        # Fixed object arrays are merged by index, never replaced wholesale.
        def fixed_array_contract():
            value = json.loads(json.dumps(contract))
            value["analysis_results"] = [{
                "analysis_id": "fixed-required", "required_unknown": "contract-supplied",
                "nested": {"constant": 7}, "status": "",
                "descriptives": {"unit": "", "contract_note": "keep-description"},
            }]
            value["sources"] = [{"required_source": "contract-source", "nested": {"constant": 11}}]
            value["summary"] = {"contract_constant": "keep-summary"}
            value["heterogeneous"] = [
                {"case_id": "", "constant": "keep-heterogeneous"}, 19,
                [{"run_status": ""}, {"deep": {"primary_conclusion": ""}}],
            ]
            return value

        array_case = {"case_id": "self-test", "output_contract": fixed_array_contract()}
        code, array_result, _ = execute(
            "object_arrays", {"d": {"type": "csv", "path": "identical.csv"}},
            [{"id": "d", "dataset": "d", "kind": "descriptive", "value": "value_mg"}],
            case_text=json.dumps(array_case))
        merged = array_result["analysis_results"][0]
        check("recognized object array merges actual analysis without replacing template",
              code == 0 and array_result["status"] == "success" and
              merged["analysis_id"] == "fixed-required" and merged["required_unknown"] == "contract-supplied" and
              merged["nested"]["constant"] == 7 and merged["id"] == "d" and merged["status"] == "ok" and
              merged["descriptives"]["unit"] == "mg" and merged["descriptives"]["contract_note"] == "keep-description" and
              np.isclose(merged["descriptives"]["mean"], 1.5), {"code": code, "merged": merged})
        check("other recognized object arrays and deep objects merge recursively",
              array_result["sources"][0]["required_source"] == "contract-source" and
              array_result["sources"][0]["nested"]["constant"] == 11 and
              array_result["sources"][0]["dataset"] == "d" and
              array_result["summary"]["contract_constant"] == "keep-summary" and
              array_result["summary"]["analyses_requested"] == 1,
              {"sources": array_result["sources"], "summary": array_result["summary"]})
        check("empty arrays remain variable-length placeholders",
              array_result["nested"]["analysis_results"] == array_result["nested"]["deeper"]["primary_analysis"] and
              len(array_result["nested"]["analysis_results"]) == 1 and
              array_result["nested"]["analysis_results"][0]["id"] == "d" and
              "analysis_id" not in array_result["nested"]["analysis_results"][0],
              array_result["nested"])
        check("heterogeneous nested lists recurse and preserve scalars",
              array_result["heterogeneous"][0]["case_id"] == "self-test" and
              array_result["heterogeneous"][0]["constant"] == "keep-heterogeneous" and
              array_result["heterogeneous"][1] == 19 and
              array_result["heterogeneous"][2][0]["run_status"] == "success" and
              bool(array_result["heterogeneous"][2][1]["deep"]["primary_conclusion"]),
              array_result["heterogeneous"])

        attack_case = {"case_id": "self-test", "output_contract": fixed_array_contract()}
        attack_case["output_contract"]["analysis_results"] = [
            {"analysis_id": "fixed-required", "required_unknown": "", "nested": {"constant": 7}}
        ]
        code, attack, _ = execute(
            "object_array_unknown", {"d": {"type": "csv", "path": "identical.csv"}},
            [{"id": "d", "dataset": "d", "kind": "descriptive", "value": "value_mg"}],
            case_text=json.dumps(attack_case))
        attack_item = attack["analysis_results"][0]
        check("S3 recognized-array unknown placeholder fails without field loss",
              code == 2 and attack["status"] == "failed" and
              attack.get("unmapped_output_contract_fields") == ["analysis_results[0].required_unknown"] and
              attack_item == {"analysis_id": "fixed-required", "required_unknown": "", "nested": {"constant": 7}},
              {"code": code, "unmapped": attack.get("unmapped_output_contract_fields"), "item": attack_item})

        null_case = {"case_id": "self-test", "output_contract": fixed_array_contract()}
        null_case["output_contract"]["analysis_results"][0]["required_null"] = None
        code, null_result, _ = execute(
            "object_array_required_null", {"d": {"type": "csv", "path": "identical.csv"}},
            [{"id": "d", "dataset": "d", "kind": "descriptive", "value": "value_mg"}],
            case_text=json.dumps(null_case))
        check("required null stays null and is rejected with exact path",
              code == 2 and null_result["status"] == "failed" and
              null_result.get("unmapped_output_contract_fields") == ["analysis_results[0].required_null"] and
              null_result["analysis_results"][0]["required_null"] is None and
              null_result["analysis_results"][0]["nested"]["constant"] == 7,
              {"code": code, "unmapped": null_result.get("unmapped_output_contract_fields"),
               "item": null_result["analysis_results"][0]})

        length_case = {"case_id": "self-test", "output_contract": fixed_array_contract()}
        length_case["output_contract"]["analysis_results"].append(
            {"analysis_id": "fixed-second", "required_unknown": "second", "nested": {"constant": 8}})
        code, length_result, _ = execute(
            "object_array_length", {"d": {"type": "csv", "path": "identical.csv"}},
            [{"id": "d", "dataset": "d", "kind": "descriptive", "value": "value_mg"}],
            case_text=json.dumps(length_case))
        check("fixed object-array length mismatch is fatal and auditable",
              code == 2 and length_result["status"] == "failed" and
              any(e["path"] == "analysis_results" and "expected 2, actual 1" in e["message"]
                  for e in length_result.get("output_contract_errors", [])) and
              len(length_result["analysis_results"]) == 2 and
              length_result["analysis_results"][1]["nested"]["constant"] == 8,
              {"code": code, "errors": length_result.get("output_contract_errors"),
               "items": length_result["analysis_results"]})

        type_case = {"case_id": "self-test", "output_contract": fixed_array_contract()}
        type_case["output_contract"]["analysis_results"].append("not-an-object")
        code, type_result, _ = execute(
            "object_array_element_type", {"d": {"type": "csv", "path": "identical.csv"}},
            [{"id": "d1", "dataset": "d", "kind": "descriptive", "value": "value_mg"},
             {"id": "d2", "dataset": "d", "kind": "descriptive", "value": "value_mg"}],
            case_text=json.dumps(type_case))
        check("heterogeneous recognized object-array element type is rejected",
              code == 2 and type_result["status"] == "failed" and
              any(e["path"] == "analysis_results[1]" and "type mismatch" in e["message"]
                  for e in type_result.get("output_contract_errors", [])) and
              type_result["analysis_results"][1] == "not-an-object" and
              type_result["analysis_results"][0]["nested"]["constant"] == 7,
              {"code": code, "errors": type_result.get("output_contract_errors"),
               "items": type_result["analysis_results"]})

        code, array_partial, _ = execute(
            "object_array_partial", {"d": {"type": "csv", "path": "missing.csv"}},
            [{"id": "d", "dataset": "d", "kind": "descriptive", "value": "value_mg"}],
            case_text=json.dumps(array_case))
        check("partial path merges fixed array and propagates deep status",
              code == 0 and array_partial["status"] == "partial" and
              array_partial["analysis_results"][0]["status"] == "partial" and
              array_partial["analysis_results"][0]["nested"]["constant"] == 7 and
              array_partial["nested"]["quality"]["status"] == "partial" and
              array_partial["heterogeneous"][2][0]["run_status"] == "partial",
              {"code": code, "status": array_partial["status"], "item": array_partial["analysis_results"][0]})

        code, array_failed, _ = execute(
            "object_array_fatal", {"d": {"type": "csv", "path": "does_not_exist.csv"}},
            [{"id": "d", "dataset": "d", "kind": "descriptive", "value": "value_mg"}],
            case_text=json.dumps(array_case))
        check("fatal path preserves fixed arrays without spurious length errors",
              code == 2 and array_failed["status"] == "failed" and
              array_failed["analysis_results"][0]["analysis_id"] == "fixed-required" and
              array_failed["analysis_results"][0]["required_unknown"] == "contract-supplied" and
              array_failed["analysis_results"][0]["nested"]["constant"] == 7 and
              "id" not in array_failed["analysis_results"][0] and
              not array_failed.get("output_contract_errors") and
              array_failed["nested"]["quality"]["status"] == "failed",
              {"code": code, "errors": array_failed.get("output_contract_errors"),
               "item": array_failed["analysis_results"][0]})

        bad_case = {"case_id": "self-test", "output_contract": dict(contract, unknown_required="")}
        code, unmapped, _ = execute(
            "unmapped", {"d": {"type": "csv", "path": "identical.csv"}},
            [{"id": "d", "dataset": "d", "kind": "descriptive", "value": "value_mg"}],
            case_text=json.dumps(bad_case))
        check("unmapped empty contract cannot report success", code == 2 and unmapped["status"] == "failed" and
              unmapped["nested"]["quality"]["status"] == "failed" and
              unmapped.get("unmapped_output_contract_fields") == ["unknown_required"] and
              bool(unmapped["nested"]["primary_conclusion"]), {"code": code, "status": unmapped["status"]})

    summary = {"label": "SYNTHETIC ADVERSARIAL SELF-TEST - NOT OFFICIAL SCORE",
               "all_passed": all(c["passed"] for c in checks), "checks_passed": sum(c["passed"] for c in checks),
               "checks_total": len(checks), "checks": checks}
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
