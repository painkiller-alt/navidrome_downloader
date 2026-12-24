"""Чтение тегов MP3 (исполнитель, название) через mutagen."""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)


def _first(value: object) -> str:
    if isinstance(value, (list, tuple)):
        parts = [str(item).strip() for item in value if str(item).strip()]
        return ", ".join(parts)
    if value is None:
        return ""
    return str(value).strip()


def read_artist_title(path: Path) -> tuple[str, str] | None:
    """Возвращает (artist, title) из тегов файла или None, если чего-то не хватает.

    Импорт mutagen ленивый, чтобы не занимать память, пока не пришёл файл.
    """
    try:
        from mutagen import File as MutagenFile
    except ImportError:
        logger.warning("mutagen не установлен — теги не читаются")
        return None

    try:
        audio = MutagenFile(path, easy=True)
    except Exception as exc:  # noqa: BLE001 - битые/нестандартные теги не должны ронять бота
        logger.info("Не удалось прочитать теги %s: %s", path.name, exc)
        return None
    if audio is None or not audio.tags:
        return None

    tags = audio.tags
    artist = _first(tags.get("artist")) or _first(tags.get("albumartist"))
    title = _first(tags.get("title"))
    if not artist or not title:
        return None
    return artist, title
