"""Loopback testi, tonu dosyaya yazılmadan önce aramamalı.

2026-12-21-1559'da kayıt başında "⚠ Loopback çalışmıyor" çıktı, oysa test
tonu sys.wav'ın 20,25. saniyesinde -51 dBFS ile duruyordu ve karşı taraf
kanalı 601 satır transkript verdi. Tondan önce kanal -76 dBFS'teydi (eşik
-75). Eski kod afplay'den 1,2 sn sonra dosyanın son 1,5 sn'sine bakıyordu;
ffmpeg wav çıktısını tamponladığı için ton henüz dosyada değildi.

ÖNCE OLUMSUZ: ton geç yazılınca, ya da karşı taraf zaten konuşurken uyarı YOK.
"""
import math
import struct
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import record as R  # noqa: E402

SR = 16000
CFG = {"guard": {"loopback_selftest": True, "loopback_wait_s": 4},
       "audio": {"work_sample_rate": SR}}


def check(label: str, got, want) -> bool:
    ok = got == want
    print(f"  {'✓' if ok else '✗'}  {label}"
          + ("" if ok else f"   (={got!r}, beklenen {want!r})"))
    return ok


def _pcm(seconds: float, db: float | None, hz: float = 0.0, seed: int = 1) -> bytes:
    n = int(seconds * SR)
    if db is None:
        return b"\0\0" * n
    import random
    rng = random.Random(seed)
    amp = 10 ** (db / 20) * 32768
    if hz:
        return struct.pack(f"<{n}h", *(int(amp * math.sqrt(2) * math.sin(2 * math.pi * hz * i / SR))
                                      for i in range(n)))
    return struct.pack(f"<{n}h", *(max(-32768, min(32767, int(amp * math.sqrt(3) * rng.uniform(-1, 1))))
                                  for _ in range(n)))


def _header() -> bytes:
    # ffmpeg canlı yazarken boyutları 0xFFFFFFFF bırakabiliyor
    return (b"RIFF" + struct.pack("<I", 0xFFFFFFFF) + b"WAVEfmt " +
            struct.pack("<IHHIIHH", 16, 1, 1, SR, SR * 2, 2, 16) +
            b"data" + struct.pack("<I", 0xFFFFFFFF))


def run(first: bytes, later: list[tuple[float, bytes]]) -> list[str]:
    """sys.wav `first` ile başlar; afplay çağrılınca `later` parçaları
    belirtilen gecikmelerle eklenir (ffmpeg'in tamponlu yazması)."""
    d = Path(tempfile.mkdtemp())
    sysw = d / "sys.wav"
    sysw.write_bytes(_header() + first)
    tone = d / "tone.wav"
    tone.write_bytes(b"x")
    warnings: list[str] = []
    RESULTS.clear()

    def writer():
        for delay, chunk in later:
            time.sleep(delay)
            with open(sysw, "ab") as fh:
                fh.write(chunk)

    real_run = R.subprocess.run

    def fake_run(cmd, *a, **k):
        if cmd and cmd[0] == "afplay":
            threading.Thread(target=writer, daemon=True).start()
            time.sleep(0.4)
            return None
        return real_run(cmd, *a, **k)

    saved = (R.ROOT_TONE, R.notify, R.subprocess.run, R.E.log)
    R.ROOT_TONE, R.notify = tone, (lambda *a, **k: warnings.append(a[0]))
    R.subprocess.run = fake_run
    real_log = R.E.log

    def log(session, kind, **f):
        if kind == "loopback.test":
            RESULTS.append(f.get("sonuc"))
        return real_log(session, kind, **f)

    R.E.log = log
    try:
        R._loopback_selftest(CFG, d)
    finally:
        R.ROOT_TONE, R.notify, R.subprocess.run, R.E.log = saved
    return warnings


RESULTS: list = []


def main() -> int:
    floor = _pcm(5, -76)                         # Teams bağlı, kimse konuşmuyor
    tone = _pcm(0.35, -45, hz=880)
    print("yanlış alarm olmamalı (olumsuz):")
    ok = check("ton 2 sn geç yazılıyor (tampon): uyarı YOK",
               run(floor, [(2.0, _pcm(1.0, -76) + tone + _pcm(1.0, -76))]), [])
    ok &= check("karşı taraf zaten konuşuyor, ton duyulmasa da: uyarı YOK",
                run(_pcm(5, -25), [(0.5, _pcm(2.0, -25, seed=3))]), [])
    ok &= check("dosya hiç büyümüyor (doğrulanamıyor): uyarı YOK, tahmin yok",
                run(floor, []), [])
    # 2026-12-22-1334: dosya 1,7 sn'de hiç büyümedi, tondan ÖNCE yazılmış son
    # yarım saniyedeki -73,5 dBFS ses testi "doğrulandı" diye geçirdi.
    run(_pcm(5, -73.5), [])
    ok &= check("büyümeyen dosyada tondan önceki ses 'doğrulandı' SAYILMAZ",
                RESULTS, ["dogrulanamadi"])
    print("\ngerçek arıza hâlâ yakalanıyor:")
    ok &= check("dosya büyüyor ama yalnızca sessizlik: uyarı VAR",
                run(_pcm(5, None), [(0.3, _pcm(4.5, None))]), ["⚠ Loopback çalışmıyor"])
    print("\nSONUÇ: " + ("hepsi geçti" if ok else "BAŞARISIZ"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
