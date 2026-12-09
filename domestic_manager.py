import time
from datetime import datetime, timezone
import database
from domestic_api import DomesticAPIClient
from config import DOMESTIC_API_URL, DOMESTIC_CACHE_TTL_SECONDS, DB_PATH

class DomesticRateManager:
    def __init__(self, api_url: str = DOMESTIC_API_URL, cache_ttl: int = DOMESTIC_CACHE_TTL_SECONDS, db_path: str = DB_PATH):
        self.api_url = api_url
        self.cache_ttl = cache_ttl
        self.db_path = db_path
        self.client = DomesticAPIClient(api_url=api_url)
        self.memory_cache: dict | None = None
        self.last_fetch_time: float = 0.0

        database.init_db(self.db_path)

        persisted = database.load_last_domestic_response(self.db_path)
        if persisted:
            self.memory_cache = persisted

    def get_rates(self, force: bool = False) -> dict:
        now = time.time()
        time_since_fetch = now - self.last_fetch_time

        # Check 2-hour cache (bypassed on force=True)
        if not force and self.memory_cache and self.last_fetch_time > 0 and time_since_fetch < self.cache_ttl:
            remaining_seconds = int(self.cache_ttl - time_since_fetch)
            res = dict(self.memory_cache)
            res["cache_info"] = {
                "is_cached": True,
                "seconds_remaining": remaining_seconds,
                "status": "fresh_cache"
            }
            return res

        try:
            fresh_rates = self.client.fetch_rates()
            fetch_iso = datetime.now(timezone.utc).isoformat()
            fresh_rates["fetched_at"] = fetch_iso

            # Persist in SQLite
            database.save_last_domestic_response(fresh_rates, self.db_path)

            # Record domestic snapshots strictly separated from international spot snapshots
            snapshots = []
            for grade, r in fresh_rates.get("gold", {}).items():
                snapshots.append({
                    "timestamp": fetch_iso,
                    "date": fresh_rates.get("date", ""),
                    "metal": "gold",
                    "purity": grade,
                    "session": r.get("session"),
                    "price_per_gram": r.get("per_gram", 0.0),
                    "price_per_unit": r.get("per_10g", 0.0),
                    "unit": "10 grams",
                    "currency": "INR"
                })
            sil = fresh_rates.get("silver", {})
            if sil and "per_gram" in sil:
                snapshots.append({
                    "timestamp": fetch_iso,
                    "date": fresh_rates.get("date", ""),
                    "metal": "silver",
                    "purity": "999",
                    "session": sil.get("session"),
                    "price_per_gram": sil.get("per_gram", 0.0),
                    "price_per_unit": sil.get("per_kg", 0.0),
                    "unit": "1 kg",
                    "currency": "INR"
                })
            database.record_domestic_snapshots(snapshots, self.db_path)

            self.memory_cache = fresh_rates
            self.last_fetch_time = now

            res = dict(fresh_rates)
            res["cache_info"] = {
                "is_cached": False,
                "seconds_remaining": self.cache_ttl,
                "status": "fresh_api_response"
            }
            return res

        except Exception as e:
            # Fall back to SQLite persisted response on network failure
            persisted = database.load_last_domestic_response(self.db_path)
            if persisted:
                res = dict(persisted)
                res["status"] = "stale"
                res["is_stale"] = True
                res["cache_info"] = {
                    "is_cached": True,
                    "status": "stale_fallback",
                    "error_warning": str(e)
                }
                return res
            raise e

    def get_history(self, metal: str = "gold", purity: str = "24K", limit: int | None = 50, days: int | None = None) -> dict:
        snapshots = database.get_domestic_snapshots(
            metal=metal, purity=purity, limit=limit, days=days, db_path=self.db_path
        )
        total_count = database.get_domestic_snapshot_count(self.db_path)
        latest = snapshots[0] if snapshots else None
        return {
            "source": "domestic",
            "metal": metal,
            "purity": purity,
            "days": days,
            "count": len(snapshots),
            "total_available": total_count,
            "has_sufficient_data": len(snapshots) >= 3,
            "latest_session": {
                "date": latest.get("date"),
                "session": latest.get("session"),
                "price_per_gram": latest.get("price_per_gram")
            } if latest else None,
            "snapshots": list(reversed(snapshots))  # chronological order
        }
