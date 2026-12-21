"""`meet repair-mic` — "512 kb/s" mikrofon kayıtlarını kurtarır.

NE OLUYORDU. Bazı kayıtlarda ffmpeg mikrofonu `pcm_s16le, 16000 Hz, mono,
256 kb/s` diye açtı ama dosyaya saniyede 512 kbit yazdı. Dosya iki kat uzun
göründü, s16 olarak okununca beyaz gürültüydü (lag-1 korelasyonu ≈ 0), VAD tek
konuşma bulamadı ve kanal "kurtarılamaz" diye yazıldı (2026-12-11-1830).

AÇIKLAMA (2026-12-16'da ölçüldü). Baytlar bozuk DEĞİL: cihaz örnekleri
**float32** olarak gönderiyor, ffmpeg bunları s16 sanıp olduğu gibi kopyalıyor.
Sinyal ipuçları zaten yazılıydı: s16 gözüyle her iki kelimeden biri sıfır
(float'ın alt mantisi), değerler 8192'nin katlarında toplanıyor (float'ın üst
kelimesi: 0x3800 = 2^-15 = 1/32768). WAV başlığı 78 bayt — 4'e bölünmüyor; ham
veriyi dosyanın başından f32 diye okumak hizayı 2 bayt kaydırır ve gürültü
verir. Doğru hizada f32 olarak okununca:

    2026-12-11-1830  sesli blokların 85/86'sı konuşma (lag-1 > 0.6), 2400,3 sn = duvar 2400,8 sn
    2026-12-02-1002  156/157 · 2026-12-02-1556  72/72 · 2026-10-09-1832  91/93

Aynı imzayı taşıyan iki kayıt (2026-10-06-1001, 2026-09-30-1400) f32 olarak da
geçersiz çıkıyor; onlar BAŞKA bir bozulma ve bu araç onlara dokunmaz.

KURALLAR (bu projenin kuralları):
- **Yanlış düzeltme hiç düzeltmemekten kötüdür.** Dosya ancak üç şart birden
  tutarsa onarılır: (1) bayt hızı başlıkta yazanın ~2 katı, (2) s16 olarak
  okunduğunda sesli bloklar gürültü, (3) f32 olarak okunduğunda değerler
  geçerli ve sesli blokların ≥%90'ı konuşma gibi. Biri tutmazsa hiçbir şey
  yazılmaz ve nedeni söylenir.
- **Hiçbir şey silinmez.** Orijinal `mic.f32-as-s16.wav` adıyla yerinde kalır;
  yeni `mic.wav` geçici dosyaya yazılıp sonra yerine konur. Aynı klasörde ikinci
  kez çalışmayı reddeder.
- **İz bırakır.** `events.jsonl`'e ölçümlerle birlikte yazılır, klasöre
  `mic.repair.json` konur — zaman haritası parça loglarındaki baytları buna
  göre 4 baytlık örnek olarak yorumlar (timeline.py).
- Transkripti kendisi yeniden çıkarmaz (3 GB model yükler); ne yazılacağını söyler.

    meet repair-mic <klasör> --dry-run   ölç, hiçbir şeye dokunma
    meet repair-mic <klasör>             onar
    meet repair-mic --scan               bütün toplantılarda adayları listele
"""
from __future__ import annotations

import argparse
import json
import os
import struct
import sys
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

import events as E  # noqa: E402
from common import work_path  # noqa: E402

ORIGINAL = "mic.f32-as-s16.wav"
MARKER = "mic.repair.json"
SR = 16000
LOUD_DB = -50.0          # bu seviyenin üstündeki 1 sn'lik bloklar "sesli"
SPEECH_CORR = 0.6        # konuşmanın lag-1 korelasyonu ~0.9; gürültününki ~0
MIN_LOUD = 5             # bundan az sesli blokla karar verilmez


def _wav_layout(path: Path) -> tuple[dict, int, int] | None:
    """(fmt alanları, data başlangıcı, data uzunluğu) — bozuk başlığa dayanıklı.

    ffmpeg canlı yazarken RIFF/data boyutunu 0xFFFFFFFF bırakabiliyor; o yüzden
    data uzunluğu dosya boyutundan hesaplanır.
    """
    try:
        size = path.stat().st_size
        with open(path, "rb") as f:
            head = f.read(4096)
    except OSError:
        return None
    if head[:4] != b"RIFF" or head[8:12] != b"WAVE":
        return None
    i, fmt, data = 12, None, None
    while i + 8 <= len(head):
        cid, clen = head[i:i + 4], struct.unpack("<I", head[i + 4:i + 8])[0]
        if cid == b"fmt ":
            a, ch, sr, _br, _ba, bits = struct.unpack("<HHIIHH", head[i + 8:i + 24])
            fmt = {"format": a, "channels": ch, "rate": sr, "bits": bits}
        if cid == b"data":
            data = i + 8
            break
        i += 8 + clen + (clen & 1)
    if fmt is None or data is None:
        return None
    return fmt, data, size - data


