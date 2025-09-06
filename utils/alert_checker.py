# utils/alert_checker.py (bot-side)
import asyncio
import functools
import logging
from collections import defaultdict
from typing import Optional, Dict, Any, List
import os
import requests
from urllib.parse import urljoin
from io import BytesIO

logger = logging.getLogger(__name__)
API_BASE = os.getenv("TRADEASSIST_API", "http://127.0.0.1:5000/tradeassist/v1")
DEFAULT_OUTPUTSIZE = 150
DEFAULT_TF = "60"

def _extract_price(price_resp) -> Optional[float]:
    if price_resp is None:
        return None
    if isinstance(price_resp, dict):
        for key in ("price", "last", "close", "ask", "bid", "last_price"):
            if key in price_resp and price_resp[key] is not None:
                try:
                    return float(price_resp[key])
                except Exception:
                    continue
        # fallback
        for v in price_resp.values():
            try:
                return float(v)
            except Exception:
                continue
        return None
    try:
        return float(price_resp)
    except Exception:
        return None

def _format_price_val(val) -> str:
    if val is None:
        return "N/A"
    try:
        return f"{float(val):.6f}"
    except Exception:
        return str(val)

async def check_alerts_job(context):
    """
    Periodic job executed by telegram bot's job_queue.
    'context' is telegram.ext.ContextTypes.DEFAULT_TYPE so use context.bot to send messages.
    """
    loop = asyncio.get_running_loop()

    # 1) load pending alerts from API
    try:
        def get_pending():
            resp = requests.get(urljoin(API_BASE + "/", "alerts"), timeout=15)
            resp.raise_for_status()
            return resp.json()
        pending = await loop.run_in_executor(None, get_pending)
    except Exception as e:
        logger.exception("Failed to GET pending alerts: %s", e)
        return

    if not pending:
        return

    # Group alerts by symbol
    alerts_by_symbol = defaultdict(list)
    for a in pending:
        try:
            sym = (a.get("symbol") or "").strip().upper()
        except Exception:
            sym = ""
        alerts_by_symbol[sym].append(a)

    for symbol, symbol_alerts in alerts_by_symbol.items():
        if not symbol:
            continue

        # fetch current price from API /price
        try:
            def get_price():
                resp = requests.get(urljoin(API_BASE + "/", "price"), params={"symbol": symbol}, timeout=10)
                resp.raise_for_status()
                return resp.json()
            price_resp = await loop.run_in_executor(None, get_price)
        except Exception as e:
            logger.warning("Price fetch failed for %s: %s", symbol, e)
            continue

        current_price = _extract_price(price_resp.get("price")) if isinstance(price_resp, dict) else _extract_price(price_resp)
        if current_price is None:
            logger.warning("Could not parse price for %s", symbol)
            continue

        # check each alert for trigger
        for alert in symbol_alerts:
            try:
                alert_id = alert.get("alert_id")
                target_price = None
                try:
                    target_price = float(alert.get("target_price"))
                except Exception:
                    continue

                dir_val = str(alert.get("direction") or "").upper()
                is_above = dir_val == "ABOVE"
                is_below = dir_val == "BELOW"
                # if direction missing, infer from relation
                if not (is_above or is_below):
                    if target_price > current_price:
                        is_above = True
                    else:
                        is_below = True

                triggered_now = False
                if is_above and current_price >= float(target_price):
                    triggered_now = True
                elif is_below and current_price <= float(target_price):
                    triggered_now = True

                if not triggered_now:
                    continue

                # mark via API: POST /alerts/<id>/trigger -> returns updated alert + price_snapshot
                def post_trigger():
                    resp = requests.post(urljoin(API_BASE + "/", f"alerts/{alert_id}/trigger"), timeout=10)
                    resp.raise_for_status()
                    return resp.json()
                try:
                    res = await loop.run_in_executor(None, post_trigger)
                except Exception as e:
                    logger.exception("Failed to POST trigger for %s: %s", alert_id, e)
                    continue

                updated = res.get("alert", res)
                price_snapshot = res.get("price_snapshot")

                # prepare message text (bot does message formatting, not API)
                cur_price_val = _extract_price(price_snapshot) if price_snapshot is not None else current_price
                cur_price_str = _format_price_val(cur_price_val)
                bid = price_snapshot.get("bid") if isinstance(price_snapshot, dict) else None
                ask = price_snapshot.get("ask") if isinstance(price_snapshot, dict) else None
                bid_str = _format_price_val(bid)
                ask_str = _format_price_val(ask)
                tp_str = _format_price_val(target_price)

                if dir_val == "ABOVE":
                    dir_text = "above"
                    cmp_symbol = "≥"
                elif dir_val == "BELOW":
                    dir_text = "below"
                    cmp_symbol = "≤"
                else:
                    dir_text = dir_val.lower()
                    cmp_symbol = ""

                msg_text = (
                    f"📢 *Price Alert Triggered!*\n"
                    f"Symbol: `{updated.get('symbol')}`\n"
                    f"Alert: {dir_text} {tp_str} ({cmp_symbol} {tp_str})\n"
                    f"Current Price: `{cur_price_str}`\n"
                    f"BID: `{bid_str}`  |  ASK: `{ask_str}`\n"
                    f"Alert ID: `{updated.get('alert_id','?')}`"
                )

                # send message to user (user_chat_id or user_id)
                chat_id = updated.get("user_chat_id") or updated.get("user_id")
                try:
                    await context.bot.send_message(chat_id=chat_id, text=msg_text, parse_mode="Markdown")
                except Exception:
                    logger.exception("Failed to send trigger message to %s", chat_id)

                # generate and send charts for each stored timeframe
                tfs_raw = updated.get("timeframes") or DEFAULT_TF
                tfs = [s.strip() for s in str(tfs_raw).split(",") if s.strip()]
                if not tfs:
                    tfs = [DEFAULT_TF]

                for tf in tfs:
                    try:
                        # fetch binary chart via API /chart
                        def get_chart_img():
                            resp = requests.get(urljoin(API_BASE + "/", "chart"), params={"symbol": updated.get("symbol"), "timeframe": tf, "outputsize": DEFAULT_OUTPUTSIZE}, timeout=30)
                            resp.raise_for_status()
                            return resp.content
                        img_bytes = await loop.run_in_executor(None, get_chart_img)
                        buf = BytesIO(img_bytes)
                        buf.seek(0)
                        await context.bot.send_photo(chat_id=chat_id, photo=buf, caption=f"⏱ Timeframe: {tf}, Symbol: {updated.get('symbol')}")
                    except Exception:
                        logger.exception("Failed to generate/send chart for alert %s tf=%s", alert_id, tf)

            except Exception as e:
                logger.exception("Failed while evaluating alert %s: %s", alert.get("alert_id"), e)

