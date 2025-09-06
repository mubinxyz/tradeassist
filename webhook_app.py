# webhook_app.py
import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, HTTPException
from telegram import Update
from telegram.ext import Application
import asyncio
# import uvicorn

from config import BOT_TOKEN, PUBLIC_HOST, LOG_LEVEL, ALERT_CHECK_INTERVAL
from handlers import start, help, price, chart, alert
from handlers.listalerts import list_alerts_handler, delete_alert_handler
from utils.alert_checker import check_alerts_job

# Setup logging
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=LOG_LEVEL
)
logger = logging.getLogger(__name__)

# Global variables for lifespan management
application: Application = None
job_task: asyncio.Task = None # To hold the background job task if needed

@asynccontextmanager
async def lifespan(app: FastAPI):
    global application
    logger.info("Starting up application...")
    
    # --- Startup Logic ---
    # Build the Application
    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .build()
    )

    # Register command/message handlers
    application.add_handler(start.handler)
    application.add_handler(help.handler)
    application.add_handler(price.handler)
    application.add_handler(chart.handler)
    application.add_handler(alert.handler)
    application.add_handler(list_alerts_handler)
    application.add_handler(delete_alert_handler)

    # Schedule background job to check alerts via API
    try:
        application.job_queue.run_repeating(
            check_alerts_job,
            interval=ALERT_CHECK_INTERVAL,
            first=5
        )
    except Exception as e:
        logger.exception("Failed to schedule alert checker job: %s", e)

    # Start the bot (no polling)
    await application.initialize()
    await application.start()

    # Set webhook
    if PUBLIC_HOST:
        webhook_url = f"{PUBLIC_HOST}/webhook/{BOT_TOKEN}"
        await application.bot.set_webhook(url=webhook_url)
        logger.info(f"Webhook set to {webhook_url}")
    else:
        logger.warning("PUBLIC_HOST is not set. Webhook might not be configured correctly.")

    # Yield control to the application
    yield

    # --- Shutdown Logic ---
    logger.info("Shutting down application...")
    if application:
        await application.stop()
        await application.shutdown()
    # Optionally cancel the background job task if it was stored
    # if job_task and not job_task.done():
    #     job_task.cancel()
    #     try:
    #         await job_task
    #     except asyncio.CancelledError:
    #         pass

# Initialize FastAPI app with lifespan
app = FastAPI(lifespan=lifespan)

@app.post(f"/webhook/{BOT_TOKEN}")
async def webhook_handler(request: Request):
    global application
    if not application:
        logger.error("Application not initialized")
        raise RuntimeError("Application not initialized")

    # Parse the update from Telegram
    try:
        json_data = await request.json()
        update = Update.de_json(json_data, application.bot)
    except Exception as e:
        logger.error("Failed to parse update: %s", e)
        raise HTTPException(status_code=400, detail="Bad Request")

    # Process the update asynchronously
    await application.process_update(update)
    return {"status": "ok"}

# if __name__ == "__main__":
#     uvicorn.run(app, host="0.0.0.0", port=8443, log_level="info")