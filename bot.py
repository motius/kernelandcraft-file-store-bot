from __future__ import annotations

import html
import logging
import os
import secrets
import string
from typing import Any

from aiogram import Bot, F, Router
from aiogram.enums import ChatMemberStatus, ContentType, ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from aiogram.utils.deep_linking import decode_payload
from aiogram.utils.markdown import hbold

from database import Database
from keyboards import item_cta, join_gate, payment_retry
from mpesa import DarajaClient, MpesaError, sanitize_phone

logger = logging.getLogger(__name__)
router = Router()

BOT_USERNAME = os.environ["BOT_USERNAME"].lstrip("@")
PUBLIC_CHANNEL_ID = int(os.environ["PUBLIC_CHANNEL_ID"])
PUBLIC_CHANNEL_URL = os.environ["PUBLIC_CHANNEL_URL"]
STORAGE_CHANNEL_ID = int(os.environ["STORAGE_CHANNEL_ID"])
ADMIN_IDS = {int(value.strip()) for value in os.getenv("ADMIN_IDS", "").split(",") if value.strip()}
ITEM_CURRENCY = os.getenv("ITEM_CURRENCY", "KES")


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


class NewPost(StatesGroup):
    file = State()
    preview = State()
    description = State()
    access = State()
    price = State()
    code = State()


class Payment(StatesGroup):
    phone = State()


def make_code() -> str:
    alphabet = string.ascii_uppercase + string.digits
    return "ITEM-" + "".join(secrets.choice(alphabet) for _ in range(8))


async def deliver_file(bot: Bot, item: dict[str, Any], user_id: int) -> None:
    await bot.copy_message(
        chat_id=user_id,
        from_chat_id=STORAGE_CHANNEL_ID,
        message_id=int(item["storage_message_id"]),
        protect_content=True,
    )


