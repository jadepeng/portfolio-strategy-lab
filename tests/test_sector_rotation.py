import numpy as np
import pandas as pd
import pytest

from strategy_core.api import SectorRotationConfig, build_sector_rotation_signals, replay_sector_rotation
from strategy_core.baselines.multi_asset import PRICES, TARGETS


def fixture():
    idx = pd.date_range("2023-01-02", periods=30, freq="W-MON")
    p = pd.DataFrame({k: np.full(30, 100.) for k in PRICES}, index=idx)
    p["liquor"] = 100 * 1.025 ** np.arange(30)
    p["healthcare"] = 100 * 1.010 ** np.arange(30)
    b = pd.DataFrame(np.tile([.10, .50, .10, .10, .20], (30, 1)),
                     index=idx, columns=TARGETS)
    b["market_warning"] = False
    return p, b


def test_rotation_preserves_core_and_other_budgets():
    p, b = fixture()
    s = build_sector_rotation_signals(p, b, ("liquor", "healthcare"))
    assert s.target_liquor.iloc[:12].eq(0).all()
    assert s.target_liquor.iloc[-1] == pytest.approx(.20)
    assert s.target_red.iloc[-1] == pytest.approx(.30)
    assert s.target_healthcare.eq(0).all()
    for k in ("tech", "bond", "gold", "money"):
        pd.testing.assert_series_equal(s["target_" + k], b["target_" + k])
    assert np.allclose(s.filter(regex="^target_").sum(axis=1), 1)
    assert b.target_red.eq(.50).all()


def test_warning_and_weak_dividend_exit_to_cash():
    p, b = fixture()
    p["red"] = 100 * .99 ** np.arange(len(p))
    b.loc[b.index[-1], "market_warning"] = True
    s = build_sector_rotation_signals(p, b, ("liquor", "healthcare"))
    assert s.target_liquor.iloc[-2] > 0
    assert s.target_liquor.iloc[-1] == 0
    assert s.target_red.iloc[-1] == pytest.approx(.30)
    assert s.target_money.iloc[-1] == pytest.approx(.40)


def test_no_lookahead_and_next_open_execution():
    p, b = fixture()
    keys = ("liquor", "healthcare")
    s = build_sector_rotation_signals(p, b, keys)
    prefix = build_sector_rotation_signals(p.iloc[:20], b.iloc[:20], keys)
    pd.testing.assert_frame_equal(s.iloc[:20], prefix)
    op = p.copy()
    ledger = replay_sector_rotation(p, op, s, keys,
                                    SectorRotationConfig(execution_deadband=0))
    first = np.flatnonzero(s.target_liquor.to_numpy() > 0)[0]
    assert ledger.held_liquor.iloc[first] == 0
    assert ledger.held_liquor.iloc[first+1] == pytest.approx(.20)
    assert ledger.source_signal_week.iloc[first+1] == p.index[first]
    assert ledger.nav.iloc[0] == 1
    assert ledger.fee.iloc[first+1] > 0
    assert np.allclose(ledger.filter(regex="^held_").sum(axis=1), 1)


def test_missing_data_and_budget_rejected():
    p, b = fixture()
    broken = p.copy()
    broken.loc[p.index[5], "liquor"] = np.nan
    with pytest.raises(ValueError, match="prices"):
        build_sector_rotation_signals(broken, b, ("liquor",))
    b.loc[b.index[0], "target_red"] = .9
    with pytest.raises(ValueError, match="budget"):
        build_sector_rotation_signals(p, b, ("liquor",))


def test_weak_sector_exit_ignores_deadband():
    p, b = fixture()
    keys = ("liquor",)
    s = build_sector_rotation_signals(p, b, keys)
    s.loc[s.index[-2], "target_red"] += s.target_liquor.iloc[-2]
    s.loc[s.index[-2], "target_liquor"] = 0.
    ledger = replay_sector_rotation(p, p, s, keys,
                                    SectorRotationConfig(execution_deadband=.15))
    assert ledger.held_liquor.iloc[-2] > 0
    assert ledger.held_liquor.iloc[-1] == 0
    assert bool(ledger.risk_priority_exit.iloc[-1])

def test_broad_panic_gate_distinguishes_growth_crowding():
    p, b = fixture()
    b["market_regime"] = "震荡或修复"
    b.loc[b.index[-2], ["market_warning", "market_regime"]] = [True, "顶部量价背离"]
    b.loc[b.index[-1], "market_regime"] = "恐慌放量下跌"
    strict = build_sector_rotation_signals(p, b, ("liquor",))
    broad = build_sector_rotation_signals(p, b, ("liquor",),
                        SectorRotationConfig(warning_mode="broad_panic_only"))
    assert strict.target_liquor.iloc[-2] == 0
    assert broad.target_liquor.iloc[-2] == pytest.approx(.20)
    assert broad.target_liquor.iloc[-1] == 0
    assert strict.target_liquor.iloc[-1] == 0
    with pytest.raises(ValueError, match="regime"):
        build_sector_rotation_signals(p, b.drop(columns="market_regime"), ("liquor",),
                        SectorRotationConfig(warning_mode="broad_panic_only"))
