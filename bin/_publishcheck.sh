#!/bin/bash
# Yayın öncesi gizlilik taraması: SAHNELENEN dosyalarda ve commit edilmiş ama henüz
# GÖNDERİLMEMİŞ commit'lerde sır, müşteri adı, ürün adı ya da kişisel veri kaldı mı?
#
# İKİSİ DE GEREKLİ: ilk sürüm yalnızca sahneye bakıyordu, oysa yayın akışında
# değişiklik çoktan commit edilmiş oluyor — 1.2.0'da "0 dosya, yayına uygun" dedi,
# yani hiçbir şeye bakmadan onayladı. Commit'ler TEK TEK taranıyor (toplam fark
# değil): bir commit'te girip sonrakinde silinen sır da geçmişle birlikte yayına gider.
#
# Herkese açık bir depoya bir kez sır gönderildiğinde geçmişten temizlemek zordur;
# bu yüzden push'tan ÖNCE çalışır ve bulursa sıfırdan farklı kodla çıkar.
set -uo pipefail
cd "$(cd "$(dirname "$0")/.." && pwd)"
export PATH=/opt/homebrew/bin:/usr/bin:/bin:$PATH

echo "=== sahnelenen dosya sayısı ==="
git diff --cached --name-only | wc -l

# Neyin gönderileceği: origin/main'de olmayan commit'ler. origin/main yoksa neyin
# yayında olduğu BİLİNMİYOR demektir; o zaman bütün geçmişe bakılıyor.
if git rev-parse -q --verify refs/remotes/origin/main >/dev/null; then
  RANGE="refs/remotes/origin/main..HEAD"
else
  RANGE="HEAD"
  echo "  (origin/main yok — bütün geçmiş taranıyor)"
fi
OUT=$(mktemp -d); trap 'rm -rf "$OUT"' EXIT
git rev-list "$RANGE" > "$OUT/revs" || { echo "HATA: commit listesi alınamadı"; exit 1; }
echo "  gönderilecek commit: $(wc -l < "$OUT/revs" | tr -d ' ')"

echo
echo "=== gizli kalması gerekenler depoya girmiyor mu ==="
# DİKKAT: `git check-ignore` index'i de hesaba katıyor — bir dosya bir kez
# izlenmeye başladıysa .gitignore'da olsa bile "yok sayılmıyor" der ve asıl soru
# zaten budur. Bu yüzden iki şeyi birden sınıyoruz: index'te mi, ve desen tutuyor mu.
FAIL=0
# CLAUDE.md ARTIK DEPODA (temizlenmiş ajan kılavuzu). Kuruma özel yarısı
# CLAUDE.local.md'de duruyor ve burada aranan odur.
SECRET_FILES=".env config.yaml glossary.md glossary-candidates.md CLAUDE.local.md
              TEST-OKUMA-METNI.md venv .state.json .autostart-enabled"
for f in $SECRET_FILES; do
  if [ ! -e "$f" ]; then
    echo "  · $f (dosya yok)"
  elif git ls-files --error-unmatch "$f" >/dev/null 2>&1; then
    echo "  ✗ $f İNDEKSTE — git rm --cached \"$f\""; FAIL=1
  elif git check-ignore --no-index -q "$f" 2>/dev/null; then
    echo "  ✓ $f"
  else
    echo "  ✗ $f .gitignore ile eşleşmiyor"; FAIL=1
  fi
done

# Gönderilecek commit'lerden biri bile eklemişse, sonradan silinmiş olsa da gider.
while read -r c; do
  for f in $SECRET_FILES; do
    if [ -n "$(git diff-tree -r -m --root --no-commit-id --name-only --diff-filter=d "$c" -- "$f")" ]; then
      echo "  ✗ $f gönderilmemiş commit'te: $(git log -1 --format='%h %s' "$c")"; FAIL=1
    fi
  done
done < "$OUT/revs"

