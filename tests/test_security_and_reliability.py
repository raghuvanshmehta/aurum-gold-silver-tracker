import csv
import io
import os
import sqlite3
import tempfile
from datetime import datetime, timezone
import pytest

import database
from app import create_app
from gold_api import GoldAPIClient
from domestic_api import DomesticAPIClient
from tests.test_api_routes import MOCK_RATES_PAYLOAD


@pytest.fixture
def temp_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    database.init_db(path)
    yield path
    if os.path.exists(path):
        os.remove(path)


def test_goldapi_rejects_empty_nan_inf_and_negative_prices_without_overwriting_cache(temp_db, monkeypatch):
    # 1. Invalid inputs to normalize_rates must raise ValueError instead of returning empty/NaN prices
    with pytest.raises(ValueError):
        GoldAPIClient.normalize_rates({}, {})
    with pytest.raises(ValueError):
        GoldAPIClient.normalize_rates({"karats": [{"karat": "24K", "gram": "NaN"}]}, {})
    with pytest.raises(ValueError):
        GoldAPIClient.normalize_rates({"karats": [{"karat": "24K", "gram": float("inf")}]}, {})
    with pytest.raises(ValueError):
        GoldAPIClient.normalize_rates({"karats": [{"karat": "24K", "gram": -100}]}, {})

    # 2. Failed/malformed refresh must NOT overwrite valid persisted rates
    monkeypatch.setattr(GoldAPIClient, "fetch_all_rates", lambda self, currency="INR": dict(MOCK_RATES_PAYLOAD))
    app = create_app(api_key="test_secret_key_123", cache_ttl=0, db_path=temp_db)
    with app.test_client() as c:
        res_ok = c.get("/api/rates")
        assert res_ok.status_code == 200
        assert database.get_snapshot_count(temp_db) == 4

        # Now upstream returns invalid/empty payload -> normalized raises ValueError -> 400/502, persisted data intact
        monkeypatch.setattr(
            GoldAPIClient,
            "fetch_all_rates",
            lambda self, currency="INR": GoldAPIClient.normalize_rates({"karats": []}, {}),
        )
        res_bad = c.get("/api/rates")
        assert res_bad.status_code == 400
        persisted = database.load_last_response(temp_db)
        assert persisted["gold"]["24K"]["per_gram"] == 7800.0
        assert database.get_snapshot_count(temp_db) == 4


def test_domestic_api_rejects_non_numeric_and_nan_per_gram():
    payload = {
        "data": {
            "date": "2026-12-01",
            "rates": [
                {"metal": "gold", "purity": "999", "karat": "24K", "session": "AM", "perGram": "not-a-number"},
                {"metal": "gold", "purity": "916", "karat": "22K", "session": "AM", "perGram": float("nan")},
            ],
        }
    }
    with pytest.raises(ValueError, match="24K"):
        DomesticAPIClient.normalize_rates(payload)


def test_security_headers_and_no_secret_or_traceback_leak(temp_db, monkeypatch):
    app = create_app(api_key="super_secret_do_not_leak", cache_ttl=900, db_path=temp_db)
    with app.test_client() as c:
        for path in ("/", "/api/health"):
            res = c.get(path)
            assert res.status_code == 200
            assert res.headers.get("X-Content-Type-Options") == "nosniff"
            assert res.headers.get("X-Frame-Options") == "DENY"
            assert res.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"
            assert "Permissions-Policy" in res.headers
            assert "super_secret_do_not_leak" not in res.get_data(as_text=True)

        # Trigger unexpected RuntimeError subclass (or generic Exception) to verify generic 500 message
        def boom(*args, **kwargs):
            raise KeyError("C:\\internal\\secret\\path.py")

        monkeypatch.setattr(app.rate_manager, "get_rates", boom)
        res_err = c.get("/api/rates")
        assert res_err.status_code == 500
        body = res_err.get_json()
        assert body["code"] == "SERVER_ERROR"
        assert body["error"] == "An unexpected internal error occurred."
        assert "secret" not in body["error"].lower()
        assert "path.py" not in body["error"].lower()

    root_dir = os.path.dirname(os.path.dirname(__file__))
    with open(os.path.join(root_dir, ".gitignore"), "r", encoding="utf-8") as f:
        gitignore = f.read()
    assert ".env" in gitignore

    with open(os.path.join(root_dir, ".env.example"), "r", encoding="utf-8") as f:
        env_example = f.read()
    assert "your_goldapi_key_here" in env_example


def test_csv_formula_injection_protection(temp_db):
    now_iso = datetime.now(timezone.utc).isoformat()
    today = now_iso[:10]
    database.record_domestic_snapshots([
        {
            "timestamp": now_iso, "date": today, "metal": "gold", "purity": "24K",
            "session": "=CMD|'/C calc'!A0", "price_per_gram": 12500.0, "price_per_unit": 125000.0,
            "unit": "10 grams", "currency": "INR"
        },
        {
            "timestamp": now_iso, "date": today, "metal": "gold", "purity": "24K",
            "session": "+SUM(1,2)", "price_per_gram": 12510.0, "price_per_unit": 125100.0,
            "unit": "10 grams", "currency": "INR"
        },
    ], db_path=temp_db)

    app = create_app(api_key="test_key", cache_ttl=900, db_path=temp_db)
    with app.test_client() as c:
        res = c.get("/api/history/export?source=domestic&metal=gold&purity=24K&range=30d")
        assert res.status_code == 200
        rows = list(csv.reader(io.StringIO(res.get_data(as_text=True))))
        assert rows[1][-1].startswith("'")
        assert rows[2][-1].startswith("'")


def test_sqlite_indexes_created_and_startup_route_registration(temp_db):
    with database.get_connection(temp_db) as conn:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
        index_names = {r[0] for r in rows}
    assert "idx_historical_metal_purity_ts" in index_names
    assert "idx_domestic_metal_purity_date" in index_names
    assert "idx_alerts_status" in index_names

    app = create_app(api_key="test_key", cache_ttl=900, db_path=temp_db)
    rules = {r.rule for r in app.url_map.iter_rules()}
    for expected in (
        "/",
        "/api/health",
        "/api/rates",
        "/api/rates/refresh",
        "/api/domestic",
        "/api/domestic/refresh",
        "/api/history",
        "/api/history/export",
        "/api/alerts",
        "/api/alerts/<int:alert_id>",
    ):
        assert expected in rules
