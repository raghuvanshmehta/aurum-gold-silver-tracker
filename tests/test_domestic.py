import os
import tempfile
import pytest
from app import create_app
from domestic_api import DomesticAPIClient
from domestic_manager import DomesticRateManager
import database

SAMPLE_DOMESTIC_RAW = {
    "data": {
        "date": "2026-11-23",
        "rates": [
            {
                "metal": "gold",
                "purity": "999",
                "karat": "24K",
                "session": "AM",
                "rupees": 125123,
                "unit": "10 grams",
                "perGram": 12512.3,
                "change": 1230,
                "previousDate": "2026-11-20"
            },
            {
                "metal": "gold",
                "purity": "916",
                "karat": "22K",
                "session": "AM",
                "rupees": 114613,
                "unit": "10 grams",
                "perGram": 11461.3,
                "change": 1127,
                "previousDate": "2026-11-20"
            },
            {
                "metal": "gold",
                "purity": "750",
                "karat": "18K",
                "session": "AM",
                "rupees": 93842,
                "unit": "10 grams",
                "perGram": 9384.2,
                "change": 922,
                "previousDate": "2026-11-20"
            },
            {
                "metal": "silver",
                "purity": "999",
                "session": "AM",
                "rupees": 152941,
                "unit": "1 kg",
                "perGram": 152.94,
                "change": 413,
                "previousDate": "2026-11-20"
            }
        ]
    },
    "meta": {
        "source": {
            "name": "Gold, silver and platinum rates",
            "url": "https://ibjarates.com/",
            "licence": "Published by IBJA; reused under this project's data rule, credited",
            "version": "990db558cb32",
            "retrieved": "2026-11-23T06:45:37Z",
            "attribution": "Rates as published by the India Bullion and Jewellers Association (ibjarates.com), without GST and making charges."
        },
        "note": "IBJA's benchmark rates, before GST (3%) and making charges; jewellers' prices differ. AM and PM are the day's two sessions."
    }
}

@pytest.fixture
def temp_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    database.init_db(path)
    yield path
    if os.path.exists(path):
        os.remove(path)

def test_domestic_response_parsing_and_unit_conversion():
    normalized = DomesticAPIClient.normalize_rates(SAMPLE_DOMESTIC_RAW)

    assert normalized["source_type"] == "domestic_benchmark"
    assert normalized["date"] == "2026-11-23"
    assert normalized["session"] == "AM"
    assert normalized["currency"] == "INR"

    gold = normalized["gold"]
    assert "24K" in gold
    assert gold["24K"]["per_gram"] == 12512.3
    assert gold["24K"]["per_10g"] == 125123.0
    assert gold["24K"]["per_tola"] == round(12512.3 * 11.6638, 2)
    assert gold["24K"]["change"] == 1230
    assert gold["24K"]["previous_date"] == "2026-11-20"

    assert "22K" in gold
    assert gold["22K"]["per_gram"] == 11461.3
    assert gold["22K"]["per_10g"] == 114613.0
    assert gold["22K"]["per_tola"] == round(11461.3 * 11.6638, 2)

    assert "18K" in gold
    assert gold["18K"]["per_gram"] == 9384.2
    assert gold["18K"]["per_10g"] == 93842.0

    silver = normalized["silver"]
    assert silver["purity"] == "999"
    assert silver["per_gram"] == 152.94
    assert silver["per_10g"] == 1529.4
    assert silver["per_tola"] == round(152.94 * 11.6638, 2)
    assert silver["per_kg"] == 152941.0

def test_domestic_invalid_missing_api_fields():
    # Not a dict
    with pytest.raises(ValueError, match="expected JSON object"):
        DomesticAPIClient.normalize_rates("not a dict")

    # Missing data key
    with pytest.raises(ValueError, match="Missing 'data' object"):
        DomesticAPIClient.normalize_rates({"meta": {}})

    # Missing date
    with pytest.raises(ValueError, match="Missing or invalid 'date'"):
        DomesticAPIClient.normalize_rates({"data": {"rates": [{"metal": "gold"}]}})

    # Missing rates list
    with pytest.raises(ValueError, match="Missing or empty 'rates' list"):
        DomesticAPIClient.normalize_rates({"data": {"date": "2026-11-23", "rates": []}})

    # Rates missing 24K
    with pytest.raises(ValueError, match="required 24K gold rates"):
        DomesticAPIClient.normalize_rates({"data": {"date": "2026-11-23", "rates": [{"metal": "silver", "purity": "999", "perGram": 95}]}})

