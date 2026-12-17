"""`bin/_publishcheck.sh` GÖNDERİLECEK commit'lere de bakmalı, yalnızca sahneye değil.

YAŞANAN AÇIK. 1.2.0 yayınlanırken denetim "sahnelenen dosya: 0 · hassas kelime yok ·
yayına uygun" dedi: değişiklik çoktan commit edilmişti, yani hiçbir şeye bakmamıştı.
Yayın akışında denetim HER ZAMAN commit'ten sonra çalışıyor (`_release.sh` temiz ağaç
şart koşuyor), yani tam gereken anda kördü. Herkese açık depoya giden bir sır
geri alınamaz.

Gerçek betik, geçici bir git deposunda çalıştırılıyor. Aranan örnek anahtar burada
parçalı yazılıyor ki denetim bu dosyanın kendisini yakalamasın.
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "hf" + "_" + "Ab1" * 6
ENV = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
       "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
    ENV.pop(k, None)
ok = True


def check(label: str, good: bool, out: str = "") -> None:
    global ok
    ok &= bool(good)
    print(f"  {'✓' if good else '✗'}  {label}")
    if not good and out:
        print("      " + "\n      ".join(out.strip().splitlines()[-12:]))


class Repo:
    """origin/main'i olan, betiğin kopyasını taşıyan küçük depo."""

    def __init__(self, remote: bool = True, first: str = "merhaba\n"):
        self.remote, self.first = remote, first

    def __enter__(self):
        self.d = Path(tempfile.mkdtemp())
        (self.d / "bin").mkdir()
        shutil.copy(ROOT / "bin" / "_publishcheck.sh", self.d / "bin" / "_publishcheck.sh")
        shutil.copy(ROOT / ".gitignore", self.d / ".gitignore")
        (self.d / ".publishcheck-patterns").write_text("# yerel\nGizliMusteri\n", encoding="utf-8")
        self.git("init", "-q", "-b", "main")
        self.put("a.txt", self.first)
        self.commit("ilk")
        if self.remote:
            self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        return self

    def __exit__(self, *a):
        shutil.rmtree(self.d, ignore_errors=True)

    def git(self, *a):
        subprocess.run(["git", *a], cwd=self.d, env=ENV, check=True, capture_output=True)

    def put(self, name, text):
        (self.d / name).write_text(text, encoding="utf-8")

    def commit(self, msg, *force):
        self.git("add", "-A")
        for f in force:
            self.git("add", "-f", f)
        self.git("commit", "-q", "--allow-empty", "-m", msg)

    def run(self):
        r = subprocess.run(["bash", "bin/_publishcheck.sh"], cwd=self.d, env=ENV,
                           capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout + r.stderr


def caught(label, repo, want):
    code, out = repo.run()
    check(label, code != 0 and want in out and "DÜZELTİLMELİ" in out, out)


print("yakalanması gerekenler — commit edilmiş, henüz gönderilmemiş:")
with Repo() as r:
    r.put("a.txt", f"merhaba\nanahtar = {TOKEN}\n"); r.commit("x")
    caught("anahtar kalıbı", r, "a.txt")
with Repo() as r:
    r.put("a.txt", "merhaba\nGizliMusteri ile toplantı\n"); r.commit("x")
    caught("yerel desen (müşteri adı)", r, "GizliMusteri")
with Repo() as r:
    r.put("a.txt", "merhaba\ngizlimusteri ile toplantı\n"); r.commit("x")
    caught("yerel desen, farklı harf büyüklüğüyle", r, "GizliMusteri")
with Repo() as r:
    r.put("glossary.md", "gizli\n"); r.commit("x", "glossary.md")
    caught("yasak dosya", r, "glossary.md")
with Repo() as r:
    r.put("glossary.md", "gizli\n"); r.commit("x", "glossary.md")
    r.git("rm", "-q", "glossary.md"); r.commit("geri al")
    caught("yasak dosya sonraki commit'te silinmiş (geçmişte yine gider)", r, "glossary.md")
with Repo() as r:
    r.put("a.txt", f"{TOKEN}\n"); r.commit("x")
    r.put("a.txt", "merhaba\n"); r.commit("geri al")
    caught("anahtar sonraki commit'te silinmiş (geçmişte yine gider)", r, "a.txt")
with Repo() as r:
    r.commit("GizliMusteri toplantısındaki hata")
    caught("müşteri adı yalnızca commit mesajında", r, "GizliMusteri")
with Repo(remote=False, first=f"{TOKEN}\n") as r:
    caught("origin/main yoksa bütün geçmişe bakılıyor", r, "a.txt")

print("\nsahne denetimi bozulmadı:")
with Repo() as r:
    r.put("a.txt", f"{TOKEN}\n"); r.git("add", "a.txt")
    caught("sahnelenen anahtar hâlâ yakalanıyor", r, "hf_")
with Repo() as r:
    r.put("glossary.md", "gizli\n"); r.git("add", "-f", "glossary.md")
    caught("sahnelenen yasak dosya hâlâ yakalanıyor", r, "glossary.md")

print("\nyanlış alarm vermemesi gerekenler:")
with Repo() as r:
    r.put("b.txt", "zararsız\n"); r.commit("zararsız değişiklik")
    code, out = r.run()
    check("temiz commit geçiyor", code == 0 and "yayına uygun" in out, out)
    check("kaç commit'e baktığını söylüyor", "gönderilecek commit: 1" in out, out)
with Repo(first="GizliMusteri\nmerhaba\n") as r:
    r.put("a.txt", "merhaba\n"); r.commit("adı kaldır")
    code, out = r.run()
    check("yayındaki bir adı SİLEN commit engellenmiyor", code == 0, out)
with Repo() as r:
    code, out = r.run()
    check("gönderilecek commit yokken geçiyor", code == 0, out)

print("\nSONUÇ: " + ("hepsi geçti" if ok else "BAŞARISIZ"))
sys.exit(0 if ok else 1)
