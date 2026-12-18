"""macOS bildirimleri.

terminal-notifier varsa onu kullanır: kendi bundle kimliği olduğu için Sistem
Ayarları > Bildirimler altında görünür, izin verilebilir ve bildirime tıklayınca
bir klasör/dosya açılabilir. Yoksa osascript'e düşer (o da çalışır ama izinleri
Script Editor'a bağlıdır ve sessizce bastırılabilir).
"""
from __future__ import annotations

import datetime as dt
import json
import shutil
import subprocess
import time
from pathlib import Path

_TN = shutil.which("terminal-notifier") or "/opt/homebrew/bin/terminal-notifier"

LEVELS = {
    "info": "Glass",
    "warn": "Basso",
    "error": "Sosumi",
    "quiet": None,
}

# Kayıt sürerken ekrana çıkan bildirimlerin biriktiği dosya.
WARN_NAME = ".warn.jsonl"
# Kendiliğinden düzelen uyarıların çözüm kayıtları (bkz. `resolve`).
RESOLVED_NAME = ".warn.resolved.jsonl"
_QUEUED = {"warn", "error"}        # bilgi/sessiz olanlar yalnızca loga gider


def _active_session() -> Path | None:
    """Şu an kayıt sürüyorsa toplantı klasörü, yoksa None.

    Durum dosyasını okur — ucuz, ve `notify` sıcak bir yolda değil. İçeri
    import: `common` bu modülü import etmiyor ama döngü riskini sıfırlamak için
    yine de fonksiyon içinde.
    """
    try:
        from common import read_state
        st = read_state()
        return Path(st["session_dir"]) if st else None
    except Exception:  # noqa: BLE001
        return None


def _key(rec: dict) -> str:
    """Uyarının kimliği. Anahtarı olmayan (eski ya da anahtar verilmemiş)
    kayıtlarda başlık — eski davranış: aynı başlık bir kez."""
    return rec.get("key") or rec.get("title") or ""


def _t(rec: dict) -> float:
    """Kaydın zamanı (epoch). Yeni kayıtlarda kesin `t`, eskilerde `ts`."""
    t = rec.get("t")
    if isinstance(t, (int, float)):
        return float(t)
    try:
        return dt.datetime.fromisoformat(str(rec.get("ts"))).timestamp()
    except ValueError:
        return 0.0


