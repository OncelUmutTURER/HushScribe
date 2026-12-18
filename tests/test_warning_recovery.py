"""Düzelen mikrofon uyarısı menüden kalkar — düzelmeyen ASLA kalkmaz.

Kullanıcı 2026-12-18'de bildirdi: *"bazen konuşmadığım durumlarda ünlem
çıkıyor ama sonrasında konuşmaya başladığımda bu uyarı gitmiyor. Bu da acaba
sesim kaydedilmiyor mu şüphesi doğuruyor toplantı esnasında ve doğrulama
şansım olmuyor."*

O toplantıda (2026-12-18-1416) iki uyarı vardı: kaydın 3. saniyesindeki erken
kontrol ("⚠ Mikrofon sessiz") ve kaçak döngü freni ("⚠ Mikrofon sürekli
kopuyor"). İkisi de kayıt bitene kadar menüde kaldı; mikrofon kanalında VAD
864 sn konuşma buldu.

Önce OLUMSUZ testler: yanlış güvence ("düzeldi" deyip sesin kaydedilmediği
an) uyarının kalmasından kötü. Hangi uyarı kalkmaz, hangi seviye yetmez,
fren devredeyken ne olmaz — bunlar önce.
"""
import json
import math
import shutil
import struct
import sys
import tempfile
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import events as E  # noqa: E402
import notify as NT  # noqa: E402
import record as R  # noqa: E402

CFG = {"guard": {"poll_s": 4, "restart_window_s": 300,
                 "max_restarts_per_window": 6}}


def check(label: str, got, want) -> bool:
    ok = got == want
    print(f"  {'✓' if ok else '✗'}  {label}"
          + ("" if ok else f"   (={got!r}, beklenen {want!r})"))
    return ok


def _wav(path: Path, db: float | None, seconds: float = 10, sr: int = 16000,
         noise: bool = False) -> None:
    """16-bit mono PCM; `db` RMS seviyesinde sinüs, None ise tam sıfır.
    `noise`: aynı seviyede beyaz gürültü (float32'yi s16 diye yazan bozuk akış)."""
    n = int(seconds * sr)
    if db is None:
        data = b"\0\0" * n
    elif noise:
        import random
        rng = random.Random(7)
        amp = (10 ** (db / 20)) * math.sqrt(3) * 32768      # düzgün dağılım RMS'i
        data = struct.pack(f"<{n}h", *(max(-32768, min(32767, int(amp * rng.uniform(-1, 1))))
                                      for _ in range(n)))
    else:
        amp = (10 ** (db / 20)) * math.sqrt(2) * 32768
        data = struct.pack(f"<{n}h", *(int(amp * math.sin(2 * math.pi * 440 * i / sr))
                                      for i in range(n)))
    path.write_bytes(b"RIFF" + b"\0" * 40 + data)   # başlık içeriği okunmuyor


def _session() -> Path:
    s = Path(tempfile.mkdtemp()) / "2026-12-18-1416-auto"
    s.mkdir()
    return s


def _raise(s: Path, title: str, key: str | None = None, level: str = "error") -> None:
    NT._queue(s, title, "mesaj", "", level, key)


def _keys(s: Path) -> list[str]:
    return [NT._key(w) for w in NT.read_warnings(s)]


def _reset_guard() -> None:
    R._WARNED.clear()
    R._SILENT_STREAK.update(sys=0, mic=0)
    R._MIC_DEAD["times"] = []


def _guard(s: Path, part: int = 3) -> None:
    R._resolve_mic_warnings(CFG, {"mic": {"part": part}}, s, "t")


# --------------------------------------------------------------------------
# OLUMSUZ — ne kalkmamalı
# --------------------------------------------------------------------------

