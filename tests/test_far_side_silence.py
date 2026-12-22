"""Sen konuşurken karşı tarafın susması "karşı taraf kaydedilmiyor" değildir.

2026-12-22-1334'te (1.3.5) 13:54'te "Kayıt sorunu — Karşı taraf
KAYDEDİLMİYOR" çıktı ve toplantı sonuna kadar kalmadı mı, kaldı. Ölçüldü:
kullanıcı ekran paylaşıp konuşuyordu; karşı taraf kanalı 18:03–22:08 arası
-80 dBFS, mikrofon aynı aralıkta saniyelerin neredeyse hepsinde -20 dBFS.
Kayıt boyunca karşı tarafın ≥60 sn'lik 13 sessizliğinin hepsi kullanıcı
konuşurken. Karşı taraf kanalı toplantının %33'ünde konuşma içeriyor.

Kural: karşı taraf sessizliği yalnızca SEN DE konuşmuyorken sayılır (sen
konuşunca sayaç durur, sıfırlanmaz; karşı taraf konuşunca sıfırlanır). 5
toplantıda bu şekilde biriken süre en fazla 44 sn; eşik 120 sn. Uyarı,
karşı taraf kanalında yeniden SES duyulunca kalkar.

ÖNCE OLUMSUZ TESTLER.
"""
import datetime as dt
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import notify as NT  # noqa: E402
import record as R  # noqa: E402

G = {"poll_s": 4, "watch_silence": True, "silence_grace_s": 90,
     "silence_window_s": 120, "silence_db": -70, "you_talk_db": -50,
     "resolve_mic_warnings": True, "mic_ok_db": -60, "mic_ok_lag1": 0.3}
CFG = {"guard": G}


def check(label: str, got, want) -> bool:
    ok = got == want
    print(f"  {'✓' if ok else '✗'}  {label}"
          + ("" if ok else f"   (={got!r}, beklenen {want!r})"))
    return ok


class Sim:
    def __init__(self):
        R._WARNED.clear()
        R._SILENT_STREAK.update(sys=0, mic=0)
        R._MIC_WAS_LIVE["v"] = False
        self.session = Path(tempfile.mkdtemp()) / "2026-12-22-1334-auto"
        self.session.mkdir()
        self.st = {"mic": {"part": 1}, "started_at":
                   (dt.datetime.now() - dt.timedelta(minutes=10)).isoformat(timespec="seconds")}
        self.call = True

    def run(self, polls: int, mic: float, far: float) -> "Sim":
        def tail(wav, _sec, *_a, **_k):
            return far if Path(wav).name == "sys.wav" else mic

        def voice(wav, _sec, *_a, **_k):
            lvl = far if Path(wav).name == "sys.wav" else mic
            return lvl, (0.9 if lvl > -60 else 0.0)

        saved = (R._tail_rms_db, R._tail_voice, R.notify, R._call_active)
        R._tail_rms_db, R._tail_voice = tail, voice
        R._call_active = lambda _cfg: self.call
        R.notify = lambda title, msg, **k: NT._queue(self.session, title, msg, "",
                                                     k.get("level", "info"), k.get("key"))
        try:
            for _ in range(polls):
                R._watch_silence(CFG, self.st, self.session, "t")
                R._resolve_far_side_warning(CFG, self.st, self.session, "t")
        finally:
            R._tail_rms_db, R._tail_voice, R.notify, R._call_active = saved
        return self

    def keys(self) -> list[str]:
        return [NT._key(w) for w in NT.read_warnings(self.session)]

    def done(self):
        shutil.rmtree(self.session.parent, ignore_errors=True)


# ---------------------------------------------------------------- olumsuz

def test_presenting() -> bool:
    s = Sim().run(5, -20, -25).run(150, -20, -80)        # 10 dk sunum, karşı taraf susuyor
    ok = check("sen 10 dk konuşurken karşı taraf sessiz: uyarı YOK", s.keys(), [])
    s.done()
    return ok


def test_presenting_with_pauses() -> bool:
    s = Sim().run(5, -20, -25)
    for _ in range(12):                                   # ~5 dk: 20 sn konuş, 4 sn dur
        s.run(5, -20, -80).run(1, -90, -80)
    ok = check("duraklamalı sunum (biriken sessizlik 48 sn): uyarı YOK", s.keys(), [])
    s.done()
    return ok


def test_call_ended() -> bool:
    s = Sim().run(5, -20, -25)
    s.call = False
    s.run(60, -95, -80)                                  # vedalaşıldı, 4 dk kimse yok
    ok = check("çağrı bittikten sonra 4 dk sessizlik: uyarı YOK", s.keys(), [])
    s.done()
    return ok


def test_mic_voice_does_not_clear() -> bool:
    s = Sim().run(5, -20, -25).run(31, -95, -180)        # gerçek arıza: uyarı
    s.run(10, -20, -180)                                 # sen konuşuyorsun, karşı yine yok
    ok = check("SENİN sesin karşı taraf uyarısını kaldırmaz", s.keys(), ["sys-silent-long"])
    s.done()
    return ok


# ---------------------------------------------------------------- olumlu

def test_listening_broken_loopback() -> bool:
    ok = True
    s = Sim().run(5, -20, -25)
    s.run(29, -95, -180)
    ok &= check("dinliyorsun, karşı taraf kanalı boş, 116 sn: henüz yok", s.keys(), [])
    s.run(1, -95, -180)
    ok &= check("120 sn: uyarı VAR", s.keys(), ["sys-silent-long"])
    s.done()
    return ok


def test_mixed_broken_loopback() -> bool:
    s = Sim().run(5, -20, -25)
    for _ in range(30):                                   # yarı konuş yarı dinle, 4 dk
        s.run(1, -20, -180).run(1, -95, -180)
    ok = check("yarı konuşup yarı dinlerken 4 dk boş kanal: uyarı VAR",
               s.keys(), ["sys-silent-long"])
    s.done()
    return ok


def test_far_voice_clears() -> bool:
    ok = True
    s = Sim().run(5, -20, -25).run(31, -95, -180)
    s.run(1, -95, -25)                                    # karşı taraf yeniden duyuldu
    ok &= check("karşı taraf yeniden konuşunca uyarı KALKIYOR", s.keys(), [])
    s.run(31, -95, -180)
    ok &= check("sorun dönerse yeniden uyarıyor", s.keys(), ["sys-silent-long"])
    s.done()
    return ok


def main() -> int:
    print("sen konuşurken karşı taraf susuyor (olumsuz):")
    ok = test_presenting()
    ok &= test_presenting_with_pauses()
    ok &= test_call_ended()
    ok &= test_mic_voice_does_not_clear()
    print("\ngerçek arıza hâlâ yakalanıyor:")
    ok &= test_listening_broken_loopback()
    ok &= test_mixed_broken_loopback()
    ok &= test_far_voice_clears()
    print("\nSONUÇ: " + ("hepsi geçti" if ok else "BAŞARISIZ"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
