#!/bin/bash
# HushScribe.app'in içindeki çalıştırılabilir dosya (`meet install-app` kopyalar).
#
# Menü çubuğunu LAUNCHD ÜZERİNDEN başlatır ya da yeniden başlatır; Python'u kendisi
# çalıştırmaz. Sebep mikrofon izni: macOS izni süreci başlatan "sorumlu" uygulamaya
# bağlar. Menü çubuğu launchd'den doğduğu sürece izin bugünkü gibi kalır; bu .app
# Python'u doğrudan başlatsaydı izin bu uygulamaya sorulur ve ayrı bir kimlik olurdu.
#
# YOL İÇERMEZ. Proje klasörü taşınabiliyor (CLAUDE.md kural 7); bu dosya ajanın
# adını biliyor, proje klasörünü launchd plist'inden okuyor. relocate.sh plist'i
# güncellediğinde uygulama da kendiliğinden doğru yeri bulur.
#
# KAYIT SÜRERKEN ÇALIŞAN MENÜYÜ YENİDEN BAŞLATMAZ. Yeniden doğan izleyici o kaydı
# "bizim başlatmadığımız bir kayıt" sayıp otomatik durdurmayı atlıyor — yaşandı,
# tests/test_stop_survives.py. Menü kapalıysa ise başlatır: kayıt sırasında durdur
# düğmesini geri getirmek tam da istenen şey. Kayıt sürerken ekrana hiçbir şey
# çizmez (kural 4); ne yaptığını menü çubuğunun loguna yazar.
LABEL="com.meeting-pipeline.menubar"
PLIST="${MEET_AGENT_PLIST:-$HOME/Library/LaunchAgents/$LABEL.plist}"
LOG="${MEET_APP_LOG:-$HOME/Library/Logs/meeting-pipeline-menubar.log}"
LAUNCHCTL="${LAUNCHCTL:-/bin/launchctl}"
OSASCRIPT="${OSASCRIPT:-/usr/bin/osascript}"
PGREP="${PGREP:-/usr/bin/pgrep}"
DOMAIN="gui/$(id -u)"

say() { mkdir -p "$(dirname "$LOG")"; echo "$(date '+%Y-%m-%d %H:%M:%S') [HushScribe.app] $*" >> "$LOG"; }

if [ ! -f "$PLIST" ]; then
  say "launchd ajanı kurulu değil ($PLIST) — hiçbir şey başlatılmadı"
  # Proje klasörünü bilmiyoruz; kayıt sürüyor mu diye guard sürecine bak. Sürüyorsa
  # diyalog YOK (kural 4: ekran paylaşımında görünür) — log yeter.
  "$PGREP" -f "src/record.py guard" >/dev/null 2>&1 && exit 1
  "$OSASCRIPT" -e 'display dialog "Menü çubuğu ajanı kurulu değil.\n\nTerminalde bir kez çalıştır:\n    meet install-agent" with title "HushScribe" buttons {"Tamam"} default button 1 with icon caution' >/dev/null 2>&1
  exit 1
fi

ROOT=$(sed -n 's:.*<string>\(.*\)/src/menubar.py</string>.*:\1:p' "$PLIST" | head -1)

recording() {
  [ -n "$ROOT" ] && [ -f "$ROOT/.state.json" ] || return 1
  # `meet status` ölü süreçlerden kalan durum dosyasını temizler; yalnızca canlı
  # bir kayıt "Kayıt sürüyor" der. Sorgu başarısız olursa kayıt VAR sayılır.
  out=$("$ROOT/bin/meet" status 2>/dev/null) || return 0
  case "$out" in *"Kayıt sürüyor"*) return 0 ;; *) return 1 ;; esac
}

if ! "$LAUNCHCTL" print "$DOMAIN/$LABEL" >/dev/null 2>&1; then
  if "$LAUNCHCTL" bootstrap "$DOMAIN" "$PLIST" >/dev/null 2>&1; then
    say "ajan yüklü değildi — yüklendi ve başlatıldı"
  else
    say "⚠ launchctl bootstrap başarısız"
    exit 1
  fi
  exit 0
fi

if "$LAUNCHCTL" print "$DOMAIN/$LABEL" 2>/dev/null | grep -q "state = running"; then
  if recording; then
    say "kayıt sürüyor — çalışan menü çubuğu YENİDEN BAŞLATILMADI"
    exit 0
  fi
  "$LAUNCHCTL" kickstart -k "$DOMAIN/$LABEL" >/dev/null 2>&1 \
    && say "menü çubuğu yeniden başlatıldı" || { say "⚠ kickstart -k başarısız"; exit 1; }
else
  "$LAUNCHCTL" kickstart "$DOMAIN/$LABEL" >/dev/null 2>&1 \
    && say "menü çubuğu kapalıydı — başlatıldı" || { say "⚠ kickstart başarısız"; exit 1; }
fi
