"""Durdurma, toplantı klasörü ortadan kalksa bile ÇALIŞMALI.

Gerçek olay, 2026-12-16 — canlı yakalandı. Kullanıcı: *"toplantıdan çıktım,
uygulama şu an hâlâ kayıt durumunda ve tuşa basıp kaydı durdur yapamıyorum."*

Diskten çıkan zincir:

    16:21:12  izleyici kaydı başlattı  (2026-12-16-1621-auto)
    16:21:53  klasör Finder'dan ÇÖP KUTUSUNA taşındı
              → ffmpeg aynı inode'lara yazmaya devam etti (dosyalar çöpte büyüdü)
    16:29:03  izleyici "çıkış 25 sn boşta" deyip `meet stop` çağırdı
              → `_Tee(session/"stop.log")` FileNotFoundError attı
              → cmd_stop hiçbir şey yapmadan öldü; ne stop.log ne .stop.lock var
              → izleyici çıkış kodunu ATIYORDU, yani kimse fark etmedi
    16:29:31  izleyici kendi sayacını sıfırlamıştı; durum dosyası ise duruyordu
              → "bizim başlatmadığımız bir kayıt" deyip durdurmayı atladı
              → bu 28 saniyede bir, 25 dakika boyunca tekrarlandı
    16:42:40  kullanıcı menüden "Kaydı Durdur" dedi → aynı satırda aynı ölüm

Üç ayrı hata, üçü de burada sınanıyor. Ortak ders: **durdurmanın hiçbir adımı
yazılabilir bir dosyaya bağlı olamaz, ve başarısız bir durdurma sessiz kalamaz.**
"""
import io
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import audiowatch as W  # noqa: E402
import record as R  # noqa: E402


def check(label: str, got, want) -> bool:
    ok = got == want
    print(f"  {'✓' if ok else '✗'}  {label}"
          + ("" if ok else f"   (={got!r}, beklenen {want!r})"))
    return ok


def test_tee() -> bool:
    """Günlük yazılamıyorsa Tee ÇALIŞMAYA DEVAM EDER, patlamaz."""
    ok = True
    tmp = Path(tempfile.mkdtemp())
    buf = io.StringIO()
    t = R._Tee(tmp / "yok-boyle-klasor" / "stop.log", buf)
    t.write("durdurma sürüyor\n")
    t.flush()
    t.close()
    ok &= check("olmayan klasöre yazarken istisna yok", True, True)
    ok &= check("yazı yine de ekrana gitti",
                "durdurma sürüyor" in buf.getvalue(), True)
    ok &= check("uyarı da ekrana düştü", "yazılamıyor" in buf.getvalue(), True)
    ok &= check("KLASÖRÜ YENİDEN YARATMAZ (kullanıcı sildiyse sebebi vardır)",
                (tmp / "yok-boyle-klasor").exists(), False)

    # normal durumda dosyaya da yazmalı
    buf2 = io.StringIO()
    t = R._Tee(tmp / "stop.log", buf2)
    t.write("satır\n")
    t.close()
    ok &= check("klasör varken dosyaya yazıyor",
                (tmp / "stop.log").read_text(encoding="utf-8").strip(), "satır")
    shutil.rmtree(tmp, ignore_errors=True)
    return ok


def test_claim() -> bool:
    """Kilit, klasör yoksa durdurmayı ENGELLEMEZ."""
    tmp = Path(tempfile.mkdtemp())
    got = R._claim_stop(tmp / "olmayan")
    shutil.rmtree(tmp, ignore_errors=True)
    return check("klasörsüz oturumda kilit engel değil", got, None)


def test_adopt() -> bool:
    """İzleyici, kendi sayacını kaybetse de durumdaki saati benimser."""
    ok = True
    ok &= check("durumdaki saat okunuyor",
                W._state_started_at({"started_at": "2026-12-16T16:21:32"}) is not None,
                True)
    ok &= check("alan yoksa None", W._state_started_at({}), None)
    ok &= check("bozuk değer None", W._state_started_at({"started_at": "dün"}), None)
    ok &= check("durum yoksa None", W._state_started_at(None), None)

    import datetime as dt
    t = dt.datetime(2026, 12, 16, 16, 21, 32)
    ok &= check("çevrim doğru",
                W._state_started_at({"started_at": t.isoformat()}), t.timestamp())
    return ok


def test_wired() -> bool:
    ok = True
    rec = (ROOT / "src" / "record.py").read_text(encoding="utf-8")
    w = (ROOT / "src" / "audiowatch.py").read_text(encoding="utf-8")

    ok &= check("durdurma klasör yokluğunu fark ediyor",
                "durdurma.klasorsuz" in rec, True)
    ok &= check("klasörsüzken birleştirme atlanıyor",
                "KAYIT DURDU (klasör yok)" in rec, True)
    ok &= check("izleyici durdurmanın çıkış kodunu KONTROL ediyor",
                "DURDURMA BAŞARISIZ" in w, True)
    ok &= check("izleyici durumdaki başlangıç saatini benimsiyor",
                "_state_started_at(st)" in w, True)
    ok &= check("kalıcı 'durdurma atlandı' kilidi kalmadı",
                "bizim başlatmadığımız bir kayıt durumu görüldü — durdurma atlandı"
                in w, False)
    # Hayalet koruması TAMAMEN kalkmamalı: saat okunamıyorsa hâlâ atlanmalı.
    ok &= check("saat okunamazsa hâlâ atlanıyor (hayalet koruması duruyor)",
                "okunamayan bir kayıt durumu" in w, True)
    return ok


def main() -> int:
    print("günlük yazılamıyorsa durdurma yine çalışır:")
    ok = test_tee()
    print("\nkilit:")
    ok &= test_claim()
    print("\nizleyici başlangıç saatini durumdan alır:")
    ok &= test_adopt()
    print("\nbağlantı:")
    ok &= test_wired()
    print("\nSONUÇ: " + ("hepsi geçti" if ok else "BAŞARISIZ"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
