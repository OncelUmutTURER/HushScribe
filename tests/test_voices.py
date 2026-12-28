"""Ses izi: bölünen konuşmacıyı birleştir, tanınan sesi adlandır.

ÖNCE NEGATİFLER. Yanlış isim isimsizlikten kötü: benzemeyen iki kişi birleşmemeli,
kayıtsız biri başkasının adını almamalı, bozuk bir ses klasörü transkripti
düşürmemeli, `add` var olan örneğin üstüne yazmamalı, kırpılmış kayıttan örnek
kesmemeli.

Model yok: sahte iz modeli sesin genliğine bakıp kişiyi bilir. Eşiklerin kendisi
gerçek kayıtlarda ölçüldü (ENGINEERING-NOTES.md, "Naming speakers by voice").
"""
import json
import os
import shutil
import sys
import tempfile
import time
import unicodedata
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import diarize as D  # noqa: E402
import voices as V  # noqa: E402

SR = V.SR
OK = True


def check(cond, text) -> None:
    global OK
    OK &= bool(cond)
    print(f"  {'✓' if cond else '✗'}  {text}")


def refused(fn, *a, exc=V.Refuse, **k) -> bool:
    try:
        fn(*a, **k)
    except exc:
        return True
    return False


def vec(angle: float, dim: int = 0) -> np.ndarray:
    """(dim, dim+1) düzleminde birim vektör: iki açının farkının kosinüsü benzerliktir."""
    v = np.zeros(12)
    v[dim], v[dim + 1] = np.cos(angle), np.sin(angle)
    return v


def deg(similarity: float) -> float:
    return float(np.arccos(similarity))


# genlik → ses izi. 1/2/3 ayrı kişiler, 11 = 1'in bölünmüş hâli.
PEOPLE = {1: vec(0), 11: vec(deg(0.90)), 2: vec(0, 2), 3: vec(0, 4),
          4: vec(deg(0.61)), 5: vec(deg(0.55))}


def embed(x: np.ndarray) -> np.ndarray:
    return PEOPLE[int(round(float(np.median(x)) * 32768 / 100))]


def audio(plan) -> tuple[np.ndarray, list[dict]]:
    """[(kişi, etiket, sn)] → ses ve sıralar."""
    parts, turns, t = [], [], 0.0
    for who, label, s in plan:
        parts.append(np.full(int(s * SR), who * 100, dtype=np.int16))
        turns.append({"start": t, "end": t + s, "speaker": label})
        t += s
    return np.concatenate(parts), turns


