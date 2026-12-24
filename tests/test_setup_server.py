"""اختبارات وحدة لسيرفر الإعداد المحلي وإدارة .env والمنافذ."""

from __future__ import annotations

import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import setup_server


class SetupServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="setup-server-tests-"))
        self.env_file = self.tmp / ".env"

    def tearDown(self) -> None:
        for item in self.tmp.glob("*"):
            item.unlink(missing_ok=True)
        self.tmp.rmdir()

    def test_validate_owner_id_supports_multiple_ids(self) -> None:
        self.assertEqual(
            setup_server.validate_owner_id("123456789, 987654321; 123456789"),
            "123456789, 987654321",
        )
        self.assertEqual(setup_server.validate_owner_id("123456789"), "123456789")
        with self.assertRaises(setup_server.SetupError):
            setup_server.validate_owner_id("abc, 123456789")
        with self.assertRaises(setup_server.SetupError):
            setup_server.validate_owner_id("   ")

    def test_write_env_file_preserves_custom_vars_and_cloud_mode(self) -> None:
        self.env_file.write_text(
            "FFMPEG_BIN=/custom/ffmpeg\nTELEGRAM_BOT_API_BIN=/custom/tba\n",
            encoding="utf-8",
        )
        setup_server.write_env_file(
            token="123456:AAFakeTokenForTesting_1234567890",
            owner_id="123456789, 987654321",
            max_download_mb=0,
            max_upload_mb=0,
            job_ttl_minutes=60,
            api_id="1234567",
            api_hash="0123456789abcdef0123456789abcdef",
            api_port=8095,
            use_local_api=True,
            path=self.env_file,
        )
        values = setup_server.read_env_file(self.env_file)
        self.assertEqual(values["FFMPEG_BIN"], "/custom/ffmpeg")
        self.assertEqual(values["TELEGRAM_BOT_API_BIN"], "/custom/tba")
        self.assertEqual(values["BOT_API_PORT"], "8095")
        self.assertEqual(values["TELEGRAM_API_BASE"], "http://127.0.0.1:8095/bot")

        # التبديل لوضع السحابة مع الحفاظ على المتغيرات المخصصة.
        setup_server.write_env_file(
            token="123456:AAFakeTokenForTesting_1234567890",
            owner_id="123456789",
            max_download_mb=0,
            max_upload_mb=0,
            job_ttl_minutes=45,
            use_local_api=False,
            path=self.env_file,
        )
        cloud_values = setup_server.read_env_file(self.env_file)
        self.assertEqual(cloud_values["FFMPEG_BIN"], "/custom/ffmpeg")
        self.assertNotIn("TELEGRAM_API_BASE", cloud_values)
        self.assertNotIn("TELEGRAM_API_FILE_BASE", cloud_values)
        self.assertEqual(cloud_values["JOB_TTL_MINUTES"], "45")

    def test_local_api_port_reads_from_env_file_and_base_url(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("BOT_API_PORT", None)
            self.env_file.write_text("BOT_API_PORT=8091\n", encoding="utf-8")
            self.assertEqual(setup_server.local_api_port(self.env_file), 8091)

            self.env_file.write_text(
                "TELEGRAM_API_BASE=http://127.0.0.1:8092/bot\n", encoding="utf-8"
            )
            self.assertEqual(setup_server.local_api_port(self.env_file), 8092)

    def test_pick_available_local_api_port_skips_busy_port(self) -> None:
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        busy_port = blocker.getsockname()[1]
        try:
            picked = setup_server.pick_available_local_api_port(busy_port)
            self.assertNotEqual(picked, busy_port)
            self.assertGreaterEqual(picked, 1024)
            self.assertLessEqual(picked, 65535)
        finally:
            blocker.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
