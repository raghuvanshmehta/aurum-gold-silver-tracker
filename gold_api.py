import math
import requests
from config import BASE_URL, TOLA_IN_GRAMS

def _positive_finite_float(val) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (ValueError, TypeError):
        return None
    return num if (math.isfinite(num) and num > 0) else None

class GoldAPIClient:
    def __init__(self, api_key: str, base_url: str = BASE_URL):
        self.api_key = api_key.strip() if api_key else ""
        self.base_url = base_url.rstrip("/")

    def _headers(self) -> dict:
        if not self.api_key:
            raise ValueError("GOLD_API_KEY is not configured in .env. Please set your API key.")
        return {
            "X-API-Key": self.api_key,
            "Accept": "application/json"
        }

    def _get(self, endpoint: str) -> dict:
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        headers = self._headers()
        try:
            response = requests.get(url, headers=headers, timeout=10)
        except requests.RequestException as e:
            raise ConnectionError(f"Network error contacting goldApi.dev: {str(e)}")

        if response.status_code in (401, 403):
            raise PermissionError("Authentication failed: Invalid or unauthorized GOLD_API_KEY on goldApi.dev.")
        if response.status_code == 429:
            raise RuntimeError("Rate limit reached on goldApi.dev (100 req/hr). Please wait.")
        if not response.ok:
            raise RuntimeError(f"goldApi.dev error ({response.status_code}): {response.text}")

        try:
            return response.json()
        except ValueError:
            raise RuntimeError("Invalid JSON received from goldApi.dev.")

    def fetch_karats(self, currency: str = "INR") -> dict:
        """Fetches all gold purities in one request via /karat?currency=INR."""
        return self._get(f"/karat?currency={currency}")

    def fetch_silver(self, currency: str = "INR") -> dict:
        """Fetches silver spot rate via /price/XAG/INR."""
        return self._get(f"/price/XAG/{currency}")

    def fetch_all_rates(self, currency: str = "INR") -> dict:
        """
        Fetches gold purities and silver spot in 2 requests.
        Normalizes response fields: gram, 10 grams, 1 tola (11.6638g), and 1 kg.
        """
        karat_data = self.fetch_karats(currency)
        silver_data = self.fetch_silver(currency)
        return self.normalize_rates(karat_data, silver_data, currency)

    @staticmethod
    def normalize_rates(karat_data: dict, silver_data: dict, currency: str = "INR") -> dict:
        # Extract timestamp: prioritize 'updatedAt'
        updated_at = karat_data.get("updatedAt") or silver_data.get("updatedAt") or karat_data.get("timestamp") or ""

        gold_rates = {}

        # 1. Official schema: parse karats array where each item has 'karat' and 'gram'
        if "karats" in karat_data and isinstance(karat_data["karats"], list):
            for item in karat_data["karats"]:
                raw_k = str(item.get("karat", "")).strip().upper()
                if not raw_k.endswith("K") and raw_k.isdigit():
                    raw_k = f"{raw_k}K"
                if raw_k in ("24K", "22K", "18K"):
                    g_price = _positive_finite_float(item.get("gram"))
                    if g_price is not None:
                        gold_rates[raw_k] = {
                            "per_gram": round(g_price, 2),
                            "per_10g": round(g_price * 10, 2),
                            "per_tola": round(g_price * TOLA_IN_GRAMS, 2)
                        }

        # 2. Fallback for flat dictionary formats (e.g. price_gram_24k or 24k)
        if not gold_rates:
            purity_keys = {
                "24K": ["price_gram_24k", "24k", "24K"],
                "22K": ["price_gram_22k", "22k", "22K"],
                "18K": ["price_gram_18k", "18k", "18K"]
            }
            for purity, possible_keys in purity_keys.items():
                gram_price = None
                for key in possible_keys:
                    if key in karat_data:
                        gram_price = _positive_finite_float(karat_data[key])
                        if gram_price is not None:
                            break
                if gram_price is not None:
                    gold_rates[purity] = {
                        "per_gram": round(gram_price, 2),
                        "per_10g": round(gram_price * 10, 2),
                        "per_tola": round(gram_price * TOLA_IN_GRAMS, 2)
                    }

        if not gold_rates:
            raise ValueError("GoldAPI response did not contain valid gold rates.")

        # Silver calculation: 'gram' is directly the price per gram in requested currency
        silver_gram = None
        if "gram" in silver_data:
            silver_gram = _positive_finite_float(silver_data["gram"])
        elif "price_gram" in silver_data:
            silver_gram = _positive_finite_float(silver_data["price_gram"])
        elif "price" in silver_data:
            p = _positive_finite_float(silver_data["price"])
            if p is not None:
                # Only convert if 'gram' is absent and 'price' is denominated in oz
                if silver_data.get("unit") in ("troy_ounce", "oz", "ounce"):
                    silver_gram = p / 31.1034768
                else:
                    silver_gram = p

        silver_rates = {}
        if silver_gram is not None:
            silver_rates = {
                "per_gram": round(silver_gram, 2),
                "per_10g": round(silver_gram * 10, 2),
                "per_tola": round(silver_gram * TOLA_IN_GRAMS, 2),
                "per_kg": round(silver_gram * 1000, 2)
            }

        return {
            "currency": currency,
            "updated_at": updated_at,
            "gold": gold_rates,
            "silver": silver_rates,
            "attribution": {
                "provider": "goldApi.dev",
                "url": "https://goldapi.dev/"
            }
        }
