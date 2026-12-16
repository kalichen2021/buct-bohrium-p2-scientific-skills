#!/usr/bin/env python3
"""Auditable, deterministic statistics for explicit CSV/SQLite analysis specifications.

No formal-case answers are embedded. All estimates are computed from the supplied
materials. Fatal input/contract errors produce a partial result.json and exit 2.
"""
from __future__ import annotations

import argparse
import copy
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
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import scipy
from scipy import stats


class InputError(Exception):
    """Invalid or unavailable input; no statistical result should be invented."""


class AnalysisBlocked(Exception):
    """A statistically unsupported analysis; retain descriptions and explain."""


class OutputContractError(InputError):
    """A contract violation whose precise paths must survive failure rebuilding."""

    def __init__(self, message, unmapped=None, structural_errors=None):
        super().__init__(message)
        self.unmapped = list(unmapped or [])
        self.structural_errors = list(structural_errors or [])


class GroupCoverageError(InputError):
    """An observed non-missing group is absent from the complete group_order declaration."""

    def __init__(self, analysis, audit):
        self.analysis_id = analysis["id"]
        self.audit = copy.deepcopy(audit)
        unknown = audit["unlisted_groups"]
        counts = audit["unlisted_group_rows"]
        super().__init__(
            f"Analysis {self.analysis_id} group_order 完整覆盖失败：未列出实际非缺失组 {unknown}；"
            f"各未知组受影响行数={counts}，合计 {audit['unlisted_rows']} 行；"
            f"complete_case_rows_excluded={audit['complete_case_rows_excluded']}。"
            "group_order 是完整覆盖与方向声明，不是筛选器。"
        )


class DuplicateKeyConflict(InputError):
    """Conflicting complete records within a key group; never choose a row arbitrarily."""

    def __init__(self, dataset, conflicts):
        self.dataset = dataset
        self.conflicts = conflicts
        preview = "; ".join(
            f"key={item['key']}, source_rows={item['source_rows']}, distinct_records={item['distinct_records']}"
            for item in conflicts[:5]
        )
        super().__init__(
            f"Dataset {dataset} has {len(conflicts)} conflicting complete duplicate-key group(s); "
            f"key_first refused all deletion. {preview}"
        )


def json_value(value):
    if isinstance(value, dict):
        return {str(k): json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_value(v) for v in value]
    if isinstance(value, np.ndarray):
        return [json_value(v) for v in value.tolist()]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating, float)):
        value = float(value)
        return value if math.isfinite(value) else None
    if isinstance(value, (np.bool_,)):
        return bool(value)
    if value is pd.NA or value is pd.NaT:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    return value


def dump_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(json_value(value), ensure_ascii=False, indent=2), encoding="utf-8")


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def safe_name(value):
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value)).strip("_") or "analysis"


def resolve_material(root, relative):
    root = Path(root).resolve()
    candidate = Path(relative)
    if not candidate.is_absolute():
        candidate = root / candidate
    candidate = candidate.resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise InputError(f"Material path escapes material root: {relative}") from exc
    if not candidate.is_file():
        raise InputError(f"Material file does not exist: {relative}")
    return candidate


def describe_series(series, unit=None, group=None):
    raw = pd.Series(series)
    numeric = pd.to_numeric(raw, errors="coerce")
    valid = numeric[np.isfinite(numeric)]
    n = int(valid.size)
    result = {
        "group": group,
        "n_total": int(raw.size),
        "n_missing": int(raw.size - raw.notna().sum()),
        "n_nonfinite_or_nonnumeric": int(raw.notna().sum() - np.isfinite(numeric).sum()),
        "n_valid": n,
        "missing_fraction": float(raw.isna().mean()) if raw.size else None,
        "unit": unit,
        "mean": float(valid.mean()) if n else None,
        "sd_sample": float(valid.std(ddof=1)) if n > 1 else None,
        "median": float(valid.median()) if n else None,
        "q1": float(valid.quantile(0.25)) if n else None,
        "q3": float(valid.quantile(0.75)) if n else None,
        "min": float(valid.min()) if n else None,
        "max": float(valid.max()) if n else None,
        "skewness_fisher": float(stats.skew(valid, bias=False)) if n > 2 and valid.nunique() > 1 else None,
    }
    return result


def normality(x):
    x = np.asarray(x, dtype=float)
    x = x[np.isfinite(x)]
    answer = {"n": int(x.size), "test": "Shapiro-Wilk", "W": None, "p": None,
              "status": "not_run", "note": ""}
    if x.size < 3:
        answer["note"] = "n<3；不能运行 Shapiro-Wilk。小样本不得据此机械判定正态。"
    elif x.size > 5000:
        answer["note"] = "n>5000；未运行 Shapiro-Wilk，请结合 Q-Q 图和残差诊断。"
    elif np.unique(x).size < 3:
        answer["note"] = "不同取值不足 3 个；正态性检验无信息。"
    else:
        w, p = stats.shapiro(x)
        answer.update({"W": float(w), "p": float(p), "status": "ok",
                       "note": "检验不能证明正态；小样本功效低，大样本对轻微偏离敏感。"})
    return answer


def levene_test(groups):
    groups = [np.asarray(g, dtype=float) for g in groups]
    if len(groups) < 2 or any(g.size < 2 for g in groups) or any(np.unique(g).size < 2 for g in groups):
        return {"test": "Levene (median-centered)", "statistic": None, "p": None,
                "status": "not_run", "note": "样本或组内变异不足。Welch 方法不要求方差齐性。"}
    try:
        stat, p = stats.levene(*groups, center="median")
        return {"test": "Levene (median-centered)", "statistic": float(stat), "p": float(p),
                "status": "ok", "note": "仅作诊断；Welch 为默认，不因 Levene 的 p 值切换主检验。"}
    except Exception as exc:
        return {"test": "Levene (median-centered)", "statistic": None, "p": None,
                "status": "failed", "note": str(exc)}


def mean_ci(mean, se, df, confidence):
    if not all(np.isfinite(v) and v > 0 for v in [se, df]):
        return [None, None]
    half = float(stats.t.ppf((1 + confidence) / 2, df) * se)
    return [float(mean - half), float(mean + half)]


def hedges_g(x, y, confidence, alpha_for_ci=None):
    """Hedges g (x-y), pooled SD; normal approximation CI, explicitly labelled."""
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    nx, ny = x.size, y.size
    if nx < 2 or ny < 2:
        return {"estimate": None, "ci": [None, None], "status": "blocked",
                "note": "每组至少需 n=2。"}
    vx, vy = np.var(x, ddof=1), np.var(y, ddof=1)
    df = nx + ny - 2
    sp2 = ((nx - 1) * vx + (ny - 1) * vy) / df
    if not np.isfinite(sp2) or sp2 <= 0:
        return {"estimate": None, "ci": [None, None], "status": "blocked",
                "note": "合并 SD 为零，标准化均值差无定义；保留原始单位均值差。"}
    d = (np.mean(x) - np.mean(y)) / math.sqrt(sp2)
    correction = 1 - 3 / (4 * df - 1)
    g = correction * d
    # Common large-sample approximation; not represented as an exact Welch interval.
    se_g = math.sqrt((nx + ny) / (nx * ny) + g * g / (2 * df))
    level = confidence if alpha_for_ci is None else 1 - alpha_for_ci
    z = stats.norm.ppf((1 + level) / 2)
    return {"estimate": float(g), "ci": [float(g - z * se_g), float(g + z * se_g)],
            "status": "ok", "correction_J": float(correction),
            "ci_method": "large-sample normal approximation",
            "note": "Hedges g 使用合并组内 SD；区间是近似区间，主均值差区间仍为 Welch t 区间。"}


def holm_adjust(pvalues):
    p = np.asarray(pvalues, dtype=float)
    result = np.full(p.shape, np.nan)
    valid = np.where(np.isfinite(p))[0]
    if not valid.size:
        return result
    order = valid[np.argsort(p[valid])]
    running = 0.0
    m = len(order)
    for rank, index in enumerate(order):
        running = max(running, (m - rank) * p[index])
        result[index] = min(1.0, running)
    return result


def mann_whitney(x, y):
    x, y = np.asarray(x), np.asarray(y)
    try:
        test = stats.mannwhitneyu(x, y, alternative="two-sided", method="auto")
        u = float(test.statistic)
        rbc = 2 * u / (x.size * y.size) - 1
        hl = float(np.median((x[:, None] - y[None, :]).ravel()))
        return {"test": "Mann-Whitney U (sensitivity)", "U_x": u, "p": float(test.pvalue),
                "rank_biserial_x_minus_y": float(rbc), "hodges_lehmann_pairwise_difference": hl,
                "estimand": "分布/随机优劣与两样本 pairwise difference 的典型值；不是均值差检验。",
                "note": "秩双列相关方向为 P(X>Y)-P(X<Y)；HL 为所有 X-Y 的中位数。精确/渐近口径由 SciPy auto 按样本与结决定。"}
    except Exception as exc:
        return {"test": "Mann-Whitney U (sensitivity)", "status": "failed", "note": str(exc)}


def audit_group_coverage(df, spec):
    """Audit every observed non-missing group before any group selection.

    Counts are deliberately computed on the analysis-ready input before dropping
    incomplete value/group rows.  Thus an unknown group remains visible even when
    all of its values are missing, and fatal diagnostics retain both affected-row
    and ordinary complete-case exclusion accounting.
    """
    value, group = spec["value"], spec["group"]
    work = df[[value, group]].copy()
    complete_mask = ~work.isna().any(axis=1)
    observed = work.loc[work[group].notna(), group].astype(str)
    observed_counts = {str(k): int(v) for k, v in observed.value_counts().sort_index().items()}
    complete_observed = work.loc[complete_mask & work[group].notna(), group].astype(str)
    complete_counts = {str(k): int(v) for k, v in complete_observed.value_counts().sort_index().items()}
    levels = spec.get("group_order") or sorted(observed_counts)
    unlisted = sorted(set(observed_counts) - set(levels))
    audit = {
        "analysis_id": spec["id"], "dataset": spec["dataset"], "kind": spec["kind"],
        "group_variable": group, "value_variable": value,
        "group_order": list(levels),
        "group_order_source": "declared" if spec.get("group_order") else "observed_sorted",
        "input_rows_before_group_selection": int(len(work)),
        "observed_groups": list(observed_counts),
        "observed_group_rows": observed_counts,
        "observed_complete_case_group_rows": complete_counts,
        "declared_groups_missing_from_data": [g for g in levels if g not in observed_counts],
        "unlisted_groups": unlisted,
        "unlisted_group_rows": {g: observed_counts[g] for g in unlisted},
        "unlisted_complete_case_rows": {g: complete_counts.get(g, 0) for g in unlisted},
        "unlisted_rows": int(sum(observed_counts[g] for g in unlisted)),
        "missing_group_rows": int(work[group].isna().sum()),
        "missing_value_rows": int(work[value].isna().sum()),
        "complete_case_rows_excluded": int((~complete_mask).sum()),
        "group_order_semantics": "complete coverage and direction declaration; never a filter",
    }
    if unlisted:
        raise GroupCoverageError(spec, audit)
    return work, levels, audit


