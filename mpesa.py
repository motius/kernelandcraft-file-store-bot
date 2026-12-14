from __future__ import annotations

import base64
import os
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx


class MpesaError(RuntimeError):
    pass


def sanitize_phone(value: str) -> str:
    digits = "".join(ch for ch in value.strip() if ch.isdigit())
    if digits.startswith("254") and len(digits) == 12:
        phone = digits
    elif digits.startswith("0") and len(digits) == 10:
        phone = "254" + digits[1:]
    else:
        raise ValueError("Use a Kenyan number such as 0712345678 or 254712345678.")
    if phone[3] not in "701" or len(phone) != 12:
        raise ValueError("Enter a valid Safaricom mobile number.")
    return phone


def generate_password(shortcode: str, passkey: str, timestamp: str | None = None) -> tuple[str, str]:
    stamp = timestamp or datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    raw = f"{shortcode}{passkey}{stamp}".encode()
    return base64.b64encode(raw).decode(), stamp


class DarajaClient:
    def __init__(self) -> None:
        self.environment = os.getenv("MPESA_ENV", "sandbox").lower()
        self.consumer_key = os.environ["MPESA_CONSUMER_KEY"]
        self.consumer_secret = os.environ["MPESA_CONSUMER_SECRET"]
        self.shortcode = os.environ["MPESA_SHORTCODE"]
        self.passkey = os.environ["MPESA_PASSKEY"]
        self.callback_base_url = os.environ["CALLBACK_BASE_URL"].rstrip("/")
        self.base_url = "https://api.safaricom.co.ke" if self.environment == "live" else "https://sandbox.safaricom.co.ke"
        self._token: str | None = None
        self._token_expires_at = datetime.min.replace(tzinfo=timezone.utc)

    async def access_token(self) -> str:
        now = datetime.now(timezone.utc)
        if self._token and now < self._token_expires_at:
            return self._token
        auth = base64.b64encode(f"{self.consumer_key}:{self.consumer_secret}".encode()).decode()
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.get(
                f"{self.base_url}/oauth/v1/generate?grant_type=client_credentials",
                headers={"Authorization": f"Basic {auth}"},
            )
        if response.is_error:
            raise MpesaError(f"Daraja OAuth failed: {response.text[:500]}")
        payload = response.json()
        self._token = payload["access_token"]
        expires = int(payload.get("expires_in", 3599))
        self._token_expires_at = now + timedelta(seconds=max(60, expires - 60))
        return self._token

    async def stk_push(self, phone: str, amount: float, account_reference: str, description: str) -> dict[str, Any]:
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        password, timestamp = generate_password(self.shortcode, self.passkey, timestamp)
        payload = {
            "BusinessShortCode": int(self.shortcode),
            "Password": password,
            "Timestamp": timestamp,
            "TransactionType": "CustomerPayBillOnline",
            "Amount": max(1, int(round(amount))),
            "PartyA": int(phone),
            "PartyB": int(self.shortcode),
            "PhoneNumber": int(phone),
            "CallBackURL": f"{self.callback_base_url}/mpesa/callback",
            "AccountReference": account_reference[:12],
            "TransactionDesc": description[:13],
        }
        token = await self.access_token()
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(
                f"{self.base_url}/mpesa/stkpush/v1/processrequest",
                json=payload,
                headers={"Authorization": f"Bearer {token}"},
            )
        if response.is_error:
            raise MpesaError(f"STK Push HTTP error: {response.text[:500]}")
        result = response.json()
        if str(result.get("ResponseCode")) != "0":
            raise MpesaError(result.get("errorMessage") or result.get("ResponseDescription") or "STK Push was rejected")
        return result
