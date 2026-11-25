"""
Forecast Lab registry -- the estates, grains and models the /experiment/forecast
page can put side by side.

The lab is an experiment surface, deliberately separate from the client-facing
/forecast page: it reads the served model through forecast_router exactly as
that page does, and everything else from its own artifacts. Nothing here writes
to the served model or its caches' contents.

This module is imported by both sides of the lab, so it needs pandas/numpy only:
  * experiment_router.py (dashboard env) -- history + live models + artifacts
  * forecast/lab/build_artifacts.py (chronos-rd-py313 env) -- writes artifacts

Grains
------
month  calendar months. A month enters history once its recording window covers
       at least COMPLETE_SHARE of its days; a partial trailing month is left
       out (as on /forecast), a partial leading month is shown but flagged.
       k3 uses its cleaned monthly target (features_estate_monthly.csv), so
       its history is exactly the /forecast page's.
week   7-day bins ending on the estate's last recorded day (block_weekly.py),
       raw recorded harvest.

Adding a model
--------------
1. Append a spec to MODELS: a fixed id, a label, a fixed colour (colour follows
   the model, never its position in a selection), the grains it produces and
   its source: "live" (computed per request by experiment_router.py -- cheap
   things only), "artifact" (written by build_artifacts.py, read here),
   "autogluon" (written by build_autogluon.py, read here) or "derived" (a
   combination of other models: fixed weights, or "combine": "stack").
2. For "artifact", add a producer to build_artifacts.PRODUCERS writing the
   ARTIFACT schema below; for "live", add a branch to experiment_router._live.
Palette slots left for new models: see FREE_COLOURS (validated all-pairs with
the ones in use; beyond them give the new line a distinct dash as well).

Artifact schema (forecast/experiments/lab/<model>/<estate>_<grain>.json)
------------------------------------------------------------------------
{"model", "estate", "grain", "generated_at", "data_through",
 "anchor": {"period", "value"}, "context_n", "notes": [str],
 "band": {"label"} | null,
 "steps": [{"period", "value", "lower", "upper"}]}   # MAX_H steps
"""

import importlib.util
import json
import os
from functools import lru_cache

import numpy as np
import pandas as pd

_LAB = os.path.dirname(os.path.abspath(__file__))
_FORECAST = os.path.dirname(_LAB)
# ARTIFACT_DIR is resolved on every access (module __getattr__ below): it is the
# lab/ tree of the published run (forecast/runs/current.json), or of a refresh in
# progress, or the legacy forecast/experiments/lab before the first run.

MAX_H = 12
COMPLETE_SHARE = 0.9
MIN_CONTEXT = {"month": 3, "week": 6}
# A backtest origin needs this much history before it (k3's served backtest
# starts at its 6th usable month, monthly_model.MIN_TRAIN).
MIN_BACKTEST_CONTEXT = {"month": 6, "week": 8}
SEASON = {"month": 12, "week": 52}
GRAIN_LABEL = {"month": "Monthly", "week": "Weekly"}

# id -> where its data lives. `served` is forecast_router's estate id when the
# estate has a served model; `weather` is its NASA POWER history, if any.
# `source` is the database the series was cut from: "live" (the per-estate
# Postgres snapshots and k3's files) or "staging" (the central staging database,
# forecast/build_staging_series.py). The same estate under two sources is two
# entries, because the windows differ and a model built on one says nothing
# about the other. Staging estates carry no weather: only EC has a weather file,
# and the staging arms are compared across all three estates.
# The estates come from forecast/estates.yaml (estate_config.lab_estates): one list
# for the extract, the lab and the page. Each spec: label, blocks (block_weekly key),
# served (legacy ensemble estate or None), source, region, features, weather.
_ec_spec = importlib.util.spec_from_file_location("epms_estate_config",
                                                  os.path.join(_FORECAST, "estate_config.py"))
_estate_config = importlib.util.module_from_spec(_ec_spec)
_ec_spec.loader.exec_module(_estate_config)
ESTATES = _estate_config.lab_estates()


def artifact_dir():
    return _estate_config.lab_dir()


def __getattr__(name):
    if name == "ARTIFACT_DIR":
        return artifact_dir()
    raise AttributeError(name)
SOURCES = ("live", "staging")