def independent_analysis(df, spec, variables, alpha, confidence):
    value, group = spec["value"], spec["group"]
    work, levels, coverage = audit_group_coverage(df, spec)
    missing = coverage["complete_case_rows_excluded"]
    work = work.dropna()
    if len(levels) != 2:
        raise AnalysisBlocked(f"独立两样本分析必须恰有 2 个预设组，实际 group_order={levels}")
    labels = set(work[group].astype(str))
    missing_levels = [g for g in levels if g not in labels]
    if missing_levels:
        raise AnalysisBlocked(f"缺少组: {missing_levels}")
    work["_group"] = work[group].astype(str)
    x = pd.to_numeric(work.loc[work["_group"] == levels[0], value], errors="coerce").dropna().to_numpy(float)
    y = pd.to_numeric(work.loc[work["_group"] == levels[1], value], errors="coerce").dropna().to_numpy(float)
    if x.size < 2 or y.size < 2:
        raise AnalysisBlocked(f"独立 Welch 检验每组至少 n=2；实际 n={x.size},{y.size}")
    vx, vy = np.var(x, ddof=1), np.var(y, ddof=1)
    if vx + vy <= 0:
        raise AnalysisBlocked("两组内方差均为零；t 检验和标准化效应量无定义，未硬算 p 值。")
    se2 = vx / x.size + vy / y.size
    if se2 <= 0:
        raise AnalysisBlocked("Welch 标准误为零，无法构造区间。")
    se = math.sqrt(se2)
    df_welch = se2 ** 2 / ((vx / x.size) ** 2 / (x.size - 1) + (vy / y.size) ** 2 / (y.size - 1))
    difference = float(np.mean(x) - np.mean(y))
    t_stat = difference / se
    p = float(2 * stats.t.sf(abs(t_stat), df_welch))
    ci = mean_ci(difference, se, df_welch, confidence)
    assumptions = {"normality": {levels[0]: normality(x), levels[1]: normality(y)},
                   "variance": levene_test([x, y]),
                   "decision": "主分析预设为 Welch；正态性仅作诊断，小样本不按 Shapiro p 机械换检验。",
                   "small_sample_warning": bool(min(x.size, y.size) < 8)}
    effect = hedges_g(x, y, confidence)
    result = {
        "kind": "independent", "design": "independent_two_sample", "status": "ok",
        "groups": levels, "n": [int(x.size), int(y.size)], "complete_case_rows_excluded": missing,
        "group_coverage": coverage,
        "variable": value, "unit": variables[value].get("unit"),
        "primary_test": {"test": "Welch two-sample t", "alternative": "two-sided",
                         "mean_difference_x_minus_y": difference, "standard_error": se,
                         "t": float(t_stat), "df": float(df_welch), "p": p,
                         "ci_level": confidence, "ci": ci,
                         "estimand": "两个独立组总体均值之差（第一组减第二组）"},
        "effect_size": {"name": "Hedges g", **effect},
        "sensitivity": mann_whitney(x, y), "assumptions": assumptions,
        "interpretation": interpret_p(p, alpha, "独立组均值差", ci, variables[value].get("unit")),
        "data": {"x": x.tolist(), "y": y.tolist()},
    }
    return result


def paired_analysis(df, spec, variables, alpha, confidence):
    before, after = spec["before"], spec["after"]
    unit_before, unit_after = variables[before].get("unit"), variables[after].get("unit")
    if unit_before != unit_after:
        raise InputError(f"配对变量单位必须一致：{before}={unit_before}, {after}={unit_after}")
    work = df[[before, after]].copy()
    work[before] = pd.to_numeric(work[before], errors="coerce")
    work[after] = pd.to_numeric(work[after], errors="coerce")
    excluded = int((~np.isfinite(work[before]) | ~np.isfinite(work[after])).sum())
    work = work[np.isfinite(work[before]) & np.isfinite(work[after])]
    b, a = work[before].to_numpy(float), work[after].to_numpy(float)
    if b.size < 2:
        raise AnalysisBlocked(f"配对 t 检验至少需 2 个完整配对；实际 {b.size}")
    d = a - b
    sd = float(np.std(d, ddof=1))
    mean = float(np.mean(d))
    if sd <= 0:
        raise AnalysisBlocked("配对差的标准差为零；配对 t、dz 和 Wilcoxon 不硬算。请核对是否所有差值完全相同。")
    se = sd / math.sqrt(d.size)
    t_stat = mean / se
    p = float(2 * stats.t.sf(abs(t_stat), d.size - 1))
    ci = mean_ci(mean, se, d.size - 1, confidence)
    dz = mean / sd
    # Approximate dz uncertainty using the paired noncentrality standard error approximation.
    se_dz = math.sqrt(1 / d.size + dz * dz / (2 * (d.size - 1)))
    z = stats.norm.ppf((1 + confidence) / 2)
    try:
        wilcox = stats.wilcoxon(d, alternative="two-sided", zero_method="wilcox", method="auto")
        walsh = (d[:, None] + d[None, :]) / 2
        hl = float(np.median(walsh[np.triu_indices(d.size)]))
        sensitivity = {"test": "Wilcoxon signed-rank (sensitivity)", "statistic": float(wilcox.statistic),
                       "p": float(wilcox.pvalue), "hodges_lehmann_walsh_median": hl,
                       "estimand": "非零配对差的对称位置/Walsh 平均伪中位数；不是独立组比较，也不必然等于均值差。",
                       "note": "零差按 wilcox 规则剔除；存在大量零差或对称性不足时谨慎解释。"}
    except Exception as exc:
        sensitivity = {"test": "Wilcoxon signed-rank (sensitivity)", "status": "failed", "note": str(exc)}
    result = {
        "kind": "paired", "design": "paired_within_unit", "status": "ok", "n_pairs": int(d.size),
        "incomplete_pairs_excluded": excluded, "before": before, "after": after,
        "unit": unit_before, "difference": f"{after} - {before}",
        "descriptives": {"before": describe_series(b, unit_before), "after": describe_series(a, unit_after),
                         "paired_difference": describe_series(d, unit_after)},
        "primary_test": {"test": "Student paired t on within-pair differences", "alternative": "two-sided",
                         "mean_paired_difference": mean, "sd_paired_difference": sd,
                         "standard_error": se, "t": float(t_stat), "df": int(d.size - 1), "p": p,
                         "ci_level": confidence, "ci": ci,
                         "estimand": "同一个体内 after-before 的总体平均配对差"},
        "effect_size": {"name": "Cohen dz (paired)", "estimate": float(dz),
                        "ci": [float(dz - z * se_dz), float(dz + z * se_dz)],
                        "ci_method": "large-sample normal approximation",
                        "note": "分母是配对差的 SD，不是独立组 pooled SD。"},
        "assumptions": {"normality_of_paired_differences": normality(d),
                        "decision": "正态性检查作用于配对差而非分别检查前后值；小样本结合 Q-Q 图和领域判断。"},
        "sensitivity": sensitivity,
        "interpretation": interpret_p(p, alpha, "平均配对差", ci, unit_after),
        "data": {"before": b.tolist(), "after": a.tolist(), "difference": d.tolist()},
    }
    return result


def welch_anova(groups):
    k = len(groups)
    n = np.array([g.size for g in groups], dtype=float)
    means = np.array([np.mean(g) for g in groups])
    variances = np.array([np.var(g, ddof=1) for g in groups])
    if np.any(variances <= 0):
        raise AnalysisBlocked("至少一组组内方差为零；Welch ANOVA 权重无定义，未硬算整体 p 值。")
    w = n / variances
    sw = np.sum(w)
    weighted_mean = np.sum(w * means) / sw
    correction_terms = (1 - w / sw) ** 2 / (n - 1)
    a = np.sum(w * (means - weighted_mean) ** 2) / (k - 1)
    b = 1 + 2 * (k - 2) / (k ** 2 - 1) * np.sum(correction_terms)
    f = a / b
    df2 = (k ** 2 - 1) / (3 * np.sum(correction_terms))
    p = stats.f.sf(f, k - 1, df2)
    return float(f), float(k - 1), float(df2), float(p)


def multi_analysis(df, spec, variables, alpha, confidence):
    value, group = spec["value"], spec["group"]
    work, levels, coverage = audit_group_coverage(df, spec)
    excluded = coverage["complete_case_rows_excluded"]
    work = work.dropna()
    if len(levels) < 3:
        raise AnalysisBlocked("多组分析至少需 3 个组；两组应使用 independent。")
    arrays = []
    for level in levels:
        arr = pd.to_numeric(work.loc[work[group].astype(str) == level, value], errors="coerce").dropna().to_numpy(float)
        if arr.size < 2:
            raise AnalysisBlocked(f"组 {level} 有效 n={arr.size}，Welch ANOVA 每组至少需 2。")
        arrays.append(arr)
    f, df1, df2, p = welch_anova(arrays)
    all_values = np.concatenate(arrays)
    grand = np.mean(all_values)
    ssb = sum(g.size * (np.mean(g) - grand) ** 2 for g in arrays)
    ssw = sum(np.sum((g - np.mean(g)) ** 2) for g in arrays)
    sst = ssb + ssw
    msw = ssw / (all_values.size - len(arrays))
    eta2 = ssb / sst if sst > 0 else None
    omega2 = max(0.0, (ssb - (len(arrays) - 1) * msw) / (sst + msw)) if sst + msw > 0 else None
    pairs = []
    pair_p = []
    for i in range(len(arrays)):
        for j in range(i + 1, len(arrays)):
            x, y = arrays[i], arrays[j]
            vx, vy = np.var(x, ddof=1), np.var(y, ddof=1)
            se2 = vx / x.size + vy / y.size
            if se2 <= 0:
                pair = {"contrast": f"{levels[i]} - {levels[j]}", "status": "blocked",
                        "note": "两组方差均零，Welch 比较不可算。"}
            else:
                se = math.sqrt(se2)
                dfw = se2 ** 2 / ((vx / x.size) ** 2 / (x.size - 1) + (vy / y.size) ** 2 / (y.size - 1))
                diff = float(np.mean(x) - np.mean(y))
                t = diff / se
                pp = float(2 * stats.t.sf(abs(t), dfw))
                # Bonferroni family-wise interval accompanies Holm p-values conservatively.
                m = len(levels) * (len(levels) - 1) // 2
                ci_adj = mean_ci(diff, se, dfw, 1 - alpha / m)
                pair = {"contrast": f"{levels[i]} - {levels[j]}", "status": "ok",
                        "mean_difference": diff, "t": float(t), "df": float(dfw), "p_unadjusted": pp,
                        "ci_unadjusted": mean_ci(diff, se, dfw, confidence),
                        "ci_bonferroni_familywise": ci_adj,
                        "hedges_g": hedges_g(x, y, confidence, alpha_for_ci=alpha / m)}
                pair_p.append(pp)
            pairs.append(pair)
    adjusted = holm_adjust(pair_p)
    adj_index = 0
    for pair in pairs:
        if pair.get("status") == "ok":
            pair["p_holm"] = float(adjusted[adj_index])
            adj_index += 1
    try:
        kw = stats.kruskal(*arrays)
        n_total = all_values.size
        epsilon2 = max(0.0, (float(kw.statistic) - len(arrays) + 1) / (n_total - len(arrays)))
        sensitivity = {"test": "Kruskal-Wallis (sensitivity)", "H": float(kw.statistic), "p": float(kw.pvalue),
                       "epsilon_squared": float(epsilon2),
                       "estimand": "分布/秩位置的整体差异；一般不是均值差或中位数差的直接检验。",
                       "note": "仅作敏感性分析；显著整体秩检验后不据此宣称某具体均值方向。"}
    except Exception as exc:
        sensitivity = {"test": "Kruskal-Wallis (sensitivity)", "status": "failed", "note": str(exc)}
    return {
        "kind": "multi", "design": "independent_multi_group", "status": "ok", "groups": levels,
        "n": [int(g.size) for g in arrays], "complete_case_rows_excluded": excluded,
        "group_coverage": coverage,
        "variable": value, "unit": variables[value].get("unit"),
        "primary_test": {"test": "Welch one-way ANOVA", "F": f, "df1": df1, "df2": df2, "p": p,
                         "estimand": "多个独立组总体均值是否存在任一差异；不是特定两两方向"},
        "effect_size": {"eta_squared_classic_decomposition": eta2, "omega_squared_classic_decomposition": omega2,
                        "ci": [None, None], "ci_method": "not computed for omnibus eta/omega; see pairwise mean and Hedges g intervals",
                        "note": "eta/omega 使用普通单因素平方和分解描述解释比例；主检验仍为 Welch。omega 负值按 0 截断。"},
        "posthoc": {"method": "pairwise Welch t; Holm-adjusted p; conservative Bonferroni family-wise CI",
                    "family": f"全部 {len(pairs)} 个两两比较", "comparisons": pairs},
        "sensitivity": sensitivity,
        "assumptions": {"normality_by_group": {level: normality(g) for level, g in zip(levels, arrays)},
                        "variance": levene_test(arrays),
                        "decision": "Welch 整体检验为默认；不因 Levene 结果切换。事后 p 使用 Holm 控制 FWER。"},
        "interpretation": interpret_p(p, alpha, "多组均值的总体差异", None, variables[value].get("unit")),
        "data": {level: g.tolist() for level, g in zip(levels, arrays)},
    }