def _blocks(raw: np.ndarray, bytes_per_block: int, every: int):
    n = len(raw) // bytes_per_block
    for k in range(0, n, every):
        yield raw[k * bytes_per_block:(k + 1) * bytes_per_block]


def _db(x: np.ndarray) -> float:
    return float(20 * np.log10(np.sqrt(np.mean(x.astype(np.float64) ** 2)) + 1e-12))


def _corr(x: np.ndarray) -> float:
    x = x.astype(np.float64)
    if x.std() == 0:
        return 0.0
    return float(np.corrcoef(x[:-1], x[1:])[0, 1])


def measure(session: Path, every_s: int = 15) -> dict:
    """Onarım kararının bütün girdileri. Hiçbir şey yazmaz."""
    mic, sysw = session / "mic.wav", session / "sys.wav"
    out: dict = {"session": session.name, "repairable": False}
    # Toplanmış klasörde ikisi de `_work/` içinde. Yalnızca köke bakmak onarılmış
    # bir kaydı İKİNCİ KEZ "onarır" ve orijinalin üstüne yazardı.
    if work_path(session, ORIGINAL).exists() or work_path(session, MARKER).exists():
        out["reason"] = "zaten onarılmış (orijinal yerinde duruyor)"
        return out
    lay, slay = _wav_layout(mic), _wav_layout(sysw)
    if not lay or not slay:
        out["reason"] = "mic.wav ya da sys.wav okunamadı"
        return out
    fmt, off, n = lay
    out["header"] = fmt
    if (fmt["format"], fmt["channels"], fmt["rate"], fmt["bits"]) != (1, 1, SR, 16):
        out["reason"] = f"mic.wav başlığı beklenen s16/16k/mono değil: {fmt}"
        return out
    sfmt, _soff, sn = slay
    sys_s = sn / (sfmt["rate"] * sfmt["channels"] * sfmt["bits"] / 8)
    mic_s16 = n / (SR * 2)
    out["sys_s"], out["mic_s16_s"] = round(sys_s, 1), round(mic_s16, 1)
    ratio = mic_s16 / sys_s if sys_s else 0
    out["ratio"] = round(ratio, 3)
    # (1) bayt hızı ~2x. sys'in kendisi duvar saatinden %0–14 kısa olabildiği
    # için aralık geniş ama 2'nin çevresinde.
    if not 1.8 <= ratio <= 2.35:
        out["reason"] = f"mic/sys süre oranı {ratio:.2f} — iki kat değil, imza yok"
        return out
    raw = np.memmap(mic, dtype=np.uint8, mode="r", offset=off, shape=(n,))
    # (2) s16 gözüyle gürültü mü
    s16_loud = [c for c in (_corr(b.view("<i2")) for b in _blocks(raw, SR * 2, every_s * 2)
                            if _db(b.view("<i2") / 32768.0) > LOUD_DB)]
    out["s16_loud_blocks"] = len(s16_loud)
    out["s16_median_corr"] = round(float(np.median(s16_loud)), 3) if s16_loud else None
    if s16_loud and np.median(s16_loud) > 0.3:
        out["reason"] = "s16 olarak okununca konuşmaya benziyor — dosya sağlam, dokunulmaz"
        return out
    # (3) f32 gözüyle: iki hizadan geçerli olanı
    best = None
    for align in (0, 2):
        r = raw[align:]
        r = r[:len(r) // 4 * 4]
        total = bad = loud = speech = 0
        for b in _blocks(r, SR * 4, every_s):
            total += 1
            x = b.view("<f4")
            if not np.all(np.isfinite(x)) or np.mean(np.abs(x) <= 1.0) < 0.999:
                bad += 1
                continue
            if _db(x) > LOUD_DB:
                loud += 1
                speech += _corr(x) > SPEECH_CORR
        cand = {"align": align, "blocks": total, "invalid": bad, "loud": loud,
                "speechlike": speech}
        if best is None or (bad, -speech) < (best["invalid"], -best["speechlike"]):
            best = cand
    out["f32"] = best
    if best["invalid"] > max(1, best["blocks"] * 0.02):
        out["reason"] = (f"f32 olarak da geçersiz ({best['invalid']}/{best['blocks']} blok) "
                         f"— başka bir bozulma, dokunulmaz")
        return out
    if best["loud"] < MIN_LOUD:
        out["reason"] = f"karar için yeterli sesli blok yok ({best['loud']})"
        return out
    if best["speechlike"] < best["loud"] * 0.9:
        out["reason"] = (f"f32 sesli blokların yalnızca {best['speechlike']}/{best['loud']}'i "
                         f"konuşma gibi — emin değilim, dokunulmaz")
        return out
    out["f32_s"] = round((n - best["align"]) / (SR * 4), 1)
    out["repairable"] = True
    return out


# --------------------------------------------------------------------------
# TEK PARÇA — kayıt bitip parçalar birleştirilirken (`record._assemble_mic`)
# --------------------------------------------------------------------------
#
# 2026-12-21-1559'da yalnızca 5. parça (duvar 51,6 sn) float32 geldi: s16 gözüyle
# 102,4 sn, -16 dBFS gürültü (lag-1 -0,01); f32 gözüyle 51,2 sn, -97 dBFS
# kulaklık sessizliği (lag-1 0,97). Birleştirme onu 102 sn'lik gürültü olarak
# mic.wav'a koydu. Bütün dosyaya bakan `measure` bunu göremez (dosyanın geri
# kalanı sağlam, oran ~1). Parça başına aynı üç şart, artı süre şartı:
# parça ancak f32 süresi duvar dilimine oturuyorsa (%90–102) onarılır. Sessiz
# bir parçada "konuşma gibi" ölçütü çalışmaz (sesli blok yok); orada kanıt,
# rastgele s16 baytlarının f32 gözüyle neredeyse hiç geçerli çıkmaması ve
# sürenin duvar saatine tam oturması.

PART_SUFFIX = ".f32-as-s16.wav"


def part_f32_verdict(path: Path, slot_s: float) -> dict:
    """Bir mikrofon parçası float32-as-s16 mi. Hiçbir şey yazmaz.

    `slot_s`: parçanın duvar saatindeki dilimi (sonraki parçanın başlangıcı −
    bunun başlangıcı; son parça için sys sonu − başlangıç).
    """
    out: dict = {"file": path.name, "repairable": False, "slot_s": round(slot_s, 2)}
    if path.with_name(path.stem + PART_SUFFIX).exists():
        out["reason"] = "zaten onarılmış"
        return out
    lay = _wav_layout(path)
    if not lay or slot_s <= 0:
        out["reason"] = "okunamadı"
        return out
    fmt, off, n = lay
    if (fmt["format"], fmt["channels"], fmt["rate"], fmt["bits"]) != (1, 1, SR, 16):
        out["reason"] = f"başlık beklenen s16/16k/mono değil: {fmt}"
        return out
    s16_s = n / (SR * 2)
    ratio = s16_s / slot_s
    out["s16_s"], out["ratio"] = round(s16_s, 2), round(ratio, 3)
    if not 1.8 <= ratio <= 2.1:
        out["reason"] = f"s16 süresi dilimin {ratio:.2f} katı — iki kat değil"
        return out
    raw = np.memmap(path, dtype=np.uint8, mode="r", offset=off, shape=(n,))
    s16_loud = [_corr(b.view("<i2")) for b in _blocks(raw, SR * 2, 1)
                if _db(b.view("<i2") / 32768.0) > LOUD_DB]
    out["s16_loud_blocks"] = len(s16_loud)
    if not s16_loud or np.median(s16_loud) > 0.3:
        out["reason"] = "s16 gözüyle gürültü değil — dokunulmaz"
        return out
    best = None
    for align in (0, 2):
        r = raw[align:]
        r = r[:len(r) // 4 * 4]
        total = bad = loud = speech = 0
        for b in _blocks(r, SR * 4, 1):
            total += 1
            x = b.view("<f4")
            if not np.all(np.isfinite(x)) or np.mean(np.abs(x) <= 1.0) < 0.999:
                bad += 1
                continue
            if _db(x) > LOUD_DB:
                loud += 1
                speech += _corr(x) > SPEECH_CORR
        cand = {"align": align, "blocks": total, "invalid": bad, "loud": loud,
                "speechlike": speech}
        if best is None or (bad, -speech) < (best["invalid"], -best["speechlike"]):
            best = cand
    out["f32"] = best
    if not best["blocks"] or best["invalid"] > best["blocks"] * 0.02:
        out["reason"] = f"f32 olarak da geçersiz ({best['invalid']}/{best['blocks']}) — dokunulmaz"
        return out
    f32_s = (n - best["align"]) / (SR * 4)
    out["f32_s"] = round(f32_s, 2)
    if not 0.9 <= f32_s / slot_s <= 1.02:
        out["reason"] = f"f32 süresi ({f32_s:.1f} sn) dilime ({slot_s:.1f} sn) oturmuyor"
        return out
    if best["loud"] and best["speechlike"] < best["loud"] * 0.9:
        out["reason"] = (f"f32 sesli blokların yalnızca {best['speechlike']}/{best['loud']}'i "
                         f"konuşma gibi — emin değilim, dokunulmaz")
        return out
    out["repairable"] = True
    return out


def convert_part(path: Path, verdict: dict) -> Path:
    """Onarılabilir parçayı s16'ya çevirir; orijinali `.f32-as-s16.wav` adıyla
    yanında bırakır (silme yok). Döner: orijinalin yeni yolu."""
    assert verdict.get("repairable"), verdict
    fmt, off, n = _wav_layout(path)
    align = verdict["f32"]["align"]
    tmp = path.with_name(path.stem + ".repair.tmp.wav")
    raw = np.memmap(path, dtype=np.uint8, mode="r", offset=off + align,
                    shape=((n - align) // 4 * 4,))
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        step = SR * 4 * 60
        for i in range(0, len(raw), step):
            x = np.nan_to_num(raw[i:i + step].view("<f4"), nan=0.0, posinf=0.0, neginf=0.0)
            w.writeframes((np.clip(x, -1.0, 1.0) * 32767).round().astype("<i2").tobytes())
    del raw
    orig = path.with_name(path.stem + PART_SUFFIX)
    os.replace(path, orig)
    os.replace(tmp, path)
    return orig


def repair(session: Path, m: dict) -> Path:
    """Ölçüm onarılabilir dediyse yeni mic.wav yazar; orijinali yeniden adlandırır."""
    mic = session / "mic.wav"
    fmt, off, n = _wav_layout(mic)
    align = m["f32"]["align"]
    tmp = session / "mic.repair.tmp.wav"
    raw = np.memmap(mic, dtype=np.uint8, mode="r", offset=off + align,
                    shape=((n - align) // 4 * 4,))
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        step = SR * 4 * 60                       # dakikalık dilimlerle, bellek düz kalsın
        for i in range(0, len(raw), step):
            x = raw[i:i + step].view("<f4")
            x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)
            w.writeframes((np.clip(x, -1.0, 1.0) * 32767).round().astype("<i2").tobytes())
    os.replace(mic, work_path(session, ORIGINAL))   # silme yok: yeniden adlandır
    os.replace(tmp, mic)
    work_path(session, MARKER).write_text(json.dumps({
        "reason": "mikrofon float32 gönderdi, ffmpeg s16 diye yazdı",
        "original": ORIGINAL, "log_bytes_per_sample": 4, "measure": m,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    E.log(session, "mikrofon.onarildi", hiza=align, sure_s=m["f32_s"],
          konusma_blok=m["f32"]["speechlike"], sesli_blok=m["f32"]["loud"])
    return mic


def _say(m: dict) -> str:
    if m["repairable"]:
        f = m["f32"]
        return (f"ONARILABİLİR — float32 (hiza {f['align']}), sesli blokların "
                f"{f['speechlike']}/{f['loud']}'i konuşma, {m['f32_s']} sn "
                f"(sys {m['sys_s']} sn)")
    return f"dokunulmaz — {m.get('reason')}"


def main() -> int:
    from common import load_config, meetings_dir, resolve_session
    ap = argparse.ArgumentParser(description="float32'yi s16 sanılmış mikrofon kaydını kurtar")
    ap.add_argument("session", nargs="?")
    ap.add_argument("--dry-run", action="store_true", help="ölç, dokunma")
    ap.add_argument("--scan", action="store_true", help="bütün toplantılarda aday ara")
    a = ap.parse_args()

    if a.scan:
        root = meetings_dir(load_config())
        found = 0
        for d in sorted(p for p in root.iterdir() if p.is_dir()):
            if not (d / "mic.wav").exists() or not (d / "sys.wav").exists():
                continue
            lay, slay = _wav_layout(d / "mic.wav"), _wav_layout(d / "sys.wav")
            if not lay or not slay or not slay[2]:
                continue
            if lay[2] / slay[2] < 1.6 and not work_path(d, MARKER).exists():
                continue                          # hızlı ön eleme
            m = measure(d)
            found += 1
            print(f"  {d.name}: {_say(m)}")
        if not found:
            print("  aday yok")
        return 0

    session = resolve_session(a.session)
    m = measure(session)
    print(f"{session.name}: {_say(m)}")
    if not m["repairable"] or a.dry_run:
        return 0 if (m["repairable"] or a.dry_run) else 1
    repair(session, m)
    print(f"  ✓ yeni mic.wav yazıldı; orijinal: {ORIGINAL}")
    print(f"  Transkripti yeniden çıkarmak için:  meet transcribe \"{session}\"")
    return 0


if __name__ == "__main__":
    sys.exit(main())
