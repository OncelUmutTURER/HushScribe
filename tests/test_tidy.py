"""Biten toplantının çalışma dosyaları `_work/` içine toplanır — ama yalnızca onlar.

İSTEK (2026-12-18). Kullanıcı: "toplantı klasörlerinde çok fazla dosya oluyor …
ana klasörde sadece sys.wav, mic.wav, transcript.json ve action-items.md dosyaları
kalmalı". 2026-12-17-1930-auto klasöründe 31 dosya vardı, 26'sı log, kanal
transkripti, harita ya da parça logu. transcript.md de kökte kalıyor: rapor
skill'i onu okuyor ve paylaşılan dosya o.

RİSK. Toplama dosya TAŞIR; yanlış dosyayı taşımak ya da taşınan dosyayı
bulamamak, sessizce yanlış sonuç demek: onarılmış bir mikrofonu ikinci kez
"onarmak", eski ham yedeği yeni transkriptin üstüne yazmak, zaman haritasını
kuramamak. Bu yüzden negatif testler önce: neyin TAŞINMAYACAĞI, ne zaman
DOKUNULMAYACAĞI, neyin ÜSTÜNE YAZILMAYACAĞI.
"""
import contextlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import common  # noqa: E402
import events as E  # noqa: E402
import fixterms  # noqa: E402
import pipeline  # noqa: E402
import repairmic  # noqa: E402
import tidy  # noqa: E402
import timeline as TL  # noqa: E402

fixterms.GLOSSARY = ROOT / "tests" / "fixtures" / "test-glossary.md"
RULES = fixterms.load_rules()
CFG = {"me": {"label": "Me"}, "transcribe": {"fix_terms": True}}
STAMP = "2026-01-02-0304"

# Gerçek bir toplantıda kökte duran dosyalar (2026-12-17-1930-auto'dan, adlar aynen).
KEEP = ["mic.wav", "sys.wav", f"{STAMP}-transcript.md", f"{STAMP}-transcript.json",
        f"{STAMP}-action-items.md"]
WORK = ["process.log", "events.jsonl", "timeline.json", "sys.diarization.json",
        "sys.transcript.json", "mic.transcript.json", "stop.log", "mic.parts.json",
        "mic.part14.log", "mic.part14.wav", "sys.ffmpeg.log", "guard.log",
        "mic.part01.log", "mic.part13.log", "start.log", "lang_markers.json",
        f"{STAMP}-transcript.raw.md", f"{STAMP}-corrections.md",
        f"{STAMP}-action-items.superseded.md", "SOURCE.md",
        "mic.repair.json", "mic.f32-as-s16.wav"]
# Kullanıcının koyduğu ya da elle adlandırdığı dosyalar (Meetings'te gerçekten var).
USER = ["Attendees.png", f"{STAMP}-transcript v2.json", "sys-proj.llc",
        "notlar.md", "events.jsonl.bak", "guard.log.txt", "transcript (2026-01-02-0304).md"]
HIDDEN = [".skip", ".warn.jsonl", ".ask.json", ".DS_Store"]

ok = True


def check(label: str, good: bool) -> None:
    global ok
    ok &= bool(good)
    print(f"  {'✓' if good else '✗'}  {label}")


def quiet(fn, *a, **kw):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        r = fn(*a, **kw)
    return r, out.getvalue()


class Session:
    """Geçici toplantı klasörü. Varsayılan: kayıt yok, transkript çalışmıyor."""

    def __init__(self, files=(), state=None, running=None):
        self.files, self.state, self.running = files, state, running

    def __enter__(self) -> Path:
        self.tmp = Path(tempfile.mkdtemp())
        d = self.tmp / f"{STAMP}-auto"
        d.mkdir()
        for n in self.files:
            (d / n).write_text(f"icerik:{n}\n", encoding="utf-8")
        self._rs, self._tr = tidy.read_state, tidy.transcribing
        st = self.state
        tidy.read_state = (lambda: {"session_dir": str(d)}) if st == "this" else \
            (lambda: st)
        run = self.running
        if isinstance(run, Exception):
            def boom(_s):
                raise run
            tidy.transcribing = boom
        else:
            tidy.transcribing = lambda _s: list(run or [])
        return d

    def __exit__(self, *a):
        tidy.read_state, tidy.transcribing = self._rs, self._tr
        shutil.rmtree(self.tmp, ignore_errors=True)


