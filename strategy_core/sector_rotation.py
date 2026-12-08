"""Opt-in CN sector rotation research; never used by live order generation.

Sector weights are funded only from tactical dividend exposure. The existing
cross-market, gold, bond and growth budgets are not increased or replaced.
All inputs are completed weekly adjusted prices on a common calendar.
"""
from __future__ import annotations

from dataclasses import dataclass
import numpy as np
import pandas as pd
from .baselines.multi_asset import ASSETS, PRICES, TARGETS
from .portfolio import ChinaPortfolioConfig, build_china_portfolio_weekly


@dataclass(frozen=True)
class SectorRotationConfig:
    fast_weeks: int = 4
    slow_weeks: int = 12
    dividend_floor: float = .30
    sector_cap: float = .20
    relative_margin: float = .02
    exit_to_cash: bool = True
    warning_mode: str = "all_warnings"
    execution_deadband: float = .15
    urgent_cut: float = .04
    equity_fee: float = .0015
    defensive_fee: float = .0015
    money_fee: float = .0001

    def validate(self):
        if self.warning_mode not in ("all_warnings", "broad_panic_only"):
            raise ValueError("invalid warning mode")
        if not 2 <= self.fast_weeks < self.slow_weeks:
            raise ValueError("invalid lookbacks")
        for name in ("dividend_floor", "sector_cap", "relative_margin",
                     "execution_deadband", "urgent_cut"):
            if not 0 <= getattr(self, name) <= 1:
                raise ValueError(f"invalid {name}")
        for name in ("equity_fee", "defensive_fee", "money_fee"):
            if not 0 <= getattr(self, name) < .05:
                raise ValueError(f"invalid {name}")


def _check_prices(frame, columns):
    if (not isinstance(frame.index, pd.DatetimeIndex) or frame.empty
            or frame.index.hasnans or not frame.index.is_unique
            or not frame.index.is_monotonic_increasing
            or not frame.columns.is_unique):
        raise ValueError("prices require a sorted, unique datetime index and columns")
    if frame.index.to_period("W-SUN").duplicated().any():
        raise ValueError("expected one completed observation per week")
    values = frame.loc[:, list(columns)].to_numpy(dtype=float)
    if not np.isfinite(values).all() or (values <= 0).any():
        raise ValueError("missing, nonpositive or nonfinite prices; no forward fill")


def _weights(frame, columns):
    values = frame.loc[:, list(columns)].to_numpy(dtype=float)
    if not np.isfinite(values).all() or (values < -1e-10).any() or not np.allclose(
            values.sum(axis=1), 1., rtol=0, atol=1e-9):
        raise ValueError("invalid portfolio budget")
    return values


def _sector_keys(sectors):
    keys = tuple(sectors)
    if (not keys or len(set(keys)) != len(keys)
            or any(not isinstance(k, str) or not k.isidentifier()
                   or k in ASSETS or k in PRICES for k in keys)):
        raise ValueError("provide distinct sector identifiers, e.g. liquor, healthcare")
    return keys


def build_sector_rotation_signals(prices, base, sectors,
                                  cfg=SectorRotationConfig()):
    """Return causal targets and diagnostic columns; sector keys name price columns.

    A sector needs positive fast/slow relative momentum against dividend,
    positive slow absolute momentum, a rising price above its slow moving
    average and a fast cash hurdle. Missing warmup means no rotation.
    Top warnings block the entire tactical sector sleeve.
    """
    cfg.validate()
    keys = _sector_keys(sectors)
    _check_prices(prices, (*PRICES, *keys))
    if not prices.index.equals(base.index):
        raise ValueError("base signal date mismatch")
    _weights(base, TARGETS)
    if "market_warning" not in base or base.market_warning.isna().any():
        raise ValueError("explicit market_warning flag required")
    if not base.market_warning.isin([True, False]).all():
        raise ValueError("market_warning must be boolean")
    if cfg.warning_mode == "broad_panic_only" and ("market_regime" not in base or base.market_regime.isna().any()):
        raise ValueError("explicit broad market regime required")
    panic = (base.market_regime.eq("恐慌放量下跌") if "market_regime" in base
             else pd.Series(False, index=base.index))
    out = base.copy()
    for key in keys:
        out["target_" + key] = 0.
    cash = prices[PRICES[-1]]
    red = prices["red"]
    fast, slow = cfg.fast_weeks, cfg.slow_weeks
    red_weak = (red < red.rolling(slow).mean()) & (red.pct_change(slow, fill_method=None) < 0)
    eligible, scores = {}, {}
    for key in keys:
        p = prices[key]
        ratio = p / red
        ma = p.rolling(slow).mean()
        rel_fast = ratio.pct_change(fast, fill_method=None)
        rel_slow = ratio.pct_change(slow, fill_method=None)
        scores[key] = .5 * rel_fast + .5 * rel_slow
        eligible[key] = ((rel_fast > 0) & (rel_slow > 0)
                         & (p > ma) & (ma > ma.shift(1))
                         & (p.pct_change(slow, fill_method=None) > 0)
                         & (p.pct_change(fast, fill_method=None) >
                            cash.pct_change(fast, fill_method=None)))
        out["sector_score_" + key] = scores[key]
        out["sector_eligible_" + key] = eligible[key]
    winner = None
    choices, reasons = [], []
    for i, date in enumerate(prices.index):
        budget = min(cfg.sector_cap, max(0., float(base.target_red.iloc[i]) - cfg.dividend_floor))
        candidates = [k for k in keys if bool(eligible[k].iloc[i])]
        warning = bool(panic.iloc[i]) or (cfg.warning_mode == "all_warnings" and bool(base.market_warning.iloc[i]))
        if warning or budget <= 1e-12 or not candidates:
            winner = None
            if cfg.exit_to_cash and budget > 0 and bool(red_weak.iloc[i]):
                out.at[date, "target_red"] -= budget
                out.at[date, "target_money"] += budget
                reason = "weak dividend: tactical sleeve to cash"
            else:
                reason = "market warning" if warning else "no eligible sector or budget"
        else:
            best = max(candidates, key=lambda k: (float(scores[k].iloc[i]), k))
            if winner not in candidates or (
                float(scores[best].iloc[i]) - float(scores[winner].iloc[i]) > cfg.relative_margin
            ):
                winner = best
            out.at[date, "target_red"] -= budget
            out.at[date, "target_" + winner] = budget
            reason = "relative and absolute trend confirmed"
        choices.append(winner or "")
        reasons.append(reason)
    out["sector_selected"] = choices
    out["sector_reason"] = reasons
    _weights(out, (*TARGETS, *("target_" + k for k in keys)))
    return out


