"""Mikrofon akışının HIZI doğru mu — seviyeye bakarak anlaşılamayan arıza.

Gerçek vaka, 2026-12-11-1830-auto (40 dakikalık toplantı):

    ffmpeg girdi    : "pcm_s16le, 16000 Hz, mono, 256 kb/s"
    ffmpeg ilerleme : "bitrate= 512.0kbits/s"   ← ilk satırdan itibaren, 2 kat
    dosya           : 4800 sn göründü, gerçek süre 2404 sn
    seviye          : -8.4 dBFS  → her kontrolden "sağlıklı" notu aldı
    VAD             : 40 dakikada 0 konuşma penceresi

İçerik konuşma değildi: lag1 korelasyonu ~0 (beyaz gürültü), oysa aynı
toplantının sağlam `sys.wav`'ında 0.98. Dört ayrı yorum denendi (s16 mono,
s16 stereo, s32, f32) — hiçbiri konuşma vermedi, kanal kurtarılamadı.

Kök sebep bilinmiyor; ffmpeg logu cihazın adını bile yazmıyor. Ama arıza
ÖLÇÜLEBİLİR bir imza bırakıyor ve bu imza kaydın ilk saniyesinde görünüyordu.
Burada sınanan: o sayıya artık bakılıyor, ve "yavaş" ile "hızlı" karıştırılmıyor
(yavaş akışı zaten `_recover_mic` seviyeden yakalıyor).
"""
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import record  # noqa: E402


def check(label: str, got, want) -> bool:
    ok = got == want
    print(f"  {'✓' if ok else '✗'}  {label}"
          + ("" if ok else f"   (={got!r}, beklenen {want!r})"))
    return ok


def test_verdict() -> bool:
    exp = 32000                      # 16 kHz mono 16 bit
    ok = True
    ok &= check("tam hızda → tamam", record.rate_verdict(32000, exp), "tamam")
    ok &= check("%5 sapma hâlâ tamam", record.rate_verdict(33600, exp), "tamam")
    ok &= check("GERÇEK VAKA: 2 kat → hizli", record.rate_verdict(64000, exp), "hizli")
    ok &= check("yarım → yavas", record.rate_verdict(16000, exp), "yavas")
    ok &= check("hiç veri yok → yavas", record.rate_verdict(0, exp), "yavas")
    ok &= check("beklenen bilinmiyorsa yavas", record.rate_verdict(32000, 0), "yavas")
    return ok


def test_expected() -> bool:
    cfg = {"audio": {"work_sample_rate": 16000}}
    ok = check("16 kHz mono 16 bit = 32000 bayt/sn",
               record.expected_bytes_per_s(cfg), 32000)
    ok &= check("48 kHz olsaydı 96000",
                record.expected_bytes_per_s({"audio": {"work_sample_rate": 48000}}), 96000)
    return ok


def _fake_log(path: Path, bytes_per_s: float, seconds: float, step: float = 0.5) -> None:
    """ffmpeg ilerleme çıktısını taklit eder — satırlar `\\r` ile üst üste yazılır."""
    parts = []
    t = step
    while t <= seconds + 1e-9:
        kib = int(bytes_per_s * t / 1024)
        parts.append(f"size= {kib:8d}KiB time=00:00:{t:05.2f} "
                     f"bitrate= {bytes_per_s*8/1000:.1f}kbits/s speed=   1x    ")
        t += step
    path.write_text("Input #0, avfoundation, from ':5':\n" + "\r".join(parts),
                    encoding="utf-8")


