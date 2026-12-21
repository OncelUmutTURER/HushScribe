"""Kayıt bitince sistem çıkışını kayıt öncesine geri almak — ve orada tutmak.

İki parça:

`restore(cfg, prev, session)` durdurmanın içinden bir kez çalışır. Yalnızca
çıkış hâlâ BİZİM Multi-Output'umuzdaysa dokunur; kullanıcının ya da macOS'un
seçtiği gerçek bir cihazı asla ezmez, yeni bir kayıt başlamışsa hiç dokunmaz.

`settle(cfg, target, session)` ayrı bir süreçte, durdurmadan sonraki ilk
dakikada birkaç kez bakar. NEDEN (ölçüldü, 2026-12-17-1618): durdurma çıkışı
17:20:30'da geri aldı, 17:20:36'da çıkış yeniden "Meeting Output BT" idi ve
19:30'daki bir sonraki kayda kadar öyle kaldı. Çıkışı geri çeviren bizim
kodumuz değildi (guard ölmüştü, başka set_output yok); toplantı uygulaması
kendi hatırladığı cihaza döndü. Yani tek seferlik geri alma yetmiyor.

Her karar `events.jsonl`'a yazılır (kural 2): kim neyi neden değiştirdi ya da
neden DEĞİŞTİRMEDİ.
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import audiodev
import events as E
from common import read_state

# Durdurmadan sonra kaçıncı saniyelerde bakılacağı. İlk ölçülen geri dönüş
# 6 sn içindeydi; pencere geniş tutuldu, her düzeltme olay olarak yazıldığı
# için gerçek dağılım buradan ölçülecek.
SETTLE_AT_S = (3, 8, 15, 30, 60)
# Bir şey çıkışı inatla geri çeviriyorsa onunla sonsuza kadar kavga etme.
MAX_CORRECTIONS = 2


def restore(cfg: dict, prev: str | None, session: Path | str | None,
            say=print) -> str | None:
    """Çıkışı geri alır. Geri aldığı (ya da zaten doğru olan) hedefi döner,
    dokunmadıysa None. Hiçbir koşulda istisna fırlatmaz: durdurmayı bozmamalı."""
    try:
        return _restore(cfg, prev, session, say)
    except Exception as exc:  # noqa: BLE001
        say(f"  ⚠ çıkış geri alınırken hata: {exc}")
        E.log(session, "cikis.geri_alinamadi", sebep=f"istisna: {exc}"[:200])
        return None


def _restore(cfg, prev, session, say) -> str | None:
    if read_state() is not None:
        # Arada yeni bir kayıt başladı (izleyici); çıkış artık onun.
        say("  çıkışa dokunulmadı: yeni bir kayıt başlamış")
        E.log(session, "cikis.dokunulmadi", sebep="yeni kayıt sürüyor", onceki=prev)
        return None
    cur = audiodev.current_output()
    if cur is None:
        say("  ⚠ çıkış okunamadı — geri alma denenmedi")
        E.log(session, "cikis.dokunulmadi", sebep="çıkış okunamadı", onceki=prev)
        return None
    inv = audiodev.output_inventory(cfg)
    if not audiodev.is_ours(cfg, cur, inv):
        # Kullanıcı (ya da macOS) kayıt bitmeden başka bir cihaz seçmiş.
        say(f"  çıkışa dokunulmadı: '{cur}' bizim Multi-Output'umuz değil")
        E.log(session, "cikis.dokunulmadi", sebep="çıkış Multi-Output değil",
              simdiki=cur, onceki=prev)
        return None
    target, why = audiodev.idle_output(cfg, prev, inv)
    if not target:
        say(f"  ⚠ çıkış geri alınamadı: {why}")
        E.log(session, "cikis.geri_alinamadi", simdiki=cur, onceki=prev, sebep=why)
        return None
    ok = audiodev.set_output(target)
    now = audiodev.current_output() if ok else cur
    verified = (now or "").lower() == target.lower()
    if verified:
        say(f"  çıkış geri alındı: {cur} -> {target}  ({why})")
    else:
        say(f"  ⚠ çıkış '{target}' olarak geri alınamadı, şu an: {now}")
    E.log(session, "cikis.geri_alindi" if verified else "cikis.geri_alinamadi",
          simdiki=cur, hedef=target, onceki=prev, sebep=why, dogrulandi=verified,
          sonra=now)
    return target


def spawn_settle(target: str, session: Path | str) -> None:
    """`settle`'ı ayrı oturumda başlatır; durdurmayı (ve izleyiciyi) bekletmez."""
    root = Path(__file__).resolve().parent
    subprocess.Popen([sys.executable, str(root / "restoreout.py"), "settle",
                      target, str(session)],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def settle(cfg: dict, target: str, session: Path | str | None,
           at_s=SETTLE_AT_S, sleep=time.sleep) -> int:
    """Durdurmadan sonra çıkış Multi-Output'a geri döndüyse yeniden geri alır.

    Dokunmadan çıkar: yeni kayıt başladıysa, kullanıcı başka bir gerçek cihaz
    seçtiyse ya da MAX_CORRECTIONS'a ulaşıldıysa. Kaç düzeltme yaptığını döner.
    """
    fixes, t = 0, 0.0
    for when in at_s:
        sleep(max(0.0, when - t))
        t = when
        if read_state() is not None:
            E.log(session, "cikis.izleme.bitti", sebep="yeni kayıt başladı",
                  saniye=when, duzeltme=fixes)
            return fixes
        cur = audiodev.current_output()
        if cur is None or cur.lower() == target.lower():
            continue
        inv = audiodev.output_inventory(cfg)
        if not audiodev.is_ours(cfg, cur, inv):
            E.log(session, "cikis.izleme.bitti", sebep="başka bir cihaz seçildi",
                  simdiki=cur, hedef=target, saniye=when, duzeltme=fixes)
            return fixes
        if fixes >= MAX_CORRECTIONS:
            E.log(session, "cikis.izleme.bitti", sebep="düzeltme sınırı",
                  simdiki=cur, hedef=target, saniye=when, duzeltme=fixes)
            return fixes
        new, why = audiodev.idle_output(cfg, target, inv)
        ok = bool(new) and audiodev.set_output(new)
        fixes += 1
        E.log(session, "cikis.geri_dondu", simdiki=cur, hedef=new, sebep=why,
              saniye=when, basarili=ok)
        if new:
            target = new
    return fixes


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "settle":
        from common import load_config
        settle(load_config(), sys.argv[2], sys.argv[3])
    else:
        sys.exit("kullanım: restoreout.py settle <hedef> <oturum>")
