#!/usr/bin/env bash
# أمر التثبيت والتشغيل السريع (Linux / macOS)
# الاستخدام:
#   curl -fsSL https://raw.githubusercontent.com/mostafaYasserDev/audio-tag-bot/main/install.sh | bash
set -euo pipefail

REPO_URL="https://github.com/mostafaYasserDev/audio-tag-bot.git"
TARGET_DIR="${AUDIO_TAG_BOT_DIR:-$HOME/audio-tag-bot}"
REPO_RAW="https://raw.githubusercontent.com/mostafaYasserDev/audio-tag-bot/main"

say() { printf '%s\n' "$*"; }
warn() { printf '⚠️  %s\n' "$*" >&2; }
die() { printf '❌ %s\n' "$*" >&2; exit 1; }

need_cmd() { command -v "$1" >/dev/null 2>&1; }

SUDO=""
if [ "$(id -u)" -ne 0 ] && need_cmd sudo; then
  SUDO="sudo"
fi

detect_pm() {
  if need_cmd apt-get; then echo "apt"
  elif need_cmd dnf; then echo "dnf"
  elif need_cmd yum; then echo "yum"
  elif need_cmd pacman; then echo "pacman"
  elif need_cmd zypper; then echo "zypper"
  elif need_cmd apk; then echo "apk"
  elif need_cmd brew; then echo "brew"
  else echo "none"
  fi
}

install_packages() {
  local pm="$1"
  shift
  [ "$#" -eq 0 ] && return 0
  case "$pm" in
    apt)
      $SUDO apt-get update -y >/dev/null 2>&1 || $SUDO apt-get update -y || true
      $SUDO apt-get install -y "$@" ;;
    dnf) $SUDO dnf install -y "$@" ;;
    yum) $SUDO yum install -y "$@" ;;
    pacman) $SUDO pacman -Sy --noconfirm "$@" ;;
    zypper) $SUDO zypper --non-interactive install "$@" ;;
    apk) $SUDO apk add --no-cache "$@" ;;
    brew) brew install "$@" ;;
    *) return 1 ;;
  esac
}

ensure_python() {
  if need_cmd python3; then return 0; fi
  say "🐍 Python 3 مش موجود — بحاول أثبته..."
  local pm; pm="$(detect_pm)"
  case "$pm" in
    apt) install_packages apt python3 python3-venv python3-pip ca-certificates curl git || true ;;
    dnf) install_packages dnf python3 python3-pip ca-certificates curl git || true ;;
    yum) install_packages yum python3 python3-pip ca-certificates curl git || true ;;
    pacman) install_packages pacman python python-pip ca-certificates curl git || true ;;
    zypper) install_packages zypper python3 python3-pip ca-certificates curl git || true ;;
    apk) install_packages apk python3 py3-pip ca-certificates curl git || true ;;
    brew) install_packages brew python git || true ;;
    *) ;;
  esac
  need_cmd python3 || die "مش قادر أثبت Python 3 تلقائياً. ثبّته بنفسك وجرب تاني."
}

ensure_venv_support() {
  # بعض توزيعات Debian/Ubuntu بتفصل ensurepip/venv
  if python3 -m venv --help >/dev/null 2>&1; then
    # اختبار فعلي سريع
    local tmp="/tmp/.atb-venv-test-$$"
    if python3 -m venv "$tmp" >/dev/null 2>&1; then
      rm -rf "$tmp"
      return 0
    fi
    rm -rf "$tmp" 2>/dev/null || true
  fi
  say "📦 تجهيز دعم venv/pip لـ Python..."
  local pm; pm="$(detect_pm)"
  case "$pm" in
    apt) install_packages apt python3-venv python3-pip || true ;;
    dnf|yum) install_packages "$pm" python3-pip || true ;;
    pacman) install_packages pacman python-pip || true ;;
    zypper) install_packages zypper python3-pip || true ;;
    apk) install_packages apk py3-pip || true ;;
    *) ;;
  esac
}

