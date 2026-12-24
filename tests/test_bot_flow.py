"""اختبار تكاملي كامل للبوت مع سيرفر تيليجرام وهمي (من غير إنترنت أو توكن حقيقي)."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote, urlparse

from telegram import Update

from audio_editor import find_ffmpeg, probe_audio
from bot import (
    BTN_AGAIN,
    BTN_ALBUM,
    BTN_ARTIST,
    BTN_BOTH,
    BTN_CANCEL,
    BTN_COVER,
    BTN_DONE,
    BTN_HELP,
    BTN_REMOVE_COVER,
    BTN_STATUS,
    BTN_TITLE,
    Config,
    ConfigError,
    build_application,
    parse_owner_ids,
)

TOKEN = "123456789:AAFakeTokenForLocalTests_abcdefghijklmnop"
BOT_ID = 999000111
USER_ID = 555000111
BOT_USER = {
    "id": BOT_ID,
    "is_bot": True,
    "first_name": "Audio Tags Test Bot",
    "username": "audio_tags_test_bot",
    "can_join_groups": True,
    "can_read_all_group_messages": False,
    "supports_inline_queries": False,
}


class FakeTelegramAPI:
    """تنفيذ مصغّر لـ Bot API بيكفي لاختبار مسار البوت كامل."""

    def __init__(self, token: str, tmp_dir: Path):
        self.token = token
        self.tmp_dir = tmp_dir
        self.lock = threading.RLock()
        self.calls: list[dict[str, Any]] = []
        self.sent_messages: list[dict[str, Any]] = []
        self.audio_messages: list[dict[str, Any]] = []
        self.edits: list[dict[str, Any]] = []
        self.deleted_messages: list[int] = []
        self.answered_callbacks: list[str | None] = []
        self.message_objects: dict[int, dict[str, Any]] = {}
        self.files: dict[str, dict[str, Any]] = {}
        self._next_message_id = 1000
        self._downloads = 0

    # ---- إدارة الملفات الوهمية ----

    def register_file(
        self,
        file_id: str,
        file_name: str,
        source_path: Path,
        *,
        reported_size: int | None = None,
    ) -> None:
        relative_path = f"media/{file_id}/{file_name}"
        self.files[file_id] = {
            "file_path": relative_path,
            "local_path": Path(source_path),
            "file_name": file_name,
            "size": reported_size
            if reported_size is not None
            else Path(source_path).stat().st_size,
        }

    def resolve_download(self, relative_path: str) -> Path | None:
        for info in self.files.values():
            if info["file_path"] == relative_path:
                return info["local_path"]
        return None

    # ---- Helpers ----

    @staticmethod
    def parse_multipart(content_type: str, body: bytes) -> dict[str, Any]:
        header = (
            f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8")
        )
        message = BytesParser(policy=policy.default).parsebytes(header + body)
        fields: dict[str, str] = {}
        files: dict[str, dict[str, Any]] = {}
        for part in message.iter_parts():
            name = part.get_param("name", header="content-disposition")
            if not name:
                continue
            filename = part.get_filename()
            data = part.get_payload(decode=True) or b""
            if filename is not None:
                files[name] = {"filename": filename, "data": data}
            else:
                fields[name] = data.decode("utf-8", "replace")
        return {"fields": fields, "files": files}

    @staticmethod
    def parse_markup(value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, str):
            try:
                return json.loads(value)
            except json.JSONDecodeError:
                return None
        return value

    def _new_message(self, chat_id: int, **extra: Any) -> dict[str, Any]:
        with self.lock:
            message_id = self._next_message_id
            self._next_message_id += 1
            message: dict[str, Any] = {
                "message_id": message_id,
                "date": int(time.time()),
                "chat": {"id": int(chat_id), "type": "private"},
                "from": BOT_USER,
            }
            message.update(extra)
            self.message_objects[message_id] = message
            return message

    # ---- معالجة نداءات Bot API ----

    def handle(self, method: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        with self.lock:
            self.calls.append({"method": method, "payload": payload})
        handler = getattr(self, f"do_{method}", None)
        if handler is None:
            return 404, {
                "ok": False,
                "error_code": 404,
                "description": f"Not Found: unknown method {method}",
            }
        try:
            result = handler(payload)
        except FakeTelegramError as exc:
            return exc.code, {"ok": False, "error_code": exc.code, "description": str(exc)}
        return 200, {"ok": True, "result": result}

    def do_getMe(self, payload: dict[str, Any]) -> dict[str, Any]:
        return BOT_USER

    def do_getFile(self, payload: dict[str, Any]) -> dict[str, Any]:
        file_id = str(payload.get("file_id"))
        info = self.files.get(file_id)
        if info is None:
            raise FakeTelegramError(400, "Bad Request: invalid file_id")
        with self.lock:
            self._downloads += 1
        return {
            "file_id": file_id,
            "file_unique_id": f"uniq_{file_id}",
            "file_size": info["size"],
            "file_path": info["file_path"],
        }

    def do_sendMessage(self, payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = int(payload["chat_id"])
        text = str(payload.get("text", ""))
        markup = self.parse_markup(payload.get("reply_markup"))
        message = self._new_message(chat_id, text=text)
        # تيليجرام الحقيقي بيرجّع الـ inline keyboard بس في كائن الرسالة،
        # مش الـ ReplyKeyboardMarkup (اللي بيظهر تحت حقل الكتابة).
        if isinstance(markup, dict) and "inline_keyboard" in markup:
            message["reply_markup"] = markup
        record = {
            "message_id": message["message_id"],
            "chat_id": chat_id,
            "text": text,
            "reply_markup": markup,
            "raw": message,
        }
        with self.lock:
            self.sent_messages.append(record)
        return message

    def do_editMessageText(self, payload: dict[str, Any]) -> dict[str, Any]:
        chat_id = int(payload["chat_id"])
        message_id = int(payload["message_id"])
        text = str(payload.get("text", ""))
        markup = self.parse_markup(payload.get("reply_markup"))
        message = self.message_objects.get(message_id)
        if message is None:
            message = self._new_message(chat_id, text=text)
        message["text"] = text
        message.pop("reply_markup", None)
        if isinstance(markup, dict) and "inline_keyboard" in markup:
            message["reply_markup"] = markup
        with self.lock:
            self.edits.append(
                {
                    "message_id": message_id,
                    "chat_id": chat_id,
                    "text": text,
                    "reply_markup": markup,
                }
            )
        return message

    def do_deleteMessage(self, payload: dict[str, Any]) -> bool:
        with self.lock:
            self.deleted_messages.append(int(payload["message_id"]))
        return True

    def do_sendChatAction(self, payload: dict[str, Any]) -> bool:
        return True

    def do_answerCallbackQuery(self, payload: dict[str, Any]) -> bool:
        with self.lock:
            self.answered_callbacks.append(payload.get("text"))
        return True

    def do_sendAudio(self, payload: dict[str, Any]) -> dict[str, Any]:
        fields = payload.get("fields", {})
        files = payload.get("files", {})
        audio_file = files.get("audio")
        if audio_file is None:
            raise FakeTelegramError(400, "Bad Request: audio is missing")
        chat_id = int(fields["chat_id"])
        markup = self.parse_markup(fields.get("reply_markup"))
        filename = audio_file["filename"]
        audio_object: dict[str, Any] = {
            "file_id": f"result_{len(self.audio_messages) + 1}",
            "file_unique_id": f"uniq_result_{len(self.audio_messages) + 1}",
            "duration": int(fields.get("duration", 1)),
            "file_name": filename,
            "mime_type": "audio/mpeg",
            "file_size": len(audio_file["data"]),
        }
        if fields.get("title"):
            audio_object["title"] = fields["title"]
        if fields.get("performer"):
            audio_object["performer"] = fields["performer"]

        extra: dict[str, Any] = {"audio": audio_object}
        if fields.get("caption"):
            extra["caption"] = fields["caption"]
        if isinstance(markup, dict) and "inline_keyboard" in markup:
            extra["reply_markup"] = markup
        message = self._new_message(chat_id, **extra)
        record = {
            "fields": fields,
            "upload_filename": filename,
            "audio_bytes": audio_file["data"],
            "reply_markup": markup,
            "raw": message,
        }
        with self.lock:
            self.audio_messages.append(record)
        return message


class FakeTelegramError(Exception):
    def __init__(self, code: int, description: str):
        super().__init__(description)
        self.code = code


class FakeHandler(BaseHTTPRequestHandler):
    server_version = "FakeTelegram/1.0"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _send_json(self, status: int, data: dict[str, Any]) -> None:
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802
        api: FakeTelegramAPI = self.server.api  # type: ignore[attr-defined]
        length = int(self.headers.get("Content-Length") or 0)
        raw_body = self.rfile.read(length) if length else b""
        method = urlparse(self.path).path.rsplit("/", 1)[-1]
        content_type = self.headers.get("Content-Type", "")
        if content_type.startswith("multipart/form-data"):
            payload = api.parse_multipart(content_type, raw_body)
        elif content_type.startswith("application/x-www-form-urlencoded"):
            # python-telegram-bot بيبعت الطلبات العادية form-urlencoded.
            payload = dict(
                parse_qsl(raw_body.decode("utf-8", "replace"), keep_blank_values=True)
            )
        else:
            try:
                payload = json.loads(raw_body.decode("utf-8") or "{}")
            except (json.JSONDecodeError, UnicodeDecodeError):
                payload = {}
        status, response = api.handle(method, payload)
        self._send_json(status, response)

    def do_GET(self) -> None:  # noqa: N802
        api: FakeTelegramAPI = self.server.api  # type: ignore[attr-defined]
        path = unquote(urlparse(self.path).path)
        prefix = f"/file/bot{api.token}/"
        if not path.startswith(prefix):
            self.send_error(404)
            return
        local_path = api.resolve_download(path[len(prefix) :])
        if local_path is None:
            self.send_error(404)
            return
        data = local_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class FakeTelegramServer:
    def __init__(self, api: FakeTelegramAPI):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakeHandler)
        self.httpd.daemon_threads = True
        self.httpd.api = api  # type: ignore[attr-defined]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def root_url(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> "FakeTelegramServer":
        self.thread.start()
        return self

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


class BotFlowTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp(prefix="audio-tag-bot-flow-tests-"))
        cls.fixtures: dict[str, Path] = {}
        ffmpeg = find_ffmpeg()

        def run(*args: str) -> None:
            result = subprocess.run(
                [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *args],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if result.returncode != 0:
                raise RuntimeError(result.stderr)

        cover = cls.tmp / "cover.png"
        run("-f", "lavfi", "-i", "color=c=green:s=200x200:d=1", "-frames:v", "1", str(cover))
        cover_new = cls.tmp / "cover_new.jpg"
        run("-f", "lavfi", "-i", "color=c=blue:s=200x200:d=1", "-frames:v", "1", str(cover_new))

        plain_mp3 = cls.tmp / "plain.mp3"
        run(
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-c:a", "libmp3lame", "-b:a", "128k",
            "-metadata", "title=Old Title", "-metadata", "artist=Old Artist",
            str(plain_mp3),
        )
        tagged_mp3 = cls.tmp / "tagged.mp3"
        run(
            "-i", str(plain_mp3), "-i", str(cover),
            "-map", "0:a", "-map", "1:v", "-c", "copy",
            "-disposition:v:0", "attached_pic", str(tagged_mp3),
        )
        plain_m4a = cls.tmp / "plain.m4a"
        run(
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-c:a", "aac", "-b:a", "128k",
            "-metadata", "title=Old M4A", "-metadata", "artist=Old Artist",
            str(plain_m4a),
        )
        voice = cls.tmp / "voice.ogg"
        run(
            "-f", "lavfi", "-i", "sine=frequency=300:duration=2",
            "-c:a", "libopus", "-b:a", "32k", "-ac", "1", str(voice),
        )
        cls.fixtures = {
            "mp3": tagged_mp3,
            "m4a": plain_m4a,
            "voice": voice,
            "cover_jpg": cover_new,
        }

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)

    async def asyncSetUp(self) -> None:
        self.test_dir = Path(tempfile.mkdtemp(prefix="flow-run-"))
        self.api = FakeTelegramAPI(TOKEN, self.test_dir)
        self.api.register_file("audio_mp3", "tagged.mp3", self.fixtures["mp3"])
        self.api.register_file("audio_m4a", "plain.m4a", self.fixtures["m4a"])
        self.api.register_file("voice_ogg", "voice.ogg", self.fixtures["voice"])
        self.api.register_file("cover_new", "cover_new.jpg", self.fixtures["cover_jpg"])
        self.server = FakeTelegramServer(self.api).start()
        self.config = Config(
            token=TOKEN,
            max_download_mb=20,
            max_upload_mb=50,
            job_ttl_minutes=5,
            api_base=self.server.root_url,
            api_file_base=self.server.root_url,
        )
        self.app = build_application(self.config)
        await self.app.initialize()
        await self.app.post_init(self.app)
        self.service = self.app.bot_data["service"]
        self.update_id = 0
        self.incoming_message_id = 10

    async def asyncTearDown(self) -> None:
        await self.app.shutdown()
        await self.app.post_shutdown(self.app)
        self.server.stop()
        shutil.rmtree(self.test_dir, ignore_errors=True)

    # ---- Helpers لبناء تحديثات تيليجرام ----

    @staticmethod
    def _user() -> dict[str, Any]:
        return {
            "id": USER_ID,
            "is_bot": False,
            "first_name": "Tester",
            "language_code": "ar",
        }

    @staticmethod
    def _chat() -> dict[str, Any]:
        return {"id": USER_ID, "type": "private"}

    def _next_update_id(self) -> int:
        self.update_id += 1
        return self.update_id

    def _next_incoming_message_id(self) -> int:
        self.incoming_message_id += 1
        return self.incoming_message_id

    async def _process(self, update_dict: dict[str, Any]) -> None:
        update = Update.de_json(update_dict, self.app.bot)
        await self.app.process_update(update)

    async def send_text(self, text: str) -> None:
        message: dict[str, Any] = {
            "message_id": self._next_incoming_message_id(),
            "date": int(time.time()),
            "chat": self._chat(),
            "from": self._user(),
            "text": text,
        }
        if text.startswith("/"):
            command_length = len(text.split()[0])
            message["entities"] = [
                {"type": "bot_command", "offset": 0, "length": command_length}
            ]
        await self._process({"update_id": self._next_update_id(), "message": message})

    async def send_audio(
        self,
        file_id: str = "audio_mp3",
        *,
        caption: str | None = None,
        file_name: str | None = None,
    ) -> None:
        info = self.api.files[file_id]
        audio: dict[str, Any] = {
            "file_id": file_id,
            "file_unique_id": f"uniq_{file_id}",
            "duration": 2,
            "file_name": file_name or info["file_name"],
            "mime_type": "audio/mpeg",
            "file_size": info["size"],
        }
        message: dict[str, Any] = {
            "message_id": self._next_incoming_message_id(),
            "date": int(time.time()),
            "chat": self._chat(),
            "from": self._user(),
            "audio": audio,
        }
        if caption is not None:
            message["caption"] = caption
        await self._process({"update_id": self._next_update_id(), "message": message})

    async def send_voice(self, file_id: str = "voice_ogg") -> None:
        info = self.api.files[file_id]
        message = {
            "message_id": self._next_incoming_message_id(),
            "date": int(time.time()),
            "chat": self._chat(),
            "from": self._user(),
            "voice": {
                "file_id": file_id,
                "file_unique_id": f"uniq_{file_id}",
                "duration": 2,
                "mime_type": "audio/ogg",
                "file_size": info["size"],
            },
        }
        await self._process({"update_id": self._next_update_id(), "message": message})

    async def send_photo(self, file_id: str = "cover_new") -> None:
        info = self.api.files[file_id]
        message = {
            "message_id": self._next_incoming_message_id(),
            "date": int(time.time()),
            "chat": self._chat(),
            "from": self._user(),
            "photo": [
                {
                    "file_id": file_id,
                    "file_unique_id": f"uniq_{file_id}",
                    "width": 200,
                    "height": 200,
                    "file_size": info["size"],
                }
            ],
        }
        await self._process({"update_id": self._next_update_id(), "message": message})

    async def send_document(self, file_name: str, mime_type: str, file_id: str = "doc1") -> None:
        message = {
            "message_id": self._next_incoming_message_id(),
            "date": int(time.time()),
            "chat": self._chat(),
            "from": self._user(),
            "document": {
                "file_id": file_id,
                "file_unique_id": f"uniq_{file_id}",
                "file_name": file_name,
                "mime_type": mime_type,
                "file_size": 123,
            },
        }
        await self._process({"update_id": self._next_update_id(), "message": message})

    async def click(self, callback_data: str, message_record: dict[str, Any]) -> None:
        await self._process(
            {
                "update_id": self._next_update_id(),
                "callback_query": {
                    "id": f"cb_{self.update_id}",
                    "from": self._user(),
                    "chat_instance": "test-chat-instance",
                    "data": callback_data,
                    "message": message_record["raw"],
                },
            }
        )

    # ---- Helpers للتحقق ----

    @staticmethod
    def _buttons(markup: Any) -> list[tuple[str, str]]:
        if not markup:
            return []
        return [
            (button["text"], button.get("callback_data", ""))
            for row in markup.get("inline_keyboard", [])
            for button in row
        ]

    def _latest_preview(self) -> dict[str, Any]:
        for record in reversed(self.api.sent_messages):
            if any(
                data.startswith("edit:")
                for _, data in self._buttons(record["reply_markup"])
            ):
                return record
        self.fail("مفيش رسالة معاينة بأزرار تعديل اتبعتت.")

    def _job_id_from_preview(self, preview: dict[str, Any]) -> str:
        for _, data in self._buttons(preview["reply_markup"]):
            parts = data.split(":")
            if len(parts) == 3 and parts[0] == "edit":
                return parts[2]
        self.fail("مش لاقي job_id في أزرار المعاينة.")

    def _assert_audio_output(
        self,
        record: dict[str, Any],
        *,
        title: str,
        artist: str,
        filename: str | None = None,
        check_cover: bool = False,
    ) -> Any:
        fields = record["fields"]
        self.assertEqual(fields.get("title"), title)
        if artist:
            self.assertEqual(fields.get("performer"), artist)
        else:
            self.assertFalse(fields.get("performer"))
        if filename is not None:
            self.assertEqual(record["upload_filename"], filename)
        self.assertIn("تم تعديل الملف الصوتي", fields.get("caption", ""))
        self.assertTrue(self._buttons(record["reply_markup"]))

        out_path = self.test_dir / f"received_{len(self.api.audio_messages)}_{self._next_update_id()}.mp3"
        out_path.write_bytes(record["audio_bytes"])
        info = probe_audio(out_path, self.test_dir / f"received_cover_{out_path.stem}" if check_cover else None)
        self.assertTrue(info.is_mp3)
        self.assertEqual(info.title, title)
        self.assertEqual(info.artist, artist)
        if check_cover:
            self.assertIsNotNone(info.cover)
        return info

    # ---- الاختبارات ----

    async def test_start_is_free_and_has_no_subscription_checks(self) -> None:
        await self.send_text("/start")
        self.assertEqual(len(self.api.sent_messages), 1)
        text = self.api.sent_messages[0]["text"]
        self.assertIn("من غير أي اشتراك في قنوات أو جروبات", text)
        self.assertIn("من غير حدود استخدام", text)
        # getMe بيحصل تلقائياً وقت تهيئة المكتبة؛ المهم مفيش أي فحص عضوية أو اشتراك.
        methods = {call["method"] for call in self.api.calls}
        self.assertLessEqual(methods, {"getMe", "sendMessage"})
        self.assertNotIn("getChatMember", methods)
        self.assertNotIn("getChatAdministrators", methods)

        await self.send_text("/help")
        self.assertIn("طريقة الاستخدام", self.api.sent_messages[-1]["text"])
        await self.send_text("/cancel")
        self.assertIn("مفيش تعديل شغال", self.api.sent_messages[-1]["text"])
        await self.send_text("/unknown")
        self.assertIn("مش موجود", self.api.sent_messages[-1]["text"])

    async def test_send_audio_type_new_title_then_edit_again(self) -> None:
        await self.send_audio("audio_mp3")
        preview = self._latest_preview()
        self.assertIn("Old Title", preview["text"])
        self.assertIn("Old Artist", preview["text"])
        actions = {data.split(":")[1] for _, data in self._buttons(preview["reply_markup"])}
        self.assertEqual(
            actions, {"title", "artist", "both", "album", "cover", "removecover"}
        )
        job_id = self._job_id_from_preview(preview)

        # كتابة الاسم الجديد مباشرة بعد إرسال الملف.
        await self.send_text("اسم أغنية جديد")
        self.assertEqual(len(self.api.audio_messages), 1)
        audio = self.api.audio_messages[0]
        self._assert_audio_output(
            audio,
            title="اسم أغنية جديد",
            artist="Old Artist",
            filename="اسم أغنية جديد - Old Artist.mp3",
            check_cover=True,
        )
        # الستاتس اتحذفت بعد النجاح.
        self.assertTrue(self.api.deleted_messages)

        # بعد التعديل مفيش حالة مستنية نص.
        sent_count = len(self.api.sent_messages)
        await self.send_text("رسالة عادية")
        self.assertEqual(len(self.api.sent_messages), sent_count)
        self.assertEqual(len(self.api.audio_messages), 1)

        # زر "تعديل تاني" على نفس الملف.
        again_data = self._buttons(audio["reply_markup"])[0][1]
        self.assertEqual(again_data, f"again:{job_id}")
        await self.click(again_data, audio)
        self.assertIn("يلا نعدّل تاني", self.api.answered_callbacks[-1] or "")
        again_preview = self._latest_preview()
        self.assertIn("اسم أغنية جديد", again_preview["text"])
        self.assertIn("Old Artist", again_preview["text"])

        # في وضع الاسم العادي: "الاسم | الفنان" بيتفهم كالاتنين.
        await self.send_text("اسم تاني | فنان تاني")
        self.assertEqual(len(self.api.audio_messages), 2)
        self._assert_audio_output(
            self.api.audio_messages[1],
            title="اسم تاني",
            artist="فنان تاني",
            filename="اسم تاني - فنان تاني.mp3",
            check_cover=True,
        )

    async def test_buttons_artist_clear_and_both_with_validation(self) -> None:
        await self.send_audio("audio_mp3")
        preview = self._latest_preview()
        job_id = self._job_id_from_preview(preview)

        # زر تغيير الفنان.
        await self.click(f"edit:artist:{job_id}", preview)
        self.assertIn("اسم الفنان الجديد", self.api.edits[-1]["text"])
        self.assertIsNone(self.api.edits[-1]["reply_markup"])

        # إدخال غلط (نص فيه محارف تحكم بس) لازم يرفض والحالة تفضل مستنية.
        await self.send_text("-")
        self.assertEqual(len(self.api.audio_messages), 1)
        self._assert_audio_output(
            self.api.audio_messages[0],
            title="Old Title",
            artist="",
            filename="Old Title.mp3",
            check_cover=True,
        )

        # M4A + زر الاتنين.
        await self.send_audio("audio_m4a")
        preview_m4a = self._latest_preview()
        job_m4a = self._job_id_from_preview(preview_m4a)
        await self.click(f"edit:both:{job_m4a}", preview_m4a)
        self.assertIn("الاسم الجديد | اسم الفنان", self.api.edits[-1]["text"])

        # من غير علامة | → رسالة توضيح، ومفيش إرسال.
        await self.send_text("من غير علامة")
        self.assertIn("علامة |", self.api.sent_messages[-1]["text"])
        self.assertEqual(len(self.api.audio_messages), 1)

        # إدخال صحيح → تحويل M4A إلى MP3 مع البيانات الجديدة.
        await self.send_text("عنوان M4A | فنان M4A")
        self.assertEqual(len(self.api.audio_messages), 2)
        info = self._assert_audio_output(
            self.api.audio_messages[1],
            title="عنوان M4A",
            artist="فنان M4A",
            filename="عنوان M4A - فنان M4A.mp3",
        )
        self.assertGreater(info.bitrate_kbps, 140.0)

    async def test_caption_quick_edit_skips_preview(self) -> None:
        await self.send_audio("audio_mp3", caption="من الكابشن | فنان الكابشن")
        previews = [
            r
            for r in self.api.sent_messages
            if any(data.startswith("edit:") for _, data in self._buttons(r["reply_markup"]))
        ]
        self.assertEqual(previews, [], "مع الكابشن الصحيح مفيش داعي لرسالة معاينة")
        self.assertEqual(len(self.api.audio_messages), 1)
        self._assert_audio_output(
            self.api.audio_messages[0],
            title="من الكابشن",
            artist="فنان الكابشن",
            filename="من الكابشن - فنان الكابشن.mp3",
            check_cover=True,
        )
        # بعد التعديل التلقائي مفيش حالة معلقة.
        sent_count = len(self.api.sent_messages)
        await self.send_text("كلام عادي")
        self.assertEqual(len(self.api.sent_messages), sent_count)

    async def test_invalid_caption_falls_back_to_preview(self) -> None:
        await self.send_audio("audio_mp3", caption=" | فنان من غير اسم")
        self.assertTrue(any("علامة" in m["text"] or "قبل" in m["text"] for m in self.api.sent_messages))
        preview = self._latest_preview()
        self.assertIn("Old Title", preview["text"])
        await self.send_text("اسم بعد التصحيح")
        self.assertEqual(len(self.api.audio_messages), 1)
        self._assert_audio_output(
            self.api.audio_messages[0],
            title="اسم بعد التصحيح",
            artist="Old Artist",
        )

    async def test_voice_note_becomes_mp3_with_metadata(self) -> None:
        await self.send_voice("voice_ogg")
        preview = self._latest_preview()
        self.assertIn("مقطع صوتي", preview["text"])
        self.assertIn("غير معروف", preview["text"])

        await self.send_text("فويس جديد")
        self.assertEqual(len(self.api.audio_messages), 1)
        info = self._assert_audio_output(
            self.api.audio_messages[0],
            title="فويس جديد",
            artist="",
            filename="فويس جديد.mp3",
        )
        self.assertEqual(info.channels, 1)

    async def test_unsupported_document_and_oversized_file(self) -> None:
        await self.send_document("notes.txt", "text/plain", "doc_txt")
        self.assertIn("مش ملف صوتي مدعوم", self.api.sent_messages[-1]["text"])
        self.assertEqual(len(self.api.audio_messages), 0)

        self.api.register_file(
            "big_mp3",
            "big.mp3",
            self.fixtures["mp3"],
            reported_size=25 * 1024 * 1024,
        )
        await self.send_audio("big_mp3")
        text = self.api.sent_messages[-1]["text"]
        self.assertIn("25.0 ميجابايت", text)
        self.assertIn("20 ميجا", text)
        get_file_calls = [
            c for c in self.api.calls if c["method"] == "getFile" and c["payload"].get("file_id") == "big_mp3"
        ]
        self.assertEqual(get_file_calls, [])

    async def test_cancel_and_expired_session(self) -> None:
        await self.send_audio("audio_mp3")
        await self.send_text("/cancel")
        self.assertIn("تم إلغاء التعديل الحالي", self.api.sent_messages[-1]["text"])
        sent_count = len(self.api.sent_messages)
        await self.send_text("اسم بعد الإلغاء")
        self.assertEqual(len(self.api.sent_messages), sent_count)
        self.assertEqual(len(self.api.audio_messages), 0)

        # صلاحية الجلسة بتنتهي أثناء انتظار النص.
        await self.send_audio("audio_mp3")
        preview = self._latest_preview()
        job_id = self._job_id_from_preview(preview)
        self.service.jobs[job_id].expires_at = 0

        await self.click(f"edit:title:{job_id}", preview)
        self.assertIn("انتهت صلاحيتها", self.api.edits[-1]["text"])

        await self.send_text("اسم بعد الانتهاء")
        self.assertIn("انتهت", self.api.sent_messages[-1]["text"])
        self.assertEqual(len(self.api.audio_messages), 0)

        # حتى لو الجلسة لسه في الذاكرة، انتهاء صلاحية الـ job بيتعامل معاه بأمان.
        await self.send_audio("audio_mp3")
        preview_third = self._latest_preview()
        job_third = self._job_id_from_preview(preview_third)
        self.service.jobs[job_third].expires_at = 0
        await self.send_text("اسم بعد انتهاء تالت")
        self.assertIn("انتهت", self.api.sent_messages[-1]["text"])
        self.assertEqual(len(self.api.audio_messages), 0)

    async def test_reply_keyboard_is_arabic_and_always_attached(self) -> None:
        await self.send_text("/start")
        markup = self.api.sent_messages[0]["reply_markup"]
        self.assertIsInstance(markup, dict)
        self.assertIn("keyboard", markup)
        self.assertNotIn("inline_keyboard", markup)
        self.assertTrue(markup["resize_keyboard"])
        self.assertTrue(markup["is_persistent"])
        labels = [button["text"] for row in markup["keyboard"] for button in row]
        self.assertEqual(
            labels,
            [
                BTN_TITLE,
                BTN_ARTIST,
                BTN_BOTH,
                BTN_ALBUM,
                BTN_COVER,
                BTN_REMOVE_COVER,
                BTN_AGAIN,
                BTN_STATUS,
                BTN_DONE,
                BTN_HELP,
                BTN_CANCEL,
            ],
        )
        for label in labels:
            self.assertRegex(label, r"[\u0600-\u06FF]", f"الزر مش عربي: {label}")
            self.assertNotRegex(label, r"[A-Za-z]", f"الزر فيه حروف إنجليزية: {label}")

        await self.send_text("/help")
        self.assertIn("keyboard", self.api.sent_messages[-1]["reply_markup"] or {})
        await self.send_text("/unknown")
        self.assertIn("keyboard", self.api.sent_messages[-1]["reply_markup"] or {})

    async def test_keyboard_buttons_edit_title_artist_album_cover_and_again(self) -> None:
        await self.send_audio("audio_mp3")
        preview = self._latest_preview()
        self.assertIn("Old Title", preview["text"])
        self.assertIn("Old Artist", preview["text"])

        # زر الفنان يحوّل الوضع من الاسم للفنان بدل ما يتحسب اسم جديد.
        await self.send_text(BTN_ARTIST)
        self.assertIn("اسم الفنان الجديد", self.api.sent_messages[-1]["text"])
        await self.send_text("فنان من الزرار")
        self._assert_audio_output(
            self.api.audio_messages[0],
            title="Old Title",
            artist="فنان من الزرار",
            filename="Old Title - فنان من الزرار.mp3",
            check_cover=True,
        )

        # تعديل الألبوم بنفس الملف من غير إعادة إرساله.
        await self.send_text(BTN_ALBUM)
        self.assertIn("اسم الألبوم الجديد", self.api.sent_messages[-1]["text"])
        await self.send_text("ألبوم من الزرار")
        info_album = self._assert_audio_output(
            self.api.audio_messages[1],
            title="Old Title",
            artist="فنان من الزرار",
            filename="Old Title - فنان من الزرار.mp3",
            check_cover=True,
        )
        self.assertEqual(info_album.album, "ألبوم من الزرار")

        # تغيير الغلاف بصورة جديدة.
        await self.send_text(BTN_COVER)
        self.assertIn("صورة الغلاف", self.api.sent_messages[-1]["text"])
        await self.send_photo("cover_new")
        info_cover = self._assert_audio_output(
            self.api.audio_messages[2],
            title="Old Title",
            artist="فنان من الزرار",
            filename="Old Title - فنان من الزرار.mp3",
            check_cover=True,
        )
        self.assertEqual(info_cover.album, "ألبوم من الزرار")
        self.assertEqual(info_cover.cover.read_bytes()[:3], b"\xff\xd8\xff")

        # حذف الغلاف من زر الكيبورد.
        await self.send_text(BTN_REMOVE_COVER)
        self._assert_audio_output(
            self.api.audio_messages[3],
            title="Old Title",
            artist="فنان من الزرار",
            filename="Old Title - فنان من الزرار.mp3",
        )
        out_path = self.test_dir / "after_remove_cover.mp3"
        out_path.write_bytes(self.api.audio_messages[3]["audio_bytes"])
        after_remove = probe_audio(out_path, self.test_dir / "after_remove_cover_dir")
        self.assertIsNone(after_remove.cover)
        self.assertEqual(after_remove.album, "ألبوم من الزرار")

        # زر "تعديل آخر ملف" يعرض المعاينة من غير إعادة إرسال الملف.
        await self.send_text(BTN_AGAIN)
        again_preview = self._latest_preview()
        self.assertIn("Old Title", again_preview["text"])
        self.assertIn("ألبوم من الزرار", again_preview["text"])

        # زر الإلغاء يلغي الانتظار.
        await self.send_text(BTN_ALBUM)
        await self.send_text(BTN_CANCEL)
        self.assertIn("تم إلغاء التعديل الحالي", self.api.sent_messages[-1]["text"])
        sent_count = len(self.api.sent_messages)
        await self.send_text("اسم بعد الإلغاء من الزرار")
        self.assertEqual(len(self.api.sent_messages), sent_count)

    async def test_inline_remove_cover_button_works(self) -> None:
        await self.send_audio("audio_mp3")
        preview = self._latest_preview()
        job_id = self._job_id_from_preview(preview)
        await self.click(f"edit:removecover:{job_id}", preview)
        self.assertEqual(len(self.api.audio_messages), 1)
        self._assert_audio_output(
            self.api.audio_messages[0],
            title="Old Title",
            artist="Old Artist",
        )
        out_path = self.test_dir / "inline_remove_cover.mp3"
        out_path.write_bytes(self.api.audio_messages[0]["audio_bytes"])
        info = probe_audio(out_path, self.test_dir / "inline_remove_cover_dir")
        self.assertIsNone(info.cover)
        # بعد حذف الغلاف، زر الحذف مش هيظهر في المعاينة الجديدة.
        await self.send_text(BTN_AGAIN)
        new_preview = self._latest_preview()
        actions = {data.split(":")[1] for _, data in self._buttons(new_preview["reply_markup"])}
        self.assertNotIn("removecover", actions)

    async def test_cover_rejected_when_not_requested(self) -> None:
        await self.send_photo("cover_new")
        self.assertIn("عشان تغيّر الغلاف", self.api.sent_messages[-1]["text"])
        self.assertEqual(len(self.api.audio_messages), 0)

    async def test_status_and_done_buttons_show_current_file_and_ready_state(self) -> None:
        await self.send_text(BTN_STATUS)
        self.assertIn("جاهز لاستقبال ملف جديد", self.api.sent_messages[-1]["text"])
        self.assertNotIn("الملف الحالي", self.api.sent_messages[-1]["text"])

        await self.send_audio("audio_mp3")
        preview = self._latest_preview()
        self.assertIn("الملف الحالي", preview["text"])
        self.assertIn("tagged.mp3", preview["text"])

        await self.send_text(BTN_STATUS)
        status_now = self.api.sent_messages[-1]["text"]
        self.assertIn("الملف الحالي", status_now)
        self.assertIn("tagged.mp3", status_now)
        self.assertIn("مستني منك اسم المقطع الجديد", status_now)

        await self.send_text("اسم بعد الحالة")
        result_caption = self.api.audio_messages[-1]["fields"]["caption"]
        self.assertIn("tagged.mp3", result_caption)
        self.assertIn("جاهز", result_caption)

        await self.send_text(BTN_STATUS)
        last_status = self.api.sent_messages[-1]["text"]
        self.assertIn("آخر ملف", last_status)
        self.assertIn("جاهز لاستقبال ملف جديد", last_status)
        self.assertIn("اسم بعد الحالة", last_status)

        job_id = self._job_id_from_preview(preview)
        work_dir = self.service.jobs[job_id].work_dir
        await self.send_text(BTN_DONE)
        done_reply = self.api.sent_messages[-1]["text"]
        self.assertIn("خلصنا الملف ده", done_reply)
        self.assertIn("جاهز لاستقبال ملف جديد", done_reply)
        self.assertNotIn(job_id, self.service.jobs)
        self.assertNotIn(USER_ID, self.service.last_jobs)
        self.assertFalse(work_dir.exists())

        # بعد الإنهاء، زر تعديل آخر ملف يقولك إن البوت جاهز لملف جديد.
        await self.send_text(BTN_AGAIN)
        self.assertIn("جاهز لاستقبال ملف جديد", self.api.sent_messages[-1]["text"])
        self.assertIn("ابعتلي ملف صوتي", self.api.sent_messages[-1]["text"])

        # استقبال ملف جديد بعد الإنهاء شغال عادي.
        await self.send_audio("audio_mp3")
        self.assertIn("tagged.mp3", self._latest_preview()["text"])

    async def test_owner_only_restriction(self) -> None:
        self.assertEqual(parse_owner_ids("123456789, 987654321"), (123456789, 987654321))
        self.assertEqual(parse_owner_ids(""), ())
        with self.assertRaises(ConfigError):
            parse_owner_ids("not-a-number")

        owned_app = build_application(
            Config(
                token=TOKEN,
                job_ttl_minutes=5,
                api_base=self.server.root_url,
                api_file_base=self.server.root_url,
                owner_ids=(USER_ID,),
            )
        )
        await owned_app.initialize()
        await owned_app.post_init(owned_app)
        try:
            other_user = self._user()
            other_user["id"] = 999888777
            denied_update = {
                "update_id": self._next_update_id(),
                "message": {
                    "message_id": self._next_incoming_message_id(),
                    "date": int(time.time()),
                    "chat": {"id": 999888777, "type": "private"},
                    "from": other_user,
                    "text": "/start",
                },
            }
            await owned_app.process_update(Update.de_json(denied_update, owned_app.bot))
            self.assertIn("خاص بصاحبه فقط", self.api.sent_messages[-1]["text"])

            sent_before = len(self.api.sent_messages)
            allowed_update = {
                "update_id": self._next_update_id(),
                "message": {
                    "message_id": self._next_incoming_message_id(),
                    "date": int(time.time()),
                    "chat": self._chat(),
                    "from": self._user(),
                    "text": "/start",
                    "entities": [{"type": "bot_command", "offset": 0, "length": 6}],
                },
            }
            await owned_app.process_update(Update.de_json(allowed_update, owned_app.bot))
            self.assertEqual(len(self.api.sent_messages), sent_before + 1)
            self.assertIn("أهلاً بيك", self.api.sent_messages[-1]["text"])
        finally:
            await owned_app.shutdown()
            await owned_app.post_shutdown(owned_app)

    async def test_unknown_callback_and_stale_again_button(self) -> None:
        await self.send_audio("audio_mp3")
        preview = self._latest_preview()
        job_id = self._job_id_from_preview(preview)
        self.service.jobs[job_id].expires_at = 0
        stale_audio_message = {
            "message_id": 4242,
            "raw": {
                "message_id": 4242,
                "date": int(time.time()),
                "chat": self._chat(),
                "from": BOT_USER,
                "audio": {"file_id": "x", "file_unique_id": "x", "duration": 1},
            },
        }
        await self.click(f"again:{job_id}", stale_audio_message)
        self.assertIn("انتهت", self.api.answered_callbacks[-1] or "")

        await self.click("weird:data", preview)
        self.assertEqual(self.api.answered_callbacks[-1], "الزر ده مش متاح دلوقتي.")

    async def test_queue_preset_and_largefiles_command(self) -> None:
        # /largefiles يعرض شرحاً واضحاً.
        await self.send_text("/largefiles")
        self.assertIn("الملفات الكبيرة", self.api.sent_messages[-1]["text"])

        # /preset يسمح بتحديد فنان افتراضي مؤقت يُطبّق على الملف الجديد الفارغ من الفنان.
        await self.send_text("/preset")
        preset_msg = self.api.sent_messages[-1]
        await self.click("preset:artist", preset_msg)
        await self.send_text("فنان افتراضي")
        self.assertIn("فنان افتراضي", self.api.sent_messages[-1]["text"])

        await self.send_voice("voice_ogg")
        first_preview = self._latest_preview()
        self.assertIn("فنان افتراضي", first_preview["text"])

        # إرسال ملف ثاني أثناء انتظار تعديل الملف الأول يضيفه للطابور ولا يلغي الأول.
        await self.send_audio("audio_m4a")
        self.assertIn("للطابور", self.api.sent_messages[-1]["text"])
        await self.send_text("/queue")
        self.assertIn("plain.m4a", self.api.sent_messages[-1]["text"])

        # عند إنهاء الملف الأول بـ BTN_DONE ينتقل تلقائياً للملف التالي في الطابور.
        await self.send_text(BTN_DONE)
        self.assertIn("plain.m4a", self._latest_preview()["text"])

    async def test_status_message_deleted_on_success_and_mp3_cached(self) -> None:
        await self.send_audio("audio_m4a")
        preview = self._latest_preview()
        job_id = self._job_id_from_preview(preview)
        self.assertFalse(self.service.jobs[job_id].info.is_mp3)

        deleted_before = len(self.api.deleted_messages)
        await self.send_text("اسم M4A جديد")
        # حذف رسالة الانتظار بعد نجاح الإرسال.
        self.assertGreater(len(self.api.deleted_messages), deleted_before)
        # تم تحويل الملف وتخزين نسخة MP3 مؤقتة لتسريع التعديلات التالية.
        self.assertTrue(self.service.jobs[job_id].info.is_mp3)
        self.assertEqual(self.service.jobs[job_id].input_path.name, "cached.mp3")


if __name__ == "__main__":
    unittest.main(verbosity=2)