async def is_subscribed(bot: Bot, user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(PUBLIC_CHANNEL_ID, user_id)
        return member.status in {ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR}
    except Exception:
        logger.exception("Could not check channel membership for %s", user_id)
        return False


async def start_payment(message: Message, item: dict[str, Any], state: FSMContext) -> None:
    await state.set_state(Payment.phone)
    await state.update_data(item_code=item["code"])
    await message.answer(
        f"{hbold('Payment required')}\n"
        f"Price: {item['price']:.0f} {ITEM_CURRENCY}\n\n"
        "Reply with your Safaricom M-Pesa number (for example, 0712345678). You will receive an STK Push.",
        parse_mode=ParseMode.HTML,
    )


@router.message(Command("newpost"))
async def newpost_command(message: Message, state: FSMContext) -> None:
    if not message.from_user or not is_admin(message.from_user.id):
        return
    await state.clear()
    await state.set_state(NewPost.file)
    await message.answer("Send the file to publish. It will be copied into the private storage channel.")


@router.message(NewPost.file, F.content_type.in_({ContentType.DOCUMENT, ContentType.VIDEO, ContentType.AUDIO, ContentType.PHOTO}))
async def receive_file(message: Message, state: FSMContext, bot: Bot) -> None:
    if not message.from_user or not is_admin(message.from_user.id):
        return
    try:
        stored = await bot.copy_message(
            chat_id=STORAGE_CHANNEL_ID,
            from_chat_id=message.chat.id,
            message_id=message.message_id,
        )
    except Exception:
        logger.exception("Failed to copy uploaded file to storage channel")
        await message.answer("I could not save that file to the storage channel. Check bot permissions and try again.")
        return
    await state.update_data(storage_message_id=stored.message_id)
    await state.set_state(NewPost.preview)
    await message.answer("Now send an optional preview image or video, or send /skip.")


@router.message(NewPost.preview, Command("skip"))
async def skip_preview(message: Message, state: FSMContext) -> None:
    await state.update_data(preview_file_id=None, preview_type=None)
    await state.set_state(NewPost.description)
    await message.answer("Send the short description for the channel card.")


@router.message(NewPost.preview, F.photo)
async def receive_photo_preview(message: Message, state: FSMContext) -> None:
    await state.update_data(preview_file_id=message.photo[-1].file_id, preview_type="photo")
    await state.set_state(NewPost.description)
    await message.answer("Send the short description for the channel card.")


@router.message(NewPost.preview, F.video)
async def receive_video_preview(message: Message, state: FSMContext) -> None:
    await state.update_data(preview_file_id=message.video.file_id, preview_type="video")
    await state.set_state(NewPost.description)
    await message.answer("Send the short description for the channel card.")


@router.message(NewPost.description, F.text)
async def receive_description(message: Message, state: FSMContext) -> None:
    await state.update_data(description=message.text.strip())
    await state.set_state(NewPost.access)
    await message.answer("Reply FREE or PAID.")


@router.message(NewPost.access, F.text)
async def receive_access(message: Message, state: FSMContext) -> None:
    access = message.text.strip().lower()
    if access not in {"free", "paid"}:
        await message.answer("Please reply with exactly FREE or PAID.")
        return
    await state.update_data(access_type=access)
    if access == "paid":
        await state.set_state(NewPost.price)
        await message.answer(f"Send the price in {ITEM_CURRENCY}, for example 100.")
    else:
        await state.set_state(NewPost.code)
        await message.answer("Send an item code, or /autocode to generate one.")


@router.message(NewPost.price, F.text)
async def receive_price(message: Message, state: FSMContext) -> None:
    try:
        price = float(message.text.strip())
        if price <= 0:
            raise ValueError
    except ValueError:
        await message.answer("Enter a positive numeric price, for example 100.")
        return
    await state.update_data(price=price)
    await state.set_state(NewPost.code)
    await message.answer("Send an item code, or /autocode to generate one.")


@router.message(NewPost.code, Command("autocode"))
async def auto_code(message: Message, state: FSMContext, db: Database, bot: Bot) -> None:
    await finalize_post(message, state, db, bot, make_code())


@router.message(NewPost.code, F.text)
async def receive_code(message: Message, state: FSMContext, db: Database, bot: Bot) -> None:
    code = message.text.strip().upper()
    if len(code) < 3 or any(ch not in string.ascii_uppercase + string.digits + "-_" for ch in code):
        await message.answer("Use letters, numbers, hyphens, or underscores only; or send /autocode.")
        return
    await finalize_post(message, state, db, bot, code)


async def finalize_post(message: Message, state: FSMContext, db: Database, bot: Bot, code: str) -> None:
    data = await state.get_data()
    data.setdefault("price", 0)
    try:
        await db.create_item({**data, "code": code})
    except Exception:
        logger.exception("Could not create item")
        await message.answer("That item code already exists or the database rejected the item. Choose another code.")
        return
    caption = (
        f"<b>{html.escape(code)}</b>\n\n{html.escape(data['description'])}\n\n"
        f"<b>Access:</b> {data['access_type'].upper()}"
        + (f"\n<b>Price:</b> {data['price']:.0f} {ITEM_CURRENCY}" if data["access_type"] == "paid" else "")
    )
    try:
        if data.get("preview_type") == "photo":
            published = await bot.send_photo(PUBLIC_CHANNEL_ID, data["preview_file_id"], caption=caption, parse_mode=ParseMode.HTML, reply_markup=item_cta(code, BOT_USERNAME, data["access_type"]))
        elif data.get("preview_type") == "video":
            published = await bot.send_video(PUBLIC_CHANNEL_ID, data["preview_file_id"], caption=caption, parse_mode=ParseMode.HTML, reply_markup=item_cta(code, BOT_USERNAME, data["access_type"]))
        else:
            published = await bot.send_message(PUBLIC_CHANNEL_ID, caption, parse_mode=ParseMode.HTML, reply_markup=item_cta(code, BOT_USERNAME, data["access_type"]))
        await db.set_published_message_id(code, published.message_id)
    except Exception:
        logger.exception("Could not publish item %s", code)
        await message.answer("The item was saved but channel publishing failed. Check channel admin permissions.")
        await state.clear()
        return
    await state.clear()
    await message.answer(f"Published successfully with code <code>{html.escape(code)}</code>.", parse_mode=ParseMode.HTML)


@router.message(CommandStart())
async def start_command(message: Message, state: FSMContext, db: Database, bot: Bot) -> None:
    if not message.from_user:
        return
    parts = message.text.split(maxsplit=1) if message.text else []
    code = parts[1].strip().upper() if len(parts) == 2 else ""
    if code:
        try:
            code = decode_payload(code).upper()
        except Exception:
            pass
    if not code:
        await message.answer("Welcome. Open a file post from the public channel to request a file.")
        return
    item = await db.get_item(code)
    if not item:
        await message.answer("That item code is invalid or no longer available.")
        return
    if item["access_type"] == "free":
        if not await is_subscribed(bot, message.from_user.id):
            await message.answer("Join the public channel first, then tap verify.", reply_markup=join_gate(PUBLIC_CHANNEL_URL, code))
            return
        await deliver_file(bot, item, message.from_user.id)
        return
    if await db.has_paid_access(code, message.from_user.id):
        await deliver_file(bot, item, message.from_user.id)
        return
    await start_payment(message, item, state)


@router.callback_query(F.data.startswith("verify:"))
async def verify_subscription(callback: CallbackQuery, bot: Bot, db: Database) -> None:
    code = callback.data.split(":", 1)[1]
    item = await db.get_item(code)
    if not item or not callback.from_user:
        await callback.answer("This item is unavailable.", show_alert=True)
        return
    if not await is_subscribed(bot, callback.from_user.id):
        await callback.answer("I still cannot verify your membership. Join the channel and try again.", show_alert=True)
        return
    await callback.answer("Verified")
    await callback.message.answer("Membership verified. Sending your file now.")
    await deliver_file(bot, item, callback.from_user.id)


@router.callback_query(F.data.startswith("payretry:"))
async def payment_retry_callback(callback: CallbackQuery, state: FSMContext, db: Database) -> None:
    code = callback.data.split(":", 1)[1]
    item = await db.get_item(code)
    if not item or not callback.message:
        await callback.answer("This item is unavailable.", show_alert=True)
        return
    await callback.answer()
    await start_payment(callback.message, item, state)


@router.message(Payment.phone, F.text)
async def receive_phone(message: Message, state: FSMContext, db: Database, mpesa: DarajaClient) -> None:
    data = await state.get_data()
    item = await db.get_item(data.get("item_code", ""))
    if not item:
        await state.clear()
        await message.answer("That item is no longer available.")
        return
    try:
        phone = sanitize_phone(message.text)
        result = await mpesa.stk_push(phone, float(item["price"]), item["code"], f"File {item['code']}")
        await db.create_transaction({
            "item_code": item["code"], "telegram_user_id": message.from_user.id,
            "phone": phone, "merchant_request_id": result.get("MerchantRequestID"),
            "checkout_request_id": result.get("CheckoutRequestID"), "status": "pending",
        })
    except (ValueError, MpesaError) as exc:
        await message.answer(f"{exc}\nPlease try again.", reply_markup=payment_retry(item["code"]))
        return
    except Exception:
        logger.exception("Payment initiation failed")
        await message.answer("Payment could not be started right now. Please try again later.", reply_markup=payment_retry(item["code"]))
        return
    await state.clear()
    await message.answer("STK Push sent. Enter your M-Pesa PIN on your phone; your file will be delivered automatically after confirmation.")