def estates_of(source):
    """Estate ids cut from one source, in registry order."""
    return [eid for eid, spec in ESTATES.items() if spec["source"] == source]

# Colours: the served ensemble keeps /forecast's gold; the Chronos arms take a
# set validated all-pairs on the light surface (dataviz validate_palette.js:
# all checks pass; gold and magenta sit under 3:1, so the page ships a legend
# and a table view). The naive baseline is a grey reference line with its own
# dash, like the teal actuals, rather than a categorical slot.
MODELS = [
    {"id": "served_ensemble", "label": "Ensemble (served)", "color": "#d4a84b",
     "dash": [6, 4], "grains": ["month"], "source": "live",
     "family": "Incumbent",
     "about": "The production model behind /forecast: SARIMAX + Trailing-3 + "
              "LightGBM, fit on the estate's served feature file. Band is its "
              "measured per-step backtest sMAPE, as on /forecast."},
    {"id": "chronos2_monthly", "label": "Chronos-2 · monthly", "color": "#2a78d6",
     "dash": [6, 4], "grains": ["month"], "source": "artifact",
     "family": "Chronos-2 zero-shot",
     "about": "amazon/chronos-2, no fine-tuning, on the estate's monthly totals. "
              "k3 leak-free backtest: step-1 MASE 0.572 (incumbent 0.572)."},
    {"id": "chronos2_monthly_cov", "label": "Chronos-2 · monthly + weather",
     "color": "#4a3aa7", "dash": [6, 4], "grains": ["month"], "source": "artifact",
     "family": "Chronos-2 zero-shot",
     "about": "As monthly, plus NASA POWER weather channels (calendar and "
              "climatology-backfilled temp/humidity known ahead, the rest past-only). "
              "k3 leak-free backtest: step-1 MASE 0.507."},
    {"id": "chronos2_blocks", "label": "Chronos-2 · block sum", "color": "#e87ba4",
     "dash": [6, 4], "grains": ["month", "week"], "source": "artifact",
     "family": "Chronos-2 zero-shot",
     "about": "One forecast per block on weekly series, summed to the estate "
              "(months: weeks spread evenly over their days). k3 leak-free "
              "backtest: step-1 MASE 0.553; h2/h3 MAE ~12k vs the incumbent's 16-18k."},
    {"id": "chronos2_estate_weekly", "label": "Chronos-2 · estate weekly",
     "color": "#008300", "dash": [6, 4], "grains": ["month", "week"],
     "source": "artifact", "family": "Chronos-2 zero-shot",
     "about": "One forecast on the estate's weekly total (months: weeks spread "
              "over their days). k3 leak-free backtest: step-1 MASE 0.730."},
    # Same model and weekly input as estate weekly, so it keeps that arm's green and is
    # told apart by its dash, the legend and the table view (no 7th hue passed the
    # validator, see FREE_COLOURS).
    {"id": "chronos2_weekly_seasadj", "label": "Chronos-2 · estate weekly, seasonally adjusted",
     "color": "#008300", "dash": [12, 3, 3, 3], "grains": ["month", "week"],
     "source": "artifact", "family": "Chronos-2 zero-shot",
     "about": "Estate weekly with the season taken out first: the weekly series is divided "
              "by the seasonal profile's index (fitted only on months before the origin, "
              "pooled within source and region), Chronos-2 forecasts what is left, and the "
              "index is multiplied back. Off -- plain estate weekly -- until the estate has "
              "seen all 12 months of the year. Staging, origins with a year of context: "
              "13.8% sMAPE steps 1-3 vs 18.6%, and 15% vs 49% at step 6 (2026-11-13)."},
    # Lab challengers (never served: the page serves Chronos-2, build plan D1).
    # Colours re-validated 2026-11-12 with the dataviz validator, all pairs on the
    # light surface: aqua passes the normal-vision floor (15.6 vs the green) and its
    # CVD separation from magenta (6.1, deutan) sits in the 6-8 band that is legal
    # with secondary encoding -- the dash below, the legend and the table view. The
    # profile is a statistical yardstick, so it is drawn like the baselines: a
    # neutral ink with its own dash, not a categorical hue (no 7th hue passed).
    {"id": "combo_weekly_profile", "label": "Chronos-2 weekly + seasonal profile",
     "color": "#1baf7a", "dash": [10, 3], "grains": ["month"], "source": "derived",
     "family": "Combination", "members": ["chronos2_estate_weekly", "seasonal_profile"],
     "weights": [0.5, 0.5],
     "about": "Mean of Chronos-2 estate weekly and the seasonal profile, fixed 50/50 "
              "(never tuned). The two fail in opposite ways (Chronos holds a peak too "
              "long, the profile is slow on level shifts). Staging, origins with a "
              "year of context: 11.3% sMAPE steps 1-3 vs 18.9% for Chronos alone."},
    # Hybrid experiment 2026-11-18 (forecast/experiments/hybrids_2026-11-18/): more
    # combinations, all Lab challengers, never served. No hue is free, so they keep the
    # combination aqua and are told apart by dash, legend and table view.
    {"id": "combo_seasadj_profile", "label": "Chronos-2 weekly seas.-adj. + seasonal profile",
     "color": "#1baf7a", "dash": [10, 3, 2, 3], "grains": ["month"], "source": "derived",
     "family": "Combination", "members": ["chronos2_weekly_seasadj", "seasonal_profile"],
     "weights": [0.5, 0.5],
     "about": "Mean of the seasonally adjusted Chronos-2 arm and the seasonal profile, fixed "
              "50/50 (never tuned). As the weekly + profile combination, with the season "
              "taken out before Chronos-2."},
    {"id": "combo3_seasadj_monthly_profile",
     "label": "Chronos-2 seas.-adj. + monthly + seasonal profile",
     "color": "#1baf7a", "dash": [14, 4], "grains": ["month"], "source": "derived",
     "family": "Combination",
     "members": ["chronos2_weekly_seasadj", "chronos2_monthly", "seasonal_profile"],
     "weights": [1 / 3, 1 / 3, 1 / 3],
     "about": "Equal thirds of the seasonally adjusted Chronos-2 arm, Chronos-2 monthly and "
              "the seasonal profile (never tuned). Picked after a first look at four "
              "variants on these backtests, so its figures are optimistic until the shadow "
              "log confirms them."},
    {"id": "stack_chronos_profile", "label": "Stack · Chronos-2 arms + profile + naive",
     "color": "#1baf7a", "dash": [4, 2], "grains": ["month"], "source": "derived",
     "family": "Combination", "combine": "stack",
     "members": ["chronos2_monthly", "chronos2_estate_weekly", "chronos2_weekly_seasadj",
                 "chronos2_blocks", "seasonal_profile", "naive_trailing3"],
     "about": "Learned combination: at each origin every member is weighted by 1/MAE over the "
              "backtest rows already resolved by then (steps 1-3 and 4-12 weighted "
              "separately), shrunk toward equal weights while there are few rows. Leak-free: "
              "no weight ever sees a month after its origin (registry.stack_weights)."},
    {"id": "stack_pooled_chronos_profile", "label": "Stack (pooled) · Chronos-2 arms + profile",
     "color": "#1baf7a", "dash": [4, 2, 1, 2], "grains": ["month"], "source": "derived",
     "family": "Combination", "combine": "stack", "pool": True,
     "members": ["chronos2_monthly", "chronos2_estate_weekly", "chronos2_weekly_seasadj",
                 "chronos2_blocks", "seasonal_profile"],
     "about": "As the stack, with two changes made after seeing it lose at steps 4-6 on the "
              "short estates: the weights are learned on the resolved rows of every estate "
              "in the pooling group (same source and region, scored by percentage error), so "
              "an estate with a short record borrows its siblings' evidence; and naive last-3 "
              "is not a member."},
    # DL-ML hybrids: written down before any AutoGluon result was seen (2026-11-18).
    {"id": "combo_chronos_lgbm_profile", "label": "Chronos-2 weekly + LightGBM + seasonal profile",
     "color": "#1baf7a", "dash": [2, 2], "grains": ["month"], "source": "derived",
     "family": "Combination",
     "members": ["chronos2_estate_weekly", "ag_lightgbm", "seasonal_profile"],
     "weights": [1 / 3, 1 / 3, 1 / 3],
     "about": "DL-ML hybrid with the seasonal profile: equal thirds of Chronos-2 estate "
              "weekly (deep learning), AutoGluon LightGBM pooled within source and region "
              "(machine learning) and the seasonal profile (never tuned). The weekly + "
              "profile combination with LightGBM added, so the two can be compared directly."},
    {"id": "stack_dl_ml_pooled", "label": "Stack (pooled) · Chronos-2 + AutoGluon + profile",
     "color": "#1baf7a", "dash": [1, 2], "grains": ["month"], "source": "derived",
     "family": "Combination", "combine": "stack", "pool": True,
     "members": ["chronos2_monthly", "chronos2_estate_weekly", "chronos2_weekly_seasadj",
                 "seasonal_profile", "ag_lightgbm", "ag_autoets", "ag_theta", "ag_toto2"],
     "about": "Learned DL-ML-statistical combination: Chronos-2 arms, the AutoGluon arms "
              "(LightGBM, AutoETS, Theta, Toto-2) and the seasonal profile, weighted at each "
              "origin by percentage error on the rows resolved by then across the pooling "
              "group, steps 1-3 and 4-12 separately, shrunk toward equal while rows are few."},
    # AutoGluon-TimeSeries arms (forecast/lab/build_autogluon.py, Chronos env), pooled
    # within source and region. Lab challengers, never served. Drawn in neutral inks with
    # their own dashes, like the statistical yardsticks (no hue is free).
    {"id": "ag_lightgbm", "label": "AutoGluon · LightGBM (pooled)", "color": "#3e4744",
     "dash": [6, 2, 2, 2], "grains": ["month"], "source": "autogluon", "family": "AutoGluon",
     "about": "AutoGluon DirectTabular: LightGBM on lag and calendar features, fitted at "
              "each origin on every estate of the same source and region cut at that month, "
              "all 12 horizons at once. The machine-learning half of the DL-ML hybrids."},
    {"id": "ag_autoets", "label": "AutoGluon · AutoETS", "color": "#5f6b67",
     "dash": [8, 2], "grains": ["month"], "source": "autogluon", "family": "AutoGluon",
     "about": "Exponential smoothing, the ETS form chosen per series by AICc "
              "(statsforecast via AutoGluon). Seasonal forms need two years of data, so "
              "on short estates it is usually a damped level."},
    {"id": "ag_theta", "label": "AutoGluon · Theta", "color": "#5f6b67",
     "dash": [3, 2, 8, 2], "grains": ["month"], "source": "autogluon", "family": "AutoGluon",
     "about": "Dynamic optimised Theta (statsforecast via AutoGluon), with a seasonality "
              "test before deseasonalising."},
    {"id": "ag_toto2", "label": "AutoGluon · Toto-2 zero-shot", "color": "#8a938f",
     "dash": [12, 2, 2, 2, 2, 2], "grains": ["month"], "source": "autogluon",
     "family": "AutoGluon",
     "about": "Datadog's Toto-2 foundation model, zero-shot through AutoGluon: a second "
              "deep-learning model next to Chronos-2. Its weights are not pinned to a "
              "revision (unlike Chronos-2's)."},
    {"id": "seasonal_profile", "label": "Seasonal profile", "color": "#3e4744",
     "dash": [1, 3], "grains": ["month"], "source": "live", "family": "Statistical",
     "about": "log bunches = estate level + amplitude x a month-of-year shape shared "
              "by the estates of the same source and region; level from the last 3 "
              "deseasonalised months (forecast/lab/seasonal_profile.py)."},
    {"id": "naive_trailing3", "label": "Naive · last-3 mean", "color": "#8a938f",
     "dash": [2, 3], "grains": ["month", "week"], "source": "live",
     "family": "Baseline",
     "about": "Flat mean of the last three complete periods. A floor every "
              "model should clear."},
    {"id": "seasonal_naive", "label": "Seasonal naive · same period last year",
     "color": "#5f6b67", "dash": [9, 3, 2, 3], "grains": ["month", "week"],
     "source": "live", "family": "Baseline",
     "about": "Each period's value from one year earlier (12 months / 52 weeks). "
              "The MASE yardstick: past ~6 months ahead no k3 model beats it "
              "clearly, so a long-range forecast that loses to it adds nothing."},
]
MODEL_IDS = [m["id"] for m in MODELS]
FREE_COLOURS = []  # extend only with hues re-validated against the set above


