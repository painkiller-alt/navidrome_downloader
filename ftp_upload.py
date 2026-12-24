"""Загрузка файла на FTP: сначала во временное имя, затем атомарный rename."""

from __future__ import annotations

import logging
from pathlib import Path

import aioftp

from config import Settings

logger = logging.getLogger(__name__)


class FtpUploadError(RuntimeError):
    """Ошибка загрузки на FTP."""


async def upload_track(settings: Settings, local_path: Path, remote_name: str) -> None:
    """Кладёт файл в FTP_MUSIC_DIR/remote_name.

    Используется временное имя ``.<remote_name>.part``, чтобы Navidrome
    не увидел недописанный файл, если скан запустится во время загрузки.
    """
    temp_name = f".{remote_name}.part"
    music_dir = settings.ftp_music_dir

    try:
        async with aioftp.Client.context(
            settings.ftp_host,
            port=settings.ftp_port,
            user=settings.ftp_user,
            password=settings.ftp_password,
        ) as client:
            await client.make_directory(music_dir, parents=True)
            await client.change_directory(music_dir)

            logger.info("FTP: загружаю %s → %s/%s", local_path, music_dir, remote_name)
            try:
                await client.upload(local_path, temp_name, write_into=True)
                if await client.exists(remote_name):
                    await client.remove(remote_name)
                await client.rename(temp_name, remote_name)
            except Exception:
                # Пытаемся подчистить временный файл, но не маскируем исходную ошибку.
                try:
                    if await client.exists(temp_name):
                        await client.remove(temp_name)
                except Exception:  # noqa: BLE001
                    pass
                raise
    except Exception as exc:  # noqa: BLE001
        raise FtpUploadError(f"{type(exc).__name__}: {exc}") from exc
