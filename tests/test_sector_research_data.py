import json
import numpy as np
import pandas as pd
import pytest
from scripts.fetch_sector_research_data import aggregate_etfs, aggregate_tape, parse_sectors
from scripts.research_sector_rotation import annual_returns, holdout, metrics, verify_manifest


def test_aggregation_uses_first_open_last_close_and_rejects_missing():
    idx = pd.DatetimeIndex(["2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05",
                            "2024-01-08", "2024-01-09"])
    raw = pd.DataFrame({"open": np.arange(6)+100., "close": np.arange(6)+102.}, index=idx)
    close, op = aggregate_etfs({"liquor": raw}, idx)
    assert op.liquor.tolist() == [100., 104.]
    assert close.liquor.tolist() == [105., 107.]
    with pytest.raises(ValueError, match="expected session"):
        aggregate_etfs({"liquor": raw.drop(idx[0])}, idx)
    tape = aggregate_tape({"market": raw.assign(turnover=2e8)}, idx)
    assert tape.market_turn_100m.tolist() == [2., 2.]


def test_sector_registry_rejects_duplicates_and_live_assets():
    assert parse_sectors(["liquor=512690.SH"]) == {"liquor": "512690.SH"}
    for values in (["red=512690.SH"], ["liquor=515180.SH"],
                   ["liquor=512690.SH", "other=512690.SH"]):
        with pytest.raises(ValueError):
            parse_sectors(values)


def test_holdout_includes_first_unseen_return_not_prior_fee():
    idx = pd.date_range("2023-01-02", periods=70, freq="W-MON")
    nav = np.ones(70)
    nav[55:] = 1.10
    ledger = pd.DataFrame({"nav": nav, "turnover": .1, "fee": .001}, index=idx)
    result = holdout(ledger, idx[55])
    assert result["total_return"] == pytest.approx(.10)
    assert result["fees_in_initial_nav_units"] == pytest.approx(.015)
    assert metrics(ledger)["max_drawdown"] == 0
    assert annual_returns(ledger)["2024"] == pytest.approx(.10)
    with pytest.raises(ValueError, match="holdout"):
        holdout(ledger, idx[65])


def test_manifest_detects_modified_csv(tmp_path):
    import hashlib
    files = {}
    hashes = {}
    for key in ("closes", "opens", "market", "us"):
        file = tmp_path / (key + ".csv")
        file.write_text(key)
        files[key] = file
        hashes[file.name] = hashlib.sha256(file.read_bytes()).hexdigest()
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"sha256": hashes}))
    assert verify_manifest(manifest, files)["sha256"] == hashes
    files["closes"].write_text("modified")
    with pytest.raises(ValueError, match="checksum"):
        verify_manifest(manifest, files)
