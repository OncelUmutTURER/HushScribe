"""`meet repair-mic` — float32'yi s16 sanılmış mikrofonu kurtarma.

Gerçek veri (2026-12-16'da ölçüldü): 2026-12-11-1830, 2026-12-02-1002,
2026-12-02-1556 ve 2026-10-09-1832'de mic.wav "kurtarılamaz gürültü" sanılıyordu;
doğru hizada float32 okununca sesli blokların %97–100'ü konuşma.

NEGATİF TESTLER ÖNCE — bu araç kullanıcının kaydına dokunuyor:
  · sağlam bir s16 kayda dokunmaz (süre oranı 1)
  · iki kat uzun ama s16 olarak konuşma olan kayda dokunmaz
  · f32 olarak da geçersiz olan (başka bir bozulma) kayda dokunmaz
  · --dry-run hiçbir şey yazmaz
  · ikinci kez çalışmayı reddeder
  · orijinali SİLMEZ, yeniden adlandırır
"""
import json
import struct
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import repairmic as RM  # noqa: E402
import timeline as TL  # noqa: E402

SR = 16000


def check(label: str, got, want) -> bool:
    ok = got == want
    print(f"  {'✓' if ok else '✗'}  {label}"
          + ("" if ok else f"   (={got!r}, beklenen {want!r})"))
    return ok


def speechlike(seconds: int) -> np.ndarray:
    """Konuşmaya benzeyen sinyal: 2 sn ses / 1 sn sessizlik, düşük frekanslı."""
    t = np.arange(seconds * SR) / SR
    x = 0.2 * np.sin(2 * np.pi * 180 * t) + 0.1 * np.sin(2 * np.pi * 720 * t)
    x *= (0.5 + 0.5 * np.sin(2 * np.pi * 3 * t))           # hece zarfı
    x[(t % 3) > 2] = 0.0                                   # sessiz aralar
    return x.astype(np.float32)


def write_s16(path: Path, x: np.ndarray) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())


def write_f32_as_s16(path: Path, x: np.ndarray, pad: int = 0) -> None:
    """Başlık s16 diyor, veri float32 — sahadaki bozulmanın aynısı."""
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(b"\x00" * pad + x.astype("<f4").tobytes())


def meeting(mic_writer, seconds: int = 120) -> Path:
    d = Path(tempfile.mkdtemp())
    x = speechlike(seconds)
    write_s16(d / "sys.wav", x * 0.5)
    mic_writer(d / "mic.wav", x)
    return d


def test_refuses() -> bool:
    ok = True
    d = meeting(write_s16)
    m = RM.measure(d)
    ok &= check("sağlam s16 kayıt: dokunulmaz", m["repairable"], False)

    d = Path(tempfile.mkdtemp())
    x = speechlike(120)
    write_s16(d / "sys.wav", x[:60 * SR])
    write_s16(d / "mic.wav", x)                    # iki kat uzun ama gerçek s16
    m = RM.measure(d)
    ok &= check("iki kat uzun ama s16 konuşma: dokunulmaz", m["repairable"], False)
    ok &= check("…ve nedeni 'dosya sağlam'", "sağlam" in m.get("reason", ""), True)

    d = Path(tempfile.mkdtemp())
    write_s16(d / "sys.wav", speechlike(60))
    rng = np.random.default_rng(1)
    with wave.open(str(d / "mic.wav"), "wb") as w:   # rastgele bayt: f32 olarak da çöp
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes(rng.integers(0, 256, 60 * SR * 4, dtype=np.uint8).tobytes())
    m = RM.measure(d)
    ok &= check("f32 olarak da geçersiz (başka bozulma): dokunulmaz", m["repairable"], False)
    return ok


def test_repairs() -> bool:
    ok = True
    for pad in (0, 2):
        d = meeting(lambda p, x: write_f32_as_s16(p, x, pad))
        before = (d / "mic.wav").read_bytes()
        m = RM.measure(d)
        ok &= check(f"float32-as-s16 (hiza {pad}) onarılabilir bulundu", m["repairable"], True)
        if not m["repairable"]:
            print("     ", m)
            continue
        ok &= check(f"hiza doğru seçildi ({pad})", m["f32"]["align"], pad)
        ok &= check("ölçüm hiçbir şey yazmadı (dry-run güvenli)",
                    sorted(p.name for p in d.iterdir()), ["mic.wav", "sys.wav"])
        RM.repair(d, m)
        ok &= check("orijinal SİLİNMEDİ, yeniden adlandırıldı",
                    (d / RM.ORIGINAL).read_bytes() == before, True)
        with wave.open(str(d / "mic.wav")) as w:
            dur = w.getnframes() / w.getframerate()
            y = np.frombuffer(w.readframes(w.getnframes()), "<i2") / 32767
        ok &= check(f"yeni mic.wav gerçek süresinde ({dur:.1f} sn)", abs(dur - 120) < 0.1, True)
        x = speechlike(120)[:len(y)]
        ok &= check("içerik kaynak sinyalle aynı", float(np.corrcoef(x, y)[0, 1]) > 0.999, True)
        ok &= check("iz: mic.repair.json yazıldı", (d / RM.MARKER).exists(), True)
        ok &= check("iz: events.jsonl'de 'mikrofon.onarildi'",
                    "mikrofon.onarildi" in (d / "events.jsonl").read_text(encoding="utf-8"), True)
        m2 = RM.measure(d)
        ok &= check("ikinci kez onarmayı reddediyor", m2["repairable"], False)
    return ok


def test_timeline_scale() -> bool:
    """Onarılmış kayıtta zaman haritası logdaki baytları 4'er saymalı."""
    ok = True
    d = Path(tempfile.mkdtemp())
    secs = 100
    write_s16(d / "mic.wav", speechlike(secs))
    log = ["Input #0, avfoundation, from ':5':\n  Duration: N/A, start: 1000.000000\n"]
    for t in range(1, secs + 1):
        log.append(f"size=  {t * 64000 // 1024}KiB time=00:{t // 60:02d}:{t % 60:02d}.00 bitrate= 512.0kbits/s\r")
    (d / "mic.part01.log").write_text("".join(log), encoding="utf-8")
    (d / "mic.parts.json").write_text(json.dumps({"parts": [
        {"file": "mic.part01.wav", "log": "mic.part01.log", "delay_s": 0.0}]}), encoding="utf-8")
    cfg = {"audio": {"work_sample_rate": SR}}
    plain = TL.build(d, cfg).get("mic")
    ok &= check("işaretsiz harita dosyayı iki kat uzun sanıyor (tehlike bu)",
                bool(plain) and plain[-1][0] > secs * 1.8, True)
    (d / RM.MARKER).write_text(json.dumps({"log_bytes_per_sample": 4}), encoding="utf-8")
    fixed = TL.build(d, cfg).get("mic")
    ok &= check("işaretle harita dosya süresine oturuyor",
                bool(fixed) and abs(fixed[-1][0] - secs) < 1.5, True)
    (d / RM.MARKER).write_text("bozuk{", encoding="utf-8")
    ok &= check("işaret okunamazsa mic haritası HİÇ kurulmuyor",
                "mic" in TL.build(d, cfg), False)
    return ok


def main() -> int:
    print("dokunmaması gerekenler:")
    ok = test_refuses()
    print("\nonarım:")
    ok &= test_repairs()
    print("\nzaman haritası:")
    ok &= test_timeline_scale()
    print("\nSONUÇ: " + ("hepsi geçti" if ok else "BAŞARISIZ"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
