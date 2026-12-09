import time
from datetime import datetime, timezone
import database
from gold_api import GoldAPIClient
from config import GOLD_API_KEY, CACHE_TTL_SECONDS, DB_PATH

def compute_daily_change(current_price: float, prev_snapshot: dict | None) -> dict:
    if not prev_snapshot:
        return {
            "has_change": False,
            "diff": None,
            "percent": None,
            "previous_price": None,
            "previous_date": None,
            "message": "Daily change will appear once sufficient history is available."
        }

    prev_price = prev_snapshot.get("price_per_gram")
    prev_ts = prev_snapshot.get("timestamp", "")
    prev_date = prev_ts[:10] if prev_ts else None

    if prev_price is None or prev_price <= 0:
        return {
            "has_change": False,
            "diff": None,
            "percent": None,
            "previous_price": prev_price,
            "previous_date": prev_date,
            "message": "Daily change will appear once sufficient history is available."
        }

    diff = round(current_price - prev_price, 2)
    percent = round((diff / prev_price) * 100, 2)

    return {
        "has_change": True,
        "diff": diff,
        "percent": percent,
        "previous_price": round(prev_price, 2),
        "previous_date": prev_date,
        "message": None
    }

class RateManager:
    def __init__(self, api_key: str = GOLD_API_KEY, cache_ttl: int = CACHE_TTL_SECONDS, db_path: str = DB_PATH):
        self.api_key = api_key
        self.cache_ttl = cache_ttl
        self.db_path = db_path
        self.client = GoldAPIClient(api_key)
        self.memory_cache: dict | None = None
        self.last_fetch_time: float = 0.0

        # Ensure database tables exist
        database.init_db(self.db_path)

        # Recover last successful response from SQLite upon startup
        persisted = database.load_last_response(self.db_path)
        if persisted:
            self.memory_cache = persisted
            # Keep last_fetch_time 0 so it will consider fetching if requested and key is valid,
            # but has immediately available data for display without crashing

    def get_rates(self, force: bool = False) -> dict:
        """
        Retrieves current rates respecting the 15-minute cache.
        If force is True, checks whether the cache is already fresh to prevent API quota drain.
        """
        now = time.time()
        time_since_fetch = now - self.last_fetch_time

        # Check if cache is still active
        if self.memory_cache and self.last_fetch_time > 0 and time_since_fetch < self.cache_ttl:
            remaining_seconds = int(self.cache_ttl - time_since_fetch)
            res = dict(self.memory_cache)
            res["cache_info"] = {
                "is_cached": True,
                "seconds_remaining": remaining_seconds,
                "status": "rate_limited_cached" if force else "fresh_cache"
            }
            return self._attach_daily_changes(res)

        # Cache is expired or no memory cache exists
        try:
            fresh_rates = self.client.fetch_all_rates(currency="INR")
            fetch_iso = datetime.now(timezone.utc).isoformat()
            fresh_rates["fetched_at"] = fetch_iso
            
            # Persist the successful response in SQLite
            database.save_last_response(fresh_rates, self.db_path)

            # Record historical snapshots ONLY on successful fresh response
            snapshots = []
            for purity, rates in fresh_rates.get("gold", {}).items():
                snapshots.append({
                    "timestamp": fetch_iso,
                    "metal": "XAU",
                    "purity": purity,
                    "price_per_gram": rates["per_gram"],
                    "currency": "INR"
                })
            if "per_gram" in fresh_rates.get("silver", {}):
                snapshots.append({
                    "timestamp": fetch_iso,
                    "metal": "XAG",
                    "purity": "Standard",
                    "price_per_gram": fresh_rates["silver"]["per_gram"],
                    "currency": "INR"
                })
            database.record_snapshots(snapshots, self.db_path)

            # Evaluate active alerts ONLY on fresh successful API response
            triggered_alerts = self.evaluate_alerts(fresh_rates, fetch_iso)
            fresh_rates["newly_triggered_alerts"] = triggered_alerts

            # Update in-memory state
            self.memory_cache = fresh_rates
            self.last_fetch_time = now

            res = dict(fresh_rates)
            res["cache_info"] = {
                "is_cached": False,
                "seconds_remaining": self.cache_ttl,
                "status": "fresh_api_response"
            }
            return self._attach_daily_changes(res)

        except (ValueError, PermissionError):
            # Configuration and authentication errors must be reported directly
            raise
        except Exception as e:
            # Fall back to SQLite persisted response for transient network/server issues
            persisted = database.load_last_response(self.db_path)
            if persisted:
                res = dict(persisted)
                res["cache_info"] = {
                    "is_cached": True,
                    "status": "stale_fallback",
                    "error_warning": str(e)
                }
                res["newly_triggered_alerts"] = []
                return self._attach_daily_changes(res)
            raise e

    def evaluate_alerts(self, rates: dict, timestamp: str | None = None) -> list[dict]:
        """
        Evaluates active alerts against fresh successful rates.
        Returns newly triggered alerts.
        """
        active_alerts = database.get_alerts(status="active", db_path=self.db_path)
        if not active_alerts:
            return []

        triggered_now = []
        now_iso = timestamp or datetime.now(timezone.utc).isoformat()
        gold_rates = rates.get("gold", {})
        silver_rates = rates.get("silver", {})

        for alert in active_alerts:
            metal = alert["metal"].lower()
            purity = alert["purity"]
            condition = alert["condition"].lower()
            target = alert["target_price"]

            current_price = None
            if metal in ("gold", "xau"):
                purity_data = gold_rates.get(purity)
                if purity_data and "per_gram" in purity_data:
                    current_price = purity_data["per_gram"]
            elif metal in ("silver", "xag"):
                if "per_gram" in silver_rates:
                    current_price = silver_rates["per_gram"]

            if current_price is None:
                continue

            should_trigger = False
            if condition == "above" and current_price >= target:
                should_trigger = True
            elif condition == "below" and current_price <= target:
                should_trigger = True

            if should_trigger:
                updated = database.trigger_alert(alert["id"], current_price, now_iso, self.db_path)
                if updated:
                    t_alert = dict(alert)
                    t_alert["status"] = "triggered"
                    t_alert["triggered_at"] = now_iso
                    t_alert["triggered_price"] = current_price
                    triggered_now.append(t_alert)

        return triggered_now

    def _attach_daily_changes(self, res: dict) -> dict:
        ts = res.get("updated_at") or res.get("fetched_at") or datetime.now(timezone.utc).isoformat()
        daily_changes = {}

        # Gold comparisons
        gold_data = res.get("gold", {})
        for purity in ("24K", "22K", "18K"):
            if purity in gold_data and "per_gram" in gold_data[purity]:
                current_p = gold_data[purity]["per_gram"]
                prev = database.get_previous_day_snapshot(metal="XAU", purity=purity, current_timestamp=ts, db_path=self.db_path)
                change = compute_daily_change(current_p, prev)
                gold_data[purity]["daily_change"] = change
                daily_changes[purity] = change

        # Silver comparison
        silver_data = res.get("silver", {})
        if "per_gram" in silver_data:
            current_p = silver_data["per_gram"]
            prev = database.get_previous_day_snapshot(metal="XAG", purity="Standard", current_timestamp=ts, db_path=self.db_path)
            change = compute_daily_change(current_p, prev)
            silver_data["daily_change"] = change
            daily_changes["silver"] = change

        res["daily_change"] = daily_changes
        return res

    def get_history(self, metal: str = "XAU", purity: str = "24K", limit: int | None = 50, days: int | None = None) -> dict:
        snapshots = database.get_historical_snapshots(
            metal=metal, purity=purity, limit=limit, days=days, db_path=self.db_path
        )
        total_count = database.get_snapshot_count(self.db_path)
        return {
            "source": "spot",
            "metal": metal,
            "purity": purity,
            "days": days,
            "count": len(snapshots),
            "total_available": total_count,
            "has_sufficient_data": len(snapshots) >= 3,
            "snapshots": list(reversed(snapshots)) # chronological order
        }
