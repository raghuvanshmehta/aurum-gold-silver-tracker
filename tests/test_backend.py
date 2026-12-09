import os
import pytest
import sqlite3
import tempfile
from gold_api import GoldAPIClient
import database
from rate_manager import RateManager

@pytest.fixture
def temp_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    database.init_db(path)
    yield path
    if os.path.exists(path):
        os.remove(path)

def test_database_persistence_across_restart(temp_db):
    test_payload = {
        "currency": "INR",
        "gold": {
            "24K": {"per_gram": 7500.0, "per_10g": 75000.0, "per_tola": 87478.5}
        },
        "silver": {
            "per_gram": 95.0, "per_10g": 950.0, "per_kg": 95000.0
        }
    }
    database.save_last_response(test_payload, temp_db)
    recovered = database.load_last_response(temp_db)
    assert recovered is not None
    assert recovered["gold"]["24K"]["per_gram"] == 7500.0
    assert recovered["silver"]["per_kg"] == 95000.0

def test_historical_snapshots_recording(temp_db):
    assert database.get_snapshot_count(temp_db) == 0

    snapshots = [
        {"timestamp": "2026-11-22T10:00:00Z", "metal": "XAU", "purity": "24K", "price_per_gram": 7500.0, "currency": "INR"},
        {"timestamp": "2026-11-22T10:00:00Z", "metal": "XAU", "purity": "22K", "price_per_gram": 6875.0, "currency": "INR"},
        {"timestamp": "2026-11-22T10:00:00Z", "metal": "XAG", "purity": "Standard", "price_per_gram": 95.0, "currency": "INR"}
    ]
    database.record_snapshots(snapshots, temp_db)
    assert database.get_snapshot_count(temp_db) == 3

    history_24k = database.get_historical_snapshots(metal="XAU", purity="24K", db_path=temp_db)
    assert len(history_24k) == 1
    assert history_24k[0]["price_per_gram"] == 7500.0

def test_rate_normalization_and_tola_calculation():
    # Test official goldApi.dev array schema: karats[].karat and karats[].gram
    karat_mock = {
        "updatedAt": "2026-11-22T14:30:00Z",
        "currency": "INR",
        "karats": [
            {"karat": "24K", "gram": 7600.0},
            {"karat": "22K", "gram": 6966.67},
            {"karat": "18K", "gram": 5700.0}
        ]
    }
    # Test official silver schema with 'gram'
    silver_mock = {
        "updatedAt": "2026-11-22T14:30:00Z",
        "currency": "INR",
        "gram": 94.5
    }

    normalized = GoldAPIClient.normalize_rates(karat_mock, silver_mock, currency="INR")
    
    assert "24K" in normalized["gold"]
    assert "22K" in normalized["gold"]
    assert "18K" in normalized["gold"]

    # Verify 1g, 10g, and 1 tola (11.6638g)
    assert normalized["gold"]["24K"]["per_gram"] == 7600.0
    assert normalized["gold"]["24K"]["per_10g"] == 76000.0
    expected_tola = round(7600.0 * 11.6638, 2)
    assert normalized["gold"]["24K"]["per_tola"] == expected_tola

    # Verify silver 1g, 10g, 1 tola, 1kg
    assert normalized["silver"]["per_gram"] == 94.5
    assert normalized["silver"]["per_10g"] == 945.0
    assert normalized["silver"]["per_tola"] == round(94.5 * 11.6638, 2)
    assert normalized["silver"]["per_kg"] == 94500.0

def test_silver_rate_not_divided_by_troy_ounce_when_unit_is_oz():
    """
    Regression test:
    Verify that when silver response contains both 'gram' and 'unit: oz' (where unit
    describes the troy ounce 'price' field), 'gram' is NOT divided by 31.1034768.
    """
    karat_mock = {
        "updatedAt": "2026-11-22T17:00:00Z",
        "currency": "INR",
        "karats": [{"karat": "24K", "gram": 7800.0}]
    }
    # Realistic live API payload where unit describes the spot ounce price
    silver_mock = {
        "updatedAt": "2026-11-22T17:00:00Z",
        "currency": "INR",
        "price": 3815.25,
        "unit": "oz",
        "gram": 122.66
    }

    normalized = GoldAPIClient.normalize_rates(karat_mock, silver_mock, currency="INR")
    silver = normalized["silver"]

    # Must be 122.66 directly, NOT 122.66 / 31.1034768 (~3.94)
    assert silver["per_gram"] == 122.66
    assert silver["per_10g"] == 1226.6
    assert silver["per_tola"] == round(122.66 * 11.6638, 2)
    assert silver["per_kg"] == 122660.0

def test_missing_api_key_raises_error():
    client = GoldAPIClient(api_key="")
    with pytest.raises(ValueError, match="GOLD_API_KEY is not configured"):
        client._headers()

def test_rate_manager_caching_and_quota_guard(temp_db, monkeypatch):
    mock_payload = {
        "currency": "INR",
        "updated_at": "2026-11-22T15:00:00Z",
        "gold": {"24K": {"per_gram": 7650.0, "per_10g": 76500.0, "per_tola": 89228.07}},
        "silver": {"per_gram": 95.0, "per_10g": 950.0, "per_tola": 1108.06, "per_kg": 95000.0},
        "attribution": {"provider": "goldApi.dev", "url": "https://goldapi.dev/"}
    }

    call_count = {"count": 0}

    def mock_fetch_all(self, currency="INR"):
        call_count["count"] += 1
        return mock_payload

    monkeypatch.setattr(GoldAPIClient, "fetch_all_rates", mock_fetch_all)

    manager = RateManager(api_key="test_key", cache_ttl=900, db_path=temp_db)

    # First fetch: calls API
    r1 = manager.get_rates(force=False)
    assert call_count["count"] == 1
    assert r1["cache_info"]["is_cached"] is False
    assert r1["cache_info"]["status"] == "fresh_api_response"

    # Immediate second fetch: returns cached response without calling API
    r2 = manager.get_rates(force=False)
    assert call_count["count"] == 1
    assert r2["cache_info"]["is_cached"] is True
    assert r2["cache_info"]["status"] == "fresh_cache"

    # Forced manual refresh while cache is still young: respects quota guard
    r3 = manager.get_rates(force=True)
    assert call_count["count"] == 1
    assert r3["cache_info"]["is_cached"] is True
    assert r3["cache_info"]["status"] == "rate_limited_cached"

    # Verify historical data flag
    hist = manager.get_history("XAU", "24K")
    assert hist["count"] == 1
    assert hist["has_sufficient_data"] is False  # requires >= 3 points
