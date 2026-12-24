"""Работа с Navidrome через Subsonic API: рескан, ожидание и проверка трека."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
from typing import Any

import httpx

from config import Settings

logger = logging.getLogger(__name__)

API_VERSION = "1.16.1"
CLIENT_NAME = "navidrome_downloader"


class NavidromeScanError(RuntimeError):
    """Не удалось запустить/дождаться скан библиотеки."""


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


async def _api_get(
    settings: Settings, endpoint: str, extra: dict[str, Any] | None = None
) -> dict[str, Any]:
    url = f"{settings.navidrome_url}/rest/{endpoint}"
    params: dict[str, Any] = _auth_params(settings)
    if extra:
        params.update(extra)
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            response = await client.get(url, params=params)
            response.raise_for_status()
            payload = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise NavidromeScanError(f"Navidrome: {exc}") from exc

    data = payload.get("subsonic-response") or {}
    if data.get("status") != "ok":
        error = data.get("error") or {}
        raise NavidromeScanError(
            f"Navidrome: {error.get('message') or error.get('code') or 'неизвестная ошибка'}"
        )
    return data


async def trigger_scan(settings: Settings) -> None:
    """Вызывает startScan. Бросает NavidromeScanError при ошибке."""
    if not settings.navidrome_scan_enabled:
        return
    await _api_get(settings, "startScan")
    logger.info("Navidrome: скан библиотеки запущен")


async def get_scan_status(settings: Settings) -> dict[str, Any]:
    data = await _api_get(settings, "getScanStatus")
    return data.get("scanStatus") or {}


async def wait_scan_complete(
    settings: Settings,
    previous_last_scan: str | None,
    timeout: float = 120.0,
    poll_interval: float = 1.0,
) -> dict[str, Any]:
    """Ждёт, пока скан завершится (изменится lastScan и scanning=false)."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        await asyncio.sleep(poll_interval)
        status = await get_scan_status(settings)
        last_scan = status.get("lastScan")
        if not status.get("scanning") and last_scan and last_scan != previous_last_scan:
            return status
    raise NavidromeScanError("Navidrome: скан не завершился вовремя")


async def find_track(settings: Settings, remote_name: str) -> bool:
    """Проверяет, появился ли трек в библиотеке Navidrome."""
    if remote_name.lower().endswith(".mp3"):
        stem = remote_name[:-4]
    else:
        stem = remote_name
    expected_artist, expected_title = (None, None)
    if " - " in stem:
        artist, title = stem.split(" - ", 1)
        expected_artist = artist.strip().casefold()
        expected_title = title.strip().casefold()

    queries = [stem.replace(" - ", " "), stem]
    for query in queries:
        data = await _api_get(
            settings, "search3", {"query": query, "songCount": 100, "artistCount": 0, "albumCount": 0}
        )
        result = data.get("searchResult3") or {}
        for song in result.get("song") or []:
            path = str(song.get("path") or "").replace("\\", "/")
            if path == remote_name or path.endswith("/" + remote_name):
                return True
            title = str(song.get("title") or "").strip().casefold()
            artist = str(song.get("artist") or "").strip().casefold()
            if (
                expected_title
                and expected_artist
                and title == expected_title
                and artist == expected_artist
            ):
                return True
    return False


async def wait_for_track(
    settings: Settings, remote_name: str, timeout: float = 30.0, poll_interval: float = 2.0
) -> bool:
    """Опросами ищет трек в Navidrome, пока не появится или не выйдет время."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        try:
            if await find_track(settings, remote_name):
                return True
        except NavidromeScanError as exc:
            logger.warning("Поиск трека в Navidrome: %s", exc)
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(poll_interval)
