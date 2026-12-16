"""Kayıt sürerken ekrana hiçbir şey çıkmaz — ve yanlış alarm verilmez.

Kullanıcı 2026-12-16'da bildirdi: *"toplantıdayken, konuşmayıp karşı tarafı
dinlediğim durumlarda bu yeni eklediğimiz pop-up çıkabiliyor, mic'de ses yok
kaydı durdurayım mı diye. Ama ekranımı paylaştığım durumlarda bu uyarı müşteriye
sıkıntı olabilir."*

İki ayrı sorun vardı:

1. **Yanlış alarm.** Kullanıcı konuşmayınca kulaklık mikrofonu dijital
   sessizliğe düşüyor, guard parçayı döndürüyor (`mic.part02.wav`), ve sapma
   dedektörü YENİ parçanın sıfırdan başlayan sayacını "durmuş" sanıyordu:
   `cur > _DRIFT["mic"]` koşulu bir daha hiç sağlanmıyor, 150 saniye sonra soru
   soruluyordu. Rotasyon bir sapma değil, yeni bir başlangıçtır.

2. **Görünürlük.** Ekran paylaşımında yalnızca modal değil, macOS bildirim
   bannerları da karşı tarafa görünür. Kayıt sürerken ikisi de yok; uyarı menü
   çubuğunda bekler ve kayıt bitince sorulur.
"""
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import events as E  # noqa: E402
import record as R  # noqa: E402


def check(label: str, got, want) -> bool:
    ok = got == want
    print(f"  {'✓' if ok else '✗'}  {label}"
          + ("" if ok else f"   (={got!r}, beklenen {want!r})"))
    return ok


def _log(path: Path, bytes_per_s: float, seconds: float, step: float = 1.0) -> None:
    parts, t = [], step
    while t <= seconds + 1e-9:
        parts.append(f"size= {int(bytes_per_s * t / 1024):8d}KiB "
                     f"time=00:{int(t // 60):02d}:{t % 60:05.2f} bitrate= 256.0kbits/s ")
        t += step
    path.write_text("Input #0\n" + "\r".join(parts), encoding="utf-8")


def test_rotation_not_drift() -> bool:
    """Parça dönünce sapma sayacı SIFIRLANIR — yanlış alarm yok."""
    ok = True
    tmp = Path(tempfile.mkdtemp())
    cfg = {"guard": {"watch_channel_drift": True, "channel_stall_s": 5},
           "audio": {"work_sample_rate": 16000}}

    _log(tmp / "sys.ffmpeg.log", 32000, 600)
    _log(tmp / "mic.part01.log", 32000, 600)
    R._DRIFT.update(mic=None, sys=None, mic_t=0.0, sys_t=0.0,
                    asked=False, mic_log=None)

    st = {"mic": {"part": 1}}
    R._watch_channel_drift(cfg, st, tmp, "t")
    ok &= check("ilk tur referans alıyor, soru sormuyor",
                (tmp / R.ASK_NAME).exists(), False)
    ok &= check("mikrofon logu takip ediliyor",
                R._DRIFT["mic_log"], "mic.part01.log")

    # Guard parçayı döndürdü: yeni log SIFIRDAN sayıyor (gerçek vaka).
    _log(tmp / "mic.part02.log", 32000, 3)
    st["mic"]["part"] = 2
    R._watch_channel_drift(cfg, st, tmp, "t")
    ok &= check("parça dönünce referans sıfırlandı",
                R._DRIFT["mic_log"], "mic.part02.log")
    ok &= check("parça dönüşü sapma SAYILMIYOR",
                (tmp / R.ASK_NAME).exists(), False)

    # Yeni parça ilerledikçe de sorun yok.
    _log(tmp / "mic.part02.log", 32000, 30)
    R._watch_channel_drift(cfg, st, tmp, "t")
    ok &= check("ilerleyen parça da sapma değil",
                (tmp / R.ASK_NAME).exists(), False)
    shutil.rmtree(tmp, ignore_errors=True)
    return ok


def test_real_stall_still_caught() -> bool:
    """GERÇEK sapma hâlâ yakalanmalı — yanlış alarmı susturmak kör etmemeli."""
    ok = True
    tmp = Path(tempfile.mkdtemp())
    cfg = {"guard": {"watch_channel_drift": True, "channel_stall_s": 150},
           "audio": {"work_sample_rate": 16000}}
    _log(tmp / "sys.ffmpeg.log", 32000, 600)
    _log(tmp / "mic.part01.log", 32000, 600)
    R._DRIFT.update(mic=None, sys=None, mic_t=0.0, sys_t=0.0,
                    asked=False, mic_log=None)
    st = {"mic": {"part": 1}}
    R._watch_channel_drift(cfg, st, tmp, "t")       # referans
    # Mikrofon 200 saniyedir ilerlemiyormuş gibi yap (eşik 150).
    R._DRIFT["mic_t"] -= 200
    _log(tmp / "sys.ffmpeg.log", 32000, 900)        # sys ilerledi, mic DURDU
    R._watch_channel_drift(cfg, st, tmp, "t")
    f = tmp / R.ASK_NAME
    ok &= check("gerçek sapmada soru yazılıyor", f.exists(), True)
    if f.exists():
        q = json.loads(f.read_text(encoding="utf-8"))
        ok &= check("eylem: durdurmayı öner", q["action"], "stop")
    kinds = [r["kind"] for r in E.read(tmp / E.NAME)]
    ok &= check("olay günlüğüne de düştü", "kanal.sapmasi" in kinds, True)
    shutil.rmtree(tmp, ignore_errors=True)
    return ok


