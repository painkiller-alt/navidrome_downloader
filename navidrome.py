"""Запуск рескана библиотеки Navidrome через Subsonic API."""

from __future__ import annotations

import hashlib
import logging
import secrets

import httpx

from config import Settings

logger = logging.getLogger(__name__)

API_VERSION = "1.16.1"
CLIENT_NAME = "navidrome_downloader"


class NavidromeScanError(RuntimeError):
    """Не удалось запустить скан библиотеки."""


def _auth_params(settings: Settings) -> dict[str, str]:
    salt = secrets.token_hex(8)
    token = hashlib.md5((settings.navidrome_password + salt).encode("utf-8")).hexdigest()
    return {
        "u": settings.navidrome_user,
        "t": token,
        "s": salt,
        "v": API_VERSION,
        "c": CLIENT_NAME,
        "f": "json",
    }


async def trigger_scan(settings: Settings) -> None:
    """Вызывает startScan. Бросает NavidromeScanError при ошибке."""
    if not settings.navidrome_scan_enabled:
        return

    url = f"{settings.navidrome_url}/rest/startScan"
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(url, params=_auth_params(settings))
            response.raise_for_status()
            payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise NavidromeScanError(f"Navidrome: {exc}") from exc

    status = (payload.get("subsonic-response") or {}).get("status")
    if status != "ok":
        error = (payload.get("subsonic-response") or {}).get("error") or {}
        raise NavidromeScanError(
            f"Navidrome: {error.get('message') or error.get('code') or 'неизвестная ошибка'}"
        )
    logger.info("Navidrome: скан библиотеки запущен")