def test_never_resolved() -> bool:
    """Sesin geldiği bir anda bile kalkmaması gereken uyarılar."""
    ok = True
    _reset_guard()
    s = _session()
    _raise(s, "⚠ Mikrofon kopma sınırına ulaşıldı", "mic-restart-limit")
    _raise(s, "⚠ Kayıt sorunu", "sys-silent-long")
    _raise(s, "⚠ Ses çıkışı düzeltilemedi")                 # anahtarsız
    _raise(s, "⚠ Loopback çalışmıyor")                      # anahtarsız
    _wav(s / "mic.part03.wav", -25)                         # konuşma seviyesi
    _guard(s)
    ok &= check("kopma sınırı, karşı taraf ve anahtarsız uyarılar YERİNDE",
                sorted(_keys(s)), sorted(["mic-restart-limit", "sys-silent-long",
                                          "⚠ Ses çıkışı düzeltilemedi",
                                          "⚠ Loopback çalışmıyor"]))
    ok &= check("çözülmüş listesi boş", NT.read_resolved(s), [])
    shutil.rmtree(s.parent, ignore_errors=True)
    return ok


def test_silence_does_not_resolve() -> bool:
    """Dijital sessizlik ve belirsiz band (-80…-60) uyarıyı kaldırmaz."""
    ok = True
    _reset_guard()
    s = _session()
    _raise(s, "⚠ Mikrofon sessiz", "mic-silent-early")
    for label, db in (("tam sıfır", None), ("dijital sessizlik -96", -96),
                      ("guard'ın 'canlı' saydığı ama ses olmayan -70", -70),
                      ("eşiğin hemen altı -61", -61)):
        _wav(s / "mic.part03.wav", db)
        _guard(s)
        ok &= check(f"{label}: uyarı yerinde", _keys(s), ["mic-silent-early"])
    # Ölçülen gerçek vaka: float32'yi s16 diye yazan akış -7…-15 dBFS'te
    # GÜRÜLTÜ veriyor, her seviye kontrolünü geçiyor. Bu "ses" değil.
    _wav(s / "mic.part03.wav", -10, noise=True)
    _guard(s)
    ok &= check("-10 dBFS beyaz gürültü (bozuk akış): uyarı yerinde",
                _keys(s), ["mic-silent-early"])
    (s / "mic.part03.wav").unlink()
    _guard(s)
    ok &= check("dosya yokken uyarı yerinde", _keys(s), ["mic-silent-early"])
    _wav(s / "mic.part03.wav", -25, seconds=0.5)            # 1 sn'den kısa
    _guard(s)
    ok &= check("ölçülemeyecek kadar kısa parça: uyarı yerinde",
                _keys(s), ["mic-silent-early"])
    shutil.rmtree(s.parent, ignore_errors=True)
    return ok


def test_burst_held_while_brake_on() -> bool:
    """Fren devredeyken 'sürekli kopuyor' kalkmaz — guard o sırada kurtarmıyor."""
    ok = True
    _reset_guard()
    s = _session()
    _raise(s, "⚠ Mikrofon sürekli kopuyor", "mic-burst")
    _raise(s, "⚠ Mikrofon sessiz", "mic-silent-early")
    now = time.time()
    R._MIC_DEAD["times"] = [now - 10 * i for i in range(6)]   # 6 kopma / 5 dk
    _wav(s / "mic.part03.wav", -25)
    _guard(s)
    ok &= check("fren devrede: 'sürekli kopuyor' YERİNDE", _keys(s), ["mic-burst"])
    ok &= check("ama 'Mikrofon sessiz' kalktı (ses geliyor)",
                [NT._key(w) for w in NT.read_resolved(s)], ["mic-silent-early"])
    # fren bırakıldı ama sessizlik: yine kalkmaz
    R._MIC_DEAD["times"] = [now - 400]
    _wav(s / "mic.part03.wav", -96)
    _guard(s)
    ok &= check("fren bitti ama ses yok: YERİNDE", _keys(s), ["mic-burst"])
    shutil.rmtree(s.parent, ignore_errors=True)
    return ok


