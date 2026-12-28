"""Bölünen konuşmacıları sesinden birleştirir, tanıdığı sesleri adıyla yazar.

NEDEN VAR. Diarization tek kişiyi sık sık iki-üç etikete bölüyor ve etiketler isim
taşımıyor. Ölçüldü (2026-12-28, 45 toplantı, community-1'in kendi ses izi modeli):
aynı toplantıda kosinüs benzerliği >= 0.60 olan etiketleri birleştirmek 176 etiketi
140'a indirdi, farklı adlı iki kişi hiç birleşmedi. Aynı kişinin iki toplantıdaki
sesi arasında medyan 0.85, farklı kişilerde 0.16, en yüksek farklı çift 0.61.
İsim eşiği daha sıkı (0.65): 0.60'ta örneği olmayan iki kişi başkasının adını
alıyordu (0.605 ve 0.615), 0.65'te hiçbiri almadı ve doğru isim kaybı olmadı.
Modelin kendi kümeleme ayarları bunu çözmedi (tek kişilik iki toplantıda 3 etiket
en iyi 2'ye indi).

YANLIŞ İSİM, İSİMSİZLİKTEN KÖTÜ. Bu yüzden her adım emin değilse vazgeçer:

- Benzerlik eşiğin altındaysa ya da ikinci adaya fark azsa etiket olduğu gibi kalır.
- Etiketin sesi `MIN_NAME_S` saniyeden azsa isim verilmez.
- İki etiket aynı kişiye benziyor ama BİRBİRİNE benzemiyorsa yalnızca daha benzer
  olan isim alır; öbürü etiketiyle kalır ve sebebi yazılır.
- Bir kişinin örnekleri birbirini tutmuyorsa (aynı adlı iki kişi, yanlış konmuş
  dosya) o kişi tamamen devre dışı kalır.
- Burada ne patlarsa patlasın transkript ham etiketlerle devam eder.

İZ. Ham sıralar `sys.diarization.json` içinde `raw_turns` olarak kalır, hangi
etiketin neden birleştiği ya da isim aldığı `voices` altında ve olay günlüğündedir.

SES KLASÖRÜ. `diarization.voices_dir`, varsayılan `<meetings_dir>/_voices`:

    _voices/Ayşe/2026-08-20-1430-SPEAKER_01.wav
    _voices/Ayşe/telefon-kaydi.m4a
    _voices/_onay-bekleyen/...      '_' ya da '.' ile başlayan klasör KULLANILMAZ

Ses izleri biyometrik veridir: klasör deponun dışında durur, makineden çıkmaz.

    meet voices                                 kim kayıtlı, örnekler sağlam mı
    meet voices add <toplantı> <etiket> <isim> [--pending]
                                                o etiketin sesinden örnek kes
    meet voices test [toplantı]                 ne yapacağını göster, hiçbir şey yazma
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import unicodedata
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

from common import (FFMPEG, load_config, load_env, meetings_dir,  # noqa: E402
                    resolve_session, session_stamp, work_path)

SR = 16000
MIN_CLIP_S = 1.0        # daha kısa sıranın ses izi güvenilmez
MAX_CLIP_S = 8.0        # uzun sıranın ortasındaki bu kadarı yeter
MAX_CLIPS = 16          # etiket başına en uzun bu kadar sıra (ölçümdeki değer)
MIN_NAME_S = 10.0       # isim vermek için etiketin en az bu kadar sesi olmalı
MIN_PROFILE_S = 20.0    # bir kişinin toplam örneği en az bu kadar olmalı
SAMPLE_S = 60.0         # `add` bu kadar ses keser
# Bir kişinin iki örneği bundan az benziyorsa aynı kişi oldukları varsayılmaz.
# Ölçüm: farklı kişilerde p95 = 0.40, aynı kişide p5 = 0.58.
MIN_SELF_SIM = 0.45
CACHE_NAME = ".ses-izleri.json"
PENDING = "_onay-bekleyen"
AUDIO_EXT = {".wav", ".m4a", ".mp3", ".aac", ".flac", ".ogg", ".opus", ".aiff", ".mp4", ".mov"}


class Refuse(Exception):
    """Doğrulanamadığı için yapılmayan iş. Mesajı kullanıcıya gösterilir."""


# ==========================================================================
# Saf hesap: model ve disk yok
# ==========================================================================

def _unit(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return v / n if n > 0 else v


def centroid(vecs: list[np.ndarray], weights: list[float]) -> np.ndarray:
    return _unit(sum(_unit(np.asarray(v, dtype=np.float64)) * w for v, w in zip(vecs, weights)))


def merge_labels(prints: dict[str, tuple[np.ndarray, float]], totals: dict[str, float],
                 threshold: float) -> tuple[dict[str, str], list[dict]]:
    """Sesi aynı olan etiketleri birleştirir: {etiket: kalan etiket}, ne yapıldığı.

    Zincirleme yok: her adımda grubun ORTALAMASI karşılaştırılır. A~B ve B~C diye
    birbirine benzemeyen A ile C tek kişi olmaz. En çok konuşanın etiketi kalır;
    etiketler yeniden numaralanmaz.
    """
    groups = [[k] for k in sorted(prints)]
    log: list[dict] = []

    def mean(g):
        return _unit(sum(prints[k][0] * prints[k][1] for k in g))

    while len(groups) > 1:
        means = [mean(g) for g in groups]
        sim, i, j = max((float(means[i] @ means[j]), i, j)
                        for i in range(len(groups)) for j in range(i + 1, len(groups)))
        if sim < threshold:
            break
        log.append({"etiketler": [sorted(groups[i]), sorted(groups[j])],
                    "benzerlik": round(sim, 3)})
        groups[i] += groups.pop(j)
    mapping = {}
    for g in groups:
        keep = max(g, key=lambda k: (totals.get(k, 0.0), k))
        mapping.update({k: keep for k in g})
    return mapping, log


def name_labels(prints: dict[str, tuple[np.ndarray, float]], profiles: dict[str, np.ndarray],
                threshold: float, margin: float) -> tuple[dict[str, str], list[dict]]:
    """Etiketlere isim verir: {etiket: isim}, her etiket için gerekçe."""
    best: dict[str, tuple[float, str]] = {}
    log: list[dict] = []
    for label in sorted(prints):
        vec, secs = prints[label]
        rank = sorted(((float(vec @ p), n) for n, p in profiles.items()), reverse=True)
        if not rank:
            break
        rec = {"etiket": label, "ses_s": round(secs, 1), "aday": rank[0][1],
               "benzerlik": round(rank[0][0], 3), "isim": None}
        if len(rank) > 1:
            rec["ikinci"], rec["ikinci_benzerlik"] = rank[1][1], round(rank[1][0], 3)
        log.append(rec)
        if rank[0][0] < threshold:
            rec["sebep"] = "benzerlik düşük"
        elif len(rank) > 1 and rank[0][0] - rank[1][0] < margin:
            rec["sebep"] = "iki kişiye de benziyor"
        elif secs < MIN_NAME_S:
            rec["sebep"] = "ses çok kısa"
        else:
            best[label] = rank[0]
    names: dict[str, str] = {}
    for rec in log:
        got = best.get(rec["etiket"])
        if not got:
            continue
        if any(o[1] == got[1] and (o[0], k) > (got[0], rec["etiket"])
               for k, o in best.items()):
            rec["sebep"] = "aynı isme daha çok benzeyen başka etiket var"
            continue
        names[rec["etiket"]] = rec["isim"] = got[1]
    return names, log


def self_check(samples: list[tuple[str, np.ndarray]]) -> tuple[float, str, str] | None:
    """Bir kişinin birbirine en az benzeyen iki örneği."""
    pairs = [(float(a @ b), na, nb) for i, (na, a) in enumerate(samples)
             for nb, b in samples[i + 1:]]
    return min(pairs) if pairs else None


# ==========================================================================
# Ses
# ==========================================================================

def load_audio(path: Path) -> np.ndarray:
    """16 kHz mono int16. Kendi kayıtlarımız doğrudan, gerisi ffmpeg'le okunur."""
    if path.suffix.lower() == ".wav":
        try:
            with wave.open(str(path), "rb") as w:
                if (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (SR, 1, 2):
                    return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        except (wave.Error, EOFError):
            pass
    r = subprocess.run([FFMPEG, "-v", "error", "-nostdin", "-i", str(path), "-vn",
                        "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"],
                       capture_output=True, timeout=300)
    if r.returncode != 0 or not r.stdout:
        raise Refuse(f"ses okunamadı: {path.name}: {r.stderr.decode(errors='replace')[:200]}")
    return np.frombuffer(r.stdout[:len(r.stdout) // 2 * 2], dtype=np.int16)


def pick_clips(turns: list[dict], max_clip_s: float = MAX_CLIP_S) -> dict[str, list[tuple[float, float]]]:
    """Etiket başına en uzun sıraların ortası: {etiket: [(başlangıç, süre)]}."""
    by: dict[str, list[tuple[float, float]]] = {}
    for t in turns:
        by.setdefault(t["speaker"], []).append((t["end"] - t["start"], t["start"]))
    out = {}
    for label, ls in by.items():
        clips = []
        for length, start in sorted(ls, reverse=True)[:MAX_CLIPS]:
            if length < MIN_CLIP_S:
                break
            use = min(length, max_clip_s)
            clips.append((start + (length - use) / 2, use))
        out[label] = clips
    return out


def _embed_clips(audio: np.ndarray, clips: list[tuple[float, float]],
                 embed) -> tuple[np.ndarray, float] | None:
    vecs, durs = [], []
    for start, dur in clips:
        x = audio[int(start * SR):int((start + dur) * SR)]
        if len(x) < 0.9 * MIN_CLIP_S * SR or not x.any():
            continue
        v = np.asarray(embed(x.astype(np.float32) / 32768), dtype=np.float64).reshape(-1)
        if np.isfinite(v).all() and v.any():
            vecs.append(v)
            durs.append(len(x) / SR)
    return (centroid(vecs, durs), sum(durs)) if vecs else None


def voice_prints(turns: list[dict], audio: np.ndarray, embed) -> dict[str, tuple[np.ndarray, float]]:
    out = {}
    for label, clips in pick_clips(turns).items():
        got = _embed_clips(audio, clips, embed)
        if got:
            out[label] = got
    return out


def pyannote_embedder(pipeline):
    """community-1'in içindeki ses izi modeli; ayrıca bir şey indirilmez."""
    import torch
    model = pipeline._embedding

    def embed(x: np.ndarray) -> np.ndarray:
        return model(torch.from_numpy(np.array(x, copy=True))[None, None])
    return embed


# ==========================================================================
# Ses klasörü
# ==========================================================================

def voices_dir(cfg: dict) -> Path:
    v = (cfg.get("diarization") or {}).get("voices_dir")
    return Path(os.path.expanduser(v)) if v else meetings_dir(cfg) / "_voices"


def clean_name(raw: str) -> str:
    """Transkriptte kullanılabilecek isim. macOS dosya adlarında Ş/İ/ğ iki karaktere
    ayrık durabiliyor (NFD); tek biçime getirilmezse aynı ad iki kişi görünür."""
    name = " ".join(unicodedata.normalize("NFC", raw).split())
    if not name or name[0] in "._" or any(c in name for c in ":*/\\[]"):
        raise Refuse(f"isim kullanılamaz: {raw!r} (boş, '.'/'_' ile başlayan ya da "
                     f": * / \\ [ ] içeren adlar transkripti bozar)")
    if name.upper().startswith("SPEAKER_"):
        raise Refuse(f"isim kullanılamaz: {raw!r} (etiketlerle karışır)")
    return name


def load_profiles(root: Path, me: str, embed, model_id: str = "",
                  use_cache: bool = True) -> tuple[dict[str, np.ndarray], list[dict]]:
    """Klasördeki kişiler: {isim: ses izi} ve kişi başına durum satırı."""
    if not root.is_dir():
        return {}, []
    cache_path = root / CACHE_NAME
    cache: dict = {}
    if use_cache:
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cache = {}
    fresh, changed = {}, False
    profiles: dict[str, np.ndarray] = {}
    report: list[dict] = []
    for d in sorted(p for p in root.iterdir() if p.is_dir() and p.name[0] not in "._"):
        rec: dict = {"isim": unicodedata.normalize("NFC", d.name), "ornek": 0, "sure_s": 0.0,
                     "kullanilir": False, "sebep": None}
        report.append(rec)
        try:
            name = clean_name(d.name)
        except Refuse as e:
            rec["sebep"] = str(e)
            continue
        if name.casefold() == unicodedata.normalize("NFC", me).casefold():
            # Karşı taraf kanalında kendi adını görmek mikrofon satırlarıyla karışır.
            rec["sebep"] = "senin etiketinle aynı ad"
            continue
        samples, bad = [], []
        for f in sorted(p for p in d.iterdir()
                        if p.suffix.lower() in AUDIO_EXT and p.name[0] != "."):
            st = f.stat()
            key = f"{d.name}/{f.name}"
            tag = [st.st_size, st.st_mtime_ns, model_id]
            hit = cache.get(key)
            if not (hit and hit.get("tag") == tag):
                changed = True
                try:
                    a = load_audio(f)
                    n = len(a) / SR
                    clips = [(s, min(MAX_CLIP_S, n - s))
                             for s in np.arange(0, max(n - MIN_CLIP_S, 0.01), MAX_CLIP_S)]
                    got = _embed_clips(a, clips, embed)
                except (Refuse, OSError, subprocess.SubprocessError) as e:
                    bad.append(f"{f.name}: {e}")
                    continue
                if not got:
                    bad.append(f"{f.name}: ses yok")
                    continue
                hit = {"tag": tag, "vec": got[0].tolist(), "s": round(got[1], 1)}
            fresh[key] = hit
            samples.append((f.name, _unit(np.asarray(hit["vec"])), float(hit["s"])))
        rec["ornek"], rec["sure_s"] = len(samples), round(sum(s for *_, s in samples), 1)
        if bad:
            rec["okunamayan"] = bad
        if rec["sure_s"] < MIN_PROFILE_S:
            rec["sebep"] = f"örnek az: {rec['sure_s']:.0f} sn (en az {MIN_PROFILE_S:.0f})"
            continue
        worst = self_check([(n, v) for n, v, _ in samples])
        if worst:
            rec["en_dusuk_ic_benzerlik"] = round(worst[0], 3)
            if worst[0] < MIN_SELF_SIM:
                rec["sebep"] = (f"örnekler aynı kişiye benzemiyor: {worst[1]} ile {worst[2]} "
                                f"({worst[0]:.2f})")
                continue
        if name in profiles:
            del profiles[name]
            rec["sebep"] = "aynı adla iki klasör var"
            continue
        # Toplantı başına bir örnek, eşit ağırlık: uzun bir örnek ötekileri bastırmasın.
        profiles[name] = centroid([v for _, v, _ in samples], [1.0] * len(samples))
        rec["kullanilir"] = True
    if use_cache and (changed or set(fresh) != set(cache)):
        try:
            tmp = cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(fresh), encoding="utf-8")
            tmp.replace(cache_path)
        except OSError:
            pass                      # önbellek yalnızca hız içindir
    return profiles, report


# ==========================================================================
# Pipeline'ın çağırdığı
# ==========================================================================

def relabel(turns: list[dict], audio: np.ndarray, embed, cfg: dict,
            use_cache: bool = True) -> tuple[list[dict], dict]:
    """Yeni sıralar ve ne yapıldığının kaydı. `turns` değiştirilmez."""
    d = cfg["diarization"]
    info: dict = {"birlesen": [], "isimler": [], "etiketler": {}}
    prints = voice_prints(turns, audio, embed)
    totals: dict[str, float] = {}
    for t in turns:
        totals[t["speaker"]] = totals.get(t["speaker"], 0.0) + t["end"] - t["start"]
    mapping = {k: k for k in totals}
    th = d.get("merge_similarity", 0.60)
    if th:
        got, info["birlesen"] = merge_labels(prints, totals, float(th))
        mapping.update(got)
    grouped: dict[str, list[str]] = {}
    for k in prints:
        grouped.setdefault(mapping[k], []).append(k)
    merged = {keep: (_unit(sum(prints[k][0] * prints[k][1] for k in ks)),
                     sum(prints[k][1] for k in ks)) for keep, ks in grouped.items()}
    names: dict[str, str] = {}
    if d.get("name_similarity", 0.65):
        profiles, people = load_profiles(voices_dir(cfg), cfg["me"]["label"], embed,
                                         str(d.get("model", "")), use_cache)
        info["kisiler"] = people
        names, info["isimler"] = name_labels(merged, profiles,
                                             float(d.get("name_similarity", 0.65)),
                                             float(d.get("name_margin", 0.10)))
    final = {k: names.get(v, v) for k, v in mapping.items()}
    info["etiketler"] = {k: v for k, v in sorted(final.items()) if k != v}
    return [{**t, "speaker": final[t["speaker"]]} for t in turns], info


def summary(info: dict) -> list[str]:
    out = [f"{' + '.join('/'.join(g) for g in m['etiketler'])} aynı ses ({m['benzerlik']:.2f})"
           for m in info["birlesen"]]
    out += [f"{n['etiket']} → {n['isim']} ({n['benzerlik']:.2f})" for n in info["isimler"] if n["isim"]]
    out += [f"⚠ {p['isim']} kullanılmadı: {p['sebep']}" for p in info.get("kisiler", [])
            if not p["kullanilir"]]
    return out


# ==========================================================================
# Komutlar
# ==========================================================================

def _diarization(session: Path) -> tuple[dict, Path]:
    """Diarization çıktısı ve ses. Ses diarization'dan SONRA değiştiyse reddeder: kırpılmış bir
    kayıtta eski zamanlar başka birinin sesini gösterir."""
    j, wav = work_path(session, "sys.diarization.json"), session / "sys.wav"
    if not j.exists() or not wav.exists():
        raise Refuse(f"{session.name}: sys.wav ya da sys.diarization.json yok")
    if wav.stat().st_mtime > j.stat().st_mtime:
        raise Refuse(f"{session.name}: ses, konuşmacı ayrımından sonra değişmiş (kırpma/bölme); "
                     f"zamanlar tutmayabilir")
    return json.loads(j.read_text(encoding="utf-8")), wav


def add_sample(session: Path, label: str, name: str, cfg: dict, pending: bool = False) -> Path:
    """Bir etiketin en uzun sıralarından örnek keser. Var olan dosyanın üstüne yazmaz."""
    name = clean_name(name)
    if name.casefold() == cfg["me"]["label"].casefold():
        raise Refuse("bu senin etiketin; mikrofon kanalı zaten senin adınla yazılıyor")
    data, wav = _diarization(session)
    turns = [t for t in data["turns"] if t["speaker"] == label]
    if not turns:
        have = ", ".join(sorted({t["speaker"] for t in data["turns"]}))
        raise Refuse(f"{session.name}: '{label}' yok (olanlar: {have})")
    audio = load_audio(wav)
    parts, total = [], 0.0
    for start, dur in pick_clips(turns, max_clip_s=20.0)[label]:
        dur = min(dur, SAMPLE_S - total)
        if dur < MIN_CLIP_S:
            break
        parts.append(audio[int(start * SR):int((start + dur) * SR)])
        total += dur
    if total < MIN_PROFILE_S:
        raise Refuse(f"{session.name} {label}: yalnızca {total:.0f} sn temiz ses var "
                     f"(en az {MIN_PROFILE_S:.0f})")
    root = voices_dir(cfg)
    out = (root / PENDING if pending else root) / name / f"{session_stamp(session)}-{label}.wav"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "xb") as fh, wave.open(fh, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(np.concatenate(parts).tobytes())
    return out


def _embedder(cfg: dict):
    import diarize as D
    load_env()
    return pyannote_embedder(D.load_pipeline(cfg)[0])


def cmd_list(cfg: dict) -> None:
    root = voices_dir(cfg)
    print(f"Ses klasörü: {root}")
    if not root.is_dir():
        print("  yok. Örnek eklemek için: meet voices add <toplantı> <etiket> <isim>")
        return
    _, people = load_profiles(root, cfg["me"]["label"], _embedder(cfg),
                              str(cfg["diarization"].get("model", "")))
    for p in people:
        ic = p.get("en_dusuk_ic_benzerlik")
        print(f"  {'✓' if p['kullanilir'] else '✗'} {p['isim']:<20} {p['ornek']} örnek, "
              f"{p['sure_s']:.0f} sn" + (f", iç benzerlik {ic:.2f}" if ic is not None else "")
              + (f"  — {p['sebep']}" if p["sebep"] else ""))
        for b in p.get("okunamayan", []):
            print(f"      ⚠ {b}")
    if not people:
        print("  kayıtlı kişi yok")


def cmd_test(session: Path, cfg: dict) -> None:
    data, wav = _diarization(session)
    turns = data.get("raw_turns") or data["turns"]
    new, info = relabel(turns, load_audio(wav), _embedder(cfg), cfg)
    print(f"{session.name}: {len({t['speaker'] for t in turns})} → "
          f"{len({t['speaker'] for t in new})} konuşmacı (hiçbir şey yazılmadı)")
    for line in summary(info):
        print(f"  {line}")
    for n in info["isimler"]:
        if not n["isim"]:
            print(f"  {n['etiket']} isimsiz kaldı: {n['sebep']} "
                  f"(en yakın {n['aday']} {n['benzerlik']:.2f}, {n['ses_s']:.0f} sn ses)")


def main() -> int:
    ap = argparse.ArgumentParser(prog="meet voices", description="Ses klasörü")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("list")
    a = sub.add_parser("add")
    a.add_argument("session")
    a.add_argument("label")
    a.add_argument("name")
    a.add_argument("--pending", action="store_true",
                   help=f"{PENDING}/ altına koy: sen taşıyana kadar kullanılmaz")
    t = sub.add_parser("test")
    t.add_argument("session", nargs="?")
    args = ap.parse_args()
    cfg = load_config()
    try:
        if args.cmd == "add":
            print(f"  → {add_sample(resolve_session(args.session), args.label, args.name, cfg, args.pending)}")
        elif args.cmd == "test":
            cmd_test(resolve_session(args.session), cfg)
        else:
            cmd_list(cfg)
    except Refuse as e:
        print(f"YAPILMADI: {e}", file=sys.stderr)
        return 1
    except FileExistsError as e:
        print(f"YAPILMADI: dosya zaten var: {e.filename}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
