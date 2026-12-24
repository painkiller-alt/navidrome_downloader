"""Настройки бота, читаются из переменных окружения / файла .env."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
MAX_TELEGRAM_FILE_SIZE = 20 * 1024 * 1024  # лимит Bot API на скачивание файла ботом


class ConfigError(ValueError):
    """Некорректная или неполная конфигурация."""


def _require(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ConfigError(f"Не задана обязательная переменная окружения {name}")
    return value


def _optional(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _parse_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} должно быть целым числом") from exc


def _parse_ids(name: str) -> frozenset[int]:
    raw = os.getenv(name, "").strip()
    if not raw:
        return frozenset()
    ids: set[int] = set()
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            ids.add(int(part))
        except ValueError as exc:
            raise ConfigError(f"{name}: '{part}' не похоже на Telegram user id") from exc
    return frozenset(ids)


@dataclass(frozen=True, slots=True)
class Settings:
    bot_token: str
    allowed_user_ids: frozenset[int]
    ftp_host: str
    ftp_port: int
    ftp_user: str
    ftp_password: str
    ftp_music_dir: str
    navidrome_url: str
    navidrome_user: str
    navidrome_password: str
    navidrome_scan_enabled: bool
    navidrome_scan_delay: int = 65
    max_file_size: int = MAX_TELEGRAM_FILE_SIZE

    def is_allowed(self, user_id: int) -> bool:
        # Пустой список = доступ разрешён всем (удобно для личного теста).
        return not self.allowed_user_ids or user_id in self.allowed_user_ids


def load_settings() -> Settings:
    load_dotenv(BASE_DIR / ".env")

    scan_enabled = _optional("NAVIDROME_SCAN_ENABLED", "true").lower() not in {
        "0",
        "false",
        "no",
        "off",
    }
    navidrome_url = _optional("NAVIDROME_URL").rstrip("/")
    navidrome_user = _optional("NAVIDROME_USER")
    navidrome_password = _optional("NAVIDROME_PASSWORD")

    if scan_enabled and not (navidrome_url and navidrome_user and navidrome_password):
        raise ConfigError(
            "Для рескана Navidrome нужны NAVIDROME_URL, NAVIDROME_USER и NAVIDROME_PASSWORD "
            "(или установите NAVIDROME_SCAN_ENABLED=false)"
        )

    return Settings(
        bot_token=_require("BOT_TOKEN"),
        allowed_user_ids=_parse_ids("ALLOWED_USER_IDS"),
        ftp_host=_require("FTP_HOST"),
        ftp_port=_parse_int("FTP_PORT", 21),
        ftp_user=_require("FTP_USER"),
        ftp_password=_require("FTP_PASSWORD"),
        ftp_music_dir=_optional("FTP_MUSIC_DIR", "music").strip("/") or "music",
        navidrome_url=navidrome_url,
        navidrome_user=navidrome_user,
        navidrome_password=navidrome_password,
        navidrome_scan_enabled=scan_enabled,
        navidrome_scan_delay=max(0, _parse_int("NAVIDROME_SCAN_DELAY", 65)),
    )