def test_other_session_untouched() -> bool:
    """Bir toplantının çözümü başka toplantının uyarısına dokunmaz."""
    ok = True
    _reset_guard()
    a, b = _session(), _session()
    _raise(a, "⚠ Mikrofon sessiz", "mic-silent-early")
    _raise(b, "⚠ Mikrofon sessiz", "mic-silent-early")
    _wav(a / "mic.part03.wav", -25)
    _guard(a)
    ok &= check("A çözüldü", _keys(a), [])
    ok &= check("B yerinde", _keys(b), ["mic-silent-early"])
    shutil.rmtree(a.parent, ignore_errors=True)
    shutil.rmtree(b.parent, ignore_errors=True)
    return ok


def test_resolve_unknown_writes_nothing() -> bool:
    """Verilmemiş bir uyarıyı 'çözmek' iz bırakmaz, dosya yaratmaz."""
    ok = True
    s = _session()
    ok &= check("etkin değil → False",
                NT.resolve(s, "mic-silent-early", reason="test"), False)
    ok &= check("dosya yaratılmadı", (s / NT.WARN_NAME).exists()
                or (s / NT.RESOLVED_NAME).exists(), False)
    _reset_guard()
    calls = []
    real = R._tail_voice
    R._tail_voice = lambda *a, **k: calls.append(a) or (-25.0, 0.9)
    try:
        _guard(s)
    finally:
        R._tail_voice = real
    ok &= check("uyarı yokken guard ses dosyasını okumuyor", calls, [])
    shutil.rmtree(s.parent, ignore_errors=True)
    return ok


def test_recurrence_shows_again() -> bool:
    """Çözülen sorun geri dönerse uyarı yeniden görünür."""
    ok = True
    s = _session()
    _raise(s, "⚠ Mikrofon sessiz", "mic-silent-early")
    NT.resolve(s, "mic-silent-early", reason="test")
    ok &= check("çözüldü", _keys(s), [])
    time.sleep(0.01)                            # guard'da aralık en az bir tur (4 sn)
    _raise(s, "⚠ Mikrofon sessiz", "mic-silent-early")
    ok &= check("geri döndü → yeniden etkin", _keys(s), ["mic-silent-early"])
    ok &= check("artık çözülmüş sayılmıyor", NT.read_resolved(s), [])
    shutil.rmtree(s.parent, ignore_errors=True)
    return ok


def test_stale_resolution_does_not_hide_new() -> bool:
    """Eski bir çözüm kaydı, SONRA verilen aynı uyarıyı gizlemez.

    "Uyarıları Temizle" yalnızca uyarı dosyasını silse ve çözüm dosyası kalsa
    bile, yeni uyarı çözümden sonra verildiği için etkindir.
    """
    ok = True
    s = _session()
    _raise(s, "⚠ Mikrofon sessiz", "mic-silent-early")
    NT.resolve(s, "mic-silent-early", reason="test")
    (s / NT.WARN_NAME).unlink()                 # çözüm dosyası kaldı
    time.sleep(0.01)
    _raise(s, "⚠ Mikrofon sessiz", "mic-silent-early")
    ok &= check("yeni uyarı etkin", _keys(s), ["mic-silent-early"])
    shutil.rmtree(s.parent, ignore_errors=True)
    return ok


def test_same_title_different_key() -> bool:
    """Aynı başlıklı iki farklı uyarı birbirini gizlemez; eski kayıtlar okunur."""
    ok = True
    s = _session()
    _raise(s, "⚠ Kayıt sorunu", "sys-silent-long")
    _raise(s, "⚠ Kayıt sorunu", "mic-silent-long")
    ok &= check("ikisi de menüde", _keys(s), ["sys-silent-long", "mic-silent-long"])
    old = s.parent / "eski"
    old.mkdir()
    rec = {"ts": "2026-12-16T10:00:00", "title": "⚠ X", "message": "m",
           "subtitle": "", "level": "error"}                 # anahtarsız eski biçim
    (old / NT.WARN_NAME).write_text(json.dumps(rec) + "\n" + json.dumps(rec) + "\n"
                                    + "bozuk satır\n", encoding="utf-8")
    ok &= check("eski biçim: başlıkla bir kez", _keys(old), ["⚠ X"])
    shutil.rmtree(s.parent, ignore_errors=True)
    return ok