def root_names(d: Path) -> set:
    return {p.name for p in d.iterdir() if p.is_file()}


def work_names(d: Path) -> set:
    w = d / common.WORK_DIR
    return {p.name for p in w.iterdir()} if w.is_dir() else set()


# ---------------------------------------------------------------- negatif ---

print("taşınMAYACAK olanlar")
with Session(KEEP + WORK + USER + HIDDEN) as d:
    (d / "_onarim-oncesi-2026-12-17").mkdir()
    (d / "_onarim-oncesi-2026-12-17" / "mic.wav").write_text("eski")
    res, _ = quiet(tidy.tidy, d)
    check("ses, transkript, rapor kökte", all((d / n).exists() for n in KEEP))
    check("kullanıcının dosyaları kökte (elle adlandırılmış kopyalar dahil)",
          all((d / n).exists() for n in USER))
    check("gizli dosyalar kökte", all((d / n).exists() for n in HIDDEN))
    check("alt klasörler yerinde, içleri dokunulmamış",
          (d / "_onarim-oncesi-2026-12-17" / "mic.wav").read_text() == "eski")
    check("_work/ içinde bilinen çalışma dosyalarından başka bir şey yok",
          work_names(d) == set(WORK))
    check("içerikler taşınırken değişmedi",
          all((d / "_work" / n).read_text(encoding="utf-8").startswith(f"icerik:{n}")
              for n in WORK if n != "events.jsonl"))

print("\nyeniden adlandırılmış eski çıktılar da kalır")
with Session(["mic.wav", "sys.wav", "transcript.md", "transcript.json", "action-items.md",
              "guard.log"]) as d:
    quiet(tidy.tidy, d)
    check("düz transcript.md / transcript.json / action-items.md kökte",
          {"transcript.md", "transcript.json", "action-items.md"} <= root_names(d))

print("\nelle adlandırılmış klasör: ham yedek damgası klasör adının kendisi")
with tempfile.TemporaryDirectory() as t:
    d = Path(t) / "Müşteri toplantısı"
    d.mkdir()
    check("başka toplantının ham yedeği çalışma dosyası sayılmaz",
          not common.is_work_file(d, f"{STAMP}-transcript.raw.md"))
    check("kendi ham yedeği sayılır",
          common.is_work_file(d, "Müşteri toplantısı-transcript.raw.md"))

print("\nkayıt sürerken DOKUNULMAZ")
with Session(KEEP + WORK, state="this") as d:
    res, _ = quiet(tidy.tidy, d)
    check("reddetti ve sebebini söyledi", res["refused"] == "kayıt sürüyor")
    check("hiçbir dosya taşınmadı, _work/ açılmadı",
          root_names(d) == set(KEEP + WORK) and not (d / "_work").exists())

print("\nBAŞKA bir toplantı kaydedilirken bu klasör toplanabilir")
with Session(["guard.log"], state={"session_dir": "/baska/2026-01-02-0400-auto"}) as d:
    res, _ = quiet(tidy.tidy, d)
    check("taşındı", res["refused"] is None and (d / "_work" / "guard.log").exists())

print("\ndurdurma sürerken (canlı .stop.lock) DOKUNULMAZ")
# Önce negatif: canlı ama İLGİSİZ bir pid (yeniden kullanılmış) engellememeli.
# 2026-12-15-2047-auto: kilitteki 71823 artık AccessibilityVisualsAgent'tı.
stranger = subprocess.Popen(["sleep", "30"])
sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)",
                            "record.py", "stop"])
try:
    with Session(KEEP + WORK) as d:
        (d / ".stop.lock").write_text(str(stranger.pid))
        res, _ = quiet(tidy.tidy, d)
        check("canlı ama ilgisiz pid (yeniden kullanılmış) engellemez",
              res["refused"] is None and (d / "_work" / "guard.log").exists())
    with Session(KEEP + WORK) as d:
        (d / ".stop.lock").write_text(str(sleeper.pid))
        res, _ = quiet(tidy.tidy, d)
        check("record.py durdurması sürerken reddetti",
              res["refused"] and "durdurma" in res["refused"])
        check("hiçbir dosya taşınmadı", not (d / "_work").exists())
finally:
    for child in (stranger, sleeper):
        child.kill()
        child.wait()
