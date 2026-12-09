import json
import math
import urllib.request
import urllib.error
from datetime import datetime, timezone, timedelta
from config import DOMESTIC_API_URL, TOLA_IN_GRAMS

class DomesticAPIClient:
    def __init__(self, api_url: str = DOMESTIC_API_URL, timeout: int = 10):
        self.api_url = api_url
        self.timeout = timeout

    def fetch_rates(self) -> dict:
        req = urllib.request.Request(
            self.api_url,
            headers={
                "User-Agent": "GoldSilverTracker-India/1.0",
                "Accept": "application/json"
            }
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"Domestic API responded with status HTTP {resp.status}")
                raw_bytes = resp.read()
                data = json.loads(raw_bytes.decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Domestic API HTTP error: {e.code} {e.reason}") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            reason = getattr(e, "reason", str(e))
            raise ConnectionError(f"Domestic API network error: {reason}") from e
        except json.JSONDecodeError as e:
            raise ValueError("Domestic API returned invalid JSON payload") from e

        return self.normalize_rates(data)

    @staticmethod
    def normalize_rates(raw_payload: dict) -> dict:
        if not isinstance(raw_payload, dict):
            raise ValueError("Invalid domestic API response: expected JSON object")

        data = raw_payload.get("data")
        if not isinstance(data, dict):
            raise ValueError("Missing 'data' object in domestic API response")

        date_str = data.get("date")
        if not date_str or not isinstance(date_str, str):
            raise ValueError("Missing or invalid 'date' in domestic API data")

        rates_list = data.get("rates")
        if not isinstance(rates_list, list) or len(rates_list) == 0:
            raise ValueError("Missing or empty 'rates' list in domestic API data")

        gold_dict = {}
        silver_dict = {}

        for item in rates_list:
            if not isinstance(item, dict):
                continue
            metal = item.get("metal", "").lower()
            purity = str(item.get("purity", "")).strip()
            karat = str(item.get("karat", "")).strip().upper()
            per_gram = item.get("perGram")
            rupees = item.get("rupees")
            unit = item.get("unit", "")
            session = item.get("session")
            change = item.get("change")
            prev_date = item.get("previousDate")

            if per_gram is None or isinstance(per_gram, bool):
                continue
            try:
                per_gram_num = float(per_gram)
            except (ValueError, TypeError):
                continue
            if not math.isfinite(per_gram_num) or per_gram_num <= 0:
                continue

            per_gram_val = round(per_gram_num, 2)
            rupees_num = None
            if rupees is not None and not isinstance(rupees, bool):
                try:
                    r_val = float(rupees)
                    if math.isfinite(r_val) and r_val > 0:
                        rupees_num = r_val
                except (ValueError, TypeError):
                    rupees_num = None

            if metal == "gold":
                # Match 24K (999), 22K (916), 18K (750)
                grade_key = None
                if karat == "24K" or purity == "999":
                    grade_key = "24K"
                elif karat == "22K" or purity == "916":
                    grade_key = "22K"
                elif karat == "18K" or purity == "750":
                    grade_key = "18K"

                if grade_key:
                    gold_dict[grade_key] = {
                        "purity": purity,
                        "karat": grade_key,
                        "per_gram": per_gram_val,
                        "per_10g": rupees_num if "10" in unit and rupees_num is not None else round(per_gram_val * 10, 2),
                        "per_tola": round(per_gram_val * TOLA_IN_GRAMS, 2),
                        "unit": unit,
                        "session": session,
                        "change": change,
                        "previous_date": prev_date
                    }

            elif metal == "silver":
                # Silver 999
                if purity == "999":
                    silver_dict["999"] = {
                        "purity": "999",
                        "per_gram": per_gram_val,
                        "per_10g": round(per_gram_val * 10, 2),
                        "per_tola": round(per_gram_val * TOLA_IN_GRAMS, 2),
                        "per_kg": rupees_num if "kg" in unit.lower() and rupees_num is not None else round(per_gram_val * 1000, 2),
                        "unit": unit,
                        "session": session,
                        "change": change,
                        "previous_date": prev_date
                    }

        if not gold_dict or "24K" not in gold_dict:
            raise ValueError("Domestic API response did not contain required 24K gold rates")

        meta = raw_payload.get("meta", {})
        source_meta = meta.get("source", {}) if isinstance(meta, dict) else {}

        now_utc = datetime.now(timezone.utc)
        now_iso = now_utc.isoformat()
        ist = timezone(timedelta(hours=5, minutes=30))
        current_calendar_date = datetime.now(ist).strftime("%Y-%m-%d")

        # Stale labeling: if publish date is older than today (IST), mark status
        is_today = (date_str == current_calendar_date)

        return {
            "source_type": "domestic_benchmark",
            "provider": "India API (IBJA-published data)",
            "provider_url": "https://api.dharun.dev/docs/bullion",
            "ibja_url": "https://ibjarates.com/",
            "attribution": source_meta.get("attribution", "Rates published by India Bullion and Jewellers Association (ibjarates.com), without GST and making charges."),
            "date": date_str,
            "session": gold_dict["24K"].get("session"),
            "is_current_calendar_day": is_today,
            "status": "current" if is_today else "closed_market_or_holiday",
            "retrieved_at": source_meta.get("retrieved", now_iso),
            "fetched_at": now_iso,
            "currency": "INR",
            "gold": gold_dict,
            "silver": silver_dict.get("999", {})
        }