# --------------------------------------------------------------------------
# OLUMLU — ne kalkmalı
# --------------------------------------------------------------------------

def test_voice_resolves() -> bool:
    """Konuşma seviyesinde ses: mikrofon uyarıları kalkar, izi kalır."""
    ok = True
    _reset_guard()
    s = _session()
    _raise(s, "⚠ Mikrofon sessiz", "mic-silent-early")
    _raise(s, "⚠ Mikrofon çok kısık", "mic-quiet-early", level="warn")
    _raise(s, "⚠ Kayıt sorunu", "mic-silent-long")
    R._WARNED.add("mic")
    R._SILENT_STREAK["mic"] = 9
    _wav(s / "mic.part03.wav", -25)
    _guard(s)
    ok &= check("üç mikrofon uyarısı da kalktı", _keys(s), [])
    done = NT.read_resolved(s)
    ok &= check("çözülmüşler listede", sorted(NT._key(w) for w in done),
                ["mic-quiet-early", "mic-silent-early", "mic-silent-long"])
    ok &= check("seviye kaydedildi", all(-27 < w["seviye_db"] < -23 for w in done), True)
    kinds0 = [r for r in E.read(s / E.NAME) if r["kind"] == "uyari.cozuldu"]
    ok &= check("lag-1 de kaydedildi (sinüs ≈ 0.99)",
                all(r.get("lag1", 0) > 0.9 for r in kinds0), True)
    ok &= check("uzun sessizlik yeniden uyarabilir", "mic" in R._WARNED, False)
    kinds = [r for r in E.read(s / E.NAME) if r["kind"] == "uyari.cozuldu"]
    ok &= check("olay günlüğünde 3 'uyari.cozuldu'", len(kinds), 3)
    ok &= check("olayda sebep ve parça var",
                all(r.get("sebep") == "mikrofon-ses-veriyor" and r.get("parca") == 3
                    for r in kinds), True)
    ok &= check("çözüm ayrı dosyada iz bırakıyor",
                len((s / NT.RESOLVED_NAME).read_text(encoding="utf-8").splitlines()), 3)
    # Güncellemeden sonra yeniden başlatılmamış ESKİ menü çubuğu `.warn.jsonl`'daki
    # her satırı uyarı sayar: oraya başlıksız bir satır yazılmamalı.
    lines = [json.loads(x) for x in
             (s / NT.WARN_NAME).read_text(encoding="utf-8").splitlines() if x.strip()]
    ok &= check("uyarı dosyasında yalnızca başlıklı uyarı satırları (eski menü uyumu)",
                all(x.get("title") for x in lines), True)
    # eşiğin tam üstü de yeter
    _raise(s, "⚠ Mikrofon sessiz", "mic-silent-early")
    _wav(s / "mic.part03.wav", -59)
    _guard(s)
    ok &= check("-59 dBFS: kalktı", _keys(s), [])
    shutil.rmtree(s.parent, ignore_errors=True)
    return ok


def test_burst_resolves_after_brake() -> bool:
    """Fren bırakıldı VE ses geliyor: 'sürekli kopuyor' kalkar."""
    ok = True
    _reset_guard()
    s = _session()
    _raise(s, "⚠ Mikrofon sürekli kopuyor", "mic-burst")
    R._MIC_DEAD["times"] = [time.time() - 400] * 6           # pencere dışında
    _wav(s / "mic.part03.wav", -25)
    _guard(s)
    ok &= check("kalktı", _keys(s), [])
    shutil.rmtree(s.parent, ignore_errors=True)
    return ok


