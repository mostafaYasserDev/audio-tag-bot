#!/usr/bin/env python3
"""بوت تليجرام لتعديل اسم المقطع الصوتي واسم الفنان.

التشغيل:
    python bot.py

الإعدادات من ملف .env أو متغيرات البيئة (شوف .env.example).
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import json
import logging
import math
import os
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import wave
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import urlparse
from dataclasses import dataclass, field
from pathlib import Path

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest, RetryAfter, TelegramError
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)

from audio_editor import (
    MAX_ALBUM_LEN,
    MAX_ARTIST_LEN,
    MAX_COVER_BYTES,
    MAX_TITLE_LEN,
    AudioEditError,
    AudioInfo,
    build_filename,
    check_ffmpeg,
    clean_tag_text,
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

BASE_DIR = Path(__file__).resolve().parent
logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO,
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger("audio-tag-bot")


def _setup_file_logging() -> None:
    """إضافة ملف لوج اختياري (بيستخدمه سيرفر الإعداد والتشغيل في الخلفية)."""
    log_file = (os.getenv("BOT_LOG_FILE") or "").strip()
    if not log_file:
        return
    try:
        handler = logging.FileHandler(log_file, encoding="utf-8")
    except OSError as exc:
        logger.warning("تعذر فتح ملف اللوج %s: %s", log_file, exc)
        return
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.getLogger().addHandler(handler)


_setup_file_logging()

AUDIO_EXTENSIONS = {
    ".mp3",
    ".mp2",
    ".mpga",
    ".m4a",
    ".m4b",
    ".mp4",
    ".aac",
    ".ogg",
    ".oga",
    ".opus",
    ".flac",
    ".wav",
    ".wave",
    ".wma",
    ".asf",
    ".aiff",
    ".aif",
    ".aifc",
    ".amr",
    ".weba",
    ".webm",
    ".mka",
    ".mkv",
    ".ape",
    ".wv",
    ".mpc",
    ".mpp",
    ".3gp",
    ".dsf",
}

UNSUPPORTED_TEXT = (
    "⚠️ الملف ده مش ملف صوتي مدعوم.\n"
    "ابعتلي ملف صوتي بصيغة MP3 أو M4A أو OGG أو OPUS أو FLAC أو WAV أو AAC."
)


class ConfigError(Exception):
    """إعدادات ناقصة أو غير صحيحة."""


# ---------------------------------------------------------------------------
# الإعدادات
# ---------------------------------------------------------------------------


def load_dotenv_file(path: Path) -> None:
    """تحميل بسيط لملف .env من غير مكتبات إضافية."""
    if not path.is_file():
        return
    try:
        content = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        logger.warning("تعذر قراءة ملف الإعدادات %s: %s", path, exc)
        return

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise ConfigError(f"القيمة {name} لازم تكون رقم صحيح.") from exc


def _env_size_mb(name: str, default: int) -> int:
    """0 = بدون حد من جانب البوت (مفيد مع Bot API Server محلي)."""
    value = _env_int(name, default)
    if value < 0:
        raise ConfigError(f"القيمة {name} لازم تكون 0 أو رقم موجب.")
    return value


def parse_owner_ids(raw: str | None) -> tuple[int, ...]:
    """يقرأ أكتر من ID مفصولين بفاصلة أو مسافة (اختياري)."""
    if raw is None or not raw.strip():
        return ()
    ids: list[int] = []
    for part in re.split(r"[\s,;]+", raw.strip()):
        if not part:
            continue
        if not re.fullmatch(r"\d{4,20}", part):
            raise ConfigError(
                "OWNER_ID لازم يكون رقم ID حسابك على تيليجرام (أرقام فقط)، "
                "ممكن تجيبه من @userinfobot على تيليجرام."
            )
        value = int(part)
        if value not in ids:
            ids.append(value)
    return tuple(ids)


@dataclass(frozen=True)
class Config:
    token: str
    max_download_mb: int = 20
    max_upload_mb: int = 50
    job_ttl_minutes: int = 60
    api_base: str | None = None
    api_file_base: str | None = None
    owner_ids: tuple[int, ...] = ()
    api_id: str = ""
    api_hash: str = ""

    @property
    def using_local_api(self) -> bool:
        return bool(self.api_base or self.api_file_base)

    @property
    def local_api_enabled(self) -> bool:
        """البوت هيشغّل سيرفر Telegram Bot API المحلي بنفسه لو فيه مفاتيح."""
        if not self.using_local_api:
            return False
        host, _ = local_api_host_port(self)
        return is_local_host(host)

    @classmethod
    def from_env(cls) -> "Config":
        token = (os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("BOT_TOKEN") or "").strip()
        if not token:
            raise ConfigError(
                "مش لاقي توكن البوت.\n"
                "انسخ ملف .env.example لملف اسمه .env وحط التوكن من @BotFather في المتغير TELEGRAM_BOT_TOKEN."
            )
        if not re.fullmatch(r"\d+:[A-Za-z0-9_-]{20,}", token):
            raise ConfigError(
                "شكل التوكن مش صحيح. انسخه كامل من @BotFather بالشكل: أرقام:حروف وأرقام."
            )

        config = cls(
            token=token,
            max_download_mb=_env_size_mb("MAX_DOWNLOAD_MB", 0),
            max_upload_mb=_env_size_mb("MAX_UPLOAD_MB", 0),
            job_ttl_minutes=max(1, _env_int("JOB_TTL_MINUTES", 60)),
            api_base=(os.getenv("TELEGRAM_API_BASE") or "").strip() or None,
            api_file_base=(os.getenv("TELEGRAM_API_FILE_BASE") or "").strip() or None,
            owner_ids=parse_owner_ids(os.getenv("OWNER_ID") or os.getenv("OWNER_IDS")),
            api_id=(os.getenv("TELEGRAM_API_ID") or "").strip(),
            api_hash=(os.getenv("TELEGRAM_API_HASH") or "").strip(),
        )
        return config


# ---------------------------------------------------------------------------
# سيرفر Telegram Bot API المحلي (عشان الملفات الكبيرة)
# ---------------------------------------------------------------------------

_LOCAL_API_PROCESS: subprocess.Popen[bytes] | None = None


def local_api_host_port(config: Config) -> tuple[str, int]:
    parsed = urlparse(config.api_base or "http://127.0.0.1:8081")
    return parsed.hostname or "127.0.0.1", parsed.port or 8081


def is_local_host(host: str) -> bool:
    return (host or "").lower() in ("127.0.0.1", "localhost", "::1")


def _port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def find_bot_api_binary(base_dir: Path | None = None) -> Path | None:
    base_dir = base_dir or BASE_DIR
    exe = "telegram-bot-api.exe" if os.name == "nt" else "telegram-bot-api"
    candidates = [
        (os.getenv("TELEGRAM_BOT_API_BIN") or "").strip(),
        str(base_dir / "tools" / "telegram-bot-api" / exe),
        str(base_dir / "tools" / "telegram-bot-api" / "bin" / exe),
        str(base_dir / "tools" / "telegram-bot-api" / "telegram-bot-api" / exe),
        shutil.which(exe) or "",
    ]
    for candidate in candidates:
        if not candidate:
            continue
        path = Path(candidate)
        if path.is_file():
            return path
    return None


def _local_api_log_tail(lines: int = 12) -> str:
    try:
        content = (BASE_DIR / ".bot-api.log").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    rows = [row.strip() for row in content.splitlines() if row.strip()]
    return " | ".join(rows[-lines:])


def _wait_local_api(host: str, port: int, proc: subprocess.Popen[bytes], timeout: float = 25.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            tail = _local_api_log_tail()
            raise ConfigError(
                f"سيرفر Bot API المحلي قفل فوراً (كود {proc.returncode})."
                + (f" آخر رسالة: {tail}" if tail else "")
            )
        if _port_open(host, port):
            return
        time.sleep(0.2)
    tail = _local_api_log_tail()
    raise ConfigError(
        "سيرفر Bot API المحلي مش استجاب في الوقت المحدد."
        + (f" آخر رسالة: {tail}" if tail else " راجع ملف .bot-api.log")
    )


def ensure_local_bot_api(config: Config) -> subprocess.Popen[bytes] | None:
    """يشغّل telegram-bot-api تلقائياً لو البوت متظبط على سيرفر محلي."""
    global _LOCAL_API_PROCESS
    if not config.local_api_enabled:
        return None
    if _LOCAL_API_PROCESS is not None and _LOCAL_API_PROCESS.poll() is None:
        return _LOCAL_API_PROCESS

    host, port = local_api_host_port(config)
    if _port_open(host, port):
        logger.info("سيرفر Bot API المحلي شغال بالفعل على %s:%s", host, port)
        return None

    api_id = config.api_id.strip()
    api_hash = config.api_hash.strip()
    if not api_id or not api_hash:
        raise ConfigError(
            "محتاج TELEGRAM_API_ID و TELEGRAM_API_HASH لتشغيل سيرفر Bot API المحلي "
            "(هاتهم من my.telegram.org → API development tools)."
        )
    binary = find_bot_api_binary()
    if binary is None:
        raise ConfigError(
            "مش لاقي telegram-bot-api. شغّل install.sh أو install.ps1 تاني، "
            "أو أعد الحفظ من صفحة الإعداد عشان ينزّله تلقائياً."
        )

    data_dir = BASE_DIR / ".bot-api-data"
    data_dir.mkdir(parents=True, exist_ok=True)
    log_path = BASE_DIR / ".bot-api.log"
    bind_ip = "127.0.0.1" if host in ("localhost", "::1") else host
    cmd = [
        str(binary),
        f"--api-id={api_id}",
        f"--api-hash={api_hash}",
        "--local",
        f"--http-port={port}",
        f"--http-ip-address={bind_ip}",
        f"--dir={data_dir}",
    ]
    env = os.environ.copy()
    env["TELEGRAM_API_ID"] = api_id
    env["TELEGRAM_API_HASH"] = api_hash
    try:
        with log_path.open("ab") as log_file:
            proc = subprocess.Popen(
                cmd,
                cwd=str(BASE_DIR),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
            )
    except OSError as exc:
        raise ConfigError(f"تعذر تشغيل سيرفر Bot API المحلي: {exc}") from exc

    _LOCAL_API_PROCESS = proc
    try:
        _wait_local_api(bind_ip, port, proc)
    except ConfigError:
        stop_local_bot_api()
        raise
    logger.info("سيرفر Bot API المحلي اشتغل على http://%s:%s (ملفات كبيرة مفتوحة)", bind_ip, port)
    return proc


def stop_local_bot_api() -> None:
    global _LOCAL_API_PROCESS
    proc = _LOCAL_API_PROCESS
    _LOCAL_API_PROCESS = None
    if proc is None or proc.poll() is not None:
        return
    with contextlib.suppress(OSError):
        proc.terminate()
    try:
        proc.wait(timeout=6)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            proc.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=3)


def _verify_local_api_token(config: Config) -> None:
    """يتأكد إن السيرفر المحلي شغال ومفاتيح api_id/api_hash والتوكن مقبولين."""
    if not config.api_base:
        return
    root = _as_root_url(config.api_base, ("/bot",))
    url = f"{root}/bot{config.token}/getMe"
    deadline = time.time() + 45
    last_error = ""
    while time.time() < deadline:
        if _LOCAL_API_PROCESS is not None and _LOCAL_API_PROCESS.poll() is not None:
            tail = _local_api_log_tail()
            raise ConfigError(
                f"سيرفر Bot API المحلي قفل (كود {_LOCAL_API_PROCESS.returncode})."
                + (f" آخر رسالة: {tail}" if tail else "")
            )
        try:
            request = urlrequest.Request(url, headers={"Accept": "application/json"})
            with urlrequest.urlopen(request, timeout=10) as response:
                payload = json.loads(response.read().decode("utf-8", errors="replace"))
            if isinstance(payload, dict) and payload.get("ok"):
                return
            last_error = str((payload or {}).get("description") or "رد غير متوقع") if isinstance(payload, dict) else "رد غير متوقع"
        except urlerror.HTTPError as exc:
            if exc.code in (401, 404):
                raise ConfigError(
                    "تيليجرام رفض التوكن أو مفاتيح api_id/api_hash. "
                    "راجع التوكن من @BotFather ومفاتيح my.telegram.org وجرّب تاني."
                ) from exc
            last_error = f"HTTP {exc.code}"
        except (urlerror.URLError, TimeoutError, OSError, ValueError) as exc:
            last_error = str(exc)
        time.sleep(0.7)
    raise ConfigError(
        "سيرفر Bot API المحلي مش قادر يوصل لتيليجرام."
        + (f" ({last_error})" if last_error else " اتأكد من النت وجرّب تاني.")
    )


# ---------------------------------------------------------------------------
# الجلسات والملفات المؤقتة
# ---------------------------------------------------------------------------


@dataclass
class Job:
    id: str
    user_id: int
    chat_id: int
    work_dir: Path
    input_path: Path
    original_name: str
    title: str
    artist: str
    album: str
    duration: float
    size: int
    info: AudioInfo
    expires_at: float
    output_counter: int = 0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


@dataclass
class UserPreset:
    artist: str | None = None
    album: str | None = None

    @property
    def active(self) -> bool:
        return bool(self.artist or self.album)


@dataclass
class EditState:
    job_id: str
    mode: str  # title | artist | both | album | cover | preset_artist | preset_album


class BotService:
    def __init__(self, config: Config):
        self.config = config
        self.jobs: dict[str, Job] = {}
        self.states: dict[tuple[int, int], EditState] = {}
        self.last_jobs: dict[int, str] = {}
        self.presets: dict[int, UserPreset] = {}
        self.queues: dict[int, list[str]] = {}
        self.temp_root: Path | None = None
        self._cleanup_task: asyncio.Task[None] | None = None

    async def startup(self) -> None:
        self.temp_root = Path(await asyncio.to_thread(tempfile.mkdtemp, prefix="audio-tag-bot-"))
        self._cleanup_task = asyncio.create_task(self._cleanup_loop(), name="job-cleanup")
        logger.info("مجلد العمل المؤقت: %s", self.temp_root)

    async def shutdown(self) -> None:
        if self._cleanup_task is not None:
            self._cleanup_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._cleanup_task
            self._cleanup_task = None
        await self.cleanup_expired(force=True)
        if self.temp_root is not None:
            await asyncio.to_thread(shutil.rmtree, self.temp_root, True)
            self.temp_root = None

    def new_job_dir(self) -> tuple[str, Path]:
        if self.temp_root is None:
            raise RuntimeError("خدمة البوت لم تبدأ بشكل صحيح.")
        job_id = secrets.token_hex(6)
        work_dir = self.temp_root / job_id
        work_dir.mkdir(parents=True, exist_ok=False)
        return job_id, work_dir

    def get_job(self, job_id: str, user_id: int) -> Job | None:
        job = self.jobs.get(job_id)
        if job is None or job.user_id != user_id:
            return None
        if job.expires_at <= time.time():
            return None
        return job

    def remember_job(self, job: Job) -> None:
        self.last_jobs[job.user_id] = job.id

    def get_last_job(self, user_id: int) -> Job | None:
        job_id = self.last_jobs.get(user_id)
        if not job_id:
            return None
        job = self.get_job(job_id, user_id)
        if job is None:
            self.last_jobs.pop(user_id, None)
        return job

    async def forget_job(self, user_id: int, job_id: str) -> None:
        """إنهاء التعامل مع ملف: مسح حالته وحذف ملفاته المؤقتة فوراً."""
        for key in [k for k, state in self.states.items() if k[1] == user_id and state.job_id == job_id]:
            self.states.pop(key, None)
        if self.last_jobs.get(user_id) == job_id:
            self.last_jobs.pop(user_id, None)
        queue = self.queues.get(user_id)
        if queue:
            self.queues[user_id] = [jid for jid in queue if jid != job_id]
            if not self.queues[user_id]:
                self.queues.pop(user_id, None)
        job = self.jobs.pop(job_id, None)
        if job is not None:
            await asyncio.to_thread(shutil.rmtree, job.work_dir, True)

    def enqueue_job(self, user_id: int, job_id: str) -> int:
        queue = self.queues.setdefault(user_id, [])
        if job_id not in queue:
            queue.append(job_id)
        return len(queue)

    def get_queued_jobs(self, user_id: int) -> list[Job]:
        raw = self.queues.get(user_id) or []
        valid_ids: list[str] = []
        valid_jobs: list[Job] = []
        for jid in raw:
            job = self.get_job(jid, user_id)
            if job is not None:
                valid_ids.append(jid)
                valid_jobs.append(job)
        if valid_ids:
            self.queues[user_id] = valid_ids
        else:
            self.queues.pop(user_id, None)
        return valid_jobs

    def pop_next_queued(self, user_id: int) -> Job | None:
        jobs = self.get_queued_jobs(user_id)
        if not jobs:
            return None
        next_job = jobs[0]
        remaining = [j.id for j in jobs[1:]]
        if remaining:
            self.queues[user_id] = remaining
        else:
            self.queues.pop(user_id, None)
        return next_job

    def get_preset(self, user_id: int) -> UserPreset:
        preset = self.presets.get(user_id)
        if preset is None:
            preset = UserPreset()
            self.presets[user_id] = preset
        return preset

    async def cleanup_expired(self, *, force: bool = False) -> None:
        now = time.time()
        expired_ids = [
            job_id for job_id, job in self.jobs.items() if force or job.expires_at <= now
        ]
        if not expired_ids:
            return

        removed_dirs: list[Path] = []
        for job_id in expired_ids:
            job = self.jobs.pop(job_id, None)
            if job is not None:
                removed_dirs.append(job.work_dir)

        expired_set = set(expired_ids)
        for key in [k for k, state in self.states.items() if state.job_id in expired_set]:
            self.states.pop(key, None)
        for user_id in [u for u, jid in self.last_jobs.items() if jid in expired_set]:
            self.last_jobs.pop(user_id, None)
        for user_id in list(self.queues):
            remaining = [jid for jid in self.queues[user_id] if jid not in expired_set]
            if remaining:
                self.queues[user_id] = remaining
            else:
                self.queues.pop(user_id, None)

        for work_dir in removed_dirs:
            with contextlib.suppress(OSError):
                await asyncio.to_thread(shutil.rmtree, work_dir, True)

    async def _cleanup_loop(self) -> None:
        try:
            while True:
                await asyncio.sleep(60)
                await self.cleanup_expired()
        except asyncio.CancelledError:
            raise


# ---------------------------------------------------------------------------
# نصوص الواجهة
# ---------------------------------------------------------------------------


def esc(value: object) -> str:
    return html.escape(str(value), quote=False)


def limit_text(config: Config) -> str:
    recv = "بدون حد من البوت" if config.max_download_mb <= 0 else f"حتى {config.max_download_mb} ميجا"
    send = "بدون حد من البوت" if config.max_upload_mb <= 0 else f"حتى {config.max_upload_mb} ميجا"
    using_local = bool(config.api_base or config.api_file_base)
    note = (
        "أنت شغّال على Bot API محلي — تقدر تستقبل وتبعت ملفات لحد 2 جيجا للملف الواحد (حد تيليجرام نفسه)."
        if using_local
        else "ملحوظة: أنت حالياً على <b>Bot API السحابي</b> بتاع تيليجرام (الحد المجاني: 20 ميجا استقبال / 50 ميجا إرسال). "
             "تقدر ترقّي للملفات الكبيرة (~2 جيجا) في أي وقت — ابعت /largefiles للطريقة."
    )
    return (
        f"<b>الحدود:</b> استقبال {recv} — إرسال {send} "
        f"(الغلاف لحد {MAX_COVER_BYTES // (1024 * 1024)} ميجا).\n{note}"
    )


def large_files_text(config: Config) -> str:
    if config.using_local_api:
        return (
            "✅ <b>الملفات الكبيرة مفعّلة!</b>\n\n"
            "البوت شغّال حالياً على سيرفر Telegram Bot API المحلي، "
            "وتقدر تستقبل وتبعت ملفات صوتية لحد <b>~2 جيجا</b> للملف الواحد (حد تيليجرام نفسه)."
        )
    return (
        "📦 <b>تفعيل الملفات الكبيرة (حتى ~2 جيجا)</b>\n\n"
        "أنت حالياً شغّال على <b>Bot API السحابي المجاني</b> بتاع تيليجرام، "
        "والسيرفر السحابي نفسه بيفرض حد أقصى:\n"
        "• الاستقبال: حتى <b>20 ميجابايت</b>\n"
        "• الإرسال: حتى <b>50 ميجابايت</b>\n\n"
        "<b>إزاي تفتح الملفات الكبيرة في أي وقت؟</b>\n"
        "1️⃣ افتح <a href=\"https://my.telegram.org\">my.telegram.org</a> → <code>API development tools</code> → اعمل تطبيق وخد <code>api_id</code> و<code>api_hash</code> (مجانيين).\n"
        "2️⃣ شغّل صفحة الإعداد المحلية بالأمر:\n"
        "<code>python setup_server.py</code> (أو نفس أمر التثبيت السريع).\n"
        "3️⃣ اضغط «تعديل الإعدادات» → خطوة «فعّل الملفات الكبيرة» → الصق المفاتيح واحفظ وشغّل.\n\n"
        "الباقي تلقائي بالكامل — البوت هينزّل ويشغّل السيرفر المحلي لوحده."
    )


def preset_text(preset: UserPreset) -> str:
    artist = esc(preset.artist) if preset.artist else "غير محدد"
    album = esc(preset.album) if preset.album else "غير محدد"
    state_note = (
        "مفعّل — هيُطبّق تلقائياً على أي ملف جديد تبعته لو ما كانش فيه القيمة دي."
        if preset.active
        else "غير مفعّل حالياً."
    )
    return (
        "⚙️ <b>القيم الافتراضية المؤقتة (للتعديل السريع)</b>\n\n"
        f"🎤 <b>الفنان الافتراضي:</b> {artist}\n"
        f"💿 <b>الألبوم الافتراضي:</b> {album}\n\n"
        f"📌 <b>الحالة:</b> {state_note}\n"
        "مفيد جداً لو بتعدّل ألبوم كامل أو سلسلة حلقات بودكاست/دروس."
    )


def preset_keyboard(preset: UserPreset) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton("🎤 تعيين فنان افتراضي", callback_data="preset:artist"),
            InlineKeyboardButton("💿 تعيين ألبوم افتراضي", callback_data="preset:album"),
        ]
    ]
    if preset.active:
        rows.append([InlineKeyboardButton("🗑 مسح القيم الافتراضية", callback_data="preset:clear")])
    return InlineKeyboardMarkup(rows)


# أزرار الكيبورد الثابتة اللي بتظهر تحت حقل الكتابة.
BTN_TITLE = "✏️ تعديل الاسم"
BTN_ARTIST = "🎤 تعديل الفنان"
BTN_BOTH = "✏️🎤 الاسم والفنان"
BTN_ALBUM = "💿 تعديل الألبوم"
BTN_COVER = "🖼 تغيير الغلاف"
BTN_REMOVE_COVER = "🗑 حذف الغلاف"
BTN_AGAIN = "🔁 تعديل آخر ملف"
BTN_STATUS = "📌 حالة البوت"
BTN_DONE = "✅ تم تعديل هذا الملف"
BTN_HELP = "ℹ️ المساعدة"
BTN_CANCEL = "❌ إلغاء"

MENU_ACTIONS = {
    BTN_TITLE: "title",
    BTN_ARTIST: "artist",
    BTN_BOTH: "both",
    BTN_ALBUM: "album",
    BTN_COVER: "cover",
    BTN_REMOVE_COVER: "removecover",
    BTN_AGAIN: "again",
    BTN_STATUS: "status",
    BTN_DONE: "done",
    BTN_HELP: "help",
    BTN_CANCEL: "cancel",
}

MODE_WAITING = {
    "title": "مستني منك اسم المقطع الجديد ✏️",
    "artist": "مستني منك اسم الفنان الجديد 🎤",
    "both": "مستني منك الاسم والفنان مع بعض ✏️🎤",
    "album": "مستني منك اسم الألبوم الجديد 💿",
    "cover": "مستني منك صورة الغلاف الجديدة 🖼",
}


def main_keyboard() -> ReplyKeyboardMarkup:
    """كيبورد عربي واضح تحت حقل الكتابة."""
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton(BTN_TITLE), KeyboardButton(BTN_ARTIST)],
            [KeyboardButton(BTN_BOTH), KeyboardButton(BTN_ALBUM)],
            [KeyboardButton(BTN_COVER), KeyboardButton(BTN_REMOVE_COVER)],
            [KeyboardButton(BTN_AGAIN), KeyboardButton(BTN_STATUS)],
            [KeyboardButton(BTN_DONE), KeyboardButton(BTN_HELP)],
            [KeyboardButton(BTN_CANCEL)],
        ],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="ابعت ملف صوتي أو اكتب القيمة الجديدة...",
    )


def file_display_name(job: Job) -> str:
    return job.original_name or "رسالة صوتية"


def current_file_note(job: Job) -> str:
    return (
        f"\n\n📌 <b>الملف الحالي:</b> {esc(file_display_name(job))}\n"
        f"🎵 <b>الاسم:</b> {esc(job.title)}"
    )


def status_text(job: Job | None, state: EditState | None) -> str:
    """رسالة حالة واضحة: بنعدّل أنهي ملف، أو جاهزين لملف جديد."""
    if job is not None and state is not None and state.job_id == job.id:
        waiting = MODE_WAITING.get(state.mode, "مستني منك القيمة الجديدة ✍️")
        return (
            f"📌 <b>الملف الحالي:</b> {esc(file_display_name(job))}\n"
            f"🎵 <b>الاسم:</b> {esc(job.title)}\n"
            f"🎤 <b>الفنان:</b> {esc(job.artist or 'غير معروف')}\n"
            f"💿 <b>الألبوم:</b> {esc(job.album or 'غير موجود')}\n"
            f"🖼 <b>الغلاف:</b> {'موجود' if job.info.cover else 'مش موجود'}\n\n"
            f"📝 <b>الحالة:</b> {waiting}\n"
            "استخدم الأزرار اللي تحت أو اكتب القيمة الجديدة مباشرة، أو اضغط ❌ إلغاء."
        )
    if job is not None:
        return (
            f"📌 <b>آخر ملف:</b> {esc(file_display_name(job))}\n"
            f"🎵 <b>الاسم:</b> {esc(job.title)}\n"
            f"🎤 <b>الفنان:</b> {esc(job.artist or 'غير معروف')}\n"
            f"💿 <b>الألبوم:</b> {esc(job.album or 'غير موجود')}\n"
            f"🖼 <b>الغلاف:</b> {'موجود' if job.info.cover else 'مش موجود'}\n\n"
            "✅ <b>الحالة:</b> جاهز لاستقبال ملف جديد.\n"
            "ابعت ملف صوتي جديد، أو اضغط 🔁 تعديل آخر ملف، أو ✅ تم تعديل هذا الملف لإنهاء الملف الحالي."
        )
    return (
        "✅ <b>الحالة:</b> جاهز لاستقبال ملف جديد.\n"
        "ابعت ملف صوتي أو رسالة صوتية وهبدأ معاك على طول."
    )


def preview_text(job: Job, footer: str | None = None) -> str:
    footer = footer or (
        "📝 <b>الحالة:</b> مستني منك اسم المقطع الجديد ✏️\n"
        "✍️ اكتب الاسم الجديد في رسالة، أو اختار من الأزرار اللي تحت 👇"
    )
    return (
        f"📌 <b>الملف الحالي:</b> {esc(file_display_name(job))}\n\n"
        "🎵 <b>وصلني المقطع!</b>\n"
        f"<b>الاسم الحالي:</b> {esc(job.title)}\n"
        f"<b>الفنان الحالي:</b> {esc(job.artist or 'غير معروف')}\n"
        f"<b>الألبوم الحالي:</b> {esc(job.album or 'غير موجود')}\n"
        f"<b>الغلاف:</b> {'موجود 🖼' if job.info.cover else 'مش موجود'}\n"
        f"<b>المدة:</b> {esc(format_duration(job.duration))}\n"
        f"<b>الحجم:</b> {esc(format_size(job.size))}\n\n"
        f"{footer}"
    )


def preview_keyboard(job: Job) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton("✏️ تغيير الاسم", callback_data=f"edit:title:{job.id}"),
            InlineKeyboardButton("🎤 تغيير الفنان", callback_data=f"edit:artist:{job.id}"),
        ],
        [
            InlineKeyboardButton(
                "✏️🎤 الاسم والفنان مع بعض", callback_data=f"edit:both:{job.id}"
            )
        ],
        [
            InlineKeyboardButton("💿 تغيير الألبوم", callback_data=f"edit:album:{job.id}"),
            InlineKeyboardButton("🖼 تغيير الغلاف", callback_data=f"edit:cover:{job.id}"),
        ],
    ]
    if job.info.cover:
        rows.append(
            [
                InlineKeyboardButton(
                    "🗑 حذف الغلاف", callback_data=f"edit:removecover:{job.id}"
                )
            ]
        )
    if not job.artist:
        suggestion = guess_title_artist_from_filename(job.original_name)
        if suggestion is not None:
            s_title, s_artist = suggestion
            label = f"✨ اقتراح: {s_title[:18]} | {s_artist[:14]}"
            rows.append([InlineKeyboardButton(label, callback_data=f"suggest:{job.id}")])
    return InlineKeyboardMarkup(rows)


def again_keyboard(job_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("✏️ تعديل تاني على نفس الملف", callback_data=f"again:{job_id}")]]
    )


def result_caption(job: Job) -> str:
    return (
        "✅ <b>تم تعديل الملف الصوتي</b>\n"
        f"📌 <b>الملف:</b> {esc(file_display_name(job))}\n\n"
        f"🎵 <b>الاسم:</b> {esc(job.title)}\n"
        f"🎤 <b>الفنان:</b> {esc(job.artist or 'غير معروف')}\n"
        f"💿 <b>الألبوم:</b> {esc(job.album or 'غير موجود')}\n"
        f"⏱ <b>المدة:</b> {esc(format_duration(job.duration))}\n\n"
        "📝 <b>الحالة:</b> الملف جاهز ✅\n"
        "تقدر تعدّله تاني من 🔁 تعديل آخر ملف، أو تبعت ملف جديد، أو اضغط ✅ تم تعديل هذا الملف."
    )


def welcome_text(config: Config) -> str:
    owner_note = (
        "🔒 <b>البوت ده خاص بيك انت بس</b> — أي حد تاني مش هيقدر يستخدمه.\n\n"
        if config.owner_ids
        else ""
    )
    return (
        "أهلاً بيك! 👋\n\n"
        + owner_note
        + "أنا بوت <b>تعديل بيانات الملفات الصوتية</b> 🎵\n"
        "ابعتلي أي ملف صوتي أو رسالة صوتية، وهحوّلها لملف MP3 وأعدّل:\n"
        "• <b>اسم المقطع</b>\n"
        "• <b>اسم الفنان</b>\n"
        "• <b>اسم الألبوم</b>\n"
        "• <b>صورة الغلاف</b> (تغيير أو حذف)\n\n"
        "من غير أي اشتراك في قنوات أو جروبات، ومن غير حدود استخدام. ✅\n\n"
        "<b>أسهل طريقة:</b>\n"
        "1️⃣ ابعت الملف الصوتي.\n"
        "2️⃣ استخدم الأزرار العربية اللي تحت حقل الكتابة: "
        "تعديل الاسم / تعديل الفنان / الاسم والفنان / الألبوم / الغلاف.\n"
        "3️⃣ أو اكتب القيمة الجديدة على طول في رسالة.\n\n"
        "<b>طرق سريعة:</b>\n"
        "• مع الملف نفسه اكتب في الكابشن: <code>الاسم | الفنان</code>\n"
        "• بعد التعديل اضغط «🔁 تعديل آخر ملف» من الأزرار تحت عشان تعدّل نفس الملف من غير ما تبعته تاني.\n"
        "• اضغط «📌 حالة البوت» في أي وقت تعرف فيه بتعدّل أنهي ملف والبوت مستني منك إيه.\n"
        "• لما تخلص الملف اضغط «✅ تم تعديل هذا الملف» عشان البوت يبقى جاهز لملف جديد.\n\n"
        "الصيغ المدعومة: MP3, M4A, OGG, OPUS, FLAC, WAV, AAC وغيرها.\n"
        f"{limit_text(config)}\n\n"
        "اكتب /help للمساعدة."
    )


def help_text(config: Config) -> str:
    return (
        "📖 <b>طريقة الاستخدام</b>\n\n"
        "1. ابعت ملف صوتي أو رسالة صوتية للبوت هنا في الشات الخاص.\n"
        "2. البوت هيعرض الاسم والفنان والألبوم والغلاف الحاليين.\n"
        "3. استخدم الأزرار العربية اللي تحت حقل الكتابة، أو اضغط على الأزرار اللي تحت رسالة المعاينة:\n"
        "   • ✏️ تعديل الاسم\n"
        "   • 🎤 تعديل الفنان\n"
        "   • ✏️🎤 الاسم والفنان مع بعض\n"
        "   • 💿 تعديل الألبوم\n"
        "   • 🖼 تغيير الغلاف / 🗑 حذف الغلاف\n"
        "   • 📌 حالة البوت – يقولك بتعدّل أنهي ملف والبوت مستني منك إيه\n"
        "   • ✅ تم تعديل هذا الملف – ينهي الملف الحالي ويخلّي البوت جاهز لملف جديد\n"
        "4. اكتب القيمة الجديدة (أو ابعت صورة الغلاف) وهتستلم نسخة MP3 معدّلة.\n\n"
        "<b>أوامر مفيدة:</b>\n"
        "/start – البداية وإظهار الأزرار\n"
        "/help – المساعدة\n"
        "/preset – تعيين فنان/ألبوم افتراضي مؤقت لتعديل سلسلة ملفات\n"
        "/queue – عرض الملفات المنتظرة في الطابور\n"
        "/largefiles – طريقة تفعيل الملفات الكبيرة (~2 جيجا)\n"
        "/cancel – إلغاء التعديل الحالي\n\n"
        "<b>ملحوظات:</b>\n"
        "• لو عايز تشيل اسم الفنان أو الألبوم اكتب <code>-</code> أو <code>مسح</code>.\n"
        "• لو عايز تشيل الغلاف اضغط زر «🗑 حذف الغلاف».\n"
        "• تقدر تبعت الملف ومعاه كابشن بالشكل: <code>الاسم | الفنان</code> وهيتعدّل فوراً.\n"
        "• زر «🔁 تعديل آخر ملف» بيخليك تعدّل نفس الملف من غير ما تبعته تاني.\n"
        "• الملفات المؤقتة بتتحذف تلقائياً بعد فترة قصيرة.\n\n"
        f"{limit_text(config)}\n\n"
        "صنع بواسطة <b>مصطفى ياسر</b> — "
        "<a href=\"https://t.me/mostafaYasserDev\">قناتي على تيليجرام</a> • "
        "<a href=\"https://t.me/almoaledrashdan_bot?start=feedback\">الدعم والاقتراحات</a>"
    )


PROMPTS = {
    "title": "✏️ اكتب الاسم الجديد للمقطع دلوقتي:",
    "artist": (
        "🎤 اكتب اسم الفنان الجديد دلوقتي:\n"
        "(اكتب <code>-</code> أو <code>مسح</code> لو عايز تشيل اسم الفنان خالص)"
    ),
    "both": (
        "✏️🎤 اكتب الاسم والفنان في رسالة واحدة بالشكل ده:\n"
        "<code>الاسم الجديد | اسم الفنان</code>\n"
        "(اكتب <code>-</code> مكان الفنان لو عايز تشيله)"
    ),
    "album": (
        "💿 اكتب اسم الألبوم الجديد دلوقتي:\n"
        "(اكتب <code>-</code> أو <code>مسح</code> لو عايز تشيل الألبوم)"
    ),
    "cover": (
        "🖼 ابعت صورة الغلاف الجديدة دلوقتي (كصورة عادية أو ملف JPG/PNG).\n"
        f"(الحد الأقصى {MAX_COVER_BYTES // (1024 * 1024)} ميجا)"
    ),
}


# ---------------------------------------------------------------------------
# استخراج الملف من رسالة تيليجرام
# ---------------------------------------------------------------------------


@dataclass
class IncomingMedia:
    file_id: str
    file_size: int | None
    file_name: str
    caption: str | None
    is_voice: bool
    kind_label: str


def _looks_like_audio_document(file_name: str | None, mime_type: str | None) -> bool:
    mime = (mime_type or "").lower().strip()
    if mime.startswith("audio/") or mime == "application/ogg":
        return True
    extension = Path(file_name or "").suffix.lower()
    return extension in AUDIO_EXTENSIONS


def extract_media(message: object) -> IncomingMedia | None:
    audio = getattr(message, "audio", None)
    if audio is not None:
        return IncomingMedia(
            file_id=audio.file_id,
            file_size=audio.file_size,
            file_name=audio.file_name or "",
            caption=getattr(message, "caption", None),
            is_voice=False,
            kind_label="audio",
        )

    voice = getattr(message, "voice", None)
    if voice is not None:
        return IncomingMedia(
            file_id=voice.file_id,
            file_size=voice.file_size,
            file_name="",
            caption=getattr(message, "caption", None),
            is_voice=True,
            kind_label="voice",
        )

    document = getattr(message, "document", None)
    if document is not None:
        if not _looks_like_audio_document(document.file_name, document.mime_type):
            return None
        return IncomingMedia(
            file_id=document.file_id,
            file_size=document.file_size,
            file_name=document.file_name or "",
            caption=getattr(message, "caption", None),
            is_voice=False,
            kind_label="document",
        )
    return None


def _safe_extension(file_name: str, is_voice: bool) -> str:
    if is_voice:
        return ".ogg"
    extension = Path(file_name or "").suffix.lower()
    if re.fullmatch(r"\.[a-z0-9]{1,5}", extension):
        return extension
    return ".bin"


async def safe_edit_message(message: object, text: str, **kwargs: object) -> None:
    try:
        await message.edit_text(text, **kwargs)  # type: ignore[attr-defined]
    except BadRequest as exc:
        if "not modified" not in str(exc).lower():
            logger.debug("تعذر تعديل الرسالة: %s", exc)
    except TelegramError as exc:
        logger.debug("تعذر تعديل الرسالة: %s", exc)


async def safe_delete_message(message: object) -> None:
    try:
        await message.delete()  # type: ignore[attr-defined]
    except TelegramError as exc:
        logger.debug("تعذر حذف الرسالة: %s", exc)


# ---------------------------------------------------------------------------
# معالجات التحديثات
# ---------------------------------------------------------------------------


class BotHandlers:
    def __init__(self, service: BotService):
        self.service = service
        self.config = service.config

    @staticmethod
    def _key(chat_id: int, user_id: int) -> tuple[int, int]:
        return (chat_id, user_id)

    async def guard(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """لو OWNER_ID متظبط، البوت يرفض أي مستخدم تاني."""
        if not self.config.owner_ids:
            return
        user = update.effective_user
        if user is not None and user.id in self.config.owner_ids:
            return
        if update.callback_query is not None:
            with contextlib.suppress(TelegramError):
                await update.callback_query.answer(
                    "🔒 البوت ده خاص بصاحبه فقط.", show_alert=True
                )
        elif update.effective_message is not None:
            with contextlib.suppress(TelegramError):
                await update.effective_message.reply_text("🔒 البوت ده خاص بصاحبه فقط.")
        raise ApplicationHandlerStop

    # ---- الأوامر ----

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        if message is None:
            return
        await message.reply_text(
            welcome_text(self.config),
            parse_mode=ParseMode.HTML,
            reply_markup=main_keyboard(),
        )

    async def help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        if message is None:
            return
        await message.reply_text(
            help_text(self.config), parse_mode=ParseMode.HTML, reply_markup=main_keyboard()
        )

    async def largefiles(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        if message is None:
            return
        await message.reply_text(
            large_files_text(self.config),
            parse_mode=ParseMode.HTML,
            reply_markup=main_keyboard(),
        )

    async def preset(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        if message is None or message.from_user is None:
            return
        user_preset = self.service.get_preset(message.from_user.id)
        await message.reply_text(
            preset_text(user_preset),
            parse_mode=ParseMode.HTML,
            reply_markup=preset_keyboard(user_preset),
        )

    async def queue(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        if message is None or message.from_user is None:
            return
        queued = self.service.get_queued_jobs(message.from_user.id)
        if not queued:
            await message.reply_text(
                "📭 مفيش ملفات في الطابور حالياً.",
                reply_markup=main_keyboard(),
            )
            return
        lines = ["📚 <b>الملفات المنتظرة في الطابور:</b>\n"]
        rows: list[list[InlineKeyboardButton]] = []
        for idx, qjob in enumerate(queued, start=1):
            label = file_display_name(qjob)
            lines.append(f"{idx}. {esc(label)} — {esc(qjob.title)}")
            rows.append(
                [
                    InlineKeyboardButton(
                        f"▶️ فتح: {label[:24]}",
                        callback_data=f"queue:switch:{qjob.id}",
                    )
                ]
            )
        await message.reply_text(
            "\n".join(lines),
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(rows),
        )

    async def cancel(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        if message is None or message.from_user is None:
            return
        key = self._key(message.chat_id, message.from_user.id)
        state = self.service.states.pop(key, None)
        if state is None:
            await message.reply_text(
                "مفيش تعديل شغال حالياً. ابعت ملف صوتي نبدأ. 🎵",
                reply_markup=main_keyboard(),
            )
        else:
            await message.reply_text(
                "✅ تم إلغاء التعديل الحالي. ابعت ملف تاني وقت ما تحب.",
                reply_markup=main_keyboard(),
            )

    async def unknown_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        if message is None:
            return
        await message.reply_text(
            "الأمر ده مش موجود. اكتب /help لعرض طريقة الاستخدام.",
            reply_markup=main_keyboard(),
        )

    # ---- استقبال الملفات ----

    async def on_media(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        if message is None or message.from_user is None:
            return

        media = extract_media(message)
        if media is None:
            await message.reply_text(UNSUPPORTED_TEXT, reply_markup=main_keyboard())
            return

        key = self._key(message.chat_id, message.from_user.id)

        max_bytes = self.config.max_download_mb * 1024 * 1024
        if self.config.max_download_mb > 0 and media.file_size is not None and media.file_size > max_bytes:
            await message.reply_text(
                f"⚠️ الملف حجمه {format_size(media.file_size)}، والحد اللي متحدد في إعدادات البوت للاستقبال "
                f"{self.config.max_download_mb} ميجا.\n"
                "زود MAX_DOWNLOAD_MB أو خليها 0 (لو شغّال Bot API محلي)؛ الملف الحالي زي ما هو مش هيتغير.",
                reply_markup=main_keyboard(),
            )
            return

        # لو فيه ملف تاني لسه بيتعدّل فعلياً، ما نلغيش حالته بصمت:
        # نحط الملف الجديد في الطابور (إلا لو كان فيه كابشن تعديل سريع "|").
        caption_raw = (media.caption or "").strip()
        active_state = self.service.states.get(key)
        active_job = (
            self.service.get_job(active_state.job_id, message.from_user.id)
            if active_state is not None and active_state.job_id != "__preset__"
            else None
        )
        if active_state is not None and active_job is None and active_state.job_id != "__preset__":
            self.service.states.pop(key, None)
        should_queue = active_job is not None and "|" not in caption_raw

        status = await message.reply_text("⏳ جاري استلام الملف وفحصه...")

        job_dir: Path | None = None
        try:
            job_id, job_dir = self.service.new_job_dir()
            input_path = job_dir / f"input{_safe_extension(media.file_name, media.is_voice)}"

            try:
                tg_file = await context.bot.get_file(media.file_id)
                dl_timeout = 1800 if self.config.using_local_api else 120
                await tg_file.download_to_drive(
                    custom_path=str(input_path),
                    read_timeout=dl_timeout,
                    write_timeout=dl_timeout,
                )
            except RetryAfter:
                await safe_edit_message(
                    status, "⏳ تيليجرام مشغول شوية. استنى ثواني وابعت الملف تاني."
                )
                return
            except BadRequest as exc:
                logger.info("get_file failed: %s", exc)
                if "too big" in str(exc).lower():
                    if self.config.api_base or self.config.api_file_base:
                        text = (
                            "⚠️ تيليجرام/سيرفر Bot API رفض استلام الملف لأنه أكبر من الحد المتاح. "
                            "راجع إعدادات Bot API المحلي (limits) أو جرّب ملف أصغر."
                        )
                    else:
                        text = (
                            "⚠️ الملف كبير على Bot API السحابي بتاع تيليجرام (الحد الافتراضي 20 ميجا للاستقبال).\n"
                            "أنا من جانبي مش حاطط حد — عشان تستقبل ملفات لحد 2 جيجا، افتح صفحة الإعداد "
                            "وكمّل خطوة «فعّل الملفات الكبيرة» (هيجهّز وتشغّل السيرفر المحلي تلقائياً)."
                        )
                else:
                    text = "⚠️ مش قادر أستلم الملف من تيليجرام. ابعت الملف تاني."
                await safe_edit_message(status, text)
                await message.reply_text(
                    "📌 لسه مفيش ملف اتغير. ابعت ملف تاني وقت ما تحب.",
                    reply_markup=main_keyboard(),
                )
                return
            except TelegramError as exc:
                logger.warning("فشل تنزيل الملف: %s", exc)
                await safe_edit_message(status, "⚠️ فشل تنزيل الملف. ابعت الملف تاني.")
                await message.reply_text(
                    "📌 لسه مفيش ملف اتغير. ابعت ملف تاني وقت ما تحب.",
                    reply_markup=main_keyboard(),
                )
                return

            if not input_path.is_file() or input_path.stat().st_size == 0:
                await safe_edit_message(status, "⚠️ الملف فاضي أو التنزيل لم يكتمل. ابعت الملف تاني.")
                return

            actual_size = input_path.stat().st_size
            if self.config.max_download_mb > 0 and actual_size > max_bytes:
                await safe_edit_message(
                    status,
                    f"⚠️ الملف حجمه {format_size(actual_size)}، والحد اللي متحدد في إعدادات البوت للاستقبال "
                    f"{self.config.max_download_mb} ميجا.",
                )
                return

            try:
                info = await asyncio.to_thread(probe_audio, input_path, job_dir / "cover")
            except AudioEditError as exc:
                await safe_edit_message(status, f"⚠️ {esc(str(exc))}", parse_mode=ParseMode.HTML)
                return

            default_title = info.title or humanize_filename(media.file_name or None)
            user_preset = self.service.get_preset(message.from_user.id)
            default_artist = info.artist or (user_preset.artist or "")
            default_album = info.album or (user_preset.album or "")
            now = time.time()
            job = Job(
                id=job_id,
                user_id=message.from_user.id,
                chat_id=message.chat_id,
                work_dir=job_dir,
                input_path=input_path,
                original_name=media.file_name or "",
                title=default_title,
                artist=default_artist,
                album=default_album,
                duration=info.duration,
                size=actual_size,
                info=info,
                expires_at=now + self.config.job_ttl_minutes * 60,
            )
            self.service.jobs[job.id] = job
            job_dir = None  # الملفات دلوقتي ملك الـ job، هتتنضف معاه.

            await safe_delete_message(status)

            # طريقة سريعة: لو الكابشن فيه "|" نطبّق التعديل على طول.
            caption = caption_raw
            if "|" in caption:
                try:
                    new_title, new_artist = parse_both_input(caption)
                except AudioEditError as exc:
                    await message.reply_text(
                        f"⚠️ {esc(str(exc))}\nتمام، هنسيب الكابشن ونكمّل من تحت.",
                        parse_mode=ParseMode.HTML,
                    )
                else:
                    self.service.remember_job(job)
                    await self._apply_and_send(message, context, job, new_title, new_artist)
                    return

            if should_queue and active_job is not None:
                pos = self.service.enqueue_job(message.from_user.id, job.id)
                await message.reply_text(
                    f"📥 <b>تمت إضافة الملف للطابور (رقم {pos})</b>\n"
                    f"📌 <b>الملف الجديد:</b> {esc(file_display_name(job))}\n"
                    f"لسه بنعدّل حالياً: {esc(file_display_name(active_job))}\n\n"
                    "لما تخلّص الملف الحالي وتضغط «✅ تم تعديل هذا الملف»، هفتحلك الملف اللي عليه الدور تلقائياً.",
                    parse_mode=ParseMode.HTML,
                    reply_markup=InlineKeyboardMarkup(
                        [
                            [
                                InlineKeyboardButton(
                                    "▶️ انتقل للملف الجديد الآن",
                                    callback_data=f"queue:switch:{job.id}",
                                )
                            ]
                        ]
                    ),
                )
                return

            self.service.remember_job(job)
            self.service.states[key] = EditState(job.id, "title")

            await message.reply_text(
                preview_text(job),
                parse_mode=ParseMode.HTML,
                reply_markup=preview_keyboard(job),
            )
        except Exception:
            logger.exception("خطأ غير متوقع أثناء استقبال الملف")
            await safe_edit_message(
                status, "⚠️ حصل خطأ غير متوقع أثناء استقبال الملف. جرّب تاني."
            )
        finally:
            if job_dir is not None:
                with contextlib.suppress(OSError):
                    await asyncio.to_thread(shutil.rmtree, job_dir, True)

    # ---- استقبال صورة الغلاف ----

    async def on_image(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        if message is None or message.from_user is None:
            return

        key = self._key(message.chat_id, message.from_user.id)
        state = self.service.states.get(key)
        if state is None or state.mode != "cover":
            await message.reply_text(
                "🖼 عشان تغيّر الغلاف: ابعت الملف الصوتي الأول، وبعدين اضغط زر "
                "«🖼 تغيير الغلاف» من الأزرار اللي تحت.",
                reply_markup=main_keyboard(),
            )
            return

        job = self.service.get_job(state.job_id, message.from_user.id)
        if job is None:
            self.service.states.pop(key, None)
            await message.reply_text(
                "⌛ صلاحية الجلسة دي انتهت. ابعت الملف الصوتي تاني لو عايز تعدّله.",
                reply_markup=main_keyboard(),
            )
            return

        file_id: str | None = None
        file_size: int | None = None
        if message.photo:
            photo = message.photo[-1]
            file_id = photo.file_id
            file_size = photo.file_size
        elif message.document is not None:
            document = message.document
            mime = (document.mime_type or "").lower()
            extension = Path(document.file_name or "").suffix.lower()
            if mime not in ("image/jpeg", "image/png") and extension not in (
                ".jpg",
                ".jpeg",
                ".png",
            ):
                await message.reply_text(
                    "⚠️ الغلاف لازم يكون صورة JPG أو PNG." + current_file_note(job),
                    parse_mode=ParseMode.HTML,
                    reply_markup=main_keyboard(),
                )
                return
            file_id = document.file_id
            file_size = document.file_size

        if file_id is None:
            await message.reply_text(
                "⚠️ ابعت صورة الغلاف كصورة عادية أو ملف JPG/PNG." + current_file_note(job),
                parse_mode=ParseMode.HTML,
                reply_markup=main_keyboard(),
            )
            return

        if file_size is not None and file_size > MAX_COVER_BYTES:
            await message.reply_text(
                f"⚠️ حجم صورة الغلاف {format_size(file_size)}، والحد الأقصى "
                f"{MAX_COVER_BYTES // (1024 * 1024)} ميجا. ابعت صورة أصغر."
                + current_file_note(job),
                parse_mode=ParseMode.HTML,
                reply_markup=main_keyboard(),
            )
            return

        status = await message.reply_text("⏳ جاري تجهيز صورة الغلاف...")
        tmp_path = job.work_dir / f"cover-upload-{secrets.token_hex(4)}.img"
        new_cover: Path | None = None
        try:
            try:
                tg_file = await context.bot.get_file(file_id)
                cover_timeout = 1800 if self.config.using_local_api else 60
                await tg_file.download_to_drive(
                    custom_path=str(tmp_path),
                    read_timeout=cover_timeout,
                    write_timeout=cover_timeout,
                )
            except RetryAfter:
                await safe_edit_message(
                    status,
                    "⏳ تيليجرام مشغول شوية. استنى ثواني وابعت الصورة تاني.",
                )
                return
            except TelegramError as exc:
                logger.warning("فشل تنزيل صورة الغلاف: %s", exc)
                await safe_edit_message(status, "⚠️ فشل تنزيل الصورة. ابعت الصورة تاني.")
                return

            if self.service.get_job(job.id, message.from_user.id) is None:
                await safe_edit_message(
                    status, "⌛ الجلسة دي انتهت أو تم إنهاؤها. ابعت الملف الصوتي تاني."
                )
                return

            if not tmp_path.is_file() or tmp_path.stat().st_size == 0:
                await safe_edit_message(status, "⚠️ الصورة فاضية. ابعت صورة تانية.")
                return

            if tmp_path.stat().st_size > MAX_COVER_BYTES:
                await safe_edit_message(
                    status,
                    f"⚠️ حجم الصورة أكبر من {MAX_COVER_BYTES // (1024 * 1024)} ميجا. "
                    f"ابعت صورة أصغر.\n\n📌 الملف الحالي: {file_display_name(job)}",
                )
                return

            with tmp_path.open("rb") as img_handle:
                header = img_handle.read(16)
            if header.startswith(b"\xff\xd8\xff"):
                new_cover = tmp_path.with_suffix(".jpg")
            elif header.startswith(b"\x89PNG\r\n\x1a\n"):
                new_cover = tmp_path.with_suffix(".png")
            else:
                await safe_edit_message(
                    status, "⚠️ الملف ده مش صورة JPG أو PNG صالحة."
                )
                return

            tmp_path.replace(new_cover)
            tmp_path = new_cover
            self.service.remember_job(job)
            await safe_delete_message(status)

            ok = await self._apply_and_send(
                message,
                context,
                job,
                None,
                None,
                override_cover=new_cover,
            )
            if not ok:
                with contextlib.suppress(OSError):
                    new_cover.unlink(missing_ok=True)
        except Exception:
            logger.exception("خطأ غير متوقع أثناء معالجة صورة الغلاف")
            await safe_edit_message(
                status, "⚠️ حصل خطأ غير متوقع أثناء تجهيز صورة الغلاف. جرّب تاني."
            )
            if new_cover is not None:
                with contextlib.suppress(OSError):
                    new_cover.unlink(missing_ok=True)
        finally:
            if new_cover is None:
                with contextlib.suppress(OSError):
                    tmp_path.unlink(missing_ok=True)

    # ---- أزرار التعديل ----

    async def on_edit_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None or query.message is None or query.from_user is None:
            return
        await query.answer()

        match = re.fullmatch(
            r"edit:(title|artist|both|album|cover|removecover):([0-9a-f]+)",
            query.data or "",
        )
        if match is None:
            return
        action, job_id = match.group(1), match.group(2)

        job = self.service.get_job(job_id, query.from_user.id)
        if job is None:
            await safe_edit_message(
                query.message,
                "⌛ الجلسة دي انتهت صلاحيتها. ابعت الملف الصوتي تاني من فضلك.",
                reply_markup=None,
            )
            return

        key = self._key(query.message.chat.id, query.from_user.id)
        if action == "removecover":
            if job.info.cover is None:
                await query.answer("مفيش غلاف أصلاً عشان يتحذف.", show_alert=True)
                return
            self.service.remember_job(job)
            await query.answer("هيتم حذف الغلاف 🗑")
            await self._apply_and_send(
                query.message,
                context,
                job,
                None,
                None,
                user_id=query.from_user.id,
                override_cover=None,
                change_cover=True,
            )
            return

        self.service.states[key] = EditState(job.id, action)
        self.service.remember_job(job)
        footer = (
            f"{PROMPTS[action]}\n\n"
            f"📝 <b>الحالة:</b> {MODE_WAITING.get(action, 'مستني منك القيمة الجديدة ✍️')}"
        )
        await safe_edit_message(
            query.message,
            preview_text(job, footer=footer),
            parse_mode=ParseMode.HTML,
            reply_markup=None,
        )

    async def on_again_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None or query.message is None or query.from_user is None:
            return

        match = re.fullmatch(r"again:([0-9a-f]+)", query.data or "")
        if match is None:
            await query.answer()
            return

        job = self.service.get_job(match.group(1), query.from_user.id)
        if job is None:
            await query.answer(
                "⌛ صلاحية التعديل على الملف ده انتهت. ابعت الملف تاني لو عايز تعدّله.",
                show_alert=True,
            )
            return

        await query.answer("يلا نعدّل تاني ✏️")
        key = self._key(query.message.chat.id, query.from_user.id)
        self.service.states[key] = EditState(job.id, "title")
        self.service.remember_job(job)
        await query.message.reply_text(
            preview_text(job),
            parse_mode=ParseMode.HTML,
            reply_markup=preview_keyboard(job),
        )

    async def on_suggest_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None or query.message is None or query.from_user is None:
            return
        match = re.fullmatch(r"suggest:([0-9a-f]+)", query.data or "")
        if match is None:
            await query.answer()
            return
        job = self.service.get_job(match.group(1), query.from_user.id)
        if job is None:
            await query.answer("⌛ صلاحية الجلسة دي انتهت.", show_alert=True)
            return
        suggestion = guess_title_artist_from_filename(job.original_name)
        if suggestion is None:
            await query.answer("مفيش اقتراح متاح للملف ده.", show_alert=True)
            return
        new_title, new_artist = suggestion
        await query.answer("جاري تطبيق الاقتراح ✨")
        await self._apply_and_send(
            query.message,
            context,
            job,
            new_title,
            new_artist,
            user_id=query.from_user.id,
        )

    async def on_preset_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None or query.message is None or query.from_user is None:
            return
        match = re.fullmatch(r"preset:(artist|album|clear)", query.data or "")
        if match is None:
            await query.answer()
            return
        action = match.group(1)
        user_id = query.from_user.id
        key = self._key(query.message.chat.id, user_id)
        user_preset = self.service.get_preset(user_id)
        if action == "clear":
            user_preset.artist = None
            user_preset.album = None
            if self.service.states.get(key) and self.service.states[key].job_id == "__preset__":
                self.service.states.pop(key, None)
            await query.answer("تم مسح القيم الافتراضية ✅")
            await safe_edit_message(
                query.message,
                preset_text(user_preset),
                parse_mode=ParseMode.HTML,
                reply_markup=preset_keyboard(user_preset),
            )
            return
        mode = f"preset_{action}"
        self.service.states[key] = EditState("__preset__", mode)
        await query.answer()
        prompt = (
            "🎤 اكتب اسم الفنان الافتراضي الجديد (أو <code>-</code> لمسحه):"
            if action == "artist"
            else "💿 اكتب اسم الألبوم الافتراضي الجديد (أو <code>-</code> لمسحه):"
        )
        await query.message.reply_text(
            prompt, parse_mode=ParseMode.HTML, reply_markup=main_keyboard()
        )

    async def on_queue_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None or query.message is None or query.from_user is None:
            return
        match = re.fullmatch(r"queue:switch:([0-9a-f]+)", query.data or "")
        if match is None:
            await query.answer()
            return
        user_id = query.from_user.id
        target_id = match.group(1)
        job = self.service.get_job(target_id, user_id)
        if job is None:
            await query.answer("⌛ صلاحية الملف ده انتهت.", show_alert=True)
            return
        if user_id in self.service.queues:
            self.service.queues[user_id] = [
                jid for jid in self.service.queues[user_id] if jid != target_id
            ]
            if not self.service.queues[user_id]:
                self.service.queues.pop(user_id, None)
        key = self._key(query.message.chat.id, user_id)
        self.service.remember_job(job)
        self.service.states[key] = EditState(job.id, "title")
        await query.answer("تم التبديل للملف ✅")
        await query.message.reply_text(
            preview_text(job),
            parse_mode=ParseMode.HTML,
            reply_markup=preview_keyboard(job),
        )

    async def on_unknown_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is not None:
            await query.answer("الزر ده مش متاح دلوقتي.", show_alert=False)

    # ---- أزرار الكيبورد العربية (تحت حقل الكتابة) ----

    def _job_for_menu(self, chat_id: int, user_id: int) -> Job | None:
        key = self._key(chat_id, user_id)
        state = self.service.states.get(key)
        if state is not None:
            job = self.service.get_job(state.job_id, user_id)
            if job is not None:
                return job
            self.service.states.pop(key, None)
        return self.service.get_last_job(user_id)

    async def _on_menu_action(
        self, message: Message, context: ContextTypes.DEFAULT_TYPE, action: str
    ) -> None:
        if message.from_user is None:
            return
        user_id = message.from_user.id

        if action == "help":
            await message.reply_text(
                help_text(self.config), parse_mode=ParseMode.HTML, reply_markup=main_keyboard()
            )
            return

        if action == "cancel":
            key = self._key(message.chat_id, user_id)
            state = self.service.states.pop(key, None)
            if state is None:
                await message.reply_text(
                    "مفيش تعديل شغال حالياً. ابعت ملف صوتي نبدأ. 🎵",
                    reply_markup=main_keyboard(),
                )
            else:
                await message.reply_text(
                    "✅ تم إلغاء التعديل الحالي. ابعت ملف تاني وقت ما تحب.",
                    reply_markup=main_keyboard(),
                )
            return

        key = self._key(message.chat_id, user_id)
        job = self._job_for_menu(message.chat_id, user_id)

        if action == "status":
            state = self.service.states.get(key)
            await message.reply_text(
                status_text(job, state),
                parse_mode=ParseMode.HTML,
                reply_markup=main_keyboard(),
            )
            return

        if action == "done":
            target_id = job.id if job is not None else self.service.last_jobs.get(user_id)
            if target_id:
                await self.service.forget_job(user_id, target_id)
            else:
                self.service.states.pop(key, None)
            next_job = self.service.pop_next_queued(user_id)
            if next_job is not None:
                self.service.remember_job(next_job)
                self.service.states[key] = EditState(next_job.id, "title")
                await message.reply_text(
                    "✅ <b>تمام، خلصنا الملف السابق.</b>\n"
                    "▶️ بنبدأ تلقائياً في الملف اللي عليه الدور في الطابور:",
                    parse_mode=ParseMode.HTML,
                    reply_markup=main_keyboard(),
                )
                await message.reply_text(
                    preview_text(next_job),
                    parse_mode=ParseMode.HTML,
                    reply_markup=preview_keyboard(next_job),
                )
                return
            await message.reply_text(
                "✅ <b>تمام، خلصنا الملف ده.</b>\n\n"
                "📝 <b>الحالة:</b> جاهز لاستقبال ملف جديد.\n"
                "ابعت ملف صوتي أو رسالة صوتية وقت ما تحب.",
                parse_mode=ParseMode.HTML,
                reply_markup=main_keyboard(),
            )
            return

        if job is None:
            await message.reply_text(
                "✅ <b>الحالة:</b> جاهز لاستقبال ملف جديد.\n"
                "🎵 ابعتلي ملف صوتي أو رسالة صوتية الأول، وبعدها هتقدر تعدّل "
                "الاسم والفنان والألبوم والغلاف بسهولة من الأزرار اللي تحت.",
                parse_mode=ParseMode.HTML,
                reply_markup=main_keyboard(),
            )
            return

        self.service.remember_job(job)

        if action == "again":
            self.service.states[key] = EditState(job.id, "title")
            await message.reply_text(
                preview_text(job),
                parse_mode=ParseMode.HTML,
                reply_markup=preview_keyboard(job),
            )
            return

        if action == "removecover":
            if job.info.cover is None:
                await message.reply_text(
                    "🗑 الملف ده مفيهوش غلاف أصلاً. لو عايز تضيف غلاف اضغط «🖼 تغيير الغلاف»."
                    + current_file_note(job),
                    parse_mode=ParseMode.HTML,
                    reply_markup=main_keyboard(),
                )
                return
            await self._apply_and_send(
                message,
                context,
                job,
                None,
                None,
                override_cover=None,
                change_cover=True,
            )
            return

        self.service.states[key] = EditState(job.id, action)
        footer = (
            f"{PROMPTS[action]}\n\n"
            f"📝 <b>الحالة:</b> {MODE_WAITING.get(action, 'مستني منك القيمة الجديدة ✍️')}"
        )
        await message.reply_text(
            preview_text(job, footer=footer),
            parse_mode=ParseMode.HTML,
            reply_markup=main_keyboard(),
        )

    # ---- استقبال النص (الاسم / الفنان / الألبوم) ----

    async def on_text(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        if message is None or message.text is None or message.from_user is None:
            return

        text = message.text.strip()
        action = MENU_ACTIONS.get(text)
        if action is not None:
            await self._on_menu_action(message, context, action)
            return

        key = self._key(message.chat.id, message.from_user.id)
        state = self.service.states.get(key)
        if state is None:
            return  # مفيش تعديل مستني نص؛ نتجاهل الرسالة بهدوء.

        if state.mode in ("preset_artist", "preset_album"):
            user_preset = self.service.get_preset(message.from_user.id)
            try:
                if state.mode == "preset_artist":
                    value = normalize_artist_value(text, strict=True)
                    user_preset.artist = value or None
                else:
                    value = normalize_album_value(text, strict=True)
                    user_preset.album = value or None
            except AudioEditError as exc:
                await message.reply_text(
                    f"⚠️ {esc(str(exc))}",
                    parse_mode=ParseMode.HTML,
                    reply_markup=main_keyboard(),
                )
                return
            self.service.states.pop(key, None)
            await message.reply_text(
                preset_text(user_preset),
                parse_mode=ParseMode.HTML,
                reply_markup=preset_keyboard(user_preset),
            )
            return

        job = self.service.get_job(state.job_id, message.from_user.id)
        if job is None:
            self.service.states.pop(key, None)
            await message.reply_text(
                "⌛ صلاحية الجلسة دي انتهت. ابعت الملف الصوتي تاني لو عايز تعدّله.",
                reply_markup=main_keyboard(),
            )
            return

        if state.mode == "cover":
            await message.reply_text(
                "🖼 ابعت صورة الغلاف الجديدة كصورة عادية أو ملف JPG/PNG، أو اضغط ❌ إلغاء."
                + current_file_note(job),
                parse_mode=ParseMode.HTML,
                reply_markup=main_keyboard(),
            )
            return

        new_title: str | None = None
        new_artist: str | None = None
        new_album: str | None = None

        try:
            if state.mode == "both":
                new_title, new_artist = parse_both_input(text)
            elif state.mode == "artist":
                cleaned = clean_tag_text(text, MAX_ARTIST_LEN, "اسم الفنان", strict=True)
                if not cleaned:
                    raise AudioEditError("اكتب اسم فنان صحيح، أو اكتب - لو عايز تشيل اسم الفنان.")
                new_artist = normalize_artist_value(text, strict=True)
            elif state.mode == "album":
                raw_album = clean_tag_text(text, MAX_ALBUM_LEN, "اسم الألبوم", strict=True)
                if not raw_album:
                    raise AudioEditError("اكتب اسم ألبوم صحيح، أو اكتب - لو عايز تشيل الألبوم.")
                new_album = normalize_album_value(text, strict=True)
            elif "|" in text:
                # في وضع الاسم العادي: لو المستخدم كتب "الاسم | الفنان" نفهمها كالاتنين.
                new_title, new_artist = parse_both_input(text)
            else:
                title = clean_tag_text(text, MAX_TITLE_LEN, "اسم المقطع", strict=True)
                if not title:
                    raise AudioEditError("اكتب اسم مقطع صحيح.")
                new_title = title
        except AudioEditError as exc:
            await message.reply_text(
                f"⚠️ {esc(str(exc))}{current_file_note(job)}",
                parse_mode=ParseMode.HTML,
                reply_markup=main_keyboard(),
            )
            return

        await self._apply_and_send(message, context, job, new_title, new_artist, new_album)

    # ---- التعديل والإرسال ----

    async def _apply_and_send(
        self,
        message: Message,
        context: ContextTypes.DEFAULT_TYPE,
        job: Job,
        new_title: str | None,
        new_artist: str | None,
        new_album: str | None = None,
        *,
        user_id: int | None = None,
        override_cover: Path | None = None,
        change_cover: bool = False,
    ) -> bool:
        if user_id is None:
            if message.from_user is None:
                return False
            user_id = message.from_user.id
        state_key = self._key(message.chat_id, user_id)

        async with job.lock:
            title = new_title if new_title is not None else job.title
            artist = new_artist if new_artist is not None else job.artist
            album = new_album if new_album is not None else job.album

            try:
                title = clean_tag_text(title, MAX_TITLE_LEN, "اسم المقطع", strict=True) or job.title
                artist = clean_tag_text(artist, MAX_ARTIST_LEN, "اسم الفنان", strict=True)
                album = clean_tag_text(album, MAX_ALBUM_LEN, "اسم الألبوم", strict=True)
            except AudioEditError as exc:
                await message.reply_text(
                    f"⚠️ {esc(str(exc))}{current_file_note(job)}",
                    parse_mode=ParseMode.HTML,
                    reply_markup=main_keyboard(),
                )
                return False

            status = await message.reply_text(
                f"⏳ جاري تعديل الملف: {file_display_name(job)}..."
            )
            with contextlib.suppress(TelegramError):
                await context.bot.send_chat_action(
                    chat_id=message.chat_id,
                    action=ChatAction.UPLOAD_DOCUMENT,
                )

            job.output_counter += 1
            output_path = job.work_dir / f"out-{job.output_counter}.mp3"
            upload_limit = self.config.max_upload_mb * 1024 * 1024

            old_cover = job.info.cover
            if change_cover or override_cover is not None:
                render_info = AudioInfo(
                    duration=job.info.duration,
                    bitrate_kbps=job.info.bitrate_kbps,
                    channels=job.info.channels,
                    sample_rate=job.info.sample_rate,
                    codec=job.info.codec,
                    is_mp3=job.info.is_mp3,
                    title=job.info.title,
                    artist=job.info.artist,
                    cover=override_cover,
                    album=job.info.album,
                )
            else:
                render_info = job.info

            io_timeout = 1800 if self.config.using_local_api else 240
            try:
                new_info = await asyncio.to_thread(
                    render_mp3,
                    job.input_path,
                    output_path,
                    render_info,
                    title,
                    artist,
                    album=album,
                )

                output_size = output_path.stat().st_size
                if self.config.max_upload_mb > 0 and output_size > upload_limit:
                    raise AudioEditError(
                        f"الملف بعد التعديل حجمه {format_size(output_size)}، وده أكبر من الحد اللي متحدد في إعدادات البوت "
                        f"({self.config.max_upload_mb} ميجا). "
                        "زود MAX_UPLOAD_MB أو خليها 0 (لو شغّال Bot API محلي)، أو قصّ الملف وجرّب تاني."
                    )

                with output_path.open("rb") as audio_file:
                    await message.reply_audio(
                        audio=audio_file,
                        title=title,
                        performer=artist or None,
                        duration=max(1, int(round(new_info.duration))),
                        filename=build_filename(title, artist),
                        caption=result_caption(
                            Job(
                                id=job.id,
                                user_id=job.user_id,
                                chat_id=job.chat_id,
                                work_dir=job.work_dir,
                                input_path=job.input_path,
                                original_name=job.original_name,
                                title=title,
                                artist=artist,
                                album=album,
                                duration=new_info.duration,
                                size=output_size,
                                info=render_info,
                                expires_at=job.expires_at,
                            )
                        ),
                        parse_mode=ParseMode.HTML,
                        reply_markup=again_keyboard(job.id),
                        read_timeout=io_timeout,
                        write_timeout=io_timeout,
                    )

                job.title = title
                job.artist = artist
                job.album = album
                job.duration = new_info.duration
                if change_cover or override_cover is not None:
                    job.info.cover = override_cover
                job.expires_at = time.time() + self.config.job_ttl_minutes * 60
                self.service.remember_job(job)

                # كاش نسخة MP3 بعد أول تحويل لصيغة غير MP3 لتسريع التعديلات التالية.
                if not job.info.is_mp3:
                    cached_mp3 = job.work_dir / "cached.mp3"
                    try:
                        shutil.copy2(output_path, cached_mp3)
                        job.input_path = cached_mp3
                        job.info.is_mp3 = True
                    except OSError:
                        pass

                # حذف رسالة الانتظار بعد نجاح الإرسال لإبقاء الشات نظيفاً.
                await safe_delete_message(status)

                # النجاح اتأكد، دلوقتي نلغي انتظار النص.
                self.service.states.pop(state_key, None)

                # مش محتاجين نسيب ملفات ناتجة قديمة على الديسك.
                for old_output in job.work_dir.glob("out-*.mp3"):
                    if old_output != output_path:
                        with contextlib.suppress(OSError):
                            old_output.unlink()
                return True
            except AudioEditError as exc:
                await safe_delete_message(status)
                await message.reply_text(
                    f"⚠️ {esc(str(exc))}{current_file_note(job)}",
                    parse_mode=ParseMode.HTML,
                    reply_markup=main_keyboard(),
                )
                return False
            except RetryAfter:
                await safe_delete_message(status)
                await message.reply_text(
                    "⏳ تيليجرام مشغول شوية. استنى ثواني وجرّب تاني." + current_file_note(job),
                    parse_mode=ParseMode.HTML,
                    reply_markup=main_keyboard(),
                )
                return False
            except BadRequest as exc:
                logger.warning("send_audio failed: %s", exc)
                await safe_delete_message(status)
                await message.reply_text(
                    "⚠️ تيليجرام رفض إرسال الملف بعد التعديل. "
                    + (
                        f"الحد المحدد في الإعدادات {self.config.max_upload_mb} ميجا. "
                        if self.config.max_upload_mb > 0
                        else "ده غالباً بسبب حد Bot API السحابي بتاع تيليجرام. "
                             "لو عايز تبعت ملفات لحد 2 جيجا، ابعت /largefiles عشان تفعّل السيرفر المحلي. "
                    )
                    + "جرّب تاني." + current_file_note(job),
                    parse_mode=ParseMode.HTML,
                    reply_markup=main_keyboard(),
                )
                return False
            except TelegramError as exc:
                logger.warning("Telegram error while sending result: %s", exc)
                await safe_delete_message(status)
                await message.reply_text(
                    "⚠️ حصلت مشكلة في الاتصال بتيليجرام أثناء الإرسال. جرّب تاني."
                    + current_file_note(job),
                    parse_mode=ParseMode.HTML,
                    reply_markup=main_keyboard(),
                )
                return False
            except Exception:
                logger.exception("خطأ غير متوقع أثناء تعديل الملف")
                await safe_delete_message(status)
                await message.reply_text(
                    "⚠️ حصل خطأ غير متوقع أثناء تعديل الملف. جرّب تاني."
                    + current_file_note(job),
                    parse_mode=ParseMode.HTML,
                    reply_markup=main_keyboard(),
                )
                return False
            finally:
                _ = old_cover
                with contextlib.suppress(OSError):
                    if output_path.exists() and output_path.stat().st_size == 0:
                        output_path.unlink()

    # ---- معالج الأخطاء العام ----

    async def on_error(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        logger.error("خطأ غير معالج", exc_info=context.error)
        if isinstance(update, Update) and update.effective_message is not None:
            with contextlib.suppress(TelegramError):
                await update.effective_message.reply_text(
                    "⚠️ حصل خطأ غير متوقع. جرّب تاني أو ابعت /start."
                )


# ---------------------------------------------------------------------------
# تجميع التطبيق
# ---------------------------------------------------------------------------


def _as_root_url(value: str, suffixes: tuple[str, ...]) -> str:
    """يقبل العنوان سواء كان root أو بينتهي بـ /bot أو /file/bot ويرجع الـ root."""
    value = value.rstrip("/")
    for suffix in suffixes:
        if value.endswith(suffix):
            return value[: -len(suffix)]
    return value


def build_application(config: Config) -> Application:
    service = BotService(config)
    handlers = BotHandlers(service)

    async def post_init(application: Application) -> None:
        await service.startup()

    async def post_shutdown(application: Application) -> None:
        await service.shutdown()

    builder = (
        Application.builder()
        .token(config.token)
        .concurrent_updates(True)
        .connect_timeout(20)
        .read_timeout(30)
        .write_timeout(180)
        .pool_timeout(30)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
    )

    if config.api_base:
        api_root = _as_root_url(config.api_base, ("/bot",))
        builder = builder.base_url(f"{api_root}/bot")
        file_base = config.api_file_base or config.api_base
        file_root = _as_root_url(file_base, ("/file/bot", "/bot"))
        builder = builder.base_file_url(f"{file_root}/file/bot")

    application = builder.build()
    application.bot_data["service"] = service

    # حارس خاصية "المالك فقط": بيتنفذ قبل أي معالج تاني لو OWNER_ID متظبط.
    application.add_handler(TypeHandler(Update, handlers.guard), group=-1)

    application.add_handler(CommandHandler(["start"], handlers.start))
    application.add_handler(CommandHandler(["help"], handlers.help))
    application.add_handler(CommandHandler(["cancel"], handlers.cancel))
    application.add_handler(CommandHandler(["preset"], handlers.preset))
    application.add_handler(CommandHandler(["queue"], handlers.queue))
    application.add_handler(CommandHandler(["largefiles"], handlers.largefiles))

    # صور الغلاف بتتعامل قبل ملفات المستندات عشان الصور ما تتحسبش مستند غير مدعوم.
    application.add_handler(
        MessageHandler(filters.PHOTO | filters.Document.IMAGE, handlers.on_image)
    )
    application.add_handler(
        MessageHandler(
            filters.AUDIO | filters.VOICE | filters.Document.ALL, handlers.on_media
        )
    )
    # النصوص بتتعامل فقط لو فيه جلسة تعديل مستنية نص أو زر من أزرار الكيبورد (group=1).
    application.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, handlers.on_text), group=1
    )
    # الأوامر المعروفة بتتعامل في group=0، فالمعالج ده لازم يستثنيها.
    known_commands = filters.Regex(r"(?i)^/(start|help|cancel|preset|queue|largefiles)(?:@\w+)?(?:\s|$)")
    application.add_handler(
        MessageHandler(filters.COMMAND & ~known_commands, handlers.unknown_command), group=1
    )

    application.add_handler(
        CallbackQueryHandler(
            handlers.on_edit_callback,
            pattern=r"^edit:(title|artist|both|album|cover|removecover):[0-9a-f]+$",
        )
    )
    application.add_handler(
        CallbackQueryHandler(handlers.on_again_callback, pattern=r"^again:[0-9a-f]+$")
    )
    application.add_handler(
        CallbackQueryHandler(handlers.on_suggest_callback, pattern=r"^suggest:[0-9a-f]+$")
    )
    application.add_handler(
        CallbackQueryHandler(
            handlers.on_preset_callback, pattern=r"^preset:(artist|album|clear)$"
        )
    )
    application.add_handler(
        CallbackQueryHandler(
            handlers.on_queue_callback, pattern=r"^queue:switch:[0-9a-f]+$"
        )
    )
    application.add_handler(CallbackQueryHandler(handlers.on_unknown_callback))

    application.add_error_handler(handlers.on_error)
    return application


# ---------------------------------------------------------------------------
# فحص الإعدادات والتشغيل
# ---------------------------------------------------------------------------


def _write_test_wav(path: Path) -> None:
    sample_rate = 22050
    duration_seconds = 0.3
    frames = int(sample_rate * duration_seconds)
    samples = bytearray()
    for index in range(frames):
        value = int(8000 * math.sin(2 * math.pi * 440 * index / sample_rate))
        samples += struct.pack("<h", value)
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(bytes(samples))


def run_check() -> int:
    """فحص سريع: الإعدادات + ffmpeg + دورة تعديل كاملة على ملف تجريبي."""
    load_dotenv_file(BASE_DIR / ".env")
    ok = True

    try:
        ffmpeg_line = check_ffmpeg()
        print(f"✅ ffmpeg: {ffmpeg_line}")
    except AudioEditError as exc:
        print(f"❌ {exc}")
        return 1

    try:
        config = Config.from_env()
        print(f"✅ التوكن موجود وشكله صحيح (طول {len(config.token)} حرف).")
        if config.using_local_api:
            if config.local_api_enabled and config.api_id and config.api_hash:
                if find_bot_api_binary() is not None:
                    host, port = local_api_host_port(config)
                    print(f"✅ Bot API محلي: مفاتيح موجودة والسيرفر على http://{host}:{port}")
                else:
                    print("❌ مفاتيح Bot API المحلي موجودة بس مش لاقي برنامج telegram-bot-api.")
                    ok = False
            elif config.local_api_enabled:
                print("❌ ناقص TELEGRAM_API_ID أو TELEGRAM_API_HASH لسيرفر Bot API المحلي.")
                ok = False
            else:
                print("✅ Bot API خارجي متظبط.")
    except ConfigError as exc:
        print(f"❌ {exc}")
        ok = False

    temp_dir = Path(tempfile.mkdtemp(prefix="audio-tag-bot-check-"))
    try:
        wav_path = temp_dir / "test.wav"
        mp3_path = temp_dir / "test.mp3"
        _write_test_wav(wav_path)
        info = probe_audio(wav_path)
        result = render_mp3(
            wav_path,
            mp3_path,
            info,
            "اختبار الاسم",
            "اختبار الفنان",
            album="اختبار الألبوم",
        )
        if (
            result.title == "اختبار الاسم"
            and result.artist == "اختبار الفنان"
            and result.album == "اختبار الألبوم"
        ):
            print(
                "✅ دورة التعديل الصوتي شغالة (WAV → MP3 مع كتابة الاسم والفنان والألبوم)."
            )
        else:
            print("❌ بيانات الملف الناتج غير مطابقة.")
            ok = False
    except Exception as exc:  # noqa: BLE001
        print(f"❌ فشل الاختبار الصوتي: {exc}")
        ok = False
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)

    if "--help" in argv or "-h" in argv:
        print(
            "بوت تليجرام لتعديل اسم المقطع الصوتي واسم الفنان.\n\n"
            "الاستخدام:\n"
            "  python bot.py          تشغيل البوت\n"
            "  python bot.py --check  فحص الإعدادات و ffmpeg\n\n"
            "الإعدادات: انسخ .env.example إلى .env وحط توكن البوت من @BotFather."
        )
        return 0
    if "--check" in argv:
        return run_check()

    load_dotenv_file(BASE_DIR / ".env")
    try:
        config = Config.from_env()
        ffmpeg_line = check_ffmpeg()
    except (ConfigError, AudioEditError) as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 1

    logger.info("تم تشغيل البوت | %s", ffmpeg_line)
    local_api_proc: subprocess.Popen[bytes] | None = None
    try:
        local_api_proc = ensure_local_bot_api(config)
        if local_api_proc is not None or (config.local_api_enabled and config.api_base):
            _verify_local_api_token(config)
        application = build_application(config)
        application.run_polling(
            allowed_updates=Update.ALL_TYPES,
            drop_pending_updates=True,
        )
    except ConfigError as exc:
        logger.error("%s", exc)
        print(f"❌ {exc}", file=sys.stderr)
        return 1
    finally:
        if local_api_proc is not None:
            stop_local_bot_api()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
