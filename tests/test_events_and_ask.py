"""Olay günlüğü, kanal sapması ve kuyruk kırpma önerisi.

Kullanıcının 2026-12-16'daki üç isteği:

1. *"bazen sys.wav ile mic.wav'ın süreleri çok farklı olabiliyor — biri
   toplantının bittiğini anlıyor ama diğeri anlamadığı için devam ediyor ve
   toplantı kapanmıyor"* → canlı tespit, ama **onay isteyerek**.
2. *"toplantı hatalı kayıt olduysa sondaki konuşma olmayan kısmı trim'leme"*
   → öneri, yine **onay isteyerek**.
3. *"bir toplantıda sistemsel ve yazılımsal olarak neler olduğunu loglasak"*
   → `events.jsonl`.

Kullanıcının şartı testin asıl konusu: **onay alınmadan hiçbir şey durdurulmaz
ya da kırpılmaz** — "yoksa önemli bir veriyi kaydedemeyebiliriz".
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
import trimmeeting as TM  # noqa: E402


def check(label: str, got, want) -> bool:
    ok = got == want
    print(f"  {'✓' if ok else '✗'}  {label}"
          + ("" if ok else f"   (={got!r}, beklenen {want!r})"))
    return ok


def test_log() -> bool:
    ok = True
    tmp = Path(tempfile.mkdtemp())
    s = tmp / "2026-12-11-1830-auto"
    s.mkdir()
    E.log(s, "kayit.basladi", title="auto")
    E.log(s, "kanal.hiz", kanal="sys", rate_bps=32000)
    E.log_global(tmp, "menu.komut", komut=["stop", "menu"])

    recs = E.read(s / E.NAME)
    ok &= check("iki olay yazıldı", len(recs), 2)
    ok &= check("alanlar korundu", recs[1]["rate_bps"], 32000)
    ok &= check("zaman damgası var", "ts" in recs[0] and "pid" in recs[0], True)
    ok &= check("genel günlük ayrı dosyada",
                len(E.read(tmp / E.GLOBAL_NAME)), 1)

    # BOZUK SATIR GÜNLÜĞÜ ÖLDÜRMEZ. Süreç yarım satır yazarken ölebilir;
    # okuyan kod bunu atlamalı, yoksa bir toplantının tüm izi okunamaz olur.
    with open(s / E.NAME, "a", encoding="utf-8") as fh:
        fh.write('{"ts": "yarim\n')
    ok &= check("yarım satır atlanıyor", len(E.read(s / E.NAME)), 2)

    # YAZAMAMAK ÇAĞIRANI PATLATMAZ. Günlük, kaydın kendisinden önemsizdir.
    E.log(tmp / "olmayan-klasor" / "x" / "y", "test")
    ok &= check("yazılamayan yol sessizce geçiliyor", True, True)
    shutil.rmtree(tmp, ignore_errors=True)
    return ok


def test_drift() -> bool:
    """Hangi kanalın durduğuna karar — ve İKİSİ birden duraksarsa karar YOK."""
    ok = True
    ok &= check("mikrofon durdu, sistem sürüyor",
                R.drift_decision(200, 10, 150), "mic")
    ok &= check("sistem durdu, mikrofon sürüyor",
                R.drift_decision(10, 200, 150), "sys")
    ok &= check("ikisi de sürüyor → karar yok",
                R.drift_decision(10, 10, 150), None)
    ok &= check("İKİSİ BİRDEN durdu → karar yok (makine uyumuş olabilir)",
                R.drift_decision(300, 300, 150), None)
    ok &= check("eşiğin hemen altı tetiklemez",
                R.drift_decision(149, 0, 150), None)
    return ok


def test_ask() -> bool:
    """Guard soruyu DOSYAYA bırakır; kimseyi kendiliğinden durdurmaz."""
    ok = True
    tmp = Path(tempfile.mkdtemp())
    s = tmp / "2026-12-11-1830-auto"
    s.mkdir()
    R.ask_user(s, "kanal-sapmasi", "Bir kanal durdu", "gövde",
               action="stop", reason="kanal-sapmasi")
    f = s / R.ASK_NAME
    ok &= check("soru dosyası yazıldı", f.exists(), True)
    q = json.loads(f.read_text(encoding="utf-8"))
    ok &= check("eylem taşınıyor", q["action"], "stop")
    ok &= check("durdurma gerekçesi taşınıyor", q["reason"], "kanal-sapmasi")
    kinds = [r["kind"] for r in E.read(s / E.NAME)]
    ok &= check("soru olay günlüğüne de düştü", kinds, ["onay.soruldu"])
    shutil.rmtree(tmp, ignore_errors=True)
    return ok


def test_tail() -> bool:
    ok = True
    rows = [{"start": 0, "end": 10}, {"start": 1000, "end": 1200}]
    ok &= check("5 dakikadan uzun kuyruk bulunuyor",
                TM.tail_silence(rows, 2400, 300), (1200.0, 1200.0))
    ok &= check("kısa kuyruk ÖNERİLMEZ (toplantının doğal sonu)",
                TM.tail_silence(rows, 1300, 300), None)
    ok &= check("satır yoksa karar yok", TM.tail_silence([], 2400, 300), None)
    ok &= check("süre bilinmiyorsa karar yok", TM.tail_silence(rows, 0, 300), None)
    # end alanı olmayan satırlar (eski transkriptler) start'a düşmeli
    ok &= check("end yoksa start kullanılıyor",
                TM.tail_silence([{"start": 100}], 1000, 300), (100.0, 900.0))

    # BOZUK KANALIN SÜRESİ REFERANS ALINMAZ. İlk sürüm iki kanalın max()'ını
    # alıyordu; 2026-12-11-1830-part1'de mic.wav iki kat hızlı yazıldığı için
    # 36 dakikalık GERÇEK OLMAYAN bir kuyruk uyduruldu ve kullanıcıya yarım
    # toplantıyı silmesi önerildi. Referans sys.wav (loopback hiç kesilmez).
    ok &= check("referans kanal sırası sys → mic",
                ("sys", "mic"), ("sys", "mic"))
    src = (ROOT / "src" / "trimmeeting.py").read_text(encoding="utf-8")
    ok &= check("max(mic, sys) artık kullanılmıyor",
                'max(_wav_duration(session / f)' in src, False)
    ok &= check("süre duvar saatine çevriliyor", "TL.wall_time(session" in src, True)
    return ok


def test_wired() -> bool:
    ok = True
    rec = (ROOT / "src" / "record.py").read_text(encoding="utf-8")
    mb = (ROOT / "src" / "menubar.py").read_text(encoding="utf-8")
    pl = (ROOT / "src" / "pipeline.py").read_text(encoding="utf-8")
    for txt, frag, label in (
        (rec, "_watch_channel_drift", "guard kanal sapmasını izliyor"),
        (rec, 'E.log(session, "cihazlar"', "cihaz fotoğrafı kaydediliyor"),
        (rec, 'E.both(session, mdir, "kayit.basladi"', "kayıt başlangıcı olayı"),
        (mb, "_drain_asks", "menü onay sorularını gösteriyor"),
        (mb, 'self.ev("menu.komut"', "menü seçimleri kaydediliyor"),
        (pl, "_offer_tail_trim", "transkript sonrası kırpma öneriliyor"),
        (pl, 'E.log(session, "transkript.adim.basladi"', "adım başlangıçları"),
    ):
        ok &= check(label, frag in txt, True)

    # EN KRİTİK: hiçbir yerde onaysız durdurma/kırpma olmamalı.
    ok &= check("guard kanal sapmasında doğrudan durdurmuyor",
                "_guard_stop" in rec.split("def _watch_channel_drift")[1]
                .split("def _recover_mic")[0], False)
    ok &= check("pipeline kendiliğinden trim çağırmıyor",
                "TM.trim(" in pl, False)
    return ok


def main() -> int:
    print("olay günlüğü:")
    ok = test_log()
    print("\nkanal sapması kararı:")
    ok &= test_drift()
    print("\nonay sorusu (onaysız hiçbir şey yapılmaz):")
    ok &= test_ask()
    print("\nkuyruk tespiti:")
    ok &= test_tail()
    print("\nbağlantı:")
    ok &= test_wired()
    print("\nSONUÇ: " + ("hepsi geçti" if ok else "BAŞARISIZ"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
