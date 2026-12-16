#!/usr/bin/env python3
"""Stage 3: descriptive and design-matched inferential statistics."""
from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd
from scipy import stats as sps

from common import PipelineError, require_columns, stable_quantile as _stable_quantile, stable_seed, write_json
from stages_import_clean import log

GROUP_NAMES = re.compile(r"^(class|target|species|group|cultivar|wine|label|category)$", re.I)


def _num(value: Any) -> float:
    return float(value)


def _scale(values: np.ndarray) -> float:
    return float(np.max(np.abs(values))) if len(values) else 0.0


def _stable_center(values: np.ndarray) -> float:
    try:
        center = math.fsum(values.tolist()) / len(values)
        if math.isfinite(center):
            return float(center)
    except OverflowError:
        pass
    scale = _scale(values)
    if scale == 0:
        return 0.0
    return float(scale * (math.fsum((values / scale).tolist()) / len(values)))


def _centered(values: np.ndarray) -> tuple[float, np.ndarray, float]:
    """Center without discarding small increments around a large offset.

    Returns center, possibly normalized deviations, and their restoration scale.
    Direct subtraction preserves 1e16+2*k exactly; normalized fallback handles
    opposite-sign extremes whose raw deviations are not representable.
    """
    center = _stable_center(values)
    with np.errstate(over="ignore", invalid="ignore"):
        deviations = values - center
    if np.isfinite(deviations).all():
        return center, deviations, 1.0
    scale = _scale(values)
    return center, values / scale - center / scale, scale


def _stable_mean(values: np.ndarray) -> float:
    """Mean without overflowing the sum of same-sign finite float64 values."""
    values = np.asarray(values, dtype=float)
    if not len(values):
        return float("nan")
    return _stable_center(values)


def _stable_sd(values: np.ndarray, ddof: int = 1) -> float:
    """Sample SD from scaled deviations, not from a raw sum of squares."""
    values = np.asarray(values, dtype=float)
    if len(values) <= ddof:
        return float("nan")
    _, deviations, restoration = _centered(values)
    deviation_scale = _scale(deviations)
    if deviation_scale == 0:
        return 0.0
    normalized = deviations / deviation_scale
    sd_normalized = deviation_scale * math.sqrt(
        math.fsum(float(value) ** 2 for value in normalized) / (len(values) - ddof))
    return float(restoration * sd_normalized)


def _standardize(values: np.ndarray) -> tuple[np.ndarray, float, float]:
    """Return z values, original center and SD using a stable deviation scale."""
    values = np.asarray(values, dtype=float)
    center, deviations, restoration = _centered(values)
    deviation_scale = _scale(deviations)
    if deviation_scale == 0:
        return np.zeros_like(values), center, 0.0
    normalized = deviations / deviation_scale
    sd_denominator = deviation_scale * math.sqrt(
        math.fsum(float(value) ** 2 for value in normalized) / (len(values) - 1))
    if sd_denominator == 0:
        return np.zeros_like(values), center, 0.0
    return deviations / sd_denominator, center, float(restoration * sd_denominator)


def _ci_mean(values: np.ndarray, alpha: float) -> tuple[float | None, float | None, float | None]:
    n = len(values)
    if n == 0:
        return None, None, None
    if n == 1:
        return float(values[0]), None, None
    mean = _stable_mean(values)
    se = _stable_sd(values) / math.sqrt(n)
    critical = float(sps.t.ppf(1 - alpha / 2, n - 1))
    return se, mean - critical * se, mean + critical * se


def _require_finite_numeric(frame: pd.DataFrame, numeric: list[str]) -> None:
    """Defense in depth: never pass NaN/±Infinity into statistical routines."""
    cells = []
    for column in numeric:
        values = pd.to_numeric(frame[column], errors="coerce")
        numeric_values = values.to_numpy(dtype=float, na_value=np.nan)
        mask = values.notna() & ~np.isfinite(numeric_values)
        for idx in frame.index[mask]:
            cells.append({"source_row": int(frame.at[idx, "__source_row"]), "column": column,
                          "value": values.at[idx], "source_locator": str(frame.at[idx, "__source_locator"])})
    if cells:
        raise PipelineError("NON_FINITE", "Non-finite values reached the statistics boundary",
                            stage="statistics", details={"cells": cells,
                            "action": "rejected before descriptive or inferential statistics"})


def describe(frame: pd.DataFrame, numeric: list[str], alpha: float) -> tuple[list[dict[str, Any]], pd.DataFrame]:
    records: list[dict[str, Any]] = []
    for column in numeric:
        values = pd.to_numeric(frame[column], errors="coerce").dropna().to_numpy(dtype=float)
        n = len(values)
        se, ci_low, ci_high = _ci_mean(values, alpha)
        record = {"field": column, "rows": len(frame), "n": n,
                  "missing": int(frame[column].isna().sum()), "mean": _stable_mean(values) if n else None,
                  "sd": _stable_sd(values) if n > 1 else None,
                  "se": se, "mean_ci_low": ci_low, "mean_ci_high": ci_high,
                  "min": np.min(values) if n else None, "q1": _stable_quantile(values, .25) if n else None,
                  "median": _stable_quantile(values, .50) if n else None,
                  "q3": _stable_quantile(values, .75) if n else None,
                  "max": np.max(values) if n else None,
                  "zero_count": int(np.sum(values == 0)) if n else 0}
        records.append(record)
    table = pd.DataFrame(records)
    return records, table


