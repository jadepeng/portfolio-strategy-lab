"""Build auditable research CSVs from public adjusted daily ETF history.

No modifications to the live symbol registry. Network access is required.
Run with python -m scripts.fetch_sector_research_data --help.
"""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from live.efinance_provider import EfinanceProvider, eastmoney_frame
from live.market import MarketClock, SYMBOLS, ZONES, collect, utc_now, validate_frame
from strategy_core.baselines.multi_asset import PRICES

DEFAULT_SECTORS = {"liquor": "512690.SH", "healthcare": "512170.SH", "bank": "512800.SH"}
TAPE_KEYS = ("market", "tech", "star", "red")
US_KEYS = ("QQQ", "BIL", "SPY", "SMH", "RSP")


def week_label(date):
    return pd.Timestamp(date).to_period("W-SUN").start_time


def strict_weekly(frames, sessions):
    """Require every expected exchange session; do not shift open or fill gaps."""
    sessions = pd.DatetimeIndex(sessions)
    if (sessions.empty or sessions.has_duplicates or not sessions.is_monotonic_increasing
            or sessions.tz is not None or not sessions.equals(sessions.normalize())):
        raise ValueError("invalid expected sessions")
    result = {}
    for key, frame in frames.items():
        if (frame.index.tz is not None or not frame.index.equals(frame.index.normalize())
                or frame.index.has_duplicates or not frame.index.is_monotonic_increasing):
            raise ValueError("invalid daily labels: " + key)
        part = frame.reindex(sessions)
        values = part.to_numpy(float)
        if not np.isfinite(values).all() or (values <= 0).any():
            raise ValueError("missing or invalid expected session: " + key)
        result[key] = part
    labels = sessions.to_period("W-SUN").start_time
    return result, labels


def sessions_for(clock, region, start, end):
    cal = clock.calendars.get(region)
    if cal is None:
        raise ValueError("verified exchange calendar required: " + region)
    sessions = pd.DatetimeIndex(cal.sessions_in_range(start, end + pd.Timedelta(days=4)))
    if sessions.tz is not None:
        sessions = sessions.tz_localize(None)
    if sessions.empty:
        raise ValueError("empty session calendar: " + region)
    return sessions


def common_start(frames, requested):
    # A listing or provider coverage beginning mid-week cannot supply its open.
    first = max([pd.Timestamp(requested), *(f.index[0] for f in frames.values())])
    week = week_label(first)
    return week if first == week else week + pd.Timedelta(weeks=1)


def aggregate_etfs(frames, sessions):
    daily, labels = strict_weekly(frames, sessions)
    closes = pd.DataFrame({k: f.close.groupby(labels).last() for k, f in daily.items()})
    opens = pd.DataFrame({k: f.open.groupby(labels).first() for k, f in daily.items()})
    closes.index.name = opens.index.name = "week_start"
    return closes, opens


def aggregate_tape(frames, sessions):
    daily, labels = strict_weekly(frames, sessions)
    tape = pd.DataFrame({k + "_turn_100m": f.turnover.groupby(labels).mean() / 1e8
                         for k, f in daily.items()})
    tape["market_close"] = daily["market"].close.groupby(labels).last()
    tape.index.name = "week_start"
    return tape


def parse_sectors(values):
    sectors = {}
    for entry in values:
        key, sep, symbol = entry.partition("=")
        if (not sep or not key.isidentifier() or key in (*PRICES, "bond", "gold", "money")
                or key in sectors or not symbol.endswith((".SH", ".SZ"))
                or len(symbol.split(".")[0]) != 6 or not symbol.split(".")[0].isdigit()
                or symbol in sectors.values() or symbol in SYMBOLS):
            raise ValueError("invalid or duplicate sector mapping: " + entry)
        sectors[key] = symbol
    if not sectors:
        raise ValueError("at least one sector required")
    return sectors


