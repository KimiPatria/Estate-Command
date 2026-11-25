"""
AutoGluon-TimeSeries challengers for the Forecast Lab (hybrid experiment 2026-11-18,
forecast/experiments/hybrids_2026-11-18/). Lab challengers only: never served, no
rule lists them as candidates (test_forecast_hybrids.py).

Each arm is one AutoGluon model family, fitted on monthly estate totals POOLED across
the estates of a pooling group (same source and seasonal region, as the seasonal
profile pools: seasonal_profile.group_context). At every walk-forward origin each
estate of the group is cut at the origin's calendar month -- complete months only --
so nothing after the origin is seen in any estate, and the tabular models learn one
shared seasonal pattern from all the siblings instead of from one short series.

  ag_lightgbm   AutoGluon DirectTabular: LightGBM on lags and calendar features,
                every horizon at once (the "ML" half of a DL-ML hybrid)
  ag_autoets    AutoETS (statsforecast), AICc-selected per series
  ag_theta      DynamicOptimizedTheta
  ag_toto2      Toto-2 zero-shot (Datadog's foundation model; a second DL model next
                to Chronos-2), when its weights load

Why not AutoGluon's own WeightedEnsemble: it learns its weights on one held-out window
as long as the horizon (12 months), which these 17-22-month series cannot spare. The
hybrid combinations are made in the registry instead ("combine": "stack"), whose
weights come from every resolved walk-forward origin.

One series per estate at the grain shown, so the model's 10th-90th percentile is a real
interval and is written as the band (its coverage is measurable on the backtest).

Writes, in the Lab artifact tree (registry.artifact_dir(), the published run's lab/):
  <model>/<estate>_month.json, backtest/<model>/<estate>_month.csv, autogluon_manifest.json

Run in the Chronos env (autogluon.timeseries lives there, see requirements-chronos.txt):
    <CHRONOS_PYTHON> forecast/lab/build_autogluon.py                   # every arm, estate
    <CHRONOS_PYTHON> forecast/lab/build_autogluon.py --source staging --models ag_lightgbm
    <CHRONOS_PYTHON> forecast/lab/build_autogluon.py --smoke           # one fit, timings
"""

import argparse
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
import warnings
from datetime import datetime

import numpy as np
import pandas as pd

_LAB = os.path.dirname(os.path.abspath(__file__))


