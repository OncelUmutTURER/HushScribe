"""`meet install-app` — Applications'taki "HushScribe" simgesi.

İSTEK (2026-12-18). Kullanıcı menü çubuğunu yeniden başlatmanın yolunu sordu ve
Applications'ta bir simge istedi. Simge Python'u kendisi başlatmaz; launchd ajanını
dürter (`src/app-launcher.sh`), böylece mikrofon izni bugünkü gibi kalır.

Negatif testler önce:
- KAYIT SÜRERKEN çalışan menü yeniden BAŞLATILMAZ: yeniden doğan izleyici kaydı
  sahiplenmiyor ve otomatik durdurmayı atlıyor (tests/test_stop_survives.py).
- Kayıt durumu sorgulanamıyorsa kayıt VAR sayılır.
- Aynı adda başka bir uygulamanın üstüne yazılmaz; eski adla ("Meeting Recorder")
  duran bir uygulama ancak bizim kurduğumuzsa kaldırılır.
- Uygulamanın içinde proje yolu yok: klasör taşınınca bozulmamalı (kural 7).
"""
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import agent  # noqa: E402

LAUNCHER = ROOT / "src" / "app-launcher.sh"
ok = True


def check(label: str, good: bool) -> None:
    global ok
    ok &= bool(good)
    print(f"  {'✓' if good else '✗'}  {label}")


class Fake:
    """Sahte launchctl / osascript / proje kökü; çağrıları bir dosyaya yazar."""

    def __init__(self, loaded=True, running=True, recording=False, status_fails=False,
                 agent_installed=True, guard_alive=False):
        self.t = Path(tempfile.mkdtemp())
        self.calls = self.t / "calls"
        self.log = self.t / "menubar.log"
        root = self.t / "proje klasörü"            # boşluk ve Türkçe karakter: kasıtlı
        (root / "bin").mkdir(parents=True)
        (root / "src").mkdir()
        if recording:
            (root / ".state.json").write_text("{}")
        meet = root / "bin" / "meet"
        if status_fails:
            meet.write_text("#!/bin/bash\nexit 3\n")
        else:
            meet.write_text("#!/bin/bash\necho '%s'\n"
                            % ("● Kayıt sürüyor — 12 dk 3 sn" if recording else "Kayıt yok."))
        meet.chmod(0o755)
        self.plist = self.t / "agent.plist"
        if agent_installed:
            self.plist.write_text(
                "<plist><dict><key>ProgramArguments</key><array>\n"
                "    <string>/x/venv/bin/python</string>\n"
                f"    <string>{root}/src/menubar.py</string>\n"
                "</array></dict></plist>\n")
        lc = self.t / "launchctl"
        state = "running" if running else "not running"
        lc.write_text(f"""#!/bin/bash
echo "launchctl $*" >> "{self.calls}"
if [ "$1" = print ]; then
  {'echo "state = ' + state + '"; exit 0' if loaded else 'exit 113'}
fi
exit 0
""")
        lc.chmod(0o755)
        pg = self.t / "pgrep"
        pg.write_text(f"#!/bin/bash\nexit {0 if guard_alive else 1}\n")
        pg.chmod(0o755)
        osa = self.t / "osascript"
        osa.write_text(f'#!/bin/bash\necho "osascript" >> "{self.calls}"\n')
        osa.chmod(0o755)

    def run(self):
        env = {**os.environ, "LAUNCHCTL": str(self.t / "launchctl"),
               "OSASCRIPT": str(self.t / "osascript"), "PGREP": str(self.t / "pgrep"),
               "MEET_AGENT_PLIST": str(self.plist), "MEET_APP_LOG": str(self.log)}
        r = subprocess.run(["bash", str(LAUNCHER)], env=env, capture_output=True, text=True,
                           timeout=30)
        calls = self.calls.read_text() if self.calls.exists() else ""
        log = self.log.read_text() if self.log.exists() else ""
        shutil.rmtree(self.t, ignore_errors=True)
        return r.returncode, calls, log


def acted(calls: str) -> bool:
    return "kickstart" in calls or "bootstrap" in calls or "bootout" in calls


# ---------------------------------------------------------------- negatif ---

print("kayıt sürerken çalışan menü yeniden BAŞLATILMAZ")
rc, calls, log = Fake(running=True, recording=True).run()
check("launchctl ne kickstart ne bootout aldı", not acted(calls))
check("ekrana hiçbir şey çizilmedi (osascript yok)", "osascript" not in calls)
check("neden yapmadığını loga yazdı", "kayıt sürüyor" in log and rc == 0)

print("\nkayıt durumu sorgulanamazsa kayıt VAR sayılır")
rc, calls, log = Fake(running=True, recording=True, status_fails=True).run()
check("menüye dokunulmadı", not acted(calls))

