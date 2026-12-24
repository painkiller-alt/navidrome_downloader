"""Telegram-бот: принимает MP3 и заливает его на FTP для Navidrome."""

from __future__ import annotations

import asyncio
import logging
import sys
import tempfile
from pathlib import Path

from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from config import ConfigError, Settings, load_settings
from ftp_upload import FtpUploadError, upload_track
from naming import InvalidTrackName, build_track_name, is_mp3_audio
from navidrome import NavidromeScanError, trigger_scan

logger = logging.getLogger(__name__)

router = Router()

HELP_TEXT = (
    "Пришли MP3-файл (до 20 МБ).\n"
    "Имя будет «Исполнитель - Название.mp3» — берётся из подписи к файлу, "
    "а если её нет, из исходного имени файла.\n"
    "Пример подписи: Artist - Track Name"
)


def _extract_audio(message: Message) -> tuple[str, int | None, str | None, str | None] | None:
    """Возвращает (file_id, file_size, file_name, mime_type) для аудио/документа."""
    if message.audio:
        return (
            message.audio.file_id,
            message.audio.file_size,
            message.audio.file_name,
            message.audio.mime_type,
        )
    if message.document:
        return (
            message.document.file_id,
            message.document.file_size,
            message.document.file_name,
            message.document.mime_type,
        )
    return None


def _format_size(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} МБ"
    if size >= 1024:
        return f"{size / 1024:.1f} КБ"
    return f"{size} Б"


@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    await message.answer("Привет! " + HELP_TEXT)


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(HELP_TEXT)


@router.message(Command("id"))
async def cmd_id(message: Message) -> None:
    await message.answer(f"Твой Telegram ID: {message.from_user.id if message.from_user else '?'}")


@router.message(F.audio | F.document)
async def handle_audio(message: Message, settings: Settings, bot: Bot) -> None:
    user = message.from_user
    if user is None or not settings.is_allowed(user.id):
        logger.warning("Отказ в доступе пользователю %s", user.id if user else "?")
        await message.answer("У тебя нет доступа к этому боту.")
        return

    info = _extract_audio(message)
    if info is None:
        return
    file_id, file_size, file_name, mime_type = info

    if not is_mp3_audio(mime_type, file_name):
        await message.answer("Нужен именно MP3-файл.")
        return

    if file_size is not None and file_size > settings.max_file_size:
        await message.answer(
            f"Файл слишком большой ({_format_size(file_size)}). "
            f"Telegram отдаёт ботам файлы до {_format_size(settings.max_file_size)}."
        )
        return

    try:
        remote_name = build_track_name(message.caption, file_name)
    except InvalidTrackName as exc:
        await message.answer(str(exc))
        return

    status = await message.answer(f"Скачиваю «{remote_name}»…")

    try:
        with tempfile.TemporaryDirectory(prefix="navidrome_dl_") as tmp_dir:
            local_path = Path(tmp_dir) / remote_name
            await bot.download(file_id, destination=local_path)
            if not local_path.exists() or local_path.stat().st_size == 0:
                await status.edit_text("Не удалось скачать файл из Telegram (пустой файл).")
                return
            actual_size = local_path.stat().st_size
            if actual_size > settings.max_file_size:
                await status.edit_text(
                    f"Файл слишком большой ({_format_size(actual_size)})."
                )
                return

            await status.edit_text(f"Заливаю на FTP «{remote_name}»…")
            await upload_track(settings, local_path, remote_name)
    except FtpUploadError as exc:
        logger.exception("Ошибка загрузки на FTP")
        await status.edit_text(f"❌ Не удалось залить на FTP: {exc}")
        return
    except TelegramAPIError as exc:
        logger.exception("Ошибка Telegram API")
        await status.edit_text(f"❌ Ошибка Telegram: {exc}")
        return

    try:
        await trigger_scan(settings)
    except NavidromeScanError as exc:
        logger.warning("Рескан не запущен: %s", exc)
        await status.edit_text(
            f"✅ Загружено: {remote_name} ({_format_size(actual_size)})\n"
            f"⚠️ Рескан Navidrome не запустился: {exc}"
        )
        return

    await status.edit_text(
        f"✅ Загружено: {remote_name} ({_format_size(actual_size)})\n"
        "Navidrome: скан библиотеки запущен."
    )


@router.message()
async def handle_other(message: Message) -> None:
    if message.from_user is None:
        return
    await message.answer("Пришли MP3-файл как аудио или документ. /help — подсказка.")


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

    bot = Bot(token=settings.bot_token)
    dp = Dispatcher()
    dp["settings"] = settings
    dp.include_router(router)

    logger.info("Бот запущен")
    try:
        await dp.start_polling(bot, allowed_updates=["message"])
    finally:
        await bot.session.close()


def main() -> None:
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