def extended_number(value):
    """Keep legitimate zero-cell conditional estimates/CI bounds JSON-explicit."""
    value = float(value)
    if math.isnan(value):
        raise ValueError("conditional odds-ratio calculation returned NaN")
    if math.isinf(value):
        return "Infinity" if value > 0 else "-Infinity"
    return value


def fisher_2x2(observed_int, confidence):
    """Fisher p plus the genuine conditional MLE and exact conditional CI.

    The sample odds ratio returned by fisher_exact is retained only under an
    explicitly different name.  Any MLE/CI failure is structured and degrades
    the analysis; it is never relabelled as a conditional estimate.
    """
    sample_odds, p_fisher = stats.fisher_exact(observed_int, alternative="two-sided")
    answer = {
        "test": "Fisher exact (2x2)", "status": "ok", "p": float(p_fisher),
        "odds_ratio_sample": extended_number(sample_odds),
        "odds_ratio_conditional": None, "conditional_mle_status": "not_computed",
        "ci_level": confidence, "odds_ratio_ci": [None, None],
        "ci_method": "unavailable", "ci_status": "not_computed",
        "note": "条件 OR 是固定边际下的 MLE，CI 为精确条件区间；样本 OR 另列。OR 不是风险比。",
    }
    failures = []
    try:
        # scipy requires an integer table; float counts trigger the original silent failure.
        or_result = stats.contingency.odds_ratio(observed_int, kind="conditional")
        answer["odds_ratio_conditional"] = extended_number(or_result.statistic)
        answer["conditional_mle_status"] = "ok"
    except Exception as exc:
        failures.append(f"conditional MLE failed: {type(exc).__name__}: {exc}")
        answer["conditional_mle_status"] = "failed"
    if answer["conditional_mle_status"] == "ok":
        try:
            interval = or_result.confidence_interval(confidence_level=confidence)
            answer["odds_ratio_ci"] = [extended_number(interval.low), extended_number(interval.high)]
            answer["ci_method"] = "conditional exact confidence interval"
            answer["ci_status"] = "ok"
        except Exception as exc:
            failures.append(f"conditional exact CI failed: {type(exc).__name__}: {exc}")
            answer["ci_status"] = "failed"
    else:
        answer["ci_status"] = "not_computed"
    if failures:
        answer["status"] = "degraded"
        answer["degradation"] = {
            "reason": "; ".join(failures),
            "fallback": "Fisher p retained; no sample-OR substitution for conditional MLE; CI remains null",
        }
    return answer


def categorical_analysis(df, spec, variables, alpha, confidence):
    row, col = spec["row"], spec["column"]
    work = df[[row, col]].copy()
    excluded = int(work.isna().any(axis=1).sum())
    work = work.dropna()
    if work.empty:
        raise AnalysisBlocked("两个分类变量没有完整记录。")
    table = pd.crosstab(work[row].astype(str), work[col].astype(str))
    if table.shape[0] < 2 or table.shape[1] < 2:
        raise AnalysisBlocked(f"列联表维度 {table.shape} 不足，至少需要 2x2。")
    observed_int = table.to_numpy(dtype=np.int64)
    observed = observed_int.astype(float)
    chi2, p_chi, dof, expected = stats.chi2_contingency(observed, correction=False)
    sparse_fraction = float(np.mean(expected < 5))
    minimum_expected = float(np.min(expected))
    sparse = minimum_expected < 1 or sparse_fraction > 0.20
    n = observed.sum()
    denom = min(table.shape[0] - 1, table.shape[1] - 1)
    cramer = math.sqrt(chi2 / (n * denom)) if denom > 0 and n > 0 else None
    primary = {"test": "Pearson chi-square (no Yates correction)", "chi2": float(chi2), "df": int(dof),
               "p": float(p_chi), "status": "blocked_sparse" if sparse else "ok",
               "minimum_expected": minimum_expected, "fraction_expected_below_5": sparse_fraction,
               "estimand": "两个分类变量的总体关联；不证明因果。"}
    fisher = None
    analysis_issues = []
    if table.shape == (2, 2):
        fisher = fisher_2x2(observed_int, confidence)
        if fisher["status"] == "degraded":
            analysis_issues.append({
                "severity": "warning", "type": "conditional_odds_ratio_degraded",
                "message": f"2x2 条件 OR/精确 CI 已结构化降级：{fisher['degradation']['reason']}；未用样本 OR 冒充条件 MLE。",
            })
        if sparse:
            primary = fisher | {"estimand": "2x2 分类关联；条件 odds ratio MLE 及其精确条件区间（若状态 ok）",
                                "minimum_expected": minimum_expected, "fraction_expected_below_5": sparse_fraction}
    if sparse and table.shape != (2, 2):
        primary["test"] = "Pearson chi-square (expected-frequency assumptions failed; asymptotic p suppressed)"
        primary["p"] = None
        primary["asymptotic_p_suppressed"] = True
    interpretation = (interpret_p(primary.get("p"), alpha, "分类关联", None, None)
                      if primary.get("status") != "blocked_sparse" else
                      "期望频数条件不满足且不是 2x2；不报告卡方显著性结论，需人工选择有依据的类别处理或扩展精确方法。")
    if fisher and fisher["status"] == "degraded":
        interpretation += " 条件 OR/精确 CI 未完整获得；只能按已保留的 Fisher p 和其他可用结果作有限解释。"
    status = "partial" if (sparse and table.shape != (2, 2)) or analysis_issues else "ok"
    return {
        "kind": "categorical", "design": "categorical_association", "status": status,
        "n_valid": int(n), "complete_case_rows_excluded": excluded,
        "row": row, "column": col, "observed": observed_int.tolist(),
        "row_levels": table.index.tolist(), "column_levels": table.columns.tolist(),
        "expected": expected.tolist(), "primary_test": primary, "fisher_exact": fisher,
        "analysis_issues": analysis_issues,
        "effect_size": {"name": "Cramer's V (uncorrected)", "estimate": cramer,
                        "ci": [None, None], "ci_method": "not computed; 2x2 conditional OR exact CI is provided separately when available",
                        "note": "0 表示样本中无关联，数值不表示因果效应；稀疏列联表中的 V 仅供参考。"},
        "assumptions": {"expected_cell_rule": "最小期望频数>=1 且期望<5的格子比例<=20%",
                        "sparse": sparse, "decision": "2x2 稀疏时使用 Fisher；更大稀疏表不伪造卡方 p，需要精确/Monte Carlo 扩展或合并有领域依据的类别。"},
        "interpretation": interpretation,
        "data": {"row": work[row].astype(str).tolist(), "column": work[col].astype(str).tolist()},
    }


def descriptive_analysis(df, spec, variables, alpha, confidence):
    value = spec["value"]
    unit = variables[value].get("unit")
    by = spec.get("by")
    if by:
        rows = []
        for level, part in df.groupby(by, dropna=False, sort=True):
            rows.append(describe_series(part[value], unit, str(level)))
        return {"kind": "descriptive", "status": "ok", "variable": value, "by": by,
                "unit": unit, "descriptives": rows, "interpretation": "描述统计不代表组间推断；CI 不是个体预测范围。"}
    return {"kind": "descriptive", "status": "ok", "variable": value, "unit": unit,
            "descriptives": describe_series(df[value], unit), "interpretation": "SD/IQR 描述离散程度；未提供个体参考范围。"}


def interpret_p(p, alpha, target, ci, unit):
    if p is None or not np.isfinite(p):
        return "检验不可用；请依据结构化异常说明处理，不能宣称无效或等效。"
    suffix = f"，均值差估计区间单位为 {unit}" if unit and ci is not None else ""
    if p < alpha:
        return f"在 alpha={alpha:g} 下，对{target}有统计证据（p={p:.6g}）{suffix}。p 值不证明有效、因果或实际重要性；区间是总体参数估计的不确定性，不是个体取值范围。"
    return f"在 alpha={alpha:g} 下，对{target}的证据不足（p={p:.6g}）{suffix}。这不等同于证明无差异或等效；应结合区间宽度、效应量和研究背景。"


def analysis_variables(spec):
    kind = spec.get("kind")
    if kind == "independent" or kind == "multi":
        return [spec.get("value")], [spec.get("group")]
    if kind == "paired":
        return [spec.get("before"), spec.get("after")], []
    if kind == "categorical":
        return [], [spec.get("row"), spec.get("column")]
    if kind == "descriptive":
        numeric = [spec.get("value")]
        return numeric, ([spec.get("by")] if spec.get("by") else [])
    raise InputError(f"Unsupported analysis kind: {kind}")


