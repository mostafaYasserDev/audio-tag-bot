# install.ps1 - تثبيت وتشغيل بوت تعديل بيانات الملفات الصوتية (Windows)
# الاستخدام (PowerShell):
#   irm https://raw.githubusercontent.com/mostafaYasserDev/audio-tag-bot/main/install.ps1 | iex
# أو شغّل install.bat

$ErrorActionPreference = "Stop"

$RepoUrl = "https://github.com/mostafaYasserDev/audio-tag-bot.git"
$RepoZip = "https://github.com/mostafaYasserDev/audio-tag-bot/archive/refs/heads/main.zip"
$TargetDir = if ($env:AUDIO_TAG_BOT_DIR) { $env:AUDIO_TAG_BOT_DIR } else { Join-Path $env:USERPROFILE "audio-tag-bot" }
$Port = if ($env:SETUP_PORT) { $env:SETUP_PORT } else { "8765" }

function Say($msg) { Write-Host $msg -ForegroundColor Cyan }
function Ok($msg)  { Write-Host $msg -ForegroundColor Green }
function Warn($msg){ Write-Host $msg -ForegroundColor Yellow }
function Fail($msg){ Write-Host $msg -ForegroundColor Red; exit 1 }

function Has-Cmd($name) {
    return [bool](Get-Command $name -ErrorAction SilentlyContinue)
}

