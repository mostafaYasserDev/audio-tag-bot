"""اختبارات محرّك تعديل الصوت (من غير أي اتصال بتيليجرام)."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from audio_editor import (
    MAX_ARTIST_LEN,
    MAX_TITLE_LEN,
    AudioEditError,
    build_filename,
    choose_bitrate_kbps,
    clean_tag_text,
    check_ffmpeg,
    find_ffmpeg,
    format_duration,
    format_size,
    guess_title_artist_from_filename,
    humanize_filename,
    normalize_album_value,
    normalize_artist_value,
    parse_both_input,
    probe_audio,
    render_mp3,
)


class AudioEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        check_ffmpeg()
        cls.ffmpeg = find_ffmpeg()
        cls.tmp = Path(tempfile.mkdtemp(prefix="audio-editor-tests-"))
        cls.cover_png = cls.tmp / "cover.png"
        cls._run(
            "-f", "lavfi", "-i", "color=c=red:s=200x200:d=1",
            "-frames:v", "1", str(cls.cover_png),
        )
        cls.cover_jpg = cls.tmp / "new_cover.jpg"
        cls._run(
            "-f", "lavfi", "-i", "color=c=blue:s=200x200:d=1",
            "-frames:v", "1", str(cls.cover_jpg),
        )

        plain_mp3 = cls.tmp / "plain.mp3"
        cls._run(
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-c:a", "libmp3lame", "-b:a", "128k",
            "-metadata", "title=Old Title", "-metadata", "artist=Old Artist",
            str(plain_mp3),
        )
        cls.tagged_mp3 = cls.tmp / "tagged.mp3"
        cls._run(
            "-i", str(plain_mp3), "-i", str(cls.cover_png),
            "-map", "0:a", "-map", "1:v", "-c", "copy",
            "-disposition:v:0", "attached_pic", str(cls.tagged_mp3),
        )

        plain_m4a = cls.tmp / "plain.m4a"
        cls._run(
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-c:a", "aac", "-b:a", "128k",
            "-metadata", "title=Old M4A", "-metadata", "artist=Old Artist",
            str(plain_m4a),
        )
        cls.tagged_m4a = cls.tmp / "tagged.m4a"
        cls._run(
            "-i", str(plain_m4a), "-i", str(cls.cover_png),
            "-map", "0:a", "-map", "1:v", "-c", "copy",
            "-disposition:v:0", "attached_pic", str(cls.tagged_m4a),
        )

        cls.voice_ogg = cls.tmp / "voice.ogg"
        cls._run(
            "-f", "lavfi", "-i", "sine=frequency=300:duration=2",
            "-c:a", "libopus", "-b:a", "32k", "-ac", "1", str(cls.voice_ogg),
        )

        cls.flac = cls.tmp / "song.flac"
        cls._run(
            "-f", "lavfi", "-i", "sine=frequency=330:duration=1",
            "-c:a", "flac", "-metadata", "title=Flac Song", "-metadata", "artist=Flac Artist",
            str(cls.flac),
        )

        cls.wav = cls.tmp / "song.wav"
        cls._run(
            "-f", "lavfi", "-i", "sine=frequency=330:duration=1",
            "-c:a", "pcm_s16le", str(cls.wav),
        )

        cls.not_audio = cls.tmp / "fake.mp3"
        cls.not_audio.write_text("this is not audio", encoding="utf-8")

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)

    @classmethod
    def _run(cls, *args: str) -> None:
        result = subprocess.run(
            [cls.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *args],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(f"ffmpeg fixture failed: {result.stderr}")

    def test_probe_reads_mp3_tags_and_cover(self) -> None:
        info = probe_audio(self.tagged_mp3, self.tmp / "cover_probe_mp3")
        self.assertEqual(info.title, "Old Title")
        self.assertEqual(info.artist, "Old Artist")
        self.assertTrue(info.is_mp3)
        self.assertIsNotNone(info.cover)
        self.assertTrue(info.cover.is_file())
        self.assertAlmostEqual(info.duration, 2.0, delta=0.4)

    def test_mp3_keeps_bitrate_and_updates_arabic_tags_with_cover(self) -> None:
        info = probe_audio(self.tagged_mp3, self.tmp / "cover_src_mp3")
        out = self.tmp / "out_arabic.mp3"
        result = render_mp3(self.tagged_mp3, out, info, "أغنية جديدة", "فنان مصري")

        self.assertTrue(result.is_mp3)
        self.assertEqual(result.title, "أغنية جديدة")
        self.assertEqual(result.artist, "فنان مصري")
        # النسخ المباشر يحافظ على نفس معدل البِتريت (128k).
        self.assertAlmostEqual(result.bitrate_kbps, 128.0, delta=2.0)
        self.assertAlmostEqual(result.duration, 2.0, delta=0.4)

        final = probe_audio(out, self.tmp / "cover_final_mp3")
        self.assertEqual(final.title, "أغنية جديدة")
        self.assertEqual(final.artist, "فنان مصري")
        self.assertIsNotNone(final.cover, "صورة الغلاف لازم تفضل موجودة بعد التعديل")

    def test_m4a_with_cover_transcodes_to_mp3_and_keeps_cover(self) -> None:
        info = probe_audio(self.tagged_m4a, self.tmp / "cover_src_m4a")
        self.assertFalse(info.is_mp3)
        out = self.tmp / "out_m4a.mp3"
        result = render_mp3(self.tagged_m4a, out, info, "من M4A", "فنان")

        self.assertTrue(result.is_mp3)
        self.assertEqual(result.title, "من M4A")
        self.assertEqual(result.artist, "فنان")
        self.assertGreater(result.bitrate_kbps, 140.0)
        self.assertLessEqual(result.bitrate_kbps, 170.0)
        final = probe_audio(out, self.tmp / "cover_final_m4a")
        self.assertIsNotNone(final.cover)

    def test_voice_note_becomes_mp3_audio(self) -> None:
        info = probe_audio(self.voice_ogg)
        self.assertFalse(info.is_mp3)
        out = self.tmp / "voice.mp3"
        result = render_mp3(self.voice_ogg, out, info, "رسالة صوتية", "")

        self.assertTrue(result.is_mp3)
        self.assertEqual(result.title, "رسالة صوتية")
        self.assertEqual(result.artist, "")
        self.assertEqual(result.channels, 1)
        self.assertEqual(result.sample_rate, 48000)
        self.assertGreaterEqual(result.bitrate_kbps, 40.0)
        self.assertLessEqual(result.bitrate_kbps, 70.0)

    def test_flac_and_wav_are_supported(self) -> None:
        for source in (self.flac, self.wav):
            info = probe_audio(source)
            out = self.tmp / f"{source.stem}_out.mp3"
            result = render_mp3(source, out, info, source.stem, "فنان")
            self.assertTrue(result.is_mp3)
            self.assertEqual(result.title, source.stem)
            self.assertEqual(result.artist, "فنان")
            self.assertGreater(out.stat().st_size, 1000)

    def test_removing_artist_clears_the_tag(self) -> None:
        info = probe_audio(self.tagged_mp3, self.tmp / "cover_src_clear")
        out = self.tmp / "no_artist.mp3"
        result = render_mp3(self.tagged_mp3, out, info, "بدون فنان", "")
        self.assertEqual(result.artist, "")
        final = probe_audio(out)
        self.assertEqual(final.artist, "")
        self.assertEqual(final.title, "بدون فنان")

    def test_editing_output_again_works(self) -> None:
        info = probe_audio(self.tagged_mp3, self.tmp / "cover_src_again")
        first = self.tmp / "again_1.mp3"
        render_mp3(self.tagged_mp3, first, info, "الاسم الأول", "الفنان الأول")
        first_info = probe_audio(first, self.tmp / "cover_again")
        second = self.tmp / "again_2.mp3"
        result = render_mp3(first, second, first_info, "الاسم التاني", "الفنان التاني")
        self.assertEqual(result.title, "الاسم التاني")
        self.assertEqual(result.artist, "الفنان التاني")

    def test_album_set_clear_cover_replace_and_remove(self) -> None:
        info = probe_audio(self.tagged_mp3, self.tmp / "cover_album_src")
        out1 = self.tmp / "album_set.mp3"
        result = render_mp3(
            self.tagged_mp3, out1, info, "اسم الألبوم", "الفنان", album="ألبوم جديد"
        )
        self.assertEqual(result.album, "ألبوم جديد")

        first = probe_audio(out1, self.tmp / "cover_album_1")
        self.assertEqual(first.album, "ألبوم جديد")
        self.assertIsNotNone(first.cover)

        # تغيير الغلاف لصورة JPG جديدة مع مسح الألبوم.
        first.cover = self.cover_jpg
        out2 = self.tmp / "album_clear_cover_jpg.mp3"
        result2 = render_mp3(out1, out2, first, "اسم الألبوم", "الفنان", album="")
        self.assertEqual(result2.album, "")
        second = probe_audio(out2, self.tmp / "cover_album_2")
        self.assertEqual(second.album, "")
        self.assertIsNotNone(second.cover)
        self.assertEqual(second.cover.read_bytes()[:3], b"\xff\xd8\xff")

        # حذف الغلاف.
        second.cover = None
        out3 = self.tmp / "cover_removed.mp3"
        result3 = render_mp3(out2, out3, second, "اسم الألبوم", "الفنان", album="")
        self.assertEqual(result3.album, "")
        third = probe_audio(out3, self.tmp / "cover_album_3")
        self.assertIsNone(third.cover)
        self.assertEqual(third.title, "اسم الألبوم")
        self.assertEqual(third.artist, "الفنان")

    def test_album_normalization_and_clear_words(self) -> None:
        self.assertEqual(normalize_album_value("ألبومي"), "ألبومي")
        self.assertEqual(normalize_album_value(" - "), "")
        self.assertEqual(normalize_album_value("مسح"), "")
        self.assertEqual(normalize_album_value("Clear"), "")

    def test_invalid_file_raises_clear_error(self) -> None:
        with self.assertRaises(AudioEditError):
            probe_audio(self.not_audio)

    def test_long_or_empty_metadata_rejected(self) -> None:
        info = probe_audio(self.tagged_mp3, self.tmp / "cover_src_long")
        with self.assertRaises(AudioEditError):
            render_mp3(self.tagged_mp3, self.tmp / "x.mp3", info, "ا" * (MAX_TITLE_LEN + 1), "")
        with self.assertRaises(AudioEditError):
            render_mp3(self.tagged_mp3, self.tmp / "x.mp3", info, "اسم", "ف" * (MAX_ARTIST_LEN + 1))
        with self.assertRaises(AudioEditError):
            render_mp3(self.tagged_mp3, self.tmp / "x.mp3", info, "   ", "")

    def test_parse_both_input(self) -> None:
        self.assertEqual(parse_both_input("اسم الأغنية | اسم الفنان"), ("اسم الأغنية", "اسم الفنان"))
        self.assertEqual(parse_both_input("اسم الأغنية | -"), ("اسم الأغنية", ""))
        self.assertEqual(parse_both_input("اسم الأغنية | مسح"), ("اسم الأغنية", ""))
        with self.assertRaises(AudioEditError):
            parse_both_input("من غير علامة")
        with self.assertRaises(AudioEditError):
            parse_both_input(" | فنان")
        with self.assertRaises(AudioEditError):
            parse_both_input("اسم | " + "ف" * (MAX_ARTIST_LEN + 1))

    def test_clean_tag_text_removes_control_and_bidi_chars(self) -> None:
        dirty = "  اسم\u202e  المقطع\nالجديد\u0000  "
        self.assertEqual(clean_tag_text(dirty, 50, "اسم"), "اسم المقطع الجديد")
        with self.assertRaises(AudioEditError):
            clean_tag_text("ا" * 10, 5, "اسم", strict=True)

    def test_artist_normalization_and_clear_words(self) -> None:
        self.assertEqual(normalize_artist_value(" - "), "")
        self.assertEqual(normalize_artist_value("مسح"), "")
        self.assertEqual(normalize_artist_value("  فنان  "), "فنان")
        self.assertEqual(normalize_artist_value("Clear"), "")
        self.assertEqual(normalize_artist_value(""), "")

    def test_helpers(self) -> None:
        self.assertEqual(humanize_filename("my_song_name.mp3"), "my song name")
        self.assertEqual(humanize_filename(None), "مقطع صوتي")
        self.assertEqual(build_filename("My Song: Test?", "Artist / Name"), "My Song Test - Artist Name.mp3")
        self.assertEqual(build_filename("عنوان", ""), "عنوان.mp3")
        self.assertEqual(build_filename("...", "***"), "audio.mp3")
        self.assertEqual(format_duration(65), "1:05")
        self.assertEqual(format_duration(3661), "1:01:01")
        self.assertEqual(format_size(1024 * 1024), "1.0 ميجابايت")
        self.assertEqual(format_size(2 * 1024 * 1024 * 1024), "2.0 جيجابايت")
        self.assertEqual(format_size(512), "512 بايت")
        self.assertEqual(
            guess_title_artist_from_filename("Song Name - Artist Name.mp3"),
            ("Song Name", "Artist Name"),
        )
        self.assertIsNone(guess_title_artist_from_filename("single_name.mp3"))

    def test_choose_bitrate(self) -> None:
        from audio_editor import AudioInfo

        def make_info(bitrate: float | None, channels: int | None) -> AudioInfo:
            return AudioInfo(1.0, bitrate, channels, 44100, "X", False, "", "")

        self.assertEqual(choose_bitrate_kbps(make_info(32, 1)), 40)
        self.assertEqual(choose_bitrate_kbps(make_info(48, 1)), 56)
        self.assertEqual(choose_bitrate_kbps(make_info(128, 2)), 160)
        self.assertEqual(choose_bitrate_kbps(make_info(256, 2)), 320)
        self.assertEqual(choose_bitrate_kbps(make_info(1200, 2)), 320)
        self.assertEqual(choose_bitrate_kbps(make_info(None, None)), 160)


if __name__ == "__main__":
    unittest.main(verbosity=2)