def validate_spec(spec, dataframes):
    if not isinstance(spec, dict) or not isinstance(spec.get("datasets"), dict) or not spec["datasets"]:
        raise InputError("Spec requires a non-empty datasets object.")
    if not isinstance(spec.get("analyses"), list) or not spec["analyses"]:
        raise InputError("Spec requires a non-empty analyses list.")
    variables = spec.get("variables", {})
    ids = set()
    for index, analysis in enumerate(spec["analyses"]):
        analysis.setdefault("id", f"analysis_{index + 1}")
        if analysis["id"] in ids:
            raise InputError(f"Duplicate analysis id: {analysis['id']}")
        ids.add(analysis["id"])
        dataset = analysis.get("dataset")
        if dataset not in dataframes:
            raise InputError(f"Analysis {analysis['id']} references unknown dataset {dataset}")
        numeric, categorical = analysis_variables(analysis)
        for name in numeric:
            if not name or name not in variables:
                raise InputError(f"Analysis {analysis['id']} lacks variable metadata for {name}")
            unit = variables[name].get("unit")
            if not unit or str(unit).strip().lower() in {"unknown", "?", "unclear", "不明"}:
                raise InputError(f"单位不明：{name}。请从数据字典确认单位；unitless 变量显式写 'unitless'，不得硬算。")
            if variables[name].get("kind", "numeric") != "numeric":
                raise InputError(f"Analysis variable must be numeric: {name}")
        for name in categorical:
            if not name or name not in dataframes[dataset].columns:
                raise InputError(f"Analysis {analysis['id']} missing categorical column: {name}")
        for name in numeric:
            if name not in dataframes[dataset].columns:
                raise InputError(f"Analysis {analysis['id']} missing numeric column: {name}")
        if analysis["kind"] == "paired":
            if variables[analysis["before"]].get("unit") != variables[analysis["after"]].get("unit"):
                raise InputError(f"Analysis {analysis['id']} has inconsistent paired units")
    alpha = float(spec.get("alpha", 0.05))
    confidence = float(spec.get("confidence_level", 1 - alpha))
    if not 0 < alpha < 1 or not 0 < confidence < 1:
        raise InputError("alpha and confidence_level must be in (0,1)")
    return alpha, confidence


# pandas' documented default CSV missing tokens.  They are applied only to the
# analysis copy *after* the raw-string duplicate audit; raw keys are never rewritten.
CSV_DEFAULT_NA_VALUES = frozenset({
    "", "#N/A", "#N/A N/A", "#NA", "-1.#IND", "-1.#QNAN", "-NaN", "-nan",
    "1.#IND", "1.#QNAN", "<NA>", "N/A", "NA", "NULL", "NaN", "None",
    "n/a", "nan", "null",
})


def token_list(value):
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return list(value)
    return [value]


def csv_missing_mask(raw_view, na_values=None):
    """Reproduce declared/default NA handling without altering the raw audit view."""
    mask = raw_view.isin(CSV_DEFAULT_NA_VALUES)
    if isinstance(na_values, dict):
        for column, values in na_values.items():
            if column in raw_view.columns:
                mask[column] = mask[column] | raw_view[column].isin(token_list(values))
    elif na_values is not None:
        mask = mask | raw_view.isin(token_list(na_values))
    return mask


def load_datasets(spec, material_root, snapshot_dir):
    frames, sources, queries, changes = {}, [], [], []
    global_cleaning = spec.get("cleaning", {})
    variables = spec.get("variables", {})
    # Only variables actually declared as numeric analysis inputs are converted.
    # Merely listing an unused numeric-looking field in variables is insufficient.
    numeric_by_dataset = {name: set() for name in spec["datasets"]}
    analysis_columns_by_dataset = {name: set() for name in spec["datasets"]}
    for analysis in spec.get("analyses", []):
        numeric, categorical = analysis_variables(analysis)
        dataset = analysis.get("dataset")
        if dataset in numeric_by_dataset:
            numeric_by_dataset[dataset].update(
                name for name in numeric
                if name and variables.get(name, {}).get("kind", "numeric") == "numeric"
            )
            analysis_columns_by_dataset[dataset].update(name for name in numeric + categorical if name)
    for name, source in spec["datasets"].items():
        # A source may override global cleaning when heterogeneous tables need different rules.
        cleaning = dict(global_cleaning)
        cleaning.update(source.get("cleaning", {}))
        source_type = source.get("type", "csv").lower()
        path = resolve_material(material_root, source.get("path", ""))
        raw_hash = sha256(path)
        relative_material_path = path.relative_to(Path(material_root).resolve())
        snapshot_target = Path(snapshot_dir) / relative_material_path
        snapshot_target.parent.mkdir(parents=True, exist_ok=True)
        if snapshot_target.resolve() != path.resolve():
            shutil.copy2(path, snapshot_target)
        source_record = {"dataset": name, "type": source_type, "path": str(Path(source["path"]).as_posix()),
                         "snapshot": str(snapshot_target.relative_to(Path(snapshot_dir).parent).as_posix()),
                         "bytes": path.stat().st_size, "sha256": raw_hash,
                         "raw_audit_view": "string cells before numeric conversion; no key trim or normalization"}
        if source_type == "csv":
            try:
                # keep_default_na=False is essential: even blank/NA-looking key text
                # must survive for the audit.  dtype=str prevents 01/1/1e0 collisions.
                raw_view = pd.read_csv(path, encoding=source.get("encoding", "utf-8"),
                                       dtype=str, na_values=[], keep_default_na=False)
            except Exception as exc:
                raise InputError(f"CSV 读取失败 {source.get('path')}: {exc}") from exc
        elif source_type == "sqlite":
            query = source.get("query")
            if not query or not re.match(r"^\s*(SELECT|WITH)\b", query, re.I):
                raise InputError(f"SQLite dataset {name} requires a SELECT/WITH query")
            queries.append(f"-- dataset: {name}; source: {Path(source['path']).name}\n{query.rstrip(';')};\n")
            try:
                uri = path.resolve().as_uri() + "?mode=ro"
                with sqlite3.connect(uri, uri=True) as connection:
                    cursor = connection.execute(query)
                    columns = [item[0] for item in cursor.description]
                    rows = cursor.fetchall()
                # Do not use read_sql_query's dtype inference.  NULL stays missing;
                # every non-NULL table value has an exact string audit representation.
                raw_view = pd.DataFrame(rows, columns=columns, dtype=object)
                raw_view = raw_view.apply(lambda column: column.map(
                    lambda value: pd.NA if value is None else str(value)))
                source_record["query"] = query
                source_record["database_access"] = "read-only URI; query executed"
            except Exception as exc:
                source_record["database_access"] = f"failed: {exc}"
                sources.append(source_record)
                raise InputError(f"SQLite 查询失败 {source.get('path')}: {exc}") from exc
        else:
            raise InputError(f"Unsupported dataset type: {source_type}")
        if raw_view.columns.duplicated().any():
            raise InputError(f"Dataset {name} has duplicate column names")
        raw_view.insert(0, "_source_row", np.arange(1, len(raw_view) + 1))
        df = raw_view.copy()
        raw_n = len(raw_view)
        duplicate_policy = cleaning.get("duplicate_policy", "none")
        if duplicate_policy not in {"none", "exact", "key_first"}:
            raise InputError(f"Unknown duplicate_policy: {duplicate_policy}")
        tokens = cleaning.get("missing_tokens", [])
        raw_columns = raw_view.drop(columns=["_source_row"])
        # All exact-duplicate and key-first decisions use this raw string view.
        # Consequently 01/1, 1/1.0, 1/1e0 and whitespace variants cannot merge.
        exact_duplicates = int(raw_columns.duplicated().sum())
        raw_duplicate_mask = raw_columns.duplicated(keep="first")
        key_first_remove_mask = pd.Series(False, index=raw_view.index)
        missing_key_rows = 0
        key_first_keys = None
        if duplicate_policy == "key_first":
            keys = cleaning.get("key") or []
            if not keys or len(set(keys)) != len(keys) or any(key not in raw_view.columns for key in keys):
                raise InputError(f"key_first duplicate policy for {name} requires distinct, valid cleaning.key columns")
            key_first_keys = keys
            if source_type == "csv":
                declared_missing = csv_missing_mask(raw_view, source.get("na_values", None))
                missing_key_mask = declared_missing[keys].any(axis=1) | raw_view[keys].isin(tokens).any(axis=1)
            else:
                # SQL NULL and empty text have unknown identity.  Other text,
                # including the literal 'null', remains an exact unnormalised key.
                missing_key_mask = raw_view[keys].isna().any(axis=1) | raw_view[keys].eq("").any(axis=1)
                missing_key_mask = missing_key_mask | raw_view[keys].isin(tokens).any(axis=1)
            missing_key_rows = int(missing_key_mask.sum())
            eligible = ~missing_key_mask
            non_key_columns = [column for column in raw_view.columns if column not in set(keys + ["_source_row"])]
            conflicts = []
            repeated = raw_view.loc[eligible & raw_view.duplicated(keys, keep=False)]
            if not repeated.empty and non_key_columns:
                for key_values, group in repeated.groupby(keys, dropna=False, sort=False):
                    distinct = group[non_key_columns].drop_duplicates(keep="first")
                    if len(distinct) > 1:
                        key_record = (json_value(key_values[0] if isinstance(key_values, tuple) else key_values)
                                      if len(keys) == 1 else json_value(list(key_values)))
                        conflicts.append({
                            "key": {keys[0]: key_record} if len(keys) == 1 else dict(zip(keys, key_record)),
                            "source_rows": [int(v) for v in group["_source_row"].tolist()],
                            "distinct_records": int(len(distinct)),
                            "distinct_non_key_records": json_value(distinct.to_dict(orient="records")),
                        })
            if conflicts:
                # No keep=first mask or deletion has been applied at this point.
                raise DuplicateKeyConflict(name, conflicts)
            # Missing keys are ineligible for deletion: repeated blanks/NULLs do not
            # establish that two observations are the same individual.
            key_first_remove_mask = raw_view.duplicated(keys, keep="first") & eligible
        # Apply raw duplicate decisions before missing/numeric analysis conversion.
        if duplicate_policy == "exact":
            before = len(df)
            df = df.loc[~raw_duplicate_mask].copy()
            changes.append({"dataset": name, "stage": "deduplicate",
                            "rule": "remove later exact full-row duplicates using raw string cells before NA/numeric conversion",
                            "rows_removed": before - len(df), "exact_duplicates_detected": exact_duplicates,
                            "raw_string_audit": True})
        elif duplicate_policy == "key_first":
            removed = int(key_first_remove_mask.sum())
            df = df.loc[~key_first_remove_mask].copy()
            changes.append({"dataset": name, "stage": "deduplicate",
                            "rule": f"first row by exact raw strings {keys}; all eligible complete key groups checked for raw non-key conflicts; no trim/case/numeric normalization; missing keys retained",
                            "rows_removed": removed, "exact_duplicates_detected": exact_duplicates,
                            "conflicting_key_groups": 0, "raw_string_audit": True,
                            "missing_key_rows_preserved": missing_key_rows,
                            "key_normalization": "none"})
        if source_type == "csv":
            # Missing markers affect declared analysis fields only after raw auditing.
            # Unused/key-only columns retain their exact strings in cleaned output.
            analysis_columns = sorted(analysis_columns_by_dataset[name])
            missing_mask = pd.DataFrame(False, index=raw_view.index, columns=raw_view.columns)
            if analysis_columns:
                missing_mask[analysis_columns] = csv_missing_mask(
                    raw_view[analysis_columns], source.get("na_values", None))
            df = df.mask(missing_mask.loc[df.index])
        if tokens:
            df = df.replace(tokens, np.nan)
            changes.append({"dataset": name, "stage": "missing_tokens", "tokens": tokens,
                            "rule": "replace declared tokens with NA after raw duplicate audit; never convert missing to zero"})
        for variable in sorted(numeric_by_dataset[name]):
            if variable in df.columns:
                original_nonmissing = df[variable].notna()
                converted = pd.to_numeric(df[variable], errors="coerce")
                coercion = int((original_nonmissing & converted.isna()).sum())
                infinities = int(np.isinf(converted.to_numpy(dtype=float, na_value=np.nan)).sum())
                if coercion or infinities:
                    changes.append({"dataset": name, "variable": variable, "stage": "numeric_validation",
                                    "nonnumeric_to_missing": coercion, "infinite_to_missing": infinities,
                                    "rule": "declared analysis numeric variable only; invalid numeric values excluded from relevant complete-case analysis after raw audit"})
                df[variable] = converted.replace([np.inf, -np.inf], np.nan)
        outlier_policy = cleaning.get("outlier_policy", "flag")
        if outlier_policy not in {"flag", "exclude"}:
            raise InputError("outlier_policy must be flag or exclude")
        outlier_variables = cleaning.get("outlier_variables", sorted(numeric_by_dataset[name]))
        invalid_outliers = [variable for variable in outlier_variables
                            if variable in df.columns and variable not in numeric_by_dataset[name]]
        if invalid_outliers:
            raise InputError(f"outlier_variables must be declared numeric variables used by an analysis: {invalid_outliers}")
        exclude_mask = pd.Series(False, index=df.index)
        for variable in outlier_variables:
            if variable not in df.columns:
                continue
            values = pd.to_numeric(df[variable], errors="coerce")
            q1, q3 = values.quantile([0.25, 0.75])
            iqr = q3 - q1
            low, high = q1 - 1.5 * iqr, q3 + 1.5 * iqr
            flag = values.notna() & ((values < low) | (values > high)) if iqr > 0 else pd.Series(False, index=df.index)
            df[f"outlier__{variable}"] = flag
            changes.append({"dataset": name, "stage": "outlier_audit", "variable": variable,
                            "rule": "1.5*IQR Tukey fence; statistical flag is not proof of error",
                            "q1": q1, "q3": q3, "lower_fence": low, "upper_fence": high,
                            "flagged": int(flag.sum()), "action": outlier_policy})
            if outlier_policy == "exclude":
                exclude_mask |= flag
        if outlier_policy == "exclude":
            removed = int(exclude_mask.sum())
            df = df.loc[~exclude_mask].copy()
            changes.append({"dataset": name, "stage": "outlier_exclusion", "rows_removed": removed,
                            "rule": "explicit spec exclusion of any row flagged in outlier_variables"})
        frames[name] = df.reset_index(drop=True)
        source_record.update({"raw_rows": raw_n, "analysis_ready_rows": len(df),
                              "exact_duplicate_rows_detected": exact_duplicates,
                              "duplicate_policy": duplicate_policy, "outlier_policy": outlier_policy,
                              "numeric_variables_converted": sorted(numeric_by_dataset[name])})
        if duplicate_policy == "key_first":
            source_record.update({"key_normalization": "none",
                                  "missing_key_rows_preserved": missing_key_rows})
        sources.append(source_record)
    return frames, sources, queries, changes