def test_measure() -> bool:
    """Ölçüm DOSYA BOYUTUNDAN değil ffmpeg'in kendi sayacından yapılmalı.

    Dosya boyutuna bakan ilk sürüm gerçek bir kayıtta sıfır okudu: ffmpeg wav
    çıktısını tamponluyor ve `stat` altı saniye boyunca 0 gösterdi. Kontrollü
    ölçüm (`ffmpeg -f avfoundation -i :0`, 0.5 sn aralıkla 12 örnek):
    0 0 0 0 0 0 0 0 0 0 0 0. Oysa ilerleme satırı baştan beri doğru sayıyordu.
    """
    ok = True
    tmp = Path(tempfile.mkdtemp())
    good, bad, short = tmp / "g.log", tmp / "b.log", tmp / "s.log"
    _fake_log(good, 32000, 10)
    _fake_log(bad, 64000, 10)          # 2026-12-11 vakası: tam iki kat
    _fake_log(short, 32000, 0.5)       # tek nokta — karar verilemez

    r = record.measure_stream_rate(good, timeout=1)
    ok &= check("sağlam akış doğru ölçülüyor", record.rate_verdict(r, 32000), "tamam")
    print(f"     (ölçülen {r/1000:.1f} kB/sn)")
    r = record.measure_stream_rate(bad, timeout=1)
    ok &= check("GERÇEK VAKA: 512 kbit/sn → hizli", record.rate_verdict(r, 32000), "hizli")
    print(f"     (ölçülen {r/1000:.1f} kB/sn)")
    ok &= check("tek ilerleme satırı varsa beklenir, uydurulmaz",
                record.measure_stream_rate(short, timeout=0.8), 0.0)
    ok &= check("olmayan log 0 döner",
                record.measure_stream_rate(tmp / "yok.log", timeout=0.8), 0.0)

    ok &= check("gerçek kayıttaki satır biçimi ayrıştırılıyor",
                record._progress_points(_real_line(tmp)), [(153616384, 2400.48)])
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)
    return ok


def _real_line(tmp: Path) -> Path:
    """2026-12-11-1830-auto/mic.part01.log'un GERÇEK son satırı."""
    p = tmp / "real.log"
    p.write_text("size=  150016KiB time=00:40:00.48 bitrate= 512.0kbits/s "
                 "speed=   1x elapsed=0:40:00.44    ", encoding="utf-8")
    return p


def test_wired() -> bool:
    ok = True
    rec = (ROOT / "src" / "record.py").read_text(encoding="utf-8")
    for frag, label in (
        ("_open_mic_checked", "başlangıçta mikrofon doğrulanıyor"),
        ("_mic_candidates", "bozuksa başka cihaz denenebiliyor"),
        ("_watch_mic_rate", "guard kayıt boyunca hızı izliyor"),
        ('_slog(session', "seçilen cihaz start.log'a yazılıyor"),
        ('print(f"istek: {reason', "durdurmayı kimin istediği yazılıyor"),
        ("def input_present", ""),
    ):
        if label:
            ok &= check(label, frag in rec, True)
    ok &= check("guard yalnızca 'hizli' durumunda müdahale ediyor",
                'rate_verdict(rate, exp) != "hizli"' in rec, True)

    dev = (ROOT / "src" / "audiodev.py").read_text(encoding="utf-8")
    ok &= check("cihaz sorgularının zaman aşımı var", "timeout=TIMEOUT" in dev, True)
    ok &= check("okunamayan cihaz listesi 'yok' sayılmıyor",
                "def input_present" in dev, True)

    mb = (ROOT / "src" / "menubar.py").read_text(encoding="utf-8")
    ok &= check("menü döngüsünde cihaz sorgusu kalmadı",
                "audiodev.current_output()" in mb.split("def _start_dev_poller")[0]
                .split("def _tick_body")[-1], False)
    ok &= check("tick süresi ölçülüyor (donma kanıtı)",
                "menü döngüsü" in mb, True)
    return ok


def main() -> int:
    print("hız kararı:")
    ok = test_verdict()
    print("\nbeklenen hız:")
    ok &= test_expected()
    print("\ngerçek dosyada ölçüm:")
    ok &= test_measure()
    print("\nbağlantı:")
    ok &= test_wired()
    print("\nSONUÇ: " + ("hepsi geçti" if ok else "BAŞARISIZ"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