def test_notify_deferred() -> bool:
    """Kayıt sürerken BİLDİRİM de ekrana çıkmaz; uyarı kuyruğa yazılır.

    Modalı kaldırmak yetmiyordu: macOS bildirim bannerları da ekran
    paylaşımında karşı tarafa görünüyor. Kullanıcı bunu "bunları da menü
    içerisine ünlem ikonu ile birlikte alalım" diye istedi.
    """
    import notify as NT
    ok = True
    tmp = Path(tempfile.mkdtemp())
    s = tmp / "2026-12-16-1621-auto"
    s.mkdir()
    shown: list = []
    real_run = NT.subprocess.run
    NT.subprocess.run = lambda *a, **k: shown.append(a) or type("R", (), {})()
    real_active = NT._active_session
    try:
        # --- kayıt SÜRERKEN ---
        NT._active_session = lambda: s
        NT.notify("⚠ Karşı taraf kaydedilmiyor olabilir", "BlackHole sessiz",
                  level="error")
        NT.notify("Mikrofon değişti", "Kayıt devam ediyor", level="info")
        ok &= check("kayıt sürerken ekrana hiçbir bildirim gitmedi", shown, [])
        w = NT.read_warnings(s)
        ok &= check("uyarı kuyruğa yazıldı", len(w), 1)
        ok &= check("bilgi seviyesi kuyruğa GİRMEZ (gürültü olmasın)",
                    [x["level"] for x in w], ["error"])

        # aynı uyarı tekrarlanırsa menüde bir kez görünür
        NT.notify("⚠ Karşı taraf kaydedilmiyor olabilir", "yine", level="error")
        ok &= check("aynı başlık tekrarlanmıyor", len(NT.read_warnings(s)), 1)

        # --- kayıt BİTTİKTEN sonra ---
        NT._active_session = lambda: None
        NT.notify("Kayıt durdu", "30 dakika", level="info")
        ok &= check("kayıt yokken bildirim ekrana gidiyor", len(shown), 1)
    finally:
        NT.subprocess.run = real_run
        NT._active_session = real_active
        shutil.rmtree(tmp, ignore_errors=True)
    return ok


def test_no_screen_output() -> bool:
    """Kayıt sürerken BİLDİRİM de MODAL de yok."""
    ok = True
    rec = (ROOT / "src" / "record.py").read_text(encoding="utf-8")
    mb = (ROOT / "src" / "menubar.py").read_text(encoding="utf-8")

    drift = rec.split("def _watch_channel_drift")[1].split("\ndef ")[0]
    ok &= check("sapma kontrolü bildirim göndermiyor", "notify(" in drift, False)
    rate = rec.split("def _watch_mic_rate")[1].split("\ndef ")[0]
    ok &= check("mikrofon hız kontrolü bildirim göndermiyor", "notify(" in rate, False)

    drain = mb.split("def _drain_asks")[1].split("\n    def ")[0]
    ok &= check("kayıt sürerken modal açılmıyor",
                "read_state() is not None" in drain, True)
    ok &= check("kayıt sürerken soru dosyası SİLİNMİYOR (sonra sorulacak)",
                drain.index("return") < drain.index("rumps.alert"), True)
    ok &= check("uyarı menüde gösteriliyor", "_refresh_ask_item" in mb, True)
    ok &= check("başlıkta ⚠ işareti var", 'warn = " ⚠"' in mb, True)
    ok &= check("ertelenen bildirimler de menüde",
                "_pending_warnings" in mb, True)
    ok &= check("kayıt bitince ertelenenler gösterilip kuyruk boşalıyor",
                "self.clear_warnings(None)" in mb, True)
    nt = (ROOT / "src" / "notify.py").read_text(encoding="utf-8")
    ok &= check("notify kayıt durumuna bakıyor", "_active_session()" in nt, True)
    return ok


def main() -> int:
    print("parça rotasyonu sapma değildir:")
    ok = test_rotation_not_drift()
    print("\ngerçek sapma hâlâ yakalanıyor:")
    ok &= test_real_stall_still_caught()
    print("\nbildirimler de ertelenir:")
    ok &= test_notify_deferred()
    print("\nkayıt sürerken ekrana çıktı yok:")
    ok &= test_no_screen_output()
    print("\nSONUÇ: " + ("hepsi geçti" if ok else "BAŞARISIZ"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
