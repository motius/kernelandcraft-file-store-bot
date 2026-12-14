from __future__ import annotations

import asyncio
import logging
import os
from contextlib import suppress
from typing import Any

from dotenv import load_dotenv

load_dotenv()

import uvicorn
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from bot import deliver_file, router
from database import Database
from mpesa import DarajaClient

logging.basicConfig(
    level=getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger(__name__)

app = FastAPI(title="Telegram Publisher Bot")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/mpesa/callback")
async def mpesa_callback(request: Request) -> JSONResponse:
    payload: dict[str, Any] = await request.json()
    callback = payload.get("Body", {}).get("stkCallback", {})
    checkout_id = callback.get("CheckoutRequestID")
    result_code = str(callback.get("ResultCode", ""))
    if not checkout_id:
        return JSONResponse({"ResultCode": 0, "ResultDesc": "Accepted"})

    db: Database = request.app.state.db
    bot: Bot = request.app.state.bot
    transaction = await db.get_transaction_by_checkout(checkout_id)
    if not transaction:
        logger.warning("Received callback for unknown checkout request %s", checkout_id)
        return JSONResponse({"ResultCode": 0, "ResultDesc": "Accepted"})

    if result_code != "0":
        await db.mark_transaction_failed(checkout_id, callback.get("ResultDesc", "Payment failed"))
        try:
            await bot.send_message(
                int(transaction["telegram_user_id"]),
                "The M-Pesa payment was not completed. Open the channel post and try again.",
            )
        except Exception:
            logger.exception("Could not notify user about failed payment")
        return JSONResponse({"ResultCode": 0, "ResultDesc": "Accepted"})

    metadata = {item.get("Name"): item.get("Value") for item in callback.get("CallbackMetadata", {}).get("Item", [])}
    receipt = metadata.get("MpesaReceiptNumber")
    changed = await db.mark_transaction_paid(int(transaction["id"]), str(receipt) if receipt else None)
    if changed:
        item = await db.get_item(transaction["item_code"])
        if item:
            try:
                await deliver_file(bot, item, int(transaction["telegram_user_id"]))
                await bot.send_message(int(transaction["telegram_user_id"]), "Payment confirmed. Your file is above.")
            except Exception:
                logger.exception("Payment succeeded but file delivery failed for transaction %s", transaction["id"])
    return JSONResponse({"ResultCode": 0, "ResultDesc": "Accepted"})


async def run() -> None:
    bot = Bot(token=os.environ["BOT_TOKEN"], default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dispatcher = Dispatcher()
    dispatcher.include_router(router)
    db = Database()
    await db.connect()
    mpesa = DarajaClient()
    app.state.db = db
    app.state.bot = bot
    app.state.mpesa = mpesa

    config = uvicorn.Config(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")), log_level="info")
    server = uvicorn.Server(config)
    web_task = asyncio.create_task(server.serve(), name="fastapi")
    polling_task = asyncio.create_task(dispatcher.start_polling(bot, db=db, mpesa=mpesa), name="telegram-polling")
    try:
        done, pending = await asyncio.wait({web_task, polling_task}, return_when=asyncio.FIRST_EXCEPTION)
        for task in done:
            if task.exception():
                raise task.exception()
        for task in pending:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
    finally:
        server.should_exit = True
        if not web_task.done():
            web_task.cancel()
            with suppress(asyncio.CancelledError):
                await web_task
        if not polling_task.done():
            polling_task.cancel()
            with suppress(asyncio.CancelledError):
                await polling_task
        await db.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(run())