def _hedges_g(a: np.ndarray, b: np.ndarray, alpha: float) -> tuple[float | None, float | None, float | None]:
    n1, n2 = len(a), len(b)
    if n1 < 2 or n2 < 2:
        return None, None, None
    scale = max(_scale(a), _scale(b))
    if scale == 0:
        return None, None, None
    a_scaled, b_scaled = a / scale, b / scale
    v1, v2 = _stable_sd(a_scaled) ** 2, _stable_sd(b_scaled) ** 2
    pooled_var = ((n1 - 1) * v1 + (n2 - 1) * v2) / (n1 + n2 - 2)
    if pooled_var <= 0:
        return None, None, None
    d = (_stable_mean(a_scaled) - _stable_mean(b_scaled)) / math.sqrt(pooled_var)
    correction = 1 - 3 / (4 * (n1 + n2 - 2) - 1)
    g = correction * d
    se = math.sqrt((n1 + n2) / (n1 * n2) + g * g / (2 * (n1 + n2 - 2)))
    critical = float(sps.norm.ppf(1 - alpha / 2))
    return float(g), float(g - critical * se), float(g + critical * se)


def _welch(a: np.ndarray, b: np.ndarray, alpha: float) -> dict[str, Any]:
    if len(a) < 2 or len(b) < 2:
        raise PipelineError("INSUFFICIENT_SAMPLE", "Welch test needs at least two observations per group", stage="statistics")
    scale = max(_scale(a), _scale(b))
    if scale == 0:
        raise PipelineError("ZERO_VARIANCE", "Welch standard error is zero", stage="statistics")
    a_scaled, b_scaled = a / scale, b / scale
    test = sps.ttest_ind(a_scaled, b_scaled, equal_var=False, nan_policy="omit")
    v1, v2 = _stable_sd(a_scaled) ** 2, _stable_sd(b_scaled) ** 2
    se2_scaled = v1 / len(a) + v2 / len(b)
    if se2_scaled <= 0:
        raise PipelineError("ZERO_VARIANCE", "Welch standard error is zero", stage="statistics")
    df = se2_scaled ** 2 / ((v1 / len(a)) ** 2 / (len(a) - 1) + (v2 / len(b)) ** 2 / (len(b) - 1))
    difference = float(scale * (_stable_mean(a_scaled) - _stable_mean(b_scaled)))
    critical = float(sps.t.ppf(1 - alpha / 2, df))
    se = scale * math.sqrt(se2_scaled)
    g, g_low, g_high = _hedges_g(a, b, alpha)
    confidence = 100 * (1 - alpha)
    return {"test": "Welch independent-samples t-test", "statistic": float(test.statistic),
            "df": float(df), "p_value": float(test.pvalue),
            "mean_difference": difference, "difference_ci_low": difference - critical * se,
            "difference_ci_high": difference + critical * se,
            "effect_size": {"name": "Hedges g", "value": g, "ci_low": g_low, "ci_high": g_high,
                            "ci_method": f"approximate normal {confidence:g}% CI"}}


def _rank_biserial(a: np.ndarray, b: np.ndarray) -> float:
    u = sps.mannwhitneyu(a, b, alternative="two-sided", method="auto").statistic
    return float(2 * u / (len(a) * len(b)) - 1)


def _eta_squared(groups: list[np.ndarray]) -> float:
    all_values = np.concatenate(groups)
    total = np.sum((all_values - np.mean(all_values)) ** 2)
    if total <= 0:
        return float("nan")
    between = sum(len(g) * (np.mean(g) - np.mean(all_values)) ** 2 for g in groups)
    return float(between / total)


def _epsilon_squared(groups: list[np.ndarray]) -> float:
    n = sum(map(len, groups))
    k = len(groups)
    h = sps.kruskal(*groups).statistic
    return float((h - k + 1) / (n - k)) if n > k else float("nan")


