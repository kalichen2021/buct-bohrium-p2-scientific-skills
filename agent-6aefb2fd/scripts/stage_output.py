#!/usr/bin/env python3
"""Stages 4 and 5: same-source figures and cell-addressed report checks."""
from __future__ import annotations

import json
import math
import os
import warnings
from pathlib import Path
from string import Template
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager, ft2font, ticker
import numpy as np
import pandas as pd

from common import (PipelineError, RULE_VERSION, VERSION, format_number,
                    read_json, sha256_file, write_json)
from stages_import_clean import log


CJK_FONT_CANDIDATES = (
    "Noto Sans CJK SC", "Noto Sans CJK JP", "Source Han Sans SC",
    "Microsoft YaHei", "SimHei", "WenQuanYi Zen Hei", "Arial Unicode MS",
)


def _configure_font(texts: list[str]) -> dict[str, Any] | None:
    """Select a font that really covers the text, or request audited ASCII fallback."""
    if not any(any(ord(char) > 127 for char in text) for text in texts):
        return None
    available: dict[str, list[Any]] = {}
    for font in font_manager.fontManager.ttflist:
        available.setdefault(font.name.casefold(), []).append(font)
    if os.environ.get("MDA_TEST_FORCE_NO_CJK_FONT") == "1":
        return {"font": None, "ascii_fallback": True,
                "warning": "No CJK-capable font allowed in this rendering test; original labels are retained in figures.json and CSV; ASCII aliases are drawn."}
    for candidate in CJK_FONT_CANDIDATES:
        fonts = available.get(candidate.casefold(), [])
        for font in fonts:
            try:
                face = ft2font.FT2Font(font.fname)
                if all(face.get_char_index(ord(char)) != 0
                       for text in texts for char in text if not char.isspace()):
                    plt.rcParams["font.family"] = "sans-serif"
                    plt.rcParams["font.sans-serif"] = [font.name, "DejaVu Sans"]
                    plt.rcParams["axes.unicode_minus"] = False
                    return {"font": font.name, "font_path": font.fname, "ascii_fallback": False}
            except (OSError, RuntimeError):
                continue
    return {"font": None, "ascii_fallback": True,
            "warning": "No installed font covers all non-ASCII figure labels; original labels are retained in figures.json and CSV; readable ASCII aliases are drawn instead of tofu boxes."}


def _save_figure(path: Path) -> None:
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            plt.tight_layout()
            plt.savefig(path, dpi=140, metadata={"Software": f"multistep-analysis-{VERSION}"})
        except (IndexError, ValueError, OverflowError, FloatingPointError) as exc:
            plt.close()
            raise PipelineError("FIGURE_LAYOUT_ERROR", f"Cannot lay out finite figure: {type(exc).__name__}: {exc}",
                                stage="visualization", details={"figure": path.name}) from exc
        plt.close()
    glyph_warnings = [str(item.message) for item in caught
                      if "glyph" in str(item.message).lower() or "findfont" in str(item.message).lower()]
    if glyph_warnings:
        raise PipelineError("FONT_GLYPH_ERROR", "Figure rendering emitted missing-font/glyph warnings",
                            stage="visualization", details={"warnings": glyph_warnings[:30], "figure": path.name})


def _finite_array(values: Any, *, outcome: str, kind: str) -> np.ndarray:
    array = np.asarray(values, dtype=float)
    if not np.isfinite(array).all():
        bad = np.flatnonzero(~np.isfinite(array))
        raise PipelineError("NON_FINITE", f"Non-finite {kind} payload for {outcome}; plotting rejected",
                            stage="visualization", details={"outcome": outcome, "kind": kind,
                            "indices": [int(v) for v in bad[:100]],
                            "values": [array[int(v)] for v in bad[:100]]})
    return array


