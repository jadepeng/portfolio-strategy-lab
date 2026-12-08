"""Offline comparison: python -m scripts.research_sector_rotation --help."""
import argparse
from dataclasses import replace
import hashlib
from pathlib import Path
import json
import numpy as np
import pandas as pd
from strategy_core.api import build_china_sector_research, load_weekly, load_us_prices, SectorRotationConfig


def read_prices(path):
    return pd.read_csv(path, parse_dates=["week_start"]).set_index("week_start")


def metrics(ledger):
    nav = ledger.nav
    years = (nav.index[-1] - nav.index[0]).days / 365.25
    returns = nav.pct_change().dropna()
    drawdown = float((nav / nav.cummax() - 1).min())
    annualized = float((nav.iloc[-1] / nav.iloc[0]) ** (1 / years) - 1) if years > 0 else None
    vol = float(returns.std() * np.sqrt(52)) if len(returns) > 1 else None
    return {"total_return": float(nav.iloc[-1] / nav.iloc[0] - 1),
            "annualized_return": annualized,
            "max_drawdown": drawdown,
            "annualized_volatility": vol,
            "calmar": annualized / abs(drawdown) if annualized is not None and drawdown < 0 else None,
            "sharpe_zero_rf": float(returns.mean() / returns.std() * np.sqrt(52)) if vol and vol > 0 else None,
            "two_sided_turnover": float(ledger.turnover.sum()),
            "fees_in_initial_nav_units": float(ledger.fee.sum())}


def annual_returns(ledger):
    nav = ledger.nav
    end = nav.groupby(nav.index.year).last()
    starts = end.shift(1)
    starts.iloc[0] = nav.iloc[0]
    return {str(k): float(v) for k,v in (end / starts - 1).items()}


def holdout(ledger, split):
    # Include the last pre-holdout mark so the first unseen weekly return is counted.
    prior = ledger.loc[ledger.index < split]
    unseen = ledger.loc[ledger.index >= split]
    if len(prior) < 52 or len(unseen) < 13:
        raise ValueError("holdout requires >=52 training and >=13 evaluation weeks")
    segment = pd.concat([prior.tail(1), unseen]).copy()
    segment.loc[segment.index[0], ["fee", "turnover"]] = 0.
    scale = float(segment.nav.iloc[0])
    segment["nav"] /= scale
    segment["fee"] /= scale
    return metrics(segment)


def verify_manifest(path, inputs):
    doc = json.loads(path.read_text(encoding="utf-8"))
    for name, source in inputs.items():
        if source is None:
            raise ValueError("manifest requires all four CSV inputs")
        expected = doc["sha256"][name + ".csv"]
        if hashlib.sha256(Path(source).read_bytes()).hexdigest() != expected:
            raise ValueError("input checksum mismatch: " + name)
    return doc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--closes", required=True)
    parser.add_argument("--opens", required=True)
    parser.add_argument("--sectors", nargs="+", required=True)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--market", help="Optional weekly market tape CSV (week_start index)")
    parser.add_argument("--us", help="Optional weekly US prices CSV (week_start index)")
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--holdout-start", required=True, help="Predeclared evaluation start date")
    parser.add_argument("--sensitivity", action="store_true", help="Report fixed parameter and fee scenarios; never choose winner on holdout")
    args = parser.parse_args()
    split = pd.Timestamp(args.holdout_start)
    inputs = {"closes": args.closes, "opens": args.opens, "market": args.market, "us": args.us}
    provenance = verify_manifest(args.manifest, inputs) if args.manifest else None
    closes, opens = read_prices(args.closes), read_prices(args.opens)
    market = read_prices(args.market) if args.market else load_weekly()
    us = read_prices(args.us) if args.us else load_us_prices()
    if len(closes.loc[closes.index < split]) < 52 or len(closes.loc[closes.index >= split]) < 13:
        raise ValueError("holdout requires >=52 training and >=13 evaluation weeks")
    cfg = SectorRotationConfig()
    result = build_china_sector_research(
        closes, opens, market, us, args.sectors, cfg)
    args.out.mkdir(parents=True, exist_ok=True)
    for name, frame in result.items():
        frame.to_csv(args.out / (name + ".csv"))
    report = {"holdout_start": str(split.date()), "provenance": provenance,
              "input_sha256": {k: hashlib.sha256(Path(v).read_bytes()).hexdigest() for k,v in inputs.items() if v},
              "models": {name: {"full": metrics(frame), "annual": annual_returns(frame),
                                "holdout": holdout(frame, split)}
                         for name, frame in result.items() if name.endswith("_ledger")}}
    if args.sensitivity:
        scenarios = {"shorter": replace(cfg, fast_weeks=3, slow_weeks=10),
                     "longer": replace(cfg, fast_weeks=6, slow_weeks=16),
                     "lower_cap": replace(cfg, sector_cap=.10),
                     "broad_panic_only": replace(cfg, warning_mode="broad_panic_only"),
                     "double_fee": replace(cfg, equity_fee=cfg.equity_fee*2, defensive_fee=cfg.defensive_fee*2, money_fee=cfg.money_fee*2)}
        report["sensitivity"] = {}
        for name, scenario in scenarios.items():
            comparison = build_china_sector_research(closes, opens, market, us, args.sectors, scenario)
            report["sensitivity"][name] = {k: holdout(v, split) for k,v in comparison.items() if k.endswith("_ledger")}
    (args.out / "metrics.json").write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
