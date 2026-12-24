import asyncio
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from config import Settings
from main import BotApp


def make_settings(**overrides):
    values = dict(
        bot_token="123:test",
        allowed_user_ids=frozenset({42}),
        ftp_host="127.0.0.1",
        ftp_port=21,
        ftp_user="user",
        ftp_password="pass",
        ftp_music_dir="music",
        navidrome_url="",
        navidrome_user="",
        navidrome_password="",
        navidrome_scan_enabled=False,
        navidrome_scan_delay=0,
    )
    values.update(overrides)
    return Settings(**values)


class FakeTelegram:
    def __init__(self, file_content=b"ID3data"):
        self.messages = []
        self.downloads = []
        self.file_content = file_content
        self._next_id = 1

    async def send_message(self, chat_id, text):
        message_id = self._next_id
        self._next_id += 1
        self.messages.append((chat_id, message_id, text))
        return message_id

    async def edit_message(self, chat_id, message_id, text):
        self.messages.append((chat_id, message_id, text))

    async def download_file(self, file_id, destination, max_size):
        self.downloads.append((file_id, destination))
        destination.write_bytes(self.file_content)
        return len(self.file_content)


def make_update(user_id=42, **message):
    base = {
        "message_id": 1,
        "from": {"id": user_id, "is_bot": False},
        "chat": {"id": 100},
    }
    base.update(message)
    return {"update_id": 1, "message": base}


class BotAppTest(unittest.IsolatedAsyncioTestCase):
    async def test_id_command(self):
        tg = FakeTelegram()
        app = BotApp(tg, make_settings())
        await app._handle_update(make_update(text="/id"))
        self.assertIn("42", tg.messages[0][2])

    async def test_denied_user(self):
        tg = FakeTelegram()
        app = BotApp(tg, make_settings())
        update = make_update(
            user_id=99,
            document={"file_id": "f", "file_name": "Artist - Title.mp3", "mime_type": "audio/mpeg"},
        )
        await app._handle_update(update)
        self.assertIn("нет доступа", tg.messages[0][2])
        self.assertEqual(tg.downloads, [])

    async def test_not_mp3(self):
        tg = FakeTelegram()
        app = BotApp(tg, make_settings())
        update = make_update(
            document={"file_id": "f", "file_name": "Artist - Title.flac", "mime_type": "audio/flac"},
        )
        await app._handle_update(update)
        self.assertIn("MP3", tg.messages[0][2])

    async def test_invalid_name(self):
        tg = FakeTelegram()
        app = BotApp(tg, make_settings())
        update = make_update(
            document={"file_id": "f", "file_name": "track.mp3", "mime_type": "audio/mpeg"},
        )
        await app._handle_update(update)
        self.assertIn("Исполнитель - Название", tg.messages[0][2])

    async def test_upload_success(self):
        tg = FakeTelegram()
        app = BotApp(tg, make_settings())
        update = make_update(
            caption="Artist - Title",
            audio={"file_id": "f", "file_name": "x.mp3", "mime_type": "audio/mpeg"},
        )
        with patch("main.upload_track", new=AsyncMock()) as upload:
            await app._handle_update(update)
        upload.assert_awaited_once()
        args = upload.await_args.args
        self.assertEqual(args[2], "Artist - Title.mp3")
        self.assertEqual(Path(args[1]).name, "Artist - Title.mp3")
        self.assertIn("Загружено", tg.messages[-1][2])
        self.assertIn("Artist - Title.mp3", tg.messages[-1][2])

    async def test_scan_spawned_after_delay(self):
        tg = FakeTelegram()
        app = BotApp(tg, make_settings(navidrome_scan_enabled=True, navidrome_scan_delay=0))
        update = make_update(
            caption="Artist - Title",
            audio={"file_id": "f", "file_name": "x.mp3", "mime_type": "audio/mpeg"},
        )
        with (
            patch("main.upload_track", new=AsyncMock()),
            patch("main.trigger_scan", new=AsyncMock()) as scan,
        ):
            await app._handle_update(update)
            await asyncio.gather(*app._tasks)
        scan.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
