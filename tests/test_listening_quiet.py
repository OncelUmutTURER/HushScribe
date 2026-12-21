"""Sen dinlerken mikrofonun susması bir arıza değil — onarma, uyarma.

Kullanıcı 2026-12-21'de bildirdi: toplantıda Teams'te mikrofonunu kapatıyor,
konuşacağı zaman açıyor. O toplantıda (2026-12-21-1559, Bluetooth kulaklık)
guard mikrofonu 41 kez yeniden kurdu ve 7 kez "sürekli kopuyor" dedi, oysa
ölçüldü: kulaklık susturulunca -97 dBFS veriyor (örneklerin ~%82'si tam sıfır)
ve ses 9 parçada 17–107 sn sonra AYNI akışta geri geldi. Seviye bunu gerçek
HFP kopmasından (-94 dBFS) ayıramaz; ayıran şey karşı taraf: o konuşurken
senin susman normal, mikrofon bozukken sen konuşursan karşı taraf da susar.

Kural: mikrofon sessizliği ancak karşı taraf da sessizse (sys < far_quiet_db)
sayılır. Ölçüldü, aynı toplantı, 4 sn'lik sys pencereleri: %10'luk dilim
-33 dBFS, sessiz pencereler -76…-81; -70…-40 arası 881 pencerenin 23'ü.

ÖNCE OLUMSUZ TESTLER: dinlerken ne olmamalı.
"""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import record as R  # noqa: E402

G = {"recover_mic": True, "mic_dead_db": -80, "mic_dead_strikes": 3, "poll_s": 4,
     "mic_dead_backoff_max_s": 300, "max_mic_restarts": 1000,
     "restart_window_s": 300, "max_restarts_per_window": 1000,
     "silence_db": -70, "far_quiet_db": -55, "mic_warn_both_silent_s": 20,
     "rotate_only_when_both_quiet": True}
CFG = {"guard": G}


def check(label: str, got, want) -> bool:
    ok = got == want
    print(f"  {'✓' if ok else '✗'}  {label}"
          + ("" if ok else f"   (={got!r}, beklenen {want!r})"))
    return ok


class Sim:
    """Guard döngüsü: her tur bir mikrofon ve bir karşı taraf seviyesi."""

    def __init__(self, device: str = "Kulaklık"):
        R._MIC_DEAD.clear()
        R._MIC_DEAD.update({"strikes": 0, "restarts": 0, "times": [], "part": None,
                            "heard": False, "chain": 0, "ours": None})
        R._WARNED.clear()
        R._BOTH_QUIET.clear()
        R._BOTH_QUIET.update({"s": 0.0, "far_heard": False})
        self.session = Path(tempfile.mkdtemp())
        self.st = {"mic": {"part": 1, "pid": 0, "device": "Kulaklık"}, "parts": []}
        self.pick = device                  # _pick_mic'in döndüreceği cihaz
        self.rotations: list[int] = []
        self.warnings: list[str] = []
        self.tick = 0
        self.call = True                    # toplantı uygulaması çıkışı kullanıyor mu

    def run(self, polls: int, mic: float, far: float) -> "Sim":
        def tail(wav, _sec, *_a, **_k):
            return far if Path(wav).name == "sys.wav" else mic

        def rotate(_cfg, st, _s, _n, _i):
            st["mic"]["part"] += 1
            self.rotations.append(self.tick)

        saved = (R._tail_rms_db, R._pick_mic, R._rotate_mic, R.notify, R._call_active)
        R._call_active = lambda _cfg: self.call
        R._tail_rms_db = tail
        R._pick_mic = lambda _cfg: (self.pick, 1)
        R._rotate_mic = rotate
        R.notify = lambda *a, **k: self.warnings.append(k.get("key") or a[0])
        try:
            for _ in range(polls):
                self.tick += 1
                R._recover_mic(CFG, self.st, self.session, "00:00:00")
                R._watch_mic_both_silent(CFG, self.st, self.session, "00:00:00")
        finally:
            (R._tail_rms_db, R._pick_mic, R._rotate_mic, R.notify,
             R._call_active) = saved
        return self


# ---------------------------------------------------------------- olumsuz

