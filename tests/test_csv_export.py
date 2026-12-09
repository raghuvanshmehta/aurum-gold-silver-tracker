import csv
import io
import os
import tempfile
from datetime import datetime, timedelta, timezone
import pytest

import database
from app import create_app


@pytest.fixture
def temp_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    database.init_db(path)
    yield path
    if os.path.exists(path):
        os.remove(path)


@pytest.fixture
def client(temp_db):
    app = create_app(api_key="test_key", cache_ttl=900, db_path=temp_db)
    with app.test_client() as c:
        yield c


def _iso_days_ago(days: int, hour: int = 10) -> tuple[str, str]:
    dt = (datetime.now(timezone.utc) - timedelta(days=days)).replace(
        hour=hour, minute=0, second=0, microsecond=0
    )
    return dt.isoformat(), dt.date().isoformat()


def _parse_csv(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text)))


def test_domestic_gold_export_and_sessions(client, temp_db):
    ts_am, d1 = _iso_days_ago(2, hour=7)
    ts_pm, _ = _iso_days_ago(2, hour=12)

    database.record_domestic_snapshots([
        {
            "timestamp": ts_pm, "date": d1, "metal": "gold", "purity": "22K",
            "session": "PM", "price_per_gram": 11520.0, "price_per_unit": 115200.0,
            "unit": "10 grams", "currency": "INR"
        },
        {
            "timestamp": ts_am, "date": d1, "metal": "gold", "purity": "22K",
            "session": "AM", "price_per_gram": 11460.0, "price_per_unit": 114600.0,
            "unit": "10 grams", "currency": "INR"
        },
    ], db_path=temp_db)

    res = client.get("/api/history/export?source=domestic&metal=gold&purity=22K&range=30d")
    assert res.status_code == 200
    assert res.headers["Content-Type"] == "text/csv; charset=utf-8"
    assert res.headers["Content-Disposition"] == 'attachment; filename="gold-22k-domestic-30d.csv"'

    rows = _parse_csv(res.get_data(as_text=True))
    assert rows[0] == [
        "Date", "Timestamp", "Source", "Metal", "Purity",
        "Price per gram (INR)", "Price per 10 grams (INR)", "Price per tola (INR)", "Session"
    ]
    assert len(rows) == 3
    # AM before PM on same date, tola left blank (not stored)
    assert rows[1] == [d1, ts_am, "Indian Domestic (IBJA)", "Gold", "22K", "11460.0", "114600.0", "", "AM"]
    assert rows[2] == [d1, ts_pm, "Indian Domestic (IBJA)", "Gold", "22K", "11520.0", "115200.0", "", "PM"]


def test_domestic_silver_export(client, temp_db):
    ts, d1 = _iso_days_ago(1, hour=8)
    database.record_domestic_snapshots([{
        "timestamp": ts, "date": d1, "metal": "silver", "purity": "999",
        "session": "AM", "price_per_gram": 152.94, "price_per_unit": 152940.0,
        "unit": "1 kg", "currency": "INR"
    }], db_path=temp_db)

    res = client.get("/api/history/export?source=domestic&metal=silver&range=30d")
    assert res.status_code == 200
    assert res.headers["Content-Disposition"] == 'attachment; filename="silver-domestic-30d.csv"'

    rows = _parse_csv(res.get_data(as_text=True))
    assert rows[0] == [
        "Date", "Timestamp", "Source", "Metal",
        "Price per gram (INR)", "Price per 10 grams (INR)", "Price per tola (INR)",
        "Price per kilogram (INR)", "Session"
    ]
    assert rows[1] == [d1, ts, "Indian Domestic (IBJA)", "Silver", "152.94", "", "", "152940.0", "AM"]


def test_spot_gold_export_and_source_separation(client, temp_db):
    ts1, d1 = _iso_days_ago(3)
    ts2, d2 = _iso_days_ago(1)

    database.record_snapshots([
        {"timestamp": ts1, "metal": "XAU", "purity": "24K", "price_per_gram": 7800.0, "currency": "INR"},
        {"timestamp": ts2, "metal": "XAU", "purity": "24K", "price_per_gram": 7850.0, "currency": "INR"},
    ], db_path=temp_db)
    # Domestic record that must NOT appear in spot export
    database.record_domestic_snapshots([{
        "timestamp": ts2, "date": d2, "metal": "gold", "purity": "24K",
        "session": "PM", "price_per_gram": 12512.3, "price_per_unit": 125123.0,
        "unit": "10 grams", "currency": "INR"
    }], db_path=temp_db)

    res = client.get("/api/history/export?source=spot&metal=gold&purity=24K&range=7d")
    assert res.status_code == 200
    assert res.headers["Content-Disposition"] == 'attachment; filename="gold-24k-spot-7d.csv"'

    rows = _parse_csv(res.get_data(as_text=True))
    assert len(rows) == 3
    assert rows[1] == [d1, ts1, "International Spot", "Gold", "24K", "7800.0", "", "", ""]
    assert rows[2] == [d2, ts2, "International Spot", "Gold", "24K", "7850.0", "", "", ""]


