"""تعديل بيانات الملفات الصوتية (اسم المقطع والفنان) باستخدام ffmpeg + mutagen."""

from __future__ import annotations

import base64
import logging
import math
import os
import re
import shutil
import subprocess
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from mutagen import File as MutagenFile
from mutagen.flac import Picture
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4Cover

logger = logging.getLogger(__name__)

MAX_TITLE_LEN = 120
MAX_ARTIST_LEN = 80
MAX_ALBUM_LEN = 120
MAX_COVER_BYTES = 3 * 1024 * 1024

CLEAR_ARTIST_WORDS = {
    "-",
    "--",
    "—",
    "–",
    "مسح",
    "حذف",
    "شيل",
    "بدون",
    "بدون فنان",
    "clear",
    "remove",
    "none",
}

_TITLE_KEYS = ("TIT2", "title", "\xa9nam", "Title")
_ARTIST_KEYS = ("TPE1", "artist", "\xa9ART", "Author")
_ALBUM_KEYS = ("TALB", "album", "\xa9alb", "Album")


class AudioEditError(Exception):
    """خطأ مفهوم للمستخدم النهائي."""


@dataclass
class AudioInfo:
    duration: float
    bitrate_kbps: float | None
    channels: int | None
    sample_rate: int | None
    codec: str
    is_mp3: bool
    title: str
    artist: str
    cover: Path | None = None
    album: str = ""


def find_ffmpeg() -> str:
    """يلاقي ffmpeg من متغير البيئة أو PATH أو الأماكن الشائعة على كل الأنظمة."""
    base_dir = Path(__file__).resolve().parent
    exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    local_candidates = [
        base_dir / "tools" / "ffmpeg" / "bin" / exe,
        base_dir / "tools" / "ffmpeg" / exe,
        base_dir / exe,
    ]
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
        *(str(path) for path in local_candidates),
        *os_candidates,
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate
    return "ffmpeg"


