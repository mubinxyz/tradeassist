# handlers/chart.py
import asyncio
import functools
import logging
import os
from io import BytesIO
from urllib.parse import urljoin

import requests
from telegram.ext import CommandHandler, ContextTypes
from telegram import Update

logger = logging.getLogger(__name__)

INTER_CHART_DELAY = float(os.getenv("INTER_CHART_DELAY", 0.05))
DEFAULT_OUTPUTSIZE = int(os.getenv("DEFAULT_OUTPUTSIZE", 200))
DEFAULT_TIMEFRAME = os.getenv("DEFAULT_TIMEFRAME", "15")
DATE_FORCED_OUTPUTSIZE = int(os.getenv("DATE_FORCED_OUTPUTSIZE", 9999))
API_BASE = os.getenv("TRADEASSIST_API", "http://127.0.0.1:5000/tradeassist/v1")
HTTP_TIMEOUT = int(os.getenv("TRADEASSIST_HTTP_TIMEOUT", 30))


def _merge_quoted_tokens(tokens: list[str]) -> list[str]:
    """
    Reconstruct tokens that were split inside quotes.
    Example: ['"2024-08-01', '14:30:00"'] -> ['"2024-08-01 14:30:00"']
    Supports single or double quotes.
    """
    merged = []
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if (isinstance(t, str) and ((t.startswith('"') and not t.endswith('"')) or (t.startswith("'") and not t.endswith("'")))):
            quote = t[0]
            buf = [t]
            i += 1
            while i < len(tokens) and not (isinstance(tokens[i], str) and tokens[i].endswith(quote)):
                buf.append(tokens[i])
                i += 1
            if i < len(tokens):
                buf.append(tokens[i])
                i += 1
            merged.append(" ".join(buf))
        else:
            merged.append(t)
            i += 1
    return merged


