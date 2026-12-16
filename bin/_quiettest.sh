#!/bin/bash
# Kayıt SÜRERKEN ekrana hiçbir şey çizilmediğini GERÇEK sistemde doğrular.
#
# Neden gerekli: birim test kaynak kodun şeklini sınayabiliyor ama "ekranda bir
# pencere açıldı mı" sorusunu sınayamıyor. Burada ölçülebilir iki şey var:
#   1. bekleyen onay dosyası YERİNDE kalmalı (modal açılsaydı tüketilirdi)
#   2. notify() çağrısı ekrana değil kuyruğa (.warn.jsonl) gitmeli
#
# Kullanıcının şikâyeti (2026-12-16): toplantıda karşı tarafı dinlerken uyarı
# penceresi çıktı — ve o sırada ekranını MÜŞTERİYLE paylaşıyordu.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
M="$ROOT/bin/meet"
PY="$ROOT/venv/bin/python"
MEETINGS="${MEETINGS_DIR:-$HOME/Meetings}"

"$M" snooze 5 >/dev/null 2>&1
sleep 1
"$M" start sessizlik-testi >/tmp/_quiettest_start.log 2>&1
S=$(ls -dt "$MEETINGS"/*sessizlik-testi 2>/dev/null | head -1)
[ -n "$S" ] || { echo "HATA: test kaydı başlamadı, bak: /tmp/_quiettest_start.log"; exit 1; }
echo "oturum: $S"

FAIL=0

echo "--- 1) bekleyen onay sorusu modal açmamalı ---"
cat > "$S/.ask.json" <<EOF
{"key":"test","title":"TEST uyarısı","body":"Bu bir testtir.","action":"info",
 "session":"$S","ts":"2026-01-01T00:00:00"}
EOF
sleep 8                      # menü iki saniyede bir bakıyor
if [ -f "$S/.ask.json" ]; then
  echo "  ✓ soru dosyası yerinde — ekrana pencere çıkmadı"
else
  echo "  ✗ soru tüketilmiş — kayıt sürerken modal açılmış"; FAIL=1
fi
rm -f "$S/.ask.json"

echo "--- 2) notify() ekrana değil kuyruğa gitmeli ---"
"$PY" - <<EOF
import sys; sys.path.insert(0, "$ROOT/src")
from notify import notify
notify("TEST uyarı", "kuyruğa girmeli", level="error")
notify("TEST bilgi", "kuyruğa GİRMEMELİ", level="info")
EOF
sleep 1
if grep -q "TEST uyarı" "$S/.warn.jsonl" 2>/dev/null; then
  echo "  ✓ uyarı seviyesi kuyruğa yazıldı"
else
  echo "  ✗ uyarı kuyruğa yazılmadı"; FAIL=1
fi
if grep -q "TEST bilgi" "$S/.warn.jsonl" 2>/dev/null; then
  echo "  ✗ bilgi seviyesi de kuyruğa girmiş (menü gürültüsü)"; FAIL=1
else
  echo "  ✓ bilgi seviyesi yalnızca loga gitti"
fi

echo "--- temizlik ---"
"$M" stop test-sessizlik >/tmp/_quiettest_stop.log 2>&1
sleep 2
pkill -f "pipeline.py --transcribe $S" 2>/dev/null
sleep 1
rm -rf "$S" && echo "  test klasörü silindi"
"$M" snooze 2 >/dev/null 2>&1
echo "  (2 dakikalık duraklatma kendiliğinden açılacak)"
echo
[ "$FAIL" = "0" ] && echo "SONUÇ: geçti" || echo "SONUÇ: BAŞARISIZ"
exit "$FAIL"
