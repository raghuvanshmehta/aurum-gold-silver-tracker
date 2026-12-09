import os
import tempfile
from datetime import datetime, timedelta, timezone
import pytest

import database
from app import create_app
from gold_api import GoldAPIClient
from domestic_api import DomesticAPIClient
from tests.test_api_routes import MOCK_RATES_PAYLOAD
from tests.test_domestic import SAMPLE_DOMESTIC_RAW


@pytest.fixture
def temp_db():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    database.init_db(path)
    yield path
    if os.path.exists(path):
        os.remove(path)


@pytest.fixture
def client(temp_db, monkeypatch):
    def mock_spot(self, currency="INR"):
        return dict(MOCK_RATES_PAYLOAD)

    def mock_domestic(self):
        return DomesticAPIClient.normalize_rates(SAMPLE_DOMESTIC_RAW)

    monkeypatch.setattr(GoldAPIClient, "fetch_all_rates", mock_spot)
    monkeypatch.setattr(DomesticAPIClient, "fetch_rates", mock_domestic)
    app = create_app(api_key="test_key", cache_ttl=900, db_path=temp_db)
    with app.test_client() as c:
        yield c


def _iso_days_ago(days: int, hour: int = 10) -> tuple[str, str]:
    dt = (datetime.now(timezone.utc) - timedelta(days=days)).replace(
        hour=hour, minute=0, second=0, microsecond=0
    )
    return dt.isoformat(), dt.date().isoformat()


def test_empty_history_for_both_sources(client):
    for src in ("domestic", "spot"):
        res = client.get(f"/api/history?source={src}&metal=gold&purity=24K&range=30d")
        assert res.status_code == 200
        data = res.get_json()["data"]
        assert data["source"] == src
        assert data["count"] == 0
        assert data["has_sufficient_data"] is False
        assert data["snapshots"] == []


def test_domestic_sessions_date_ordering_and_source_separation(client, temp_db):
    """Multiple domestic sessions (AM, PM) on the same date are preserved in order; spot never leaks in."""
    ts1, d1 = _iso_days_ago(2, hour=6)
    ts2_am, d2 = _iso_days_ago(1, hour=7)
    ts2_pm, _ = _iso_days_ago(1, hour=12)

    database.record_domestic_snapshots([
        {
            "timestamp": ts1, "date": d1, "metal": "gold", "purity": "22K",
            "session": "PM", "price_per_gram": 11400.0, "price_per_unit": 114000.0,
            "unit": "10 grams", "currency": "INR"
        },
        {
            "timestamp": ts2_pm, "date": d2, "metal": "gold", "purity": "22K",
            "session": "PM", "price_per_gram": 11520.0, "price_per_unit": 115200.0,
            "unit": "10 grams", "currency": "INR"
        },
        {
            "timestamp": ts2_am, "date": d2, "metal": "gold", "purity": "22K",
            "session": "AM", "price_per_gram": 11460.0, "price_per_unit": 114600.0,
            "unit": "10 grams", "currency": "INR"
        },
    ], db_path=temp_db)

    # Also insert a spot snapshot with a completely different price
    database.record_snapshots([{
        "timestamp": ts2_pm, "metal": "XAU", "purity": "22K",
        "price_per_gram": 7150.0, "currency": "INR"
    }], db_path=temp_db)

    res_dom = client.get("/api/history?source=domestic&metal=gold&purity=22K&range=30d")
    assert res_dom.status_code == 200
    dom = res_dom.get_json()["data"]
    assert dom["source"] == "domestic"
    assert dom["count"] == 3
    assert dom["has_sufficient_data"] is True
    assert [(s["date"], s["session"], s["price_per_gram"]) for s in dom["snapshots"]] == [
        (d1, "PM", 11400.0),
        (d2, "AM", 11460.0),
        (d2, "PM", 11520.0),
    ]
    assert dom["latest_session"] == {"date": d2, "session": "PM", "price_per_gram": 11520.0}

    # Spot must only contain the 7150.0 spot snapshot
    res_spot = client.get("/api/history?source=spot&metal=gold&purity=22K&range=30d")
    assert res_spot.status_code == 200
    spot = res_spot.get_json()["data"]
    assert spot["source"] == "spot"
    assert spot["count"] == 1
    assert spot["snapshots"][0]["price_per_gram"] == 7150.0