def build_bundle(start, asof, sectors, provider=None, clock=None):
    provider = provider or EfinanceProvider()
    clock = clock or MarketClock()
    asof = pd.Timestamp(asof)
    if asof.tzinfo is None:
        raise ValueError("asof must contain timezone")
    asof = asof.tz_convert("UTC")
    if asof > utc_now():
        raise ValueError("asof cannot be in the future")
    start = pd.Timestamp(start)
    if start.tzinfo is not None or start != start.normalize():
        raise ValueError("start must be a date")
    registry = {key: symbol for symbol, (_, region, key, _) in SYMBOLS.items() if region == "CN"}
    registry.update(sectors)
    if len(registry) != len(PRICES) + len(sectors):
        raise ValueError("sector registry collision")
    if not {"CN", "US"}.issubset(clock.calendars):
        raise ValueError("verified CN and US exchange calendars required")
    end = min(clock.latest_week("CN", asof), clock.latest_week("US", asof))
    def cn_one(key):
        symbol = registry[key]
        code, suffix = symbol.split(".")
        secid = ("1." if suffix == "SH" else "0.") + code
        raw = provider.ef.stock.get_quote_history(
            secid, beg=start.strftime("%Y%m%d"),
            end=asof.tz_convert(ZONES["CN"]).strftime("%Y%m%d"),
            klt=101, fqt=1, quote_id_mode=True)
        return clock.complete_daily(eastmoney_frame(raw, code=code), "CN", asof)[["open", "close"]]

    def us_one(key):
        raw = provider.history(key + ".US", adjusted=True)
        return clock.complete_daily(validate_frame(raw), "US", asof)[["open", "close"]]

    cn, cn_errors = collect(registry, cn_one)
    us, us_errors = collect(US_KEYS, us_one)
    if cn_errors or us_errors:
        raise ValueError("history unavailable: " + ", ".join([*cn_errors, *us_errors]))
    if any(f.empty for f in (*cn.values(), *us.values())):
        raise ValueError("empty adjusted history")
    tape = {k: f[["close", "turnover"]] for k, f in provider.tape().items()}
    if set(tape) != set(TAPE_KEYS):
        raise ValueError("incomplete index tape")
    if any(f.empty for f in tape.values()):
        raise ValueError("empty index tape")
    # Start all CN assets and market tape at a common complete week.
    first = common_start({**cn, **{"tape_" + k: f for k,f in tape.items()}}, start)
    # US needs prior observations for the existing lagged risk overlay.
    us_first = common_start(us, min(start, first - pd.Timedelta(weeks=52)))
    cn_sessions = sessions_for(clock, "CN", first, end)
    us_sessions = sessions_for(clock, "US", us_first, end)
    closes, opens = aggregate_etfs(cn, cn_sessions)
    us_closes, _ = aggregate_etfs(us, us_sessions)
    weekly_tape = aggregate_tape(tape, cn_sessions)
    if len(closes) < 104 or len(us_closes) < 104:
        raise ValueError("at least 104 complete weeks required for research")
    if not closes.index.equals(weekly_tape.index) or closes.index[-1] > us_closes.index[-1]:
        raise ValueError("inconsistent weekly coverage")
    frames = {"closes": closes, "opens": opens, "market": weekly_tape, "us": us_closes}
    meta = {"asof": asof.isoformat(), "retrieved_at": utc_now().isoformat(),
            "requested_start": str(start.date()), "common_start": str(first.date()),
            "last_complete_week": str(end.date()), "cn_symbols": registry,
            "us_symbols": list(US_KEYS), "cn_source": "efinance / Eastmoney forward adjusted",
            "us_source": "Yahoo Finance auto_adjust",
            "index_source": "Eastmoney index turnover (not whole-market stock-level crowding)",
            "price_basis": "provider-adjusted retrospective OHLC; not point-in-time archive",
            "calendar": "XSHG/XNYS", "coverage": {k: len(v) for k,v in frames.items()}}
    return frames, meta


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--start", default="2020-01-06")
    p.add_argument("--asof", default=None, help="ISO timestamp with timezone, default now")
    p.add_argument("--sector", action="append", help="key=ETF code, repeatable")
    p.add_argument("--out", required=True, type=Path)
    args = p.parse_args()
    sectors = parse_sectors(args.sector) if args.sector else DEFAULT_SECTORS
    frames, meta = build_bundle(args.start, args.asof or utc_now(), sectors)
    # Only write after every feed passed validation.
    args.out.mkdir(parents=True, exist_ok=True)
    hashes = {}
    for key, frame in frames.items():
        path = args.out / (key + ".csv")
        frame.to_csv(path)
        hashes[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    meta["sha256"] = hashes
    (args.out / "manifest.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(meta, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
