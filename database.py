from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiosqlite
import asyncpg


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def utc_datetime() -> datetime:
    return datetime.now(timezone.utc)


class Database:
    def __init__(self, database_url: str | None = None, sqlite_path: str = "bot.db") -> None:
        self.database_url = database_url or os.getenv("DATABASE_URL", "").strip()
        self.sqlite_path = Path(sqlite_path)
        self.pool: asyncpg.Pool | None = None
        self.sqlite: aiosqlite.Connection | None = None
        self.is_postgres = bool(self.database_url)

    async def connect(self) -> None:
        if self.is_postgres:
            url = self.database_url
            if url.startswith("postgres://"):
                url = "postgresql://" + url[len("postgres://") :]
            self.pool = await asyncpg.create_pool(url, min_size=1, max_size=5, command_timeout=30)
            await self._postgres_schema()
        else:
            self.sqlite = await aiosqlite.connect(self.sqlite_path)
            self.sqlite.row_factory = aiosqlite.Row
            await self.sqlite.executescript(
                """
                CREATE TABLE IF NOT EXISTS items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    code TEXT NOT NULL UNIQUE,
                    description TEXT NOT NULL,
                    access_type TEXT NOT NULL CHECK(access_type IN ('free', 'paid')),
                    price REAL NOT NULL DEFAULT 0,
                    storage_message_id INTEGER NOT NULL,
                    preview_file_id TEXT,
                    preview_type TEXT,
                    published_message_id INTEGER,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    item_code TEXT NOT NULL,
                    telegram_user_id INTEGER NOT NULL,
                    phone TEXT NOT NULL,
                    merchant_request_id TEXT,
                    checkout_request_id TEXT UNIQUE,
                    status TEXT NOT NULL,
                    mpesa_receipt TEXT,
                    created_at TEXT NOT NULL,
                    paid_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_transactions_lookup
                    ON transactions(checkout_request_id, item_code, telegram_user_id);
                """
            )
            await self.sqlite.commit()

    async def _postgres_schema(self) -> None:
        assert self.pool
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS items (
                    id BIGSERIAL PRIMARY KEY,
                    code TEXT NOT NULL UNIQUE,
                    description TEXT NOT NULL,
                    access_type TEXT NOT NULL CHECK(access_type IN ('free', 'paid')),
                    price DOUBLE PRECISION NOT NULL DEFAULT 0,
                    storage_message_id BIGINT NOT NULL,
                    preview_file_id TEXT,
                    preview_type TEXT,
                    published_message_id BIGINT,
                    created_at TIMESTAMPTZ NOT NULL
                );
                CREATE TABLE IF NOT EXISTS transactions (
                    id BIGSERIAL PRIMARY KEY,
                    item_code TEXT NOT NULL,
                    telegram_user_id BIGINT NOT NULL,
                    phone TEXT NOT NULL,
                    merchant_request_id TEXT,
                    checkout_request_id TEXT UNIQUE,
                    status TEXT NOT NULL,
                    mpesa_receipt TEXT,
                    created_at TIMESTAMPTZ NOT NULL,
                    paid_at TIMESTAMPTZ
                );
                CREATE INDEX IF NOT EXISTS idx_transactions_lookup
                    ON transactions(checkout_request_id, item_code, telegram_user_id);
                """
            )

    async def close(self) -> None:
        if self.pool:
            await self.pool.close()
        if self.sqlite:
            await self.sqlite.close()

    async def create_item(self, data: dict[str, Any]) -> None:
        if self.is_postgres:
            assert self.pool
            async with self.pool.acquire() as conn:
                await conn.execute(
                    """INSERT INTO items
                    (code, description, access_type, price, storage_message_id, preview_file_id, preview_type, created_at)
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8)""",
                    data["code"], data["description"], data["access_type"], data["price"],
                    data["storage_message_id"], data.get("preview_file_id"), data.get("preview_type"), utc_datetime(),
                )
        else:
            assert self.sqlite
            await self.sqlite.execute(
                """INSERT INTO items
                (code, description, access_type, price, storage_message_id, preview_file_id, preview_type, created_at)
                VALUES (?,?,?,?,?,?,?,?)""",
                (data["code"], data["description"], data["access_type"], data["price"],
                 data["storage_message_id"], data.get("preview_file_id"), data.get("preview_type"), utc_now()),
            )
            await self.sqlite.commit()

    async def set_published_message_id(self, code: str, message_id: int) -> None:
        if self.is_postgres:
            assert self.pool
            async with self.pool.acquire() as conn:
                await conn.execute("UPDATE items SET published_message_id=$1 WHERE code=$2", message_id, code)
        else:
            assert self.sqlite
            await self.sqlite.execute("UPDATE items SET published_message_id=? WHERE code=?", (message_id, code))
            await self.sqlite.commit()

    async def get_item(self, code: str) -> dict[str, Any] | None:
        if self.is_postgres:
            assert self.pool
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow("SELECT * FROM items WHERE code=$1", code)
                return dict(row) if row else None
        assert self.sqlite
        async with self.sqlite.execute("SELECT * FROM items WHERE code=?", (code,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def create_transaction(self, data: dict[str, Any]) -> int:
        if self.is_postgres:
            assert self.pool
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow(
                    """INSERT INTO transactions
                    (item_code, telegram_user_id, phone, merchant_request_id, checkout_request_id, status, created_at)
                    VALUES ($1,$2,$3,$4,$5,$6,$7) RETURNING id""",
                    data["item_code"], data["telegram_user_id"], data["phone"], data.get("merchant_request_id"),
                    data.get("checkout_request_id"), data["status"], utc_datetime(),
                )
                return int(row["id"])
        assert self.sqlite
        cur = await self.sqlite.execute(
            """INSERT INTO transactions
            (item_code, telegram_user_id, phone, merchant_request_id, checkout_request_id, status, created_at)
            VALUES (?,?,?,?,?,?,?)""",
            (data["item_code"], data["telegram_user_id"], data["phone"], data.get("merchant_request_id"),
             data.get("checkout_request_id"), data["status"], utc_now()),
        )
        await self.sqlite.commit()
        return int(cur.lastrowid)

    async def get_transaction_by_checkout(self, checkout_request_id: str) -> dict[str, Any] | None:
        if self.is_postgres:
            assert self.pool
            async with self.pool.acquire() as conn:
                row = await conn.fetchrow("SELECT * FROM transactions WHERE checkout_request_id=$1", checkout_request_id)
                return dict(row) if row else None
        assert self.sqlite
        async with self.sqlite.execute("SELECT * FROM transactions WHERE checkout_request_id=?", (checkout_request_id,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None

    async def mark_transaction_paid(self, transaction_id: int, receipt: str | None) -> bool:
        paid_at = utc_datetime() if self.is_postgres else utc_now()
        if self.is_postgres:
            assert self.pool
            async with self.pool.acquire() as conn:
                result = await conn.execute(
                    """UPDATE transactions SET status='paid', mpesa_receipt=$1, paid_at=$2
                    WHERE id=$3 AND status <> 'paid'""", receipt, paid_at, transaction_id,
                )
                return result.endswith("1")
        assert self.sqlite
        cur = await self.sqlite.execute(
            "UPDATE transactions SET status='paid', mpesa_receipt=?, paid_at=? WHERE id=? AND status <> 'paid'",
            (receipt, paid_at, transaction_id),
        )
        await self.sqlite.commit()
        return cur.rowcount == 1

    async def mark_transaction_failed(self, checkout_request_id: str, reason: str) -> None:
        if self.is_postgres:
            assert self.pool
            async with self.pool.acquire() as conn:
                await conn.execute(
                    "UPDATE transactions SET status=$1 WHERE checkout_request_id=$2 AND status='pending'",
                    f"failed:{reason[:120]}", checkout_request_id,
                )
        else:
            assert self.sqlite
            await self.sqlite.execute(
                "UPDATE transactions SET status=? WHERE checkout_request_id=? AND status='pending'",
                (f"failed:{reason[:120]}", checkout_request_id),
            )
            await self.sqlite.commit()

    async def has_paid_access(self, item_code: str, telegram_user_id: int) -> bool:
        if self.is_postgres:
            assert self.pool
            async with self.pool.acquire() as conn:
                return bool(await conn.fetchval(
                    "SELECT EXISTS(SELECT 1 FROM transactions WHERE item_code=$1 AND telegram_user_id=$2 AND status='paid')",
                    item_code, telegram_user_id,
                ))
        assert self.sqlite
        async with self.sqlite.execute(
            "SELECT 1 FROM transactions WHERE item_code=? AND telegram_user_id=? AND status='paid' LIMIT 1",
            (item_code, telegram_user_id),
        ) as cur:
            return await cur.fetchone() is not None