def audit_tables(frames, variables):
    audit = []
    for dataset, df in frames.items():
        for column in df.columns:
            if column.startswith("outlier__"):
                continue
            entry = {"dataset": dataset, "variable": column, "dtype": str(df[column].dtype),
                     "n_rows": len(df), "n_missing": int(df[column].isna().sum()),
                     "missing_fraction": float(df[column].isna().mean()) if len(df) else None,
                     "n_distinct": int(df[column].nunique(dropna=True)),
                     "unit": variables.get(column, {}).get("unit")}
            audit.append(entry)
    return audit


def high_missing_issues(frames, spec):
    issues = []
    threshold = float(spec.get("cleaning", {}).get("high_missing_block_fraction", 0.5))
    for analysis in spec["analyses"]:
        numeric, categorical = analysis_variables(analysis)
        names = numeric + categorical
        df = frames[analysis["dataset"]]
        for name in names:
            fraction = float(df[name].isna().mean())
            if fraction > 0.2:
                issues.append({"severity": "error" if fraction > threshold else "warning",
                               "analysis_id": analysis["id"], "variable": name,
                               "type": "high_missingness", "missing_fraction": fraction,
                               "message": (f"缺失比例 {fraction:.3f} 超过阻断阈值 {threshold:.3f}；推断被阻断" if fraction > threshold
                                           else f"缺失比例 {fraction:.3f} 超过 20%；完整案例可能有选择偏倚")})
    return issues, threshold


def fallback_descriptives(df, spec, variables):
    """Retain observed-data summaries when an inferential method is blocked."""
    kind = spec["kind"]
    rows = []
    if kind in {"independent", "multi"}:
        value, group = spec["value"], spec["group"]
        unit = variables[value].get("unit")
        levels = spec.get("group_order") or sorted(df[group].dropna().astype(str).unique())
        for level in levels:
            values = df.loc[df[group].astype(str) == level, value]
            rows.append({"variable": value, **describe_series(values, unit, str(level))})
    elif kind == "paired":
        before, after = spec["before"], spec["after"]
        unit = variables[before].get("unit")
        rows.append({"variable": before, **describe_series(df[before], unit)})
        rows.append({"variable": after, **describe_series(df[after], unit)})
        complete = df[[before, after]].dropna()
        if len(complete):
            rows.append({"variable": f"{after} - {before}",
                         **describe_series(complete[after] - complete[before], unit)})
    elif kind == "descriptive":
        value, unit = spec["value"], variables[spec["value"]].get("unit")
        if spec.get("by"):
            for level, part in df.groupby(spec["by"], dropna=False, sort=True):
                rows.append({"variable": value, **describe_series(part[value], unit, str(level))})
        else:
            rows.append({"variable": value, **describe_series(df[value], unit)})
    return rows


def save_chart(result, output):
    if result.get("status") == "blocked":
        return None, None
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception as exc:
        return None, f"matplotlib unavailable: {exc}"
    chart_dir = Path(output) / "charts"
    chart_dir.mkdir(parents=True, exist_ok=True)
    name = safe_name(result["id"])
    path = chart_dir / f"{name}.png"
    fig, ax = plt.subplots(figsize=(7.2, 4.5), dpi=140)
    kind = result["kind"]
    if kind == "independent":
        ax.boxplot([result["data"]["x"], result["data"]["y"]], labels=result["groups"], showmeans=True)
        ax.set_ylabel(f"{result['variable']} ({result.get('unit')})")
        ax.set_title("Independent groups: distribution and mean")
    elif kind == "paired":
        b, a = result["data"]["before"], result["data"]["after"]
        for x, y in zip(b, a):
            ax.plot([0, 1], [x, y], color="0.65", linewidth=0.8)
        ax.scatter(np.zeros(len(b)), b, label=result["before"], zorder=3)
        ax.scatter(np.ones(len(a)), a, label=result["after"], zorder=3)
        ax.set_xticks([0, 1], [result["before"], result["after"]])
        ax.set_ylabel(result.get("unit") or "value")
        ax.set_title("Within-pair trajectories")
    elif kind == "multi":
        ax.boxplot([result["data"][level] for level in result["groups"]], labels=result["groups"], showmeans=True)
        ax.set_ylabel(f"{result['variable']} ({result.get('unit')})")
        ax.set_title("Multiple independent groups")
    elif kind == "categorical":
        observed = np.asarray(result["observed"], dtype=float)
        bottom = np.zeros(observed.shape[0])
        for j, level in enumerate(result["column_levels"]):
            ax.bar(result["row_levels"], observed[:, j], bottom=bottom, label=str(level))
            bottom += observed[:, j]
        ax.set_ylabel("count")
        ax.set_title("Observed contingency counts")
        ax.legend(title=result["column"], fontsize=8)
    elif kind == "descriptive":
        desc = result["descriptives"]
        if isinstance(desc, list):
            positions, labels = [], []
            for index, row in enumerate(desc):
                if row.get("n_valid", 0) < 1:
                    continue
                positions.append(index)
                labels.append(str(row.get("group")))
                ax.plot([row["min"], row["max"]], [index, index], color="steelblue", linewidth=1)
                ax.plot([row["q1"], row["q3"]], [index, index], color="steelblue", linewidth=8, solid_capstyle="butt")
                ax.scatter([row["median"]], [index], color="black", zorder=3)
            ax.set_yticks(positions, labels)
            ax.set_title("Five-number summaries: min, Q1, median, Q3, max")
        else:
            ax.axis("off")
            if desc["n_valid"]:
                ax.text(0.02, 0.75, f"n={desc['n_valid']}; median={desc['median']:.4g}\nQ1={desc['q1']:.4g}; Q3={desc['q3']:.4g}", fontsize=13)
            else:
                ax.text(0.02, 0.75, f"n=0; missing={desc['n_missing']}\nNo numeric summary is available", fontsize=13)
    fig.tight_layout()
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)
    return str(path.relative_to(Path(output)).as_posix()), None


def flatten_results(results):
    descriptive_rows, inference_rows, effect_rows = [], [], []
    for result in results:
        aid = result["id"]
        if result.get("status") == "blocked":
            for desc in result.get("descriptive_statistics", []):
                descriptive_rows.append({"analysis_id": aid, **desc})
            continue
        if result["kind"] == "paired":
            for label, desc in result["descriptives"].items():
                descriptive_rows.append({"analysis_id": aid, "variable": label, **desc})
        elif result["kind"] == "descriptive":
            desc = result["descriptives"]
            for row in desc if isinstance(desc, list) else [desc]:
                descriptive_rows.append({"analysis_id": aid, "variable": result["variable"], **row})
        elif result["kind"] in {"independent", "multi"} and "data" in result:
            for level, n in zip(result["groups"], result["n"]):
                values = result["data"]["x"] if result["kind"] == "independent" and level == result["groups"][0] else (
                    result["data"]["y"] if result["kind"] == "independent" else result["data"][level])
                descriptive_rows.append({"analysis_id": aid, "variable": result["variable"],
                                         **describe_series(values, result.get("unit"), level)})
        primary = result.get("primary_test", {})
        if primary:
            row = {"analysis_id": aid, "kind": result["kind"], "status": result["status"]}
            for key, value in primary.items():
                if key != "ci":
                    row[key] = json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value
                else:
                    row["ci_low"], row["ci_high"] = value
            inference_rows.append(row)
        effect = result.get("effect_size")
        if effect:
            effect_rows.append({"analysis_id": aid, "kind": result["kind"],
                                "effect_json": json.dumps(json_value(effect), ensure_ascii=False)})
        if result["kind"] == "multi":
            for pair in result["posthoc"]["comparisons"]:
                inference_rows.append({"analysis_id": aid, "kind": "posthoc_welch_holm", **{
                    k: (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v)
                    for k, v in pair.items()}})
    return descriptive_rows, inference_rows, effect_rows


