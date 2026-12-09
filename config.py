import os
from dotenv import load_dotenv

load_dotenv()

GOLD_API_KEY = os.getenv("GOLD_API_KEY", "").strip()
BASE_URL = "https://goldapi.dev/api/v1"
CACHE_TTL_SECONDS = int(os.getenv("CACHE_TTL_SECONDS", "900"))

# Domestic India Bullion API (IBJA-published rates via India API)
DOMESTIC_API_URL = os.getenv("DOMESTIC_API_URL", "https://api.dharun.dev/v1/bullion")
DOMESTIC_CACHE_TTL_SECONDS = int(os.getenv("DOMESTIC_CACHE_TTL_SECONDS", "7200")) # 2 hours cache

# Exactly 11.6638 grams per 1 tola
TOLA_IN_GRAMS = 11.6638

# Persistent SQLite database in project directory
DB_PATH = os.getenv("DB_PATH", os.path.join(os.path.dirname(__file__), "rates.db"))