def _load_by_path(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bw = _load_by_path("epms_block_weekly", os.path.join(_FORECAST, "block_weekly.py"))
seasonal_profile = _load_by_path("epms_seasonal_profile", os.path.join(_LAB, "seasonal_profile.py"))


# -- history -----------------------------------------------------------------------
@lru_cache(maxsize=None)
def daily_blocks(estate):
    """Daily bunches per block for a lab estate (cached for the process)."""
    return bw.load_daily_blocks(ESTATES[estate]["blocks"])


def clear_cache():
    daily_blocks.cache_clear()
    month_history.cache_clear()
    week_history.cache_clear()


@lru_cache(maxsize=None)
def month_history(estate):
    """Monthly history the chart draws and the monthly models read.

    Returns a DataFrame: period (Period[M]), value, underrecorded, context_ok,
    scoreable. Ends at the last complete month (the forecast anchor).
    `scoreable` marks the months a backtest may score against: for k3 exactly
    the incumbent scoreboard's (exclude_from_model == 0), elsewhere every
    complete month.
    """
    spec = ESTATES[estate]
    if spec["features"]:
        mm = _load_by_path("epms_monthly_model", os.path.join(_FORECAST, "monthly_model.py"))
        est = mm.load_estate(spec["features"])
        last = est.loc[est["exclude_from_model"] == 0, "month"].max()
        h = est[est["month"] <= last]
        return pd.DataFrame({
            "period": h["month"].to_numpy(),
            "value": h[mm.TARGET].astype(float).to_numpy(),
            "underrecorded": (h["is_underrecorded"].astype(bool)
                              | h["exclude_from_model"].astype(bool)).to_numpy(),
            # the cleaned target is imputed on those months, so it is usable
            "context_ok": np.ones(len(h), dtype=bool),
            "scoreable": (h["exclude_from_model"] == 0).to_numpy(),
        })

    daily = daily_blocks(estate)
    total = daily.sum(axis=1)
    first, last = total.index.min(), total.index.max()
    rows = []
    for p in pd.period_range(first.to_period("M"), last.to_period("M"), freq="M"):
        lo, hi = max(p.start_time, first), min(p.end_time.normalize(), last)
        covered = (hi - lo).days + 1
        rows.append({"period": p, "value": float(total.loc[lo:hi].sum()),
                     "share": covered / p.days_in_month})
    df = pd.DataFrame(rows)
    while len(df) and df["share"].iloc[-1] < COMPLETE_SHARE:
        df = df.iloc[:-1]
    partial = df["share"] < COMPLETE_SHARE
    return pd.DataFrame({"period": df["period"].to_numpy(), "value": df["value"].to_numpy(),
                         "underrecorded": partial.to_numpy(),
                         "context_ok": (~partial).to_numpy(),
                         "scoreable": (~partial).to_numpy()})


@lru_cache(maxsize=None)
def week_history(estate):
    """Weekly estate totals, bins ending on the last recorded day.

    Returns a DataFrame: period (Timestamp of each bin's last day), value.
    """
    daily = daily_blocks(estate)
    wk = bw.weekly_bins(daily, daily.index.max()).sum(axis=1)
    nz = np.flatnonzero(wk.to_numpy() > 0)
    wk = wk.iloc[nz[0]:] if nz.size else wk
    return pd.DataFrame({"period": wk.index, "value": wk.to_numpy(dtype=float),
                         "underrecorded": np.zeros(len(wk), dtype=bool),
                         "context_ok": np.ones(len(wk), dtype=bool),
                         "scoreable": np.ones(len(wk), dtype=bool)})


def history(estate, grain):
    return month_history(estate) if grain == "month" else week_history(estate)


def period_str(p, grain):
    return str(p) if grain == "month" else pd.Timestamp(p).strftime("%Y-%m-%d")


def future_periods(anchor, grain, n=MAX_H):
    if grain == "month":
        return [anchor + k for k in range(1, n + 1)]
    return [pd.Timestamp(anchor) + pd.Timedelta(weeks=k) for k in range(1, n + 1)]


def context(estate, grain):
    """Usable context values and the anchor period (last history point)."""
    h = history(estate, grain)
    ok = h[h["context_ok"]]
    return ok["value"].to_numpy(dtype=float), h["period"].iloc[-1]


def estate_grain_status(estate, grain):
    """(available, reason, n_points) for an estate at a grain."""
    try:
        h = history(estate, grain)
    except FileNotFoundError:
        return False, "no harvest snapshot for this estate", 0
    n = int(h["context_ok"].sum())
    need = MIN_CONTEXT[grain]
    unit = "month" if grain == "month" else "week"
    if n < need:
        return False, f"only {n} complete {unit}{'s' if n != 1 else ''} of data (needs {need})", n
    return True, "", n


def model_spec(model_id):
    for m in MODELS:
        if m["id"] == model_id:
            return m
    raise KeyError(model_id)


def static_availability(model_id, estate, grain):
    """Why a model cannot run on an estate/grain, before looking for artifacts."""
    m = model_spec(model_id)
    if grain not in m["grains"]:
        return False, f"produces {' and '.join(m['grains'])} only"
    ok, reason, _ = estate_grain_status(estate, grain)
    if not ok:
        return False, reason
    if model_id == "served_ensemble" and not ESTATES[estate]["served"]:
        return False, "no served model for this estate"
    if model_id == "chronos2_monthly_cov" and not ESTATES[estate]["weather"]:
        return False, "no weather history for this estate (forecast/fetch_nasa_weather.py)"
    if model_id == "seasonal_naive" and len(history(estate, grain)) < SEASON[grain]:
        return False, f"needs a full year of history ({SEASON[grain]} {grain}s)"
    if m["source"] == "derived":
        for member in m["members"]:
            ok, reason = static_availability(member, estate, grain)
            if not ok:
                return False, f"{model_spec(member)['label']}: {reason}"
    return True, ""


# -- backtests -----------------------------------------------------------------------
# Rows: origin, step, period, actual, pred, scoreable -- one per (origin, step)
# whose target period is inside history. Every model is scored on the SAME
# origins (backtest_origins), always from context <= origin only.
BACKTEST_COLS = ["origin", "step", "period", "actual", "pred", "scoreable"]
# Arms with a real interval at the grain (the model's own 10th-90th percentile)
# also write these, so the interval's coverage can be measured on the backtest.
BAND_COLS = ["lower", "upper"]


def backtest_origins(estate, grain):
    """History positions usable as walk-forward origins (not the last one)."""
    h = history(estate, grain)
    n_ctx = h["context_ok"].cumsum().to_numpy()
    return [i for i in range(len(h) - 1) if n_ctx[i] >= MIN_BACKTEST_CONTEXT[grain]]


def context_until(estate, grain, i):
    """Context values for an origin at history position i -- nothing after it."""
    h = history(estate, grain).iloc[:i + 1]
    return h.loc[h["context_ok"], "value"].to_numpy(dtype=float)


def backtest_rows(estate, grain, i, preds, lower=None, upper=None):
    """Rows for origin position i given its forecast (MAX_H values) and, for an arm
    with a real interval, its lower/upper bounds (same length)."""
    h = history(estate, grain)
    rows = []
    for step in range(1, MAX_H + 1):
        j = i + step
        if j >= len(h):
            break
        row = {"origin": period_str(h["period"].iloc[i], grain), "step": step,
               "period": period_str(h["period"].iloc[j], grain),
               "actual": float(h["value"].iloc[j]), "pred": float(preds[step - 1]),
               "scoreable": bool(h["scoreable"].iloc[j])}
        if lower is not None and upper is not None:
            row["lower"], row["upper"] = float(lower[step - 1]), float(upper[step - 1])
        rows.append(row)
    return rows


def backtest_path(model_id, estate, grain):
    return os.path.join(artifact_dir(), "backtest", model_id, f"{estate}_{grain}.csv")


def backtest(model_id, estate, grain):
    """(DataFrame, "") for a model's walk-forward backtest, or (None, reason)."""
    m = model_spec(model_id)
    if grain not in m["grains"]:
        return None, f"produces {' and '.join(m['grains'])} only"
    h = history(estate, grain)
    if model_id == "naive_trailing3":
        rows = []
        for i in backtest_origins(estate, grain):
            level = float(np.mean(context_until(estate, grain, i)[-3:]))
            rows += backtest_rows(estate, grain, i, [level] * MAX_H)
        return pd.DataFrame(rows, columns=BACKTEST_COLS), ""
    if model_id == "seasonal_naive":
        vals, ok = h["value"].to_numpy(dtype=float), h["context_ok"].to_numpy()
        k, rows = SEASON[grain], []
        for i in backtest_origins(estate, grain):
            preds = [vals[i + s - k] if 0 <= i + s - k and ok[i + s - k] else np.nan
                     for s in range(1, MAX_H + 1)]
            rows += backtest_rows(estate, grain, i, preds)
        df = pd.DataFrame(rows, columns=BACKTEST_COLS).dropna(subset=["pred"])
        return (df, "") if len(df) else (None, f"needs a full year of history before a target")
    if model_id == "seasonal_profile":
        rows = []
        for i in backtest_origins(estate, grain):
            ctx = seasonal_profile.group_context(ESTATES, month_history, estate, h["period"].iloc[i])
            if estate in ctx:
                rows += backtest_rows(estate, grain, i, seasonal_profile.forecast(estate, ctx, MAX_H))
        return pd.DataFrame(rows, columns=BACKTEST_COLS), ""
    if m["source"] == "derived":
        return derived_backtest(model_id, estate, grain)
    if model_id == "served_ensemble":
        spec = ESTATES[estate]
        if not (spec["served"] and spec["features"] and grain == "month"):
            return None, ("no served-model backtest on this data" if spec["served"]
                          else "no served model for this estate")
        # the incumbent's own multi-step walk-forward (monthly_model.backtest_multih)
        d = pd.read_csv(os.path.join(os.path.dirname(spec["features"]), "predictions_multih.csv"))
        score = dict(zip(map(str, h["period"]), h["scoreable"]))
        d = d.rename(columns={"month": "period"})
        d["scoreable"] = d["period"].map(score).fillna(False).astype(bool)
        return d[BACKTEST_COLS], ""
    path = backtest_path(model_id, estate, grain)
    if not os.path.exists(path):
        ok, reason = static_availability(model_id, estate, grain)
        builder = "build_autogluon.py" if m["source"] == "autogluon" else "build_artifacts.py"
        return None, reason if not ok else f"backtest not built yet -- run forecast/lab/{builder}"
    return pd.read_csv(path, dtype={"origin": str, "period": str}), ""


def _member_frames(m, estate, grain):
    """([member backtest indexed by (origin, step)], shared index) or (None, reason)."""
    frames = []
    for member in m["members"]:
        df, why = backtest(member, estate, grain)
        if df is None or df.empty:
            return None, f"{model_spec(member)['label']}: {why or 'no backtest rows'}"
        frames.append(df.set_index(["origin", "step"]))
    idx = frames[0].index
    for f in frames[1:]:
        idx = idx.intersection(f.index)
    return frames, idx


# -- stacked combinations (derived models with "combine": "stack") ------------------------
# A forecast combination whose weights are learned, leak-free, from the walk-forward
# record itself (inverse-MAE weighting, Bates & Granger 1969). At an origin o each
# member's MAE is taken over the backtest rows already RESOLVED at o (target period
# <= o, scoreable, on the (origin, step) rows every member shares), and its weight is
# 1/MAE, normalised. With n resolved rows the weights are shrunk toward equal:
# w = n/(n+K) * inverse-MAE + K/(n+K) * equal, so an early origin is close to a plain
# mean. Weights are fitted per horizon bucket: Chronos tends to win the first months
# and the seasonal models the later ones, so one set of weights would blur both.
# The forward forecast uses the weights at its anchor: every resolved backtest row.
# AutoGluon's own WeightedEnsemble was not used for this: it fits its weights on ONE
# held-out window as long as the horizon (12 months), which most estates' 17-22
# months cannot spare; this uses every past origin as a validation window instead.
STACK_BUCKETS = ((1, 3), (4, MAX_H))
STACK_SHRINK_K = 12
# "pool": True learns the weights on the resolved rows of every estate in the target's
# pooling group (same source and seasonal region, as the seasonal profile pools), so a
# short estate borrows its siblings' evidence. Rows from several estates differ in
# scale, so a pooled stack scores members by absolute percentage error, not MAE.


def _bucket(step):
    return next((i for i, (lo, hi) in enumerate(STACK_BUCKETS) if lo <= step <= hi),
                len(STACK_BUCKETS) - 1)


def _stack_weights_at(groups, origin, scale_free=False):
    """Per bucket: (weights, n resolved rows) for a forecast issued at `origin` (a
    period string). groups: [(member frames, shared index)], one per estate whose
    record is used. Only rows whose target period is <= origin are used."""
    k = len(groups[0][0])
    errs = [[] for _ in STACK_BUCKETS]
    for frames, idx in groups:
        base = frames[0].loc[idx]
        resolved = (base["scoreable"].astype(bool) & (base["period"].astype(str) <= str(origin))).to_numpy()
        steps = idx.get_level_values("step")
        actual = base["actual"].astype(float).to_numpy()
        if scale_free:
            resolved &= actual > 0
        for b, (lo, hi) in enumerate(STACK_BUCKETS):
            sel = resolved & (steps >= lo) & (steps <= hi)
            if not sel.any():
                continue
            e = np.stack([np.abs(f.loc[idx, "pred"].astype(float).to_numpy()[sel] - actual[sel])
                          for f in frames])
            errs[b].append(e / actual[sel] if scale_free else e)
    out, equal = [], np.full(k, 1.0 / k)
    for b in range(len(STACK_BUCKETS)):
        if not errs[b]:
            out.append((equal, 0))
            continue
        e = np.concatenate(errs[b], axis=1)
        n = e.shape[1]
        inv = 1.0 / np.maximum(e.mean(axis=1), 1e-9)
        lam = n / (n + STACK_SHRINK_K)
        out.append((lam * inv / inv.sum() + (1 - lam) * equal, n))
    return out


def _stack_groups(m, estate, grain):
    """[(frames, idx)] whose resolved rows a stack learns from: the estate alone, or
    with "pool" every estate of its pooling group whose members all backtest."""
    own, idx = _member_frames(m, estate, grain)
    if own is None:
        return None, idx
    groups = [(own, idx)]
    if m.get("pool"):
        spec = ESTATES[estate]
        for e, sp in ESTATES.items():
            if e == estate or sp["source"] != spec["source"] or sp.get("region") != spec.get("region"):
                continue
            if not estate_grain_status(e, grain)[0]:
                continue
            frames, sidx = _member_frames(m, e, grain)
            if frames is not None and len(sidx):
                groups.append((frames, sidx))
    return groups, ""


def stack_weights(model_id, estate, grain, origin):
    """The stack's weights for a forecast issued at `origin`: [(weights, n)] per bucket,
    or (None, reason)."""
    m = model_spec(model_id)
    groups, why = _stack_groups(m, estate, grain)
    if groups is None:
        return None, why
    return _stack_weights_at(groups, origin, scale_free=bool(m.get("pool"))), ""


def derived_backtest(model_id, estate, grain):
    """Weighted mean of the members' walk-forward predictions, on the (origin, step)
    rows every member has. A stack's weights are re-learned at every origin from the
    rows resolved by then."""
    m = model_spec(model_id)
    frames, idx = _member_frames(m, estate, grain)
    if frames is None:
        return None, idx
    base = frames[0].loc[idx, ["period", "actual", "scoreable"]].copy()
    if m.get("combine") == "stack":
        groups, _why = _stack_groups(m, estate, grain)
        preds = np.stack([f.loc[idx, "pred"].astype(float).to_numpy() for f in frames])
        origins = idx.get_level_values("origin")
        buckets = np.array([_bucket(s) for s in idx.get_level_values("step")])
        out = np.empty(len(idx))
        for o in origins.unique():
            w = _stack_weights_at(groups, o, scale_free=bool(m.get("pool")))
            for b, (wb, _n) in enumerate(w):
                sel = (origins == o) & (buckets == b)
                out[sel] = wb @ preds[:, sel]
        base["pred"] = out
    else:
        base["pred"] = sum(w * f.loc[idx, "pred"].astype(float) for w, f in zip(m["weights"], frames))
    return base.reset_index()[BACKTEST_COLS], ""


# -- artifacts ----------------------------------------------------------------------
def artifact_path(model_id, estate, grain):
    return os.path.join(artifact_dir(), model_id, f"{estate}_{grain}.json")


def read_artifact(model_id, estate, grain):
    path = artifact_path(model_id, estate, grain)
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def read_manifest():
    path = os.path.join(artifact_dir(), "manifest.json")
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)
