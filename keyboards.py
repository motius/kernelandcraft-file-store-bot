from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder


def item_cta(code: str, bot_username: str, access_type: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    label = "Get file" if access_type == "free" else "Buy file"
    builder.row(InlineKeyboardButton(text=label, url=f"https://t.me/{bot_username}?start={code}"))
    return builder.as_markup()


def join_gate(channel_url: str, code: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text="Join channel", url=channel_url))
    builder.row(InlineKeyboardButton(text="I joined — verify", callback_data=f"verify:{code}"))
    return builder.as_markup()


def payment_retry(code: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text="Try payment again", callback_data=f"payretry:{code}"))
    return builder.as_markup()
