"""float32'yi s16 diye yazılmış TEK BİR mikrofon parçası birleştirmede onarılır.

2026-12-21-1559'da 5. parça (16:04:47–16:05:39, duvar 51,6 sn) iki kat hızlı
yazıldı: s16 gözüyle 102,4 sn, -16 dBFS, lag-1 -0,01 (gürültü). Doğru hizada
float32 okununca 51,2 sn, -97 dBFS kulaklık sessizliği, lag-1 0,97. Birleşik
mic.wav'a 102 sn'lik gürültü olarak girdi ve sonraki iki parçanın üstüne bindi.

Kural (`meet repair-mic` ile aynı ilke — yanlış düzeltme hiç düzeltmemekten
kötü): parça ancak (1) s16 süresi duvar dilimin ~2 katı, (2) s16 gözüyle sesli
bloklar gürültü, (3) f32 gözüyle değerler geçerli, VE f32 süresi dilime
oturuyor (%90–102), sesli blok varsa ≥%90'ı konuşma gibi ise onarılır.
Orijinal bayt silinmez: `mic.partNN.f32-as-s16.wav` adıyla kalır.

ÖNCE OLUMSUZ: sağlam parçalara dokunulmamalı.
"""
import math
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import repairmic as RM  # noqa: E402

SR = 16000


def check(label: str, got, want) -> bool:
    ok = got == want
    print(f"  {'✓' if ok else '✗'}  {label}"
          + ("" if ok else f"   (={got!r}, beklenen {want!r})"))
    return ok


def _write(path: Path, raw: bytes) -> Path:
    with wave.open(str(path), "wb") as w:      # başlık "s16 mono 16 kHz" diyor
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(raw)
    return path


def _speech(sec: float, seed: int = 1) -> np.ndarray:
    """Konuşmaya benzeyen: düşük frekanslı, genlik zarflı, kısa duraklamalı."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(sec * SR)) / SR
    env = (np.sin(2 * np.pi * 0.7 * t) > -0.3).astype(float) * 0.1
    x = env * (np.sin(2 * np.pi * 180 * t) + 0.5 * np.sin(2 * np.pi * 420 * t))
    return x + rng.normal(0, 1e-4, len(t))


def _idle(sec: float, seed: int = 2) -> np.ndarray:
    """Kulaklığın sustuğundaki çıktısı: -97 dBFS civarı, yavaş değişen."""
    rng = np.random.default_rng(seed)
    x = np.convolve(rng.normal(0, 1, int(sec * SR)), np.ones(40) / 40, mode="same")
    return x / np.sqrt(np.mean(x ** 2)) * 10 ** (-97 / 20)


def _s16(x: np.ndarray) -> bytes:
    return (np.clip(x, -1, 1) * 32767).round().astype("<i2").tobytes()


def _f32(x: np.ndarray) -> bytes:
    return x.astype("<f4").tobytes()


def test_timeline_reads_part_bps() -> bool:
    """Onarılan parçanın logundaki size= 4 baytlık örnek sayar; harita bunu bilmeli."""
    import json
    import timeline as TL
    d = Path(tempfile.mkdtemp())

    def log(path: Path, secs: int, bps: int) -> None:
        path.write_text("start: 1797857969.100000\n" + "".join(
            f"size={(44 + t * bps) // 1024:8d}KiB time=00:{t // 60:02d}:{t % 60:02d}.00\r"
            for t in range(1, secs + 1)), encoding="utf-8")

    log(d / "sys.ffmpeg.log", 100, SR * 2)
    log(d / "mic.part01.log", 50, SR * 2)
    log(d / "mic.part02.log", 50, SR * 4)           # float32 geldi
    for name in ("sys.wav", "mic.wav"):
        with open(d / name, "wb") as fh:
            fh.truncate(44 + 100 * SR * 2)
    (d / "mic.parts.json").write_text(json.dumps({"ref_epoch": 0, "parts": [
        {"file": "mic.part01.wav", "log": "mic.part01.log", "delay_s": 0.0, "dur_s": 50},
        {"file": "mic.part02.wav", "log": "mic.part02.log", "delay_s": 50.0, "dur_s": 50,
         "log_bytes_per_sample": 4}]}), encoding="utf-8")
    ok = check("işaret okunuyor", TL.part_bytes_per_sample(d),
               {"mic.part01.log": 2, "mic.part02.log": 4})
    m = TL.build(d, {"audio": {"work_sample_rate": SR}}).get("mic") or [[0, 0]]
    ok &= check("onarılan parça haritada iki kat uzun görünmüyor (son nokta ≤ 101 sn)",
                m[-1][0] <= 101, True)
    return ok


def main() -> int:
    d = Path(tempfile.mkdtemp())
    print("sağlam parçalara dokunulmaz (olumsuz):")
    ok = True
    p = _write(d / "a.wav", _s16(_speech(30)))
    ok &= check("doğru hızda s16 konuşma", RM.part_f32_verdict(p, 30.3)["repairable"], False)
    p = _write(d / "b.wav", _s16(_idle(30)))
    ok &= check("doğru hızda s16 sessizlik (f32 gözüyle de 'geçerli' görünür)",
                RM.part_f32_verdict(p, 30.3)["repairable"], False)
    rng = np.random.default_rng(5)
    p = _write(d / "c.wav", rng.integers(-32768, 32767, SR * 60, dtype="<i2").tobytes())
    ok &= check("iki kat uzun gürültü ama f32 olarak da geçersiz (başka bozulma)",
                RM.part_f32_verdict(p, 30.2)["repairable"], False)
    p = _write(d / "e.wav", _f32(_idle(30)))
    ok &= check("f32 imzası var ama süre dilime oturmuyor (dilim 45 sn)",
                RM.part_f32_verdict(p, 45.0)["repairable"], False)
    p = _write(d / "f.wav", _f32(np.concatenate([_idle(20), 0.3 * rng.normal(0, 1, SR * 10)])))
    ok &= check("f32 sesli bloklar konuşmaya benzemiyor: emin değil, dokunulmaz",
                RM.part_f32_verdict(p, 30.2)["repairable"], False)

    print("\nbozuk parça onarılıyor:")
    p = _write(d / "mic.part05.wav", _f32(_idle(51.2)))
    v = RM.part_f32_verdict(p, 51.59)
    ok &= check("2026-12-21 benzeri: sessiz f32 parça, dilim 51,6 sn → onarılabilir",
                v["repairable"], True)
    orig = RM.convert_part(p, v)
    ok &= check("orijinal silinmedi, yeni adıyla duruyor", orig.name,
                "mic.part05.f32-as-s16.wav")
    ok &= check("orijinal baytlar aynen", orig.stat().st_size > p.stat().st_size, True)
    with wave.open(str(p)) as w:
        ok &= check("yeni parça s16 ve 51,2 sn", (w.getsampwidth(), round(w.getnframes() / SR, 1)),
                    (2, 51.2))
    ok &= check("aynı parça ikinci kez onarılmaz",
                RM.part_f32_verdict(p, 51.59)["repairable"], False)
    p = _write(d / "mic.part07.wav", _f32(np.concatenate([_idle(10), _speech(20)])))
    ok &= check("konuşma içeren f32 parça → onarılabilir",
                RM.part_f32_verdict(p, 30.4)["repairable"], True)

    print("\nzaman haritası:")
    ok &= test_timeline_reads_part_bps()
    print("\nSONUÇ: " + ("hepsi geçti" if ok else "BAŞARISIZ"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
