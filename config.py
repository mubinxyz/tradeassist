# config.py
from dotenv import load_dotenv
import os
import logging

# Load .env in project root
load_dotenv()

# Required
BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is not set in environment (.env)")

# Logging level
_LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
LOG_LEVEL = getattr(logging, _LOG_LEVEL, logging.INFO)

# API base (your Flask API). No trailing slash.
TRADEASSIST_API = os.getenv("TRADEASSIST_API", "http://127.0.0.1:5000/tradeassist/v1").rstrip("/")

# Public host (optional, used by some handlers)
PUBLIC_HOST = os.getenv("PUBLIC_HOST")

# Network / runtime tuning
REQUEST_TIMEOUT = int(os.getenv("TRADEASSIST_TIMEOUT", "10"))   # seconds for API calls
ALERT_CHECK_INTERVAL = int(os.getenv("ALERT_CHECK_INTERVAL", "10"))  # seconds between alert checks

# Export a small config dict if you prefer
CFG = {
    "BOT_TOKEN": BOT_TOKEN,
    "LOG_LEVEL": LOG_LEVEL,
    "TRADEASSIST_API": TRADEASSIST_API,
    "PUBLIC_HOST": PUBLIC_HOST,
    "REQUEST_TIMEOUT": REQUEST_TIMEOUT,
    "ALERT_CHECK_INTERVAL": ALERT_CHECK_INTERVAL,
}