def _histogram_layout(values: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return counts, edges and one bin index per source value, never on non-finite input."""
    _finite_array(values, outcome="histogram", kind="histogram")
    scale = float(np.max(np.abs(values))) if len(values) else 1.0
    if scale == 0:
        scale = 1.0
    scaled_values = values / scale
    try:
        counts, scaled_edges = np.histogram(scaled_values, bins="auto")
        edges = scaled_edges * scale
    except (ValueError, FloatingPointError) as exc:
        raise PipelineError("HISTOGRAM_LAYOUT_ERROR", f"Cannot compute finite automatic histogram: {exc}",
                            stage="visualization") from exc
    if not np.isfinite(edges).all():
        raise PipelineError("HISTOGRAM_LAYOUT_ERROR", "Automatic histogram produced non-finite edges",
                            stage="visualization")
    indices = np.searchsorted(scaled_edges, scaled_values, side="right") - 1
    indices = np.clip(indices, 0, max(0, len(counts) - 1)).astype(int)
    return counts, edges, indices


def visualization_stage(plan: dict[str, Any], statistics_dir: Path, stage_dir: Path) -> dict[str, Any]:
    statistics_path = statistics_dir / "statistics.json"
    result = read_json(statistics_path)
    statistics_hash = sha256_file(statistics_path)
    figures: list[dict[str, Any]] = []
    render_warnings: list[str] = []
    confidence = f"{100 * float(result.get('confidence_level', 1 - result.get('alpha', .05))):g}%"
    for index, payload in enumerate(result["visualization_payloads"], start=1):
        stem = f"{index:03d}_{payload['kind']}_{payload['outcome']}"
        stem = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in stem)[:140]
        png = stage_dir / f"{stem}.png"
        data_path = stage_dir / f"{stem}_data.csv"
        values_path = stage_dir / f"{stem}_values.csv"
        bins_path = stage_dir / f"{stem}_bins.csv"
        kind = payload["kind"]
        bins_file = None
        if kind == "group":
            groups = payload["groups"]
            labels = [str(g["group"]) for g in groups]
            font_info = _configure_font(labels + [str(payload["group"]), str(payload["outcome"])])
            ascii_fallback = bool(font_info and font_info["ascii_fallback"])
            display_labels = [f"G{i}" for i in range(1, len(labels) + 1)] if ascii_fallback else labels
            rendering = {**(font_info or {"font": "default", "ascii_fallback": False}),
                         "original_group_field": str(payload["group"]), "original_outcome": str(payload["outcome"]),
                         "group_label_mapping": dict(zip(display_labels, labels))}
            if font_info and font_info.get("warning"):
                render_warnings.append(f"{png.name}: {font_info['warning']}")
            values = [_finite_array(g["values"], outcome=str(payload["outcome"]), kind="group") for g in groups]
            plt.figure(figsize=(max(6, 1.4 * len(labels)), 4.8))
            plt.boxplot(values, labels=display_labels, showmeans=False)
            x = np.arange(1, len(groups) + 1)
            means = _finite_array([g["mean"] for g in groups], outcome=str(payload["outcome"]), kind="group means")
            lower = _finite_array([g["mean_ci_low"] if g["mean_ci_low"] is not None else g["mean"] for g in groups],
                                  outcome=str(payload["outcome"]), kind="group CI")
            upper = _finite_array([g["mean_ci_high"] if g["mean_ci_high"] is not None else g["mean"] for g in groups],
                                  outcome=str(payload["outcome"]), kind="group CI")
            plt.errorbar(x, means, yerr=np.vstack([means - lower, upper - means]), fmt="rD",
                         capsize=5, label=f"Mean and {confidence} t CI")
            plt.xlabel("Group (aliases in figures.json)" if ascii_fallback else str(payload["group"]))
            plt.ylabel("Outcome (original in figures.json)" if ascii_fallback else str(payload["outcome"]))
            plt.title("Grouped outcome" if ascii_fallback else f"{payload['outcome']} by {payload['group']}")
            plt.legend()
            aggregate = pd.DataFrame([{k: g.get(k) for k in ("group", "n", "mean", "sd", "se", "mean_ci_low", "mean_ci_high")}
                                      for g in groups])
            aggregate.to_csv(data_path, index=False)
            raw_rows = [{"source_row": row, "group": g["group"], "value": value}
                        for g in groups for row, value in zip(g["source_rows"], g["values"])]
            pd.DataFrame(raw_rows).to_csv(values_path, index=False)
        elif kind == "regression":
            font_info = _configure_font([str(payload["outcome"]), "R²"])
            ascii_fallback = bool(font_info and font_info["ascii_fallback"])
            rendering = {**(font_info or {"font": "default", "ascii_fallback": False}),
                         "original_outcome": str(payload["outcome"])}
            if font_info and font_info.get("warning"):
                render_warnings.append(f"{png.name}: {font_info['warning']}")
            actual = _finite_array(payload["actual"], outcome=str(payload["outcome"]), kind="regression actual")
            predicted = _finite_array(payload["predicted"], outcome=str(payload["outcome"]), kind="regression predicted")
            residual = _finite_array(payload["residual"], outcome=str(payload["outcome"]), kind="regression residual")
            fig, axes = plt.subplots(1, 2, figsize=(10, 4.5))
            low = float(min(actual.min(), predicted.min()))
            high = float(max(actual.max(), predicted.max()))
            axes[0].scatter(actual, predicted, alpha=.65, s=20)
            axes[0].plot([low, high], [low, high], "r--", label="identity")
            axes[0].set(xlabel="Actual outcome" if ascii_fallback else f"Actual {payload['outcome']}",
                        ylabel="Predicted", title="Observed vs predicted")
            axes[0].legend()
            axes[1].scatter(predicted, residual, alpha=.65, s=20)
            axes[1].axhline(0, color="red", linestyle="--")
            axes[1].set(xlabel="Predicted", ylabel="Residual", title="Residual diagnostic")
            fig.suptitle((f"OLS; R^2={payload['r_squared']:.6g}; RMSE={payload['rmse']:.6g}" if ascii_fallback else
                          f"OLS: {payload['outcome']}; R²={payload['r_squared']:.6g}; RMSE={payload['rmse']:.6g}"))
            data = pd.DataFrame({"source_row": payload["source_rows"], "actual": actual,
                                 "predicted": predicted, "residual": residual})
            data.to_csv(data_path, index=False)
            data.to_csv(values_path, index=False)
        elif kind == "histogram":
            font_info = _configure_font([str(payload["outcome"])])
            ascii_fallback = bool(font_info and font_info["ascii_fallback"])
            rendering = {**(font_info or {"font": "default", "ascii_fallback": False}),
                         "original_outcome": str(payload["outcome"])}
            if font_info and font_info.get("warning"):
                render_warnings.append(f"{png.name}: {font_info['warning']}")
            values = np.asarray(payload["values"], dtype=float)
            counts, edges, bin_indices = _histogram_layout(values)
            render_scale = float(np.max(np.abs(values))) if len(values) else 1.0
            if not math.isfinite(render_scale) or render_scale == 0:
                render_scale = 1.0
            # Matplotlib's AutoLocator can fail even for a finite 1e308 range.
            # Normalize only the drawing coordinates; CSV/bin evidence stays raw.
            if render_scale < 1e100:
                render_scale = 1.0
            rendering["drawing_value_scale"] = render_scale
            plt.figure(figsize=(6.4, 4.8))
            plt.hist(values / render_scale, bins=edges / render_scale, color="#4878a8", edgecolor="white")
            if render_scale != 1.0:
                plt.gca().xaxis.set_major_formatter(ticker.FuncFormatter(
                    lambda value, position: format_number(value * render_scale, digits=4)))
            plt.xlabel("Outcome (original in figures.json)" if ascii_fallback else str(payload["outcome"]))
            plt.ylabel("Count")
            plt.title("Distribution" if ascii_fallback else f"Distribution: {payload['outcome']}")
            data = pd.DataFrame({"source_row": payload["source_rows"], "value": values,
                                 "bin_index": bin_indices})
            data.to_csv(data_path, index=False)
            data.to_csv(values_path, index=False)
            bin_rows = []
            for bin_index, (count, left, right) in enumerate(zip(counts, edges[:-1], edges[1:])):
                members = [int(row) for row, assigned in zip(payload["source_rows"], bin_indices)
                           if int(assigned) == bin_index]
                bin_rows.append({"bin_index": bin_index, "left_edge": left, "right_edge": right,
                                 "count": int(count), "source_rows": json.dumps(members, separators=(",", ":"))})
            pd.DataFrame(bin_rows).to_csv(bins_path, index=False)
            bins_file = bins_path.name
        else:
            raise PipelineError("UNSUPPORTED_PLOT", f"Unknown visualization payload: {kind}", stage="visualization")
        _save_figure(png)
        spec = {"file": png.name, "data_file": data_path.name, "values_file": values_path.name,
                "bins_file": bins_file, "kind": kind, "outcome": payload["outcome"],
                "group": payload.get("group"), "statistics_sha256": statistics_hash,
                "aggregation": "row-level OLS predictions" if kind == "regression" else
                    (f"group mean, SD and {confidence} t CI" if kind == "group" else
                     "numpy histogram bins=auto on finite normalized scale; row-level values and bin membership"),
                "confidence_level": result.get("confidence_level", 1 - result.get("alpha", .05)),
                 "rendering": rendering,
                 "r_squared": payload.get("r_squared"), "rmse": payload.get("rmse"),
                "rows": len(payload.get("source_rows", []))}
        figures.append(spec)
    if not figures:
        raise PipelineError("NO_FIGURES", "No visualization payloads", stage="visualization")
    write_json(stage_dir / "figures.json", {"statistics_sha256": statistics_hash,
                                            "confidence_level": result.get("confidence_level", 1 - result.get("alpha", .05)),
                                            "warnings": render_warnings, "figures": figures})
    log(stage_dir, "figures_complete", count=len(figures), statistics_sha256=statistics_hash,
        font_warnings=len(render_warnings))
    return {"row_count": result["rows"], "field_count": len(result["numeric_fields"]),
            "field_changes": {}, "sources": [{"statistics": str(statistics_path), "sha256": statistics_hash}],
            "warnings": render_warnings, "details": {"figures": figures, "font_warnings": render_warnings}}


def _md_cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _md_table(headers: list[str], rows: list[list[Any]]) -> str:
    if not rows:
        return "无可用记录。"
    lines = ["| " + " | ".join(map(_md_cell, headers)) + " |", "|" + "|".join(["---"] * len(headers)) + "|"]
    for row in rows:
        lines.append("| " + " | ".join(_md_cell(value) for value in row) + " |")
    return "\n".join(lines)


def _split_md_row(line: str) -> list[str]:
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not text.endswith("\\|"):
        text = text[:-1]
    cells, current = [], []
    escaped = False
    for char in text:
        if char == "|" and not escaped:
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(char)
        if char == "\\" and not escaped:
            escaped = True
        else:
            escaped = False
    cells.append("".join(current).strip())
    return cells


def _extract_report_tables(report: str) -> dict[str, dict[str, Any]]:
    lines = report.splitlines()
    tables: dict[str, dict[str, Any]] = {}
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        if line.startswith("<!-- mda-table:") and line.endswith("-->"):
            table_id = line[len("<!-- mda-table:"):-3].strip()
            if index + 2 < len(lines) and lines[index + 1].lstrip().startswith("|"):
                headers = _split_md_row(lines[index + 1])
                cursor = index + 3
                rows = []
                while cursor < len(lines) and lines[cursor].lstrip().startswith("|"):
                    rows.append(_split_md_row(lines[cursor]))
                    cursor += 1
                tables[table_id] = {"headers": headers, "rows": rows}
                index = cursor
                continue
        index += 1
    return tables


def _check_report_tables(report: str, expected: dict[str, Any],
                         values: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compare addressed Markdown cells; never use full-report substring matching."""
    actual = _extract_report_tables(report)
    checks: list[dict[str, Any]] = []
    for table_id, wanted in expected.items():
        observed = actual.get(table_id)
        exact = bool(observed is not None and observed["headers"] == wanted["headers"]
                     and observed["rows"] == wanted["rows"])
        checks.append({"check": f"report_table:{table_id}", "passed": exact,
                       "detail": "exact headers, row count and every addressed Markdown cell",
                       "expected_rows": len(wanted["rows"]),
                       "actual_rows": len(observed["rows"]) if observed else None})
    for value in values:
        locator = value["report_locator"]
        observed = actual.get(locator["table"])
        cell = None
        if observed and locator["row"] < len(observed["rows"]):
            row = observed["rows"][locator["row"]]
            if locator["column"] < len(row):
                cell = row[locator["column"]]
        checks.append({"check": f"report_value:{value['json_path']}", "passed": cell == value["formatted"],
                       "detail": "exact value at report_locator table/row/column",
                       "report_locator": locator, "expected": value["formatted"], "actual": cell})
    return checks


def _same_numeric(actual: Any, expected: Any) -> bool:
    try:
        return bool(np.allclose(np.asarray(actual, dtype=float), np.asarray(expected, dtype=float),
                                rtol=1e-12, atol=1e-12, equal_nan=True))
    except (TypeError, ValueError):
        return False


def _check_figures(statistics: dict[str, Any], clean_dir: Path, viz_dir: Path,
                   figures: list[dict[str, Any]]) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    payloads = {(p["kind"], p["outcome"]): p for p in statistics["visualization_payloads"]}
    cleaned = pd.read_csv(clean_dir / "cleaned_data.csv", float_precision="round_trip").set_index("__source_row", drop=False)
    statistics_hash = sha256_file(viz_dir.parent / "03_statistics" / "statistics.json")
    for figure in figures:
        payload = payloads.get((figure["kind"], figure["outcome"]))
        base_passed = payload is not None and figure["statistics_sha256"] == statistics_hash
        base_name = f"figure:{figure['file']}"
        if payload is None:
            checks.append({"check": base_name, "passed": False, "detail": "missing statistics payload"})
            continue
        try:
            if figure["kind"] == "group":
                data = pd.read_csv(viz_dir / figure["data_file"])
                raw = pd.read_csv(viz_dir / figure["values_file"])
                expected = pd.DataFrame([{k: g.get(k) for k in ("group", "n", "mean", "sd", "se", "mean_ci_low", "mean_ci_high")}
                                         for g in payload["groups"]])
                expected_raw = pd.DataFrame([
                    {"source_row": row, "group": g["group"], "value": value}
                    for g in payload["groups"] for row, value in zip(g["source_rows"], g["values"])])
                aggregate_ok = (len(data) == len(expected) and data["group"].astype(str).tolist() == expected["group"].astype(str).tolist()
                                and _same_numeric(data[["n", "mean", "sd", "se", "mean_ci_low", "mean_ci_high"]],
                                                  expected[["n", "mean", "sd", "se", "mean_ci_low", "mean_ci_high"]]))
                raw_ok = (len(raw) == len(expected_raw)
                          and raw["source_row"].astype(int).tolist() == expected_raw["source_row"].astype(int).tolist()
                          and raw["group"].astype(str).tolist() == expected_raw["group"].astype(str).tolist()
                          and _same_numeric(raw["value"], expected_raw["value"]))
                source_rows = expected_raw["source_row"].astype(int).tolist()
                source_ok = (set(source_rows).issubset(cleaned.index)
                             and _same_numeric(raw["value"], cleaned.loc[source_rows, payload["outcome"]])
                             and raw["group"].astype(str).tolist() == cleaned.loc[source_rows, payload["group"]].astype(str).tolist())
                checks.extend([
                    {"check": base_name + ":aggregate", "passed": bool(base_passed and aggregate_ok),
                     "detail": "group n/mean/SD/SE/CI equal statistics payload and hash"},
                    {"check": base_name + ":source", "passed": bool(raw_ok and source_ok),
                     "detail": "every group/source_row/value equals payload and cleaned source data"}])
            elif figure["kind"] == "regression":
                data = pd.read_csv(viz_dir / figure["data_file"])
                raw = pd.read_csv(viz_dir / figure["values_file"])
                rows_ok = (data.equals(raw) and len(data) == len(payload["actual"])
                           and data["source_row"].astype(int).tolist() == payload["source_rows"]
                           and _same_numeric(data["actual"], payload["actual"])
                           and _same_numeric(data["predicted"], payload["predicted"])
                           and _same_numeric(data["residual"], payload["residual"]))
                source_rows = [int(v) for v in payload["source_rows"]]
                source_ok = set(source_rows).issubset(cleaned.index) and _same_numeric(
                    data["actual"], cleaned.loc[source_rows, payload["outcome"]])
                checks.append({"check": base_name + ":rows", "passed": bool(base_passed and rows_ok and source_ok),
                               "detail": "actual/predicted/residual/source_row equal payload; actual equals cleaned source"})
            elif figure["kind"] == "histogram":
                data = pd.read_csv(viz_dir / figure["data_file"])
                raw = pd.read_csv(viz_dir / figure["values_file"])
                values = np.asarray(payload["values"], dtype=float)
                counts, edges, indices = _histogram_layout(values)
                rows_ok = (data.equals(raw) and len(data) == len(values)
                           and data["source_row"].astype(int).tolist() == payload["source_rows"]
                           and _same_numeric(data["value"], values)
                           and data["bin_index"].astype(int).tolist() == indices.tolist())
                source_rows = [int(v) for v in payload["source_rows"]]
                source_ok = set(source_rows).issubset(cleaned.index) and _same_numeric(
                    data["value"], cleaned.loc[source_rows, payload["outcome"]])
                bins = pd.read_csv(viz_dir / figure["bins_file"])
                bins_ok = len(bins) == len(counts)
                if bins_ok:
                    bins_ok = (bins["bin_index"].astype(int).tolist() == list(range(len(counts)))
                               and _same_numeric(bins["left_edge"], edges[:-1])
                               and _same_numeric(bins["right_edge"], edges[1:])
                               and bins["count"].astype(int).tolist() == counts.astype(int).tolist())
                    for row in bins.itertuples(index=False):
                        expected_members = [int(source_row) for source_row, assigned in zip(source_rows, indices)
                                            if int(assigned) == int(row.bin_index)]
                        try:
                            actual_members = json.loads(row.source_rows) if isinstance(row.source_rows, str) else []
                        except json.JSONDecodeError:
                            actual_members = None
                        bins_ok = bins_ok and actual_members == expected_members
                checks.extend([
                    {"check": base_name + ":source_rows", "passed": bool(base_passed and rows_ok and source_ok),
                     "detail": "every histogram source_row/value/bin_index equals payload and cleaned source data"},
                    {"check": base_name + ":bins", "passed": bool(bins_ok),
                     "detail": "every bin edge/count/member source_rows independently recomputed from payload"}])
            else:
                checks.append({"check": base_name, "passed": False, "detail": "unsupported figure kind"})
        except (OSError, KeyError, ValueError, TypeError, json.JSONDecodeError) as exc:
            checks.append({"check": base_name, "passed": False,
                           "detail": f"figure consistency could not be evaluated: {type(exc).__name__}: {exc}"})
    return checks


def report_stage(plan: dict[str, Any], import_dir: Path, clean_dir: Path,
                 statistics_dir: Path, viz_dir: Path, stage_dir: Path,
                 case_id: str, template_path: Path) -> dict[str, Any]:
    statistics = read_json(statistics_dir / "statistics.json")
    confidence = f"{100 * float(statistics.get('confidence_level', 1 - statistics.get('alpha', .05))):g}%"
    figures_doc = read_json(viz_dir / "figures.json")
    figures = figures_doc["figures"]
    quality = read_json(clean_dir / "quality.json")
    schema = read_json(import_dir / "import_schema.json")
    checks = _check_figures(statistics, clean_dir, viz_dir, figures)
    values: list[dict[str, Any]] = []
    tables: dict[str, Any] = {}

    def table(table_id: str, headers: list[str], rows: list[list[Any]]) -> str:
        rendered_rows = [[_md_cell(value) for value in row] for row in rows]
        tables[table_id] = {"headers": [_md_cell(value) for value in headers], "rows": rendered_rows}
        if not rows:
            return f"<!-- mda-table:{table_id} -->\n无可用记录。"
        return f"<!-- mda-table:{table_id} -->\n" + _md_table(headers, rows)

    def record(table_id: str, row: int, column: int, json_path: str, raw: Any) -> None:
        values.append({"json_path": json_path, "raw": raw, "formatted": format_number(raw),
                       "report_locator": {"table": table_id, "row": row, "column": column}})

    descriptive_rows = []
    for row_index, item in enumerate(statistics["descriptive"]):
        keys = ("n", "missing", "mean", "sd", "median", "q1", "q3", "min", "max")
        formatted = [format_number(item.get(k)) for k in keys]
        descriptive_rows.append([item["field"], *formatted])
        for column, (key, raw) in enumerate(zip(keys, (item.get(k) for k in keys)), start=1):
            record("descriptive", row_index, column,
                   f"descriptive[field={item['field']}].{key}", raw)
    descriptive_table = table("descriptive", ["字段", "n", "缺失", "均值", "SD", "中位数", "Q1", "Q3", "最小", "最大"], descriptive_rows)

    inference_sections = []
    for inference_index, inference in enumerate(statistics["inferences"]):
        prefix = f"inferences[{inference_index}]"
        if inference["status"] == "failed" and not inference.get("groups"):
            error = inference.get("error") or {}
            failure_rows = [["状态", "NOT_ESTIMABLE"], ["错误码", error.get("code", "NOT_ESTIMABLE")],
                            ["说明", error.get("message", "推断不可估计；描述统计仍保留。")]]
            inference_sections.append(f"### {inference.get('outcome')}\n\n" +
                                      table(f"failure_{inference_index}", ["项", "值"], failure_rows) +
                                      "\n\n描述统计仍保留；未以 0 或缺失伪造 p 值。")
            continue
        if inference["design"].startswith("ordinary least"):
            effect = inference["effect_size"]
            summary_items = [
                ("完整案例 n", "complete_rows", inference["complete_rows"]),
                ("矩阵秩", "rank", inference["rank"]),
                ("模型自由度 rank-1", "model_degrees_of_freedom", inference["model_degrees_of_freedom"]),
                ("残差自由度 n-rank", "residual_degrees_of_freedom", inference["residual_degrees_of_freedom"]),
                ("OLS 整体 F", "overall_f", inference["overall_f"]),
                ("整体 p", "overall_p_value", inference["overall_p_value"]),
                ("R²", "effect_size.value", effect["value"]),
                (f"R² {confidence} CI 低", "effect_size.ci_low", effect["ci_low"]),
                (f"R² {confidence} CI 高", "effect_size.ci_high", effect["ci_high"]),
                ("调整 R²", "adjusted_r_squared", inference["adjusted_r_squared"]),
                ("RMSE", "rmse", inference["rmse"]),
            ]
            summary_rows = []
            for row_index, (label, path, raw) in enumerate(summary_items):
                summary_rows.append([label, format_number(raw)])
                record(f"regression_summary_{inference_index}", row_index, 1, f"{prefix}.{path}", raw)
            coefficient_rows = []
            coefficient_keys = ("coefficient", "se", "t", "p_value", "ci_low", "ci_high", "standardized_beta")
            for row_index, coefficient in enumerate(inference["coefficients"]):
                coefficient_rows.append([coefficient["term"],
                                         *[format_number(coefficient.get(key)) for key in coefficient_keys],
                                         str(coefficient.get("estimable"))])
                for column, key in enumerate(coefficient_keys, start=1):
                    record(f"regression_coefficients_{inference_index}", row_index, column,
                           f"{prefix}.coefficients[term={coefficient['term']}].{key}", coefficient.get(key))
            vif_rows = []
            for row_index, item in enumerate(inference.get("vif", [])):
                vif_rows.append([item["term"], format_number(item.get("vif")), item.get("status"), item.get("reason") or "NA"])
                record(f"regression_vif_{inference_index}", row_index, 1,
                       f"{prefix}.vif[term={item['term']}].vif", item.get("vif"))
            section = f"### 回归：{inference['outcome']}\n\n"
            section += table(f"regression_summary_{inference_index}", ["指标", "值"], summary_rows)
            section += f"\n\nR² CI 方法：{effect['ci_method']}。整体检验状态：`{inference['overall_test_status']}`。\n\n"
            section += table(f"regression_coefficients_{inference_index}",
                             ["项", "系数", "SE", "t", "p", f"系数{confidence}CI低", f"系数{confidence}CI高", "标准化β", "可单独估计"], coefficient_rows)
            section += "\n\n" + table(f"regression_vif_{inference_index}", ["项", "VIF", "状态", "原因"], vif_rows)
            if inference.get("limitations"):
                section += "\n\n" + "\n".join(f"- 限制：{item}" for item in inference["limitations"])
            section += f"\n\n独立性：{inference['assumptions']['independence']}"
            inference_sections.append(section)
        else:
            section = f"### {inference['outcome']} × {inference['group']}\n\n"
            complete_rows = [["完整案例 n", format_number(inference["complete_rows"])]]
            record(f"group_complete_{inference_index}", 0, 1, f"{prefix}.complete_rows", inference["complete_rows"])
            section += table(f"group_complete_{inference_index}", ["指标", "值"], complete_rows)
            group_rows = []
            for row_index, group in enumerate(inference["groups"]):
                keys = ("n", "mean", "sd", "mean_ci_low", "mean_ci_high")
                group_rows.append([group["group"], *[format_number(group.get(key)) for key in keys]])
                for column, key in enumerate(keys, start=1):
                    record(f"group_summary_{inference_index}", row_index, column,
                           f"{prefix}.groups[group={group['group']}].{key}", group.get(key))
            section += "\n\n" + table(f"group_summary_{inference_index}",
                                       ["组", "n", "均值", "SD", f"均值{confidence}CI低", f"均值{confidence}CI高"], group_rows)
            primary = inference.get("primary", {})
            effect = primary.get("effect_size", {})
            primary_items = [
                ("检验", "primary.test", primary.get("test")),
                ("估计状态", "primary.status", primary.get("status", "estimated")),
                ("统计量", "primary.statistic", primary.get("statistic")),
                ("df", "primary.df", primary.get("df")),
                ("df1", "primary.df1", primary.get("df1")),
                ("df2", "primary.df2", primary.get("df2")),
                ("p", "primary.p_value", primary.get("p_value")),
                ("效应量名称", "primary.effect_size.name", effect.get("name")),
                ("效应量", "primary.effect_size.value", effect.get("value")),
                (f"效应量{confidence}CI低", "primary.effect_size.ci_low", effect.get("ci_low")),
                (f"效应量{confidence}CI高", "primary.effect_size.ci_high", effect.get("ci_high")),
            ]
            primary_rows = []
            for row_index, (label, path, raw) in enumerate(primary_items):
                display = str(raw) if path in {"primary.test", "primary.status", "primary.effect_size.name"} else format_number(raw)
                primary_rows.append([label, display])
                if path not in {"primary.test", "primary.status", "primary.effect_size.name"}:
                    record(f"group_primary_{inference_index}", row_index, 1, f"{prefix}.{path}", raw)
            if inference.get("error"):
                primary_rows.append(["结构化错误", inference["error"].get("code")])
            section += "\n\n" + table(f"group_primary_{inference_index}", ["指标", "值"], primary_rows)
            section += f"\n\n效应量 CI 方法：{effect.get('ci_method', 'NA')}。选择规则：{inference['selection_rule']}。独立性：{inference['assumptions']['independence']}"
            if inference.get("error"):
                section += f"\n\n主检验不可估计：`{inference['error'].get('code')}` — {inference['error'].get('message')}；上方组描述和图形仍可用。"
            if inference.get("pairwise"):
                pairwise_rows = []
                for row_index, pair in enumerate(inference["pairwise"]):
                    if pair.get("status") == "failed":
                        pairwise_rows.append([pair["group_1"], pair["group_2"], "失败", pair.get("error", {}).get("code"),
                                              "NA", "NA", "NA", "NA"])
                    else:
                        effect_pair = pair.get("effect_size", {})
                        pairwise_rows.append([pair["group_1"], pair["group_2"], format_number(pair.get("p_value")),
                                              format_number(pair.get("p_value_holm")), format_number(effect_pair.get("value")),
                                              effect_pair.get("name", "NA"), format_number(effect_pair.get("ci_low")),
                                              format_number(effect_pair.get("ci_high"))])
                        for column, path, raw in ((2, "p_value", pair.get("p_value")),
                                                  (3, "p_value_holm", pair.get("p_value_holm")),
                                                  (4, "effect_size.value", effect_pair.get("value")),
                                                  (6, "effect_size.ci_low", effect_pair.get("ci_low")),
                                                  (7, "effect_size.ci_high", effect_pair.get("ci_high"))):
                            record(f"group_pairwise_{inference_index}", row_index, column,
                                   f"{prefix}.pairwise[{pair['group_1']} vs {pair['group_2']}].{path}", raw)
                section += "\n\n事后两两比较（Holm 校正）：\n\n" + table(
                    f"group_pairwise_{inference_index}",
                    ["组1", "组2", "p", "Holm p", "效应量", "效应量名称", f"{confidence}CI低", f"{confidence}CI高"], pairwise_rows)
            inference_sections.append(section)
    if not inference_sections:
        inference_sections.append("本案例解析为描述性设计，未虚构组间或因果推断。")

    figure_rows = [[f["file"], f["kind"], f["outcome"], f["aggregation"], f["data_file"],
                    f["values_file"], f.get("bins_file") or "NA"] for f in figures]
    figure_section = table("figures", ["图", "类型", "字段", "聚合/误差", "图形数据", "行级数据", "逐bin数据"], figure_rows)
    figure_section += "\n\n" + "\n\n".join(f"![{f['outcome']}]({f['file']})" for f in figures)
    mapping_rows = [[m["source"], m["canonical"], m["resolved_dtype"], m["unit_in"], m["unit_out"],
                     m["conversion_factor"], m["conversion_offset"]] for m in quality["field_mappings"]]
    source_section = (f"来源类型：`{schema['source']['type']}`；定位：`{schema['source']['locator']}`；"
                      f"编码：`{schema['source'].get('encoding') or 'NA'}`。查询（若有）保存在 `query.sql`。\n\n" +
                      table("field_mappings", ["原字段", "规范字段", "类型", "输入单位", "输出单位", "乘数", "偏移"], mapping_rows))
    cleaning_items = [("原始行数", "rows_before"), ("清洗后行数", "rows_after"),
                      ("精确重复行数", "exact_duplicates"), ("IQR 异常标记数", "outlier_flags")]
    cleaning_rows = []
    for row_index, (label, key) in enumerate(cleaning_items):
        cleaning_rows.append([label, format_number(quality[key])])
        record("cleaning", row_index, 1, f"quality.{key}", quality[key])
    non_finite = quality.get("non_finite", {})
    cleaning_rows.append(["非有限值审计/转缺失",
                          f"{non_finite.get('audited_cells', 0)}/{non_finite.get('converted_to_missing', 0)}"])
    cleaning_rows.append(["非有限值策略", non_finite.get("policy", "error")])
    cleaning_section = table("cleaning", ["指标", "值"], cleaning_rows)
    cleaning_section += ("\n\n缺失、重复和异常均按 `quality.json` 的规则处理；逐行/逐单元格变化见对应 CSV。"
                         "NaN/±Infinity 在导入序列化前逐格审计；按显式 non_finite_policy 拒绝或转缺失，"
                         "统计与绘图边界再次拒绝非有限值。"
                         f"各数值字段保留的 0 值计数：`{quality['zero_values_preserved']}`。")
    quality_section = "\n".join(f"- {'通过' if c['passed'] else '失败'}：{c['detail']} (`{c['check']}`)" for c in checks)
    quality_section += "\n- 报告数值按 `report_values.json:report_locator` 的表/行/列逐单元格精确核验，不使用全文子串匹配。"
    uncertainties = ["推断统计不能仅凭数据证明独立抽样、时间顺序或因果关系；需按实验设计人工确认。"]
    uncertainties.extend(statistics.get("warnings", []))
    uncertainties.extend(figures_doc.get("warnings", []))
    uncertainties.extend(plan.get("report", {}).get("uncertainty", []))
    if any(m["unit_in"] == "unspecified" for m in quality["field_mappings"]):
        uncertainties.append("部分单位未由输入/计划声明，保留为 unspecified，未猜测量纲。")
    design = statistics["resolved_design"]
    if design.get("design_origin") == "auto":
        uncertainties.append("分析设计为自动识别（design_origin=auto），需人工复核分组、结局与预测字段。")
    if design.get("group"):
        uncertainties.append(f"分组字段 `{design['group']}` 与设计来源需结合 task.md/数据字典复核。")
    substitutions = {
        "case_id": case_id, "run_label": plan.get("report", {}).get("label", "实际运行结果；非平台成绩。"),
        "status": "通过" if not statistics["warnings"] else "完成但有警告",
        "rule_version": RULE_VERSION, "design": str(design),
        "input_summary": "导入、清洗及进入统计的行数见下方结构化清洗表。",
        "source_section": source_section, "cleaning_section": cleaning_section,
        "descriptive_table": descriptive_table, "inference_section": "\n\n".join(inference_sections),
        "figure_section": figure_section, "quality_section": quality_section,
        "uncertainty_section": "\n".join(f"- {item}" for item in uncertainties),
    }
    template = Template(template_path.read_text(encoding="utf-8"))
    report = template.substitute(substitutions)
    (stage_dir / "report.md").write_text(report, encoding="utf-8", newline="\n")
    write_json(stage_dir / "report_values.json", {"source": "statistics.json and quality.json",
                                                  "matching": "exact addressed Markdown cells",
                                                  "tables": tables, "values": values})
    checks.extend(_check_report_tables(report, tables, values))
    if not all(c["passed"] for c in checks):
        write_json(stage_dir / "consistency.json", {"passed": False, "checks": checks})
        raise PipelineError("CONSISTENCY_FAILURE", "Report/table/figure consistency check failed", stage="report",
                            details=[c for c in checks if not c["passed"]])
    write_json(stage_dir / "consistency.json", {"passed": True, "checks": checks})
    code_files = sorted(Path(__file__).parent.glob("*.py"))
    checklist = [
        {"item": "input", "status": "passed", "source": schema["source"],
         "evidence": ["01_import/imported_raw.csv", "01_import/source_snapshot", "01_import/manifest.json"],
         "code": [str(path) for path in code_files]},
        {"item": "rows_and_cleaning", "status": "passed", "row_locator": "__source_row / __source_locator",
         "evidence": ["02_clean/cleaned_data.csv", "02_clean/row_changes.csv", "02_clean/cell_changes.csv", "02_clean/quality.json"]},
        {"item": "statistics", "status": "passed_with_warnings" if statistics.get("warnings") else "passed",
         "evidence": ["03_statistics/statistics.json", "03_statistics/descriptive_statistics.csv"],
         "method_code": "scripts/stage_statistics.py"},
        {"item": "figures", "status": "passed", "evidence": [f"04_visualization/{f['file']}" for f in figures],
         "data": [f"04_visualization/{f['values_file']}" for f in figures]},
        {"item": "report_consistency", "status": "passed", "evidence": ["05_report/report.md", "05_report/consistency.json"]},
    ]
    write_json(stage_dir / "checklist.json", {"case_id": case_id, "items": checklist})
    log(stage_dir, "report_complete", checks=len(checks), figures=len(figures))
    return {"row_count": statistics["rows"], "field_count": len(statistics["numeric_fields"]),
            "field_changes": {}, "sources": [{"statistics": str(statistics_dir / "statistics.json")}],
            "warnings": statistics.get("warnings", []),
            "details": {"consistency_checks": len(checks), "figures": len(figures),
                        "uncertainties": uncertainties, "report_values": len(values)}}