ensure_ffmpeg() {
  if need_cmd ffmpeg; then
    say "✅ ffmpeg موجود."
    return 0
  fi
  say "🎬 ffmpeg مش موجود — بحاول أثبته..."
  local pm; pm="$(detect_pm)"
  case "$pm" in
    apt) install_packages apt ffmpeg || true ;;
    dnf)
      install_packages dnf ffmpeg || {
        $SUDO dnf install -y epel-release >/dev/null 2>&1 || true
        $SUDO dnf install -y --allowerasing ffmpeg || true
      } ;;
    yum)
      install_packages yum ffmpeg || {
        $SUDO yum install -y epel-release >/dev/null 2>&1 || true
        $SUDO yum install -y ffmpeg || true
      } ;;
    pacman) install_packages pacman ffmpeg || true ;;
    zypper) install_packages zypper ffmpeg || true ;;
    apk) install_packages apk ffmpeg || true ;;
    brew) install_packages brew ffmpeg || true ;;
    *) ;;
  esac
  if need_cmd ffmpeg; then
    say "✅ تم تثبيت ffmpeg."
  else
    warn "مش قادر أثبت ffmpeg تلقائياً. البوت محتاج ffmpeg عشان يعدّل الصوت. ثبّته يدوياً بعدين."
  fi
}


ensure_telegram_bot_api() {
  local dest_dir="$PWD/tools/telegram-bot-api"
  if [ -x "$dest_dir/telegram-bot-api" ] || need_cmd telegram-bot-api; then
    say "✅ سيرفر Bot API المحلي (الملفات الكبيرة) موجود."
    return 0
  fi

  say "📦 تجهيز سيرفر Bot API المحلي (عشان الملفات الكبيرة)..."
  local os="" arch=""
  case "$(uname -s)" in Linux) os="linux" ;; Darwin) os="macos" ;; esac
  case "$(uname -m)" in x86_64|amd64) arch="amd64" ;; aarch64|arm64) arch="arm64" ;; esac
  if [ -z "$os" ] || [ -z "$arch" ]; then
    warn "نظامك مش مدعوم تلقائياً لسيرفر Bot API المحلي. صفحة الإعداد هتوضح لك الخطوات."
    return 0
  fi

  local pm; pm="$(detect_pm)"
  need_cmd curl || install_packages "$pm" curl ca-certificates || true
  need_cmd tar || install_packages "$pm" tar || true
  if ! need_cmd curl || ! need_cmd tar; then
    warn "مش قادر أنزّل سيرفر Bot API المحلي دلوقتي (محتاج curl و tar)."
    return 0
  fi

  local tag asset url tmpdir found
  tag="$(curl -fsSLI -o /dev/null -w '%{url_effective}' "https://github.com/SwissCore92/telegram-bot-api-bin/releases/latest" 2>/dev/null | sed -n 's#.*/tag/##p' | tr -d '\r\n')"
  [ -n "$tag" ] || tag="v10.3"
  asset="telegram-bot-api-${tag}-${os}-${arch}.tar.gz"
  url="https://github.com/SwissCore92/telegram-bot-api-bin/releases/download/${tag}/${asset}"
  tmpdir="$(mktemp -d 2>/dev/null || mktemp -d -t atb-tba)"

  if curl -fsSL --retry 2 --max-time 300 "$url" -o "$tmpdir/$asset"; then
    if curl -fsSL --max-time 30 "${url}.sha256" -o "$tmpdir/${asset}.sha256" 2>/dev/null; then
      local expected actual=""
      expected="$(awk '{print tolower($1); exit}' "$tmpdir/${asset}.sha256" 2>/dev/null || true)"
      if need_cmd sha256sum; then
        actual="$(sha256sum "$tmpdir/$asset" | awk '{print tolower($1)}')"
      elif need_cmd shasum; then
        actual="$(shasum -a 256 "$tmpdir/$asset" | awk '{print tolower($1)}')"
      fi
      if [ -n "$expected" ] && [ -n "$actual" ] && [ "$expected" != "$actual" ]; then
        warn "بصمة SHA-256 لسيرفر Bot API المحلي غير مطابقة. صفحة الإعداد هتحاول تنزّله تاني."
        rm -rf "$tmpdir" 2>/dev/null || true
        return 0
      fi
    fi
    if tar -xzf "$tmpdir/$asset" -C "$tmpdir"; then
      found="$(find "$tmpdir" -type f -name telegram-bot-api | head -n 1)"
      if [ -n "$found" ]; then
        mkdir -p "$dest_dir"
        cp "$found" "$dest_dir/telegram-bot-api"
        chmod +x "$dest_dir/telegram-bot-api"
        local lic
        lic="$(find "$tmpdir" -type f -name 'LICENSE*' | head -n 1)"
        [ -n "$lic" ] && cp "$lic" "$dest_dir/" 2>/dev/null || true
        say "✅ تم تجهيز سيرفر Bot API المحلي (الملفات الكبيرة)."
      else
        warn "فشل استخراج سيرفر Bot API المحلي. صفحة الإعداد هتحاول تنزّله تلقائياً."
      fi
    else
      warn "فشل فك أرشيف سيرفر Bot API المحلي. صفحة الإعداد هتحاول تنزّله وقت الحفظ."
    fi
  else
    warn "تعذر تنزيل سيرفر Bot API المحلي دلوقتي. صفحة الإعداد هتحاول تنزّله وقت الحفظ."
  fi
  rm -rf "$tmpdir" 2>/dev/null || true
}

