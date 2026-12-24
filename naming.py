"""Нормализация имени трека вида «Исполнитель - Название.mp3»."""

from __future__ import annotations

import re
import unicodedata

MAX_STEM_LENGTH = 180
AUDIO_EXTENSIONS = (".mp3",)
# Символы, недопустимые в именах файлов (Windows/FTP/Navidrome).
_FORBIDDEN = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')
_DASHES = (" - ", " – ", " — ", " − ", " ‒ ", " ― ")
_NO_ARTIST_TITLE_SPLIT = " - "


class InvalidTrackName(ValueError):
    """Не удалось получить корректное имя «Исполнитель - Название»."""


def _clean_part(value: str) -> str:
    value = unicodedata.normalize("NFC", value)
    value = _FORBIDDEN.sub(" ", value)
    value = value.replace("\u00a0", " ")
    value = re.sub(r"\s+", " ", value)
    return value.strip(" .")


def build_track_name(caption: str | None, file_name: str | None) -> str:
    """Возвращает имя файла «Исполнитель - Название.mp3».

    Приоритет: подпись к файлу (caption), затем исходное имя файла.
    Бросает InvalidTrackName, если нет разделителя « - » или одна из частей пустая.
    """
    candidates = ((caption, False), (file_name, True))
    for raw, is_file_name in candidates:
        if not raw:
            continue
        text = raw.strip()
        if is_file_name:
            # Убираем возможный путь и расширение из имени файла.
            text = text.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
            low = text.lower()
            for ext in (".mp3", ".mpeg", ".m4a", ".flac", ".ogg", ".wav", ".aac"):
                if low.endswith(ext):
                    text = text[: -len(ext)]
                    break

        # Приводим разные тире к « - ».
        for dash in _DASHES:
            text = text.replace(dash, _NO_ARTIST_TITLE_SPLIT)

        if _NO_ARTIST_TITLE_SPLIT not in text:
            continue

        artist, title = text.split(_NO_ARTIST_TITLE_SPLIT, 1)
        try:
            return build_from_artist_title(artist, title)
        except InvalidTrackName:
            continue

    raise InvalidTrackName(
        "Не получилось имя вида «Исполнитель - Название». "
        "Напиши его сообщением в формате: Исполнитель - Название."
    )


def build_from_artist_title(artist: str, title: str) -> str:
    """Собирает нормализованное имя файла из отдельных частей."""
    artist_clean = _clean_part(artist or "")
    title_clean = _clean_part(title or "")
    if not artist_clean or not title_clean:
        raise InvalidTrackName("Пустой исполнитель или название")

    stem = f"{artist_clean} - {title_clean}"
    if len(stem) > MAX_STEM_LENGTH:
        stem = stem[:MAX_STEM_LENGTH].rstrip(" .")
    if not stem:
        raise InvalidTrackName("Пустое имя файла")
    return stem + ".mp3"


def is_mp3_audio(mime_type: str | None, file_name: str | None) -> bool:
    """Проверяет, что присланный файл — MP3."""
    mime = (mime_type or "").lower()
    if mime in {"audio/mpeg", "audio/mp3", "audio/mpeg3", "audio/x-mpeg-3"}:
        return True
    name = (file_name or "").lower()
    return name.endswith(".mp3")
