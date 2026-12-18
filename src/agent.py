"""Menü çubuğu uygulamasını açılışta otomatik başlatan launchd agent'ı kurar/kaldırır.

  meet install-agent     kur ve hemen başlat
  meet uninstall-agent   kaldır
  meet install-app       Applications'a "HushScribe" simgesi koy: tıklayınca
                         menü çubuğunu launchd üzerinden (yeniden) başlatır
"""
from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LABEL = "com.meeting-pipeline.menubar"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
LOG = Path.home() / "Library" / "Logs" / "meeting-pipeline-menubar.log"

TEMPLATE = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{label}</string>
  <key>ProgramArguments</key>
  <array>
    <string>{python}</string>
    <string>{script}</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PYTHONPATH</key><string>{src}</string>
    <key>PATH</key><string>/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>TOKENIZERS_PARALLELISM</key><string>false</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key>
  <dict><key>SuccessfulExit</key><false/></dict>
  <key>StandardOutPath</key><string>{log}</string>
  <key>StandardErrorPath</key><string>{log}</string>
  <key>ProcessType</key><string>Interactive</string>
</dict>
</plist>
"""


def _uid() -> str:
    return subprocess.run(["id", "-u"], capture_output=True, text=True).stdout.strip()


def install() -> None:
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    PLIST.write_text(TEMPLATE.format(
        label=LABEL,
        python=ROOT / "venv" / "bin" / "python",
        script=ROOT / "src" / "menubar.py",
        src=ROOT / "src",
        log=LOG,
    ))
    subprocess.run(["launchctl", "bootout", f"gui/{_uid()}/{LABEL}"], capture_output=True)
    r = subprocess.run(["launchctl", "bootstrap", f"gui/{_uid()}", str(PLIST)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(f"HATA: launchctl bootstrap başarısız:\n  {r.stderr.strip()}")
        raise SystemExit(1)
    print(f"✓ Menü çubuğu uygulaması kuruldu ve başlatıldı.\n"
          f"  Her açılışta kendiliğinden gelecek.\n"
          f"  plist: {PLIST}\n"
          f"  log  : {LOG}\n\n"
          f"  İlk kayıtta macOS mikrofon izni isteyecek — İZİN VER'e bas.\n"
          f"  Bildirimler için: Sistem Ayarları > Bildirimler > terminal-notifier açık olmalı.")


def uninstall() -> None:
    subprocess.run(["launchctl", "bootout", f"gui/{_uid()}/{LABEL}"], capture_output=True)
    PLIST.unlink(missing_ok=True)
    subprocess.run(["pkill", "-f", "src/menubar.py"], capture_output=True)
    print("✓ Menü çubuğu agent'ı kaldırıldı.")


APP_NAME = "HushScribe.app"
APP_ID = "com.meeting-pipeline.launcher"
# Uygulamanın 2026-12-18 sabahki adı. Kimliği bizimse yeni ad kurulurken kaldırılır,
# yoksa Applications'ta aynı işi yapan iki simge durur. Başkasınınsa dokunulmaz.
LEGACY_APP_NAMES = ("Meeting Recorder.app",)


def _app_dir() -> Path:
    """/Applications yazılabilirse orası (Launchpad ve Spotlight orada arar), değilse ~/Applications."""
    system = Path("/Applications")
    return system if os.access(system, os.W_OK) else Path.home() / "Applications"


def _ours(app: Path) -> bool:
    try:
        with open(app / "Contents" / "Info.plist", "rb") as fh:
            return plistlib.load(fh).get("CFBundleIdentifier") == APP_ID
    except (OSError, plistlib.InvalidFileException):
        return False


def install_app(dest_dir: Path | None = None) -> Path:
    """Simgeli küçük bir .app kurar. İçinde YOL YOK: ajanın adını bilir, proje
    klasörünü launchd plist'inden okur (src/app-launcher.sh). Böylece klasör
    taşınınca uygulamayı yeniden kurmak gerekmez.

    Aynı adda BAŞKA bir uygulamanın üstüne yazmaz — yalnızca kendi kurduğunu
    (CFBundleIdentifier = APP_ID) yeniler.
    """
    dest_dir = Path(dest_dir) if dest_dir else _app_dir()
    app = dest_dir / APP_NAME
    if app.exists():
        if not _ours(app):
            raise SystemExit(f"HATA: {app} zaten var ve bu proje kurmamış — dokunmuyorum.\n"
                             f"  Kaldırmak istersen elle çöpe at, sonra tekrar: meet install-app")
        shutil.rmtree(app)
    macos, res = app / "Contents" / "MacOS", app / "Contents" / "Resources"
    macos.mkdir(parents=True)
    res.mkdir(parents=True)
    exe = macos / "launcher"
    shutil.copy(ROOT / "src" / "app-launcher.sh", exe)
    exe.chmod(0o755)
    shutil.copy(ROOT / "assets" / "HushScribe.icns", res / "HushScribe.icns")
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    with open(app / "Contents" / "Info.plist", "wb") as fh:
        plistlib.dump({
            "CFBundleName": "HushScribe",
            "CFBundleDisplayName": "HushScribe",
            "CFBundleIdentifier": APP_ID,
            "CFBundleExecutable": "launcher",
            "CFBundleIconFile": "HushScribe",
            "CFBundlePackageType": "APPL",
            "CFBundleShortVersionString": version,
            "CFBundleVersion": version,
            "LSUIElement": True,          # Dock'ta zıplayan ikinci bir simge olmasın
            "LSMinimumSystemVersion": "13.0",
        }, fh)
    for old in LEGACY_APP_NAMES:
        if (dest_dir / old).exists() and _ours(dest_dir / old):
            shutil.rmtree(dest_dir / old)
            print(f"  eski ad kaldırıldı: {dest_dir / old}")
    # Finder simgeyi önbellekten gösteriyor; değiştiğini bildir.
    os.utime(app, None)
    lsreg = Path("/System/Library/Frameworks/CoreServices.framework/Frameworks/"
                 "LaunchServices.framework/Support/lsregister")
    if lsreg.exists():
        subprocess.run([str(lsreg), "-f", str(app)], capture_output=True)
    return app


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "install":
        install()
    elif cmd == "uninstall":
        uninstall()
    elif cmd == "install-app":
        app = install_app()
        print(f"✓ {app} kuruldu.\n"
              f"  Tıklayınca menü çubuğu kapalıysa açılır, açıksa yeniden başlar.\n"
              f"  Kayıt sürerken açık menüye dokunmaz. Ne yaptığı: {LOG}")
        if not PLIST.exists():
            print("  ⚠ launchd ajanı kurulu değil — önce: meet install-agent")
    else:
        raise SystemExit("kullanım: agent.py {install|uninstall|install-app}")