fetch_repo() {
  if [ -f "bot.py" ] && [ -f "setup_server.py" ]; then
    say "📁 شغّال من جوه مجلد المشروع."
    return 0
  fi

  if need_cmd git; then
    if [ -d "$TARGET_DIR/.git" ]; then
      say "🔄 تحديث المشروع الموجود في $TARGET_DIR ..."
      git -C "$TARGET_DIR" pull --ff-only origin main 2>/dev/null || git -C "$TARGET_DIR" pull --ff-only || true
    else
      say "📥 تنزيل المشروع في $TARGET_DIR ..."
      git clone --depth 1 "$REPO_URL" "$TARGET_DIR"
    fi
    cd "$TARGET_DIR"
    return 0
  fi

  # بدون git: نزّل zip
  say "📥 git مش موجود — هننزّل المشروع كملف zip..."
  local pm; pm="$(detect_pm)"
  need_cmd curl || install_packages "$pm" curl ca-certificates || true
  need_cmd unzip || install_packages "$pm" unzip || true
  need_cmd curl || die "محتاج curl أو git عشان أنزّل المشروع."
  need_cmd unzip || die "محتاج unzip أو git عشان أفك المشروع."

  local tmpzip="/tmp/audio-tag-bot-$$.zip"
  curl -fsSL "https://github.com/mostafaYasserDev/audio-tag-bot/archive/refs/heads/main.zip" -o "$tmpzip"
  rm -rf "${TARGET_DIR}.tmp" 2>/dev/null || true
  mkdir -p "${TARGET_DIR}.tmp"
  unzip -q "$tmpzip" -d "${TARGET_DIR}.tmp"
  rm -f "$tmpzip"
  local extracted
  extracted="$(find "${TARGET_DIR}.tmp" -maxdepth 1 -type d -name 'audio-tag-bot-*' | head -n 1)"
  [ -n "$extracted" ] || die "فشل فك ملف المشروع."
  rm -rf "$TARGET_DIR" 2>/dev/null || true
  mv "$extracted" "$TARGET_DIR"
  rm -rf "${TARGET_DIR}.tmp"
  cd "$TARGET_DIR"
}

setup_venv() {
  say "🧪 تجهيز بيئة Python..."
  if [ ! -x ".venv/bin/python" ]; then
    python3 -m venv .venv || {
      ensure_venv_support
      rm -rf .venv
      python3 -m venv .venv
    }
  fi
  .venv/bin/python -m pip install --upgrade pip >/dev/null 2>&1 || .venv/bin/python -m pip install --upgrade pip || true
  .venv/bin/python -m pip install -r requirements.txt
}

open_browser() {
  local url="$1"
  local port="${2:-8765}"
  (
    i=0
    while [ "$i" -lt 40 ]; do
      if python3 -c "import socket; s=socket.create_connection(('127.0.0.1', ${port}), 0.25); s.close()" >/dev/null 2>&1; then
        break
      fi
      i=$((i + 1))
      sleep 0.25
    done
    if need_cmd xdg-open; then xdg-open "$url" >/dev/null 2>&1 || true
    elif need_cmd open; then open "$url" >/dev/null 2>&1 || true
    elif need_cmd sensible-browser; then sensible-browser "$url" >/dev/null 2>&1 || true
    fi
  ) &
}

main() {
  say ""
  say "══════════════════════════════════════════════"
  say "  🎵  بوت تعديل بيانات الملفات الصوتية"
  say "     تثبيت وتشغيل تلقائي (Linux/macOS)"
  say "══════════════════════════════════════════════"
  say ""

  ensure_python
  ensure_venv_support
  ensure_ffmpeg
  fetch_repo
  ensure_telegram_bot_api
  setup_venv

  local port="${SETUP_PORT:-8765}"
  local url="http://127.0.0.1:${port}/"
  say ""
  say "✅ كل حاجة جاهزة."
  say "🌐 هفتح صفحة الإعداد على: ${url}"
  say "   (لو ما فتحتش تلقائياً، افتح الرابط ده في المتصفح)"
  say ""
  open_browser "$url" "$port"
  exec .venv/bin/python setup_server.py --port "$port" --no-open
}

main "$@"