with Session(["guard.log"]) as d:
    (d / ".stop.lock").write_text(str(sleeper.pid))      # artık ölü: bayat kilit
    res, _ = quiet(tidy.tidy, d)
    check("bayat kilit (ölü pid) engellemez — 59 klasörde böyle kilit var",
          res["refused"] is None and (d / "_work" / "guard.log").exists())

print("\ntranskript BAŞKA bir süreçte çalışırken DOKUNULMAZ")
with Session(KEEP + WORK, running=[4242]) as d:
    res, _ = quiet(tidy.tidy, d)
    check("reddetti", "transkript çalışıyor" in (res["refused"] or ""))
    check("hiçbir dosya taşınmadı", not (d / "_work").exists())
with Session(KEEP + WORK, running=OSError("pgrep yok")) as d:
    res, _ = quiet(tidy.tidy, d)
    check("süreç sorgulanamazsa da dokunmaz (güvenli taraf)",
          "sorgulanamadı" in (res["refused"] or "") and not (d / "_work").exists())
check("pipeline kendi pid'ini 'çalışan transkript' saymaz",
      __import__("os").getpid() not in tidy.transcribing(Path("/yok/klasor")))

print("\nhiçbir dosyanın ÜSTÜNE YAZILMAZ")
with Session(["guard.log", "timeline.json"]) as d:
    (d / "_work").mkdir()
    (d / "_work" / "guard.log").write_text("ESKI guard")
    res, _ = quiet(tidy.tidy, d)
    check("_work/guard.log aynen duruyor", (d / "_work" / "guard.log").read_text() == "ESKI guard")
    check("kökteki guard.log da yerinde, çakışma raporlandı",
          (d / "guard.log").exists() and "guard.log" in res["conflict"])
    check("çakışmayan dosya yine taşındı", (d / "_work" / "timeline.json").exists())

print("\n--dry-run hiçbir şey taşımaz")
with Session(KEEP + WORK) as d:
    res, _ = quiet(tidy.tidy, d, dry=True)
    check("taşınacakları listeledi", set(res["moved"]) == set(WORK))
    check("kök aynen duruyor, _work/ yok",
          root_names(d) == set(KEEP + WORK) and not (d / "_work").exists())

print("\nonarılmış mikrofon toplandıktan sonra İKİNCİ KEZ onarılmaz")
with Session(KEEP + ["mic.repair.json", "mic.f32-as-s16.wav"]) as d:
    quiet(tidy.tidy, d)
    check("(kurulum) işaret ve orijinal _work/ içinde",
          (d / "_work" / "mic.repair.json").exists() and not (d / "mic.repair.json").exists())
    m = repairmic.measure(d)
    check("measure: 'zaten onarılmış', onarılabilir DEĞİL",
          not m["repairable"] and "zaten onarılmış" in m.get("reason", ""))

print("\ntoplanmış klasörde eski ham yedek yeni transkriptin üstüne yazılmaz")
OLD = [{"start": 0.0, "end": 4.0, "speaker": "SPEAKER_00", "text": "Eski metin, Laptone burada."}]
NEW = [{"start": 0.0, "end": 4.0, "speaker": "Me", "text": "Yeni metin, Blue Falcon geldi."}]


def meta(rows):
    return {"title": "t", "duration": rows[-1]["end"], "mic_segments": 1, "sys_segments": 1,
            "mic_lang": "tr", "sys_lang": "tr"}


def md(d):
    return (d / f"{STAMP}-transcript.md").read_text(encoding="utf-8")


for where in ("_work", "kök + _work"):
    with Session(["mic.wav", "sys.wav"]) as d:
        quiet(pipeline.write_transcript, d, OLD, meta(OLD), CFG)
        quiet(tidy.tidy, d)
        rawname = f"{STAMP}-transcript.raw.md"
        check(f"[{where}] (kurulum) ham yedek _work/ içinde",
              (d / "_work" / rawname).exists() and not (d / rawname).exists())
        if where != "_work":
            # eski sürümle çalışan bir süreç köke de bir ham yedek bırakmış
            shutil.copy(d / "_work" / rawname, d / rawname)
        quiet(pipeline.write_transcript, d, NEW, meta(NEW), CFG)
        check(f"[{where}] transcript.md YENİ metni taşıyor",
              "Yeni metin" in md(d) and "Eski metin" not in md(d))
        check(f"[{where}] yeni ham yedek _work/ içine yazıldı, kökte ham yedek yok",
              (d / "_work" / rawname).is_file()
              and "Blue Falcon" in (d / "_work" / rawname).read_text(encoding="utf-8")
              and not (d / rawname).exists())
        check(f"[{where}] eski ham metin silinmedi, kenara alındı",
              any("Laptone" in p.read_text(encoding="utf-8")
                  for p in common.work_glob(d, "*.superseded.md")))
        _, said = quiet(fixterms.undo, d)
        check(f"[{where}] --undo toplanmış klasörde çalışıyor (yeni hâle döner)",
              "Blue Falcon" in md(d) and "Eski metin" not in md(d))

