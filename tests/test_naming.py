import unittest

from naming import InvalidTrackName, build_track_name, is_mp3_audio


class BuildTrackNameTest(unittest.TestCase):
    def test_from_file_name(self):
        self.assertEqual(build_track_name(None, "Artist - Title.mp3"), "Artist - Title.mp3")

    def test_caption_has_priority(self):
        self.assertEqual(
            build_track_name("Artist - Title", "random.mp3"), "Artist - Title.mp3"
        )

    def test_en_dash_and_spaces(self):
        self.assertEqual(
            build_track_name("  Artist  –  Title  ", "x.mp3"), "Artist - Title.mp3"
        )

    def test_forbidden_chars_removed(self):
        self.assertEqual(
            build_track_name("AC/DC - Back: In Black", "x.mp3"),
            "AC DC - Back In Black.mp3",
        )

    def test_path_and_extension_stripped(self):
        self.assertEqual(
            build_track_name(None, r"D:\music\Artist - Title.MP3"), "Artist - Title.mp3"
        )

    def test_title_with_dash(self):
        self.assertEqual(
            build_track_name("Artist - Title - Remix", "x.mp3"),
            "Artist - Title - Remix.mp3",
        )

    def test_missing_dash_falls_back_to_file_name(self):
        self.assertEqual(
            build_track_name("просто подпись", "Artist - Title.mp3"),
            "Artist - Title.mp3",
        )

    def test_invalid(self):
        with self.assertRaises(InvalidTrackName):
            build_track_name(None, "no_dash.mp3")
        with self.assertRaises(InvalidTrackName):
            build_track_name("Artist -   ", "x.mp3")


class IsMp3Test(unittest.TestCase):
    def test_mime(self):
        self.assertTrue(is_mp3_audio("audio/mpeg", None))
        self.assertTrue(is_mp3_audio("audio/mpeg", "track.bin"))

    def test_extension(self):
        self.assertTrue(is_mp3_audio(None, "track.MP3"))

    def test_not_mp3(self):
        self.assertFalse(is_mp3_audio("audio/flac", "track.flac"))
        self.assertFalse(is_mp3_audio(None, "track.ogg"))


if __name__ == "__main__":
    unittest.main()