def make_report(case_id, results, sources, issues, changes, environment, alpha, confidence):
    lines = [f"# 统计分析报告：{case_id}", "", "> 本报告由输入材料实时计算。统计显著不等于实际重要或因果；置信区间针对总体参数，不是个体范围。",
             "", f"- 双侧 alpha：{alpha}", f"- 置信水平：{confidence}", f"- 总体状态：{'部分分析受阻' if any(r['status'] != 'ok' for r in results) else '已完成可支持的分析'}",
             "", "## 数据来源与清洗", ""]
    for source in sources:
        lines.append(f"- `{source['dataset']}`：{source['type']} `{source['path']}`，SHA256 `{source['sha256']}`；原始 {source.get('raw_rows')} 行，审计后 {source.get('analysis_ready_rows')} 行；重复策略 `{source.get('duplicate_policy')}`，异常值策略 `{source.get('outlier_policy')}`。")
    lines += ["", "清洗变更记录完整保存于 `change_records.json`。IQR 越界仅是统计标记，不自动等同录入错误。",
              "", "## 分析结果", ""]
    for r in results:
        lines += [f"### {r['id']}（{r['kind']}）", ""]
        if r["status"] == "blocked":
            lines += [f"**未执行推断：** {r.get('block_reason')}", ""]
            if r.get("descriptive_statistics"):
                lines += ["可用观测的描述统计仍保留于 `descriptive.csv`，不能替代被阻断的推断。", ""]
            continue
        if r["kind"] == "independent":
            p = r["primary_test"]
            lines += [f"- 设计：独立两样本；n={r['n']}；完整案例排除 {r['complete_case_rows_excluded']} 行。",
                      f"- Welch：均值差（{r['groups'][0]}−{r['groups'][1]}）={p['mean_difference_x_minus_y']:.8g} {r['unit']}，95% 或指定水平 CI [{p['ci'][0]:.8g}, {p['ci'][1]:.8g}]，t({p['df']:.6g})={p['t']:.8g}，p={p['p']:.8g}。",
                      f"- Hedges g={r['effect_size']['estimate'] if r['effect_size']['estimate'] is not None else '不可估'}；{r['effect_size']['note']}",
                      f"- 解释：{r['interpretation']}"]
        elif r["kind"] == "paired":
            p = r["primary_test"]
            lines += [f"- 设计：配对；完整配对 n={r['n_pairs']}；方向 `{r['difference']}`。",
                      f"- 平均配对差={p['mean_paired_difference']:.8g} {r['unit']}，CI [{p['ci'][0]:.8g}, {p['ci'][1]:.8g}]，t({p['df']})={p['t']:.8g}，p={p['p']:.8g}。",
                      f"- 配对 dz={r['effect_size']['estimate']:.8g}，分母为配对差 SD。",
                      f"- 解释：{r['interpretation']}"]
        elif r["kind"] == "multi":
            p = r["primary_test"]
            lines += [f"- 设计：{len(r['groups'])} 个独立组；n={r['n']}。",
                      f"- Welch ANOVA：F({p['df1']:.6g}, {p['df2']:.6g})={p['F']:.8g}，p={p['p']:.8g}。",
                      f"- eta²={r['effect_size']['eta_squared_classic_decomposition']:.8g}，omega²={r['effect_size']['omega_squared_classic_decomposition']:.8g}（普通平方和分解口径）。",
                      "- 两两 Welch 比较使用 Holm 校正 p；家族-wise 区间使用保守 Bonferroni 水平，详见 JSON/CSV。",
                      f"- 解释：{r['interpretation']}"]
        elif r["kind"] == "categorical":
            p = r["primary_test"]
            p_display = "未报告（渐近条件不满足）" if p.get("p") is None else f"{p['p']:.8g}"
            lines += [f"- 完整 n={r['n_valid']}；列联表 {len(r['row_levels'])}×{len(r['column_levels'])}；最小期望频数={r['primary_test'].get('minimum_expected', '见 JSON')}。",
                      f"- 主检验：{p['test']}，p={p_display}；Cramér V={r['effect_size']['estimate']:.8g}。",
                      f"- 解释：{r['interpretation']}"]
            if r.get("fisher_exact"):
                f = r["fisher_exact"]
                lines.append(f"- Fisher 条件 OR MLE={f.get('odds_ratio_conditional')}，精确条件 CI={f.get('odds_ratio_ci')}（{f.get('ci_method')}；状态 {f.get('status')}）。样本 OR 另列为 {f.get('odds_ratio_sample')}，不与条件 MLE 混用。")
        elif r["kind"] == "descriptive":
            lines.append("- 描述统计（n、缺失、均值、样本 SD、中位数、Q1/Q3、范围和单位）见 `descriptive.csv` 与 JSON。")
        lines += ["", f"图表：`{r.get('chart', '未生成')}`。", ""]
    lines += ["## 假设、不确定性与异常", ""]
    if not issues:
        lines.append("- 未记录额外异常；这不证明所有模型假设成立。")
    for issue in issues:
        lines.append(f"- **{issue.get('severity', 'warning')}** `{issue.get('analysis_id', 'global')}`：{issue.get('message', issue)}")
    lines += ["", "## 复算", "", "- `analysis_spec.resolved.json`：实际分析口径。", "- `cleaned_*.csv`、`audit.csv`、`descriptive.csv`、`inference.csv`、`effects.csv`：中间证据。",
              "- `analysis_results.json`：完整检验、假设、效应量和区间。", "- `queries.sql`：实际 SQLite 查询（若有）。", "- `source_manifest.json`、`snapshots/`：来源定位与输入快照。", "- `environment.json`：Python/numpy/pandas/scipy/matplotlib 版本；本流程无随机计算，随机种子为 null。", "- 复跑命令见 `reproduction.md`；所有路径均相对材料目录或显式传入。", ""]
    return "\n".join(lines)


def case_identifier(case):
    for key in ("case_id", "id"):
        if case.get(key) is not None:
            return case[key]
    if isinstance(case.get("case"), dict):
        return case["case"].get("case_id") or case["case"].get("id")
    return None


CONTRACT_ALIASES = {
    "case_id": "case_id", "caseid": "case_id",
    "status": "status", "run_status": "status", "overall_status": "status",
    "analysis_status": "status", "quality_status": "status",
    "analysis_results": "analysis_results", "analysis_result": "analysis_results",
    "results": "analysis_results", "analyses": "analysis_results",
    "main_analysis": "analysis_results", "primary_analysis": "analysis_results",
    "main_results": "analysis_results", "primary_results": "analysis_results",
    "conclusion": "primary_conclusion", "conclusions": "primary_conclusion",
    "primary_conclusion": "primary_conclusion", "main_conclusion": "primary_conclusion",
    "statistical_conclusion": "primary_conclusion",
    "sources": "sources", "source_manifest": "sources",
    "uncertainty": "uncertainty", "uncertainties": "uncertainty", "limitations": "uncertainty",
    "change_records": "change_records", "change_record": "change_records", "changes": "change_records",
    "issues": "issues", "quality_issues": "issues",
    "summary": "summary", "environment": "environment", "artifacts": "artifacts",
    "quality": "quality",
}


def normalized_contract_key(key):
    return re.sub(r"[\s-]+", "_", str(key).strip().lower())


def empty_placeholder(value):
    return value is None or value == "" or value == [] or value == {}


def make_primary_conclusion(status, results, issues, failure_message=None):
    if status == "failed":
        return f"总体状态 failed：{failure_message or '输入或运行失败'}；未获得可宣称成功的主分析，空结果不得解释为无效应。"
    ok = sum(r.get("status") == "ok" for r in results)
    blocked = sum(r.get("status") == "blocked" for r in results)
    partial = sum(r.get("status") == "partial" for r in results)
    text = f"总体状态 {status}：请求 {len(results)} 项分析，ok={ok}，partial={partial}，blocked={blocked}。"
    interpretations = [f"{r.get('id')}：{r.get('interpretation')}" for r in results if r.get("interpretation")]
    blocked_notes = [f"{r.get('id')}：{r.get('block_reason')}" for r in results if r.get("block_reason")]
    warnings = [str(i.get("message")) for i in issues if i.get("severity") in {"warning", "error", "fatal"}]
    if interpretations:
        text += " 主结论：" + "；".join(interpretations)
    if blocked_notes:
        text += " 阻断：" + "；".join(blocked_notes)
    if warnings:
        text += " 限制：" + "；".join(warnings)
    return text