def _queue(session: Path, title: str, message: str, subtitle: str,
           level: str, key: str | None = None) -> None:
    rec = {"ts": dt.datetime.now().isoformat(timespec="seconds"),
           "t": time.time(), "title": title,
           "message": message, "subtitle": subtitle, "level": level,
           "key": key or title}
    try:
        with open(session / WARN_NAME, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass
    _event(session, "uyari.ertelendi", key=rec["key"], title=title, level=level)


def _event(session: Path, kind: str, **fields) -> None:
    """Olay günlüğüne yaz — `.warn.jsonl` kayıt bitince silinir, iz burada kalır."""
    try:
        import events
        events.log(session, kind, **fields)
    except Exception:  # noqa: BLE001 — bildirim yolu hiçbir zaman patlamaz
        pass


def _jsonl(path: Path) -> list[dict]:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def _scan(session: Path) -> tuple[dict[str, dict], dict[str, dict]]:
    """(etkin uyarılar, çözülmüş uyarılar) — ikisi de anahtar → kayıt.

    Çözümler AYRI dosyada (`RESOLVED_NAME`): eski sürüm bir menü çubuğu
    (güncellemeden sonra yeniden başlatılmamış) `.warn.jsonl`'daki her satırı
    uyarı sanar; çözüm satırı orada başlıksız bir "⚠" olarak görünürdü.

    Bir çözüm, o anahtarın `upto_t` anına kadar verilmiş satırlarını kapatır.
    Sonra AYNI anahtar yeniden verilirse uyarı yeniden etkin olur: sorun geri
    döndüyse menüde yine görünmeli.
    """
    upto: dict[str, dict] = {}
    for r in _jsonl(session / RESOLVED_NAME):
        k = r.get("key")
        if k and float(r.get("upto_t", 0)) >= float(upto.get(k, {}).get("upto_t", -1)):
            upto[k] = r
    active: dict[str, dict] = {}
    closed: dict[str, dict] = {}
    for rec in _jsonl(session / WARN_NAME):
        k = _key(rec)
        r = upto.get(k)
        if r is not None and _t(rec) <= float(r.get("upto_t", 0)):
            closed.setdefault(k, {**rec, "resolved_ts": r.get("ts"),
                                  "reason": r.get("reason"),
                                  "seviye_db": r.get("seviye_db")})
        elif k not in active:          # aynı uyarı tekrarlanırsa ilk kayıt kalır
            active[k] = rec
    resolved = {k: v for k, v in closed.items() if k not in active}
    return active, resolved


def read_warnings(session: Path) -> list[dict]:
    """Bekleyen (ÇÖZÜLMEMİŞ) uyarılar; aynı anahtar bir kez. Bozuk satır atlanır."""
    return list(_scan(session)[0].values())


def read_resolved(session: Path) -> list[dict]:
    """Kayıt sırasında verilip sonra kendiliğinden ÇÖZÜLEN uyarılar.

    Menüde "✓ … düzeldi" olarak gösterilir: kullanıcı toplantı sırasında
    "sesim kaydediliyor mu" diye doğrulayabilsin. Kullanıcı 2026-12-18:
    *"bu uyarı gitmiyor… sesim kaydedilmiyor mu şüphesi doğruyor toplantı
    esnasında ve doğrulama şansım olmuyor."*
    """
    return list(_scan(session)[1].values())


def resolve(session: Path, key: str, *, reason: str, **fields) -> bool:
    """Etkin bir uyarıyı ÇÖZÜLDÜ olarak işaretle. Etkin değilse hiçbir şey yazmaz.

    Uyarı SİLİNMEZ: yanına bir çözüm kaydı eklenir (iz kalır) ve olay
    günlüğüne `uyari.cozuldu` düşer. Hangi uyarının neyle çözüleceğine
    çağıran karar verir — burada yalnızca kayıt tutulur.
    """
    active, _ = _scan(session)
    if key not in active:
        return False
    upto_t = max(_t(r) for r in _jsonl(session / WARN_NAME) if _key(r) == key)
    rec = {"ts": dt.datetime.now().isoformat(timespec="seconds"), "key": key,
           "upto_t": upto_t, "reason": reason, **fields}
    try:
        with open(session / RESOLVED_NAME, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        return False
    _event(session, "uyari.cozuldu", key=key, title=active[key].get("title"),
           verildi=active[key].get("ts"), sebep=reason, **fields)
    return True


def notify(title: str, message: str, *, subtitle: str = "", level: str = "info",
           open_path: Path | str | None = None, open_url: str | None = None,
           group: str = "meeting-pipeline", key: str | None = None) -> None:
    """Bildirim gönderir. Hiçbir koşulda çağıranı patlatmaz.

    KAYIT SÜRERKEN EKRANA HİÇBİR ŞEY ÇIKMAZ. Kullanıcı 2026-12-16'da müşteriyle
    ekran paylaşırken bir uyarı penceresi gördü ve bildirim bannerlarının da
    paylaşılan ekranda göründüğünü hatırlattı. Modalı kaldırmak yetmiyor;
    banner da aynı derecede görünür.

    Bu yüzden kayıt aktifken: uyarı seviyesindekiler toplantı klasöründeki
    `.warn.jsonl` dosyasına yazılıyor ve menü çubuğunda ⚠ olarak bekliyor,
    bilgi/sessiz olanlar yalnızca loga düşüyor. Kayıt bitince her şey normale
    dönüyor. İçerik kaybolmuyor, yalnızca ERTELENİYOR.

    `key`: uyarının kimliği (verilmezse başlık). Sorun kendiliğinden düzelince
    `resolve(session, key, …)` uyarıyı menüden kaldırabilsin diye. Anahtarı
    olmayan bir uyarı hiçbir zaman kendiliğinden kalkmaz.
    """
    session = _active_session()
    if session is not None:
        # stdout zaten guard.log / stop.log'a akıyor: iz bırakmadan bastırma.
        print(f"  [bildirim ertelendi] {title} — {message}"
              + (f" ({subtitle})" if subtitle else ""), flush=True)
        if level in _QUEUED:
            _queue(session, title, message, subtitle, level, key)
        return
    try:
        if Path(_TN).exists():
            cmd = [_TN, "-title", title, "-message", message, "-group", group]
            if subtitle:
                cmd += ["-subtitle", subtitle]
            sound = LEVELS.get(level)
            if sound:
                cmd += ["-sound", sound]
            # open_url yalnızca http(s) kabul eder: bildirime tıklayınca rastgele
            # bir şema açmak istemiyoruz.
            if open_url and open_url.startswith(("https://", "http://")):
                cmd += ["-open", open_url]
            elif open_path:
                cmd += ["-open", f"file://{Path(open_path).resolve()}"]
            subprocess.run(cmd, capture_output=True, timeout=5)
            return
        body = f"{subtitle}\n{message}" if subtitle else message
        subprocess.run(
            ["osascript", "-e",
             f"display notification {json.dumps(body)} with title {json.dumps(title)}"],
            capture_output=True, timeout=5)
    except Exception:  # noqa: BLE001 — bildirim hiçbir zaman akışı durdurmamalı
        pass
