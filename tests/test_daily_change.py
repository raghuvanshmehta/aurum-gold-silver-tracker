import os
import tempfile
import pytest
from datetime import datetime, timezone
import database
from rate_manager import RateManager, compute_daily_change
from gold_api import GoldAPIClient
from app import create_app

@pytest.fixture
def temp_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    database.init_db(path)
    yield path
    if os.path.exists(path):
        os.remove(path)

# 1. Calculation Unit Tests
def test_positive_price_change():
    prev_snapshot = {"timestamp": "2026-11-21T18:00:00Z", "price_per_gram": 7600.0}
    current_price = 7800.0
    res = compute_daily_change(current_price, prev_snapshot)
    assert res["has_change"] is True
    assert res["diff"] == 200.0
    assert res["percent"] == 2.63
    assert res["previous_price"] == 7600.0
    assert res["previous_date"] == "2026-11-21"
    assert res["message"] is None

def test_negative_price_change():
    prev_snapshot = {"timestamp": "2026-11-21T18:00:00Z", "price_per_gram": 7600.0}
    current_price = 7500.0
    res = compute_daily_change(current_price, prev_snapshot)
    assert res["has_change"] is True
    assert res["diff"] == -100.0
    assert res["percent"] == -1.32
    assert res["previous_price"] == 7600.0

def test_no_price_change():
    prev_snapshot = {"timestamp": "2026-11-21T18:00:00Z", "price_per_gram": 7600.0}
    current_price = 7600.0
    res = compute_daily_change(current_price, prev_snapshot)
    assert res["has_change"] is True
    assert res["diff"] == 0.0
    assert res["percent"] == 0.0

def test_missing_previous_day_snapshot():
    res = compute_daily_change(7600.0, None)
    assert res["has_change"] is False
    assert res["diff"] is None
    assert res["percent"] is None
    assert res["message"] == "Daily change will appear once sufficient history is available."

def test_zero_and_negative_previous_price():
    # Zero price must not raise ZeroDivisionError
    res_zero = compute_daily_change(7600.0, {"timestamp": "2026-11-21T10:00:00Z", "price_per_gram": 0.0})
    assert res_zero["has_change"] is False
    assert res_zero["percent"] is None

    res_neg = compute_daily_change(7600.0, {"timestamp": "2026-11-21T10:00:00Z", "price_per_gram": -50.0})
    assert res_neg["has_change"] is False

# 2. Database Snapshot Filtering Tests
def test_intraday_snapshot_not_treated_as_previous_day(temp_db):
    # Two snapshots on the same day (2026-11-22)
    snapshots = [
        {"timestamp": "2026-11-22T08:00:00Z", "metal": "XAU", "purity": "24K", "price_per_gram": 7700.0, "currency": "INR"},
        {"timestamp": "2026-11-22T10:00:00Z", "metal": "XAU", "purity": "24K", "price_per_gram": 7750.0, "currency": "INR"}
    ]
    database.record_snapshots(snapshots, temp_db)

    # Current time is later on the same day: must NOT pick 08:00 snapshot as yesterday
    prev = database.get_previous_day_snapshot(metal="XAU", purity="24K", current_timestamp="2026-11-22T12:00:00Z", db_path=temp_db)
    assert prev is None

def test_previous_calendar_day_selection(temp_db):
    snapshots = [
        {"timestamp": "2026-11-20T10:00:00Z", "metal": "XAU", "purity": "24K", "price_per_gram": 7500.0, "currency": "INR"},
        {"timestamp": "2026-11-21T09:00:00Z", "metal": "XAU", "purity": "24K", "price_per_gram": 7600.0, "currency": "INR"},
        {"timestamp": "2026-11-21T18:00:00Z", "metal": "XAU", "purity": "24K", "price_per_gram": 7620.0, "currency": "INR"},
        {"timestamp": "2026-11-22T08:00:00Z", "metal": "XAU", "purity": "24K", "price_per_gram": 7700.0, "currency": "INR"}
    ]
    database.record_snapshots(snapshots, temp_db)

    # For 2026-11-22, the latest snapshot from previous days is 2026-11-21T18:00:00Z (7620.0)
    prev = database.get_previous_day_snapshot(metal="XAU", purity="24K", current_timestamp="2026-11-22T12:00:00Z", db_path=temp_db)
    assert prev is not None
    assert prev["timestamp"] == "2026-11-21T18:00:00Z"
    assert prev["price_per_gram"] == 7620.0

def test_missing_yesterday_with_older_snapshot_shows_no_change(temp_db):
    """
    Requirement: If yesterday's snapshot is unavailable, return has_change: false
    and the existing insufficient-history message. Never fall back to an older date (e.g. 2 days ago).
    """
    # Snapshot from 2 days ago (2026-11-20), but NO snapshot for yesterday (2026-11-21)
    two_days_ago_snapshot = [
        {"timestamp": "2026-11-20T18:00:00Z", "metal": "XAU", "purity": "24K", "price_per_gram": 7500.0, "currency": "INR"}
    ]
    database.record_snapshots(two_days_ago_snapshot, temp_db)

    # Current rate is for 2026-11-22: must return None rather than falling back to 2026-11-20
    prev = database.get_previous_day_snapshot(metal="XAU", purity="24K", current_timestamp="2026-11-22T10:00:00Z", db_path=temp_db)
    assert prev is None

    res = compute_daily_change(7800.0, prev)
    assert res["has_change"] is False
    assert res["diff"] is None
    assert res["percent"] is None
    assert res["message"] == "Daily change will appear once sufficient history is available."

