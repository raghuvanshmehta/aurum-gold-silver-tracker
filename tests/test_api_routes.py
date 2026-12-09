import os
import json
import tempfile
import pytest
from app import create_app
from gold_api import GoldAPIClient
import database

MOCK_RATES_PAYLOAD = {
    "currency": "INR",
    "updated_at": "2026-11-22T16:00:00Z",
    "gold": {
        "24K": {"per_gram": 7800.0, "per_10g": 78000.0, "per_tola": 90977.64},
        "22K": {"per_gram": 7150.0, "per_10g": 71500.0, "per_tola": 83396.17},
        "18K": {"per_gram": 5850.0, "per_10g": 58500.0, "per_tola": 68233.23}
    },
    "silver": {
        "per_gram": 96.0,
        "per_10g": 960.0,
        "per_tola": 1119.72,
        "per_kg": 96000.0
    },
    "attribution": {
        "provider": "goldApi.dev",
        "url": "https://goldapi.dev/"
    }
}

@pytest.fixture
def temp_db_path():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    database.init_db(path)
    yield path
    if os.path.exists(path):
        os.remove(path)

@pytest.fixture
def client(temp_db_path, monkeypatch):
    call_tracker = {"calls": 0}

    def mock_fetch_all(self, currency="INR"):
        call_tracker["calls"] += 1
        return dict(MOCK_RATES_PAYLOAD)

    monkeypatch.setattr(GoldAPIClient, "fetch_all_rates", mock_fetch_all)

    test_app = create_app(api_key="valid_secret_test_key", cache_ttl=900, db_path=temp_db_path)
    test_app.config["TESTING"] = True
    test_app.call_tracker = call_tracker
    with test_app.test_client() as test_client:
        yield test_client

def test_index_page_serves_html(client):
    res = client.get("/")
    assert res.status_code == 200
    html = res.get_data(as_text=True)
    assert "<!DOCTYPE html>" in html
    assert "Swarna &amp; Rajat Tracker" in html or "Swarna & Rajat Tracker" in html
    assert "goldapi.dev" in html
    assert "Indian Jewellery Cost Calculator" in html
    assert "valid_secret_test_key" not in html

def test_health_endpoint(client):
    res = client.get("/api/health")
    assert res.status_code == 200
    data = res.get_json()
    assert data["status"] == "healthy"
    assert data["provider"] == "goldApi.dev"

def test_get_rates_success(client):
    res = client.get("/api/rates")
    assert res.status_code == 200
    data = res.get_json()
    assert data["success"] is True

    rates = data["data"]
    assert rates["currency"] == "INR"
    assert "24K" in rates["gold"]
    assert "22K" in rates["gold"]
    assert "18K" in rates["gold"]
    assert rates["gold"]["24K"]["per_gram"] == 7800.0
    assert rates["gold"]["24K"]["per_10g"] == 78000.0
    assert rates["gold"]["24K"]["per_tola"] == 90977.64

    assert rates["silver"]["per_gram"] == 96.0
    assert rates["silver"]["per_kg"] == 96000.0
    assert rates["attribution"]["provider"] == "goldApi.dev"

    # Crucial security rule: API key must NEVER be in response
    raw_text = res.get_data(as_text=True)
    assert "valid_secret_test_key" not in raw_text

def test_caching_and_refresh_quota_protection(client):
    # First fetch: calls upstream
    res1 = client.get("/api/rates")
    assert res1.status_code == 200
    assert res1.get_json()["data"]["cache_info"]["is_cached"] is False

    # Second fetch: returns cache without upstream call
    res2 = client.get("/api/rates")
    assert res2.status_code == 200
    data2 = res2.get_json()
    assert data2["data"]["cache_info"]["is_cached"] is True
    assert data2["data"]["cache_info"]["status"] == "fresh_cache"

    # Manual refresh attempt via POST /api/rates/refresh: protects quota
    res3 = client.post("/api/rates/refresh")
    assert res3.status_code == 200
    data3 = res3.get_json()
    assert data3["data"]["cache_info"]["is_cached"] is True
    assert data3["data"]["cache_info"]["status"] == "rate_limited_cached"

    # Manual refresh attempt via GET /api/rates?refresh=true: also protected
    res4 = client.get("/api/rates?refresh=true")
    assert res4.status_code == 200
    data4 = res4.get_json()
    assert data4["data"]["cache_info"]["status"] == "rate_limited_cached"

