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


def _queue(session: Path, title: str, message: str, subtitle: str,
           level: str) -> None:
    rec = {"ts": dt.datetime.now().isoformat(timespec="seconds"), "title": title,
           "message": message, "subtitle": subtitle, "level": level}
    try:
        with open(session / WARN_NAME, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass


def read_warnings(session: Path) -> list[dict]:
    """Bekleyen uyarılar; aynı başlık bir kez. Bozuk satır atlanır."""
    out: list[dict] = []
    seen: set[str] = set()
    try:
        text = (session / WARN_NAME).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if rec.get("title") in seen:
            continue
        seen.add(rec.get("title"))
        out.append(rec)
    return out


def notify(title: str, message: str, *, subtitle: str = "", level: str = "info",
           open_path: Path | str | None = None, open_url: str | None = None,
           group: str = "meeting-pipeline") -> None:
    """Bildirim gönderir. Hiçbir koşulda çağıranı patlatmaz.

    KAYIT SÜRERKEN EKRANA HİÇBİR ŞEY ÇIKMAZ. Kullanıcı 2026-12-16'da müşteriyle
    ekran paylaşırken bir uyarı penceresi gördü ve bildirim bannerlarının da
    paylaşılan ekranda göründüğünü hatırlattı. Modalı kaldırmak yetmiyor;
    banner da aynı derecede görünür.

    Bu yüzden kayıt aktifken: uyarı seviyesindekiler toplantı klasöründeki
    `.warn.jsonl` dosyasına yazılıyor ve menü çubuğunda ⚠ olarak bekliyor,
    bilgi/sessiz olanlar yalnızca loga düşüyor. Kayıt bitince her şey normale
    dönüyor. İçerik kaybolmuyor, yalnızca ERTELENİYOR.
    """
    session = _active_session()
    if session is not None:
        # stdout zaten guard.log / stop.log'a akıyor: iz bırakmadan bastırma.
        print(f"  [bildirim ertelendi] {title} — {message}"
              + (f" ({subtitle})" if subtitle else ""), flush=True)
        if level in _QUEUED:
            _queue(session, title, message, subtitle, level)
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