def test_spot_silver_export(client, temp_db):
    ts, d1 = _iso_days_ago(2)
    database.record_snapshots([
        {"timestamp": ts, "metal": "XAG", "purity": "Standard", "price_per_gram": 96.0, "currency": "INR"},
    ], db_path=temp_db)

    res = client.get("/api/history/export?source=spot&metal=silver&range=90d")
    assert res.status_code == 200
    assert res.headers["Content-Disposition"] == 'attachment; filename="silver-spot-90d.csv"'

    rows = _parse_csv(res.get_data(as_text=True))
    assert rows[0] == [
        "Date", "Timestamp", "Source", "Metal",
        "Price per gram (INR)", "Price per 10 grams (INR)", "Price per tola (INR)",
        "Price per kilogram (INR)", "Session"
    ]
    assert rows[1] == [d1, ts, "International Spot", "Silver", "96.0", "", "", "", ""]


def test_export_date_range_filtering(client, temp_db):
    ts_3d, d3 = _iso_days_ago(3)
    ts_20d, d20 = _iso_days_ago(20)
    ts_120d, d120 = _iso_days_ago(120)

    database.record_snapshots([
        {"timestamp": ts_120d, "metal": "XAU", "purity": "18K", "price_per_gram": 5500.0, "currency": "INR"},
        {"timestamp": ts_20d, "metal": "XAU", "purity": "18K", "price_per_gram": 5700.0, "currency": "INR"},
        {"timestamp": ts_3d, "metal": "XAU", "purity": "18K", "price_per_gram": 5850.0, "currency": "INR"},
    ], db_path=temp_db)

    rows_7d = _parse_csv(client.get("/api/history/export?source=spot&metal=gold&purity=18K&range=7d").get_data(as_text=True))
    assert [r[0] for r in rows_7d[1:]] == [d3]

    rows_30d = _parse_csv(client.get("/api/history/export?source=spot&metal=gold&purity=18K&range=30d").get_data(as_text=True))
    assert [r[0] for r in rows_30d[1:]] == [d20, d3]

    rows_all = _parse_csv(client.get("/api/history/export?source=spot&metal=gold&purity=18K&range=all").get_data(as_text=True))
    assert [r[0] for r in rows_all[1:]] == [d120, d20, d3]


def test_export_invalid_params_and_empty_history(client):
    for url in (
        "/api/history/export?source=invalid",
        "/api/history/export?metal=copper",
        "/api/history/export?metal=gold&purity=14K",
        "/api/history/export?metal=silver&purity=24K",
        "/api/history/export?range=365d",
        "/api/history/export?limit=notanint",
    ):
        res = client.get(url)
        assert res.status_code == 400
        assert res.get_json()["code"] == "VALIDATION_ERROR"

    empty_res = client.get("/api/history/export?source=domestic&metal=gold&purity=24K&range=30d")
    assert empty_res.status_code == 404
    body = empty_res.get_json()
    assert body["success"] is False
    assert body["code"] == "NO_DATA"


def test_csv_escaping_for_special_characters(client, temp_db):
    ts, d1 = _iso_days_ago(1)
    database.record_domestic_snapshots([{
        "timestamp": ts, "date": d1, "metal": "gold", "purity": "24K",
        "session": 'AM, "Special"', "price_per_gram": 12512.3, "price_per_unit": 125123.0,
        "unit": "10 grams", "currency": "INR"
    }], db_path=temp_db)

    res = client.get("/api/history/export?source=domestic&metal=gold&purity=24K&range=30d")
    assert res.status_code == 200
    raw_csv = res.get_data(as_text=True)
    assert '"AM, ""Special"""' in raw_csv
    rows = _parse_csv(raw_csv)
    assert rows[1][-1] == 'AM, "Special"'


def test_ui_includes_export_csv_button(client):
    res = client.get("/")
    assert res.status_code == 200
    html = res.get_data(as_text=True)
    assert 'id="trendsExportCsvBtn"' in html
    assert 'exportTrendsCsv()' in html
