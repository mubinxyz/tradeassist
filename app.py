# bot.py
import logging
import asyncio
from telegram.ext import Application
from config import LOG_LEVEL, BOT_TOKEN, ALERT_CHECK_INTERVAL
from handlers import start, help, price, chart, alert
from handlers.listalerts import list_alerts_handler, delete_alert_handler
# If you still need/keep backtest registration: from handlers.backtest import register_backtest_handlers

# alert checker job (bot-side) uses your API (it lives in utils/alert_checker.py)
from utils.alert_checker import check_alerts_job

# Setup logging
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=LOG_LEVEL
)
logger = logging.getLogger(__name__)


def main():
    """Start the Telegram bot (API-first)."""
    application = Application.builder().token(BOT_TOKEN).build()

    # Register handlers (these modules should expose handler variables)
    application.add_handler(start.handler)
    application.add_handler(help.handler)
    application.add_handler(price.handler)
    application.add_handler(chart.handler)
    application.add_handler(alert.handler)
    application.add_handler(list_alerts_handler)
    application.add_handler(delete_alert_handler)

    # If you have additional handlers that need registering:
    # register_backtest_handlers(application)  # if you imported it

    # Schedule background job that checks the API for pending alerts and notifies users.
    # check_alerts_job is an async function that expects context.bot available.
    try:
        # first run happens after 5s, then every ALERT_CHECK_INTERVAL seconds
        application.job_queue.run_repeating(check_alerts_job, interval=ALERT_CHECK_INTERVAL, first=5)
    except Exception as e:
        logger.exception("Failed to schedule alert checker job: %s", e)

    # Run polling (blocking call)
    logger.info("Bot is starting (polling)...")
    try:
        application.run_polling()
    except KeyboardInterrupt:
        logger.info("Bot stopped by user")
    except Exception:
        logger.exception("Bot stopped unexpectedly")


if __name__ == "__main__":
    main()
