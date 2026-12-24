import tempfile
import unittest
from pathlib import Path

from mutagen.id3 import ID3, TIT2, TPE1, TPE2

from metadata import read_artist_title

MP3_FRAME = b"\xff\xfb\x90\x00" + b"\x00" * 413


class ReadArtistTitleTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def make_mp3(self, tags) -> Path:
        path = self.dir / "track.mp3"
        path.write_bytes(MP3_FRAME * 10)
        tag = ID3()
        for frame in tags:
            tag.add(frame)
        tag.save(path)
        return path

    def test_reads_artist_and_title(self):
        path = self.make_mp3([TPE1(encoding=3, text="Artist"), TIT2(encoding=3, text="Title")])
        self.assertEqual(read_artist_title(path), ("Artist", "Title"))

    def test_albumartist_fallback(self):
        path = self.make_mp3([TPE2(encoding=3, text="Album Artist"), TIT2(encoding=3, text="Title")])
        self.assertEqual(read_artist_title(path), ("Album Artist", "Title"))

    def test_title_only_returns_none(self):
        path = self.make_mp3([TIT2(encoding=3, text="Title")])
        self.assertIsNone(read_artist_title(path))

    def test_no_tags_returns_none(self):
        path = self.dir / "untagged.mp3"
        path.write_bytes(MP3_FRAME * 10)
        self.assertIsNone(read_artist_title(path))

    def test_garbage_file_returns_none(self):
        path = self.dir / "garbage.mp3"
        path.write_bytes(b"not an mp3")
        self.assertIsNone(read_artist_title(path))


if __name__ == "__main__":
    unittest.main()
