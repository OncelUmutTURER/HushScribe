"""Sessizlik rotasyonunda geri çekilme.

Ölçüldü (2026-12-02…16): kulaklık sen dinlerken kendiliğinden dijital
sessizliğe iniyor; rotasyonla açılan 207 ara parçanın 130'u hiç ses üretmeden
yeniden döndürüldü. Kural: ses üretmiş bir parça eskisi gibi 3 turda (12 sn)
yeniden kurulur; yeni parça da hiç ses üretmeden susarsa bekleme her seferinde
iki katına çıkar, 300 sn'de durur; ses duyulunca sıfırlanır.

NEGATİF TEST ÖNCE: gerçek HFP kopmasında (konuşurken susan akış) ilk kurulum
GECİKMEMELİ — bu özellik onun için var.
"""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import record as R  # noqa: E402

CFG = {"guard": {"recover_mic": True, "mic_dead_db": -80, "mic_dead_strikes": 3,
                 "poll_s": 4, "mic_dead_backoff_max_s": 300, "max_mic_restarts": 1000,
                 "restart_window_s": 300, "max_restarts_per_window": 1000}}


def check(label: str, got, want) -> bool:
    ok = got == want
    print(f"  {'✓' if ok else '✗'}  {label}"
          + ("" if ok else f"   (={got!r}, beklenen {want!r})"))
    return ok


class Sim:
    """Guard döngüsünü taklit eder: her tur bir seviye, rotasyonlar sayılır."""

    def __init__(self):
        R._MIC_DEAD.clear()
        R._MIC_DEAD.update({"strikes": 0, "restarts": 0, "times": [], "part": None,
                            "heard": False, "chain": 0, "ours": None})
        R._WARNED.discard("mic_burst")
        self.session = Path(tempfile.mkdtemp())
        self.st = {"mic": {"part": 1, "pid": 0}, "parts": []}
        self.level = -30.0
        self.rotations: list[int] = []      # rotasyonun olduğu tur numaraları
        self.tick = 0

    def run(self, polls: int, level: float) -> None:
        self.level = level
        saved = (R._tail_rms_db, R._pick_mic, R._rotate_mic, R.notify)
        R._tail_rms_db = lambda *_a, **_k: self.level
        R._pick_mic = lambda _cfg: ("Kulaklık", 1)

        def rotate(_cfg, st, _s, _n, _i):
            st["mic"]["part"] += 1
            self.rotations.append(self.tick)

        R._rotate_mic = rotate
        R.notify = lambda *a, **k: None
        try:
            for _ in range(polls):
                self.tick += 1
                R._recover_mic(CFG, self.st, self.session, "00:00:00")
        finally:
            R._tail_rms_db, R._pick_mic, R._rotate_mic, R.notify = saved

    def gaps(self) -> list[int]:
        out, prev = [], self.start
        for t in self.rotations:
            out.append(t - prev)
            prev = t
        return out


def test_first_rebuild_not_delayed() -> bool:
    s = Sim()
    s.run(10, -30.0)                 # konuşuyor
    s.start = s.tick
    s.run(3, -95.0)                  # HFP koptu
    return check("ses üretmiş parça susunca 3 turda (12 sn) yeniden kuruluyor",
                 s.gaps(), [3])


def test_backoff_chain() -> bool:
    ok = True
    s = Sim()
    s.run(5, -30.0)
    s.start = s.tick
    s.run(3 + 6 + 12 + 24 + 48 + 75 + 75, -95.0)     # dakikalarca dinliyor
    ok &= check("hiç ses üretmeyen parçalar: 3, 6, 12, 24, 48, sonra 75 turda tavan",
                s.gaps(), [3, 6, 12, 24, 48, 75, 75])
    return ok


def test_sound_resets() -> bool:
    ok = True
    s = Sim()
    s.run(5, -30.0)
    s.start = s.tick
    s.run(3 + 6, -95.0)              # iki rotasyon, zincir uzadı
    s.run(2, -25.0)                  # konuşmaya başladı (aynı parça)
    s.start2 = s.tick
    s.run(3, -95.0)
    ok &= check("ses duyulunca zincir sıfırlanıyor: bir sonraki yine 3 turda",
                s.rotations[-1] - s.start2, 3)
    return ok


def test_foreign_rotation_resets() -> bool:
    s = Sim()
    s.run(2, -30.0)
    s.start = s.tick
    s.run(3 + 6, -95.0)              # zincir 2
    s.st["mic"]["part"] += 1         # cihaz değişti (başka kod döndürdü)
    before = s.tick
    s.run(3, -95.0)
    return check("başka sebeple açılan parçada zincir baştan (3 turda)",
                 s.rotations[-1] - before, 3)


def test_brake_still_applies() -> bool:
    s = Sim()
    cfg_saved = dict(CFG["guard"])
    CFG["guard"]["max_restarts_per_window"] = 2
    try:
        s.run(2, -30.0)
        s.start = s.tick
        s.run(200, -95.0)
    finally:
        CFG["guard"].clear()
        CFG["guard"].update(cfg_saved)
    return check("hız freni hâlâ çalışıyor (pencerede en fazla 2)", len(s.rotations), 2)


def main() -> int:
    print("gerçek kopma gecikmiyor:")
    ok = test_first_rebuild_not_delayed()
    print("\ngeri çekilme:")
    ok &= test_backoff_chain()
    ok &= test_sound_resets()
    ok &= test_foreign_rotation_resets()
    ok &= test_brake_still_applies()
    print("\nSONUÇ: " + ("hepsi geçti" if ok else "BAŞARISIZ"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