def check_ffmpeg() -> str:
    """يتأكد إن ffmpeg موجود وبيعمل تصدير MP3. يرجع أول سطر من الإصدار."""
    ffmpeg = find_ffmpeg()
    try:
        version = subprocess.run(
            [ffmpeg, "-hide_banner", "-version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise AudioEditError(
            "مش لاقي ffmpeg. ثبّته الأول (مثلاً: sudo apt install ffmpeg) وبعدين شغّل البوت تاني."
        ) from exc

    if version.returncode != 0:
        raise AudioEditError("ffmpeg موجود لكن مش شغال بشكل سليم.")

    encoders = subprocess.run(
        [ffmpeg, "-hide_banner", "-encoders"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    if "libmp3lame" not in (encoders.stdout or ""):
        raise AudioEditError(
            "نسخة ffmpeg الموجودة مش فيها محوّل MP3 (libmp3lame). ثبّت نسخة كاملة من ffmpeg."
        )

    first_line = (version.stdout or "ffmpeg").splitlines()[0]
    return first_line


def clean_tag_text(value: object, max_len: int, label: str, *, strict: bool = False) -> str:
    """ينضف النص من محارف التحكم والمسافات الزائدة ويحدد أقصى طول."""
    text = "" if value is None else str(value)
    cleaned_chars: list[str] = []
    for char in text:
        if char in "\t\n\r":
            cleaned_chars.append(" ")
            continue
        category = unicodedata.category(char)
        if category in ("Cc", "Cf", "Cs"):
            # نحذف محارف التحكم ومحارف اتجاه النص (Bidi) عشان العرض يفضل سليم.
            continue
        cleaned_chars.append(char)
    cleaned = re.sub(r"\s+", " ", "".join(cleaned_chars)).strip()

    if len(cleaned) > max_len:
        if strict:
            raise AudioEditError(f"{label} طويل أوي (الحد الأقصى {max_len} حرف).")
        cleaned = cleaned[:max_len].rstrip()
    return cleaned


def humanize_filename(file_name: str | None) -> str:
    """يحوّل اسم الملف لاسم مقطع مقبول لما الملف مايكونش فيه عنوان."""
    if not file_name:
        return "مقطع صوتي"
    stem = Path(file_name).stem
    stem = re.sub(r"[_\s]+", " ", stem)
    stem = clean_tag_text(stem, MAX_TITLE_LEN, "اسم المقطع")
    return stem or "مقطع صوتي"


def normalize_artist_value(raw: str, *, strict: bool = True) -> str:
    """يطبّع اسم الفنان. الكلمات المحجوزة أو الشرطة معناها مسح الاسم."""
    cleaned = clean_tag_text(raw, MAX_ARTIST_LEN, "اسم الفنان", strict=strict)
    if cleaned.casefold() in CLEAR_ARTIST_WORDS:
        return ""
    return cleaned


def normalize_album_value(raw: str, *, strict: bool = True) -> str:
    """يطبّع اسم الألبوم. الشرطة أو كلمات المسح معناها إزالة الألبوم."""
    cleaned = clean_tag_text(raw, MAX_ALBUM_LEN, "اسم الألبوم", strict=strict)
    if cleaned.casefold() in CLEAR_ARTIST_WORDS:
        return ""
    return cleaned


def parse_both_input(text: str) -> tuple[str, str]:
    """يقرأ رسالة بالشكل: الاسم | الفنان."""
    if "|" not in text:
        raise AudioEditError("اكتب الاسم والفنان وبينهم علامة | بالشكل ده: الاسم | الفنان")
    raw_title, raw_artist = text.split("|", 1)
    title = clean_tag_text(raw_title, MAX_TITLE_LEN, "اسم المقطع", strict=True)
    if not title:
        raise AudioEditError("اكتب اسم المقطع قبل علامة |.")
    artist = normalize_artist_value(raw_artist, strict=True)
    return title, artist


def build_filename(title: str, artist: str) -> str:
    """يبني اسم ملف نضيف للـ MP3 الناتج."""
    def clean_part(value: str) -> str:
        value = re.sub(r'[\\/:*?"<>|]', "", value)
        value = re.sub(r"\s+", " ", value).strip(" .")
        return value[:80].rstrip(" .")

    title_part = clean_part(title) or "audio"
    artist_part = clean_part(artist)
    name = f"{title_part} - {artist_part}" if artist_part else title_part
    return f"{name}.mp3"


def choose_bitrate_kbps(info: AudioInfo) -> int:
    """يختار bitrate مناسب للتحويل لـ MP3 من غير تضخيم حجم الملف بلا داعي."""
    source = info.bitrate_kbps or 128.0
    channels = info.channels or 2

    if channels == 1 and source <= 64:
        target = int(math.ceil(source * 1.1 / 8.0) * 8)
        return max(40, min(64, target))

    target = int(math.ceil(source * 1.25 / 32.0) * 32)
    return max(96, min(320, target))


def _tag_to_text(value: object) -> str:
    if value is None:
        return ""
    if hasattr(value, "text"):
        text = getattr(value, "text")
        if isinstance(text, (list, tuple)):
            return str(text[0]) if text else ""
        return str(text)
    if isinstance(value, (list, tuple)):
        return _tag_to_text(value[0]) if value else ""
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError:
            return value.decode("latin-1", "ignore")
    return str(value)


def _read_tag(tags: object, keys: tuple[str, ...]) -> str:
    if tags is None:
        return ""
    for key in keys:
        try:
            value = tags.get(key)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - بعض الوسوم ممكن ترمي أخطاء غريبة
            value = None
        if value is None:
            continue
        text = _tag_to_text(value)
        if text.strip():
            return text
    return ""


def _normalize_mime(mime: str | None) -> str | None:
    if not mime:
        return None
    mime = mime.lower().strip()
    if mime in ("image/jpg", "image/pjpeg"):
        return "image/jpeg"
    if mime in ("image/jpeg", "image/png"):
        return mime
    return None


def _detect_image_mime(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return None


def _extract_cover(audio: object, cover_dir: Path) -> Path | None:
    """يستخرج صورة الغلاف (JPEG/PNG) لو موجودة، ويتجاهل أي غلاف غير مدعوم."""
    data: bytes | None = None
    mime: str | None = None
    tags = getattr(audio, "tags", None)

    try:
        pictures = getattr(audio, "pictures", None)
        if pictures:
            data = bytes(pictures[0].data)
            mime = pictures[0].mime

        if data is None and tags is not None:
            getall = getattr(tags, "getall", None)
            if callable(getall):
                apics = getall("APIC")
                if apics:
                    data = bytes(apics[0].data)
                    mime = getattr(apics[0], "mime", None)

        if data is None and tags is not None:
            covr = tags.get("covr") if hasattr(tags, "get") else None
            if covr:
                data = bytes(covr[0])
                if getattr(covr[0], "imageformat", None) == MP4Cover.FORMAT_PNG:
                    mime = "image/png"
                else:
                    mime = "image/jpeg"

        if data is None and tags is not None and hasattr(tags, "get"):
            for key in ("metadata_block_picture", "METADATA_BLOCK_PICTURE"):
                blocks = tags.get(key)
                if blocks:
                    picture = Picture(base64.b64decode(blocks[0]))
                    data = bytes(picture.data)
                    mime = picture.mime
                    break
    except Exception as exc:  # noqa: BLE001 - الغلاف اختياري
        logger.debug("تعذر استخراج الغلاف: %s", exc)
        return None

    if not data or len(data) > MAX_COVER_BYTES:
        return None

    detected = _detect_image_mime(data)
    normalized = _normalize_mime(mime) or detected
    if normalized not in ("image/jpeg", "image/png") or detected != normalized:
        return None

    extension = ".png" if normalized == "image/png" else ".jpg"
    cover_dir.mkdir(parents=True, exist_ok=True)
    cover_path = cover_dir / f"cover{extension}"
    cover_path.write_bytes(data)
    return cover_path


def probe_audio(path: str | Path, cover_dir: str | Path | None = None) -> AudioInfo:
    """يقرأ بيانات الملف الصوتي. يرمي AudioEditError لو الملف مش صوتي مدعوم."""
    path = Path(path)
    try:
        audio = MutagenFile(path)
    except Exception as exc:  # noqa: BLE001
        raise AudioEditError("الملف ده مش ملف صوتي صالح أو صيغته مش مدعومة.") from exc

    if audio is None or getattr(audio, "info", None) is None:
        raise AudioEditError("الملف ده مش ملف صوتي صالح أو صيغته مش مدعومة.")

    info = audio.info
    try:
        duration = float(getattr(info, "length", 0) or 0)
    except (TypeError, ValueError):
        duration = 0.0
    if duration <= 0:
        raise AudioEditError("مش قادر أقرأ مدة الملف ده. جرّب ملف صوتي تاني.")

    bitrate = float(getattr(info, "bitrate", 0) or 0) / 1000.0
    if bitrate <= 0:
        bitrate = (path.stat().st_size * 8.0) / duration / 1000.0

    channels = getattr(info, "channels", None)
    sample_rate = getattr(info, "sample_rate", None)
    tags = getattr(audio, "tags", None)
    title = clean_tag_text(_read_tag(tags, _TITLE_KEYS), MAX_TITLE_LEN, "اسم المقطع")
    artist = normalize_artist_value(_read_tag(tags, _ARTIST_KEYS), strict=False)
    album = normalize_album_value(_read_tag(tags, _ALBUM_KEYS), strict=False)

    cover = _extract_cover(audio, Path(cover_dir)) if cover_dir is not None else None

    return AudioInfo(
        duration=duration,
        bitrate_kbps=bitrate,
        channels=int(channels) if channels else None,
        sample_rate=int(sample_rate) if sample_rate else None,
        codec=type(audio).__name__,
        is_mp3=isinstance(audio, MP3) and bool(getattr(info, "bitrate", 0)),
        title=title,
        artist=artist,
        cover=cover,
        album=album,
    )


def _ffmpeg_timeout_seconds(input_path: Path | None) -> int:
    """يحسب مهلة ديناميكية مناسبة لحجم الملف (300 ثانية إلى 1800 ثانية)."""
    if input_path is None:
        return 300
    try:
        size_mb = input_path.stat().st_size / (1024 * 1024)
    except OSError:
        return 300
    # نضيف ثانيتين لكل ميجا فوق الـ 50 ميجا لتغطية التحويل على الأجهزة البطيئة.
    extra = max(0, int((size_mb - 50) * 2))
    return max(300, min(1800, 300 + extra))


def _run_ffmpeg(cmd: list[str], *, timeout: int = 300) -> None:
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise AudioEditError("التعديل أخد وقت أطول من اللازم. جرّب ملف أقصر.") from exc
    except OSError as exc:
        raise AudioEditError("مش قادر أشغّل ffmpeg. اتأكد إنه متثبت.") from exc

    if result.returncode != 0:
        logger.error("ffmpeg failed (code %s): %s", result.returncode, (result.stderr or "")[-2500:])
        raise AudioEditError("حصلت مشكلة أثناء معالجة الملف الصوتي.")


def render_mp3(
    input_path: str | Path,
    output_path: str | Path,
    info: AudioInfo,
    title: str,
    artist: str,
    *,
    album: str | None = None,
) -> AudioInfo:
    """يكتب نسخة MP3 جديدة بالاسم والفنان (والألبوم اختيارياً) ويرجع بياناتها."""
    input_path = Path(input_path)
    output_path = Path(output_path)

    title = clean_tag_text(title, MAX_TITLE_LEN, "اسم المقطع", strict=True)
    if not title:
        raise AudioEditError("اسم المقطع مينفعش يكون فاضي.")
    artist = clean_tag_text(artist, MAX_ARTIST_LEN, "اسم الفنان", strict=True)
    if album is not None:
        album = clean_tag_text(album, MAX_ALBUM_LEN, "اسم الألبوم", strict=True)

    cover = info.cover if info.cover and info.cover.is_file() else None

    def build_cmd(use_cover: Path | None) -> list[str]:
        cmd = [find_ffmpeg(), "-hide_banner", "-nostdin", "-y", "-i", str(input_path)]
        if use_cover is not None:
            cmd += ["-i", str(use_cover)]
        cmd += ["-map", "0:a:0"]
        if use_cover is not None:
            cmd += ["-map", "1:v:0"]

        if info.is_mp3:
            cmd += ["-c:a", "copy"]
        else:
            bitrate = choose_bitrate_kbps(info)
            sample_rate = 48000 if (info.sample_rate or 48000) >= 48000 else 44100
            channels = 1 if info.channels == 1 else 2
            cmd += [
                "-c:a",
                "libmp3lame",
                "-b:a",
                f"{bitrate}k",
                "-ar",
                str(sample_rate),
                "-ac",
                str(channels),
            ]

        if use_cover is not None:
            cmd += ["-c:v", "copy", "-disposition:v:0", "attached_pic"]

        cmd += [
            "-map_metadata",
            "0",
            "-map_chapters",
            "-1",
            "-metadata",
            f"title={title}",
            "-metadata",
            f"artist={artist}",
        ]
        if album is not None:
            cmd += ["-metadata", f"album={album}"]
        cmd += [
            "-id3v2_version",
            "3",
            "-write_id3v1",
            "0",
            "-f",
            "mp3",
            str(output_path),
        ]
        return cmd

    timeout = _ffmpeg_timeout_seconds(input_path)
    try:
        _run_ffmpeg(build_cmd(cover), timeout=timeout)
    except AudioEditError:
        if cover is None:
            raise
        logger.warning("فشل التعديل مع الغلاف، هيتم إعادة المحاولة من غير الغلاف.")
        if output_path.exists():
            output_path.unlink(missing_ok=True)
        _run_ffmpeg(build_cmd(None), timeout=timeout)

    if not output_path.is_file() or output_path.stat().st_size == 0:
        raise AudioEditError("مش قادر أطلّع الملف المعدّل. جرّب تاني.")

    result = probe_audio(output_path)
    if not result.is_mp3:
        raise AudioEditError("التحويل لملف MP3 لم ينجح.")
    if result.title != title:
        raise AudioEditError("اسم المقطع لم يتم حفظه بشكل صحيح. جرّب تاني.")
    if (result.artist or "") != artist:
        raise AudioEditError("اسم الفنان لم يتم حفظه بشكل صحيح. جرّب تاني.")
    if album is not None and (result.album or "") != album:
        raise AudioEditError("اسم الألبوم لم يتم حفظه بشكل صحيح. جرّب تاني.")
    return result


def format_duration(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def format_size(size_bytes: int) -> str:
    size = float(size_bytes)
    for unit in ("بايت", "كيلوبايت", "ميجابايت", "جيجابايت"):
        if size < 1024 or unit == "جيجابايت":
            if unit == "بايت":
                return f"{int(size)} {unit}"
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} جيجابايت"


def guess_title_artist_from_filename(file_name: str | None) -> tuple[str, str] | None:
    """يقترح (الاسم، الفنان) لو اسم الملف على شكل `جزء - جزء`."""
    if not file_name:
        return None
    stem = Path(file_name).stem
    stem = re.sub(r"[_\s]+", " ", stem).strip()
    if " - " not in stem:
        return None
    left, right = stem.split(" - ", 1)
    left_clean = clean_tag_text(left, MAX_TITLE_LEN, "اسم المقطع")
    right_clean = normalize_artist_value(right, strict=False)
    if not left_clean or not right_clean:
        return None
    return left_clean, right_clean
