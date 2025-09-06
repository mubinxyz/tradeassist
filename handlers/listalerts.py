# handlers/listalerts.py
import os
import logging
from urllib.parse import urljoin
import requests
import asyncio

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import CommandHandler, CallbackQueryHandler, ContextTypes

# config values (expects config.py or fallback env)
try:
    from config import TRADEASSIST_API, REQUEST_TIMEOUT
except Exception:
    TRADEASSIST_API = os.getenv("TRADEASSIST_API", "http://127.0.0.1:5000/tradeassist/v1").rstrip("/")
    try:
        REQUEST_TIMEOUT = int(os.getenv("TRADEASSIST_TIMEOUT", "10"))
    except Exception:
        REQUEST_TIMEOUT = 10

logger = logging.getLogger(__name__)

# ---------- Helpers ----------

def _direction_display_from_value(direction):
    """Normalize direction display for either enum-like or string values."""
    try:
        if direction is None:
            return ""
        d = str(direction).upper()
        if d in ("ABOVE", "ABOVE.value", "AlertDirection.ABOVE"):
            return "Above"
        if d in ("BELOW", "BELOW.value", "AlertDirection.BELOW"):
            return "Below"
        return d.capitalize()
    except Exception:
        return str(direction)

def _build_alert_line(alert):
    """
    Build the single-line text describing an alert from a dict-like alert.
    Expected keys: symbol, target_price, timeframes, direction
    """
    symbol = alert.get("symbol", "?")
    tp = alert.get("target_price", "?")
    tf = alert.get("timeframes") or ""
    tf_str = ", ".join([t for t in str(tf).split(",") if t.strip()]) if tf else ""
    dir_display = _direction_display_from_value(alert.get("direction"))
    sign = "≥" if str(alert.get("direction", "")).lower().startswith("above") else "≤"
    return f"{symbol} {sign} {tp} ({tf_str}) — {dir_display}"

def build_alerts_message_and_keyboard(alerts: list, chat_id) -> tuple[str, InlineKeyboardMarkup | None]:
    """
    Given list of alert dicts (from API) and a chat id, return (text, reply_markup).
    Filters alerts to only those belonging to chat_id (user_chat_id or user_id).
    """
    if not alerts:
        return "📭 No active alerts.", None

    # Filter alerts for this chat
    my_alerts = []
    for a in alerts:
        try:
            # prefer explicit user_chat_id if present, otherwise match user_id
            user_chat_id = a.get("user_chat_id") or a.get("user_id")
            if user_chat_id is None:
                # if API stores `user` object, try to extract
                u = a.get("user")
                if isinstance(u, dict):
                    user_chat_id = u.get("chat_id") or u.get("id") or u.get("user_id")
            if user_chat_id is None:
                # skip alerts without ownership info
                continue
            # both can be strings or ints
            if str(user_chat_id) == str(chat_id):
                my_alerts.append(a)
        except Exception:
            continue

    if not my_alerts:
        return "📭 You don't have any alerts set.", None

    lines = []
    keyboard = []
    for alert in my_alerts:
        # Some endpoints return `alert_id` key
        aid = alert.get("alert_id") or alert.get("id") or alert.get("alertId")
        if aid is None:
            # skip if no id
            continue
        lines.append(_build_alert_line(alert))
        keyboard.append([
            InlineKeyboardButton(
                text=f"❌ Delete {alert.get('symbol','?')} {alert.get('target_price','?')}",
                callback_data=f"delete_alert:{aid}"
            )
        ])

    text = "\n".join(lines)
    reply_markup = InlineKeyboardMarkup(keyboard) if keyboard else None
    return text, reply_markup

# ---------- Handlers ----------

