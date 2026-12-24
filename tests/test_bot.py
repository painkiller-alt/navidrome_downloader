import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from mutagen.id3 import ID3, TIT2, TPE1

from config import Settings
from main import ASK_NAME_TEXT, BotApp

MP3_FRAME = b"\xff\xfb\x90\x00" + b"\x00" * 413


def make_tagged_mp3(artist="Tag Artist", title="Tag Title") -> bytes:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "tagged.mp3"
        path.write_bytes(MP3_FRAME * 10)
        tag = ID3()
        tag.add(TPE1(encoding=3, text=artist))
        tag.add(TIT2(encoding=3, text=title))
        tag.save(path)
        return path.read_bytes()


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


AUDIO = {"file_id": "f", "file_name": "x.mp3", "mime_type": "audio/mpeg"}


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

    async def test_upload_uses_id3_tags_without_caption(self):
        tg = FakeTelegram(make_tagged_mp3("Tag Artist", "Tag Title"))
        app = BotApp(tg, make_settings())
        update = make_update(audio={**AUDIO, "file_name": "random.mp3"})
        with patch("main.upload_track", new=AsyncMock()) as upload:
            await app._handle_update(update)
        upload.assert_awaited_once()
        self.assertEqual(upload.await_args.args[2], "Tag Artist - Tag Title.mp3")
        self.assertIn("Загружено", tg.messages[-1][2])

    async def test_tags_ignore_caption(self):
        tg = FakeTelegram(make_tagged_mp3("Tag Artist", "Tag Title"))
        app = BotApp(tg, make_settings())
        update = make_update(audio=AUDIO, caption="Wrong - Caption")
        with patch("main.upload_track", new=AsyncMock()) as upload:
            await app._handle_update(update)
        self.assertEqual(upload.await_args.args[2], "Tag Artist - Tag Title.mp3")

    async def test_caption_used_when_no_tags(self):
        tg = FakeTelegram()
        app = BotApp(tg, make_settings())
        update = make_update(audio=AUDIO, caption="Artist - Title")
        with patch("main.upload_track", new=AsyncMock()) as upload:
            await app._handle_update(update)
        upload.assert_awaited_once()
        args = upload.await_args.args
        self.assertEqual(args[2], "Artist - Title.mp3")
        self.assertEqual(Path(args[1]).name, "Artist - Title.mp3")
        self.assertIn("Загружено", tg.messages[-1][2])

    async def test_asks_name_when_no_tags_and_no_caption(self):
        tg = FakeTelegram()
        app = BotApp(tg, make_settings())
        with patch("main.upload_track", new=AsyncMock()) as upload:
            await app._handle_update(make_update(audio=AUDIO))
        upload.assert_not_awaited()
        self.assertEqual(tg.messages[-1][2], ASK_NAME_TEXT)
        self.assertIn(100, app._pending)

    async def test_invalid_caption_asks_name(self):
        tg = FakeTelegram()
        app = BotApp(tg, make_settings())
        with patch("main.upload_track", new=AsyncMock()):
            await app._handle_update(make_update(audio=AUDIO, caption="просто подпись"))
        self.assertEqual(tg.messages[-1][2], ASK_NAME_TEXT)

    async def test_name_reply_uploads_pending_track(self):
        tg = FakeTelegram()
        app = BotApp(tg, make_settings())
        with patch("main.upload_track", new=AsyncMock()) as upload:
            await app._handle_update(make_update(audio=AUDIO))
            await app._handle_update(make_update(text="New Artist - New Track"))
        upload.assert_awaited_once()
        self.assertEqual(upload.await_args.args[2], "New Artist - New Track.mp3")
        self.assertIn("Загружено", tg.messages[-1][2])
        self.assertNotIn(100, app._pending)

    async def test_invalid_name_reply_asks_again(self):
        tg = FakeTelegram()
        app = BotApp(tg, make_settings())
        with patch("main.upload_track", new=AsyncMock()) as upload:
            await app._handle_update(make_update(audio=AUDIO))
            await app._handle_update(make_update(text="без разделителя"))
        upload.assert_not_awaited()
        self.assertIn("Исполнитель - Название", tg.messages[-1][2])
        self.assertIn(100, app._pending)

    async def test_scan_and_notification_after_delay(self):
        tg = FakeTelegram()
        app = BotApp(tg, make_settings(navidrome_scan_enabled=True, navidrome_scan_delay=0))
        update = make_update(audio=AUDIO, caption="Artist - Title")
        with (
            patch("main.upload_track", new=AsyncMock()),
            patch("main.get_scan_status", new=AsyncMock(return_value={"lastScan": "old"})),
            patch("main.trigger_scan", new=AsyncMock()) as scan,
            patch("main.wait_scan_complete", new=AsyncMock()) as wait_scan,
            patch("main.wait_for_track", new=AsyncMock(return_value=True)) as wait_track,
        ):
            await app._handle_update(update)
            await asyncio.gather(*app._tasks)
        scan.assert_awaited_once()
        wait_scan.assert_awaited_once()
        wait_track.assert_awaited_once()
        self.assertEqual(wait_track.await_args.args[1], "Artist - Title.mp3")
        self.assertIn("Трек загружен в Navidrome", tg.messages[-1][2])
        self.assertIn("Artist - Title.mp3", tg.messages[-1][2])

    async def test_notification_when_track_not_found(self):
        tg = FakeTelegram()
        app = BotApp(tg, make_settings(navidrome_scan_enabled=True, navidrome_scan_delay=0))
        update = make_update(audio=AUDIO, caption="Artist - Title")
        with (
            patch("main.upload_track", new=AsyncMock()),
            patch("main.get_scan_status", new=AsyncMock(return_value={"lastScan": "old"})),
            patch("main.trigger_scan", new=AsyncMock()),
            patch("main.wait_scan_complete", new=AsyncMock()),
            patch("main.wait_for_track", new=AsyncMock(return_value=False)),
        ):
            await app._handle_update(update)
            await asyncio.gather(*app._tasks)
        self.assertIn("не нашёлся", tg.messages[-1][2])


if __name__ == "__main__":
    unittest.main()