print("\najan kurulu değilse hiçbir şey başlatılmaz, söylenir")
rc, calls, log = Fake(agent_installed=False).run()
check("launchctl çağrılmadı", "launchctl" not in calls)
check("kullanıcıya meet install-agent dendi (kayıt yokken diyalog)",
      "osascript" in calls and "kurulu değil" in log and rc != 0)

rc, calls, log = Fake(agent_installed=False, guard_alive=True).run()
check("kayıt sürüyorsa (guard canlı) diyalog da YOK, yalnızca log",
      "osascript" not in calls and "launchctl" not in calls and "kurulu değil" in log)

print("\naynı adda BAŞKA bir uygulamanın üstüne yazılmaz")
with tempfile.TemporaryDirectory() as t:
    other = Path(t) / agent.APP_NAME / "Contents"
    other.mkdir(parents=True)
    with open(other / "Info.plist", "wb") as fh:
        plistlib.dump({"CFBundleIdentifier": "com.baska.uygulama"}, fh)
    (other / "veri").write_text("kullanıcının")
    try:
        agent.install_app(Path(t))
        refused = False
    except SystemExit:
        refused = True
    check("reddetti", refused)
    check("o uygulamanın dosyaları yerinde", (other / "veri").read_text() == "kullanıcının")

print("\neski adla duran BAŞKA bir uygulama kaldırılmaz")
with tempfile.TemporaryDirectory() as t:
    other = Path(t) / "Meeting Recorder.app" / "Contents"
    other.mkdir(parents=True)
    with open(other / "Info.plist", "wb") as fh:
        plistlib.dump({"CFBundleIdentifier": "com.baska.uygulama"}, fh)
    agent.install_app(Path(t))
    check("yerinde duruyor", (other / "Info.plist").exists())

print("\nuygulamanın içinde proje yolu yok (klasör taşınabilir)")
with tempfile.TemporaryDirectory() as t:
    app = agent.install_app(Path(t))
    blob = b"".join(p.read_bytes() for p in app.rglob("*") if p.is_file())
    check("hiçbir dosyada proje kökü geçmiyor", str(ROOT).encode() not in blob)

# ---------------------------------------------------------------- pozitif ---

print("\nkayıt yokken çalışan menü yeniden başlatılır")
rc, calls, log = Fake(running=True, recording=False).run()
check("kickstart -k", "kickstart -k gui/" in calls and rc == 0)
check("loga yazdı", "yeniden başlatıldı" in log)

print("\nmenü kapalıysa başlatılır — kayıt sürerken de (durdur düğmesi geri gelsin)")
for rec in (False, True):
    rc, calls, log = Fake(running=False, recording=rec).run()
    check(f"kayıt={'var' if rec else 'yok'}: kickstart (-k olmadan)",
          "kickstart gui/" in calls and "kickstart -k" not in calls and rc == 0)

print("\najan yüklü değilse plist'ten yüklenir")
rc, calls, log = Fake(loaded=False).run()
check("bootstrap", "bootstrap gui/" in calls and "agent.plist" in calls and rc == 0)

print("\nkurulan uygulama")
with tempfile.TemporaryDirectory() as t:
    app = agent.install_app(Path(t))
    with open(app / "Contents" / "Info.plist", "rb") as fh:
        info = plistlib.load(fh)
    exe = app / "Contents" / "MacOS" / info["CFBundleExecutable"]
    check("Info.plist geçerli, kimlik bizim", info["CFBundleIdentifier"] == agent.APP_ID)
    check("çalıştırılabilir dosya var ve +x", exe.exists() and os.access(exe, os.X_OK))
    check("simge yerinde",
          (app / "Contents" / "Resources" / f"{info['CFBundleIconFile']}.icns").stat().st_size > 1000)
    check("Dock'ta ikinci simge yok (LSUIElement)", info.get("LSUIElement") is True)
    again = agent.install_app(Path(t))
    check("kendi kurduğunun üstüne yeniden kurulabiliyor", again.exists())
    check("adı HushScribe", app.name == "HushScribe.app" and info["CFBundleName"] == "HushScribe")

print("\nsabahki adla kurulmuş kendi uygulamamız yeni adla değiştirilir")
with tempfile.TemporaryDirectory() as t:
    old = Path(t) / "Meeting Recorder.app" / "Contents"
    old.mkdir(parents=True)
    with open(old / "Info.plist", "wb") as fh:
        plistlib.dump({"CFBundleIdentifier": agent.APP_ID}, fh)
    agent.install_app(Path(t))
    check("eski simge kalktı, yenisi kuruldu",
          not (Path(t) / "Meeting Recorder.app").exists() and (Path(t) / "HushScribe.app").exists())

print("\nmenüdeki sürüm satırının simgesi repoda")
check("assets/hushscribe-menu.png var", (ROOT / "assets" / "hushscribe-menu.png").stat().st_size > 500)

print()
print("SONUÇ:", "hepsi geçti" if ok else "BAŞARISIZ")
sys.exit(0 if ok else 1)