def test_early_check_keyed_and_logged() -> bool:
    """Erken kontrol uyarısı anahtarlı ve sonucu olay günlüğünde."""
    ok = True
    s = _session()
    (s / "mic.part01.wav").write_bytes(b"\0" * 40000)
    real_time, real_db, real_active = R.time, R._mean_db, NT._active_session
    R.time = types.SimpleNamespace(sleep=lambda _s: None, time=time.time)
    NT._active_session = lambda: s
    try:
        R._mean_db = lambda _p: -96.0
        R._early_check(s)
        R._mean_db = lambda _p: -65.0
        R._early_check(s)
    finally:
        R.time, R._mean_db, NT._active_session = real_time, real_db, real_active
    ok &= check("iki uyarı anahtarıyla", _keys(s), ["mic-silent-early", "mic-quiet-early"])
    ev = [r for r in E.read(s / E.NAME) if r["kind"] == "kayit.erken.kontrol"]
    ok &= check("erken kontrol olay günlüğünde", [r["sonuc"] for r in ev],
                ["sessiz", "kisik"])
    ok &= check("ertelenen uyarı da olay günlüğünde",
                sum(1 for r in E.read(s / E.NAME) if r["kind"] == "uyari.ertelendi"), 2)
    shutil.rmtree(s.parent, ignore_errors=True)
    return ok


def test_guard_calls_it() -> bool:
    rec = (ROOT / "src" / "record.py").read_text(encoding="utf-8")
    guard = rec.split("def cmd_guard")[1].split("\ndef ")[0]
    ok = check("guard döngüsü uyarı çözümünü çağırıyor",
               "_resolve_mic_warnings(cfg, st, session, stamp)" in guard, True)
    fn = rec.split("def _resolve_mic_warnings")[1].split("\ndef ")[0]
    ok &= check("çözüm bildirim göndermiyor (ekran toplantının)", "notify(" in fn, False)
    return ok


# --------------------------------------------------------------------------
# menü
# --------------------------------------------------------------------------