function Refresh-Path {
    $machine = [System.Environment]::GetEnvironmentVariable("Path", "Machine")
    $user = [System.Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = "$machine;$user"
}

function Ensure-Python {
    Refresh-Path
    if (Has-Cmd "python") {
        try {
            $v = & python -c "import sys; print(sys.version_info >= (3,10))" 2>$null
            if ($v -match "True") { return }
        } catch {}
    }
    if (Has-Cmd "py") {
        try {
            $v = & py -3 -c "import sys; print(sys.version_info >= (3,10))" 2>$null
            if ($v -match "True") { return }
        } catch {}
    }

    Say "🐍 Python 3 مش موجود — بحاول أثبته..."
    if (Has-Cmd "winget") {
        try {
            winget install --id Python.Python.3.12 -e --source winget --accept-package-agreements --accept-source-agreements --silent
        } catch {
            try { winget install --id Python.Python.3.11 -e --source winget --accept-package-agreements --accept-source-agreements --silent } catch {}
        }
        Refresh-Path
    }

    if (-not (Has-Cmd "python") -and -not (Has-Cmd "py")) {
        # تنزيل مباشر كحل أخير
        Say "⬇️  تنزيل Python مباشرة..."
        $pyUrl = "https://www.python.org/ftp/python/3.12.7/python-3.12.7-amd64.exe"
        $pyExe = Join-Path $env:TEMP "python-setup.exe"
        try {
            Invoke-WebRequest -Uri $pyUrl -OutFile $pyExe -UseBasicParsing
            Start-Process -FilePath $pyExe -ArgumentList "/quiet InstallAllUsers=0 PrependPath=1 Include_pip=1 Include_test=0" -Wait
            Refresh-Path
        } catch {
            Warn "فشل تنزيل Python تلقائياً: $_"
        }
    }

    Refresh-Path
    if (-not (Has-Cmd "python") -and -not (Has-Cmd "py")) {
        Fail "مش قادر أثبت Python تلقائياً. نزّله من https://www.python.org/downloads/ وفعّل خيار Add Python to PATH وبعدين شغّل الأمر تاني."
    }
}

function Get-PythonCmd {
    Refresh-Path
    if (Has-Cmd "python") {
        try {
            $v = & python -c "import sys; print(sys.version_info >= (3,10))" 2>$null
            if ($v -match "True") { return "python" }
        } catch {}
    }
    if (Has-Cmd "py") { return "py -3" }
    if (Has-Cmd "python") { return "python" }
    Fail "Python مش موجود."
}

function Ensure-Git {
    Refresh-Path
    if (Has-Cmd "git") { return $true }
    if (Has-Cmd "winget") {
        Say "📦 تثبيت Git..."
        try {
            winget install --id Git.Git -e --source winget --accept-package-agreements --accept-source-agreements --silent
            Refresh-Path
        } catch {}
    }
    return [bool](Has-Cmd "git")
}

function Ensure-Ffmpeg {
    Refresh-Path
    if (Has-Cmd "ffmpeg") { Ok "✅ ffmpeg موجود."; return }
    Say "🎬 ffmpeg مش موجود — بحاول أثبته..."

    $did = $false
    if (Has-Cmd "winget") {
        try {
            winget install --id Gyan.FFmpeg -e --source winget --accept-package-agreements --accept-source-agreements --silent
            Refresh-Path
            if (Has-Cmd "ffmpeg") { $did = $true }
        } catch {}
        if (-not $did) {
            try {
                winget install --id BtbN.FFmpeg -e --source winget --accept-package-agreements --accept-source-agreements --silent
                Refresh-Path
                if (Has-Cmd "ffmpeg") { $did = $true }
            } catch {}
        }
    }

    if (-not $did -and (Has-Cmd "choco")) {
        try { choco install ffmpeg -y; Refresh-Path; if (Has-Cmd "ffmpeg") { $did = $true } } catch {}
    }

    if (-not $did) {
        # تنزيل نسخة static محليًا داخل المشروع
        Say "⬇️  تنزيل ffmpeg (نسخة محمولة)..."
        $tools = Join-Path $TargetDir "tools\ffmpeg\bin"
        New-Item -ItemType Directory -Force -Path $tools | Out-Null
        $ffUrl = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
        $ffZip = Join-Path $env:TEMP "ffmpeg-essentials.zip"
        try {
            Invoke-WebRequest -Uri $ffUrl -OutFile $ffZip -UseBasicParsing
            $extract = Join-Path $env:TEMP "ffmpeg-extract"
            if (Test-Path $extract) { Remove-Item -Recurse -Force $extract }
            Expand-Archive -Path $ffZip -DestinationPath $extract -Force
            $bin = Get-ChildItem -Path $extract -Recurse -Filter "ffmpeg.exe" | Select-Object -First 1
            if ($bin) {
                Copy-Item $bin.FullName (Join-Path $tools "ffmpeg.exe") -Force
                $ffprobe = Get-ChildItem -Path $extract -Recurse -Filter "ffprobe.exe" | Select-Object -First 1
                if ($ffprobe) { Copy-Item $ffprobe.FullName (Join-Path $tools "ffprobe.exe") -Force }
                $env:Path = "$tools;$env:Path"
                $userPath = [System.Environment]::GetEnvironmentVariable("Path", "User")
                if ($userPath -notlike "*$tools*") {
                    [System.Environment]::SetEnvironmentVariable("Path", "$tools;$userPath", "User")
                }
                $did = $true
            }
            Remove-Item -Force $ffZip -ErrorAction SilentlyContinue
            Remove-Item -Recurse -Force $extract -ErrorAction SilentlyContinue
        } catch {
            Warn "فشل تنزيل ffmpeg: $_"
        }
    }

    Refresh-Path
    $localFfmpeg = Join-Path $TargetDir "tools\ffmpeg\bin"
    if (Test-Path $localFfmpeg) { $env:Path = "$localFfmpeg;$env:Path" }
    if (Has-Cmd "ffmpeg" -or (Test-Path (Join-Path $localFfmpeg "ffmpeg.exe"))) {
        Ok "✅ ffmpeg جاهز."
    } else {
        Warn "مش قادر أثبت ffmpeg تلقائياً. البوت محتاج ffmpeg. نزّله من https://ffmpeg.org/download.html وحطه في PATH."
    }
}


function Ensure-TelegramBotApi {
    Refresh-Path
    $dest = Join-Path $TargetDir "tools\telegram-bot-api"
    if ((Test-Path (Join-Path $dest "telegram-bot-api.exe")) -or (Has-Cmd "telegram-bot-api")) {
        Ok "✅ سيرفر Bot API المحلي (الملفات الكبيرة) موجود."
        return
    }
    Say "📦 تجهيز سيرفر Bot API المحلي (عشان الملفات الكبيرة)..."
    if ($env:PROCESSOR_ARCHITECTURE -notmatch "AMD64") {
        Warn "نسخة Windows دي مش AMD64 — صفحة الإعداد هتوضح لك خطوات سيرفر Bot API المحلي."
        return
    }

    $tag = "v10.3"
    try {
        $resp = Invoke-WebRequest -Uri "https://github.com/SwissCore92/telegram-bot-api-bin/releases/latest" -UseBasicParsing -TimeoutSec 30
        $finalUrl = ""
        try { $finalUrl = $resp.BaseResponse.ResponseUri.AbsoluteUri } catch {}
        if (-not $finalUrl) {
            try { $finalUrl = $resp.BaseResponse.RequestMessage.RequestUri.AbsoluteUri } catch {}
        }
        if ($finalUrl -match "/tag/([^/?#]+)") { $tag = $Matches[1] }
    } catch {}

    $asset = "telegram-bot-api-$tag-windows-amd64.zip"
    $url = "https://github.com/SwissCore92/telegram-bot-api-bin/releases/download/$tag/$asset"
    $zip = Join-Path $env:TEMP "telegram-bot-api.zip"
    $extract = Join-Path $env:TEMP "telegram-bot-api-extract"
    try {
        New-Item -ItemType Directory -Force -Path $dest | Out-Null
        Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing -TimeoutSec 300
        try {
            $shaFile = "$zip.sha256"
            Invoke-WebRequest -Uri "$url.sha256" -OutFile $shaFile -UseBasicParsing -TimeoutSec 30
            $expected = ((Get-Content $shaFile -Raw).Trim() -split "\s+")[0].ToLower()
            $actual = (Get-FileHash -Path $zip -Algorithm SHA256).Hash.ToLower()
            Remove-Item -Force $shaFile -ErrorAction SilentlyContinue
            if ($expected -and ($expected -ne $actual)) {
                Remove-Item -Force $zip -ErrorAction SilentlyContinue
                Warn "بصمة SHA-256 لسيرفر Bot API المحلي غير مطابقة. صفحة الإعداد هتحاول تنزّله تاني."
                return
            }
        } catch {}
        if (Test-Path $extract) { Remove-Item -Recurse -Force $extract }
        Expand-Archive -Path $zip -DestinationPath $extract -Force
        $exe = Get-ChildItem -Path $extract -Recurse -Filter "telegram-bot-api.exe" | Select-Object -First 1
        if ($exe) {
            Get-ChildItem -Path $extract -Recurse -File | ForEach-Object {
                Copy-Item $_.FullName (Join-Path $dest $_.Name) -Force
            }
            Ok "✅ تم تجهيز سيرفر Bot API المحلي (الملفات الكبيرة)."
        } else {
            Warn "فشل استخراج سيرفر Bot API المحلي. صفحة الإعداد هتحاول تنزّله تلقائياً."
        }
        Remove-Item -Force $zip -ErrorAction SilentlyContinue
        Remove-Item -Recurse -Force $extract -ErrorAction SilentlyContinue
    } catch {
        Warn "تعذر تنزيل سيرفر Bot API المحلي دلوقتي: $_"
    }
}

function Fetch-Repo {
    $here = (Get-Location).Path
    if ((Test-Path "bot.py") -and (Test-Path "setup_server.py")) {
        $script:TargetDir = $here
        Say "📁 شغّال من جوه مجلد المشروع."
        return
    }

    $hasGit = Ensure-Git
    if ($hasGit) {
        if (Test-Path (Join-Path $TargetDir ".git")) {
            Say "🔄 تحديث المشروع الموجود في $TargetDir ..."
            try { git -C $TargetDir pull --ff-only origin main 2>$null } catch { try { git -C $TargetDir pull --ff-only 2>$null } catch {} }
        } else {
            Say "📥 تنزيل المشروع في $TargetDir ..."
            git clone --depth 1 $RepoUrl $TargetDir
        }
        Set-Location $TargetDir
        return
    }

    Say "📥 تنزيل المشروع (zip)..."
    $zip = Join-Path $env:TEMP "audio-tag-bot.zip"
    Invoke-WebRequest -Uri $RepoZip -OutFile $zip -UseBasicParsing
    $tmp = Join-Path $env:TEMP "audio-tag-bot-extract"
    if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp }
    Expand-Archive -Path $zip -DestinationPath $tmp -Force
    $extracted = Get-ChildItem -Path $tmp -Directory | Where-Object { $_.Name -like "audio-tag-bot-*" } | Select-Object -First 1
    if (-not $extracted) { Fail "فشل فك ملف المشروع." }
    if (Test-Path $TargetDir) { Remove-Item -Recurse -Force $TargetDir }
    Move-Item $extracted.FullName $TargetDir
    Remove-Item -Force $zip -ErrorAction SilentlyContinue
    Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
    Set-Location $TargetDir
}