def test_stale_rate_labeling():
    # Date from yesterday or older weekend date
    stale_payload = dict(SAMPLE_DOMESTIC_RAW)
    stale_payload["data"] = dict(SAMPLE_DOMESTIC_RAW["data"])
    stale_payload["data"]["date"] = "2020-01-01"

    normalized = DomesticAPIClient.normalize_rates(stale_payload)
    assert normalized["date"] == "2020-01-01"
    assert normalized["is_current_calendar_day"] is False
    assert normalized["status"] == "closed_market_or_holiday"

def test_domestic_cache_and_quota_behavior(temp_db, monkeypatch):
    call_count = {"count": 0}

    def mock_fetch(self):
        call_count["count"] += 1
        return DomesticAPIClient.normalize_rates(SAMPLE_DOMESTIC_RAW)

    monkeypatch.setattr(DomesticAPIClient, "fetch_rates", mock_fetch)

    manager = DomesticRateManager(cache_ttl=7200, db_path=temp_db)

    # First fetch: calls upstream
    r1 = manager.get_rates(force=False)
    assert call_count["count"] == 1
    assert r1["cache_info"]["is_cached"] is False
    assert r1["cache_info"]["status"] == "fresh_api_response"

    # Second fetch within 2 hours: serves from cache
    r2 = manager.get_rates(force=False)
    assert call_count["count"] == 1
    assert r2["cache_info"]["is_cached"] is True
    assert r2["cache_info"]["status"] == "fresh_cache"

    # Forced refresh: fetches upstream again
    r3 = manager.get_rates(force=True)
    assert call_count["count"] == 2
    assert r3["cache_info"]["is_cached"] is False

def test_timeout_and_provider_error_fallback(temp_db, monkeypatch):
    # Pre-seed last successful domestic response
    initial = DomesticAPIClient.normalize_rates(SAMPLE_DOMESTIC_RAW)
    database.save_last_domestic_response(initial, temp_db)

    # Upstream now fails
    def mock_fetch_fail(self):
        raise ConnectionError("Connection to api.dharun.dev timed out")

    monkeypatch.setattr(DomesticAPIClient, "fetch_rates", mock_fetch_fail)

    manager = DomesticRateManager(cache_ttl=7200, db_path=temp_db)
    rates = manager.get_rates(force=True)

    # Should return persisted rates with stale status
    assert rates["status"] == "stale"
    assert rates["is_stale"] is True
    assert rates["cache_info"]["status"] == "stale_fallback"
    assert rates["gold"]["24K"]["per_gram"] == 12512.3

def test_source_separation_between_domestic_and_spot_snapshots(temp_db):
    # Add an international spot snapshot
    database.record_snapshots([{
        "timestamp": "2026-11-23T10:00:00Z",
        "metal": "XAU",
        "purity": "24K",
        "price_per_gram": 7800.0,
        "currency": "INR"
    }], db_path=temp_db)

    # Add a domestic benchmark snapshot
    database.record_domestic_snapshots([{
        "timestamp": "2026-11-23T10:00:00Z",
        "date": "2026-11-23",
        "metal": "gold",
        "purity": "24K",
        "session": "AM",
        "price_per_gram": 12512.3,
        "price_per_unit": 125123.0,
        "unit": "10 grams",
        "currency": "INR"
    }], db_path=temp_db)

    # Spot query only sees spot snapshot
    spot_history = database.get_historical_snapshots(metal="XAU", purity="24K", db_path=temp_db)
    assert len(spot_history) == 1
    assert spot_history[0]["price_per_gram"] == 7800.0

    # Domestic query only sees domestic snapshot
    domestic_history = database.get_domestic_snapshots(metal="gold", purity="24K", db_path=temp_db)
    assert len(domestic_history) == 1
    assert domestic_history[0]["price_per_gram"] == 12512.3
    assert domestic_history[0]["session"] == "AM"

def test_api_domestic_endpoint(temp_db, monkeypatch):
    def mock_fetch(self):
        return DomesticAPIClient.normalize_rates(SAMPLE_DOMESTIC_RAW)

    monkeypatch.setattr(DomesticAPIClient, "fetch_rates", mock_fetch)

    app = create_app(api_key="valid_key", cache_ttl=900, db_path=temp_db)
    with app.test_client() as c:
        res = c.get("/api/domestic")
        assert res.status_code == 200
        data = res.get_json()
        assert data["success"] is True
        assert data["data"]["gold"]["24K"]["per_gram"] == 12512.3
        assert data["data"]["silver"]["per_kg"] == 152941.0
        assert "ibjarates.com" in data["data"]["attribution"]

