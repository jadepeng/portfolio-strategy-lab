"""Offline comparison: python -m scripts.research_sector_rotation --help."""
import argparse
from pathlib import Path
import json
import numpy as np
import pandas as pd
from strategy_core.api import build_china_sector_research, load_weekly, load_us_prices


def read_prices(path):
    return pd.read_csv(path, parse_dates=["week_start"]).set_index("week_start")


def metrics(ledger):
    nav = ledger.nav
    years = (nav.index[-1] - nav.index[0]).days / 365.25
    returns = nav.pct_change().dropna()
    return {"total_return": float(nav.iloc[-1] / nav.iloc[0] - 1),
            "annualized_return": float((nav.iloc[-1] / nav.iloc[0]) ** (1 / years) - 1) if years > 0 else None,
            "max_drawdown": float((nav / nav.cummax() - 1).min()),
            "annualized_volatility": float(returns.std() * np.sqrt(52)) if len(returns) > 1 else None,
            "two_sided_turnover": float(ledger.turnover.sum()),
            "fees_in_initial_nav_units": float(ledger.fee.sum())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--closes", required=True)
    parser.add_argument("--opens", required=True)
    parser.add_argument("--sectors", nargs="+", required=True)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--market", help="Optional weekly market tape CSV (week_start index)")
    parser.add_argument("--us", help="Optional weekly US prices CSV (week_start index)")
    args = parser.parse_args()
    result = build_china_sector_research(
        read_prices(args.closes), read_prices(args.opens),
        read_prices(args.market) if args.market else load_weekly(),
        read_prices(args.us) if args.us else load_us_prices(),
        args.sectors)
    args.out.mkdir(parents=True, exist_ok=True)
    for name, frame in result.items():
        frame.to_csv(args.out / (name + ".csv"))
    report = {name: metrics(frame) for name, frame in result.items()
              if name.endswith("_ledger")}
    (args.out / "metrics.json").write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
