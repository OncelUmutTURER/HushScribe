"""`meet tidy` — biten bir toplantının çalışma dosyalarını `_work/` içine toplar.

NEDEN. Biten bir toplantı klasöründe okuyanın işine yarayan beş dosya var
(`mic.wav`, `sys.wav`, `<damga>-transcript.md/.json`, `<damga>-action-items.md`);
2026-12-17-1930-auto'da bunların yanında 26 log, kanal transkripti, harita ve
parça logu duruyordu. Kullanıcı (2026-12-18): "diğerleri clutter oluyor biten bir
toplantı için". Bu dosyalar teşhis ve yeniden işleme için gerekli, yani SİLİNMEZ:
`_work/` içine taşınır ve onları kullanan her kod `common.work_path()` ile bulur.

Transkript bittiğinde pipeline bunu kendisi çağırır (`post_process.tidy_folder`).
Eski klasörler için:

    meet tidy [klasör] [--dry-run]
    meet tidy --all [--dry-run]

KURALLAR, hepsi negatif testlerle korunuyor (tests/test_tidy.py):

- Yalnızca pipeline'ın kendi yazdığı, ADI BİLİNEN dosyalar taşınır
  (`common.is_work_file`). Ses, transkript, rapor, gizli dosyalar, alt
  klasörler ve kullanıcının koyduğu her şey yerinde kalır.
- Hiçbir şey silinmez, hiçbir dosyanın üstüne yazılmaz. `_work/` içinde aynı
  adda dosya varsa kökteki yerinde bırakılır ve söylenir. Tek istisna
  `events.jsonl`: eski sürümle çalışan bir süreç (yeniden başlatılmamış menü
  çubuğu) köke yeni satırlar ekleyebilir; o satırlar `_work/events.jsonl`'in
  SONUNA eklenir, sonra kökteki kopya kaldırılır — kayıp yok, sıra korunur.
- Kayıt sürerken, durdurma sürerken ya da o toplantının transkripti başka bir
  süreçte çalışırken DOKUNULMAZ.
- Ne yaptığı toplantının olay günlüğüne yazılır (`klasor.toplandi`).
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import events as E  # noqa: E402
from common import (WORK_DIR, is_work_file, load_config, looks_like_session,  # noqa: E402
                    meetings_dir, read_state, resolve_session)

APPEND_MERGE = {"events.jsonl"}


def _pid_alive(pid: int) -> bool:
    if pid <= 0 or pid == os.getpid():
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def transcribing(session: Path) -> list[int]:
    """Bu toplantı için çalışan BAŞKA transkript süreçleri (kendimiz hariç).

    `record._real_pids` ile aynı ders: pgrep, aynı anda çalışan başka bir
    pgrep'i de "eşleşen süreç" sayar; komut adı pgrep/ps olanlar elenir.
    `record` burada içe aktarılmıyor — CoreAudio'ya bağlanıyor ve toplama
    adımının ona ihtiyacı yok.
    """
    r = subprocess.run(["pgrep", "-f", f"pipeline.py --transcribe {session}"],
                       capture_output=True, text=True, timeout=10)
    out = []
    for tok in r.stdout.split():
        if not tok.isdigit() or int(tok) in (os.getpid(), os.getppid()):
            continue
        cmd = subprocess.run(["ps", "-o", "command=", "-p", tok],
                             capture_output=True, text=True, timeout=10).stdout.strip()
        if cmd and Path(cmd.split(" ")[0]).name not in ("pgrep", "ps"):
            out.append(int(tok))
    return out


STOP_OWNERS = ("record.py", "menubar.py", "audiowatch.py", "bin/meet")


def _stop_owner(pid: int) -> str | None:
    """Kilidin sahibi gerçekten bir durdurma mı? Öyleyse sebep, değilse None.

    Yaşıyor olması yetmez: macOS pid'leri yeniden kullanır. 2026-12-15-2047-auto
    klasöründeki bayat `.stop.lock` 71823 diyordu ve o pid artık
    AccessibilityVisualsAgent'tı — "canlı" sayılınca klasör hiç toplanamıyordu.
    Komut satırı bizim süreçlerimizden birini adlandırıyorsa durdurma sürüyor.
    `ps` başarısız olur ya da zaman aşımına uğrarsa güvenli taraf: dokunma.
    """
    try:
        r = subprocess.run(["ps", "-o", "command=", "-p", str(pid)],
                           capture_output=True, text=True, timeout=10)
    except Exception as exc:  # noqa: BLE001
        return f"durdurma kilidi sorgulanamadı (pid {pid}: {exc})"
    cmd = r.stdout.strip()
    if r.returncode != 0 and not cmd:
        # ps 1 döner: süreç az önce bitti — kilit bayat
        return None if not _pid_alive(pid) else f"durdurma kilidi sorgulanamadı (pid {pid})"
    if any(k in cmd for k in STOP_OWNERS):
        return f"durdurma sürüyor (pid {pid})"
    return None


def busy(session: Path) -> str | None:
    """Bu klasöre şu an dokunulmamalı mı? Sebebi döner; serbestse None."""
    st = read_state()
    if st and st.get("session_dir"):
        try:
            if Path(st["session_dir"]).resolve() == session.resolve():
                return "kayıt sürüyor"
        except OSError:
            pass
    lock = session / ".stop.lock"
    if lock.exists():
        try:
            owner = int(lock.read_text().strip() or 0)
        except (OSError, ValueError):
            owner = 0
        if _pid_alive(owner):
            why = _stop_owner(owner)
            if why:
                return why
    try:
        others = transcribing(session)
    except Exception as exc:  # noqa: BLE001 — sorgulanamıyorsa güvenli taraf: dokunma
        return f"transkript süreci sorgulanamadı ({exc})"
    if others:
        return f"transkript çalışıyor (pid {others[0]})"
    return None


def plan(session: Path) -> list[Path]:
    """Kökte duran ve taşınacak çalışma dosyaları."""
    return sorted(p for p in session.iterdir()
                  if p.is_file() and not p.is_symlink()
                  and not p.name.startswith(".")
                  and is_work_file(session, p.name))


def tidy(session: Path, dry: bool = False, why: str = "elle") -> dict:
    """Çalışma dosyalarını `_work/` içine taşır. Ne yaptığını sözlük olarak döner."""
    session = Path(session)
    res: dict = {"moved": [], "merged": [], "conflict": [], "refused": None}
    if not session.is_dir():
        res["refused"] = "klasör yok"
        return res
    reason = busy(session)
    if reason:
        res["refused"] = reason
        if not dry:
            E.log(session, "klasor.toplanmadi", sebep=why, neden=reason)
        return res
    todo = plan(session)
    if not todo or dry:
        res["moved"] = [p.name for p in todo]
        return res

    work = session / WORK_DIR
    work.mkdir(exist_ok=True)
    for src in todo:
        dest = work / src.name
        try:
            if not dest.exists():
                os.rename(src, dest)
                res["moved"].append(src.name)
            elif src.name in APPEND_MERGE:
                data = src.read_bytes()
                with open(dest, "ab") as fh:
                    fh.write(data)
                    fh.flush()
                    os.fsync(fh.fileno())
                src.unlink()
                res["merged"].append(src.name)
            else:
                res["conflict"].append(src.name)
        except OSError as exc:
            res["conflict"].append(f"{src.name} ({exc})")
    E.log(session, "klasor.toplandi", sebep=why, tasinan=len(res["moved"]),
          birlestirilen=res["merged"], cakisan=res["conflict"])
    return res


def _say(session: Path, res: dict, dry: bool) -> None:
    if res["refused"]:
        print(f"  {session.name:<28} DOKUNULMADI — {res['refused']}")
        return
    n = len(res["moved"])
    if not n and not res["merged"] and not res["conflict"]:
        print(f"  {session.name:<28} zaten toplu")
        return
    verb = "taşınacak" if dry else "taşındı"
    line = f"  {session.name:<28} {n} dosya {verb}"
    if res["merged"]:
        line += f" · birleştirildi: {', '.join(res['merged'])}"
    print(line)
    for c in res["conflict"]:
        print(f"      ⚠ {c}: {WORK_DIR}/ içinde aynı adda dosya var, kökte bırakıldı")


def main() -> None:
    ap = argparse.ArgumentParser(
        description="Biten toplantının loglarını ve çalışma dosyalarını _work/ içine toplar")
    ap.add_argument("session", nargs="?", help="toplantı klasörü (boşsa bulunduğun dizin)")
    ap.add_argument("--all", action="store_true", help="meetings_dir altındaki bütün toplantılar")
    ap.add_argument("--dry-run", action="store_true", help="yalnızca ne taşınacağını göster")
    a = ap.parse_args()

    if a.all:
        root = meetings_dir(load_config())
        sessions = sorted(p for p in root.iterdir()
                          if p.is_dir() and not p.name.startswith((".", "_"))
                          and looks_like_session(p))
    else:
        sessions = [resolve_session(a.session)]

    total = refused = 0
    for s in sessions:
        res = tidy(s, dry=a.dry_run, why="meet tidy")
        _say(s, res, a.dry_run)
        total += len(res["moved"])
        refused += bool(res["refused"])
    if len(sessions) > 1:
        print(f"\n{len(sessions)} klasör · {total} dosya "
              f"{'taşınacak' if a.dry_run else 'taşındı'}"
              + (f" · {refused} klasöre dokunulmadı" if refused else ""))
    if a.dry_run:
        print("(KURU ÇALIŞTIRMA — hiçbir dosya taşınmadı)")


if __name__ == "__main__":
    main()
