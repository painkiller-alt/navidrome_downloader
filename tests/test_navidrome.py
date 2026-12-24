import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from config import Settings
from navidrome import (
    NavidromeScanError,
    find_track,
    get_scan_status,
    wait_for_track,
    wait_scan_complete,
)


def make_settings():
    return Settings(
        bot_token="123:test",
        allowed_user_ids=frozenset({42}),
        ftp_host="127.0.0.1",
        ftp_port=21,
        ftp_user="user",
        ftp_password="pass",
        ftp_music_dir="music",
        navidrome_url="http://127.0.0.1:4534",
        navidrome_user="user",
        navidrome_password="pass",
        navidrome_scan_enabled=True,
    )


class FindTrackTest(unittest.IsolatedAsyncioTestCase):
    async def test_matches_by_path(self):
        settings = make_settings()
        api = AsyncMock(
            return_value={
                "searchResult3": {
                    "song": [{"path": "Artist - Title.mp3", "title": "Title", "artist": "Artist"}]
                }
            }
        )
        with patch("navidrome._api_get", new=api):
            self.assertTrue(await find_track(settings, "Artist - Title.mp3"))

    async def test_matches_by_artist_and_title(self):
        settings = make_settings()
        api = AsyncMock(
            return_value={
                "searchResult3": {
                    "song": [{"path": "Artist/Album/01.mp3", "title": "Title", "artist": "Artist"}]
                }
            }
        )
        with patch("navidrome._api_get", new=api):
            self.assertTrue(await find_track(settings, "Artist - Title.mp3"))

    async def test_not_found(self):
        settings = make_settings()
        api = AsyncMock(return_value={"searchResult3": {"song": []}})
        with patch("navidrome._api_get", new=api):
            self.assertFalse(await find_track(settings, "Artist - Title.mp3"))

    async def test_wait_for_track_retries(self):
        settings = make_settings()
        api = AsyncMock(
            side_effect=[
                {"searchResult3": {"song": []}},
                {"searchResult3": {"song": [{"path": "Artist - Title.mp3"}]}},
            ]
        )
        with patch("navidrome._api_get", new=api):
            self.assertTrue(
                await wait_for_track(settings, "Artist - Title.mp3", timeout=1, poll_interval=0)
            )
        self.assertEqual(api.await_count, 2)


class ScanWaitTest(unittest.IsolatedAsyncioTestCase):
    async def test_waits_for_new_last_scan(self):
        settings = make_settings()
        statuses = [
            {"scanStatus": {"scanning": False, "lastScan": "old"}},
            {"scanStatus": {"scanning": True, "lastScan": "old"}},
            {"scanStatus": {"scanning": False, "lastScan": "new"}},
        ]
        api = AsyncMock(side_effect=statuses)
        with patch("navidrome._api_get", new=api):
            # первый вызов — до старта скана, дальше — опросы
            before = await get_scan_status(settings)
            status = await wait_scan_complete(
                settings, before.get("lastScan"), timeout=1, poll_interval=0
            )
        self.assertEqual(status["lastScan"], "new")

    async def test_timeout(self):
        settings = make_settings()
        api = AsyncMock(return_value={"scanStatus": {"scanning": True, "lastScan": "old"}})
        with patch("navidrome._api_get", new=api):
            with self.assertRaises(NavidromeScanError):
                await wait_scan_complete(settings, "old", timeout=0.01, poll_interval=0.005)


if __name__ == "__main__":
    unittest.main()
