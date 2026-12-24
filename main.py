"""Telegram-бот: принимает MP3 и заливает его на FTP для Navidrome.

Реализован на httpx без тяжёлых фреймворков, чтобы занимать минимум памяти
(на сервере всего ~700 МБ RAM).
"""

from __future__ import annotations

import asyncio
import logging
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from config import ConfigError, Settings, load_settings
from ftp_upload import FtpUploadError, upload_track
from metadata import read_artist_title
from naming import (
    InvalidTrackName,
    build_from_artist_title,
    build_track_name,
    is_mp3_audio,
)
from navidrome import (
    NavidromeScanError,
    get_scan_status,
    trigger_scan,
    wait_for_track,
    wait_scan_complete,
)

logger = logging.getLogger(__name__)

HELP_TEXT = (
    "Пришли MP3-файл (до 20 МБ).\n"
    "Исполнитель и название возьмутся из тегов файла.\n"
    "Если тегов нет — попрошу написать «Исполнитель - Название» сообщением."
)

ASK_NAME_TEXT = (
    "Не смог достать исполнителя и название из тегов файла.\n"
    "Напиши название сообщением в формате: Исполнитель - Название"
)

PENDING_TTL_SECONDS = 30 * 60


class TelegramError(RuntimeError):
    """Ошибка Telegram Bot API."""