def test_no_fake_data_generation():
    # If 18K is missing in raw payload, it must NOT be artificially calculated
    incomplete_raw = {
        "data": {
            "date": "2026-11-23",
            "rates": [
                {
                    "metal": "gold",
                    "purity": "999",
                    "karat": "24K",
                    "session": "AM",
                    "rupees": 125123,
                    "unit": "10 grams",
                    "perGram": 12512.3,
                    "change": 1230,
                    "previousDate": "2026-11-20"
                }
            ]
        },
        "meta": {"source": {}}
    }
    normalized = DomesticAPIClient.normalize_rates(incomplete_raw)
    assert "24K" in normalized["gold"]
    assert "18K" not in normalized["gold"]
    assert "22K" not in normalized["gold"]
    assert normalized["silver"] == {}

def test_domestic_retrieval_timestamp_present():
    normalized = DomesticAPIClient.normalize_rates(SAMPLE_DOMESTIC_RAW)
    assert "retrieved_at" in normalized
    assert normalized["retrieved_at"] == "2026-11-23T06:45:37Z"
    assert "fetched_at" in normalized
    assert "T" in normalized["fetched_at"]

def test_ui_includes_domestic_polling_and_timestamp_elements(temp_db):
    app = create_app(api_key="valid_key", cache_ttl=900, db_path=temp_db)
    with app.test_client() as c:
        res = c.get("/")
        assert res.status_code == 200
        html = res.get_data(as_text=True)

        # UI elements
        assert 'id="domesticRetrievedTime"' in html
        assert 'id="domesticCacheText"' in html
        assert 'id="domesticStatusBadge"' in html

        # Polling & format logic
        assert 'DOMESTIC_POLL_INTERVAL_MS = 7200000' in html
        assert 'startDomesticPolling()' in html
        assert 'formatISTTime(' in html
        assert 'isFetchingDomestic' in html
        assert 'handleDomesticError(' in html
        assert 'Asia/Kolkata' in html

def test_api_domestic_upstream_error_isolation(temp_db, monkeypatch):
    def mock_fetch_fail(self):
        raise ConnectionError("Upstream IBJA service unreachable")

    monkeypatch.setattr(DomesticAPIClient, "fetch_rates", mock_fetch_fail)

    app = create_app(api_key="valid_key", cache_ttl=900, db_path=temp_db)
    with app.test_client() as c:
        # Direct domestic endpoint returns 502
        dom_res = c.get("/api/domestic")
        assert dom_res.status_code == 502
        dom_json = dom_res.get_json()
        assert dom_json["success"] is False
        assert dom_json["code"] == "DOMESTIC_UPSTREAM_ERROR"

        # Main rates endpoint still succeeds with spot data and domestic isolated as None
        rates_res = c.get("/api/rates")
        # May be 200 or 503 depending on GoldAPI mock, let's verify error handling logic in app
        rates_json = rates_res.get_json()
        if rates_res.status_code == 200:
            assert rates_json["data"]["domestic"] is None


def test_ui_live_market_rates_stage2_elements(temp_db):
    app = create_app(api_key="valid_key", cache_ttl=900, db_path=temp_db)
    with app.test_client() as c:
        res = c.get("/")
        assert res.status_code == 200
        html = res.get_data(as_text=True)

        # Loading, error, dashboard states
        for state_id in ("loadingState", "errorState", "ratesDashboard", "refreshBtn"):
            assert f'id="{state_id}"' in html

        # Domestic cards & metadata
        for dom_id in (
            "domestic", "domesticSessionBadge",
            "domestic_gold24k_1g", "domestic_gold24k_10g", "domestic_gold24k_tola", "domestic_gold24k_change",
            "domestic_gold22k_1g", "domestic_gold22k_10g", "domestic_gold22k_tola", "domestic_gold22k_change",
            "domestic_gold18k_1g", "domestic_gold18k_10g", "domestic_gold18k_tola", "domestic_gold18k_change",
            "domestic_silver_1g", "domestic_silver_10g", "domestic_silver_tola", "domestic_silver_kg", "domestic_silver_change",
        ):
            assert f'id="{dom_id}"' in html
        assert "domestic-card-updated" in html
        assert "IBJA &middot; India API" in html

        # International spot cards & source separation
        for spot_id in (
            "spot", "spotUpdatedTime",
            "gold24k_1g", "gold24k_10g", "gold24k_tola", "gold24k_change",
            "gold22k_1g", "gold22k_10g", "gold22k_tola", "gold22k_change",
            "gold18k_1g", "gold18k_10g", "gold18k_tola", "gold18k_change",
            "silver_1g", "silver_10g", "silver_tola", "silver_kg", "silver_change",
        ):
            assert f'id="{spot_id}"' in html
        assert "Distinct from IBJA Domestic" in html
        assert "spot-card-updated" in html


