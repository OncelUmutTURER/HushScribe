#!/bin/bash
# Durdurmanın, toplantı klasörü ortadan kalksa bile çalıştığını GERÇEK ffmpeg
# ile doğrular. Birim test (tests/test_stop_survives.py) parçaları ayrı ayrı
# sınıyor; bu, olayı birebir yeniden kuruyor.
#
# Yaşanan olay (2026-12-16): kullanıcı istemediği bir kaydın klasörünü Finder'dan
# çöp kutusuna attı. ffmpeg aynı inode'lara yazmayı sürdürdü, `cmd_stop` ise
# `stop.log`'u açarken öldü — ne izleyicinin durdurması ne de kullanıcının menü
# tıklaması işe yaradı, kayıt 25 dakika daha sürdü.
#
# Mikrofonu açan her test otomatik kaydı tetikler: başta duraklat, sonunda
# soğumaya bırak.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
M="$ROOT/bin/meet"
MEETINGS="${MEETINGS_DIR:-$HOME/Meetings}"

"$M" snooze 5 >/dev/null 2>&1
sleep 1
"$M" start klasor-kaybolma-testi >/tmp/_stoptest_start.log 2>&1
S=$(ls -dt "$MEETINGS"/*klasor-kaybolma-testi 2>/dev/null | head -1)
[ -n "$S" ] || { echo "HATA: test kaydı başlamadı, bak: /tmp/_stoptest_start.log"; exit 1; }
echo "oturum: $S"
sleep 5

PIDS=$(ps -eo pid,args | grep "$S" | grep ffmpeg | grep -v grep | awk '{print $1}' | tr '\n' ' ')
echo "ffmpeg pid'leri: $PIDS"

echo "--- klasör taşınıyor (çöp kutusu taklidi) ---"
mv "$S" "$S-TASINDI"

echo "--- meet stop ---"
"$M" stop test-klasor-yok 2>&1 | sed 's/^/    /' | tail -10
sleep 2

echo "--- SONUÇ ---"
FAIL=0
if [ -z "$("$M" status 2>&1 | grep -i 'Kayıt yok')" ]; then
  echo "  ✗ durum dosyası temizlenmedi"; FAIL=1
else
  echo "  ✓ durum dosyası temizlendi"
fi
LEFT=$(ps -p $PIDS -o pid= 2>/dev/null | wc -l | tr -d ' ')
if [ "$LEFT" != "0" ]; then
  echo "  ✗ $LEFT ffmpeg hâlâ yaşıyor (kayıt sürüyor demektir)"; FAIL=1
else
  echo "  ✓ ffmpeg süreçlerinin hepsi öldü"
fi
if "$M" events --global -n 5 2>/dev/null | grep -q 'durdurma.klasorsuz'; then
  echo "  ✓ olay günlüğüne 'durdurma.klasorsuz' düştü"
else
  echo "  ✗ olay günlüğünde iz yok"; FAIL=1
fi

echo "--- temizlik ---"
"$M" snooze 2 >/dev/null 2>&1
rm -rf "$S-TASINDI" && echo "  test klasörü silindi"
echo "  (2 dakikalık duraklatma kendiliğinden açılacak)"
echo
[ "$FAIL" = "0" ] && echo "SONUÇ: geçti" || echo "SONUÇ: BAŞARISIZ"
exit "$FAIL"
