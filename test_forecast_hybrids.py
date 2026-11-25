"""Hybrid Lab challengers, 2026-11-18 (forecast/experiments/hybrids_2026-11-18/).

  * a stacked combination never learns its weights from a month after its origin;
  * with nothing resolved it is a plain mean, and it tilts toward the better member
    as resolved rows accrue (shrunk toward equal while they are few);
  * a pooled stack learns from its pooling group only (same source and region);
  * horizon buckets get their own weights;
  * none of the hybrids or AutoGluon arms is ever a served candidate.

Everything runs on stub backtests (no company data, no Chronos, no AutoGluon).
"""
import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).parent
_LAB = ROOT / "forecast" / "lab"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"test_hybrids_{name}", _LAB / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


reg = _load("registry")
sel_mod = _load("select_source")

ORIGINS = [str(p) for p in pd.period_range("2024-01", periods=12, freq="M")]


def _bt(actual_fn, err, steps=6):
    """A backtest frame: every origin forecasts `steps` months; pred = actual * (1 + err)."""
    rows = []
    for o in ORIGINS:
        for s in range(1, steps + 1):
            period = str(pd.Period(o, "M") + s)
            a = actual_fn(period)
            rows.append({"origin": o, "step": s, "period": period, "actual": a,
                         "pred": a * (1 + err(s)), "scoreable": True})
    return pd.DataFrame(rows, columns=reg.BACKTEST_COLS)


@pytest.fixture
def stub(monkeypatch):
    """Two members on estates x, y (one pooling group) and z (another region)."""
    actual = lambda p: 1000.0 + 10 * pd.Period(p, "M").ordinal % 7
    frames = {
        ("good", "x"): _bt(actual, lambda s: 0.05), ("bad", "x"): _bt(actual, lambda s: 0.40),
        ("good", "y"): _bt(actual, lambda s: 0.05), ("bad", "y"): _bt(actual, lambda s: 0.40),
        ("good", "z"): _bt(actual, lambda s: 0.60), ("bad", "z"): _bt(actual, lambda s: 0.02),
    }
    state = {"frames": frames}
    monkeypatch.setattr(reg, "ESTATES", {"x": {"source": "s", "region": "r"},
                                         "y": {"source": "s", "region": "r"},
                                         "z": {"source": "s", "region": "other"}})
    monkeypatch.setattr(reg, "estate_grain_status", lambda e, g: (True, "", 99))
    models = [{"id": "good", "source": "artifact", "grains": ["month"]},
              {"id": "bad", "source": "artifact", "grains": ["month"]},
              {"id": "stk", "source": "derived", "combine": "stack", "grains": ["month"],
               "members": ["good", "bad"]},
              {"id": "pooled", "source": "derived", "combine": "stack", "pool": True,
               "grains": ["month"], "members": ["good", "bad"]}]
    monkeypatch.setattr(reg, "MODELS", models)
    monkeypatch.setattr(reg, "backtest",
                        lambda m, e, g: (state["frames"][(m, e)].copy(), ""))
    return state


def test_no_resolved_rows_means_equal_weights(stub):
    w, _ = reg.stack_weights("stk", "x", "month", "2023-12")
    for wb, n in w:
        assert n == 0 and np.allclose(wb, [0.5, 0.5])


def test_weights_tilt_toward_the_better_member_and_sum_to_one(stub):
    w, _ = reg.stack_weights("stk", "x", "month", ORIGINS[-1])
    for wb, n in w:
        assert n > 0 and wb.sum() == pytest.approx(1.0)
        assert wb[0] > wb[1]
    # shrinkage: with few rows the tilt is smaller than with many
    early, _ = reg.stack_weights("stk", "x", "month", ORIGINS[2])
    assert early[0][0][0] < w[0][0][0]


def test_weights_never_see_a_month_after_the_origin(stub):
    o = ORIGINS[6]
    before, _ = reg.stack_weights("stk", "x", "month", o)
    bt = reg.derived_backtest("stk", "x", "month")[0]
    # rewrite every actual after the origin: the weights at o, and the stack's own
    # predictions from o, must not move
    for key in [("good", "x"), ("bad", "x")]:
        f = stub["frames"][key]
        late = f["period"] > o
        f.loc[late, "actual"] *= 5
        f.loc[late & (f["origin"] > o), "pred"] *= 3
    after, _ = reg.stack_weights("stk", "x", "month", o)
    for (wb0, n0), (wb1, n1) in zip(before, after):
        assert n0 == n1 and np.allclose(wb0, wb1)
    bt2 = reg.derived_backtest("stk", "x", "month")[0]
    upto = lambda d: d[d["origin"] <= o].set_index(["origin", "step"])["pred"]
    assert np.allclose(upto(bt).to_numpy(), upto(bt2).to_numpy())


def test_buckets_are_weighted_separately(stub):
    actual = lambda p: 1000.0
    # "good" wins steps 1-3 and loses steps 4-6
    stub["frames"][("good", "x")] = _bt(actual, lambda s: 0.02 if s <= 3 else 0.5)
    stub["frames"][("bad", "x")] = _bt(actual, lambda s: 0.5 if s <= 3 else 0.02)
    (near, _), (far, _) = reg.stack_weights("stk", "x", "month", ORIGINS[-1])[0]
    assert near[0] > near[1] and far[1] > far[0]


def test_pooled_stack_uses_its_group_only(stub):
    alone, _ = reg.stack_weights("stk", "x", "month", ORIGINS[-1])
    pooled, _ = reg.stack_weights("pooled", "x", "month", ORIGINS[-1])
    # y is x's twin, z (other region, the opposite ranking) must not leak in
    assert pooled[0][1] == 2 * alone[0][1]
    assert pooled[0][0][0] > pooled[0][0][1]
    stub["frames"][("good", "y")] = _bt(lambda p: 1000.0, lambda s: 0.9)
    tilted, _ = reg.stack_weights("pooled", "x", "month", ORIGINS[-1])
    assert tilted[0][0][0] < pooled[0][0][0]


def test_hybrid_and_autogluon_arms_are_never_served():
    real = _load("registry")
    hybrids = [m["id"] for m in real.MODELS
               if m["id"].startswith(("combo", "stack_", "ag_"))]
    assert {"combo_seasadj_profile", "combo3_seasadj_monthly_profile",
            "stack_chronos_profile", "stack_pooled_chronos_profile"} <= set(hybrids)
    for rule in sel_mod.RULES.values():
        assert not set(hybrids) & set(rule["candidates"])
    for m in real.MODELS:
        if m.get("combine") == "stack":
            assert "weights" not in m and len(m["members"]) >= 2
        elif m["source"] == "derived":
            assert sum(m["weights"]) == pytest.approx(1.0)