# ---------------------------------------------------------------- pozitif ---

print("\ntaşınması gerekenler")
with Session(KEEP + WORK) as d:
    res, _ = quiet(tidy.tidy, d)
    check("kökte yalnızca ses, transkript ve rapor kaldı", root_names(d) == set(KEEP))
    check("bütün çalışma dosyaları _work/ içinde", work_names(d) == set(WORK))
    res2, _ = quiet(tidy.tidy, d)
    check("ikinci çalıştırma hiçbir şey yapmaz",
          not res2["moved"] and not res2["conflict"] and root_names(d) == set(KEEP))
    recs = E.read(d / "_work" / "events.jsonl")
    check("ne yaptığını olay günlüğüne yazdı",
          any(r.get("kind") == "klasor.toplandi" and r.get("tasinan") == len(WORK)
              for r in recs))

print("\ntoplandıktan sonra yazılan her şey _work/ içine gider")
with Session(KEEP + ["events.jsonl"]) as d:
    quiet(tidy.tidy, d)
    E.log(d, "deneme.olay", x=1)
    check("olay günlüğü _work/events.jsonl'e eklendi, kökte yeni dosya yok",
          not (d / "events.jsonl").exists()
          and any(r.get("kind") == "deneme.olay" for r in E.read(d / "_work" / "events.jsonl")))
    check("yeni bir çalışma dosyası (_work/ varken) oraya yazılır",
          common.work_path(d, "timeline.json") == d / "_work" / "timeline.json")
with Session(["mic.wav"]) as d:
    check("toplanmamış klasörde kök kullanılır (kayıt sürerken)",
          common.work_path(d, "guard.log") == d / "guard.log")

print("\neski sürümün köke eklediği olaylar kaybolmaz")
with Session(KEEP + ["events.jsonl"]) as d:
    (d / "events.jsonl").write_text('{"kind":"a"}\n')
    quiet(tidy.tidy, d)
    (d / "events.jsonl").write_text('{"kind":"b"}\n')    # yeniden başlatılmamış menü çubuğu
    res, _ = quiet(tidy.tidy, d)
    kinds = [r.get("kind") for r in E.read(d / "_work" / "events.jsonl")]
    check("kökteki satırlar _work/events.jsonl sonuna eklendi, sıra korundu",
          kinds.index("a") < kinds.index("b") and "events.jsonl" in res["merged"])
    check("kökte events.jsonl kalmadı", not (d / "events.jsonl").exists())

print("\nzaman haritası toplanmış klasörde de kurulur")
with Session(["mic.wav", "sys.wav", "sys.ffmpeg.log", "mic.part01.log", "mic.part02.log"]) as d:
    (d / "mic.parts.json").write_text(json.dumps({"ref_epoch": 1.0, "parts": [
        {"file": "mic.part01.wav", "log": "mic.part01.log", "delay_s": 0.0, "dur_s": 1},
        {"file": "mic.part02.wav", "log": "mic.part02.log", "delay_s": 5.0, "dur_s": 1}]}))
    before = TL.mic_parts(d)
    quiet(tidy.tidy, d)
    after = TL.mic_parts(d)
    check("parça listesi aynı, loglar _work/ içinden okunuyor, 'tam' kalıyor",
          [x[0] for x in after[0]] == [x[0] for x in before[0]] and after[1] is True
          and all(p.parent.name == "_work" for _, p in after[0]))
    (d / "_work" / "mic.parts.json").unlink()
    fb = TL.mic_parts(d)
    check("parça haritası yoksa _work/ içindeki loglardan türetilir",
          len(fb[0]) == 2 and fb[1] is True)

print()
print("SONUÇ:", "hepsi geçti" if ok else "BAŞARISIZ")
sys.exit(0 if ok else 1)
