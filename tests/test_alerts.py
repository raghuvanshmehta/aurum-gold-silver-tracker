import os
import tempfile
import pytest
from app import create_app
from gold_api import GoldAPIClient
from rate_manager import RateManager
import database

MOCK_FRESH_PAYLOAD = {
    "currency": "INR",
    "updated_at": "2026-11-23T10:00:00Z",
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
    def mock_fetch(self, currency="INR"):
        return dict(MOCK_FRESH_PAYLOAD)

    monkeypatch.setattr(GoldAPIClient, "fetch_all_rates", mock_fetch)
    test_app = create_app(api_key="valid_test_key", cache_ttl=900, db_path=temp_db_path)
    test_app.config["TESTING"] = True
    with test_app.test_client() as c:
        yield c

def test_create_valid_gold_alerts(client):
    for purity in ("24K", "22K", "18K"):
        res = client.post("/api/alerts", json={
            "metal": "gold",
            "purity": purity,
            "condition": "above",
            "target_price": 7500.50
        })
        assert res.status_code == 201
        data = res.get_json()
        assert data["success"] is True
        assert data["data"]["metal"] == "gold"
        assert data["data"]["purity"] == purity
        assert data["data"]["condition"] == "above"
        assert data["data"]["target_price"] == 7500.50
        assert data["data"]["status"] == "active"
        assert data["data"]["id"] is not None

def test_create_valid_silver_alert(client):
    res = client.post("/api/alerts", json={
        "metal": "silver",
        "condition": "below",
        "target_price": 95.0
    })
    assert res.status_code == 201
    data = res.get_json()
    assert data["success"] is True
    assert data["data"]["metal"] == "silver"
    assert data["data"]["purity"] == "Standard"
    assert data["data"]["condition"] == "below"
    assert data["data"]["target_price"] == 95.0
    assert data["data"]["status"] == "active"

def test_invalid_target_prices(client):
    invalid_prices = [-100, 0, -0.01, "invalid", None, "", float("nan"), float("inf")]
    for price in invalid_prices:
        res = client.post("/api/alerts", json={
            "metal": "gold",
            "purity": "24K",
            "condition": "above",
            "target_price": price
        })
        assert res.status_code == 400
        data = res.get_json()
        assert data["success"] is False
        assert data["code"] == "VALIDATION_ERROR"

def test_invalid_metal_purity_condition(client):
    # Invalid metal
    res = client.post("/api/alerts", json={
        "metal": "platinum",
        "condition": "above",
        "target_price": 3000
    })
    assert res.status_code == 400
    assert "Invalid metal" in res.get_json()["error"]

    # Invalid purity for gold
    res = client.post("/api/alerts", json={
        "metal": "gold",
        "purity": "14K",
        "condition": "above",
        "target_price": 5000
    })
    assert res.status_code == 400
    assert "Invalid purity" in res.get_json()["error"]

    # Missing purity for gold
    res = client.post("/api/alerts", json={
        "metal": "gold",
        "condition": "above",
        "target_price": 5000
    })
    assert res.status_code == 400

    # Invalid condition
    res = client.post("/api/alerts", json={
        "metal": "gold",
        "purity": "24K",
        "condition": "equal_to",
        "target_price": 7500
    })
    assert res.status_code == 400
    assert "Invalid condition" in res.get_json()["error"]

    # Non-JSON payload
    res = client.post("/api/alerts", data="not json", content_type="text/plain")
    assert res.status_code == 400

def test_get_and_delete_alerts(client):
    # Create two alerts
    res1 = client.post("/api/alerts", json={"metal": "gold", "purity": "24K", "condition": "above", "target_price": 8000})
    id1 = res1.get_json()["data"]["id"]

    res2 = client.post("/api/alerts", json={"metal": "silver", "condition": "below", "target_price": 90})
    id2 = res2.get_json()["data"]["id"]

    # List all
    res_list = client.get("/api/alerts")
    assert res_list.status_code == 200
    alerts = res_list.get_json()["data"]
    assert len(alerts) == 2

    # Filter active
    res_active = client.get("/api/alerts?status=active")
    assert res_active.status_code == 200
    assert len(res_active.get_json()["data"]) == 2

    # Filter invalid status
    res_inv = client.get("/api/alerts?status=unknown")
    assert res_inv.status_code == 400

    # Delete first alert
    del_res = client.delete(f"/api/alerts/{id1}")
    assert del_res.status_code == 200
    assert del_res.get_json()["success"] is True

    # Check that only 1 alert remains
    res_list2 = client.get("/api/alerts")
    assert len(res_list2.get_json()["data"]) == 1
    assert res_list2.get_json()["data"][0]["id"] == id2

    # Deleting non-existent alert returns 404
    del_again = client.delete(f"/api/alerts/{id1}")
    assert del_again.status_code == 404
    assert del_again.get_json()["code"] == "NOT_FOUND"

def test_alert_evaluation_above_and_below_conditions(temp_db_path):
    # Setup alerts:
    # 1. 24K gold above 7700 -> trigger (rate is 7800)
    # 2. 24K gold above 8000 -> not trigger (rate is 7800)
    # 3. 22K gold below 7200 -> trigger (rate is 7150)
    # 4. 22K gold below 7000 -> not trigger (rate is 7150)
    # 5. Silver below 98 -> trigger (rate is 96)
    # 6. Silver above 100 -> not trigger (rate is 96)
    a1 = database.create_alert("gold", "24K", "above", 7700.0, db_path=temp_db_path)
    a2 = database.create_alert("gold", "24K", "above", 8000.0, db_path=temp_db_path)
    a3 = database.create_alert("gold", "22K", "below", 7200.0, db_path=temp_db_path)
    a4 = database.create_alert("gold", "22K", "below", 7000.0, db_path=temp_db_path)
    a5 = database.create_alert("silver", "Standard", "below", 98.0, db_path=temp_db_path)
    a6 = database.create_alert("silver", "Standard", "above", 100.0, db_path=temp_db_path)

    manager = RateManager(api_key="test_key", cache_ttl=900, db_path=temp_db_path)
    triggered = manager.evaluate_alerts(MOCK_FRESH_PAYLOAD)

    triggered_ids = {t["id"] for t in triggered}
    assert triggered_ids == {a1["id"], a3["id"], a5["id"]}

    # Verify triggered alerts in DB
    db_a1 = database.get_alert_by_id(a1["id"], temp_db_path)
    assert db_a1["status"] == "triggered"
    assert db_a1["triggered_price"] == 7800.0
    assert db_a1["triggered_at"] is not None

    db_a2 = database.get_alert_by_id(a2["id"], temp_db_path)
    assert db_a2["status"] == "active"
    assert db_a2["triggered_at"] is None

def test_alert_triggers_exactly_once(temp_db_path):
    a = database.create_alert("gold", "24K", "above", 7500.0, db_path=temp_db_path)
    manager = RateManager(api_key="test_key", cache_ttl=900, db_path=temp_db_path)

    # First evaluation: triggers
    triggered_first = manager.evaluate_alerts(MOCK_FRESH_PAYLOAD)
    assert len(triggered_first) == 1
    assert triggered_first[0]["id"] == a["id"]

    # Second evaluation with same or higher price: must NOT trigger again
    triggered_second = manager.evaluate_alerts(MOCK_FRESH_PAYLOAD)
    assert len(triggered_second) == 0

    # Ensure status in DB is triggered
    db_alert = database.get_alert_by_id(a["id"], temp_db_path)
    assert db_alert["status"] == "triggered"

def test_persistence_across_app_restart(temp_db_path):
    # Create alert in first app instance
    app1 = create_app(api_key="valid_key", cache_ttl=900, db_path=temp_db_path)
    with app1.test_client() as c1:
        res = c1.post("/api/alerts", json={
            "metal": "gold",
            "purity": "22K",
            "condition": "above",
            "target_price": 7200.0
        })
        assert res.status_code == 201
        created_id = res.get_json()["data"]["id"]

    # Restart app with fresh create_app pointing to same db_path
    app2 = create_app(api_key="valid_key", cache_ttl=900, db_path=temp_db_path)
    with app2.test_client() as c2:
        res2 = c2.get("/api/alerts")
        assert res2.status_code == 200
        alerts = res2.get_json()["data"]
        assert len(alerts) == 1
        assert alerts[0]["id"] == created_id
        assert alerts[0]["metal"] == "gold"
        assert alerts[0]["target_price"] == 7200.0
        assert alerts[0]["status"] == "active"

def test_no_triggering_on_stale_or_failed_api_responses(temp_db_path, monkeypatch):
    # Seed a persisted response in SQLite
    persisted = {
        "currency": "INR",
        "gold": {"24K": {"per_gram": 8000.0, "per_10g": 80000.0, "per_tola": 93310.4}},
        "silver": {"per_gram": 98.0, "per_10g": 980.0, "per_tola": 1143.05, "per_kg": 98000.0},
        "attribution": {"provider": "goldApi.dev", "url": "https://goldapi.dev/"}
    }
    database.save_last_response(persisted, temp_db_path)

    # Create active alert that would trigger if 8000.0 was evaluated
    a = database.create_alert("gold", "24K", "above", 7900.0, db_path=temp_db_path)

    # Upstream fails
    def mock_fetch_fail(self, currency="INR"):
        raise ConnectionError("Network failure to goldApi.dev")

    monkeypatch.setattr(GoldAPIClient, "fetch_all_rates", mock_fetch_fail)

    manager = RateManager(api_key="valid_key", cache_ttl=900, db_path=temp_db_path)
    rates = manager.get_rates(force=True)

    # Must be stale fallback
    assert rates["cache_info"]["status"] == "stale_fallback"
    assert rates.get("newly_triggered_alerts") == []

    # Alert must remain active in database
    db_alert = database.get_alert_by_id(a["id"], temp_db_path)
    assert db_alert["status"] == "active"
    assert db_alert["triggered_at"] is None

def test_ui_includes_price_alerts_section(client):
    res = client.get("/")
    assert res.status_code == 200
    html = res.get_data(as_text=True)
    assert "Price Alerts" in html
    assert "id=\"alerts\"" in html
    assert "notifPermissionBtn" in html
    assert "createAlertForm" in html
    assert "activeAlertsList" in html
    assert "triggeredAlertsList" in html