echo
echo "=== sahnelenen ve gönderilecek içerikte hassas kelime taraması ==="
# BU LİSTE DEPOYA GİRMEZ. İlk sürümde aranacak adlar (ürün, müşteri, cihaz) doğrudan
# bu dosyanın içindeydi ve herkese açık depoda yayınlandı — yani tarayıcının kendisi,
# gizlenmesi gereken adların listesini sızdırdı. Artık kuruma özel desenler
# `.publishcheck-patterns` dosyasından okunuyor (.gitignore'da, her satıra bir desen).
# Burada yalnızca HERKES için geçerli olan anahtar/token kalıpları duruyor.
# DİKKAT: liste boşlukla bölünüyor, yani desenlerin içinde BOŞLUK OLAMAZ.
# ("-----BEGIN RSA PRIVATE KEY-----" yazınca grep parçalanmış desenle patlıyor.)
PATTERNS='hf_[A-Za-z0-9]{12} sk-ant-[A-Za-z0-9_-]{12} ghp_[A-Za-z0-9]{12}
          AKIA[A-Z0-9]{12} BEGIN.?[A-Z]*.?PRIVATE.?KEY'
LOCAL_PATTERNS=".publishcheck-patterns"
if [ -f "$LOCAL_PATTERNS" ]; then
  EXTRA=$(grep -vE '^\s*(#|$)' "$LOCAL_PATTERNS" | tr '\n' ' ')
  PATTERNS="$PATTERNS $EXTRA"
  echo "  ($(grep -cvE '^\s*(#|$)' "$LOCAL_PATTERNS") yerel desen $LOCAL_PATTERNS dosyasından eklendi)"
else
  echo "  (yerel desen dosyası yok: $LOCAL_PATTERNS — kuruma özel adları oraya yaz)"
fi
# Kendi desen listesini bulmasın: tarayıcıların kendi dosyaları hariç tutuluyor.
EXCL=(":(exclude)bin/_publishcheck.sh" ":(exclude)bin/_verifypublic.sh")
# Her eklenen satır "nereden: satır" olarak tek dosyada toplanıyor. Silinen satırlar
# alınmıyor — yayındaki bir adı kaldıran commit engellenmemeli.
added() { awk -v w="$1" '/^diff --git /{h=1; f=$NF; sub(/^b\//,"",f)} /^@@/{h=0; next}
                         !h && /^\+/{print w " " f ": " substr($0,2)}'; }
git diff --cached -U0 -- . "${EXCL[@]}" | added "sahne" > "$OUT/lines"
while read -r c; do
  h=$(git rev-parse --short "$c")
  git log -1 --format=%B "$c" | sed "s/^/$h (commit mesajı): /" >> "$OUT/lines"
  git diff-tree -r -m --root --no-commit-id -p -U0 "$c" -- . "${EXCL[@]}" \
    | added "$h" >> "$OUT/lines"
done < "$OUT/revs"
for p in $PATTERNS; do
  # -i: yayın SONRASI denetim (_verifypublic) harf büyüklüğüne bakmıyor; burada bakmak
  # "önce geçti, yayınlandıktan sonra yakalandı" demek olurdu.
  hits=$(grep -aiE -- ": .*$p" "$OUT/lines" | cut -c1-200 | head -3)
  if [ -n "$hits" ]; then
    echo "  ✗ '$p' bulundu:"; echo "$hits" | sed 's/^/      /'; FAIL=1
  fi
done
[ "$FAIL" = "0" ] && echo "  ✓ hassas kelime yok"

echo
echo "=== yazar adı nerede geçiyor (bilerek olmalı) ==="
git diff --cached --name-only | while read -r f; do
  [ -f "$f" ] || continue
  if grep -qi 'oncel' "$f" 2>/dev/null; then echo "  · $f"; fi
done

echo
echo "=== büyük dosyalar (>1 MB sahnelenmemeli) ==="
git diff --cached --name-only | while read -r f; do
  [ -f "$f" ] || continue
  sz=$(stat -f%z "$f" 2>/dev/null || echo 0)
  [ "$sz" -gt 1000000 ] && echo "  ✗ $f ($((sz/1000000)) MB)"
done
echo "  (üstte satır yoksa temiz)"

echo
if [ "$FAIL" = "0" ]; then echo "SONUÇ: yayına uygun"; else echo "SONUÇ: DÜZELTİLMELİ"; fi
exit "$FAIL"