def _load_by_path(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


reg = _load_by_path("epms_lab_registry", os.path.join(_LAB, "registry.py"))
sp = reg.seasonal_profile

GRAIN = "month"
QUANTILES = [0.1, 0.5, 0.9]
BAND = "80% interval (model's 10th-90th percentile)"
# arm id -> (AutoGluon model name, hyperparameters)
ARMS = {
    "ag_lightgbm": ("DirectTabular", {}),
    "ag_autoets": ("AutoETS", {}),
    "ag_theta": ("DynamicOptimizedTheta", {}),
    "ag_toto2": ("Toto2", {}),
}
MANIFEST = "autogluon_manifest.json"


def ag_version():
    import autogluon.timeseries as agts
    return agts.__version__


# -- inputs ------------------------------------------------------------------------------
def group_key(estate):
    s = reg.ESTATES[estate]
    return (s["source"], s.get("region"))


def origins_needed(estates):
    """{(group, origin Period): {estate: "forward" | "backtest"}} for these estates."""
    need = {}
    for e in estates:
        h = reg.month_history(e)
        last = len(h) - 1
        for i in reg.backtest_origins(e, GRAIN) + [last]:
            o = h["period"].iloc[i]
            need.setdefault((group_key(e), o), {})[e] = "forward" if i == last else "backtest"
    return need


def frame_at(estate, origin):
    """The pooled TimeSeriesDataFrame for estate's group, every estate cut at origin."""
    from autogluon.timeseries import TimeSeriesDataFrame
    ctx = sp.group_context(reg.ESTATES, reg.month_history, estate, origin)
    rows = []
    for e, (periods, values) in ctx.items():
        if len(periods) < reg.MIN_CONTEXT[GRAIN]:
            continue
        s = pd.Series(values, index=pd.PeriodIndex(periods, freq="M"))
        s = s.reindex(pd.period_range(s.index.min(), s.index.max(), freq="M"))   # gaps -> NaN
        rows += [{"item_id": e, "timestamp": p.to_timestamp(), "target": v} for p, v in s.items()]
    df = pd.DataFrame(rows)
    return TimeSeriesDataFrame.from_data_frame(df, id_column="item_id", timestamp_column="timestamp")


# -- the model step ----------------------------------------------------------------------
def fit_predict(arm, data):
    """{estate: DataFrame(mean, 0.1, 0.9) of MAX_H rows} for every series in data."""
    from autogluon.timeseries import TimeSeriesPredictor
    name, hp = ARMS[arm]
    path = tempfile.mkdtemp(prefix=f"ag_{arm}_")
    try:
        pred = TimeSeriesPredictor(prediction_length=reg.MAX_H, freq="MS", target="target",
                                   quantile_levels=QUANTILES, path=path, verbosity=0,
                                   eval_metric="MASE")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            pred.fit(data, hyperparameters={name: hp}, skip_model_selection=True,
                     enable_ensemble=False, random_seed=0)
            out = pred.predict(data)
    finally:
        shutil.rmtree(path, ignore_errors=True)
    return {e: out.loc[e] for e in out.index.get_level_values("item_id").unique()}


def run_arm(arm, estates, log=print):
    """{estate: {"forward": (mean, lo, hi, n_ctx), "backtest": [(i, mean, lo, hi)]}} + timings."""
    need = origins_needed(estates)
    res = {e: {"forward": None, "backtest": [], "failed": []} for e in estates}
    t0, fits = time.perf_counter(), 0
    for (_g, origin), targets in sorted(need.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        any_e = next(iter(targets))
        data = frame_at(any_e, origin)
        try:
            preds = fit_predict(arm, data)
            fits += 1
        except Exception as exc:          # one origin failing never stops the build
            for e in targets:
                res[e]["failed"].append(f"{origin}: {type(exc).__name__}: {str(exc)[:120]}")
            continue
        for e, kind in targets.items():
            if e not in preds:
                res[e]["failed"].append(f"{origin}: series too short for the model")
                continue
            p = preds[e]
            mean, lo, hi = (np.clip(p[c].to_numpy(dtype=float), 0, None) for c in ("mean", "0.1", "0.9"))
            n_ctx = int(data.loc[e]["target"].notna().sum())
            h = reg.month_history(e)
            i = int(np.flatnonzero(h["period"].to_numpy() == origin)[0])
            if kind == "forward":
                res[e]["forward"] = (i, mean, lo, hi, n_ctx, len(data.item_ids))
            else:
                res[e]["backtest"].append((i, mean, lo, hi))
    log(f"  {arm}: {fits} fits in {time.perf_counter() - t0:.0f}s")
    return res


# -- writers -----------------------------------------------------------------------------
def write(arm, estate, r, version):
    h = reg.month_history(estate)
    lab = reg.artifact_dir()
    if r["forward"] is not None:
        i, mean, lo, hi, n_ctx, n_series = r["forward"]
        anchor = h["period"].iloc[i]
        name = ARMS[arm][0]
        art = {
            "model": arm, "estate": estate, "grain": GRAIN,
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "data_through": reg.period_str(anchor, GRAIN),
            "anchor": {"period": reg.period_str(anchor, GRAIN), "value": round(float(h["value"].iloc[i]))},
            "context_n": n_ctx,
            "notes": [f"AutoGluon {version} {name}, fitted on {n_series} estate series pooled "
                      f"within source and region", f"{n_ctx} months of context"],
            "band": {"label": BAND},
            "steps": [{"period": reg.period_str(p, GRAIN), "value": round(float(v)),
                       "lower": round(float(a)), "upper": round(float(b))}
                      for p, v, a, b in zip(reg.future_periods(anchor, GRAIN), mean, lo, hi)],
        }
        os.makedirs(os.path.join(lab, arm), exist_ok=True)
        with open(reg.artifact_path(arm, estate, GRAIN), "w", encoding="utf-8") as fh:
            json.dump(art, fh, indent=1)
    rows = []
    for i, mean, lo, hi in sorted(r["backtest"], key=lambda t: t[0]):
        rows += reg.backtest_rows(estate, GRAIN, i, mean, lo, hi)
    path = reg.backtest_path(arm, estate, GRAIN)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    pd.DataFrame(rows, columns=reg.BACKTEST_COLS + reg.BAND_COLS).to_csv(path, index=False)


def smoke(estates):
    e = estates[0]
    h = reg.month_history(e)
    o = h["period"].iloc[reg.backtest_origins(e, GRAIN)[0]]
    data = frame_at(e, o)
    print(f"smoke: {e} group at {o}: {len(data.item_ids)} series, lengths "
          f"{data.num_timesteps_per_item().to_dict()}")
    for arm in ARMS:
        t0 = time.perf_counter()
        try:
            p = fit_predict(arm, data)
            print(f"  {arm}: ok in {time.perf_counter() - t0:.1f}s, {e} step1-3 "
                  f"{np.round(p[e]['mean'].to_numpy()[:3]).tolist()}")
        except Exception as exc:
            print(f"  {arm}: FAILED in {time.perf_counter() - t0:.1f}s -- {type(exc).__name__}: {exc}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--models", nargs="+", default=list(ARMS), choices=list(ARMS))
    ap.add_argument("--source", choices=list(reg.SOURCES), default=None)
    ap.add_argument("--estates", nargs="+", default=None, choices=list(reg.ESTATES))
    ap.add_argument("--smoke", action="store_true", help="one origin per arm, print timings, write nothing")
    args = ap.parse_args()
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    estates = [e for e in (args.estates or reg.ESTATES)
               if (args.source is None or reg.ESTATES[e]["source"] == args.source)
               and reg.estate_grain_status(e, GRAIN)[0]]
    if args.smoke:
        smoke(estates)
        return 0
    version = ag_version()
    man_path = os.path.join(reg.artifact_dir(), MANIFEST)
    manifest = json.load(open(man_path, encoding="utf-8")) if os.path.exists(man_path) else {"entries": {}}
    manifest.update({"engine": f"autogluon.timeseries {version}", "built_at": datetime.now().isoformat(timespec="seconds")})
    print(f"AutoGluon {version} -> {reg.artifact_dir()}  estates: {', '.join(estates)}")
    for arm in args.models:
        res = run_arm(arm, estates)
        for e, r in res.items():
            write(arm, e, r, version)
            key = f"{arm}/{e}/{GRAIN}"
            manifest["entries"][key] = {"forward": r["forward"] is not None,
                                        "backtest_origins": len(r["backtest"]),
                                        "failed": r["failed"][:5], "n_failed": len(r["failed"])}
            print(f"    {e}: forward {'ok' if r['forward'] is not None else 'MISSING'}, "
                  f"{len(r['backtest'])} backtest origins, {len(r['failed'])} failed"
                  + (f" (first: {r['failed'][0]})" if r["failed"] else ""))
        with open(man_path, "w", encoding="utf-8") as fh:
            json.dump(manifest, fh, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
