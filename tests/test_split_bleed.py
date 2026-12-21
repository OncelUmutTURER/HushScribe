"""Sızıntı filtresi segment attıysa bölme mutabakatı yine doğru karar vermeli.

Kullanıcının bildirdiği durum (2026-12-21 kaydı, `meet split`):
"mic_segments: 371 ≠ 372". Satır kaybı yoktu. Meta'daki `mic_segments` / `mic_langs`
whisper'ın ham çıktısından yazılıyor, sonra `drop_bleed` bir mic segmentini atıyor
(`bleed_dropped: 1`). Bölme satırları sayıp filtre öncesi sayıyla karşılaştırıyordu.
Ölçüldü: 248 transkriptin 8'inde filtre segment atmış, 8'inde de fark tam
`bleed_dropped` kadar.

ÖNCE NEGATİFLER: atılanlar BİREBİR doğrulanamıyorsa bölme reddedilmeli, gerçek bir
satır kaybı "sızıntıydı" diye örtülmemeli, reddedilen bölme hiçbir şey yazmamalı.
"""
import json
import shutil
import struct
import sys
import tempfile
import wave
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import splitmeeting as S  # noqa: E402

DUR = 400.0


def make_wav(path: Path, seconds: float, sr: int = 16000) -> None:
    n = int(seconds * sr)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(struct.pack(f"<{n}h", *([1000] * n)))


def whisper_mic() -> list[dict]:
    """10 mic segmenti; sonuncusu karşı tarafın vedasıyla çakışan bir veda."""
    segs = []
    for i in range(9):
        t = i * 40.0 + 5
        segs.append({"start": t, "end": t + 3, "text": f"mic {i}",
                     "lang": "en" if i == 3 else "tr"})
    segs.append({"start": 385.0, "end": 388.0, "text": "Görüşmek üzere.", "lang": "tr"})
    return segs


def sys_rows() -> list[dict]:
    rows = []
    for i in range(9):
        t = i * 40.0 + 20
        rows.append({"start": t, "end": t + 3, "text": f"sys {i}", "lang": "tr",
                     "speaker": "SPEAKER_00", "channel": "sys"})
    rows.append({"start": 385.5, "end": 387.5, "text": "Tamam görüşmek üzere.",
                 "lang": "tr", "speaker": "SPEAKER_00", "channel": "sys"})
    return rows


def make_meeting(parent: Path, *, work: str | None = "_work", segs=None,
                 drop_texts=("Görüşmek üzere.",), lose_mic: int = 0, lose_sys: int = 0,
                 edit_text: bool = False, bleed_dropped: int | None = None,
                 work_segs: list | None = None,
                 dropped_langs: dict | None = None) -> Path:
    """Gerçek pipeline'ın yazdığı şekilde bir toplantı.

    meta: whisper sayıları (filtre öncesi) + bleed_dropped. Satırlar: filtre sonrası.
    work: mic.transcript.json nerede — "_work", "" (kök) ya da None (hiç yok).
    """
    d = parent / "2026-10-01-0900-auto"
    d.mkdir(parents=True)
    make_wav(d / "mic.wav", DUR)
    make_wav(d / "sys.wav", DUR)
    segs = segs if segs is not None else whisper_mic()
    srows = sys_rows()
    left = list(drop_texts)
    mic = []
    for s in segs:
        if s["text"] in left:
            left.remove(s["text"])
            continue
        mic.append({**s, "speaker": "Ben", "channel": "mic"})
    if lose_mic:                       # GERÇEK kayıp: sızıntıyla ilgisi yok
        mic = mic[:-1 - lose_mic] + mic[-1:]
    if lose_sys:
        srows = srows[lose_sys:]
    if edit_text:
        mic[0] = {**mic[0], "text": "elle değiştirilmiş"}
    rows = sorted(mic + srows, key=lambda r: r["start"])
    langs = dict(Counter(s["lang"] for s in segs))
    meta = {"title": d.name, "duration": DUR,
            "mic_segments": len(segs), "sys_segments": len(sys_rows()),
            "mic_lang": "tr", "sys_lang": "tr",
            "mic_langs": langs, "sys_langs": {"tr": len(sys_rows())},
            "speakers": ["SPEAKER_00"],
            "bleed_dropped": len(drop_texts) if bleed_dropped is None else bleed_dropped}
    if dropped_langs is not None:
        meta["bleed_dropped_langs"] = dropped_langs
    (d / "2026-10-01-0900-transcript.json").write_text(
        json.dumps({"meta": meta, "rows": rows}, ensure_ascii=False), encoding="utf-8")
    (d / "2026-10-01-0900-transcript.md").write_text("# t\n", encoding="utf-8")
    if work is not None:
        w = d / work if work else d
        w.mkdir(exist_ok=True)
        ws = work_segs if work_segs is not None else segs
        (w / "mic.transcript.json").write_text(json.dumps(
            {"languages_used": dict(Counter(s["lang"] for s in ws)), "segments": ws},
            ensure_ascii=False),
            encoding="utf-8")
    return d


def snapshot(d: Path) -> dict:
    return {str(p.relative_to(d)): p.read_bytes() for p in d.rglob("*") if p.is_file()}


