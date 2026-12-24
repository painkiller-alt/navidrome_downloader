"""Telegram-бот: принимает MP3 и заливает его на FTP для Navidrome.

Реализован на httpx без тяжёлых фреймворков, чтобы занимать минимум памяти
(на сервере всего ~700 МБ RAM).
"""

from __future__ import annotations

import asyncio
import logging
import sys
import tempfile
from pathlib import Path
from typing import Any

import httpx

from config import ConfigError, Settings, load_settings
from ftp_upload import FtpUploadError, upload_track
from naming import InvalidTrackName, build_track_name, is_mp3_audio
from navidrome import NavidromeScanError, trigger_scan

logger = logging.getLogger(__name__)

HELP_TEXT = (
    "Пришли MP3-файл (до 20 МБ).\n"
    "Имя будет «Исполнитель - Название.mp3» — берётся из подписи к файлу, "
    "а если её нет, из исходного имени файла.\n"
    "Пример подписи: Artist - Track Name"
)

BOT_COMMANDS = ("/start", "/help", "/id")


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

    async def call(self, method: str, *, timeout: httpx.Timeout | None = None, **params: Any) -> Any:
        try:
            response = await self._client.post(
                f"/bot{self._token}/{method}", json=params, timeout=timeout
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
        result = await self.call("getUpdates", timeout=self._poll_timeout, **params)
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
    tg: TelegramClient, settings: Settings, chat_id: int, remote_name: str
) -> None:
    delay = settings.navidrome_scan_delay
    if delay > 0:
        await asyncio.sleep(delay)
    try:
        await trigger_scan(settings)
    except NavidromeScanError as exc:
        logger.warning("Рескан не запущен: %s", exc)
        await tg.send_message(
            chat_id, f"⚠️ «{remote_name}» загружен, но рескан Navidrome не запустился: {exc}"
        )
        return
    await tg.send_message(chat_id, f"Navidrome: скан библиотеки запущен ({remote_name}).")


class BotApp:
    def __init__(self, tg: TelegramClient, settings: Settings) -> None:
        self.tg = tg
        self.settings = settings
        self._semaphore = asyncio.Semaphore(2)
        self._tasks: set[asyncio.Task[None]] = set()

    def _spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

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

        media = _extract_audio(message)
        if media is None:
            if command is None:
                await self.tg.send_message(
                    chat_id, "Пришли MP3-файл как аудио или документ. /help — подсказка."
                )
            return

        if not self.settings.is_allowed(int(user_id)):
            logger.warning("Отказ в доступе пользователю %s", user_id)
            await self.tg.send_message(chat_id, "У тебя нет доступа к этому боту.")
            return

        file_id, file_size, file_name, mime_type = media
        if not file_id:
            return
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

        try:
            remote_name = build_track_name(message.get("caption"), file_name)
        except InvalidTrackName as exc:
            await self.tg.send_message(chat_id, str(exc))
            return

        status_id = await self.tg.send_message(chat_id, f"Скачиваю «{remote_name}»…")

        async with self._semaphore:
            try:
                with tempfile.TemporaryDirectory(prefix="navidrome_dl_") as tmp_dir:
                    local_path = Path(tmp_dir) / remote_name
                    actual_size = await self.tg.download_file(
                        file_id, local_path, self.settings.max_file_size
                    )
                    if actual_size == 0:
                        await self.tg.edit_message(
                            chat_id, status_id, "Не удалось скачать файл из Telegram (пустой файл)."
                        )
                        return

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

        await self.tg.edit_message(
            chat_id,
            status_id,
            f"✅ Загружено: {remote_name} ({_format_size(actual_size)})",
        )

        if self.settings.navidrome_scan_enabled:
            if self.settings.navidrome_scan_delay > 0:
                await self.tg.send_message(
                    chat_id,
                    f"Navidrome: скан запущу через {self.settings.navidrome_scan_delay} с "
                    "(чтобы rclone увидел новый файл).",
                )
            self._spawn(_delayed_scan(self.tg, self.settings, chat_id, remote_name))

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
