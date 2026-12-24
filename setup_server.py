#!/usr/bin/env python3
"""سيرفر محلي لإعداد وتشغيل بوت تعديل بيانات الملفات الصوتية.

بيشتغل على 127.0.0.1 فقط، بيعرض صفحة إعداد عربية، وبعد ما تحفظ التوكن
والـ ID بيشغّل البوت في الخلفية (systemd / launchd / Startup / عملية مستقلة).

مش محتاج أي مكتبات خارجية — Python Standard Library فقط.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import hmac
import json
import os
import platform
import plistlib
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import urlparse

PROJECT_DIR = Path(__file__).resolve().parent
ENV_PATH = PROJECT_DIR / ".env"
STATE_PATH = PROJECT_DIR / ".setup-state.json"
PID_PATH = PROJECT_DIR / ".bot.pid"
LOG_PATH = PROJECT_DIR / "bot.log"
BOT_SCRIPT = PROJECT_DIR / "bot.py"
WEB_DIR = PROJECT_DIR / "web"
BOT_API_DIR = PROJECT_DIR / "tools" / "telegram-bot-api"
BOT_API_DATA_DIR = PROJECT_DIR / ".bot-api-data"
BOT_API_LOG_PATH = PROJECT_DIR / ".bot-api.log"

BOT_API_BIN_REPO = "SwissCore92/telegram-bot-api-bin"
BOT_API_FALLBACK_TAG = "v10.3"

SYSTEMD_UNIT = "audio-tag-bot.service"
LAUNCHD_LABEL = "com.mostafayasser.audio-tag-bot"

TOKEN_RE = re.compile(r"^\d+:[A-Za-z0-9_-]{20,}$")
OWNER_RE = re.compile(r"^\d{4,20}$")
API_ID_RE = re.compile(r"^\d{4,12}$")
API_HASH_RE = re.compile(r"^[0-9a-fA-F]{32}$")

MAX_BODY_BYTES = 64 * 1024
DEFAULT_DOWNLOAD_MB = 0
DEFAULT_UPLOAD_MB = 0
DEFAULT_TTL_MINUTES = 60

_VERIFIED_TOKENS: dict[str, tuple[float, dict]] = {}
_IDENTITY_LOCK = threading.Lock()
_IDENTITY_ATTEMPT_AT = 0.0
_FFMPEG_CACHE: tuple[float, dict] | None = None


class SetupError(Exception):
    """خطأ واضح بالعربي بيتعرض للمستخدم في الصفحة."""


# ---------------------------------------------------------------------------
# إعدادات وملفات
# ---------------------------------------------------------------------------


def load_state() -> dict:
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(state: dict) -> None:
    tmp = STATE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    tmp.replace(STATE_PATH)


def _load_or_create_setup_token() -> str:
    """رمز ثابت للصفحة المحلية عبر إعادة التشغيل، عشان ما تقولش «انتهت الجلسة»."""
    state = load_state()
    tok = str(state.get("setup_token") or "").strip()
    if len(tok) >= 16:
        return tok
    tok = secrets.token_urlsafe(24)
    state["setup_token"] = tok
    try:
        save_state(state)
    except OSError:
        pass
    return tok


SETUP_TOKEN = _load_or_create_setup_token()


def read_env_file(path: Path | None = None) -> dict[str, str]:
    path = path or ENV_PATH
    values: dict[str, str] = {}
    try:
        content = path.read_text(encoding="utf-8-sig")
    except OSError:
        return values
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
            values[key] = value
    return values


def write_env_file(
    token: str,
    owner_id: str,
    max_download_mb: int,
    max_upload_mb: int,
    job_ttl_minutes: int,
    api_id: str = "",
    api_hash: str = "",
    api_port: int | None = None,
    *,
    use_local_api: bool = True,
    path: Path | None = None,
) -> None:
    path = path or ENV_PATH
    existing = read_env_file(path)
    port = api_port or local_api_port(path)

    managed_keys = {
        "TELEGRAM_BOT_TOKEN",
        "BOT_TOKEN",
        "OWNER_ID",
        "OWNER_IDS",
        "TELEGRAM_API_ID",
        "TELEGRAM_API_HASH",
        "TELEGRAM_API_BASE",
        "TELEGRAM_API_FILE_BASE",
        "BOT_API_PORT",
        "MAX_DOWNLOAD_MB",
        "MAX_UPLOAD_MB",
        "JOB_TTL_MINUTES",
    }
    extras = {k: v for k, v in existing.items() if k not in managed_keys}

    lines = [
        "# إعدادات بوت تعديل بيانات الملفات الصوتية",
        "# الملف ده اتعمل من صفحة الإعداد المحلية — متشاركوش مع حد.",
        "",
        f"TELEGRAM_BOT_TOKEN={token}",
        f"OWNER_ID={owner_id}",
        "",
    ]
    if use_local_api:
        lines.extend(
            [
                "# مفاتيح تطبيق تيليجرام (my.telegram.org) — بيشغّلوا سيرفر Bot API المحلي للملفات الكبيرة",
                f"TELEGRAM_API_ID={api_id}",
                f"TELEGRAM_API_HASH={api_hash}",
                f"BOT_API_PORT={port}",
                f"TELEGRAM_API_BASE=http://127.0.0.1:{port}/bot",
                f"TELEGRAM_API_FILE_BASE=http://127.0.0.1:{port}/file/bot",
                "",
            ]
        )
    else:
        lines.extend(
            [
                "# وضع Bot API السحابي (تم تخطي السيرفر المحلي مؤقتاً — الحدود تقريباً 20 ميجا استقبال / 50 ميجا إرسال)",
                "# تقدر ترجع في أي وقت لصفحة الإعداد وتفعّل الملفات الكبيرة (~2 جيجا).",
                "",
            ]
        )

    lines.extend(
        [
            f"MAX_DOWNLOAD_MB={max_download_mb}",
            f"MAX_UPLOAD_MB={max_upload_mb}",
            f"JOB_TTL_MINUTES={job_ttl_minutes}",
        ]
    )

    if extras:
        lines.append("")
        lines.append("# إعدادات مخصصة تم الحفاظ عليها")
        for key, value in sorted(extras.items()):
            lines.append(f"{key}={value}")

    content = "\n".join(lines) + "\n"
    tmp = path.with_suffix(".env.tmp")
    tmp.write_text(content, encoding="utf-8")
    if os.name != "nt":
        os.chmod(tmp, 0o600)
    tmp.replace(path)
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass


def mask_token(token: str) -> str:
    if not token:
        return ""
    prefix = token.split(":", 1)[0] if ":" in token else "••••"
    suffix = token[-4:] if len(token) >= 4 else ""
    return f"{prefix}:••••••••{suffix}"


def _env_int(values: dict[str, str], key: str, default: int, low: int, high: int) -> int:
    try:
        value = int((values.get(key) or "").strip())
    except ValueError:
        return default
    if value < low:
        return low
    if value > high:
        return high
    return value


def read_config() -> dict:
    values = read_env_file()
    token = (values.get("TELEGRAM_BOT_TOKEN") or values.get("BOT_TOKEN") or "").strip()
    owner_raw = (values.get("OWNER_ID") or values.get("OWNER_IDS") or "").strip()
    owners: list[int] = []
    for part in re.split(r"[\s,;]+", owner_raw):
        if part.isdigit():
            owners.append(int(part))
    valid_token = bool(TOKEN_RE.fullmatch(token))
    api_id = (values.get("TELEGRAM_API_ID") or "").strip()
    api_hash = (values.get("TELEGRAM_API_HASH") or "").strip()
    api_base = (values.get("TELEGRAM_API_BASE") or "").strip()
    api_file_base = (values.get("TELEGRAM_API_FILE_BASE") or "").strip()
    local_api_configured = bool(
        API_ID_RE.fullmatch(api_id)
        and API_HASH_RE.fullmatch(api_hash)
        and api_base.startswith(("http://127.0.0.1:", "http://localhost:"))
    )
    return {
        "token": token,
        "token_valid": valid_token,
        "token_masked": mask_token(token) if token else "",
        "owner_ids": owners,
        "owner_raw": owner_raw,
        "configured": bool(valid_token and owners),
        "api_id": api_id,
        "api_hash": api_hash,
        "api_hash_masked": mask_secret(api_hash),
        "api_base": api_base,
        "api_file_base": api_file_base,
        "local_api_configured": local_api_configured,
        "large_files_ready": bool(local_api_configured),
        "max_download_mb": _env_int(values, "MAX_DOWNLOAD_MB", DEFAULT_DOWNLOAD_MB, 0, 100000),
        "max_upload_mb": _env_int(values, "MAX_UPLOAD_MB", DEFAULT_UPLOAD_MB, 0, 100000),
        "job_ttl_minutes": _env_int(values, "JOB_TTL_MINUTES", DEFAULT_TTL_MINUTES, 1, 10080),
    }


def mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 6:
        return "••••••"
    return f"{value[:4]}••••••••{value[-4:]}"


def local_api_port(env_path: Path | None = None) -> int:
    """يقرأ البورت بالترتيب: متغير البيئة، ثم BOT_API_PORT في .env، ثم من TELEGRAM_API_BASE، ثم 8081."""
    env_port = (os.getenv("BOT_API_PORT") or "").strip()
    if env_port.isdigit():
        num = int(env_port)
        if 1024 <= num <= 65535:
            return num

    values = read_env_file(env_path)
    file_port = (values.get("BOT_API_PORT") or "").strip()
    if file_port.isdigit():
        num = int(file_port)
        if 1024 <= num <= 65535:
            return num

    api_base = (values.get("TELEGRAM_API_BASE") or "").strip()
    if api_base:
        parsed = urlparse(api_base)
        if parsed.port and 1024 <= parsed.port <= 65535:
            return parsed.port
    return 8081


def _port_is_open(port: int, timeout: float = 0.35) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def pick_available_local_api_port(preferred: int | None = None) -> int:
    """يرجع البورت المفضّل لو فاضي، أو يختار أول بورت فاضي بين 8081 و8120."""
    base = preferred or local_api_port()
    candidates = [base, *(p for p in range(8081, 8121) if p != base)]
    for candidate in candidates:
        if candidate < 1024 or candidate > 65535:
            continue
        if _port_is_open(candidate):
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", candidate))
            except OSError:
                continue
            return candidate
    raise SetupError("مش لاقي بورت فاضي لسيرفر Bot API المحلي (8081–8120). اقفل برنامجاً أو حدد BOT_API_PORT.")


def parse_positive_int(value: object, label: str, low: int, high: int) -> int:
    if isinstance(value, bool) or value is None:
        raise SetupError(f"{label} لازم تكون رقم بين {low} و {high}.")
    text = str(value).strip()
    if not re.fullmatch(r"\d+", text):
        raise SetupError(f"{label} لازم تكون رقم صحيح بين {low} و {high}.")
    number = int(text)
    if number < low or number > high:
        raise SetupError(f"{label} لازم تكون بين {low} و {high}.")
    return number


def validate_owner_id(value: object) -> str:
    raw = str(value if value is not None else "").strip()
    if not raw:
        raise SetupError("حط الـ ID بتاعك على تيليجرام عشان البوت يشتغل ليك انت بس.")
    parts = [p for p in re.split(r"[\s,;]+", raw) if p]
    if not parts:
        raise SetupError("حط الـ ID بتاعك على تيليجرام عشان البوت يشتغل ليك انت بس.")
    unique_ids: list[str] = []
    for part in parts:
        if not OWNER_RE.fullmatch(part):
            raise SetupError(
                "الـ ID لازم يكون أرقام فقط (زي 123456789). "
                "تقدر تحط أكتر من ID مفصولين بفاصلة."
            )
        if part not in unique_ids:
            unique_ids.append(part)
    return ", ".join(unique_ids)


def validate_token_format(value: object) -> str:
    token = str(value if value is not None else "").strip()
    if not token:
        raise SetupError("حط توكن البوت اللي أخدته من @BotFather.")
    if not TOKEN_RE.fullmatch(token):
        raise SetupError(
            "شكل التوكن مش صحيح. انسخه كامل من @BotFather بالشكل: أرقام:حروف وأرقام."
        )
    return token


def validate_api_id(value: object) -> str:
    text = str(value if value is not None else "").strip()
    if not text:
        raise SetupError("حط الـ api_id من my.telegram.org (خطوة الملفات الكبيرة).")
    if not API_ID_RE.fullmatch(text):
        raise SetupError("الـ api_id لازم يكون أرقام فقط (زي 1234567). انسخه من my.telegram.org.")
    return text


def validate_api_hash(value: object) -> str:
    text = str(value if value is not None else "").strip()
    if not text:
        raise SetupError("حط الـ api_hash من my.telegram.org (خطوة الملفات الكبيرة).")
    if not API_HASH_RE.fullmatch(text):
        raise SetupError("الـ api_hash لازم يكون 32 حرف/رقم (hex). انسخه كامل من my.telegram.org.")
    return text


# ---------------------------------------------------------------------------
# التحقق من التوكن عبر Telegram
# ---------------------------------------------------------------------------


def telegram_get_me(token: str, timeout: float = 15.0) -> dict:
    # نتحقق مباشرة عبر سيرفر تيليجرام السحابي حتى لا يتأثر الفحص بسيرفر محلي لم يبدأ بعد.
    url = f"https://api.telegram.org/bot{token}/getMe"
    request = urlrequest.Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "audio-tag-bot-setup"},
    )
    try:
        with urlrequest.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8", errors="replace"))
    except urlerror.HTTPError as exc:
        detail = ""
        try:
            body = json.loads(exc.read().decode("utf-8", errors="replace"))
            detail = str(body.get("description") or "")
        except Exception:  # noqa: BLE001
            pass
        if exc.code in (401, 404):
            raise SetupError(
                "تيليجرام رفض التوكن ده. اتأكد إنك نسخته كامل من @BotFather وجرّب تاني."
            ) from exc
        raise SetupError(
            f"تيليجرام رد بخطأ ({exc.code}){(': ' + detail) if detail else ''}. جرّب تاني بعد شوية."
        ) from exc
    except (urlerror.URLError, TimeoutError, OSError) as exc:
        raise SetupError(
            "مش قادر أوصل لتيليجرام. اتأكد إن النت شغال وجرّب تاني."
        ) from exc
    except ValueError as exc:
        raise SetupError("رد تيليجرام مش مفهوم. جرّب تاني.") from exc

    if not isinstance(payload, dict) or not payload.get("ok"):
        raise SetupError("تيليجرام رفض التوكن. اتأكد إنه صحيح وجرّب تاني.")
    result = payload.get("result") or {}
    if not isinstance(result, dict) or not result.get("username"):
        raise SetupError("مش قادر أقرأ بيانات البوت من تيليجرام. جرّب تاني.")
    return {
        "id": result.get("id"),
        "username": str(result.get("username") or ""),
        "first_name": str(result.get("first_name") or ""),
    }


def verify_token(token: str, *, force: bool = False) -> dict:
    token = validate_token_format(token)
    now = time.time()
    cached = _VERIFIED_TOKENS.get(token)
    if cached and not force and now - cached[0] < 300:
        return cached[1]
    info = telegram_get_me(token)
    _VERIFIED_TOKENS[token] = (now, info)
    return info


def _ensure_bot_identity() -> tuple[str, str]:
    """يرجع (username, first_name) من الحالة، ولو ناقصين يجيبهم من تيليجرام مرة واحدة."""
    state = load_state()
    username = str(state.get("bot_username") or "")
    first_name = str(state.get("bot_name") or "")
    if username:
        return username, first_name

    config = read_config()
    if not config["configured"] or not config["token_valid"]:
        return "", ""

    global _IDENTITY_ATTEMPT_AT
    with _IDENTITY_LOCK:
        now = time.time()
        if now - _IDENTITY_ATTEMPT_AT < 20:
            return "", ""
        _IDENTITY_ATTEMPT_AT = now
        try:
            info = telegram_get_me(config["token"], timeout=6.0)
        except SetupError:
            return "", ""
        state = load_state()
        state["bot_username"] = info["username"]
        state["bot_name"] = info["first_name"]
        save_state(state)
        return info["username"], info["first_name"]


# ---------------------------------------------------------------------------
# ffmpeg
# ---------------------------------------------------------------------------


def check_ffmpeg() -> dict:
    global _FFMPEG_CACHE
    now = time.time()
    if _FFMPEG_CACHE and now - _FFMPEG_CACHE[0] < 30:
        return _FFMPEG_CACHE[1]

    exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    os_candidates: list[str] = []
    if os.name == "nt":
        local_app_data = os.getenv("LOCALAPPDATA") or ""
        if local_app_data:
            os_candidates.append(str(Path(local_app_data) / "Microsoft" / "WinGet" / "Links" / exe))
        os_candidates.extend(
            [
                str(Path.home() / "scoop" / "shims" / exe),
                r"C:\ffmpeg\bin\ffmpeg.exe",
                r"C:\ProgramData\chocolatey\bin\ffmpeg.exe",
            ]
        )
    else:
        os_candidates.extend(
            [
                str(Path.home() / ".local" / "bin" / "ffmpeg"),
                "/opt/homebrew/bin/ffmpeg",
                "/opt/homebrew/opt/ffmpeg/bin/ffmpeg",
                "/usr/local/bin/ffmpeg",
                "/usr/bin/ffmpeg",
            ]
        )
    candidates = [
        os.getenv("FFMPEG_BIN"),
        shutil.which("ffmpeg"),
        str(PROJECT_DIR / "tools" / "ffmpeg" / "bin" / exe),
        str(PROJECT_DIR / "tools" / "ffmpeg" / exe),
        str(PROJECT_DIR / exe),
        *os_candidates,
    ]
    ffmpeg = ""
    for candidate in candidates:
        if candidate and Path(candidate).is_file() and (os.name == "nt" or os.access(candidate, os.X_OK)):
            ffmpeg = candidate
            break
    if not ffmpeg:
        result = {
            "ok": False,
            "error": "مش لاقي ffmpeg. شغّل أمر التثبيت تاني أو ثبّته يدوياً.",
        }
        _FFMPEG_CACHE = (now, result)
        return result

    try:
        version = subprocess.run(
            [ffmpeg, "-hide_banner", "-version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
        encoders = subprocess.run(
            [ffmpeg, "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        result = {"ok": False, "error": f"ffmpeg موجود بس مش شغال: {exc}"}
        _FFMPEG_CACHE = (now, result)
        return result

    if version.returncode != 0:
        result = {"ok": False, "error": "ffmpeg موجود لكن مش شغال بشكل سليم."}
    elif "libmp3lame" not in (encoders.stdout or ""):
        result = {"ok": False, "error": "نسخة ffmpeg الموجودة مفيهاش محوّل MP3 (libmp3lame)."}
    else:
        first_line = (version.stdout or "ffmpeg").splitlines()[0]
        result = {"ok": True, "detail": first_line, "path": ffmpeg}
    _FFMPEG_CACHE = (now, result)
    return result



# ---------------------------------------------------------------------------
# سيرفر Telegram Bot API المحلي (الملفات الكبيرة)
# ---------------------------------------------------------------------------


def bot_api_binary_path() -> Path | None:
    exe = "telegram-bot-api.exe" if os.name == "nt" else "telegram-bot-api"
    candidates = [
        (os.getenv("TELEGRAM_BOT_API_BIN") or "").strip(),
        str(BOT_API_DIR / exe),
        str(BOT_API_DIR / "bin" / exe),
        str(BOT_API_DIR / "telegram-bot-api" / exe),
        shutil.which(exe) or "",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return Path(candidate)
    return None


def local_api_running() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", local_api_port()), timeout=0.35):
            return True
    except OSError:
        return False


def _bot_api_asset_platform() -> tuple[str, str] | None:
    system = platform.system().lower()
    os_name = {"linux": "linux", "darwin": "macos", "windows": "windows"}.get(system)
    machine = platform.machine().lower()
    if machine in ("x86_64", "amd64", "x64"):
        arch = "amd64"
    elif machine in ("aarch64", "arm64"):
        arch = "arm64"
    else:
        return None
    if os_name is None:
        return None
    if os_name == "windows" and arch != "amd64":
        return None
    return os_name, arch


def _bot_api_latest_tag() -> str:
    url = f"https://github.com/{BOT_API_BIN_REPO}/releases/latest"
    try:
        request = urlrequest.Request(url, headers={"User-Agent": "audio-tag-bot-setup"}, method="HEAD")
        with urlrequest.urlopen(request, timeout=15) as response:
            final_url = response.geturl()
        match = re.search(r"/tag/([^/?#]+)", final_url)
        if match:
            return match.group(1)
    except Exception:  # noqa: BLE001
        pass
    return BOT_API_FALLBACK_TAG


def _download_file(url: str, dest: Path, timeout: float = 240.0) -> None:
    request = urlrequest.Request(url, headers={"User-Agent": "audio-tag-bot-setup"})
    with urlrequest.urlopen(request, timeout=timeout) as response, dest.open("wb") as handle:
        shutil.copyfileobj(response, handle, length=1024 * 256)


def _sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_bot_api_binary() -> Path:
    """يرجع مسار telegram-bot-api، وينزّله من SwissCore92/telegram-bot-api-bin لو مش موجود."""
    existing = bot_api_binary_path()
    if existing is not None:
        return existing

    target_platform = _bot_api_asset_platform()
    if target_platform is None:
        raise SetupError(
            "نظامك مش مدعوم تلقائياً لسيرفر Bot API المحلي. ثبّت telegram-bot-api يدوياً وجرّب تاني."
        )
    os_name, arch = target_platform
    tag = _bot_api_latest_tag()
    ext = "zip" if os_name == "windows" else "tar.gz"
    asset = f"telegram-bot-api-{tag}-{os_name}-{arch}.{ext}"
    url = f"https://github.com/{BOT_API_BIN_REPO}/releases/download/{tag}/{asset}"

    BOT_API_DIR.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="tba-dl-") as tmp_name:
        tmp = Path(tmp_name)
        archive = tmp / asset
        try:
            _download_file(url, archive)
        except Exception as exc:  # noqa: BLE001
            raise SetupError(
                f"تعذر تنزيل سيرفر Bot API المحلي (الملفات الكبيرة). اتأكد من النت وجرّب تاني: {exc}"
            ) from exc

        try:
            sha_file = tmp / (asset + ".sha256")
            _download_file(url + ".sha256", sha_file, timeout=30)
            expected = sha_file.read_text(encoding="utf-8", errors="replace").strip().split()[0].lower()
            if expected and expected != _sha256_of(archive):
                raise SetupError("ملف سيرفر Bot API المحلي نزل ناقص. جرّب تاني.")
        except SetupError:
            raise
        except Exception:  # noqa: BLE001
            pass

        extract_dir = tmp / "extract"
        extract_dir.mkdir()
        try:
            if ext == "zip":
                with zipfile.ZipFile(archive) as zf:
                    zf.extractall(extract_dir)
            else:
                with tarfile.open(archive, "r:gz") as tf:
                    try:
                        tf.extractall(extract_dir, filter="data")
                    except TypeError:
                        tf.extractall(extract_dir)
        except Exception as exc:  # noqa: BLE001
            raise SetupError(f"تعذر فك ملف سيرفر Bot API المحلي: {exc}") from exc

        exe_name = "telegram-bot-api.exe" if os_name == "windows" else "telegram-bot-api"
        matches = list(extract_dir.rglob(exe_name))
        if not matches:
            raise SetupError("ملف سيرفر Bot API المحلي مش موجود جوه الأرشيف اللي نزل.")
        if os_name == "windows":
            for item in extract_dir.rglob("*"):
                if item.is_file():
                    shutil.copy2(item, BOT_API_DIR / item.name)
        else:
            target = BOT_API_DIR / "telegram-bot-api"
            shutil.copy2(matches[0], target)
            try:
                target.chmod(0o755)
            except OSError:
                pass
            license_file = next(iter(extract_dir.rglob("LICENSE*")), None)
            if license_file is not None and license_file.is_file():
                shutil.copy2(license_file, BOT_API_DIR / license_file.name)

    result = bot_api_binary_path()
    if result is None:
        raise SetupError("تعذر تجهيز سيرفر Bot API المحلي بعد التنزيل.")
    return result


def bot_api_log_tail(lines: int = 30) -> list[str]:
    try:
        content = BOT_API_LOG_PATH.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return content.splitlines()[-lines:]


def _local_api_get_me(port: int, token: str, timeout: float = 10.0) -> tuple[int, dict]:
    url = f"http://127.0.0.1:{port}/bot{token}/getMe"
    request = urlrequest.Request(url, headers={"Accept": "application/json", "User-Agent": "audio-tag-bot-setup"})
    try:
        with urlrequest.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8", errors="replace"))
            return 200, payload if isinstance(payload, dict) else {}
    except urlerror.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8", errors="replace"))
        except Exception:  # noqa: BLE001
            payload = {}
        return exc.code, payload if isinstance(payload, dict) else {}


def probe_local_bot_api(api_id: str, api_hash: str, token: str, port: int | None = None) -> int:
    """يشغّل سيرفر Bot API المحلي لحظياً ويتأكد إن المفاتيح والتوكن شغالين. يرجع البورت المستخدم."""
    port = port or local_api_port()
    spawned: subprocess.Popen[bytes] | None = None

    if _port_is_open(port):
        # لو البورت مشغول ببرنامج تاني غير سيرفر Bot API، نختار بورت حر تلقائياً.
        try:
            code, payload = _local_api_get_me(port, token, timeout=5)
            if code != 200 or not payload.get("ok"):
                port = pick_available_local_api_port(port)
        except Exception:  # noqa: BLE001
            port = pick_available_local_api_port(port)

    if not _port_is_open(port):
        binary = ensure_bot_api_binary()
        BOT_API_DATA_DIR.mkdir(parents=True, exist_ok=True)
        cmd = [
            str(binary),
            f"--api-id={api_id}",
            f"--api-hash={api_hash}",
            "--local",
            f"--http-port={port}",
            "--http-ip-address=127.0.0.1",
            f"--dir={BOT_API_DATA_DIR}",
        ]
        env = os.environ.copy()
        env["TELEGRAM_API_ID"] = api_id
        env["TELEGRAM_API_HASH"] = api_hash
        try:
            with BOT_API_LOG_PATH.open("ab") as log_file:
                spawned = subprocess.Popen(
                    cmd,
                    cwd=str(PROJECT_DIR),
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                )
        except OSError as exc:
            raise SetupError(f"تعذر تشغيل سيرفر Bot API المحلي: {exc}") from exc

        deadline = time.time() + 20
        while time.time() < deadline:
            if spawned.poll() is not None:
                tail = " | ".join(bot_api_log_tail(4))
                raise SetupError(
                    f"سيرفر Bot API المحلي قفل فوراً (كود {spawned.returncode})."
                    + (f" {tail}" if tail else "")
                )
            if _port_is_open(port):
                break
            time.sleep(0.2)
        else:
            spawned.terminate()
            raise SetupError("سيرفر Bot API المحلي مش استجاب. جرّب تاني.")

    try:
        deadline = time.time() + 35
        last_error = ""
        while time.time() < deadline:
            if spawned is not None and spawned.poll() is not None:
                tail = " | ".join(bot_api_log_tail(4))
                raise SetupError(
                    f"سيرفر Bot API المحلي قفل (كود {spawned.returncode})."
                    + (f" {tail}" if tail else "")
                )
            try:
                code, payload = _local_api_get_me(port, token, timeout=10)
            except (urlerror.URLError, TimeoutError, OSError, ValueError) as exc:
                last_error = str(exc)
                time.sleep(0.7)
                continue
            if code == 200 and payload.get("ok"):
                return port
            if code in (401, 403):
                raise SetupError(
                    "تيليجرام رفض التوكن أو مفاتيح api_id / api_hash. "
                    "راجع التوكن من @BotFather والمفاتيح من my.telegram.org وجرّب تاني."
                )
            if code == 404:
                raise SetupError(
                    f"البورت {port} مشغول ببرنامج تاني مش سيرفر Bot API. اقفله أو غيّر البورت وجرّب تاني."
                )
            last_error = f"HTTP {code}: {payload.get('description') or ''}".strip()
            time.sleep(0.7)
        raise SetupError(
            "سيرفر Bot API المحلي مش قادر يوصل لتيليجرام."
            + (f" ({last_error})" if last_error else " اتأكد من النت وجرّب تاني.")
        )
    finally:
        if spawned is not None and spawned.poll() is None:
            with contextlib.suppress(OSError):
                spawned.terminate()
            try:
                spawned.wait(timeout=6)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(OSError):
                    spawned.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    spawned.wait(timeout=3)


# ---------------------------------------------------------------------------
# إدارة تشغيل البوت (systemd / launchd / Startup / عملية مستقلة)
# ---------------------------------------------------------------------------


def venv_python() -> Path:
    if os.name == "nt":
        candidate = PROJECT_DIR / ".venv" / "Scripts" / "python.exe"
    else:
        candidate = PROJECT_DIR / ".venv" / "bin" / "python"
    return candidate if candidate.is_file() else Path(sys.executable)


def _windows_pythonw() -> Path:
    candidate = PROJECT_DIR / ".venv" / "Scripts" / "pythonw.exe"
    if candidate.is_file():
        return candidate
    return venv_python()


def _run(cmd: list[str], timeout: float = 20.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def _read_pid() -> int | None:
    try:
        value = int(PID_PATH.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    return value if value > 0 else None


def _pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    if os.name == "nt":
        try:
            import ctypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return code.value == STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _append_log_note(text: str) -> None:
    try:
        with LOG_PATH.open("a", encoding="utf-8") as log_file:
            log_file.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] [setup] {text}\n")
    except OSError:
        pass


def _systemd_unit_path() -> Path:
    base = Path(os.getenv("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    return base / "systemd" / "user" / SYSTEMD_UNIT


def _systemd_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return f'"{escaped}"'


def _systemd_user_available() -> bool:
    if sys.platform != "linux" or not shutil.which("systemctl"):
        return False
    try:
        result = _run(["systemctl", "--user", "show-environment"], timeout=6)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _write_systemd_unit() -> Path:
    unit_path = _systemd_unit_path()
    unit_path.parent.mkdir(parents=True, exist_ok=True)
    python_exe = str(venv_python())
    script = str(BOT_SCRIPT)
    content = (
        "[Unit]\n"
        "Description=Audio Tag Bot (Arabic Telegram audio metadata bot)\n"
        "After=network-online.target\n"
        "Wants=network-online.target\n\n"
        "[Service]\n"
        "Type=simple\n"
        f"WorkingDirectory={_systemd_quote(str(PROJECT_DIR))}\n"
        f"ExecStart={_systemd_quote(python_exe)} {_systemd_quote(script)}\n"
        f"Environment={_systemd_quote(f'BOT_LOG_FILE={LOG_PATH}')} "
        f"{_systemd_quote('PYTHONUNBUFFERED=1')}\n"
        "Restart=always\n"
        "RestartSec=5\n\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    )
    unit_path.write_text(content, encoding="utf-8")
    return unit_path


def _start_systemd() -> tuple[bool, str]:
    if not _systemd_user_available():
        return False, "systemd user session غير متاح"
    try:
        _write_systemd_unit()
        for args in (
            ["systemctl", "--user", "daemon-reload"],
            ["systemctl", "--user", "enable", SYSTEMD_UNIT],
            ["systemctl", "--user", "restart", SYSTEMD_UNIT],
        ):
            result = _run(args, timeout=25)
            if result.returncode != 0:
                return False, (result.stderr or result.stdout or "systemctl failed").strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    return True, ""


def _stop_systemd() -> None:
    if shutil.which("systemctl"):
        try:
            _run(["systemctl", "--user", "stop", SYSTEMD_UNIT], timeout=20)
        except (OSError, subprocess.SubprocessError):
            pass


def _systemd_running() -> bool:
    if not shutil.which("systemctl"):
        return False
    try:
        result = _run(["systemctl", "--user", "is-active", SYSTEMD_UNIT], timeout=8)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.stdout.strip() == "active"


def _launchd_plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"


def _write_launchd_plist() -> Path:
    plist_path = _launchd_plist_path()
    plist_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "Label": LAUNCHD_LABEL,
        "ProgramArguments": [str(venv_python()), str(BOT_SCRIPT)],
        "WorkingDirectory": str(PROJECT_DIR),
        "EnvironmentVariables": {
            "BOT_LOG_FILE": str(LOG_PATH),
            "PYTHONUNBUFFERED": "1",
            "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        },
        "RunAtLoad": True,
        "KeepAlive": True,
        "StandardOutPath": str(LOG_PATH),
        "StandardErrorPath": str(LOG_PATH),
    }
    with plist_path.open("wb") as handle:
        plistlib.dump(payload, handle)
    return plist_path


def _launchd_domain() -> str:
    return f"gui/{os.getuid()}"


def _start_launchd() -> tuple[bool, str]:
    if sys.platform != "darwin" or not shutil.which("launchctl"):
        return False, "launchctl غير متاح"
    try:
        plist_path = _write_launchd_plist()
        domain = _launchd_domain()
        _run(["launchctl", "bootout", f"{domain}/{LAUNCHD_LABEL}"], timeout=15)
        result = _run(["launchctl", "bootstrap", domain, str(plist_path)], timeout=20)
        if result.returncode != 0:
            # بعض إصدارات macOS القديمة لسه بتستخدم load -w.
            fallback = _run(["launchctl", "load", "-w", str(plist_path)], timeout=20)
            if fallback.returncode != 0:
                return False, (result.stderr or fallback.stderr or "launchctl failed").strip()
            return True, ""
        _run(["launchctl", "enable", f"{domain}/{LAUNCHD_LABEL}"], timeout=10)
        _run(["launchctl", "kickstart", "-k", f"{domain}/{LAUNCHD_LABEL}"], timeout=15)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    return True, ""


def _stop_launchd() -> None:
    if shutil.which("launchctl"):
        try:
            _run(["launchctl", "bootout", f"{_launchd_domain()}/{LAUNCHD_LABEL}"], timeout=15)
        except (OSError, subprocess.SubprocessError):
            pass


def _launchd_running() -> bool:
    if sys.platform != "darwin" or not shutil.which("launchctl"):
        return False
    try:
        result = _run(["launchctl", "print", f"{_launchd_domain()}/{LAUNCHD_LABEL}"], timeout=8)
    except (OSError, subprocess.SubprocessError):
        return False
    if result.returncode != 0:
        return False
    output = result.stdout or ""
    if "state = running" in output or "pid = " in output:
        return True
    # لو الخدمة بتعيد التشغيل بسرعة، اعتبرها شغالة طول ما هي محمّلة بـ KeepAlive.
    return "state = waiting" in output or "state = spawn scheduled" in output


def _windows_startup_vbs_path() -> Path:
    appdata = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    return appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "AudioTagBot.vbs"


def _vbs_escape(value: str) -> str:
    return value.replace('"', '""')


def _write_windows_startup() -> Path:
    vbs_path = _windows_startup_vbs_path()
    vbs_path.parent.mkdir(parents=True, exist_ok=True)
    pythonw = _vbs_escape(str(_windows_pythonw()))
    project_dir = _vbs_escape(str(PROJECT_DIR))
    log_path = _vbs_escape(str(LOG_PATH))
    bot_script = _vbs_escape(str(BOT_SCRIPT))
    script_content = (
        'Set sh = CreateObject("WScript.Shell")\r\n'
        f'sh.CurrentDirectory = "{project_dir}"\r\n'
        f'sh.Environment("PROCESS")("BOT_LOG_FILE") = "{log_path}"\r\n'
        f'sh.Run """{pythonw}"" ""{bot_script}""", 0, False\r\n'
    )
    # UTF-16 LE مع BOM عشان WScript يقرأ المسارات العربية بشكل صحيح.
    vbs_path.write_bytes(b"\xff\xfe" + script_content.encode("utf-16-le"))
    return vbs_path


def _start_process() -> tuple[bool, str]:
    _stop_process()
    env = os.environ.copy()
    env["BOT_LOG_FILE"] = str(LOG_PATH)
    env["PYTHONUNBUFFERED"] = "1"
    popen_kwargs: dict = {
        "cwd": str(PROJECT_DIR),
        "env": env,
        "stdin": subprocess.DEVNULL,
    }
    if os.name == "nt":
        flags = 0
        flags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        flags |= getattr(subprocess, "DETACHED_PROCESS", 0)
        flags |= getattr(subprocess, "CREATE_NO_WINDOW", 0)
        popen_kwargs["creationflags"] = flags
    else:
        popen_kwargs["start_new_session"] = True

    try:
        with LOG_PATH.open("ab") as log_file:
            popen_kwargs["stdout"] = log_file
            popen_kwargs["stderr"] = subprocess.STDOUT
            proc = subprocess.Popen([str(venv_python()), str(BOT_SCRIPT)], **popen_kwargs)
    except OSError as exc:
        return False, f"تعذر تشغيل البوت: {exc}"

    PID_PATH.write_text(str(proc.pid), encoding="utf-8")
    time.sleep(0.9)
    if proc.poll() is not None:
        _append_log_note(f"البوت قفل فوراً بكود {proc.returncode}.")
        return False, "البوت قفل فوراً بعد التشغيل. راجع سجل التشغيل."
    return True, ""


def _stop_process() -> None:
    pid = _read_pid()
    if pid and _pid_alive(pid):
        if os.name == "nt":
            try:
                _run(["taskkill", "/PID", str(pid), "/T", "/F"], timeout=15)
            except (OSError, subprocess.SubprocessError):
                pass
        else:
            try:
                try:
                    os.killpg(pid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError, OSError):
                    os.kill(pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError, OSError):
                pass
            deadline = time.time() + 4
            while time.time() < deadline and _pid_alive(pid):
                time.sleep(0.15)
            if _pid_alive(pid):
                try:
                    try:
                        os.killpg(pid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError, OSError):
                        os.kill(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    pass
    try:
        PID_PATH.unlink(missing_ok=True)
    except OSError:
        pass


def _default_mode() -> str:
    if os.name == "nt":
        return "startup"
    if sys.platform == "darwin":
        return "launchd" if _launchd_plist_path().exists() else "process"
    if _systemd_unit_path().exists():
        return "systemd"
    return "process"


def current_service_mode() -> str:
    state = load_state()
    mode = state.get("service_mode")
    if mode in ("systemd", "launchd", "startup", "process"):
        return str(mode)
    return _default_mode()


def _is_running(mode: str) -> bool:
    if mode == "systemd":
        return _systemd_running()
    if mode == "launchd":
        return _launchd_running()
    return _pid_alive(_read_pid())


def tail_log(lines: int = 80) -> list[str]:
    lines = max(1, min(int(lines), 400))
    try:
        content = LOG_PATH.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return content.splitlines()[-lines:]


def start_service() -> dict:
    """يشغّل البوت بأفضل طريقة متاحة على النظام ويرجع النتيجة والحالة."""
    if not read_config()["configured"]:
        return {"ok": False, "error": "احفظ التوكن والـ ID الأول قبل التشغيل."}

    errors: list[str] = []
    mode = ""
    ok = False

    if os.name == "nt":
        try:
            _write_windows_startup()
        except OSError as exc:
            errors.append(f"تعذر تجهيز التشغيل التلقائي: {exc}")
        ok, err = _start_process()
        if not ok:
            errors.append(err)
        mode = "startup" if ok else "process"
    elif sys.platform == "darwin":
        ok, err = _start_launchd()
        if ok:
            mode = "launchd"
        else:
            if err:
                errors.append(err)
            ok, err = _start_process()
            if ok:
                mode = "process"
            else:
                errors.append(err)
    else:
        ok, err = _start_systemd()
        if ok:
            mode = "systemd"
        else:
            if err:
                errors.append(err)
            ok, err = _start_process()
            if ok:
                mode = "process"
            else:
                errors.append(err)

    if ok:
        state = load_state()
        state["service_mode"] = mode
        save_state(state)
        time.sleep(1.1)
        running = _is_running(mode)
        if not running:
            logs = tail_log(20)
            hint = logs[-1] if logs else ""
            message = "البوت اتحفظ بس وقف فوراً بعد التشغيل."
            if hint:
                message += f" آخر رسالة في السجل: {hint}"
            return {
                "ok": False,
                "error": message,
                "service_mode": mode,
                "status": get_status(),
                "log_tail": logs,
            }
        return {"ok": True, "status": get_status(), "service_mode": mode}

    return {
        "ok": False,
        "error": "تعذر تشغيل البوت. " + (" | ".join(e for e in errors if e) or "راجع السجل."),
        "status": get_status(),
        "log_tail": tail_log(20),
    }


def stop_service() -> dict:
    mode = current_service_mode()
    if mode == "systemd":
        _stop_systemd()
    elif mode == "launchd":
        _stop_launchd()
    else:
        _stop_process()
    time.sleep(0.4)
    return {"ok": True, "status": get_status()}


def get_status() -> dict:
    config = read_config()
    state = load_state()
    mode = current_service_mode()
    running = config["configured"] and _is_running(mode)
    username = str(state.get("bot_username") or "")
    bot_name = str(state.get("bot_name") or "")
    if config["configured"] and not username:
        fetched_username, fetched_name = _ensure_bot_identity()
        if fetched_username:
            username, bot_name = fetched_username, fetched_name
            state = load_state()
    api_binary = bot_api_binary_path()
    api_running = local_api_running()
    return {
        "ok": True,
        "platform": "windows" if os.name == "nt" else ("macos" if sys.platform == "darwin" else "linux"),
        "python_version": sys.version.split()[0],
        "project_dir": str(PROJECT_DIR),
        "configured": config["configured"],
        "token_valid": config["token_valid"],
        "token_masked": config["token_masked"],
        "owner_ids": config["owner_ids"],
        "api_id": config["api_id"],
        "api_hash_masked": config["api_hash_masked"],
        "local_api_configured": config["local_api_configured"],
        "cloud_mode": bool(config["configured"] and not config["local_api_configured"]),
        "local_api_port": local_api_port(),
        "local_api_binary_ready": api_binary is not None,
        "local_api_binary_path": str(api_binary) if api_binary else "",
        "local_api_running": api_running,
        "large_files_ready": bool(config["local_api_configured"] and api_binary is not None),
        "max_download_mb": config["max_download_mb"],
        "max_upload_mb": config["max_upload_mb"],
        "job_ttl_minutes": config["job_ttl_minutes"],
        "bot_username": username,
        "bot_name": bot_name,
        "bot_url": f"https://t.me/{username}" if username else "",
        "running": running,
        "service_mode": mode,
        "service_label": {
            "systemd": "خدمة systemd (تشتغل تلقائياً مع الجهاز)",
            "launchd": "خدمة launchd (تشتغل تلقائياً مع الجهاز)",
            "startup": "تشغيل تلقائي مع Windows",
            "process": "تشغيل في الخلفية (مؤقت لحد إعادة التشغيل)",
        }.get(mode, mode),
        "autostart": mode in ("systemd", "launchd", "startup"),
        "ffmpeg": check_ffmpeg(),
        "log_tail": tail_log(80),
        "bot_api_log_tail": bot_api_log_tail(20),
    }


# ---------------------------------------------------------------------------
# HTTP API
# ---------------------------------------------------------------------------


def _static_path(url_path: str) -> Path | None:
    """يحوّل مسار /assets/... لملف آمن جوه web/assets فقط."""
    if not url_path.startswith("/assets/"):
        return None
    relative = url_path[len("/assets/") :]
    if not relative or ".." in relative or "\\" in relative or relative.startswith("/"):
        return None
    candidate = (WEB_DIR / "assets" / relative).resolve()
    assets_root = (WEB_DIR / "assets").resolve()
    try:
        candidate.relative_to(assets_root)
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


CONTENT_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
}


class SetupHandler(BaseHTTPRequestHandler):
    server_version = "AudioTagSetup/1.0"
    protocol_version = "HTTP/1.1"

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:  # noqa: A002
        if code == 501:
            self._send_json({"ok": False, "error": f"طلب غير صالح أو غير مدعوم ({message or '501'})."}, status=400)
            return
        super().send_error(code, message, explain)

    # ---- helpers ----

    def _common_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self'; "
            "font-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'",
        )
        # مهم جداً: نقفل الاتصال بعد كل رد عشان ما يحصلش تضارب بين جسم POST وطلب GET اللي بعده.
        self.send_header("Connection", "close")
        self.close_connection = True

    def _send_bytes(
        self,
        body: bytes,
        *,
        status: int = 200,
        content_type: str = "application/octet-stream",
        cache: str = "no-store",
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self._common_headers()
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(body, status=status, content_type="application/json; charset=utf-8")

    def _read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError as exc:
            raise SetupError("طلب غير صالح.") from exc
        if length < 0 or length > MAX_BODY_BYTES:
            raise SetupError("الطلب كبير أوي.")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise SetupError("بيانات الطلب غير صالحة.") from exc
        if not isinstance(data, dict):
            raise SetupError("بيانات الطلب غير صالحة.")
        return data

    def _authorized(self) -> bool:
        supplied = self.headers.get("X-Setup-Token") or ""
        return hmac.compare_digest(supplied, SETUP_TOKEN)

    # ---- GET ----

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path

        if path in ("/", "/index.html"):
            try:
                page = (WEB_DIR / "index.html").read_text(encoding="utf-8")
            except OSError:
                self._send_bytes(
                    "صفحة الإعداد مش موجودة. تأكد إن مجلد web موجود جنب setup_server.py.".encode(
                        "utf-8"
                    ),
                    status=500,
                    content_type="text/plain; charset=utf-8",
                )
                return
            page = page.replace("__SETUP_TOKEN__", SETUP_TOKEN)
            self._send_bytes(page.encode("utf-8"), content_type="text/html; charset=utf-8")
            return

        if path == "/favicon.svg":
            favicon = WEB_DIR / "favicon.svg"
            if favicon.is_file():
                self._send_bytes(
                    favicon.read_bytes(),
                    content_type="image/svg+xml",
                    cache="public, max-age=3600",
                )
                return
        if path == "/favicon.ico":
            self._send_bytes(b"", status=204, content_type="image/x-icon")
            return

        static_file = _static_path(path)
        if static_file is not None:
            cache = "public, max-age=86400" if static_file.suffix == ".woff2" else "no-store"
            self._send_bytes(
                static_file.read_bytes(),
                content_type=CONTENT_TYPES.get(static_file.suffix.lower(), "application/octet-stream"),
                cache=cache,
            )
            return

        if path == "/api/status":
            try:
                self._send_json(get_status())
            except Exception as exc:  # noqa: BLE001
                self._send_json({"ok": False, "error": f"خطأ غير متوقع: {exc}"}, status=500)
            return

        if path == "/api/logs":
            self._send_json({"ok": True, "lines": tail_log(120), "status": get_status()})
            return

        # لو طلب GET وصل على مسارات POST بالخطأ، نعالجه بأمان بدل 501
        if path in ("/api/verify", "/api/save", "/api/start", "/api/stop", "/api/restart"):
            self._send_json({"ok": False, "error": "يرجى استخدام POST بدلاً من GET لهذا المسار."}, status=400)
            return

        self._send_json({"ok": False, "error": "المسار غير موجود."}, status=404)

    # ---- POST ----

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path

        # نقرأ جسم الطلب دايماً الأول عشان ما يفضلش بايتات معلقة في الاتصال حتى لو الطلب مرفوض.
        try:
            data = self._read_json()
        except SetupError as exc:
            self._send_json({"ok": False, "error": str(exc)}, status=400)
            return

        if not self._authorized():
            self._send_json({"ok": False, "error": "جلسة الصفحة انتهت. اعمل تحديث للصفحة."}, status=403)
            return

        try:
            if path == "/api/verify":
                self._handle_verify(data)
            elif path == "/api/save":
                self._handle_save(data)
            elif path == "/api/start":
                self._send_json(start_service())
            elif path == "/api/stop":
                self._send_json(stop_service())
            elif path == "/api/restart":
                stop_service()
                self._send_json(start_service())
            else:
                self._send_json({"ok": False, "error": "المسار غير موجود."}, status=404)
        except SetupError as exc:
            self._send_json({"ok": False, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            self._send_json({"ok": False, "error": f"خطأ غير متوقع: {exc}"}, status=500)

    def _handle_verify(self, data: dict) -> None:
        token = validate_token_format(data.get("token"))
        info = verify_token(token, force=True)
        self._send_json({"ok": True, "bot": info})

    def _handle_save(self, data: dict) -> None:
        existing = read_env_file()
        existing_token = (existing.get("TELEGRAM_BOT_TOKEN") or existing.get("BOT_TOKEN") or "").strip()
        raw_token = str(data.get("token") or "").strip()
        token = raw_token or existing_token
        if not token:
            raise SetupError("حط توكن البوت الأول.")
        token = validate_token_format(token)

        owner_id = validate_owner_id(data.get("owner_id"))
        skip_local_api = bool(data.get("skip_local_api"))

        ttl = parse_positive_int(
            data.get("job_ttl_minutes", DEFAULT_TTL_MINUTES),
            "مدة الاحتفاظ بالملف المؤقت",
            5,
            1440,
        )

        # حدود البوت نفسه = 0 (بدون حد). مع السيرفر السحابي الحد يأتي من تيليجرام (20/50 ميجا).
        max_download = 0
        max_upload = 0

        info = verify_token(token, force=False)
        # نوقف الخدمة القديمة الأول عشان نتأكد إن الإعدادات الجديدة نفسها هي اللي شغالة فعلاً.
        if _is_running(current_service_mode()):
            stop_service()

        if skip_local_api:
            write_env_file(
                token,
                owner_id,
                max_download,
                max_upload,
                ttl,
                use_local_api=False,
            )
            chosen_port = local_api_port()
        else:
            existing_api_id = (existing.get("TELEGRAM_API_ID") or "").strip()
            existing_api_hash = (existing.get("TELEGRAM_API_HASH") or "").strip()
            raw_api_id = str(data.get("api_id") or "").strip()
            raw_api_hash = str(data.get("api_hash") or "").strip()
            api_id = validate_api_id(raw_api_id or existing_api_id)
            api_hash = validate_api_hash(raw_api_hash or existing_api_hash)

            # تنزيل telegram-bot-api تلقائياً لو مش موجود، واختيار بورت حر لو 8081 مشغول.
            chosen_port = probe_local_bot_api(api_id, api_hash, token)
            write_env_file(
                token,
                owner_id,
                max_download,
                max_upload,
                ttl,
                api_id=api_id,
                api_hash=api_hash,
                api_port=chosen_port,
                use_local_api=True,
            )

        state = load_state()
        state["bot_username"] = info["username"]
        state["bot_name"] = info["first_name"]
        save_state(state)

        result = start_service()
        response = {
            "ok": bool(result.get("ok")),
            "saved": True,
            "started": bool(result.get("ok")),
            "cloud_mode": skip_local_api,
            "local_api_port": chosen_port,
            "status": result.get("status") or get_status(),
        }
        if not result.get("ok"):
            response["error"] = result.get("error") or "اتحفظت الإعدادات بس البوت مشتغلش."
            response["log_tail"] = result.get("log_tail") or []
        else:
            if skip_local_api:
                status = get_status()
                if status.get("running"):
                    response["status"] = status
                    response["bot"] = info
                else:
                    response["ok"] = False
                    response["started"] = False
                    response["status"] = status
                    response["error"] = "الإعدادات اتحفظت بس البوت مشتغلش. راجع سجل التشغيل."
                    response["log_tail"] = tail_log(20)
            else:
                # نستنى لحد ما البوت وسيرفر Bot API المحلي يشتغلوا فعلاً قبل ما نقول "تم".
                deadline = time.time() + 20
                while time.time() < deadline:
                    if not _is_running(current_service_mode()):
                        break
                    if _port_is_open(chosen_port):
                        break
                    time.sleep(0.25)
                status = get_status()
                if status.get("running") and _port_is_open(chosen_port):
                    response["status"] = status
                    response["bot"] = info
                else:
                    stop_service()
                    response["ok"] = False
                    response["started"] = False
                    response["status"] = get_status()
                    response["error"] = (
                        "الإعدادات اتحفظت بس البوت أو سيرفر الملفات الكبيرة مشتغلش. "
                        "راجع سجل التشغيل وجرّب تحفظ تاني."
                    )
                    log_tail = tail_log(20)
                    api_tail = bot_api_log_tail(6)
                    if api_tail:
                        log_tail = log_tail + ["--- Bot API ---"] + api_tail
                    response["log_tail"] = log_tail
        self._send_json(response)


# ---------------------------------------------------------------------------
# التشغيل
# ---------------------------------------------------------------------------


def pick_port(preferred: int) -> int:
    for offset in range(0, 25):
        candidate = preferred + offset
        if candidate > 65535:
            break
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", candidate))
            except OSError:
                continue
            return candidate
    raise RuntimeError("مش لاقي بورت فاضي لتشغيل صفحة الإعداد.")


def _open_browser_soon(url: str) -> None:
    def worker() -> None:
        time.sleep(0.8)
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=worker, daemon=True).start()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="سيرفر إعداد بوت تعديل بيانات الملفات الصوتية")
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("SETUP_PORT") or "8765"),
        help="بورت الصفحة المحلية (افتراضي 8765)",
    )
    parser.add_argument("--no-open", action="store_true", help="ماتفتحش المتصفح تلقائياً")
    args = parser.parse_args(argv)

    port = pick_port(args.port)
    url = f"http://127.0.0.1:{port}/"
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), SetupHandler)
    except OSError as exc:
        print(f"❌ تعذر تشغيل صفحة الإعداد: {exc}", flush=True)
        return 1
    server.daemon_threads = True

    print("", flush=True)
    print("🎵  بوت تعديل بيانات الملفات الصوتية — صفحة الإعداد المحلية", flush=True)
    print(f"👉  افتح الرابط ده في المتصفح: {url}", flush=True)
    print("ℹ️  الصفحة شغالة على جهازك فقط (127.0.0.1). اقفلها بـ Ctrl+C بعد ما تخلص الإعداد.", flush=True)
    print("", flush=True)

    if not args.no_open:
        _open_browser_soon(url)

    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        print("\n👋 تم إغلاق صفحة الإعداد. البوت نفسه (لو شغّلته) بيفضل شغال.", flush=True)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
