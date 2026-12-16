#!/bin/bash
# Olay günlüğünün GERÇEK bir kayıtta dolduğunu doğrular: cihaz fotoğrafı, kanal
# hızları, mikrofon denemesi, başlangıç ve bitiş.
#
# İlk çalıştırmasında kendi hatamı yakaladı (`transkript.baslamadi exit=1
# UnboundLocalError`) — altı saniyelik bir kayıtta. Eskiden bu, günler sonra
# "bu toplantının transkripti yok" diye fark edilirdi.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
M="$ROOT/bin/meet"
MEETINGS="${MEETINGS_DIR:-$HOME/Meetings}"

"$M" snooze 5 >/dev/null 2>&1
sleep 1
"$M" start olay-testi >/tmp/_eventtest_start.log 2>&1
S=$(ls -dt "$MEETINGS"/*olay-testi 2>/dev/null | head -1)
[ -n "$S" ] || { echo "HATA: test kaydı başlamadı, bak: /tmp/_eventtest_start.log"; exit 1; }
echo "oturum: $S"
sleep 6
"$M" stop test-olay >/tmp/_eventtest_stop.log 2>&1
sleep 2

echo "--- olaylar ---"
"$M" events "$S" --all 2>&1 | cut -c1-150

FAIL=0
for k in kayit.basladi cihazlar kanal.hiz mikrofon.deneme kayit.akis.kuruldu kayit.durdu; do
  if "$M" events "$S" --all 2>/dev/null | grep -q "$k"; then
    echo "  ✓ $k"
  else
    echo "  ✗ $k YOK"; FAIL=1
  fi
done

echo "--- temizlik ---"
pkill -f "pipeline.py --transcribe $S" 2>/dev/null
sleep 1
rm -rf "$S" && echo "  test klasörü silindi"
"$M" snooze 2 >/dev/null 2>&1
echo
[ "$FAIL" = "0" ] && echo "SONUÇ: geçti" || echo "SONUÇ: BAŞARISIZ"
exit "$FAIL"
