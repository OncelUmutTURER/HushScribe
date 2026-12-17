"""Eski ham yedek (`*-transcript.raw.md`) yeni transkriptin üstüne YAZILMAMALI.

YAŞANAN HATA. `fixterms.fix()` klasörde bir ham yedek bulursa metni oradan alıyor
("ham hâlden yeniden uygula"). Toplantı YENİDEN transkript edilince o ham yedek
önceki çalıştırmaya aitti: yeni transcript.md yazılıyor, hemen ardından eski metinle
eziliyordu. transcript.json yeni, transcript.md eski kalıyordu ve hiçbir uyarı yoktu.
2026-12-17'de 129 ham yedek tarandı: 124'ü kendi transcript.json'uyla satır satır
aynı, 5'i değil; üçünde json ile md aynı saniyede yazılmış ama md eski metni taşıyor.

Kural: ham yedek ancak transcript.json'daki satırlarla birebir aynıysa BU transkriptin
hamıdır. Doğrulanamıyorsa transcript.md'ye dokunulmaz ve söylenir.

Negatif testler önce: asıl risk yeni metni kaybetmek.
"""
import contextlib
import io
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import fixterms  # noqa: E402
import pipeline  # noqa: E402

fixterms.GLOSSARY = ROOT / "tests" / "fixtures" / "test-glossary.md"
RULES = fixterms.load_rules()
CFG = {"me": {"label": "Me"}, "transcribe": {"fix_terms": True}}
STAMP = "2026-01-02-0304"

OLD = [{"start": 0.0, "end": 4.0, "speaker": "SPEAKER_00", "text": "Eski metin, Laptone burada."}]
NEW = [{"start": 0.0, "end": 4.0, "speaker": "Me", "text": "Yeni metin, Blue Falcon geldi."},
       {"start": 5.0, "end": 8.0, "speaker": "SPEAKER_00", "text": "Bu satır da yeni."}]
NEW_PLAIN = [{"start": 0.0, "end": 4.0, "speaker": "Me", "text": "Yeni metin, düzeltilecek terim yok."}]

ok = True


def check(label: str, good: bool) -> None:
    global ok
    ok &= bool(good)
    print(f"  {'✓' if good else '✗'}  {label}")


def meta(rows):
    return {"title": "t", "duration": rows[-1]["end"], "mic_segments": 1, "sys_segments": 1,
            "mic_lang": "tr", "sys_lang": "tr"}


def write(d: Path, rows, cfg=CFG) -> str:
    """write_transcript'i çalıştırır, ekrana yazdığını döndürür."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        pipeline.write_transcript(d, rows, meta(rows), cfg)
    return out.getvalue()


def quiet(fn, *a):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        r = fn(*a)
    return r, out.getvalue()


class Session:
    def __enter__(self) -> Path:
        self.tmp = Path(tempfile.mkdtemp())
        d = self.tmp / f"{STAMP}-test"
        d.mkdir()
        return d

    def __exit__(self, *a):
        shutil.rmtree(self.tmp, ignore_errors=True)


def md(d):
    return (d / f"{STAMP}-transcript.md").read_text(encoding="utf-8")


def raw(d):
    return d / f"{STAMP}-transcript.raw.md"


def anywhere(d: Path, text: str) -> bool:
    return any(text in p.read_text(encoding="utf-8") for p in d.glob("*.md"))


print("yeniden transkript: yeni metin kaybolmamalı")
with Session() as d:
    write(d, OLD)
    check("(kurulum) ilk çalıştırma ham yedek bıraktı", raw(d).exists())
    write(d, NEW)
    check("transcript.md YENİ metni taşıyor", "Yeni metin" in md(d) and "Bu satır da yeni" in md(d))
    check("eski metin transcript.md'ye geri dönmedi", "Eski metin" not in md(d))
    check("yeni metne terim düzeltmesi yine uygulandı", "BlueFalcon" in md(d))
    check("ham yedek artık yeni çalıştırmanın hamı",
          raw(d).exists() and "Blue Falcon" in raw(d).read_text(encoding="utf-8"))
    check("eski ham metin silinmedi, kenara alındı", anywhere(d, "Laptone"))

print("\nyeni metinde düzeltilecek terim yoksa da")
with Session() as d:
    write(d, OLD)
    write(d, NEW_PLAIN)
    check("transcript.md YENİ metni taşıyor", "Yeni metin" in md(d) and "Eski metin" not in md(d))
    quiet(fixterms.undo, d)
    check("--undo eski çalıştırmanın metnini geri getirmiyor",
          "Yeni metin" in md(d) and "Eski metin" not in md(d))

print("\nterim düzeltme kapalıyken de")
with Session() as d:
    write(d, OLD)
    write(d, NEW, {**CFG, "transcribe": {"fix_terms": False}})
    quiet(fixterms.fix, d, RULES)
    check("sonradan `meet fixterms` eski metni getirmiyor",
          "Yeni metin" in md(d) and "Eski metin" not in md(d))

print("\n`meet fixterms`: ham yedek bu transkripte ait değilse dokunma")
for label, breaker in (
        ("ham yedek başka çalıştırmadan", None),
        ("transcript.json yok, doğrulanamıyor", lambda p: p.unlink()),
        ("transcript.json bozuk, doğrulanamıyor", lambda p: p.write_text("{", encoding="utf-8"))):
    with Session() as d:
        write(d, NEW)
        if breaker:
            breaker(d / f"{STAMP}-transcript.json")
        else:
            raw(d).write_text("**[00:00:00] SPEAKER_00:** Eski metin, Laptone.\n", encoding="utf-8")
        before, raw_before = md(d), raw(d).read_text(encoding="utf-8")
        n, said = quiet(fixterms.fix, d, RULES)
        check(f"{label}: transcript.md aynen duruyor", md(d) == before and n == 0)
        check(f"{label}: sessiz kalmadı, uyardı", "⚠" in said)
        undone, said = quiet(fixterms.undo, d)
        check(f"{label}: --undo reddetti, ham yedek yerinde",
              not undone and md(d) == before and raw(d).exists()
              and raw(d).read_text(encoding="utf-8") == raw_before and "⚠" in said)

print("\nham yedek bu transkripte AİTSE eski davranış sürüyor")
with Session() as d:
    write(d, NEW)
    p = d / f"{STAMP}-transcript.md"
    p.write_text(md(d).replace("geldi", "YANLIŞ DÜZELTME"), encoding="utf-8")
    n, _ = quiet(fixterms.fix, d, RULES)
    check("ham hâlden yeniden uygulandı, eski yanlış düzeltme geri alındı",
          n == 1 and "YANLIŞ" not in md(d) and "BlueFalcon geldi" in md(d))
    undone, _ = quiet(fixterms.undo, d)
    check("--undo çalışıyor", undone and "Blue Falcon geldi" in md(d) and not raw(d).exists())
with Session() as d:
    multi = [{"start": 0.0, "end": 1.0, "speaker": "Me", "text": "Blue Falcon\niki satırlı"}]
    write(d, multi)
    n, said = quiet(fixterms.fix, d, RULES)
    check("satır sonu içeren metin yanlışlıkla 'yabancı' sayılmıyor", n == 1 and "⚠" not in said)

print("\nSONUÇ: " + ("hepsi geçti" if ok else "BAŞARISIZ"))
sys.exit(0 if ok else 1)