def test_get_history_and_sufficient_data_flag(client):
    # Initial state before rates are fetched: 0 snapshots
    res0 = client.get("/api/history?metal=XAU&purity=24K")
    assert res0.status_code == 200
    hist0 = res0.get_json()["data"]
    assert hist0["count"] == 0
    assert hist0["has_sufficient_data"] is False

    # Fetch rates to generate a snapshot
    client.get("/api/rates")

    # History after 1 fetch
    res1 = client.get("/api/history?metal=XAU&purity=24K")
    assert res1.status_code == 200
    hist1 = res1.get_json()["data"]
    assert hist1["count"] == 1
    assert hist1["has_sufficient_data"] is False  # Needs at least 3 points
    assert hist1["snapshots"][0]["price_per_gram"] == 7800.0

def test_missing_api_key_error(temp_db_path):
    app = create_app(api_key="", cache_ttl=900, db_path=temp_db_path)
    with app.test_client() as c:
        res = c.get("/api/rates")
        assert res.status_code == 400
        data = res.get_json()
        assert data["success"] is False
        assert data["code"] == "CONFIG_ERROR"
        assert "GOLD_API_KEY is not configured" in data["error"]

def test_auth_failure_error(temp_db_path, monkeypatch):
    def mock_fetch_auth_fail(self, currency="INR"):
        raise PermissionError("Authentication failed: Invalid or unauthorized GOLD_API_KEY on goldApi.dev.")

    monkeypatch.setattr(GoldAPIClient, "fetch_all_rates", mock_fetch_auth_fail)

    app = create_app(api_key="bad_key", cache_ttl=900, db_path=temp_db_path)
    with app.test_client() as c:
        res = c.get("/api/rates")
        assert res.status_code == 401
        data = res.get_json()
        assert data["success"] is False
        assert data["code"] == "AUTH_ERROR"

def test_rate_limit_error(temp_db_path, monkeypatch):
    def mock_fetch_rate_limit(self, currency="INR"):
        raise RuntimeError("Rate limit reached on goldApi.dev (100 req/hr). Please wait.")

    monkeypatch.setattr(GoldAPIClient, "fetch_all_rates", mock_fetch_rate_limit)

    app = create_app(api_key="valid_key", cache_ttl=900, db_path=temp_db_path)
    with app.test_client() as c:
        res = c.get("/api/rates")
        assert res.status_code == 429
        data = res.get_json()
        assert data["success"] is False
        assert data["code"] == "RATE_LIMITED"

def test_restart_recovery_from_sqlite(temp_db_path, monkeypatch):
    # Simulate a prior successful fetch saved to SQLite
    persisted_payload = {
        "currency": "INR",
        "gold": {"24K": {"per_gram": 7750.0, "per_10g": 77500.0, "per_tola": 90394.45}},
        "silver": {"per_gram": 95.0, "per_10g": 950.0, "per_kg": 95000.0},
        "attribution": {"provider": "goldApi.dev", "url": "https://goldapi.dev/"}
    }
    database.save_last_response(persisted_payload, temp_db_path)

    # Now upstream network fails
    def mock_network_down(self, currency="INR"):
        raise ConnectionError("Network down")

    monkeypatch.setattr(GoldAPIClient, "fetch_all_rates", mock_network_down)

    # Server restarts: new app instance with the same database
    app_restarted = create_app(api_key="valid_key", cache_ttl=900, db_path=temp_db_path)
    with app_restarted.test_client() as c:
        res = c.get("/api/rates")
        assert res.status_code == 200
        data = res.get_json()
        assert data["success"] is True
        assert data["data"]["gold"]["24K"]["per_gram"] == 7750.0
        assert data["data"]["cache_info"]["status"] == "stale_fallback"