def test_gold_purities_and_silver_selection(client, temp_db):
    ts1, d1 = _iso_days_ago(3)
    ts2, d2 = _iso_days_ago(2)
    ts3, d3 = _iso_days_ago(1)

    database.record_domestic_snapshots([
        {"timestamp": ts1, "date": d1, "metal": "gold", "purity": "18K", "session": "AM", "price_per_gram": 9300.0, "price_per_unit": 93000.0, "unit": "10 grams", "currency": "INR"},
        {"timestamp": ts2, "date": d2, "metal": "gold", "purity": "18K", "session": "AM", "price_per_gram": 9350.0, "price_per_unit": 93500.0, "unit": "10 grams", "currency": "INR"},
        {"timestamp": ts3, "date": d3, "metal": "gold", "purity": "18K", "session": "AM", "price_per_gram": 9400.0, "price_per_unit": 94000.0, "unit": "10 grams", "currency": "INR"},
        {"timestamp": ts1, "date": d1, "metal": "silver", "purity": "999", "session": "AM", "price_per_gram": 150.0, "price_per_unit": 150000.0, "unit": "1 kg", "currency": "INR"},
    ], db_path=temp_db)

    database.record_snapshots([
        {"timestamp": ts1, "metal": "XAG", "purity": "Standard", "price_per_gram": 95.0, "currency": "INR"},
        {"timestamp": ts2, "metal": "XAG", "purity": "Standard", "price_per_gram": 96.0, "currency": "INR"},
        {"timestamp": ts3, "metal": "XAG", "purity": "Standard", "price_per_gram": 97.0, "currency": "INR"},
    ], db_path=temp_db)

    r_18k = client.get("/api/history?source=domestic&metal=gold&purity=18K&range=30d").get_json()["data"]
    assert r_18k["count"] == 3
    assert [s["price_per_gram"] for s in r_18k["snapshots"]] == [9300.0, 9350.0, 9400.0]

    r_dom_silver = client.get("/api/history?source=domestic&metal=silver&range=30d").get_json()["data"]
    assert r_dom_silver["purity"] == "999"
    assert r_dom_silver["count"] == 1
    assert r_dom_silver["has_sufficient_data"] is False

    r_spot_silver = client.get("/api/history?source=spot&metal=silver&range=30d").get_json()["data"]
    assert r_spot_silver["purity"] == "Standard"
    assert r_spot_silver["count"] == 3
    assert [s["price_per_gram"] for s in r_spot_silver["snapshots"]] == [95.0, 96.0, 97.0]


def test_date_range_filtering_and_missing_dates_not_fabricated(client, temp_db):
    """7d/30d/90d/all filters return only actual stored points; missing dates remain absent."""
    ts_3d, _ = _iso_days_ago(3)
    ts_20d, _ = _iso_days_ago(20)
    ts_60d, _ = _iso_days_ago(60)
    ts_120d, _ = _iso_days_ago(120)

    database.record_snapshots([
        {"timestamp": ts_120d, "metal": "XAU", "purity": "24K", "price_per_gram": 7000.0, "currency": "INR"},
        {"timestamp": ts_60d, "metal": "XAU", "purity": "24K", "price_per_gram": 7200.0, "currency": "INR"},
        {"timestamp": ts_20d, "metal": "XAU", "purity": "24K", "price_per_gram": 7500.0, "currency": "INR"},
        {"timestamp": ts_3d, "metal": "XAU", "purity": "24K", "price_per_gram": 7800.0, "currency": "INR"},
    ], db_path=temp_db)

    r_7d = client.get("/api/history?source=spot&metal=gold&purity=24K&range=7d").get_json()["data"]
    assert [s["price_per_gram"] for s in r_7d["snapshots"]] == [7800.0]
    assert r_7d["has_sufficient_data"] is False

    r_30d = client.get("/api/history?source=spot&metal=gold&purity=24K&range=30d").get_json()["data"]
    assert [s["price_per_gram"] for s in r_30d["snapshots"]] == [7500.0, 7800.0]

    r_90d = client.get("/api/history?source=spot&metal=gold&purity=24K&range=90d").get_json()["data"]
    assert [s["price_per_gram"] for s in r_90d["snapshots"]] == [7200.0, 7500.0, 7800.0]
    assert r_90d["has_sufficient_data"] is True

    r_all = client.get("/api/history?source=spot&metal=gold&purity=24K&range=all").get_json()["data"]
    assert [s["price_per_gram"] for s in r_all["snapshots"]] == [7000.0, 7200.0, 7500.0, 7800.0]