def fill_output_contract(contract, context):
    """Recursively populate contracts without discarding fixed object-array members.

    A non-empty object array is a fixed-length template.  Actual list items are
    merged by index into those objects; unknown constants stay in place and
    missing unknown placeholders retain their original value and exact path.
    Empty arrays remain variable-length placeholders.  Structural violations
    are returned for the caller to turn into an honest failed result.
    """
    unmapped = []
    structural_errors = []

    def structure_error(path, message):
        structural_errors.append({"path": path, "type": "output_contract_structure", "message": message})

    def merge_arrays(original, actual, path, allow_empty_failed=False):
        if not original:
            return copy.deepcopy(actual)
        # Non-empty scalar arrays are constants when they occur inside an
        # actual result object.  Recognized scalar arrays are replaced directly
        # by their canonical context value below, as in earlier versions.
        if not any(isinstance(item, dict) for item in original):
            return fill(original, path)
        if len(original) != len(actual) and not allow_empty_failed:
            structure_error(path, f"object-array length mismatch: expected {len(original)}, actual {len(actual)}")
        answer = []
        for index in range(max(len(original), len(actual))):
            item_path = f"{path}[{index}]"
            if index >= len(original):
                answer.append(copy.deepcopy(actual[index]))
                continue
            old = original[index]
            if index >= len(actual):
                answer.append(fill(old, item_path))
                continue
            new = actual[index]
            if not isinstance(old, dict) or not isinstance(new, dict):
                structure_error(
                    item_path,
                    f"object-array element type mismatch: expected object/object, "
                    f"actual {type(old).__name__}/{type(new).__name__}",
                )
                answer.append(fill(old, item_path))
            else:
                answer.append(fill(old, item_path, overlay=new))
        return answer

    def merge_unknown_present(original, actual, path):
        if empty_placeholder(original):
            if empty_placeholder(actual):
                unmapped.append(path)
            return copy.deepcopy(actual)
        if isinstance(original, dict):
            if not isinstance(actual, dict):
                structure_error(path, f"expected object, actual {type(actual).__name__}")
                return fill(original, path)
            return fill(original, path, overlay=actual)
        if isinstance(original, list):
            if not isinstance(actual, list):
                structure_error(path, f"expected array, actual {type(actual).__name__}")
                return fill(original, path)
            return merge_arrays(original, actual, path)
        # A non-empty unknown scalar is a contract constant, not a slot to be
        # silently overwritten by a same-named computed field.
        return copy.deepcopy(original)

    def merge_recognized_present(field, original, actual, path):
        if empty_placeholder(original):
            return copy.deepcopy(actual)
        if isinstance(original, dict):
            if not isinstance(actual, dict):
                structure_error(path, f"recognized field {field} expects object, actual {type(actual).__name__}")
                return fill(original, path)
            return fill(original, path, overlay=actual)
        if isinstance(original, list):
            if not isinstance(actual, list):
                structure_error(path, f"recognized field {field} expects array, actual {type(actual).__name__}")
                return fill(original, path)
            if any(isinstance(item, dict) for item in original):
                return merge_arrays(original, actual, path)
            return copy.deepcopy(actual)
        # Recognized scalar placeholders/values represent computed delivery
        # fields, so their actual canonical values take precedence.
        return copy.deepcopy(actual)

    def merge_recognized_array(field, original, actual, path):
        if not isinstance(actual, list):
            structure_error(path, f"recognized object-array field {field} expects array, actual {type(actual).__name__}")
            return fill(original, path)
        # A fatal run has no computed list to match.  Preserve every fixed
        # template without inventing elements or adding a spurious mismatch;
        # any original success-path mismatch is carried by OutputContractError.
        allow_empty_failed = context["status"] == "failed" and not actual
        return merge_arrays(original, actual, path, allow_empty_failed=allow_empty_failed)

    def fill(node, path="", overlay=None):
        if isinstance(node, list):
            items = []
            for index, item in enumerate(node):
                item_path = f"{path}[{index}]"
                if isinstance(item, dict):
                    items.append(fill(item, item_path))
                elif empty_placeholder(item):
                    unmapped.append(item_path)
                    items.append(copy.deepcopy(item))
                elif isinstance(item, list):
                    items.append(fill(item, item_path))
                else:
                    items.append(copy.deepcopy(item))
            return items
        if not isinstance(node, dict):
            return copy.deepcopy(node)
        actual_overlay = overlay if isinstance(overlay, dict) else {}
        answer = {}
        for key, original in node.items():
            normalized = normalized_contract_key(key)
            field = CONTRACT_ALIASES.get(normalized)
            child_path = f"{path}.{key}" if path else str(key)
            if key in actual_overlay:
                actual = actual_overlay[key]
                if field:
                    answer[key] = merge_recognized_present(field, original, actual, child_path)
                else:
                    answer[key] = merge_unknown_present(original, actual, child_path)
            elif field == "quality":
                if isinstance(original, dict) and original:
                    answer[key] = fill(original, child_path)
                    answer[key].setdefault("status", context["status"])
                else:
                    answer[key] = {"status": context["status"], "issues": copy.deepcopy(context["issues"]),
                                   "sources": copy.deepcopy(context["sources"]),
                                   "uncertainty": copy.deepcopy(context["uncertainty"]),
                                   "change_records": copy.deepcopy(context["change_records"])}
            elif field:
                value = context[field]
                # A recognized non-empty object array is a fixed template and
                # must never be replaced wholesale by the computed array.
                if isinstance(original, list) and original and any(isinstance(item, dict) for item in original):
                    answer[key] = merge_recognized_array(field, original, value, child_path)
                # Non-empty objects may contain their own nested contract and constants.
                elif isinstance(original, dict) and original:
                    if isinstance(value, dict):
                        answer[key] = fill(original, child_path, overlay=value)
                    else:
                        answer[key] = fill(original, child_path)
                elif field == "analysis_results" and isinstance(original, dict):
                    answer[key] = {"status": context["status"],
                                   "analysis_results": copy.deepcopy(value),
                                   "primary_conclusion": context["primary_conclusion"]}
                else:
                    answer[key] = copy.deepcopy(value)
                    if field == "primary_conclusion" and isinstance(original, list):
                        answer[key] = [answer[key]]
            elif empty_placeholder(original):
                unmapped.append(child_path)
                answer[key] = copy.deepcopy(original)
            elif isinstance(original, (dict, list)):
                answer[key] = fill(original, child_path)
            else:
                answer[key] = copy.deepcopy(original)
        # Computed members absent from the template are additive; no original
        # key is removed.  This retains both fixed metadata and real statistics.
        for key, value in actual_overlay.items():
            if key not in answer:
                answer[key] = copy.deepcopy(value)
        return answer

    return fill(contract), unmapped, structural_errors


def validate_contract_completion(contract, filled, status):
    """Recursively reject empty shells and invalid array shapes/types."""
    def walk(original, actual, path=""):
        if isinstance(original, list):
            if not isinstance(actual, list):
                raise InputError(f"output_contract field {path} changed from array to {type(actual).__name__}")
            if original and any(isinstance(item, dict) for item in original) and len(original) != len(actual):
                if not (status == "failed" and not actual):
                    raise InputError(
                        f"output_contract object array {path} length mismatch: "
                        f"expected {len(original)}, actual {len(actual)}"
                    )
            for index, (old, new) in enumerate(zip(original, actual)):
                item_path = f"{path}[{index}]"
                if isinstance(old, (dict, list)):
                    walk(old, new, item_path)
            return
        if not isinstance(original, dict):
            return
        if not isinstance(actual, dict):
            raise InputError(f"output_contract field {path or '<root>'} changed from object to {type(actual).__name__}")
        for key, old in original.items():
            new = actual.get(key)
            field = CONTRACT_ALIASES.get(normalized_contract_key(key))
            child_path = f"{path}.{key}" if path else str(key)
            if field in {"case_id", "status", "primary_conclusion"} and empty_placeholder(new):
                raise InputError(f"output_contract field {child_path} remains empty after recursive mapping")
            if field == "analysis_results" and status != "failed" and empty_placeholder(new):
                raise InputError(f"output_contract field {child_path} has no main analysis despite status={status}")
            if field == "quality" and isinstance(new, dict) and empty_placeholder(new.get("status")):
                raise InputError(f"output_contract field {child_path}.status remains empty")
            if isinstance(old, (dict, list)) and (old or isinstance(old, list)):
                walk(old, new, child_path)
    walk(contract, filled)


def build_base_result(case, status, payload=None, failure_message=None):
    payload = copy.deepcopy(payload or {})
    results = payload.get("analysis_results", [])
    issues = payload.get("issues", [])
    conclusion = payload.get("primary_conclusion") or make_primary_conclusion(status, results, issues, failure_message)
    context = {
        "case_id": case_identifier(case), "status": status,
        "analysis_results": results, "primary_conclusion": conclusion,
        "sources": payload.get("sources", []), "uncertainty": payload.get("uncertainty", []),
        "change_records": payload.get("change_records", []), "issues": issues,
        "summary": payload.get("summary", {}), "environment": payload.get("environment", {}),
        "artifacts": payload.get("artifacts", {}),
    }
    contract = case.get("output_contract", {})
    if contract is None:
        contract = {}
    if isinstance(contract, dict):
        base, unmapped, structural_errors = fill_output_contract(contract, context)
    else:
        # Preserve a non-object contract losslessly while satisfying result metadata.
        base, unmapped, structural_errors = {"original_output_contract": copy.deepcopy(contract)}, [], []
    # Canonical fields are additive defaults.  In particular, do not undo the
    # recursive object-array merge just performed for a recognized contract key.
    for key, value in context.items():
        base.setdefault(key, copy.deepcopy(value))
    if unmapped:
        base["unmapped_output_contract_fields"] = unmapped
    if structural_errors:
        base["output_contract_errors"] = structural_errors
    return base


def write_failure(output, case, message, trace=None, error=None):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    issue = {"severity": "fatal", "type": "input_or_runtime_failure", "message": message}
    if isinstance(error, DuplicateKeyConflict):
        issue["type"] = "duplicate_key_conflict"
        issue["dataset"] = error.dataset
        issue["conflicting_key_groups"] = len(error.conflicts)
        issue["conflicts"] = error.conflicts
        issue["action"] = "no rows removed; key_first analysis refused"
    elif isinstance(error, GroupCoverageError):
        issue["type"] = "group_order_coverage"
        issue.update(error.audit)
        issue["action"] = "analysis refused before group selection; no unlisted group silently excluded"
    elif isinstance(error, OutputContractError):
        issue["type"] = "output_contract_violation"
        issue["unmapped_output_contract_fields"] = error.unmapped
        issue["output_contract_errors"] = error.structural_errors
    payload = {"uncertainty": [message], "issues": [issue], "analysis_results": [],
               "artifacts": {"error_log": "error.log"} if trace else {}}
    manifest_path = output / "source_manifest.json"
    if manifest_path.is_file():
        payload["sources"] = json.loads(manifest_path.read_text(encoding="utf-8"))
    else:
        snapshot_dir = output / "snapshots"
        if snapshot_dir.is_dir():
            payload["sources"] = [{"path": p.relative_to(output).as_posix(), "sha256": sha256(p), "status": "input snapshot preserved"}
                                  for p in sorted(snapshot_dir.rglob("*")) if p.is_file()]
    changes_path = output / "change_records.json"
    if changes_path.is_file():
        payload["change_records"] = json.loads(changes_path.read_text(encoding="utf-8"))
    if isinstance(error, GroupCoverageError):
        coverage_record = {
            "stage": "group_coverage", "analysis_id": error.analysis_id,
            "rows_removed": 0, "action": "fatal refusal before group selection",
            **error.audit,
        }
        payload.setdefault("change_records", []).append(coverage_record)
        dump_json(changes_path, payload["change_records"])
    result = build_base_result(case, "failed", payload, failure_message=message)
    if isinstance(error, OutputContractError):
        # Failed rebuilding has no actual analysis list; retain the original
        # success-path mismatch instead of erasing or reinventing that evidence.
        if error.unmapped:
            result["unmapped_output_contract_fields"] = error.unmapped
        if error.structural_errors:
            result["output_contract_errors"] = error.structural_errors
    dump_json(output / "result.json", result)
    if trace:
        (output / "error.log").write_text(trace, encoding="utf-8")


