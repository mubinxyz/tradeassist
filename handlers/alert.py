# handlers/alert.py
import asyncio
import logging
import os
import requests
import base64
from io import BytesIO
from urllib.parse import urljoin

from telegram.ext import CommandHandler, ContextTypes
from telegram import Update

logger = logging.getLogger(__name__)

# Example: http://127.0.0.1:5000/tradeassist/v1
API_BASE = os.getenv("TRADEASSIST_API", "http://127.0.0.1:5000/tradeassist/v1")
INTER_CHART_DELAY = float(os.getenv("INTER_CHART_DELAY", 0.1))
HTTP_TIMEOUT = int(os.getenv("TRADEASS_HTTP_TIMEOUT", 30))


async def alert_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /alert SYMBOL PRICE [TIMEFRAMES] [OUTPUTSIZE]
    Creates an alert by calling the Flask API routes and returns charts the API generates.

    Uses POST {user_id, symbol, target_price, timeframes, outputsize} -> POST /alerts
    Expects response shape: {"alert": {...}, "charts": [ {"timeframe":..., "image": "data:image/png;base64,..."}, ... ] }
    """
    if len(context.args) < 2:
        await update.message.reply_text(
            "Usage: /alert SYMBOL PRICE [TIMEFRAMES] [OUTPUTSIZE]\n"
            "Example: /alert eurusd 1.2345 1,60 200"
        )
        return

    symbol = context.args[0].strip()
    price_raw = context.args[1].strip()
    tfs_raw = context.args[2].strip() if len(context.args) >= 3 else None

    # optional outputsize argument
    try:
        outputsize = int(context.args[3]) if len(context.args) >= 4 else 200
    except Exception:
        await update.message.reply_text("⚠️ Invalid outputsize. It must be an integer.")
        return

    # parse price
    try:
        target_price = float(price_raw)
    except Exception:
        await update.message.reply_text("⚠️ Invalid price format. Use something like: 1.2345")
        return

    # map Telegram user to API user_id (fallback to chat id)
    user_id = int(getattr(update.effective_user, "id", update.effective_chat.id))

    payload = {
        "user_id": int(user_id),
        "symbol": symbol,
        "target_price": target_price,
        "timeframes": tfs_raw or None,
        "outputsize": int(outputsize),
    }

    post_url = urljoin(API_BASE.rstrip("/") + "/", "alerts")

    loop = asyncio.get_running_loop()

    def do_post():
        """
        Perform the POST; if the server returns an HTTP error, try to extract a JSON "error"
        field (or raw body) and raise a RuntimeError with that message so the bot can show it.
        """
        try:
            resp = requests.post(post_url, json=payload, timeout=HTTP_TIMEOUT)
        except requests.RequestException as re:
            # network-level issue
            raise RuntimeError(f"HTTP request failed: {re}")

        # Try to parse JSON body regardless of status to extract helpful errors
        content_type = resp.headers.get("Content-Type", "")
        body_text = ""
        try:
            body_text = resp.text or ""
        except Exception:
            body_text = ""

        if resp.status_code >= 400:
            # try JSON error
            if "application/json" in content_type:
                try:
                    j = resp.json()
                    # common shapes: {"error": "..."} or {"message": "..."}
                    err = j.get("error") or j.get("message") or str(j)
                    raise RuntimeError(f"API error {resp.status_code}: {err}")
                except ValueError:
                    # invalid JSON; fallthrough to raw body
                    pass
                except Exception as e:
                    raise RuntimeError(f"API error {resp.status_code}: {e}")
            # fallback: include a short snippet of body
            snippet = (body_text[:400] + "...") if len(body_text) > 400 else body_text
            raise RuntimeError(f"API returned status {resp.status_code}: {snippet or resp.reason}")

        # success path: parse JSON (or raise if invalid)
        try:
            return resp.json()
        except ValueError as e:
            # Not JSON — unexpected. Surface raw text for debugging.
            raise RuntimeError(f"Invalid JSON response from API: {e}\nRaw: {body_text[:400]}")

    try:
        resp_json = await loop.run_in_executor(None, do_post)
    except Exception as e:
        # Show a helpful message and, if possible, detect common server-side causes.
        logger.exception("Failed to create alert via trade_api routes")
        msg = str(e)

        # Friendly hint for the "User not found" backend error
        if "User not found" in msg or "user not found" in msg.lower():
            # Your backend create_alert requires a "people" record with pid == user_id.
            # Inform the user and give a short instruction.
            await update.message.reply_text(
                "⚠️ Backend error: user not found. Your Telegram user/chat id isn't registered in the backend.\n\n"
                "If you expect the bot to create alerts for you, create a user record in the backend that matches your Telegram id "
                "(pid). Alternatively, run any setup flow you have that registers users, or ask the admin to add you.\n\n"
                f"Backend message: {msg}"
            )
            return

        # Generic error reply including backend message
        await update.message.reply_text(f"⚠️ Failed to create alert: {msg}")
        return

    # If the API returned an error object (some endpoints use {"error":...}) treat as failure
    if isinstance(resp_json, dict) and resp_json.get("error"):
        await update.message.reply_text(f"⚠️ API error: {resp_json.get('error')}")
        return

    # Response shape: {"alert": {...}, "charts":[ {"timeframe":..., "image": "data:image/png;base64,..."}, ... ] }
    alert_obj = resp_json.get("alert") if isinstance(resp_json, dict) else None
    charts = resp_json.get("charts", []) if isinstance(resp_json, dict) else []

    # confirmation about created alert (include duplicate hint if backend flagged it)
    try:
        if alert_obj:
            if alert_obj.get("_is_duplicate"):
                await update.message.reply_text(
                    f"ℹ️ Duplicate alert exists: {alert_obj.get('symbol')} {alert_obj.get('direction')} {alert_obj.get('target_price')} (ID: {alert_obj.get('alert_id')})"
                )
            else:
                await update.message.reply_text(
                    f"✅ Alert saved: {alert_obj.get('symbol')} {alert_obj.get('direction')} {alert_obj.get('target_price')} (ID: {alert_obj.get('alert_id')})"
                )
        else:
            await update.message.reply_text("✅ Alert saved.")
    except Exception:
        # don't break if reply fails
        pass

    # send charts encoded as data urls (or surface per-chart errors)
    for c in charts:
        # support two shapes: {"timeframe":..., "image":"data:..."} or {"timeframe":..., "error": "..."}
        tf = c.get("timeframe")
        img_data = c.get("image")
        err = c.get("error")

        if err:
            try:
                await update.message.reply_text(f"⚠️ Chart error for TF {tf}: {err}")
            except Exception:
                logger.exception("Failed to send chart error text")
            await asyncio.sleep(INTER_CHART_DELAY)
            continue

        if not img_data:
            await update.message.reply_text(f"⚠️ Chart for TF {tf} missing image and error from API.")
            await asyncio.sleep(INTER_CHART_DELAY)
            continue

        # image may be a data URL "data:image/png;base64,..." or bare base64 — handle both
        try:
            if isinstance(img_data, str) and img_data.startswith("data:image"):
                b64 = img_data.split(",", 1)[1]
            else:
                # try treat as bare base64 string (or bytes)
                b64 = img_data if isinstance(img_data, str) else None
                if b64 is None:
                    raise ValueError("Unsupported image payload")
            blob = base64.b64decode(b64)
            buf = BytesIO(blob)
            buf.seek(0)
            caption = f"⏱ Timeframe: {tf}, Symbol: {alert_obj.get('symbol') if alert_obj else symbol}"
            await update.message.reply_photo(photo=buf, caption=caption)
        except Exception as e:
            logger.exception("Failed to decode/send chart image")
            # attempt to show short friendly message to user
            try:
                await update.message.reply_text(f"⚠️ Failed to send chart for TF {tf}: {e}")
            except Exception:
                logger.exception("Also failed to send error text to user")
        # small delay between charts so Telegram doesn't choke
        await asyncio.sleep(INTER_CHART_DELAY)


handler = CommandHandler("alert", alert_command)