async def list_alerts_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /listalerts - fetch alerts from API and show those belonging to the caller.
    """
    chat_id = getattr(update.effective_chat, "id", None)
    if chat_id is None:
        await update.message.reply_text("⚠️ Could not determine chat id.")
        return

    loop = asyncio.get_running_loop()

    def do_get():
        try:
            resp = requests.get(urljoin(TRADEASSIST_API + "/", "alerts"), timeout=REQUEST_TIMEOUT)
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            logger.exception("GET /alerts failed: %s", e)
            raise

    try:
        alerts = await loop.run_in_executor(None, do_get)
        if alerts is None:
            alerts = []
    except Exception as e:
        await update.message.reply_text("⚠️ Failed to contact alerts API. Try again later.")
        return

    text, reply_markup = build_alerts_message_and_keyboard(alerts, chat_id)

    try:
        if reply_markup:
            await update.message.reply_text(text, reply_markup=reply_markup)
        else:
            await update.message.reply_text(text)
    except Exception:
        logger.exception("Failed to send listalerts message")
        await update.message.reply_text("⚠️ Failed to send alerts list.")

async def delete_alert_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    CallbackQuery handler for delete button. Expects callback_data like "delete_alert:<id>".
    Calls DELETE on API and updates the message to the remaining alerts.
    """
    query = update.callback_query
    await query.answer()

    # Parse alert id from callback_data
    try:
        alert_id = int(query.data.split(":", 1)[1])
    except Exception:
        await query.edit_message_text("⚠️ Invalid request.")
        return

    loop = asyncio.get_running_loop()

    def do_delete():
        try:
            resp = requests.delete(urljoin(TRADEASSIST_API + "/", f"delete/{alert_id}"), timeout=REQUEST_TIMEOUT)
            # Some setups return 200 with message; others 404 for missing
            if resp.status_code == 404:
                return {"deleted": False, "message": resp.text}
            resp.raise_for_status()
            return {"deleted": True, "message": resp.json() if resp.content else {}}
        except requests.HTTPError as he:
            logger.exception("HTTP error while deleting alert %s: %s", alert_id, he)
            return {"deleted": False, "message": str(he)}
        except Exception as e:
            logger.exception("Error while deleting alert %s: %s", alert_id, e)
            return {"deleted": False, "message": str(e)}

    try:
        result = await loop.run_in_executor(None, do_delete)
    except Exception:
        await query.edit_message_text("⚠️ Failed to contact API to delete alert.")
        return

    if not result.get("deleted"):
        # attempt to inform user but still refresh the list
        try:
            await query.edit_message_text("⚠️ Could not delete alert (it may already be gone). Refreshing list...")
        except Exception:
            pass
    else:
        try:
            await query.edit_message_text("🗑 Deleted. Refreshing list...")
        except Exception:
            pass

    # Re-fetch updated list and render new keyboard
    def do_get():
        try:
            resp = requests.get(urljoin(TRADEASSIST_API + "/", "alerts"), timeout=REQUEST_TIMEOUT)
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            logger.exception("GET /alerts failed when refreshing list: %s", e)
            return []

    try:
        alerts = await loop.run_in_executor(None, do_get)
    except Exception:
        alerts = []

    chat_id = getattr(query.from_user, "id", getattr(query.message.chat, "id", None))
    text, reply_markup = build_alerts_message_and_keyboard(alerts, chat_id)

    try:
        if reply_markup:
            await query.edit_message_text(text, reply_markup=reply_markup)
        else:
            await query.edit_message_text("📭 No active alerts.")
    except Exception:
        # Fallback: send a new message if editing fails
        try:
            if reply_markup:
                await query.message.reply_text(text, reply_markup=reply_markup)
            else:
                await query.message.reply_text("📭 No active alerts.")
        except Exception:
            logger.exception("Failed to update alerts message after delete.")

# Handler instances (import these into your bot setup)
list_alerts_handler = CommandHandler("listalerts", list_alerts_command)
delete_alert_handler = CallbackQueryHandler(delete_alert_callback, pattern=r"^delete_alert:\d+$")