def test_listening_muted() -> bool:
    ok = True
    s = Sim().run(10, -30, -60).run(150, -97, -25)       # konuştu, sonra 10 dk dinledi
    ok &= check("dinlerken (mic -97, karşı -25) 10 dk: yeniden kurma YOK", s.rotations, [])
    ok &= check("dinlerken 10 dk: uyarı YOK", s.warnings, [])
    return ok


def test_lobby() -> bool:
    s = Sim().run(30, -97, -80)                            # kimse yok, toplantı başlamadı
    return check("karşı taraf hiç duyulmadan ikisi sessiz 2 dk: uyarı YOK",
                 [w for w in s.warnings if w == "mic-silent-long"], [])


def test_short_pause() -> bool:
    s = Sim().run(5, -97, -25).run(3, -97, -80).run(5, -97, -25)
    return check("ikisi 12 sn sustu, karşı taraf yine konuştu: uyarı YOK", s.warnings, [])


def test_pause_not_cumulative() -> bool:
    s = Sim().run(5, -97, -25).run(4, -97, -80).run(1, -97, -25).run(4, -97, -80)
    return check("16 + 16 sn ayrı sessizlikler toplanmıyor: uyarı YOK", s.warnings, [])


def test_quiet_room_internal_mic() -> bool:
    ok = True
    s = Sim().run(5, -97, -25).run(30, -55, -80)          # MacBook mikrofonu, sessiz oda
    ok &= check("sessiz oda (-55 dBFS) dijital sessizlik değil: yeniden kurma YOK",
                s.rotations, [])
    ok &= check("sessiz oda: uyarı YOK", s.warnings, [])
    return ok


# ---------------------------------------------------------------- olumlu

def test_real_drop_rebuilt() -> bool:
    s = Sim().run(10, -30, -25)
    start = s.tick
    s.run(3, -94, -80)                                     # sen konuşuyorsun, akış ölü
    return check("ikisi de sessiz (gerçek kopma): 3 turda (12 sn) yeniden kuruluyor",
                 [t - start for t in s.rotations], [3])


def test_device_gone_not_held() -> bool:
    s = Sim(device="MacBook Pro Microphone").run(5, -30, -25)
    start = s.tick
    s.run(3, -94, -25)                                     # kulaklık gitti, karşı konuşuyor
    return check("cihaz değiştiyse karşı taraf konuşsa da 12 sn'de taşınıyor",
                 [t - start for t in s.rotations], [3])


def test_call_ended() -> bool:
    s = Sim().run(5, -30, -25)
    s.call = False                                         # vedalaşıldı, Teams çıkışı bıraktı
    s.run(10, -97, -80)
    return check("çağrı bittikten sonra ikisi 40 sn sessiz: uyarı YOK",
                 [w for w in s.warnings if w == "mic-silent-long"], [])


def test_warn_after_20s() -> bool:
    ok = True
    s = Sim().run(5, -97, -25).run(4, -97, -80)
    ok &= check("ikisi 16 sn sessiz: henüz uyarı yok", s.warnings, [])
    s.run(1, -97, -80)
    ok &= check("ikisi 20 sn sessiz: bir uyarı, anahtar mic-silent-long",
                s.warnings, ["mic-silent-long"])
    s.run(40, -97, -80)
    ok &= check("sessizlik sürse de uyarı bir kez", s.warnings, ["mic-silent-long"])
    return ok


def test_switch_off_restores_old() -> bool:
    G["rotate_only_when_both_quiet"] = False
    try:
        s = Sim().run(5, -30, -25)
        start = s.tick
        s.run(3, -97, -25)
    finally:
        G["rotate_only_when_both_quiet"] = True
    return check("ayar kapalıyken eski davranış (karşı konuşsa da 12 sn'de)",
                 [t - start for t in s.rotations], [3])


def main() -> int:
    print("dinlerken susan mikrofon (olumsuz):")
    ok = test_listening_muted()
    ok &= test_lobby()
    ok &= test_short_pause()
    ok &= test_pause_not_cumulative()
    ok &= test_quiet_room_internal_mic()
    ok &= test_call_ended()
    print("\ngerçek sorun hâlâ yakalanıyor:")
    ok &= test_real_drop_rebuilt()
    ok &= test_device_gone_not_held()
    ok &= test_warn_after_20s()
    ok &= test_switch_off_restores_old()
    print("\nSONUÇ: " + ("hepsi geçti" if ok else "BAŞARISIZ"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