def write(path: Path, a: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(a.tobytes())


def person(root: Path, name: str, who: int, s: float = 30, fname: str = "a.wav") -> None:
    write(root / name / fname, np.full(int(s * SR), who * 100, dtype=np.int16))


def cfg(root: Path, **d) -> dict:
    return {"me": {"label": "Ben"}, "paths": {"meetings_dir": str(root)},
            "diarization": {"model": "m", **d}}


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="voices-test-"))

    print("— birleştirme: birleşmemesi gerekenler —")
    P = lambda **k: {n: (v, 30.0) for n, v in k.items()}  # noqa: E731
    m, log = V.merge_labels(P(A=vec(0), B=vec(deg(0.59))), {"A": 5, "B": 9}, 0.60)
    check(m == {"A": "A", "B": "B"} and not log, "benzerlik 0.59 → iki ayrı kişi kalır")
    a = deg(0.65)
    m, _ = V.merge_labels(P(A=vec(0), B=vec(a), C=vec(2 * a)), {"A": 1, "B": 2, "C": 3}, 0.60)
    check(len(set(m.values())) == 2, "A~B ve B~C ama A≁C → zincirleme tek kişi olmaz")
    check(V.merge_labels({}, {}, 0.60) == ({}, []), "hiç iz yoksa hiçbir şey olmaz")
    m, log = V.merge_labels(P(A=vec(0), B=vec(deg(0.9))), {"A": 5, "B": 9}, 0.60)
    check(m == {"A": "B", "B": "B"} and log[0]["benzerlik"] == 0.9,
          "benzerlik 0.90 → birleşir, çok konuşanın etiketi kalır, benzerlik kayda geçer")

    print("\n— isim: verilmemesi gerekenler —")
    prof = {"Ayşe": vec(0), "Veli": vec(0, 2)}
    n, log = V.name_labels(P(X=vec(deg(0.59))), prof, 0.60, 0.10)
    check(not n and log[0]["sebep"], "0.59 → isimsiz, sebebi yazılı")
    n, _ = V.name_labels(P(X=vec(deg(0.7))), {"A": vec(0), "B": vec(2 * deg(0.7))}, 0.60, 0.10)
    check(not n, "iki kişiye eşit benziyor → isimsiz")
    n, _ = V.name_labels({"X": (vec(0), 9.0)}, prof, 0.60, 0.10)
    check(not n, "9 sn ses → isimsiz")
    n, _ = V.name_labels(P(X=vec(deg(0.95)), Y=vec(-deg(0.70))), prof, 0.60, 0.10)
    check(n == {"X": "Ayşe"}, "iki etiket aynı isme benziyor → yalnızca daha benzer olan alır")
    n, _ = V.name_labels(P(X=vec(0), Y=vec(0)), prof, 0.60, 0.10)
    check(len(n) == 1, "tam eşitlikte de isim iki kez verilmez")
    check(V.name_labels(P(X=vec(0)), {}, 0.60, 0.10) == ({}, []), "kayıtlı kimse yok → isim yok")
    n, _ = V.name_labels(P(X=vec(deg(0.8)), Y=vec(0, 4)), prof, 0.60, 0.10)
    check(n == {"X": "Ayşe"}, "tanınan ses adını alır, tanınmayan etiketiyle kalır")

    print("\n— ses klasörü: kullanılmaması gerekenler —")
    root = tmp / "v1"
    person(root, "Ayşe", 1)
    person(root, "Az", 2, s=12)
    person(root, "Ben", 3)
    person(root, "_onay-bekleyen/Bekleyen", 3)
    person(root, "_onay-bekleyen", 3)
    person(root, "İki", 1)
    person(root, "İki", 2, fname="b.wav")
    person(root, "SPEAKER_01", 3)
    (root / "Bozuk").mkdir()
    (root / "Bozuk" / "x.wav").write_bytes(b"ses degil")
    write(root / "Sessiz" / "x.wav", np.zeros(30 * SR, dtype=np.int16))
    prof, rep = V.load_profiles(root, "ben", embed)
    why = {r["isim"]: r["sebep"] for r in rep}
    check(set(prof) == {"Ayşe"}, f"yalnızca sağlam kişi kullanılır: {sorted(prof)}")
    check("örnek az" in why["Az"], "12 sn örnek yetmez")
    check("etiketinle" in why["Ben"], "kendi adın karşı tarafa verilmez (büyük/küçük harf fark etmez)")
    check("benzemiyor" in why["İki"], "örnekleri birbirini tutmayan kişi kapalı (aynı adlı iki kişi)")
    check(why["Bozuk"] and why["Sessiz"] and why["SPEAKER_01"], "bozuk, sessiz ve etiket adlı klasör elenir")
    check("_onay-bekleyen" not in why and "Bekleyen" not in why, "'_' ile başlayan klasöre bakılmaz")
    check(V.load_profiles(tmp / "yok", "Ben", embed) == ({}, []), "klasör yoksa sorun yok")

    print("\n— önbellek ve ad biçimi —")
    calls = []
    counting = lambda x: calls.append(1) or embed(x)  # noqa: E731
    V.load_profiles(root, "Ben", counting)
    first = len(calls)
    V.load_profiles(root, "Ben", counting, model_id="başka-model")
    check(len(calls) > first, "model değişince eski izler kullanılmaz")
    person(root, "Ayşe", 2)
    os.utime(root / "Ayşe" / "a.wav", (1, 1))
    prof, _ = V.load_profiles(root, "Ben", embed, model_id="başka-model")
    check(float(prof["Ayşe"] @ PEOPLE[2]) > 0.99, "örnek dosyası değişince iz yenilenir")
    nfd = unicodedata.normalize("NFD", "Ayşe")
    check(nfd != "Ayşe" and V.clean_name(nfd) == "Ayşe", "macOS'un ayrık harfli adı tek biçime gelir")
    check(all(refused(V.clean_name, n) for n in ("", "_x", ".x", "a:b", "a*b", "a/b", "SPEAKER_03")),
          "transkript satırını bozacak adlar reddedilir")

    print("\n— uçtan uca —")
    root = tmp / "m"
    person(root / "_voices", "Ayşe", 1)
    snd, turns = audio([(1, "SPEAKER_00", 40), (11, "SPEAKER_01", 12), (2, "SPEAKER_02", 30),
                        (1, "SPEAKER_00", 5), (3, "SPEAKER_03", 0.5)])
    before = json.dumps(turns)
    new, info = V.relabel(turns, snd, embed, cfg(root))
    check([t["speaker"] for t in new] == ["Ayşe", "Ayşe", "SPEAKER_02", "Ayşe", "SPEAKER_03"],
          "bölünen kişi tek isim, tanınmayan ve çok kısa olan etiketiyle kalır")
    check(json.dumps(turns) == before, "ham sıralar değişmez")
    check(info["etiketler"] == {"SPEAKER_00": "Ayşe", "SPEAKER_01": "Ayşe"} and info["birlesen"],
          "hangi etiketin ne olduğu kayıtlı")
    new, info = V.relabel(turns, snd, embed, cfg(root, merge_similarity=0, name_similarity=0))
    check(new == turns and not info["etiketler"], "ikisi de kapalıyken hiçbir etiket değişmez")
    snd4, turns4 = audio([(4, "SPEAKER_00", 40)])
    new, _ = V.relabel(turns4, snd4, embed, cfg(root))
    check(new[0]["speaker"] == "SPEAKER_00",
          "varsayılan ayarda 0.61 benzeyen yabancı isim almaz (ölçülen yanlış: 0.605 ve 0.615)")
    new, _ = V.relabel(turns, snd, embed, cfg(tmp / "bos"))
    check({t["speaker"] for t in new} == {"SPEAKER_00", "SPEAKER_02", "SPEAKER_03"},
          "ses klasörü yokken yalnızca birleştirme çalışır")

    print("\n— hata transkripti düşürmez —")
    wav = tmp / "s.wav"
    write(wav, snd)

    class NoModel:
        pass
    new, info = D._apply_voices(wav, turns, NoModel(), cfg(root))
    check(new == turns and "hata" in info, "iz modeli yoksa ham etiketler kalır, hata kayda geçer")
    new, info = D._apply_voices(tmp / "yok.wav", turns, NoModel(), cfg(root))
    check(new == turns and "hata" in info, "ses okunamazsa ham etiketler kalır")
    check(os.environ.get("PYANNOTE_METRICS_ENABLED") == "false", "pyannote kullanım ölçümü kapalı")

    print("\n— örnek kesme —")
    s = root / "2026-08-20-1430-auto"
    write(s / "sys.wav", snd)
    j = s / "sys.diarization.json"
    j.write_text(json.dumps({"turns": turns}))
    os.utime(s / "sys.wav", (time.time() - 60,) * 2)
    out = V.add_sample(s, "SPEAKER_02", "Veli", cfg(root), pending=True)
    check(out.parent.parent.name == V.PENDING and (V.load_audio(out) == 200).all(),
          "yalnızca o etiketin sesi kesilir")
    check("Veli" not in V.load_profiles(root / "_voices", "Ben", embed)[0],
          "onay bekleyen örnek kullanılmaz")
    size = out.stat().st_size
    check(refused(V.add_sample, s, "SPEAKER_02", "Veli", cfg(root), True, exc=FileExistsError)
          and out.stat().st_size == size, "var olan örneğin üstüne yazılmaz")
    check(refused(V.add_sample, s, "SPEAKER_01", "Kısa", cfg(root))
          and not (root / "_voices" / "Kısa").exists(), "20 sn'den az ses → reddedilir, klasör açılmaz")
    check(refused(V.add_sample, s, "SPEAKER_09", "Kim", cfg(root)), "olmayan etiket reddedilir")
    check(refused(V.add_sample, s, "SPEAKER_02", "ben", cfg(root)), "kendi adına örnek eklenmez")
    os.utime(s / "sys.wav", (time.time() + 60,) * 2)
    check(refused(V.add_sample, s, "SPEAKER_02", "Geç", cfg(root)),
          "ses konuşmacı ayrımından sonra değiştiyse (kırpma) reddedilir")

    shutil.rmtree(tmp, ignore_errors=True)
    print("\nTÜMÜ GEÇTİ" if OK else "\nBAŞARISIZ")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