def replay_sector_rotation(closes, opens, signals, sectors,
                           cfg=SectorRotationConfig()):
    """Same execution model for baseline and candidate; prior-week signal at next open.

    First week holds money only. Turnover is two-sided absolute weight change.
    All open/close prices must share the same adjustment basis. No live fills,
    intraday stops, liquidity, tax, slippage or lot-size claims are made.
    """
    cfg.validate()
    keys = _sector_keys(sectors)
    assets = (*ASSETS, *keys)
    columns = (*PRICES, *keys)
    targets = tuple("target_" + k for k in assets)
    _check_prices(closes, columns)
    _check_prices(opens, columns)
    if not closes.index.equals(opens.index) or not closes.index.equals(signals.index):
        raise ValueError("close/open/signal dates must match")
    close = closes.loc[:, list(columns)].to_numpy(float)
    op = opens.loc[:, list(columns)].to_numpy(float)
    weights = _weights(signals, targets)
    fees = np.array([cfg.equity_fee, cfg.equity_fee, cfg.defensive_fee,
                     cfg.defensive_fee, cfg.money_fee, *([cfg.equity_fee] * len(keys))])
    holdings = np.zeros(len(assets))
    holdings[4] = 1.
    equity = [0, 1, *range(5, len(assets))]
    rows = []
    for i, date in enumerate(closes.index):
        cost = turnover = 0.
        urgent = False
        if i:
            holdings *= op[i] / close[i-1]
            gross = float(holdings.sum())
            current = holdings / gross
            desired = weights[i-1]
            urgent = any(current[k] - desired[k] > cfg.urgent_cut
                         or (desired[k] <= 1e-12 and current[k] > 1e-12)
                         for k in equity)
            trade = np.abs(current - desired)
            if urgent or float(trade.sum()) >= cfg.execution_deadband:
                turnover = float(trade.sum())
                cost = gross * float(trade @ fees)
                holdings = desired * (gross - cost)
            holdings *= close[i] / op[i]
        nav = float(holdings.sum())
        if not np.isfinite(nav) or nav <= 0:
            raise AssertionError("invalid NAV")
        rows.append({"nav": nav, "turnover": turnover, "fee": cost,
                     "risk_priority_exit": urgent,
                     "source_signal_week": closes.index[i-1] if i else pd.NaT,
                     **{"held_" + k: holdings[j]/nav for j,k in enumerate(assets)}})
    return pd.DataFrame(rows, index=closes.index)


def build_china_sector_research(prices, opens, market, us_prices, sectors,
                                cfg=SectorRotationConfig(),
                                base_cfg=ChinaPortfolioConfig()):
    """Compare the existing CN strategy and an opt-in overlay on identical dates."""
    keys = _sector_keys(sectors)
    _check_prices(prices, (*PRICES, *keys))
    _check_prices(opens, (*PRICES, *keys))
    if not prices.index.equals(opens.index):
        raise ValueError("close/open dates must match")
    _, base, _ = build_china_portfolio_weekly(prices, market, us_prices, base_cfg)
    candidate = build_sector_rotation_signals(prices, base, keys, cfg)
    baseline = base.copy()
    for key in keys:
        baseline["target_" + key] = 0.
    return {"baseline_signal": baseline, "candidate_signal": candidate,
            "baseline_ledger": replay_sector_rotation(prices, opens, baseline, keys, cfg),
            "candidate_ledger": replay_sector_rotation(prices, opens, candidate, keys, cfg)}