# 3. Gold Purities & Silver Separate Comparison Integration Tests
def test_gold_and_silver_comparisons_integration(temp_db, monkeypatch):
    # Populate yesterday's snapshots in SQLite
    yesterday_snapshots = [
        {"timestamp": "2026-11-21T18:00:00Z", "metal": "XAU", "purity": "24K", "price_per_gram": 7600.0, "currency": "INR"},
        {"timestamp": "2026-11-21T18:00:00Z", "metal": "XAU", "purity": "22K", "price_per_gram": 6960.0, "currency": "INR"},
        {"timestamp": "2026-11-21T18:00:00Z", "metal": "XAU", "purity": "18K", "price_per_gram": 5700.0, "currency": "INR"},
        {"timestamp": "2026-11-21T18:00:00Z", "metal": "XAG", "purity": "Standard", "price_per_gram": 94.0, "currency": "INR"}
    ]
    database.record_snapshots(yesterday_snapshots, temp_db)

    # Today's mocked fresh response (2026-11-22)
    today_payload = {
        "currency": "INR",
        "updated_at": "2026-11-22T10:00:00Z",
        "gold": {
            "24K": {"per_gram": 7800.0, "per_10g": 78000.0, "per_tola": 90977.64},  # +200 (+2.63%)
            "22K": {"per_gram": 6900.0, "per_10g": 69000.0, "per_tola": 80480.22},  # -60 (-0.86%)
            "18K": {"per_gram": 5700.0, "per_10g": 57000.0, "per_tola": 66483.66}   # 0 (0.00%)
        },
        "silver": {
            "per_gram": 96.0,  # +2.0 (+2.13%)
            "per_10g": 960.0,
            "per_tola": 1119.72,
            "per_kg": 96000.0
        },
        "attribution": {"provider": "goldApi.dev", "url": "https://goldapi.dev/"}
    }

    def mock_fetch(self, currency="INR"):
        return dict(today_payload)

    monkeypatch.setattr(GoldAPIClient, "fetch_all_rates", mock_fetch)

    manager = RateManager(api_key="test_key", cache_ttl=900, db_path=temp_db)
    rates = manager.get_rates(force=True)

    # Verify 24K Gold change (+200, +2.63%)
    g24 = rates["gold"]["24K"]["daily_change"]
    assert g24["has_change"] is True
    assert g24["diff"] == 200.0
    assert g24["percent"] == 2.63
    assert g24["previous_price"] == 7600.0

    # Verify 22K Gold change (-60, -0.86%)
    g22 = rates["gold"]["22K"]["daily_change"]
    assert g22["has_change"] is True
    assert g22["diff"] == -60.0
    assert g22["percent"] == -0.86
    assert g22["previous_price"] == 6960.0

    # Verify 18K Gold change (0, 0.0%)
    g18 = rates["gold"]["18K"]["daily_change"]
    assert g18["has_change"] is True
    assert g18["diff"] == 0.0
    assert g18["percent"] == 0.0

    # Verify Silver change (+2.0, +2.13%)
    sil = rates["silver"]["daily_change"]
    assert sil["has_change"] is True
    assert sil["diff"] == 2.0
    assert sil["percent"] == 2.13
    assert sil["previous_price"] == 94.0

    # Verify top-level daily_change field
    assert "daily_change" in rates
    assert rates["daily_change"]["24K"]["diff"] == 200.0
    assert rates["daily_change"]["silver"]["diff"] == 2.0

def test_api_route_serves_daily_change(temp_db, monkeypatch):
    # Insert yesterday's snapshot
    database.record_snapshots([
        {"timestamp": "2026-11-21T12:00:00Z", "metal": "XAU", "purity": "24K", "price_per_gram": 7700.0, "currency": "INR"}
    ], temp_db)

    def mock_fetch(self, currency="INR"):
        return {
            "currency": "INR",
            "updated_at": "2026-11-22T10:00:00Z",
            "gold": {"24K": {"per_gram": 7750.0, "per_10g": 77500.0, "per_tola": 90394.45}},
            "silver": {"per_gram": 95.0, "per_10g": 950.0, "per_tola": 1108.06, "per_kg": 95000.0},
            "attribution": {"provider": "goldApi.dev", "url": "https://goldapi.dev/"}
        }

    monkeypatch.setattr(GoldAPIClient, "fetch_all_rates", mock_fetch)

    app = create_app(api_key="valid_key", cache_ttl=900, db_path=temp_db)
    with app.test_client() as c:
        res = c.get("/api/rates")
        assert res.status_code == 200
        data = res.get_json()["data"]

        assert "daily_change" in data
        assert data["gold"]["24K"]["daily_change"]["has_change"] is True
        assert data["gold"]["24K"]["daily_change"]["diff"] == 50.0
        assert data["gold"]["24K"]["daily_change"]["percent"] == 0.65

        # Silver had no previous day snapshot in this test
        assert data["silver"]["daily_change"]["has_change"] is False
        assert data["silver"]["daily_change"]["message"] == "Daily change will appear once sufficient history is available."
