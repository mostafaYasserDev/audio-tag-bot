#!/usr/bin/env bash
# تشغيل بوت تعديل بيانات الملفات الصوتية
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -x ".venv/bin/python" ]; then
  echo "⏳ أول تشغيل: بجهّز البيئة وبتثبيت المكتبات..."
  python3 -m venv .venv
  .venv/bin/pip install --quiet --upgrade pip
  .venv/bin/pip install --quiet -r requirements.txt
fi

if [ ! -f ".env" ] && [ -z "${TELEGRAM_BOT_TOKEN:-}" ]; then
  if [ -t 0 ]; then
    echo "──────────────────────────────────────────────"
    echo "🎵 بوت تعديل اسم المقطع والفنان"
    echo "──────────────────────────────────────────────"
    echo "1) افتح تيليجرام وكلّم @BotFather"
    echo "2) ابعت /newbot واختار اسم ويوزر نيم للبوت"
    echo "3) هيبعتلك توكن بالشكل: 123456789:AAH..."
    echo
    read -rsp "الصق التوكن هنا (مش هيظهر على الشاشة): " TOKEN
    echo
    TOKEN="$(printf '%s' "$TOKEN" | tr -d '[:space:]')"
    if [ -z "$TOKEN" ]; then
      echo "❌ مفيش توكن. شغّل ./run.sh تاني."
      exit 1
    fi
    printf 'TELEGRAM_BOT_TOKEN=%s\n' "$TOKEN" > .env
    chmod 600 .env
    echo "✅ تم حفظ التوكن في .env"
    echo
  else
    echo "❌ مفيش ملف .env. انسخ .env.example إلى .env وحط التوكن جواه."
    exit 1
  fi
fi

exec .venv/bin/python bot.py "$@"