def run(args):
    output, work = Path(args.output), Path(args.work)
    output.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    case_path, task_path, spec_path = Path(args.case), Path(args.task), Path(args.spec)
    if not case_path.is_file() or not task_path.is_file() or not spec_path.is_file():
        raise InputError("case、task 或 spec 文件不存在")
    case = json.loads(case_path.read_text(encoding="utf-8"))
    if case_identifier(case) is None:
        raise InputError("case 缺少 case_id/id；不得伪造输入标识")
    task_text = task_path.read_text(encoding="utf-8")  # Required task context; do not infer content from filenames.
    if not task_text.strip():
        raise InputError("task.md 为空")
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    material_root = Path(args.material_dir).resolve()
    if not material_root.is_dir():
        raise InputError("material-dir 不存在或不是目录")
    # Store portable paths in the resolved specification, even if the caller supplied absolute paths.
    for source in spec.get("datasets", {}).values():
        source["path"] = resolve_material(material_root, source.get("path", "")).relative_to(material_root).as_posix()
    snapshot_dir = output / "snapshots"
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(case_path, snapshot_dir / "case.json")
    shutil.copy2(task_path, snapshot_dir / "task.md")
    dump_json(output / "analysis_spec.resolved.json", spec)
    frames, sources, queries, changes = load_datasets(spec, args.material_dir, snapshot_dir)
    dump_json(output / "source_manifest.json", sources)
    dump_json(output / "change_records.json", changes)
    alpha, confidence = validate_spec(spec, frames)
    # Coverage is a fatal design invariant, not a per-analysis filter.  Preflight
    # every independent/multi analysis before high-missing blocking or group selection.
    for analysis in spec["analyses"]:
        if analysis["kind"] in {"independent", "multi"}:
            audit_group_coverage(frames[analysis["dataset"]], analysis)
    missing_issues, missing_threshold = high_missing_issues(frames, spec)
    issues = list(missing_issues)
    changes.append({"stage": "analysis", "rule": "analysis-wise numeric complete cases; no missing value is recoded as zero",
                    "high_missing_block_threshold": missing_threshold})
    dump_json(output / "source_manifest.json", sources)
    (output / "queries.sql").write_text("\n".join(queries) if queries else "-- No SQLite query in this specification.\n", encoding="utf-8")
    dump_json(output / "change_records.json", changes)
    for name, df in frames.items():
        df.to_csv(output / f"cleaned_{safe_name(name)}.csv", index=False, float_format="%.17g")
    audit = audit_tables(frames, spec.get("variables", {}))
    pd.DataFrame(audit).to_csv(output / "audit.csv", index=False, float_format="%.17g")
    dispatch = {"independent": independent_analysis, "paired": paired_analysis, "multi": multi_analysis,
                "categorical": categorical_analysis, "descriptive": descriptive_analysis}
    results = []
    for analysis in spec["analyses"]:
        aid = analysis["id"]
        blocking_missing = [i for i in missing_issues if i.get("analysis_id") == aid and i["severity"] == "error"]
        if blocking_missing and analysis["kind"] != "descriptive":
            result = {"id": aid, "kind": analysis["kind"], "status": "blocked",
                      "block_reason": "；".join(i["message"] for i in blocking_missing),
                      "descriptive_statistics": fallback_descriptives(frames[analysis["dataset"]], analysis, spec.get("variables", {}))}
        else:
            try:
                result = dispatch[analysis["kind"]](frames[analysis["dataset"]], analysis, spec.get("variables", {}), alpha, confidence)
                if blocking_missing:
                    result["status"] = "partial"
                    result["interpretation"] += " 高缺失下仅描述可用观测，不执行推断，完整案例代表性需谨慎。"
            except AnalysisBlocked as exc:
                result = {"id": aid, "kind": analysis["kind"], "status": "blocked", "block_reason": str(exc),
                          "descriptive_statistics": fallback_descriptives(frames[analysis["dataset"]], analysis, spec.get("variables", {}))}
                issues.append({"severity": "warning", "analysis_id": aid, "type": "analysis_blocked", "message": str(exc)})
            except Exception as exc:
                raise InputError(f"Analysis {aid} failed unexpectedly: {exc}") from exc
        result["id"] = aid
        for analysis_issue in result.pop("analysis_issues", []):
            issues.append({"analysis_id": aid, **analysis_issue})
        quality_notes = [{"variable": c.get("variable"), "flagged": c.get("flagged"), "action": c.get("action"),
                          "message": f"{c.get('variable')} 有 {c.get('flagged')} 个 IQR 越界值；{c.get('action')}，须结合原始记录判断"}
                         for c in changes if c.get("dataset") == analysis["dataset"] and c.get("stage") == "outlier_audit" and c.get("flagged", 0) > 0]
        if quality_notes:
            result["data_quality_notes"] = quality_notes
            issues.extend({"severity": "info", "analysis_id": aid, "type": "outlier_flag", "message": note["message"]} for note in quality_notes)
        if "data" in result:
            result["data_for_chart_only"] = True
        chart, chart_error = save_chart(result, output)
        if chart_error:
            issues.append({"severity": "warning", "analysis_id": aid, "type": "chart_failed", "message": chart_error})
        result["chart"] = chart
        result.pop("data", None)
        results.append(result)
    # Charting needs raw vectors internally; the persisted analysis object is rebuilt without them.
    # To avoid rerunning statistics, charts were made above and only compact results are retained.
    descriptive_rows, inference_rows, effect_rows = flatten_results(results)
    # Independent/multi descriptions were available before data removal; recompute compactly from frames.
    for result in results:
        if result["kind"] in {"independent", "multi"} and result.get("status") != "blocked" and not any(r["analysis_id"] == result["id"] for r in descriptive_rows):
            analysis = next(a for a in spec["analyses"] if a["id"] == result["id"])
            df = frames[analysis["dataset"]]
            for level in result["groups"]:
                vals = pd.to_numeric(df.loc[df[analysis["group"]].astype(str) == level, analysis["value"]], errors="coerce")
                descriptive_rows.append({"analysis_id": result["id"], "variable": analysis["value"],
                                         **describe_series(vals, result["unit"], level)})
    pd.DataFrame(descriptive_rows).to_csv(output / "descriptive.csv", index=False, float_format="%.17g")
    pd.DataFrame(inference_rows).to_csv(output / "inference.csv", index=False, float_format="%.17g")
    pd.DataFrame(effect_rows).to_csv(output / "effects.csv", index=False, float_format="%.17g")
    public_results = [{k: v for k, v in r.items() if k != "data_for_chart_only"} for r in results]
    dump_json(output / "analysis_results.json", public_results)
    try:
        import matplotlib
        matplotlib_version = matplotlib.__version__
    except Exception:
        matplotlib_version = None
    environment = {"python": sys.version, "platform": platform.platform(), "numpy": np.__version__,
                   "pandas": pd.__version__, "scipy": scipy.__version__, "matplotlib": matplotlib_version,
                   "random_computation_used": False, "random_seed": None,
                   "numeric_policy": "IEEE double; CSV float_format %.17g; two-sided tests unless explicitly stated"}
    dump_json(output / "environment.json", environment)
    uncertainties = [i["message"] for i in issues]
    uncertainties += ["p 值不证明有效、因果或等效；CI 是总体参数区间而非个体范围。",
                      "Hedges g 和配对 dz 的 CI 为大样本近似；非参数敏感性分析估计目标与均值检验不同。"]
    status = "partial" if any(i.get("severity") in {"warning", "error", "fatal"} for i in issues) or any(r["status"] != "ok" for r in results) else "success"
    result_json = build_base_result(case, status, {
        "sources": sources, "uncertainty": uncertainties, "change_records": changes,
        "analysis_results": public_results,
        "summary": {"analyses_requested": len(results),
                    "analyses_ok": sum(r["status"] == "ok" for r in results),
                    "analyses_partial": sum(r["status"] == "partial" for r in results),
                    "analyses_blocked": sum(r["status"] == "blocked" for r in results),
                    "alpha": alpha, "confidence_level": confidence},
        "issues": issues, "environment": environment,
        "artifacts": {"report": "report.md", "analysis_results": "analysis_results.json",
                      "descriptive": "descriptive.csv", "inference": "inference.csv", "effects": "effects.csv",
                      "audit": "audit.csv", "queries": "queries.sql", "source_manifest": "source_manifest.json",
                      "resolved_spec": "analysis_spec.resolved.json", "environment": "environment.json",
                      "reproduction": "reproduction.md"},
    })
    contract = case.get("output_contract", {})
    if isinstance(contract, dict):
        if result_json.get("unmapped_output_contract_fields"):
            raise OutputContractError(
                "Unmapped empty output_contract placeholder(s): "
                + ", ".join(result_json["unmapped_output_contract_fields"])
                + "; refusing to report apparent completion",
                unmapped=result_json["unmapped_output_contract_fields"],
                structural_errors=result_json.get("output_contract_errors", []),
            )
        if result_json.get("output_contract_errors"):
            raise OutputContractError(
                "Invalid output_contract object-array structure: "
                + "; ".join(f"{item['path']}: {item['message']}" for item in result_json["output_contract_errors"])
                + "; refusing to report apparent completion",
                unmapped=result_json.get("unmapped_output_contract_fields", []),
                structural_errors=result_json["output_contract_errors"],
            )
        validate_contract_completion(contract, result_json, status)
    dump_json(output / "result.json", result_json)
    report = make_report(case_identifier(case), public_results, sources, issues, changes, environment, alpha, confidence)
    (output / "report.md").write_text(report, encoding="utf-8")
    reproduction = f"""# 复算清单

1. 保留 `snapshots/` 中输入快照，并核对 `source_manifest.json` 的 SHA256。
2. 按 `environment.json` 准备 Python 与 numpy/pandas/scipy；图表另需 matplotlib。无 statsmodels 依赖。
3. 将 `analysis_spec.resolved.json` 复制到工作目录；其中数据路径相对材料根目录。
4. 调用 Skill 内脚本（示例路径，按实际安装位置调整）：

```bash
python /skills/weekly-skill/scripts/analyze.py \\
  --case snapshots/case.json --task snapshots/task.md \\
  --material-dir snapshots --spec analysis_spec.resolved.json \\
  --work /app/work --output /app/output-recheck
```

5. 比较 `analysis_results.json` 与 CSV 中间表。原始数值用 17 位有效数字输出；无随机抽样，seed=null。
6. 本清单是复算说明，不包含任何正式案例答案。
"""
    (output / "reproduction.md").write_text(reproduction, encoding="utf-8")
    return 0


def main():
    parser = argparse.ArgumentParser(description="Auditable statistics from explicit CSV/SQLite inputs")
    parser.add_argument("--case", required=True, help="Actual case.json, including output_contract")
    parser.add_argument("--task", required=True, help="Actual task.md")
    parser.add_argument("--material-dir", required=True, help="Root containing declared input materials")
    parser.add_argument("--spec", required=True, help="Explicit analysis specification JSON")
    parser.add_argument("--work", required=True, help="Writable work directory")
    parser.add_argument("--output", required=True, help="Output directory for result.json and artifacts")
    args = parser.parse_args()
    case = {}
    try:
        if Path(args.case).is_file():
            case = json.loads(Path(args.case).read_text(encoding="utf-8"))
        code = run(args)
        print(f"Analysis completed with exit code 0; output={args.output}")
        return code
    except Exception as exc:
        message = str(exc)
        trace = traceback.format_exc()
        try:
            write_failure(args.output, case, message, trace, error=exc)
        except Exception as nested:
            print(f"FATAL: {message}; could not write result.json: {nested}", file=sys.stderr)
            return 2
        print(f"ERROR: {message}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
