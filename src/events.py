"""Toplantı olay günlüğü — bir kaydı sonradan ANLAYABİLMEK için.

NEDEN VAR. Bu proje aynı dersi dört kez öğrendi: bir şikâyet geldiğinde
(`kayıt durmadı`, `transkript çıkmadı`, `menü beni dinlemedi`, `mikrofon boş`)
elde yalnızca ses dosyaları, ffmpeg logları ve birkaç serbest metin satırı
oluyordu. Her seferinde kök sebebin yarısı çıkarıldı, yarısı "KANITLANMADI"
diye yazıldı. Eksik olan hep aynı şeydi: o an hangi cihazın seçili olduğu,
kullanıcının menüden ne tıkladığı, hangi adımın ne zaman başlayıp bittiği.

Bu dosya onu kapatıyor. Her toplantı klasöründe `events.jsonl`, toplantı
dışındaki olaylar için `<Meetings>/.events.jsonl`. Satır başına bir JSON
nesnesi — insan da okuyabilir, `meet events` de ayrıştırır, ileride bir ajan
da `jq` ile tarayabilir.

ÜÇ KURAL, üçü de yaşanmış hatadan:

1. **Hiçbir koşulda çağıranı patlatmaz.** Günlük yazamamak, kaydı kaybetmekten
   iyidir. Her şey try/except içinde ve sessizce vazgeçiyor.
2. **Ana iş parçacığında `snapshot()` ÇAĞIRMA.** Cihaz sorgusu
   `SwitchAudioSource` çalıştırıyor (ölçüldü: ~70 ms) ve CoreAudio takılırsa
   bekler. Menü çubuğunun ana iş parçacığında bekleyen bir çağrı menüyü
   dondurur, donmuş menü de durdurulamayan bir kayıt demektir (2026-12-11).
   `log()` güvenli — yalnızca dosyaya ekler.
3. **Olay adları SABİT kalır.** Sonradan tarayan kod (ve ajan) bunlara göre
   arıyor. Yeni alan eklemek serbest, var olan bir `kind`'ı yeniden
   adlandırmak değil.
"""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path

NAME = "events.jsonl"
GLOBAL_NAME = ".events.jsonl"
MAX_BYTES = 4_000_000          # genel günlük için; toplantı günlükleri küçük kalır


def _write(path: Path, rec: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def log(session: Path | str | None, kind: str, **fields) -> None:
    """Bir olayı yaz. `session` None ise genel günlüğe gider."""
    rec = {"ts": dt.datetime.now().isoformat(timespec="seconds"),
           "kind": kind, "pid": os.getpid(), **fields}
    if session is None:
        return
    # Toplanmış klasörde günlük `_work/events.jsonl`; `work_path` ikisini de bilir.
    try:
        from common import work_path
        path = work_path(Path(session), NAME)
    except Exception:  # noqa: BLE001 — kural 1: çağıranı asla patlatma
        path = Path(session) / NAME
    _write(path, rec)


def log_global(meetings_dir: Path | str, kind: str, **fields) -> None:
    """Toplantıya bağlı OLMAYAN olay (menü açılışı, duraklatma, güncelleme…)."""
    rec = {"ts": dt.datetime.now().isoformat(timespec="seconds"),
           "kind": kind, "pid": os.getpid(), **fields}
    path = Path(meetings_dir) / GLOBAL_NAME
    try:
        if path.exists() and path.stat().st_size > MAX_BYTES:
            path.replace(path.with_suffix(".jsonl.1"))
    except OSError:
        pass
    _write(path, rec)


def both(session: Path | str | None, meetings_dir: Path | str | None,
         kind: str, **fields) -> None:
    """Hem toplantıya hem genel günlüğe yaz (kayıt başlat/durdur gibi anlar)."""
    log(session, kind, **fields)
    if meetings_dir is not None:
        log_global(meetings_dir, kind, session=Path(session).name if session else None,
                   **fields)


# --------------------------------------------------------------------------
# cihaz fotoğrafı
# --------------------------------------------------------------------------

def snapshot(cfg: dict, when: str) -> dict:
    """O ANDAKİ ses ortamının fotoğrafı.

    ALT SÜREÇ ÇAĞIRIR — ana iş parçacığından çağırma (bkz. modül başlığı).

    `when` ne zaman çekildiğini söyler: `kayit-oncesi`, `cikis-degistikten-sonra`,
    `kayit-sonrasi`, `guard`. Toplantı öncesi ile toplantı anındaki cihazları
    karşılaştırabilmek bu yüzden mümkün oluyor — 2026-12-11'de `-i :5`'in hangi
    cihaz olduğu geri getirilemedi çünkü kimse fotoğrafı çekmemişti.
    """
    import audiodev
    from common import list_audio_devices

    snap: dict = {"when": when}
    try:
        snap["output"] = audiodev.current_output()
    except Exception as exc:  # noqa: BLE001
        snap["output_error"] = str(exc)[:120]
    try:
        snap["outputs"] = audiodev.list_outputs()
    except Exception:  # noqa: BLE001
        pass
    try:
        snap["inputs"] = [{"index": i, "name": n} for i, n in list_audio_devices()]
    except Exception as exc:  # noqa: BLE001
        snap["inputs_error"] = str(exc)[:120]
    try:
        a = cfg.get("audio", {})
        snap["mic_priority"] = a.get("mic_priority")
        snap["sys_device"] = a.get("sys_device")
    except Exception:  # noqa: BLE001
        pass
    return snap


# --------------------------------------------------------------------------
# okuma
# --------------------------------------------------------------------------

def read(path: Path) -> list[dict]:
    """Bozuk satırları atlayarak okur — yarım yazılmış son satır normaldir."""
    out: list[dict] = []
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    except OSError:
        pass
    return out


def _fmt_value(v) -> str:
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)[:160]
    return str(v)


def format_line(rec: dict) -> str:
    ts = rec.get("ts", "")[11:19]
    kind = rec.get("kind", "?")
    rest = {k: v for k, v in rec.items() if k not in ("ts", "kind", "pid")}
    tail = "  ".join(f"{k}={_fmt_value(v)}" for k, v in rest.items())
    return f"  {ts}  {kind:28s} {tail}"