def test_menu() -> bool:
    sys.path.insert(0, str(ROOT / "tests"))
    import test_menu_submenu as TM
    TM._install_fake_rumps()
    import menubar
    M = menubar.MeetingApp
    ok = True
    s = _session()

    class Stub:
        MAX_LISTED = 12
        clear_warnings = M.clear_warnings
        _add_resolved_lines = M._add_resolved_lines

        def __init__(self):
            self.i_ask = TM.FakeMenuItem("Uyarı yok")
            self._ask_sig = ""
            self._ask_pending, self._warn_pending = [], []
            self._warn_resolved, self._warn_dirs = [], []

    _raise(s, "⚠ Mikrofon sessiz", "mic-silent-early")
    _raise(s, "⚠ Kayıt sorunu", "sys-silent-long")
    NT.resolve(s, "mic-silent-early", reason="test", seviye_db=-24.3)
    app = Stub()
    app._warn_pending = [(s, w) for w in NT.read_warnings(s)]
    app._warn_resolved = [(s, w) for w in NT.read_resolved(s)]
    M._refresh_ask_item(app)
    titles = [getattr(c, "title", None) for c in app.i_ask.children]
    ok &= check("başlıkta yalnızca etkin uyarı", app.i_ask.title, "⚠ ⚠ Kayıt sorunu")
    ok &= check("düzelen satırı görünüyor",
                any(t and t.startswith("✓ Mikrofon sessiz — düzeldi") and "-24 dBFS" in t
                    for t in titles), True)
    ok &= check("Uyarıları Temizle hâlâ var", "Uyarıları Temizle" in titles, True)

    # hepsi düzelince: menü çubuğunda ⚠ yok, alt menüde ✓ satırları
    NT.resolve(s, "sys-silent-long", reason="test")
    app._warn_pending = []
    app._warn_resolved = [(s, w) for w in NT.read_resolved(s)]
    M._refresh_ask_item(app)
    titles = [getattr(c, "title", None) for c in app.i_ask.children]
    ok &= check("hepsi düzelince başlık 'Uyarı yok'", app.i_ask.title, "Uyarı yok")
    ok &= check("iki ✓ satırı", sum(1 for t in titles if t and t.startswith("✓")), 2)
    mb = (ROOT / "src" / "menubar.py").read_text(encoding="utf-8")
    ok &= check("menü çubuğu ⚠ yalnızca bekleyen/etkin uyarıya bakıyor",
                'warn = " ⚠" if (self._ask_pending or self._warn_pending) else ""' in mb,
                True)

    # kayıt bitince: çözülmüş uyarı bildirim olarak GÖSTERİLMEZ, dosya temizlenir
    shown: list = []
    real_notify, real_state = menubar.notify, menubar.read_state
    menubar.notify = lambda *a, **k: shown.append(a)
    menubar.read_state = lambda: None
    app2 = Stub()
    app2._pending_asks = lambda: []
    app2._pending_warnings = lambda: (setattr(app2, "_warn_dirs", [s]) or
                                      [(s, w) for w in NT.read_warnings(s)])
    app2._resolved_warnings = lambda: []
    app2._refresh_ask_item = lambda: None
    try:
        M._drain_asks(app2)
    finally:
        menubar.notify, menubar.read_state = real_notify, real_state
    ok &= check("kayıt bitti: düzelmiş uyarı için bildirim yok", shown, [])
    ok &= check("uyarı ve çözüm dosyaları temizlendi",
                (s / NT.WARN_NAME).exists() or (s / NT.RESOLVED_NAME).exists(), False)

    # ama ÇÖZÜLMEMİŞ uyarı kayıt bitince hâlâ gösterilir (ertelenir, kaybolmaz)
    _raise(s, "⚠ Kayıt sorunu", "sys-silent-long")
    shown.clear()
    menubar.notify = lambda *a, **k: shown.append(a)
    menubar.read_state = lambda: None
    try:
        M._drain_asks(app2)
    finally:
        menubar.notify, menubar.read_state = real_notify, real_state
    ok &= check("çözülmemiş uyarı kayıt bitince bildiriliyor",
                [a[0] for a in shown], ["⚠ Kayıt sorunu"])
    shutil.rmtree(s.parent, ignore_errors=True)
    return ok


def main() -> int:
    ok = True
    for label, fn in (
            ("kalkmaması gereken uyarılar:", test_never_resolved),
            ("sessizlik ve belirsiz seviye yetmez:", test_silence_does_not_resolve),
            ("fren devredeyken 'sürekli kopuyor' kalır:", test_burst_held_while_brake_on),
            ("başka toplantıya dokunmaz:", test_other_session_untouched),
            ("verilmemiş uyarı çözülmez:", test_resolve_unknown_writes_nothing),
            ("geri dönen sorun yeniden görünür:", test_recurrence_shows_again),
            ("eski çözüm yeni uyarıyı gizlemez:", test_stale_resolution_does_not_hide_new),
            ("aynı başlık, farklı uyarı:", test_same_title_different_key),
            ("ses gelince mikrofon uyarıları kalkar:", test_voice_resolves),
            ("fren bitince ve ses gelince 'sürekli kopuyor' kalkar:",
             test_burst_resolves_after_brake),
            ("erken kontrol anahtarlı ve izli:", test_early_check_keyed_and_logged),
            ("guard bağlantısı:", test_guard_calls_it),
            ("menü:", test_menu)):
        print(("\n" if not ok or label != "kalkmaması gereken uyarılar:" else "") + label)
        ok &= fn()
    print("\nSONUÇ: " + ("hepsi geçti" if ok else "BAŞARISIZ"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
