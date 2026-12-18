"""`meet events` — bir toplantıda sistemsel/yazılımsal olarak NE OLDU.

Bir kaydı incelerken ilk bakılacak yer burası olmalı. Tek bir toplantı için
`events.jsonl`, toplantıya bağlı olmayan olaylar için `<Meetings>/.events.jsonl`.

    meet events                      bulunduğun klasör (ya da en son toplantı)
    meet events <klasör>             o toplantı
    meet events --global [N]         son N genel olay (menü tıklamaları vb.)
    meet events <klasör> --json      ham satırlar (başka araca vermek için)
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import events as E  # noqa: E402
from common import load_config, meetings_dir, resolve_session, work_path  # noqa: E402

# Teşhiste en çok işe yarayan olaylar; `--all` verilmezse gürültü elenir.
NOISY = {"menu.komut.bitti"}


def show(path: Path, as_json: bool, show_all: bool, limit: int | None) -> int:
    recs = E.read(path)
    if not recs:
        print(f"  (olay yok: {path})")
        return 0
    if not show_all:
        recs = [r for r in recs if r.get("kind") not in NOISY]
    if limit:
        recs = recs[-limit:]
    if as_json:
        for r in recs:
            print(json.dumps(r, ensure_ascii=False))
        return 0
    for r in recs:
        print(E.format_line(r))
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description="Toplantı olay günlüğünü göster")
    ap.add_argument("session", nargs="?", help="toplantı klasörü")
    ap.add_argument("--global", dest="glob", action="store_true",
                    help="toplantıya bağlı olmayan olaylar (menü, duraklatma…)")
    ap.add_argument("-n", type=int, default=None, help="son N olay")
    ap.add_argument("--json", action="store_true", help="ham JSON satırları")
    ap.add_argument("--all", action="store_true", help="gürültülü olayları da göster")
    a = ap.parse_args()

    if a.glob:
        cfg = load_config()
        path = meetings_dir(cfg) / E.GLOBAL_NAME
        print(f"=== genel olaylar · {path} ===")
        sys.exit(show(path, a.json, a.all, a.n or 60))

    session = resolve_session(a.session)
    print(f"=== {session.name} ===")
    sys.exit(show(work_path(session, E.NAME), a.json, a.all, a.n))


if __name__ == "__main__":
    main()