function Setup-Venv {
    Say "🧪 تجهيز بيئة Python..."
    $py = Get-PythonCmd
    $venvPy = Join-Path $TargetDir ".venv\Scripts\python.exe"
    if (-not (Test-Path $venvPy)) {
        if ($py -eq "py -3") { & py -3 -m venv .venv } else { & python -m venv .venv }
    }
    & $venvPy -m pip install --upgrade pip --quiet 2>$null
    & $venvPy -m pip install -r requirements.txt
    return $venvPy
}

function Open-Browser($url) {
    try { Start-Process $url } catch {
        try { cmd /c start "" "$url" } catch {}
    }
}

function Open-BrowserWhenReady($url, $port) {
    $job = Start-Job -ScriptBlock {
        param($u, $p)
        for ($i = 0; $i -lt 40; $i++) {
            try {
                $client = New-Object System.Net.Sockets.TcpClient
                $client.Connect("127.0.0.1", [int]$p)
                $client.Close()
                Start-Process $u
                return
            } catch {
                Start-Sleep -Milliseconds 250
            }
        }
        try { Start-Process $u } catch {}
    } -ArgumentList $url, $port
    return $job
}

# ---- main ----
Write-Host ""
Write-Host "══════════════════════════════════════════════" -ForegroundColor Cyan
Write-Host "  🎵  بوت تعديل بيانات الملفات الصوتية" -ForegroundColor Cyan
Write-Host "     تثبيت وتشغيل تلقائي (Windows)" -ForegroundColor Cyan
Write-Host "══════════════════════════════════════════════" -ForegroundColor Cyan
Write-Host ""

try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}

Ensure-Python
Fetch-Repo
Ensure-Ffmpeg
Ensure-TelegramBotApi
$venvPy = Setup-Venv

$url = "http://127.0.0.1:$Port/"
Say ""
Ok "✅ كل حاجة جاهزة."
Say "🌐 هفتح صفحة الإعداد على: $url"
Say "   (لو ما فتحتش تلقائياً، افتح الرابط ده في المتصفح)"
Say ""

Open-BrowserWhenReady $url $Port | Out-Null
& $venvPy setup_server.py --port $Port --no-open