def expect_refused(label: str, needle: str | None = None, **kw) -> bool:
    tmp = Path(tempfile.mkdtemp())
    try:
        d = make_meeting(tmp, **kw)
        before = snapshot(d)
        msg = None
        try:
            S.split(d, 200.0)
        except SystemExit as e:
            msg = str(e.code)
        others = sorted(p.name for p in tmp.iterdir() if p != d)
        good = (msg is not None and msg.startswith("\nHATA") and not others
                and snapshot(d) == before
                and (needle is None or needle in msg))
        print(f"  {'✓' if good else '✗'}  REDDEDİLDİ: {label}")
        if not good:
            print(f"       mesaj={msg!r} yeni klasör={others} "
                  f"orijinal değişti={snapshot(d) != before}")
        return good
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def expect_split(label: str, **kw) -> bool:
    tmp = Path(tempfile.mkdtemp())
    try:
        d = make_meeting(tmp, **kw)
        try:
            S.split(d, 200.0)
        except SystemExit as e:
            print(f"  ✗  BÖLÜNDÜ: {label} — reddedildi: {e.code}")
            return False
        halves = [json.loads(next(p.glob("*-transcript.json")).read_text("utf-8"))
                  for p in sorted(tmp.iterdir()) if p.name.endswith(("part1", "part2"))]
        mic = sum(h["meta"]["mic_segments"] for h in halves)
        langs = sum((Counter(h["meta"]["mic_langs"]) for h in halves), Counter())
        good = (len(halves) == 2 and mic == 9 and dict(langs) == {"tr": 8, "en": 1}
                and all("bleed_dropped" not in h["meta"] for h in halves))
        print(f"  {'✓' if good else '✗'}  BÖLÜNDÜ: {label} "
              f"(yarılar mic {mic}, {dict(langs)})")
        return good
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    ok = True
    print("Negatifler — bölme REDDEDİLMELİ, hiçbir şey yazılmamalı:")
    # 1. Hangi segmentin atıldığını gösteren kanıt yoksa tahmin etme.
    ok &= expect_refused("sızıntı var ama mic.transcript.json yok",
                         needle="sızıntı", work=None)
    # 2. Sızıntının yanında GERÇEK bir satır kaybı: örtülmemeli.
    ok &= expect_refused("1 sızıntı + 1 gerçek mic satırı kaybı", lose_mic=1)
    # 3. sys kaybı sızıntı yoluyla gizlenmemeli.
    ok &= expect_refused("1 sızıntı + 1 sys satırı kaybı", lose_sys=1)
    # 4. Whisper çıktısı meta'yı tutmuyor (sonradan yeniden transkript edilmiş olabilir).
    ok &= expect_refused("mic.transcript.json meta'daki sayıyı tutmuyor",
                         work_segs=whisper_mic() + [{"start": 390.0, "end": 391.0,
                                                     "text": "fazla", "lang": "tr"}])
    # 5. Satır metni whisper'da yok: eşleme güvenilmez.
    ok &= expect_refused("satır metni whisper çıktısında yok", edit_text=True)
    # 6. Atılanla aynı metin farklı dilde de var: atılanın dili bilinemez.
    amb = whisper_mic()
    amb[0] = {**amb[0], "text": "Görüşmek üzere.", "lang": "en"}
    ok &= expect_refused("atılan segmentin dili belirsiz", segs=amb)
    # 7. Eski davranış korunuyor: sızıntı yokken kayıp hâlâ yakalanıyor.
    ok &= expect_refused("sızıntı yok, 1 mic satırı kayıp",
                         drop_texts=("Görüşmek üzere.",), bleed_dropped=0)
    # 8. Yeni meta, tutarsız: bleed_dropped_langs toplamı bleed_dropped'u tutmuyor.
    ok &= expect_refused("bleed_dropped_langs toplamı tutmuyor", work=None,
                         dropped_langs={"tr": 2})

    print("\nPozitifler — bölme YAPILMALI:")
    ok &= expect_split("mic.transcript.json _work/ içinde (kullanıcının durumu)")
    ok &= expect_split("mic.transcript.json kökte (toplanmamış klasör)", work="")
    ok &= expect_split("yeni meta: bleed_dropped_langs var, whisper dosyası gerekmez",
                       work=None, dropped_langs={"tr": 1})

    # Pipeline yeni transkriptlerde atılanların dilini yazmalı.
    import pipeline as P
    segs = whisper_mic()
    merged = P.merge(segs, sys_rows(), "Ben")
    kept, n = P.drop_bleed(merged, "Ben")
    langs = P.bleed_dropped_langs(merged, kept)
    good = n == 1 and langs == {"tr": 1}
    print(f"\n  {'✓' if good else '✗'}  pipeline atılanların dilini sayıyor: {n}, {langs}")
    ok &= good
    kept0 = P.bleed_dropped_langs(merged, merged)
    good = kept0 == {}
    print(f"  {'✓' if good else '✗'}  hiçbir şey atılmadıysa boş: {kept0}")
    ok &= good

    print("\nSONUÇ: " + ("hepsi geçti" if ok else "BAŞARISIZ"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