def _bootstrap_effect(groups: list[np.ndarray], metric: Callable[[list[np.ndarray]], float],
                      seed: int, resamples: int, alpha: float) -> tuple[float | None, float | None, int]:
    rng = np.random.default_rng(seed)
    estimates: list[float] = []
    for _ in range(resamples):
        sampled = [rng.choice(group, size=len(group), replace=True) for group in groups]
        try:
            estimate = float(metric(sampled))
            if math.isfinite(estimate):
                estimates.append(estimate)
        except Exception:
            continue
    if len(estimates) < max(20, resamples // 4):
        return None, None, len(estimates)
    return (_stable_quantile(estimates, alpha / 2), _stable_quantile(estimates, 1 - alpha / 2),
            len(estimates))


def _holm(p_values: list[float]) -> list[float]:
    m = len(p_values)
    order = sorted(range(m), key=lambda i: p_values[i])
    adjusted = [0.0] * m
    running = 0.0
    for rank, index in enumerate(order):
        value = (m - rank) * p_values[index]
        running = max(running, value)
        adjusted[index] = min(1.0, running)
    return adjusted


def _assumptions(groups: list[np.ndarray], labels: list[str]) -> dict[str, Any]:
    normality = []
    for label, values in zip(labels, groups):
        if 3 <= len(values) <= 5000 and np.ptp(values) > 0:
            test = sps.shapiro(values)
            normality.append({"group": label, "test": "Shapiro-Wilk", "statistic": float(test.statistic),
                              "p_value": float(test.pvalue)})
        else:
            normality.append({"group": label, "test": "Shapiro-Wilk", "status": "not_applicable",
                              "reason": "n outside [3,5000] or zero variance"})
    if all(len(g) >= 2 for g in groups) and any(np.var(g, ddof=1) > 0 for g in groups):
        levene = sps.levene(*groups, center="median")
        variance = {"test": "Levene (median)", "statistic": float(levene.statistic), "p_value": float(levene.pvalue)}
    else:
        variance = {"test": "Levene (median)", "status": "not_applicable"}
    return {"normality": normality, "variance": variance,
            "independence": "Not established by these tests; confirm sampling/design and lack of repeated measures."}


def _welch_anova(groups: list[np.ndarray], labels: list[str]) -> dict[str, float]:
    """Welch ANOVA with explicit estimability checks before forming weights."""
    variances = np.array([np.var(g, ddof=1) if len(g) >= 2 else float("nan") for g in groups])
    if any(len(g) < 2 for g in groups):
        raise PipelineError(
            "NOT_ESTIMABLE", "Welch ANOVA requires at least two observations per group",
            stage="statistics",
            details={"group_n": {label: len(g) for label, g in zip(labels, groups)}})
    invalid = [label for label, variance in zip(labels, variances)
               if not math.isfinite(float(variance)) or variance <= 0]
    if invalid:
        raise PipelineError(
            "ZERO_VARIANCE", "Welch ANOVA is not estimable with zero/non-finite within-group variance",
            stage="statistics",
            details={"affected_groups": invalid,
                     "group_variances_ddof1": {label: float(variance)
                                               for label, variance in zip(labels, variances)},
                     "available_results": "group descriptive statistics and figure payload are retained"})
    weights = np.array([len(g) / variance for g, variance in zip(groups, variances)])
    means = np.array([np.mean(g) for g in groups])
    k = len(groups)
    weighted_mean = np.sum(weights * means) / np.sum(weights)
    correction_terms = np.array([(1 - w / np.sum(weights)) ** 2 / (len(g) - 1)
                                 for w, g in zip(weights, groups)])
    correction_sum = float(np.sum(correction_terms))
    denominator = 1 + 2 * (k - 2) / (k ** 2 - 1) * correction_sum
    if not math.isfinite(correction_sum) or correction_sum <= 0 or not math.isfinite(denominator) or denominator <= 0:
        raise PipelineError("NOT_ESTIMABLE", "Welch ANOVA degrees-of-freedom correction is not estimable",
                            stage="statistics", details={"correction_sum": correction_sum})
    f = float(np.sum(weights * (means - weighted_mean) ** 2) / ((k - 1) * denominator))
    df2 = float((k ** 2 - 1) / (3 * correction_sum))
    p_value = float(sps.f.sf(f, k - 1, df2))
    if not all(math.isfinite(value) for value in (f, df2, p_value)):
        raise PipelineError("NOT_ESTIMABLE", "Welch ANOVA produced a non-finite inferential result",
                            stage="statistics")
    return {"statistic": f, "df1": float(k - 1), "df2": df2, "p_value": p_value}


def group_inference(frame: pd.DataFrame, group: str, outcome: str, alpha: float,
                    resamples: int) -> tuple[dict[str, Any], dict[str, Any]]:
    working = frame[[group, outcome, "__source_row"]].copy()
    working[outcome] = pd.to_numeric(working[outcome], errors="coerce")
    working = working.dropna(subset=[group, outcome])
    if len(working) == 0:
        raise PipelineError("EMPTY_ANALYSIS", f"No complete rows for {outcome} by {group}", stage="statistics")
    labels = [str(v) for v in sorted(working[group].dropna().unique(), key=lambda x: str(x))]
    if len(labels) < 2:
        raise PipelineError("INSUFFICIENT_GROUPS", f"{group} has fewer than two observed groups", stage="statistics")
    groups = [working.loc[working[group].astype(str) == label, outcome].to_numpy(dtype=float) for label in labels]
    if any(len(g) < 1 for g in groups):
        raise PipelineError("INSUFFICIENT_SAMPLE", "Empty group", stage="statistics")
    if np.ptp(np.concatenate(groups)) == 0:
        raise PipelineError("ZERO_VARIANCE", f"{outcome} has zero overall variance", stage="statistics")
    assumptions = _assumptions(groups, labels)
    normal = all(item.get("p_value", 1) >= .01 for item in assumptions["normality"])
    variance_p = assumptions["variance"].get("p_value")
    group_summaries = []
    for label, values in zip(labels, groups):
        se, low, high = _ci_mean(values, alpha)
        group_summaries.append({"group": label, "n": len(values), "mean": _stable_mean(values),
                                "sd": _stable_sd(values) if len(values) > 1 else None,
                                "se": se, "mean_ci_low": low, "mean_ci_high": high})
    seed = stable_seed(group, outcome, "effect-bootstrap")
    primary: dict[str, Any]
    primary_error: dict[str, Any] | None = None
    if len(groups) == 2:
        if not normal:
            test = sps.mannwhitneyu(groups[0], groups[1], alternative="two-sided", method="auto")
            effect = _rank_biserial(groups[0], groups[1])
            low, high, valid = _bootstrap_effect(groups, lambda gs: _rank_biserial(gs[0], gs[1]), seed, resamples, alpha)
            primary = {"test": "Mann-Whitney U (two-sided)", "statistic": float(test.statistic),
                       "p_value": float(test.pvalue), "effect_size": {
                           "name": "rank-biserial correlation (first group minus second)",
                           "value": effect, "ci_low": low, "ci_high": high,
                           "ci_method": f"percentile bootstrap {100 * (1 - alpha):g}% CI, {valid} valid/{resamples} resamples"}}
        else:
            primary = _welch(groups[0], groups[1], alpha)
    else:
        if not normal:
            test = sps.kruskal(*groups)
            effect = _epsilon_squared(groups)
            low, high, valid = _bootstrap_effect(groups, _epsilon_squared, seed, resamples, alpha)
            primary = {"test": "Kruskal-Wallis H", "statistic": float(test.statistic),
                       "df": len(groups) - 1, "p_value": float(test.pvalue),
                       "effect_size": {"name": "epsilon squared", "value": effect, "ci_low": low, "ci_high": high,
                                       "ci_method": f"percentile bootstrap {100 * (1 - alpha):g}% CI, {valid} valid/{resamples} resamples"}}
        elif variance_p is not None and variance_p < alpha:
            effect = _eta_squared(groups)
            low, high, valid = _bootstrap_effect(groups, _eta_squared, seed, resamples, alpha)
            effect_record = {"name": "classical eta squared (descriptive for Welch ANOVA)",
                             "value": effect, "ci_low": low, "ci_high": high,
                             "ci_method": f"percentile bootstrap {100 * (1 - alpha):g}% CI, {valid} valid/{resamples} resamples"}
            try:
                primary = {"test": "Welch one-way ANOVA", "status": "estimated",
                           **_welch_anova(groups, labels), "effect_size": effect_record}
            except PipelineError as exc:
                if exc.code not in {"ZERO_VARIANCE", "NOT_ESTIMABLE", "INSUFFICIENT_SAMPLE"}:
                    raise
                primary_error = exc.as_dict()
                primary = {"test": "Welch one-way ANOVA", "status": "not_estimable",
                           "statistic": None, "df1": len(groups) - 1, "df2": None,
                           "p_value": None, "error": primary_error, "effect_size": effect_record}
        else:
            all_values = np.concatenate(groups)
            grand = np.mean(all_values)
            ssb = sum(len(g) * (np.mean(g) - grand) ** 2 for g in groups)
            ssw = sum(np.sum((g - np.mean(g)) ** 2) for g in groups)
            df1, df2 = len(groups) - 1, len(all_values) - len(groups)
            if df2 <= 0 or ssw <= 0:
                raise PipelineError("ZERO_VARIANCE", "Classical ANOVA residual degrees of freedom/variance is zero",
                                    stage="statistics")
            f = (ssb / df1) / (ssw / df2)
            effect = _eta_squared(groups)
            low, high, valid = _bootstrap_effect(groups, _eta_squared, seed, resamples, alpha)
            primary = {"test": "classical one-way ANOVA", "statistic": float(f), "df1": df1, "df2": df2,
                       "p_value": float(sps.f.sf(f, df1, df2)),
                       "effect_size": {"name": "eta squared", "value": effect, "ci_low": low, "ci_high": high,
                                       "ci_method": f"percentile bootstrap {100 * (1 - alpha):g}% CI, {valid} valid/{resamples} resamples"}}
    pairwise: list[dict[str, Any]] = []
    if len(groups) > 2:
        for i in range(len(groups)):
            for j in range(i + 1, len(groups)):
                try:
                    if normal:
                        item = {"group_1": labels[i], "group_2": labels[j], **_welch(groups[i], groups[j], alpha)}
                    else:
                        pair_groups = [groups[i], groups[j]]
                        test = sps.mannwhitneyu(groups[i], groups[j], alternative="two-sided", method="auto")
                        effect = _rank_biserial(groups[i], groups[j])
                        pair_seed = stable_seed(group, outcome, labels[i], labels[j], "pair-bootstrap")
                        low, high, valid = _bootstrap_effect(pair_groups, lambda gs: _rank_biserial(gs[0], gs[1]),
                                                             pair_seed, resamples, alpha)
                        item = {"group_1": labels[i], "group_2": labels[j],
                                "test": "Mann-Whitney U (two-sided)", "statistic": float(test.statistic),
                                "p_value": float(test.pvalue), "effect_size": {
                                    "name": "rank-biserial correlation", "value": effect,
                                    "ci_low": low, "ci_high": high,
                                    "ci_method": f"percentile bootstrap {100 * (1 - alpha):g}% CI, {valid} valid/{resamples} resamples"}}
                    pairwise.append(item)
                except PipelineError as exc:
                    pairwise.append({"group_1": labels[i], "group_2": labels[j], "status": "failed", "error": exc.as_dict()})
        valid_indices = [i for i, item in enumerate(pairwise) if "p_value" in item]
        adjusted = _holm([pairwise[i]["p_value"] for i in valid_indices])
        for i, p_adj in zip(valid_indices, adjusted):
            pairwise[i]["p_value_holm"] = p_adj
    inference = {"status": "failed" if primary_error else "passed",
                 "error": primary_error,
                 "design": "independent groups (design supplied/inferred; verify independence)",
                 "group": group, "outcome": outcome, "complete_rows": len(working),
                 "groups": group_summaries, "assumptions": assumptions, "selection_rule":
                     "2 groups: Welch t, or Mann-Whitney if Shapiro p<0.01; >=3: ANOVA/Welch ANOVA/Kruskal according to normality and Levene",
                 "primary": primary, "pairwise": pairwise,
                 "alpha": alpha, "confidence_level": 1 - alpha, "multiple_comparison": "Holm within each outcome"}
    plot = {"kind": "group", "group": group, "outcome": outcome, "groups": []}
    for label, summary in zip(labels, group_summaries):
        subset = working.loc[working[group].astype(str) == label]
        plot["groups"].append({**summary, "values": subset[outcome].tolist(),
                               "source_rows": subset["__source_row"].astype(int).tolist()})
    return inference, plot


def regression_inference(frame: pd.DataFrame, outcome: str, predictors: list[str], alpha: float,
                         resamples: int) -> tuple[dict[str, Any], dict[str, Any]]:
    columns = [outcome] + predictors
    working = frame[columns + ["__source_row"]].copy()
    for column in columns:
        working[column] = pd.to_numeric(working[column], errors="coerce")
    working = working.dropna(subset=columns)
    n, p = len(working), len(predictors)
    if n < 2:
        raise PipelineError("INSUFFICIENT_SAMPLE", f"Regression needs at least two complete rows; got n={n}",
                            stage="statistics")
    y = working[outcome].to_numpy(dtype=float)
    x_raw = working[predictors].to_numpy(dtype=float)
    y_scaled, y_center, y_sd = _standardize(y)
    if y_sd == 0:
        raise PipelineError("ZERO_VARIANCE", f"Regression outcome {outcome} has zero variance", stage="statistics")
    standardized_columns = [_standardize(x_raw[:, j]) for j in range(p)]
    if any(sd == 0 for _, _, sd in standardized_columns):
        raise PipelineError("ZERO_VARIANCE", "Zero-variance predictor reached OLS", stage="statistics")
    x_scaled = np.column_stack([item[0] for item in standardized_columns])
    x_centers = np.array([item[1] for item in standardized_columns])
    x_sds = np.array([item[2] for item in standardized_columns])
    # Rank and full-rank fits are scale equivariant on the centered design. Raw
    # [1, 1e16+x] must not collapse the intercept onto x through default rcond.
    scaled_design = np.column_stack([np.ones(n), x_scaled])
    scaled_coefficients, _, rank, _ = np.linalg.lstsq(scaled_design, y_scaled, rcond=None)
    rank = int(rank)
    model_df = rank - 1
    residual_df = n - rank
    if model_df < 1 or residual_df <= 0:
        raise PipelineError(
            "NOT_ESTIMABLE", "OLS inferential degrees of freedom are not positive after using centered/scaled matrix rank",
            stage="statistics",
            details={"n": n, "predictor_count": p, "rank": rank,
                     "model_degrees_of_freedom": model_df,
                     "residual_degrees_of_freedom": residual_df,
                     "rank_basis": "centered and sample-SD scaled predictors"})
    rank_deficient = rank < p + 1
    raw_design = np.column_stack([np.ones(n), x_raw])
    if rank_deficient:
        # Preserve the documented raw-design minimum-norm representative for
        # aliases; its coefficients are descriptive and never inferential.
        coefficients = np.linalg.lstsq(raw_design, y, rcond=None)[0]
        fitted = raw_design @ coefficients
        residuals = y - fitted
        residual_scaled = residuals / y_sd
        se_values = None
    else:
        fitted_scaled = scaled_design @ scaled_coefficients
        fitted = y_center + y_sd * fitted_scaled
        residuals = y - fitted
        residual_scaled = y_scaled - fitted_scaled
        coefficients = np.empty(p + 1, dtype=float)
        coefficients[1:] = y_sd * scaled_coefficients[1:] / x_sds
        coefficients[0] = y_center + y_sd * (
            scaled_coefficients[0] - float(np.sum(scaled_coefficients[1:] * x_centers / x_sds)))
        transform = np.zeros((p + 1, p + 1), dtype=float)
        transform[0, 0] = 1
        transform[0, 1:] = -x_centers / x_sds
        transform[1:, 1:] = np.diag(1 / x_sds)
        sigma2_scaled = float(np.sum(residual_scaled ** 2) / residual_df)
        covariance_scaled = sigma2_scaled * np.linalg.pinv(scaled_design.T @ scaled_design)
        transform_y = y_sd * transform
        covariance = transform_y @ covariance_scaled @ transform_y.T
        se_values = np.sqrt(np.maximum(0, np.diag(covariance)))
    sse_scaled = math.fsum(float(value) ** 2 for value in residual_scaled)
    y_center_scaled = math.fsum(y_scaled.tolist()) / n
    sst_scaled = math.fsum((float(value) - y_center_scaled) ** 2 for value in y_scaled)
    r2 = 1 - sse_scaled / sst_scaled
    adjusted = 1 - (1 - r2) * (n - 1) / residual_df
    if sse_scaled > 0 and math.isfinite(sse_scaled):
        f = float(((sst_scaled - sse_scaled) / model_df) / (sse_scaled / residual_df))
        overall_p = float(sps.f.sf(f, model_df, residual_df))
        overall_status = "estimated" if math.isfinite(f) and math.isfinite(overall_p) else "not_estimable"
        if overall_status == "not_estimable":
            f, overall_p = None, None
    else:
        f, overall_p, overall_status = None, None, "not_estimable_zero_residual_variance"
    rmse = float(y_sd * math.sqrt(sse_scaled / n))
    critical = float(sps.t.ppf(1 - alpha / 2, residual_df))
    coefficient_records = []
    for j, name in enumerate(["intercept"] + predictors):
        standardized = None if j == 0 or rank_deficient else float(scaled_coefficients[j])
        se = float(se_values[j]) if se_values is not None else None
        t_value = float(coefficients[j] / se) if se is not None and se > 0 else None
        coefficient_records.append({
            "term": name, "coefficient": float(coefficients[j]),
            "coefficient_basis": "minimum_norm_pseudoinverse" if rank_deficient else "ordinary_least_squares",
            "estimable": not rank_deficient,
            "se": se, "t": t_value,
            "p_value": float(2 * sps.t.sf(abs(t_value), residual_df)) if t_value is not None else None,
            "ci_low": float(coefficients[j] - critical * se) if se is not None else None,
            "ci_high": float(coefficients[j] + critical * se) if se is not None else None,
            "standardized_beta": standardized,
            "limitation": ("Aliased by rank deficiency; coefficient-level inference is not estimable."
                           if rank_deficient else None)})
    rng = np.random.default_rng(stable_seed(outcome, predictors, "r2-bootstrap"))
    r2_samples = []
    for _ in range(resamples):
        indices = rng.integers(0, n, size=n)
        sampled_y = y_scaled[indices]
        if np.ptp(sampled_y) == 0:
            continue
        sampled_design = scaled_design[indices]
        beta = np.linalg.lstsq(sampled_design, sampled_y, rcond=None)[0]
        sample_residuals = sampled_y - sampled_design @ beta
        sample_mean = math.fsum(sampled_y.tolist()) / n
        sample_sst = math.fsum((float(value) - sample_mean) ** 2 for value in sampled_y)
        value = 1 - math.fsum(float(v) ** 2 for v in sample_residuals) / sample_sst
        if math.isfinite(value):
            r2_samples.append(value)
    ci_r2 = [_stable_quantile(r2_samples, alpha / 2), _stable_quantile(r2_samples, 1 - alpha / 2)] if len(r2_samples) >= max(20, resamples // 4) else [None, None]
    vif = []
    for j, name in enumerate(predictors):
        target = x_scaled[:, j]
        other = np.delete(x_scaled, j, axis=1)
        record: dict[str, Any] = {"term": name}
        if other.shape[1] == 0:
            record.update({"vif": None, "status": "not_applicable",
                           "reason": "no other predictor or zero predictor variance"})
        else:
            other_design = np.column_stack([np.ones(n), other])
            pred = other_design @ np.linalg.lstsq(other_design, target, rcond=None)[0]
            target_mean = math.fsum(target.tolist()) / n
            denom = math.fsum((float(value) - target_mean) ** 2 for value in target)
            rj = 1 - math.fsum(float(v) ** 2 for v in target - pred) / denom if denom > 0 else 1
            if rj >= 1 - 1e-12:
                record.update({"vif": "Infinity", "status": "not_estimable",
                               "reason": "exact or numerical collinearity (Rj_squared >= 1-1e-12)"})
            elif not math.isfinite(float(rj)) or rj < 0:
                record.update({"vif": None, "status": "not_estimable", "reason": "invalid auxiliary Rj_squared"})
            else:
                record.update({"vif": float(1 / (1 - rj)), "status": "estimated", "reason": None})
        vif.append(record)
    shapiro = sps.shapiro(residual_scaled) if 3 <= n <= 5000 and np.ptp(residual_scaled) > 0 else None
    limitations = []
    if rank_deficient:
        limitations.append("Design rank is below intercept+column count. Fitted values, R squared and overall rank-based F are retained; minimum-norm individual coefficients are descriptive and their SE/t/p/CI are not estimable.")
    if overall_status != "estimated":
        limitations.append(f"Overall F/p status: {overall_status}.")
    confidence = 100 * (1 - alpha)
    inference = {"status": "passed_with_warnings" if limitations else "passed",
                 "design": "ordinary least squares independent observations",
                 "outcome": outcome, "predictors": predictors, "complete_rows": n,
                 "rank": rank, "rank_deficient": rank_deficient,
                 "rank_basis": "centered and sample-SD scaled predictors",
                 "predictor_count": p, "model_degrees_of_freedom": model_df,
                 "residual_degrees_of_freedom": residual_df,
                 "coefficients": coefficient_records, "r_squared": float(r2), "adjusted_r_squared": float(adjusted),
                 "rmse": rmse, "overall_f": f, "overall_p_value": overall_p,
                 "overall_test_status": overall_status,
                 "limitations": limitations,
                 "effect_size": {"name": "R squared", "value": float(r2), "ci_low": ci_r2[0], "ci_high": ci_r2[1],
                                 "ci_method": f"row-resampling percentile bootstrap {confidence:g}% CI, {len(r2_samples)} valid/{resamples}"},
                 "assumptions": {"residual_normality": {"test": "Shapiro-Wilk", "statistic": float(shapiro.statistic),
                                  "p_value": float(shapiro.pvalue)} if shapiro else {"status": "not_applicable"},
                                  "independence": "Not established by residual tests; confirm study design.",
                                  "homoscedasticity_diagnostic_abs_residual_fitted_correlation":
                                      float(np.corrcoef(np.abs(residual_scaled), fitted_scaled if not rank_deficient else residual_scaled * 0 + fitted / y_sd)[0, 1])
                                      if np.std(residual_scaled) > 0 and np.std(fitted) > 0 else None},
                 "vif": vif, "alpha": alpha, "confidence_level": 1 - alpha}
    plot = {"kind": "regression", "outcome": outcome, "predictors": predictors,
            "actual": y.tolist(), "predicted": fitted.tolist(), "residual": residuals.tolist(),
            "source_rows": working["__source_row"].astype(int).tolist(),
            "r_squared": float(r2), "rmse": rmse}
    return inference, plot


def resolve_design(frame: pd.DataFrame, analysis: dict[str, Any]) -> dict[str, Any]:
    numeric = [c for c in frame.columns if not c.startswith("__") and pd.api.types.is_numeric_dtype(frame[c])]
    resolved = dict(analysis)
    kind = analysis.get("kind", "auto")
    resolved["design_origin"] = "auto" if kind == "auto" else "explicit"
    if kind == "auto":
        group = None
        candidates = [c for c in frame.columns if not c.startswith("__") and c not in numeric]
        candidates += [c for c in numeric if GROUP_NAMES.match(str(c))]
        for column in candidates:
            nunique = frame[column].nunique(dropna=True)
            if 2 <= nunique <= 10:
                group = column
                break
        if group:
            kind = "group"
        else:
            strength = next((c for c in numeric if "strength" in str(c).lower()), None)
            if strength and len([c for c in numeric if c != strength]) >= 1:
                kind, resolved["outcome"] = "regression", strength
            else:
                kind = "descriptive"
        resolved["kind"] = kind
        resolved["group"] = group
    if kind == "group":
        group = resolved.get("group")
        if not group:
            raise PipelineError("MISSING_GROUP", "Group analysis requires analysis.group", stage="statistics")
        require_columns(frame.columns, [group], "statistics")
        outcomes = resolved.get("outcomes") or ([resolved["outcome"]] if resolved.get("outcome") else None)
        resolved["outcomes"] = outcomes or [c for c in numeric if c != group]
        require_columns(frame.columns, resolved["outcomes"], "statistics")
        if not resolved["outcomes"]:
            raise PipelineError("NO_NUMERIC_OUTCOME", "No numeric outcomes available", stage="statistics")
    elif kind == "regression":
        outcome = resolved.get("outcome")
        if not outcome:
            raise PipelineError("MISSING_OUTCOME", "Regression requires analysis.outcome", stage="statistics")
        require_columns(frame.columns, [outcome], "statistics")
        resolved["predictors"] = resolved.get("predictors") or [c for c in numeric if c != outcome]
        require_columns(frame.columns, resolved["predictors"], "statistics")
        # Zero-variance predictors are explicitly excluded rather than causing division by zero.
        kept = []
        resolved["excluded_zero_variance_predictors"] = []
        for column in resolved["predictors"]:
            if pd.to_numeric(frame[column], errors="coerce").dropna().nunique() <= 1:
                resolved["excluded_zero_variance_predictors"].append(column)
            else:
                kept.append(column)
        resolved["predictors"] = kept
        if not kept:
            raise PipelineError("ZERO_VARIANCE", "No non-constant regression predictors remain", stage="statistics")
    return resolved


def statistics_stage(plan: dict[str, Any], clean_dir: Path, stage_dir: Path) -> dict[str, Any]:
    frame = pd.read_csv(clean_dir / "cleaned_data.csv", float_precision="round_trip")
    if frame.empty:
        raise PipelineError("EMPTY_TABLE", "Cleaned data has zero rows", stage="statistics")
    alpha = float(plan["analysis"].get("alpha", .05))
    if not 0 < alpha < 1:
        raise PipelineError("INVALID_PLAN", "alpha must be between 0 and 1", stage="statistics")
    resamples = int(plan["analysis"].get("bootstrap_resamples", 300))
    if resamples < 0:
        raise PipelineError("INVALID_PLAN", "bootstrap_resamples must be >= 0", stage="statistics")
    numeric = [c for c in frame.columns if not c.startswith("__") and pd.api.types.is_numeric_dtype(frame[c])]
    if not numeric:
        raise PipelineError("NO_NUMERIC_FIELDS", "Descriptive statistics require at least one numeric field", stage="statistics")
    _require_finite_numeric(frame, numeric)
    design = resolve_design(frame, plan["analysis"])
    descriptive, table = describe(frame, numeric, alpha)
    table.to_csv(stage_dir / "descriptive_statistics.csv", index=False)
    inferences: list[dict[str, Any]] = []
    plots: list[dict[str, Any]] = []
    warnings: list[str] = []
    if design.get("design_origin") == "auto":
        warnings.append("Analysis design was automatically inferred; confirm group/outcome/predictors against task.md and the data dictionary")
    if design["kind"] == "group":
        for outcome in design["outcomes"]:
            try:
                inference, plot = group_inference(frame, design["group"], outcome, alpha, resamples)
                inferences.append(inference)
                plots.append(plot)
                if inference.get("status") == "failed":
                    error = inference.get("error") or {}
                    warnings.append(f"{outcome}: inference not estimable ({error.get('code', 'NOT_ESTIMABLE')}); group descriptive results and figure retained")
            except (PipelineError, ValueError, FloatingPointError) as exc:
                error = exc.as_dict() if isinstance(exc, PipelineError) else {
                    "code": "STATISTICS_FAILURE", "message": str(exc), "stage": "statistics"}
                inferences.append({"status": "failed", "design": "group", "group": design["group"],
                                   "outcome": outcome, "error": error})
                warnings.append(f"{outcome}: inference failed ({error['code']}); descriptive results retained")
    elif design["kind"] == "regression":
        try:
            inference, plot = regression_inference(frame, design["outcome"], design["predictors"], alpha, resamples)
            inferences.append(inference)
            plots.append(plot)
            if inference.get("rank_deficient"):
                warnings.append("Regression design is rank deficient; fitted/overall results use rank-based degrees of freedom and minimum-norm coefficients are descriptive only")
        except (PipelineError, ValueError, FloatingPointError) as exc:
            error = exc.as_dict() if isinstance(exc, PipelineError) else {
                "code": "STATISTICS_FAILURE", "message": str(exc), "stage": "statistics"}
            inferences.append({"status": "failed", "design": "ordinary least squares independent observations",
                               "outcome": design["outcome"], "error": error})
            warnings.append(f"{design['outcome']}: regression failed ({error['code']}); descriptive results retained")
    if not plots:
        for column in numeric[:20]:
            subset = frame[[column, "__source_row"]].dropna()
            plots.append({"kind": "histogram", "outcome": column,
                          "values": subset[column].astype(float).tolist(),
                          "source_rows": subset["__source_row"].astype(int).tolist()})
    result = {"analysis_version": "1.1.0", "resolved_design": design,
              "alpha": alpha, "confidence_level": 1 - alpha,
              "rows": len(frame), "numeric_fields": numeric, "descriptive": descriptive,
              "inferences": inferences, "visualization_payloads": plots,
              "source_locator": {"cleaned_data": "02_clean/cleaned_data.csv", "row_column": "__source_row",
                                 "source_column": "__source_locator"},
              "warnings": warnings}
    write_json(stage_dir / "statistics.json", result)
    log(stage_dir, "statistics_complete", design=design["kind"], inferences=len(inferences), warnings=len(warnings))
    return {"row_count": len(frame), "field_count": len(frame.columns), "field_changes": {},
            "sources": [result["source_locator"]], "warnings": warnings,
            "details": {"resolved_design": design, "descriptive_fields": len(numeric),
                        "inferences": len(inferences), "failed_inferences": sum(i["status"] == "failed" for i in inferences),
                        "visualization_payloads": len(plots)}}