class TelegramClient:
    """Минимальный асинхронный клиент Bot API (long polling + отправка/скачивание)."""

    def __init__(self, token: str) -> None:
        self._token = token
        self._base_timeout = httpx.Timeout(30.0, connect=15.0)
        self._poll_timeout = httpx.Timeout(65.0, connect=15.0)
        self._client = httpx.AsyncClient(
            base_url="https://api.telegram.org", timeout=self._base_timeout
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def call(
        self, method: str, *, request_timeout: httpx.Timeout | None = None, **params: Any
    ) -> Any:
        try:
            response = await self._client.post(
                f"/bot{self._token}/{method}", json=params, timeout=request_timeout
            )
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise TelegramError(f"{method}: {exc}") from exc
        if not data.get("ok"):
            raise TelegramError(
                f"{method}: {data.get('description') or data.get('error_code') or 'ошибка'}"
            )
        return data.get("result")

    async def get_updates(self, offset: int | None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"timeout": 50, "allowed_updates": ["message"]}
        if offset is not None:
            params["offset"] = offset
        result = await self.call("getUpdates", request_timeout=self._poll_timeout, **params)
        return result or []

    async def send_message(self, chat_id: int, text: str) -> int:
        result = await self.call("sendMessage", chat_id=chat_id, text=text)
        return int(result["message_id"])

    async def edit_message(self, chat_id: int, message_id: int, text: str) -> None:
        try:
            await self.call(
                "editMessageText", chat_id=chat_id, message_id=message_id, text=text
            )
        except TelegramError as exc:
            # Сообщение могли удалить или текст не изменился — не критично.
            logger.warning("editMessageText: %s", exc)

    async def download_file(self, file_id: str, destination: Path, max_size: int) -> int:
        info = await self.call("getFile", file_id=file_id)
        file_path = info.get("file_path")
        if not file_path:
            raise TelegramError("getFile: Telegram не вернул путь к файлу")

        url = f"/file/bot{self._token}/{file_path}"
        size = 0
        try:
            async with self._client.stream("GET", url) as response:
                response.raise_for_status()
                with destination.open("wb") as out:
                    async for chunk in response.aiter_bytes(64 * 1024):
                        size += len(chunk)
                        if size > max_size:
                            raise TelegramError("Файл больше допустимого размера")
                        out.write(chunk)
        except httpx.HTTPError as exc:
            raise TelegramError(f"Скачивание файла: {exc}") from exc
        return size


def _extract_audio(message: dict[str, Any]) -> tuple[str, int | None, str | None, str | None] | None:
    """Возвращает (file_id, file_size, file_name, mime_type) для аудио/документа."""
    media = message.get("audio") or message.get("document")
    if not isinstance(media, dict):
        return None
    return (
        media.get("file_id"),
        media.get("file_size"),
        media.get("file_name"),
        media.get("mime_type"),
    )


def _format_size(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} МБ"
    if size >= 1024:
        return f"{size / 1024:.1f} КБ"
    return f"{size} Б"


def _command(text: str) -> str | None:
    if not text.startswith("/"):
        return None
    cmd = text.split()[0].split("@", 1)[0].lower()
    return cmd


async def _delayed_scan(
    tg: TelegramClient,
    settings: Settings,
    chat_id: int,
    status_id: int,
    remote_name: str,
    size: int,
) -> None:
    delay = settings.navidrome_scan_delay
    if delay > 0:
        await asyncio.sleep(delay)
    try:
        before = await get_scan_status(settings)
        await trigger_scan(settings)
        await wait_scan_complete(settings, before.get("lastScan"))
        found = await wait_for_track(settings, remote_name)
    except NavidromeScanError as exc:
        logger.warning("Рескан/проверка Navidrome не удались: %s", exc)
        await tg.edit_message(
            chat_id,
            status_id,
            f"✅ Загружено: {remote_name} ({_format_size(size)})\n"
            f"⚠️ Не удалось проверить появление в Navidrome: {exc}",
        )
        await tg.send_message(
            chat_id,
            f"⚠️ «{remote_name}» загружен на FTP, но проверить его в Navidrome не вышло: {exc}",
        )
        return

    if found:
        await tg.edit_message(
            chat_id,
            status_id,
            f"✅ Загружено: {remote_name} ({_format_size(size)})\n"
            "🎵 Трек появился в Navidrome.",
        )
        await tg.send_message(chat_id, f"🎵 Трек загружен в Navidrome: {remote_name}")
    else:
        await tg.edit_message(
            chat_id,
            status_id,
            f"✅ Загружено: {remote_name} ({_format_size(size)})\n"
            "⚠️ Скан прошёл, но трек в Navidrome не нашёлся.",
        )
        await tg.send_message(
            chat_id,
            f"⚠️ «{remote_name}» загружен на FTP, но в Navidrome после скана не нашёлся.",
        )


@dataclass
class PendingTrack:
    file_id: str
    created_at: float


class BotApp:
    def __init__(self, tg: TelegramClient, settings: Settings) -> None:
        self.tg = tg
        self.settings = settings
        self._semaphore = asyncio.Semaphore(2)
        self._tasks: set[asyncio.Task[None]] = set()
        self._pending: dict[int, PendingTrack] = {}

    def _spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _prune_pending(self) -> None:
        now = time.monotonic()
        for chat_id, pending in list(self._pending.items()):
            if now - pending.created_at > PENDING_TTL_SECONDS:
                del self._pending[chat_id]

    async def _after_upload(
        self, chat_id: int, status_id: int, remote_name: str, size: int
    ) -> None:
        if not self.settings.navidrome_scan_enabled:
            await self.tg.edit_message(
                chat_id, status_id, f"✅ Загружено: {remote_name} ({_format_size(size)})"
            )
            return
        await self.tg.edit_message(
            chat_id,
            status_id,
            f"✅ Загружено: {remote_name} ({_format_size(size)})\n"
            "⏳ Жду появления в Navidrome…",
        )
        self._spawn(
            _delayed_scan(self.tg, self.settings, chat_id, status_id, remote_name, size)
        )

    async def _download_and_upload(
        self, chat_id: int, status_id: int, file_id: str, remote_name: str
    ) -> int:
        with tempfile.TemporaryDirectory(prefix="navidrome_dl_") as tmp_dir:
            local_path = Path(tmp_dir) / remote_name
            size = await self.tg.download_file(
                file_id, local_path, self.settings.max_file_size
            )
            if size == 0:
                await self.tg.edit_message(
                    chat_id, status_id, "Не удалось скачать файл из Telegram (пустой файл)."
                )
                return 0
            await self.tg.edit_message(chat_id, status_id, f"Заливаю на FTP «{remote_name}»…")
            await upload_track(self.settings, local_path, remote_name)
        return size

    async def _handle_audio(
        self,
        chat_id: int,
        file_id: str,
        file_size: int | None,
        file_name: str | None,
        mime_type: str | None,
        caption: str | None,
    ) -> None:
        self._pending.pop(chat_id, None)

        if not is_mp3_audio(mime_type, file_name):
            await self.tg.send_message(chat_id, "Нужен именно MP3-файл.")
            return
        if file_size is not None and file_size > self.settings.max_file_size:
            await self.tg.send_message(
                chat_id,
                f"Файл слишком большой ({_format_size(file_size)}). "
                f"Telegram отдаёт ботам файлы до {_format_size(self.settings.max_file_size)}.",
            )
            return

        status_id = await self.tg.send_message(chat_id, "Скачиваю файл…")

        try:
            with tempfile.TemporaryDirectory(prefix="navidrome_inspect_") as tmp_dir:
                inspect_path = Path(tmp_dir) / "track.mp3"
                size = await self.tg.download_file(
                    file_id, inspect_path, self.settings.max_file_size
                )
                if size == 0:
                    await self.tg.edit_message(
                        chat_id, status_id, "Не удалось скачать файл из Telegram (пустой файл)."
                    )
                    return

                remote_name: str | None = None
                tag_pair = read_artist_title(inspect_path)
                if tag_pair is not None:
                    try:
                        remote_name = build_from_artist_title(*tag_pair)
                    except InvalidTrackName:
                        remote_name = None
                if remote_name is None and caption:
                    try:
                        remote_name = build_track_name(caption, None)
                    except InvalidTrackName:
                        remote_name = None

                if remote_name is None:
                    self._pending[chat_id] = PendingTrack(
                        file_id=file_id, created_at=time.monotonic()
                    )
                    await self.tg.edit_message(chat_id, status_id, ASK_NAME_TEXT)
                    return

                local_path = Path(tmp_dir) / remote_name
                inspect_path.rename(local_path)
                await self.tg.edit_message(
                    chat_id, status_id, f"Заливаю на FTP «{remote_name}»…"
                )
                await upload_track(self.settings, local_path, remote_name)
        except FtpUploadError as exc:
            logger.exception("Ошибка загрузки на FTP")
            await self.tg.edit_message(chat_id, status_id, f"❌ Не удалось залить на FTP: {exc}")
            return
        except TelegramError as exc:
            logger.exception("Ошибка Telegram API")
            await self.tg.edit_message(chat_id, status_id, f"❌ Ошибка Telegram: {exc}")
            return

        await self._after_upload(chat_id, status_id, remote_name, size)

    async def _handle_name_reply(
        self, chat_id: int, user_id: int, text: str
    ) -> None:
        self._prune_pending()
        pending = self._pending.get(chat_id)
        if pending is None:
            await self.tg.send_message(
                chat_id, "Пришли MP3-файл как аудио или документ. /help — подсказка."
            )
            return
        if not self.settings.is_allowed(user_id):
            await self.tg.send_message(chat_id, "У тебя нет доступа к этому боту.")
            return
        try:
            remote_name = build_track_name(text, None)
        except InvalidTrackName:
            await self.tg.send_message(
                chat_id, "Не понял название. Напиши в формате: Исполнитель - Название"
            )
            return

        self._pending.pop(chat_id, None)
        status_id = await self.tg.send_message(chat_id, f"Скачиваю «{remote_name}»…")
        async with self._semaphore:
            try:
                size = await self._download_and_upload(
                    chat_id, status_id, pending.file_id, remote_name
                )
            except FtpUploadError as exc:
                logger.exception("Ошибка загрузки на FTP")
                await self.tg.edit_message(
                    chat_id, status_id, f"❌ Не удалось залить на FTP: {exc}"
                )
                return
            except TelegramError as exc:
                logger.exception("Ошибка Telegram API")
                await self.tg.edit_message(chat_id, status_id, f"❌ Ошибка Telegram: {exc}")
                return
        if size:
            await self._after_upload(chat_id, status_id, remote_name, size)

    async def _handle_update(self, update: dict[str, Any]) -> None:
        message = update.get("message")
        if not isinstance(message, dict):
            return
        chat = message.get("chat") or {}
        user = message.get("from") or {}
        chat_id = chat.get("id")
        user_id = user.get("id")
        if chat_id is None or user_id is None:
            return

        text = message.get("text") or ""
        command = _command(text)
        if command == "/id":
            await self.tg.send_message(chat_id, f"Твой Telegram ID: {user_id}")
            return
        if command in ("/start", "/help"):
            greeting = "Привет! " if command == "/start" else ""
            await self.tg.send_message(chat_id, greeting + HELP_TEXT)
            return
        if command is not None:
            return

        media = _extract_audio(message)
        if media is None:
            if text.strip():
                await self._handle_name_reply(chat_id, int(user_id), text)
            return

        if not self.settings.is_allowed(int(user_id)):
            logger.warning("Отказ в доступе пользователю %s", user_id)
            await self.tg.send_message(chat_id, "У тебя нет доступа к этому боту.")
            return

        file_id, file_size, file_name, mime_type = media
        if not file_id:
            return

        async with self._semaphore:
            await self._handle_audio(
                chat_id,
                file_id,
                file_size,
                file_name,
                mime_type,
                message.get("caption"),
            )

    async def run(self) -> None:
        offset: int | None = None
        logger.info("Бот запущен")
        while True:
            try:
                updates = await self.tg.get_updates(offset)
            except TelegramError as exc:
                logger.warning("getUpdates: %s", exc)
                await asyncio.sleep(3)
                continue

            for update in updates:
                update_id = update.get("update_id")
                if isinstance(update_id, int):
                    offset = update_id + 1
                await self._handle_update(update)

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)


async def run() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stdout,
    )

    try:
        settings = load_settings()
    except ConfigError as exc:
        logger.error("Ошибка конфигурации: %s", exc)
        raise SystemExit(1) from exc

    tg = TelegramClient(settings.bot_token)
    app = BotApp(tg, settings)
    try:
        await app.run()
    finally:
        await app.close()
        await tg.close()


def main() -> None:
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