def test_no_duplicate_snapshots_on_cache_hit_and_no_fake_on_failure(temp_db, monkeypatch):
    """Cache hits and upstream failures must never create duplicate or fabricated snapshots."""
    monkeypatch.setattr(GoldAPIClient, "fetch_all_rates", lambda self, currency="INR": dict(MOCK_RATES_PAYLOAD))
    monkeypatch.setattr(
        DomesticAPIClient,
        "fetch_rates",
        lambda self: DomesticAPIClient.normalize_rates(SAMPLE_DOMESTIC_RAW),
    )

    app = create_app(api_key="test_key", cache_ttl=900, db_path=temp_db)
    with app.test_client() as c:
        # First call fetches fresh data -> 4 spot snapshots (24K, 22K, 18K, Silver) & 4 domestic
        assert c.get("/api/rates").status_code == 200
        assert c.get("/api/domestic").status_code == 200
        assert database.get_snapshot_count(temp_db) == 4
        assert database.get_domestic_snapshot_count(temp_db) == 4

        # Second call hits cache -> counts must remain unchanged
        assert c.get("/api/rates").status_code == 200
        assert c.get("/api/domestic").status_code == 200
        assert database.get_snapshot_count(temp_db) == 4
        assert database.get_domestic_snapshot_count(temp_db) == 4

    # Simulate upstream failure on a fresh manager -> 0 snapshots recorded
    fd, fail_db = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        database.init_db(fail_db)
        monkeypatch.setattr(GoldAPIClient, "fetch_all_rates", lambda self, currency="INR": (_ for _ in ()).throw(RuntimeError("upstream down")))
        monkeypatch.setattr(DomesticAPIClient, "fetch_rates", lambda self: (_ for _ in ()).throw(RuntimeError("domestic down")))

        fail_app = create_app(api_key="test_key", cache_ttl=900, db_path=fail_db)
        with fail_app.test_client() as fc:
            assert fc.get("/api/rates").status_code == 502
            assert fc.get("/api/domestic").status_code == 502
            assert database.get_snapshot_count(fail_db) == 0
            assert database.get_domestic_snapshot_count(fail_db) == 0
    finally:
        if os.path.exists(fail_db):
            os.remove(fail_db)


def test_history_validation_errors(client):
    bad_requests = [
        "/api/history?source=invalid",
        "/api/history?metal=platinum",
        "/api/history?metal=gold&purity=14K",
        "/api/history?metal=silver&purity=22K",
        "/api/history?range=180d",
        "/api/history?limit=abc",
    ]
    for url in bad_requests:
        res = client.get(url)
        assert res.status_code == 400, f"Expected 400 for {url}"
        body = res.get_json()
        assert body["success"] is False
        assert body["code"] == "VALIDATION_ERROR"


def test_comparison_exact_dates_only_and_no_interpolation(client, temp_db):
    """Comparison matches only exact shared calendar dates and reports unavailable when dates do not overlap."""
    ts1, d1 = _iso_days_ago(4)
    ts2, d2 = _iso_days_ago(2)
    ts3, d3 = _iso_days_ago(1)

    # Domestic on d1 and d2
    database.record_domestic_snapshots([
        {"timestamp": ts1, "date": d1, "metal": "gold", "purity": "24K", "session": "AM", "price_per_gram": 12400.0, "price_per_unit": 124000.0, "unit": "10 grams", "currency": "INR"},
        {"timestamp": ts2, "date": d2, "metal": "gold", "purity": "24K", "session": "PM", "price_per_gram": 12500.0, "price_per_unit": 125000.0, "unit": "10 grams", "currency": "INR"},
    ], db_path=temp_db)

    # Spot on d2 and d3 (only d2 overlaps!)
    database.record_snapshots([
        {"timestamp": ts2, "metal": "XAU", "purity": "24K", "price_per_gram": 7800.0, "currency": "INR"},
        {"timestamp": ts3, "metal": "XAU", "purity": "24K", "price_per_gram": 7850.0, "currency": "INR"},
    ], db_path=temp_db)

    res = client.get("/api/history?source=domestic&metal=gold&purity=24K&range=30d&compare=1")
    assert res.status_code == 200
    comp = res.get_json()["data"]["comparison"]
    assert comp["available"] is True
    assert len(comp["points"]) == 1
    assert comp["points"][0] == {
        "date": d2,
        "domestic_price": 12500.0,
        "domestic_session": "PM",
        "spot_price": 7800.0,
        "diff_inr": 4700.0,
    }

    # Silver has no overlapping dates -> available=False with reason
    res_no_overlap = client.get("/api/history?source=domestic&metal=silver&range=30d&compare=1")
    assert res_no_overlap.status_code == 200
    comp_none = res_no_overlap.get_json()["data"]["comparison"]
    assert comp_none["available"] is False
    assert comp_none["points"] == []
    assert "No overlapping calendar dates" in comp_none["reason"]


def test_trends_ui_elements_present(client):
    res = client.get("/")
    assert res.status_code == 200
    html = res.get_data(as_text=True)
    for el_id in (
        'id="trendsSourceDomestic"',
        'id="trendsSourceSpot"',
        'id="trendsSourceBadge"',
        'id="trendsMetalGold"',
        'id="trendsMetalSilver"',
        'id="trendsPurityWrapper"',
        'id="trendsRange7d"',
        'id="trendsRange30d"',
        'id="trendsRange90d"',
        'id="trendsRangeall"',
        'id="trendsCompareToggle"',
    ):
        assert el_id in html, f"Missing UI element {el_id}"
