# handlers/price.py
from telegram import Update
from telegram.ext import CommandHandler, ContextTypes
import logging
import os
import requests
import asyncio
from urllib.parse import urljoin

logger = logging.getLogger(__name__)

API_BASE = os.getenv("TRADEASSIST_API", "http://127.0.0.1:5000/tradeassist/v1")

async def price_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle /price [SYMBOL] command via Flask API."""
    if not context.args:
        await update.message.reply_text("⚠️ Please provide a symbol, e.g., /price EURUSD")
        return

    symbol = context.args[0].strip().upper()

    try:
        loop = asyncio.get_running_loop()
        def do_req():
            # call /price?symbol=...
            resp = requests.get(urljoin(API_BASE + "/", "price"), params={"symbol": symbol}, timeout=10)
            resp.raise_for_status()
            return resp.json()
        data = await loop.run_in_executor(None, do_req)

        # data is like {"symbol":"BTCUSD","price": <number|dict>}
        price_val = data.get("price")
        def fmt_val(v):
            if v is None:
                return "N/A"
            try:
                return f"{float(v):.6f}"
            except Exception:
                return str(v)

        if isinstance(price_val, dict):
            price = price_val.get("price") or price_val.get("last") or price_val.get("close") or price_val.get("last_price")
            bid = price_val.get("bid")
            ask = price_val.get("ask")
        else:
            price = price_val
            bid = None
            ask = None

        await update.message.reply_text(
            f"💹 Price for {symbol}:\n"
            f"Price: {fmt_val(price)}"
        )

    except requests.HTTPError as e:
        logger.exception("HTTP error in /price handler")
        await update.message.reply_text(f"❌ Could not fetch price for '{symbol}'.")
    except Exception as e:
        logger.exception("Error in /price handler")
        await update.message.reply_text(f"⚠️ Error fetching price: {e}")

handler = CommandHandler("price", price_command)