async def chart_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    /chart <symbols [required]> [timeframes default=15m] [outputsize default=200] [from_date] [to_date]

    Rules:
      - If two quoted dates provided, date-range mode -> outputsize = DATE_FORCED_OUTPUTSIZE.
      - Otherwise a positive integer in the third position sets outputsize.
      - Timeframe tokens are passed raw to the API (API will normalize).
      - Dates must be quoted if they contain spaces (e.g. "2024-08-01 14:30:00").
    """
    try:
        if len(context.args) < 1:
            await update.message.reply_text(
                "Usage: /chart <symbols> [timeframe=15] [outputsize=200] [from_date] [to_date]\n"
                "Examples:\n"
                "/chart EURUSD\n"
                "/chart EURUSD 15 300\n"
                "/chart EURUSD 60 \"2024-08-01 14:30:00\" \"2025-01-01 14:30:00\""
            )
            return

        raw_symbols = context.args[0]
        raw_timeframes = DEFAULT_TIMEFRAME
        outputsize = DEFAULT_OUTPUTSIZE
        from_date = None  # raw cleaned string (sent to API as-is)
        to_date = None

        # initial tokens (everything after the symbol)
        raw_tokens = context.args[1:]
        # merge quoted fragments so quoted date/time stays as one token
        tokens = _merge_quoted_tokens(raw_tokens)

        # helpers
        def parse_positive_int(tok):
            try:
                v = int(tok)
                return v if v > 0 else None
            except Exception:
                return None

        def clean_token(s: str) -> str:
            if not isinstance(s, str):
                return s
            s = s.strip()
            # remove surrounding matching quotes
            if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
                s = s[1:-1].strip()
            # remove stray leading/trailing quotes if any
            s = s.lstrip('"\'').rstrip('"\'').strip()
            return s

        def consume_date_like(tokens_list, idx):
            """
            Attempt to extract a date-like string starting at tokens_list[idx].
            Does NOT convert to unix timestamp; returns cleaned string and consumed_count.
            Supports:
              - single token (cleaned)
              - combined token + next_token (for unquoted "YYYY-MM-DD HH:MM:SS")
            Returns (cleaned_date_str_or_None, consumed_count)
            """
            if idx >= len(tokens_list):
                return None, 0

            # try single cleaned token
            t1 = clean_token(tokens_list[idx])
            # heuristics: if token looks like a date/time, accept it (contains digits and '-' or ':' or 'T')
            if any(ch in t1 for ch in "-:T") and any(ch.isdigit() for ch in t1):
                return t1, 1

            # try combine with next token (for unquoted multi-word datetime)
            if idx + 1 < len(tokens_list):
                combined = f"{tokens_list[idx]} {tokens_list[idx + 1]}"
                combined = clean_token(combined)
                if any(ch in combined for ch in "-:T") and any(ch.isdigit() for ch in combined):
                    return combined, 2

            return None, 0

        # parsing index
        i = 0

        # Step A: first token -> timeframe or date (if looks like date)
        if i < len(tokens):
            cand = tokens[i].strip()
            # quick heuristic: dates usually contain '-' or ':' or 'T' or ','
            if any(ch in cand for ch in "-:T,") and any(ch.isdigit() for ch in cand):
                ds, consumed = consume_date_like(tokens, i)
                if ds is not None:
                    from_date = ds
                    i += consumed
                else:
                    # fallback to treat as timeframe
                    raw_timeframes = tokens[i]
                    i += 1
            else:
                # treat as timeframe token (pass raw to API)
                raw_timeframes = tokens[i]
                i += 1

        # Step B: next token -> explicit outputsize or date
        if i < len(tokens):
            maybe_int = parse_positive_int(tokens[i])
            if maybe_int is not None:
                outputsize = maybe_int
                i += 1
            else:
                ds, consumed = consume_date_like(tokens, i)
                if ds is not None:
                    if from_date is None:
                        from_date = ds
                    else:
                        to_date = ds
                    i += consumed
                else:
                    await update.message.reply_text(
                        "⚠️ Third argument must be either a positive integer (outputsize) or a date (from_date). "
                        "Wrap multi-word dates in quotes (e.g. \"2024-08-01 14:30:00\")."
                    )
                    return

        # Step C: next token -> to_date or outputsize fallback
        if i < len(tokens):
            ds, consumed = consume_date_like(tokens, i)
            if ds is not None:
                if from_date is None:
                    from_date = ds
                else:
                    to_date = ds
                i += consumed
            else:
                maybe_int = parse_positive_int(tokens[i])
                if maybe_int is not None:
                    outputsize = maybe_int
                    i += 1
                else:
                    await update.message.reply_text(
                        "⚠️ Fourth argument must be to_date (date) or outputsize (positive integer). "
                        "Wrap multi-word dates in quotes (e.g. \"2024-08-01 14:30:00\")."
                    )
                    return

        # leftover tokens -> too many args
        if i < len(tokens):
            await update.message.reply_text("⚠️ Too many arguments. See /chart help for usage.")
            return

        # If any date provided, force outputsize
        if from_date is not None or to_date is not None:
            outputsize = DATE_FORCED_OUTPUTSIZE

        # Normalize symbols/timeframes only by splitting — do NOT call normalize_timeframe (API will do it)
        symbols = [s.strip() for s in raw_symbols.split(",") if s.strip()]
        if not symbols:
            await update.message.reply_text("⚠️ No valid symbols provided.")
            return

        raw_tfs = [t.strip() for t in raw_timeframes.split(",") if t.strip()]
        if not raw_tfs:
            await update.message.reply_text("⚠️ No valid timeframes provided.")
            return

        await update.message.reply_text(
            f"Generating charts for {len(symbols)} symbol(s) × {len(raw_tfs)} timeframe(s), "
            f"outputsize={outputsize}. This may take a moment..."
        )

        # generate charts via the backend /chart route
        loop = asyncio.get_running_loop()

        for symbol in symbols:
            for tf in raw_tfs:
                def do_get():
                    # Build request to /chart route
                    url = urljoin(API_BASE.rstrip("/") + "/", "chart")
                    params = {
                        "symbol": symbol,
                        "timeframe": tf,          # pass raw timeframe; API will normalize
                        "outputsize": int(outputsize),
                    }
                    # include optional from_date/to_date as raw strings (API may parse them later)
                    if from_date is not None:
                        params["from_date"] = from_date
                    if to_date is not None:
                        params["to_date"] = to_date

                    try:
                        resp = requests.get(url, params=params, timeout=HTTP_TIMEOUT)
                    except requests.RequestException as re:
                        raise RuntimeError(f"HTTP request failed: {re}")

                    # If server returned JSON error message
                    content_type = resp.headers.get("Content-Type", "")
                    if resp.status_code != 200:
                        # try parse JSON error if present
                        if "application/json" in content_type:
                            try:
                                j = resp.json()
                                if isinstance(j, dict) and j.get("error"):
                                    raise RuntimeError(f"API error: {j.get('error')}")
                            except Exception:
                                pass
                        # otherwise raise with status and short body
                        raise RuntimeError(f"API returned status {resp.status_code}: {resp.text[:200]}")

                    # expect an image (image/png) — accept any image/*
                    if not content_type or not content_type.startswith("image/"):
                        # maybe the API returned JSON success with error message
                        if "application/json" in content_type:
                            try:
                                j = resp.json()
                                if isinstance(j, dict) and j.get("error"):
                                    raise RuntimeError(f"API error: {j.get('error')}")
                            except Exception:
                                pass
                        # else continue and try to use the raw bytes

                    try:
                        img_bytes = resp.content
                        if not img_bytes:
                            raise RuntimeError("Empty image returned")
                        return img_bytes
                    except Exception as e:
                        raise RuntimeError(f"Failed to read image bytes: {e}")

                try:
                    img_bytes = await loop.run_in_executor(None, do_get)
                    buf = BytesIO(img_bytes)
                    try:
                        buf.seek(0)
                    except Exception:
                        pass

                    caption = f"⏱ Timeframe: {tf}, Symbol: {symbol.upper()}"
                    # use reply_photo to upload bytes buffer
                    await update.message.reply_photo(photo=buf, filename=f"{symbol}_{tf}.png", caption=caption)
                except Exception as e:
                    logger.exception("Error while fetching/generating chart from API")
                    await update.message.reply_text(f"⚠️ Failed to generate chart for {symbol} {tf}: {e}")

                await asyncio.sleep(INTER_CHART_DELAY)

    except Exception as e:
        logger.exception("Unhandled error in chart_command")
        await update.message.reply_text(f"⚠️ Unexpected error: {e}")


handler = CommandHandler("chart", chart_command)
