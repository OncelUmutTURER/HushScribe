"""Kayıt katmanı.

Mikrofon ve sistem sesi (BlackHole loopback) AYRI ffmpeg süreçleriyle kaydedilir.
Ayrı süreç olmasının sebebi: toplantı ortasında kulaklık bağlanırsa mikrofon kanalını
yeni cihaza taşımak gerekiyor, bunu loopback kaydını kesmeden yapabilmeliyiz. Mikrofon
kanalı bu yüzden parçalar halinde yazılır (mic.part01.wav, part02...) ve durdururken
mutlak zaman damgalarına göre sessizlikle doldurularak tek mic.wav'a birleştirilir.

Hizalama: her iki süreç de -use_wallclock_as_timestamps kullanır ve ffmpeg her girdi
için mutlak epoch başlangıcını loguna yazar ("start: 1787233202.706233"). Parçaların
kaymasını tahmin etmek yerine bu değerden okuyoruz.

Kayıt boyunca bir "guard" süreci sistem çıkışını doğru Multi-Output cihazında tutar.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import re
import signal
import subprocess
import sys
import time
import traceback
from pathlib import Path

import audiodev
import events as E
import restoreout
from common import (FFMPEG, die, find_device, list_audio_devices, load_config,
                    meetings_dir, probe_channels, read_state, work_path, write_state)
import notify as NT
from notify import notify

FFPROBE = "/opt/homebrew/bin/ffprobe"
ROOT = Path(__file__).resolve().parent.parent
ROOT_TONE = ROOT / "assets" / "loopback-test-tone.wav"
# Otomatik kaydın geçici olarak duraklatıldığı an. İki yerden konur:
#   · kullanıcı  — "bu sohbet kaydedilmesin" (menü: Otomatik Kaydı Duraklat)
#   · guard      — kaydı kendi durdurduktan sonra hemen yeniden başlamasın
# Süre dolunca KENDİLİĞİNDEN açılır. Kalıcı anahtarı (`.autostart-enabled`)
# kapatmanın sorunu tam olarak buydu: kullanıcı geri açmayı unutuyor.
SNOOZE = ROOT / ".autostart-snooze"


# ==========================================================================
# yardımcılar
# ==========================================================================

def _alive(pid: int | None) -> bool:
    """Süreç gerçekten yaşıyor mu.

    ZOMBİ CANLI DEĞİLDİR. `os.kill(pid, 0)` ölmüş ama ebeveyni tarafından henüz
    toplanmamış (zombi) bir süreç için de başarılı döner. Guard rotasyonda kendi
    başlattığı mikrofon ffmpeg'ini durdururken tam bu oluyordu: ffmpeg SIGINT'le
    hemen ölüyor, guard onu `wait` etmediği için zombi kalıyor, `_stop_pid` onu
    canlı sanıp bütün zaman aşımlarını bekliyordu (15 + 5 + 3 sn). Ölçüldü
    (2026-12-02…16, 29 toplantı): ilk rotasyon — ffmpeg'i guard değil `meet start`
    başlatmış, launchd topluyor — 29'unda da 0,4 sn boşluk; sonraki 356 rotasyon
    23,3–24,2 sn. İki haftada mikrofonun 2 sa 19 dk'sı hiç kaydedilmedi ve her
    rotasyonda guard.log "SIGKILL'den sonra da hayatta" diye yalan yazdı.

    Bizim çocuğumuzsa önce topla (WNOHANG — beklemez). Çocuğumuz değilse
    `ChildProcessError` gelir ve eski yola düşülür; başka bir sürecin pid'i
    asla "öldü" sayılmaz.
    """
    if not pid:
        return False
    try:
        done, _status = os.waitpid(pid, os.WNOHANG)
        if done == pid:
            return False          # zombiydi, şimdi toplandı
    except ChildProcessError:
        pass                      # bizim çocuğumuz değil — kill(0) karar versin
    except OSError:
        pass
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError):
        return False


def _stop_pid(pid: int | None, sig=signal.SIGINT, wait: float = 15.0) -> bool:
    """Süreci durdurur; ÖLDÜĞÜNÜ garanti eder. Öldüyse True.

    SIGKILL şart. Eskiden SIGINT→SIGTERM'den sonra pes ediliyordu; Bluetooth
    mikrofonundan okurken takılan ffmpeg ikisini de yutuyor ve süreç hayatta
    kalıyordu. Sonuç: 9 güne kadar yaşayan, mikrofonu açık tutan hayalet ffmpeg
    süreçleri (bir ölçümde aynı anda 10 tane). Hepsi aynı CoreAudio girişi için
    yarıştığı için yeni açılan akış sıfır örnek alıyor — guard'ın her toplantıda
    "dijital sessizlik" görüp rotasyon kotasını tüketmesinin gerçek sebebi buydu.
    """
    if not _alive(pid):
        return True
    os.kill(pid, sig)
    t0 = time.time()
    while _alive(pid) and time.time() - t0 < wait:
        time.sleep(0.2)
    if _alive(pid):
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            return True
        t1 = time.time()
        while _alive(pid) and time.time() - t1 < 5.0:
            time.sleep(0.2)
    if _alive(pid):
        print(f"[stop] pid {pid} SIGINT/SIGTERM'e yanıt vermedi, SIGKILL", flush=True)
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            return True
        t2 = time.time()
        while _alive(pid) and time.time() - t2 < 3.0:
            time.sleep(0.2)
    if _alive(pid):
        print(f"[stop] ⚠ pid {pid} SIGKILL'den sonra da hayatta", flush=True)
        return False
    return True


def _reap_session_ffmpeg(session: Path, keep: set[int] | None = None) -> int:
    """Bu toplantıya yazan BÜTÜN ffmpeg süreçlerini toplar.

    Durum dosyası yalnızca güncel mic/sys pid'lerini bilir. Rotasyonda geride
    kalan ya da guard çökünce sahipsiz kalan ffmpeg'ler hiçbir yerde kayıtlı
    değil, dolayısıyla hiç öldürülmüyordu. Toplantı klasörünün yolunu komut
    satırında taşıyan her ffmpeg bu toplantıya aittir.
    """
    keep = keep or set()
    r = subprocess.run(["pgrep", "-f", f"ffmpeg.*{session}"],
                       capture_output=True, text=True)
    reaped = 0
    for line in r.stdout.split():
        try:
            pid = int(line)
        except ValueError:
            continue
        if pid in keep or pid == os.getpid() or not _alive(pid):
            continue
        print(f"[stop] sahipsiz ffmpeg toplanıyor: pid {pid}", flush=True)
        if _stop_pid(pid, wait=3.0):
            reaped += 1
    return reaped


def orphan_ffmpeg(meetings_dir: Path, active: Path | None = None) -> list[dict]:
    """Aktif kayda ait olmayan, hâlâ yaşayan ffmpeg süreçlerini listeler.

    `meet check` ve `meet audit` bunu kullanır. Boş liste dönmeli.
    """
    r = subprocess.run(["ps", "-Ao", "pid=,etime=,args="], capture_output=True, text=True)
    out = []
    for line in r.stdout.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 3 or "ffmpeg" not in parts[2]:
            continue
        args = parts[2]
        if str(meetings_dir) not in args:
            continue
        if active is not None and str(active) in args:
            continue
        tgt = next((w for w in args.split() if str(meetings_dir) in w), "?")
        out.append({"pid": int(parts[0]), "etime": parts[1], "target": tgt})
    return out


def _slug(s: str) -> str:
    keep = "".join(c if c.isalnum() or c in "-_ " else "" for c in s)
    return "-".join(keep.split())[:60]


def _ffprobe(path: Path, entries: str) -> str:
    r = subprocess.run([FFPROBE, "-v", "error", "-show_entries", entries,
                        "-of", "default=nw=1:nk=1", str(path)], capture_output=True, text=True)
    return r.stdout.strip()


def _dur(path: Path) -> float:
    try:
        return float(_ffprobe(path, "format=duration"))
    except ValueError:
        return 0.0


def _channels(path: Path) -> int:
    try:
        return int(_ffprobe(path, "stream=channels").splitlines()[0])
    except (ValueError, IndexError):
        return 0


def _mean_db(path: Path) -> float:
    r = subprocess.run([FFMPEG, "-hide_banner", "-i", str(path), "-af", "volumedetect",
                        "-f", "null", "-"], capture_output=True, text=True)
    m = re.search(r"mean_volume:\s*(-?[\d.]+) dB", r.stderr)
    return float(m.group(1)) if m else 0.0


_START_RE = re.compile(r"start:\s*(\d{9,}\.\d+)")


def _stream_epoch(log: Path) -> float | None:
    """ffmpeg logundan girdinin mutlak başlangıç epoch'unu okur."""
    if not log.exists():
        return None
    m = _START_RE.search(log.read_text(errors="replace")[:4000])
    return float(m.group(1)) if m else None


# ==========================================================================
# cihaz seçimi
# ==========================================================================

def _pick_mic(cfg: dict) -> tuple[str, int]:
    """Öncelik listesinden bağlı olan ilk mikrofonu seçer."""
    a = cfg["audio"]
    prio = a.get("mic_priority") or [a.get("mic_device")]
    names = {n.lower(): (i, n) for i, n in list_audio_devices()}
    for want in prio:
        if not want:
            continue
        for lname, (idx, real) in names.items():
            if want.lower() == lname or want.lower() in lname:
                return real, idx
    listing = "\n".join(f"  [{i}] {n}" for i, n in list_audio_devices())
    die(f"Öncelik listesindeki mikrofonların hiçbiri bağlı değil: {prio}\n"
        f"Mevcut giriş cihazları:\n{listing}")
    raise AssertionError


def _mic_candidates(cfg: dict) -> list[tuple[str, int]]:
    """Öncelik listesindeki BAĞLI mikrofonların hepsi, sırayla.

    `_pick_mic` yalnızca birincisini veriyor. Bir cihaz bozuk veri gönderdiğinde
    (bkz. `measure_stream_rate`) ikincisine geçebilmek için tam liste gerekiyor.
    """
    a = cfg["audio"]
    prio = a.get("mic_priority") or [a.get("mic_device")]
    devs = list_audio_devices()
    out: list[tuple[str, int]] = []
    for want in prio:
        if not want:
            continue
        for idx, real in devs:
            if (want.lower() == real.lower() or want.lower() in real.lower()) \
                    and (real, idx) not in out:
                out.append((real, idx))
                break
    return out


def _mic_rank(cfg: dict, name: str) -> int:
    prio = cfg["audio"].get("mic_priority") or [cfg["audio"].get("mic_device")]
    for i, p in enumerate(prio):
        if p and (p.lower() == name.lower() or p.lower() in name.lower()):
            return i
    return 99


# ==========================================================================
# ffmpeg başlatıcılar
# ==========================================================================

def _spawn(cmd: list[str], log_path: Path) -> subprocess.Popen:
    log = open(log_path, "wb")
    return subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                            start_new_session=True)


def _capture_cmd(cfg: dict, idx: int, out: Path) -> list[str]:
    """avfoundation yakalama komutu.

    `aresample=async=...` KULLANMA. Ölçüldü (2026-09-15): async telafisi kesintisiz
    bir test tonuna dakikada 10-76 kez, her biri ~102 ms SESSİZLİK enjekte ediyor.
    Sebep `min_hard_comp` varsayılanı: 0.1 saniye. `-use_wallclock_as_timestamps`
    her pakete ffmpeg'in onu ALDIĞI andaki duvar saatini yazıyor; avfoundation sesi
    öbekler halinde verdiği için "zaman damgası 100 ms ilerledi ama o kadar örnek
    gelmedi" durumu sürekli oluşuyor ve ffmpeg farkı sessizlikle kapatıyor.

    Gerçek toplantılarda aynı imza: sys.wav'da 621 adet 103±2.6 ms boşluk, konuşma
    ortasında, dakikada 6-13. mic.wav'da yalnızca 5 tane (mikrofon kanalı daha az
    öbekleniyor). Kullanıcı canlı dinlerken hiçbir kesinti duymadı — ses yolunda
    sorun yoktu, kayba giden tek yer bu filtreydi.

    Kontrollü test (kesintisiz 440 Hz ton, aynı cihaz, sırayla):
        wallclock + aresample=async=1000 : 38 kesilme / 30 sn
        aresample=async=1000 (wallclock yok): 31 kesilme
        wallclock + min_hard_comp=1.0    :  2 kesilme ama her biri 1024 ms
        wallclock, aresample YOK         :  0 kesilme   <-- seçilen
        ham                              :  0 kesilme

    `-use_wallclock_as_timestamps` KALIYOR: kanal hizalaması ffmpeg'in loguna
    yazdığı mutlak epoch'tan (`start: 1789478225.131475`) okunuyor, filtreden değil.
    """
    a = cfg["audio"]
    wsr = str(a["work_sample_rate"])
    cmd = [FFMPEG, "-hide_banner", "-y",
           "-use_wallclock_as_timestamps", "1", "-f", "avfoundation", "-i", f":{idx}"]
    if a.get("async_compensation", False):
        # Eski davranış. Sadece hizalama bozulursa ve sebebi kanıtlanırsa aç.
        cmd += ["-af", f"aresample=async=1000:first_pts=0:osr={wsr}"]
    else:
        cmd += ["-ar", wsr]
    return cmd + ["-ac", "1", "-c:a", "pcm_s16le", str(out)]


def _mic_cmd(cfg: dict, idx: int, out: Path) -> list[str]:
    return _capture_cmd(cfg, idx, out)


def _sys_cmd(cfg: dict, idx: int, out: Path) -> list[str]:
    return _capture_cmd(cfg, idx, out)


def expected_bytes_per_s(cfg: dict) -> int:
    """Kayıt biçiminin saniyede kaç bayt yazması gerektiği (mono, 16 bit)."""
    return int(cfg["audio"]["work_sample_rate"]) * 2


def rate_verdict(measured: float, expected: float, tol: float = 0.15) -> str:
    """'tamam' · 'hizli' · 'yavas'. Oran toleransın dışındaysa akış bozuktur."""
    if expected <= 0 or measured <= 0:
        return "yavas"
    r = measured / expected
    if r > 1 + tol:
        return "hizli"
    if r < 1 - tol:
        return "yavas"
    return "tamam"


_PROG_RE = re.compile(r"size=\s*(\d+)KiB\s+time=(\d+):(\d\d):(\d\d\.\d+)")


def _progress_points(log: Path) -> list[tuple[float, float]]:
    """ffmpeg ilerleme satırlarından (yazılan bayt, geçen duvar saniyesi).

    DOSYA BOYUTUNA BAKMAK İŞE YARAMIYOR — ölçüldü: ffmpeg wav çıktısını
    tamponluyor, `stat` altı saniye boyunca 0 gösterdi. Oysa ffmpeg kendi
    ilerleme satırında hem yazdığı baytı hem geçen süreyi zaten yazıyor
    (`-use_wallclock_as_timestamps` sayesinde `time=` gerçek geçen süre).
    Bozuk kaydın imzası da tam burada görünüyordu: `bitrate= 512.0kbits/s`.
    Satırlar `\\r` ile aynı satıra yazıldığı için ayırmak gerekiyor.
    """
    try:
        txt = log.read_bytes().decode("utf-8", "replace").replace("\r", "\n")
    except OSError:
        return []
    return [(int(m.group(1)) * 1024,
             int(m.group(2)) * 3600 + int(m.group(3)) * 60 + float(m.group(4)))
            for m in _PROG_RE.finditer(txt)]


def measure_stream_rate(log: Path, min_span: float = 2.0,
                        timeout: float = 15.0) -> float:
    """Akışın saniyede kaç bayt ürettiğini ffmpeg'in KENDİ sayacından ölçer.

    NEDEN VAR (2026-12-11-1830-auto): mikrofon ffmpeg'i 40 dakika boyunca
    saniyede **512 kbit** yazdı, oysa 16 kHz mono 16 bit için beklenen 256 kbit.
    ffmpeg girdiyi "16000 Hz, mono" diye bildirdi ama cihazdan örnek başına iki
    kat bayt geldi ve bunları olduğu gibi dosyaya kopyaladı. Sonuç: dosya
    4800 sn göründü (gerçek süre 2404 sn) ve içerik konuşma DEĞİL, lag1
    korelasyonu ~0 olan beyaz gürültüydü (aynı toplantının sağlam sys.wav'ında
    bu değer 0.98). VAD 40 dakikada tek konuşma penceresi bulamadı; mikrofon
    kanalı tamamen kayboldu ve KURTARILAMADI — s16 mono, s16 stereo, s32 ve
    f32, dört yorum da denendi, hiçbiri konuşma vermedi.

    Kök sebep bilinmiyor (ffmpeg logu cihazın adını bile yazmıyor), ama İMZASI
    ilk ilerleme satırında, kaydın ilk saniyesinde duruyordu. Ölçülmesi bedava
    olan bu sayıya bakılmadığı için bir toplantının mikrofon kanalı kayboldu.
    """
    t0 = time.time()
    while time.time() - t0 < timeout:
        pts = _progress_points(log)
        if len(pts) >= 2 and pts[-1][1] - pts[0][1] >= min_span:
            (b0, t_0), (b1, t_1) = pts[0], pts[-1]
            return (b1 - b0) / (t_1 - t_0)
        time.sleep(0.4)
    return 0.0


def _wait_for_data(proc: subprocess.Popen, target: Path, log: Path, label: str,
                   timeout: float = 45) -> None:
    warned = False
    t0 = time.time()
    while time.time() - t0 < timeout:
        if proc.poll() is not None:
            die(f"{label}: ffmpeg kapandı. Mikrofon izni reddedilmiş olabilir "
                f"(Sistem Ayarları > Gizlilik ve Güvenlik > Mikrofon) ya da cihaz meşgul.\n\n"
                + log.read_text(errors="replace")[-1200:])
        if target.exists() and target.stat().st_size > 16000:
            return
        if not warned and time.time() - t0 > 3:
            warned = True
            print(f"  ...{label} akışı bekleniyor. macOS mikrofon izni penceresi "
                  f"açıldıysa İZİN VER'e bas.")
        time.sleep(0.4)
    _stop_pid(proc.pid)
    die(f"{label}: {timeout:.0f} saniyedir hiç veri gelmedi, kayıt iptal edildi.")


# ==========================================================================
# start
# ==========================================================================

def _caller() -> str:
    """Bizi KİM çağırdı — üst sürecin komut satırı.

    2026-10-30'da "duraklattım ama kayıt yine başladı" olayında bu bilgi yoktu ve
    kaydı menü çubuğunun mu, izleyicinin mi, terminalin mi başlattığı LOGLARDAN
    ANLAŞILAMADI. Klasör adı yalnızca başlık veriyor (`-auto` varsa izleyici), o da
    elle başlatmaları ayırt etmeye yetmiyor.
    """
    try:
        ppid = os.getppid()
        r = subprocess.run(["ps", "-o", "args=", "-p", str(ppid)],
                           capture_output=True, text=True, timeout=3)
        return f"pid {ppid}: {r.stdout.strip()[:120] or '?'}"
    except Exception:  # noqa: BLE001
        return "bilinmiyor"


def _slog(session: Path, text: str) -> None:
    """start.log'a ekle. Kaydın NASIL kurulduğu buraya yazılır.

    2026-12-11'de mikrofon kanalı bozuk çıktı ve hangi cihazın hangi indeksle
    açıldığı HİÇBİR YERDE yazmıyordu: start.log iki satırdı, ffmpeg logu ise
    yalnızca `-i :5` yazıyor, cihaz adını yazmıyor. Cihaz indeksleri bir cihaz
    takılıp çıktıkça kaydığı için `:5`'in o akşam ne olduğu geri getirilemedi.
    """
    try:
        with open(session / "start.log", "a", encoding="utf-8") as f:
            f.write(text.rstrip() + "\n")
    except OSError:
        pass


def _open_mic_checked(cfg: dict, session: Path, out: Path, log: Path,
                      candidates: list[tuple[str, int]]) -> tuple[subprocess.Popen, str, int]:
    """Mikrofon akışını açar ve VERİ HIZINI DOĞRULAR; bozuksa başka cihaz dener.

    Her deneme start.log'a yazılır. Hiçbiri doğrulanamazsa son deneme kullanılır
    (bozuk bir mikrofon kanalı, hiç kayıt olmamasından iyidir) ama kullanıcıya
    bildirim gider — 2026-12-11'de bu bildirim olmadığı için sorun ancak ertesi
    gün, transkript boş çıkınca fark edildi.
    """
    exp = expected_bytes_per_s(cfg)
    attempts: list[tuple[str, int]] = []
    for name, idx in candidates or [_pick_mic(cfg)]:
        attempts += [(name, idx), (name, idx)]      # aynı cihaza iki şans
    attempts = attempts[:4]

    last: tuple[subprocess.Popen, str, int] | None = None
    for n, (name, idx) in enumerate(attempts, 1):
        proc = _spawn(_mic_cmd(cfg, idx, out), log)
        _wait_for_data(proc, out, log, "mikrofon kanalı")
        rate = measure_stream_rate(log)
        verdict = rate_verdict(rate, exp)
        line = (f"mikrofon denemesi {n}: [{idx}] {name} — "
                f"{rate/1000:.1f} kB/sn (beklenen {exp/1000:.1f}) → {verdict}")
        print("  " + line)
        _slog(session, line)
        E.log(session, "mikrofon.deneme", n=n, index=idx, device=name,
              rate_bps=round(rate), expected_bps=exp, verdict=verdict)
        if verdict == "tamam":
            return proc, name, idx
        last = (proc, name, idx)
        if n < len(attempts):
            _stop_pid(proc.pid, wait=3.0)
            with contextlib.suppress(OSError):
                out.unlink()
            time.sleep(1.0)

    proc, name, idx = last                    # type: ignore[misc]
    _slog(session, "⚠ hiçbir mikrofon denemesi doğru hızda veri vermedi — "
                   "kanal kullanılamaz olabilir")
    notify("⚠ Mikrofon kanalı şüpheli",
           "Cihaz beklenenden farklı hızda veri gönderiyor; bu kanal boş ya da "
           "gürültü çıkabilir. Kayıt sürüyor, karşı taraf kaydediliyor.",
           subtitle=f"{name} — ayrıntı: {session.name}/start.log",
           level="error", open_path=session)
    return proc, name, idx


def cmd_start(title: str | None = None, limit_min: float | None = None) -> None:
    cfg = load_config()

    # DURAKLATMA ELLE BAŞLATMAYI DA İLGİLENDİRİR. Eskiden `snooze` yalnızca
    # izleyiciyi durduruyordu; `meet start` (ve menüdeki "Kaydı Başlat") duraklatma
    # açıkken bile kaydı başlatıyordu. Sonuç: menü çubuğu hem "⏸ duraklatıldı"
    # hem "● KAYITTA" gösteriyor — kullanıcı haklı olarak "duraklattım ama yine
    # kayıt başladı" diyor.
    #
    # Çözüm çelişkiyi kaldırmak: ELLE başlatmak duraklatmayı iptal eder ve bunu
    # söyler (niyet açık: şimdi kaydetmek istiyorsun). Otomatik başlatma ise
    # duraklatma varken reddedilir — izleyici zaten kontrol ediyor, bu ikinci kat.
    if (snz := snooze_info()):
        if (title or "").strip().lower() == "auto":
            die(f"Otomatik kayıt duraklatılmış ({snz['left'] / 60:.0f} dk kaldı) "
                f"— başlatılmadı.")
        clear_snooze()
        print(f"  not: otomatik kayıt duraklatması kaldırıldı "
              f"({snz['left'] / 60:.0f} dk kalmıştı) — elle kayıt başlatıldı")
        notify("Duraklatma kaldırıldı", "Elle kayıt başlattığın için iptal edildi.",
               subtitle=f"{snz['left'] / 60:.0f} dakika kalmıştı", level="quiet")

    if (st := read_state()) is not None:
        if _alive(st.get("sys", {}).get("pid")) or _alive(st.get("mic", {}).get("pid")):
            die(f"Zaten kayıt sürüyor: {st['session_dir']}  (durdurmak için: meet stop)")
        write_state(None)

    a = cfg["audio"]
    mdir = meetings_dir(cfg)

    # Temiz mikrofonla başla. Geçmiş toplantılara yazan hayalet ffmpeg süreçleri
    # aynı CoreAudio girişini tuttuğu için yeni akış sıfır örnek alıyor.
    for o in orphan_ffmpeg(mdir):
        print(f"  önceki toplantıdan kalan ffmpeg temizleniyor: "
              f"pid {o['pid']} ({o['etime']}) → {Path(o['target']).parent.name}")
        _stop_pid(o["pid"], wait=3.0)

    stamp = dt.datetime.now().strftime("%Y-%m-%d-%H%M")
    session = mdir / (f"{stamp}-{_slug(title)}" if title else stamp)
    session.mkdir(parents=True, exist_ok=True)
    # KİM BAŞLATTI — iz bırak. Bu satır olmadığı için bir kaydın menüden mi
    # izleyiciden mi başladığı sonradan anlaşılamadı.
    try:
        (session / "start.log").write_text(
            f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} · başlık={title!r}\n"
            f"çağıran: {_caller()}\n", encoding="utf-8")
    except OSError:
        pass
    E.both(session, mdir, "kayit.basladi", title=title, caller=_caller(),
           limit_min=limit_min)
    E.log(session, "cihazlar", **E.snapshot(cfg, "kayit-oncesi"))

    # --- çıkış cihazını doğru Multi-Output'a al -----------------------------
    prev_out = None
    if a.get("manage_output", True) and audiodev.available():
        prev_out = audiodev.current_output()
        # Kayıt öncesi çıkışı OLDUĞU GİBİ saklıyoruz; bitişte dönülecek cihaza
        # `audiodev.idle_output` o anki bağlı cihazlara bakarak karar veriyor
        # (Multi-Output ya da sanal cihazsa dahili hoparlöre düşer).
        if prev_out and audiodev.is_ours(cfg, prev_out):
            print(f"  not: çıkış zaten '{prev_out}' (Multi-Output) — bitişte "
                  f"gerçek bir cihaza dönülecek")
        target, why = audiodev.pick_output_profile(cfg)
        if target and target != prev_out:
            if audiodev.set_output(target):
                print(f"  çıkış: {prev_out} -> {target}  ({why})")
                time.sleep(1.5)
            else:
                print(f"  ⚠ çıkış '{target}' olarak ayarlanamadı — loopback boş çıkabilir")
        elif target:
            print(f"  çıkış zaten doğru: {target}")
        else:
            print(f"  ⚠ ÇIKIŞ AYARLANAMADI: {why}\n"
                  f"     Sistem çıkışı BlackHole içeren bir Multi-Output cihazında değilse\n"
                  f"     karşı tarafın sesi HİÇ kaydedilmez.")

    # --- cihazlar -----------------------------------------------------------
    cands = _mic_candidates(cfg)
    if not cands:
        _pick_mic(cfg)                      # yoksa açıklayıcı hatayla ölür
    sys_idx = find_device(a["sys_device"])
    print(f"  sistem  : [{sys_idx}] {a['sys_device']}")
    _slog(session, "aday mikrofonlar: "
          + " > ".join(f"[{i}] {n}" for n, i in cands)
          + f"\nsistem kanalı: [{sys_idx}] {a['sys_device']}")

    # --- kayıt --------------------------------------------------------------
    sys_log = session / "sys.ffmpeg.log"
    p1_log = session / "mic.part01.log"
    sys_proc = _spawn(_sys_cmd(cfg, sys_idx, session / "sys.wav"), sys_log)
    _wait_for_data(sys_proc, session / "sys.wav", sys_log, "sistem kanalı")
    srate = measure_stream_rate(sys_log)
    _slog(session, f"sistem kanalı hızı: {srate/1000:.1f} kB/sn "
                   f"(beklenen {expected_bytes_per_s(cfg)/1000:.1f}) → "
                   f"{rate_verdict(srate, expected_bytes_per_s(cfg))}")
    E.log(session, "kanal.hiz", kanal="sys", index=sys_idx,
          device=a["sys_device"], rate_bps=round(srate),
          expected_bps=expected_bytes_per_s(cfg),
          verdict=rate_verdict(srate, expected_bytes_per_s(cfg)))

    mic_proc, mic_name, mic_idx = _open_mic_checked(
        cfg, session, session / "mic.part01.wav", p1_log, cands)
    rank = _mic_rank(cfg, mic_name)
    note = "" if rank == 0 else f"  (öncelikli cihaz bağlı değil, {rank+1}. tercih)"
    print(f"  mikrofon: [{mic_idx}] {mic_name}{note}")

    state = {
        "session_dir": str(session),
        "started_at": dt.datetime.now().isoformat(timespec="seconds"),
        "prev_output": prev_out,
        "sys": {"pid": sys_proc.pid, "log": sys_log.name, "device": a["sys_device"]},
        "mic": {"pid": mic_proc.pid, "log": p1_log.name, "device": mic_name,
                "part": 1, "rank": rank},
        "parts": [{"n": 1, "file": "mic.part01.wav", "log": p1_log.name, "device": mic_name}],
    }
    if limit_min:
        state["limit_min"] = float(limit_min)
        state["stop_at"] = time.time() + float(limit_min) * 60
    write_state(state)
    E.log(session, "kayit.akis.kuruldu", mic_device=mic_name, mic_index=mic_idx,
          mic_rank=rank, sys_device=a["sys_device"], sys_index=sys_idx,
          prev_output=prev_out)
    E.log(session, "cihazlar", **E.snapshot(cfg, "kayit-sirasinda"))
    print(f"\n● KAYIT BAŞLADI\n  {session}")
    if limit_min:
        print(f"  ⏱ süre sınırı: {limit_min:.0f} dakika "
              f"(değiştirmek için: meet limit <dk|off>)")
    # Arka arkaya toplantıda önceki kaydın transkripti hâlâ çalışıyor olabilir.
    # Menü çubuğu artık ikisini birden gösteriyor, ama kayda GİRERKEN de açıkça
    # söylemek gerekiyor: kullanıcı "kaydetmiyor" sanıp toplantıyı kaçırmasın.
    if _any_transcription_running():
        notify("● Kayıt başladı", "Önceki toplantının transkripti arka planda sürüyor.",
               subtitle="İkisi aynı anda çalışabilir — kayıt etkilenmez", level="info")
    _early_check(session)
    _loopback_selftest(cfg, session)

    # --- guard --------------------------------------------------------------
    if cfg.get("guard", {}).get("enabled", True):
        meet = Path(__file__).resolve().parent.parent / "bin" / "meet"
        glog = open(session / "guard.log", "wb")
        gproc = subprocess.Popen([str(meet), "guard"], stdin=subprocess.DEVNULL,
                                 stdout=glog, stderr=glog, start_new_session=True)
        # pid'i sakla ki stop guard'ı beklemek yerine doğrudan öldürebilsin
        state["guard_pid"] = gproc.pid
        write_state(state)
        print("  guard aktif: çıkış cihazı ve mikrofon değişimleri izleniyor")
    print("  Durdurmak için: meet stop")


def _early_check(session: Path) -> None:
    """İlk saniyelerde mikrofon dijital sessizlik mi veriyor.

    Bluetooth kulaklık mikrofonu HFP bağlantısı kötü kurulduğunda cihaz açılır, doğru
    örnekleme hızını bildirir, ama tam sıfır örnek gönderir. Bunu toplantı sonunda
    keşfetmek bir saatlik kaydı çöpe atmak demek.
    """
    time.sleep(3.0)
    mic = session / "mic.part01.wav"
    if not mic.exists() or mic.stat().st_size < 32000:
        return
    lvl = _mean_db(mic)
    # İz: bu sonuç eskiden yalnızca `meet start`ın stdout'una gidiyordu ve
    # otomatik kayıtta o çıktı hiçbir yere yazılmıyor — 2026-12-18'deki
    # "Mikrofon sessiz" uyarısının neden çıktığı loglardan okunamadı.
    E.log(session, "kayit.erken.kontrol", seviye_db=round(lvl, 1),
          sonuc="sessiz" if lvl < -80 else "kisik" if lvl < -60 else "canli")
    if lvl < -80:
        print(f"\n  ⚠⚠ MİKROFON DİJİTAL SESSİZLİK VERİYOR ({lvl:.0f} dBFS).\n"
              "     Bluetooth kulaklıkta HFP bağlantısı kötü kurulmuş. YAP:\n"
              "       1. Kaydı durdur\n"
              "       2. Kulaklığı çıkar/tak, 20 saniye bekle\n"
              "       3. Mikrofon Kontrolü ile doğrula, sonra yeniden başlat\n")
        notify("⚠ Mikrofon sessiz", "Kulaklığı çıkarıp tak, 20 sn bekle, tekrar başlat.",
               subtitle="Bluetooth HFP bağlantısı kurulamamış", level="error",
               key="mic-silent-early")
    elif lvl < -60:
        print(f"  ⚠ mikrofon çok kısık ({lvl:.0f} dBFS) — mic.wav boş çıkabilir")
        notify("⚠ Mikrofon çok kısık", f"{lvl:.0f} dBFS — sesin kaydedilmeyebilir",
               level="warn", key="mic-quiet-early")
    else:
        print(f"  ✓ mikrofon canlı ({lvl:.0f} dBFS)")


# ==========================================================================
# guard
# ==========================================================================

def cmd_guard() -> None:
    """Kayıt boyunca çıkış cihazını sabit tutar, daha iyi mikrofon bağlanırsa geçer."""
    cfg = load_config()
    g = cfg.get("guard", {})
    poll = float(g.get("poll_s", 4))
    rotate = bool(g.get("rotate_mic", True))
    print(f"[guard] başladı (poll {poll:.0f} sn, mikrofon rotasyonu {'açık' if rotate else 'kapalı'})",
          flush=True)

    while True:
        time.sleep(poll)
        st = read_state()
        if st is None:
            print("[guard] kayıt bitti, çıkılıyor", flush=True)
            return
        session = Path(st["session_dir"])
        stamp = time.strftime("%H:%M:%S")

        # 0) kaydın kendi kendine bitmesi gereken iki durum. İkisi de kaydı
        #    durdurup guard'ı sonlandırır, bu yüzden diğer kontrollerden önce.
        if _check_limit(cfg, st, stamp) or _check_mic_gone(cfg, st, stamp):
            return

        # 1) çıkış cihazı doğru Multi-Output'ta mı
        if cfg["audio"].get("manage_output", True) and audiodev.available():
            target, why = audiodev.pick_output_profile(cfg)
            cur = audiodev.current_output()
            if target and cur != target:
                ok = audiodev.set_output(target)
                print(f"[guard {stamp}] çıkış '{cur}' idi -> '{target}' "
                      f"({why}) {'✓' if ok else 'BAŞARISIZ'}", flush=True)
                E.log(session, "guard.cikis.duzeltildi", onceki=cur, yeni=target,
                      sebep=why, basarili=ok)
                if ok:
                    notify("Ses çıkışı düzeltildi", f"{cur} → {target}",
                           subtitle="Loopback kaydı korundu", level="quiet")
                else:
                    notify("⚠ Ses çıkışı düzeltilemedi",
                           f"'{target}' seçilemedi — karşı tarafın sesi kaydedilmiyor olabilir",
                           level="error")

        # 2) mikrofon dijital sessizliğe düştüyse akışı yeniden kur
        _recover_mic(cfg, st, session, stamp)

        # 2b) mikrofon akışı DOĞRU HIZDA mı (seviyeye bakarak anlaşılmıyor)
        _watch_mic_rate(cfg, st, session, stamp)

        # 2c) iki kanal birbirinden kopmuş mu (biri bitmiş, öteki sürüyor)
        _watch_channel_drift(cfg, st, session, stamp)

        # 2d) mikrofon uyarısı verilmişti ama sesin artık kaydediliyor mu
        _resolve_mic_warnings(cfg, st, session, stamp)

        # 3) loopback gerçekten ses alıyor mu
        _watch_silence(cfg, st, session, stamp)
        _resolve_far_side_warning(cfg, st, session, stamp)

        # 3b) sen ve karşı taraf birlikte mi susuyorsunuz (mikrofon arızası işareti)
        _watch_mic_both_silent(cfg, st, session, stamp)

        # 4) daha öncelikli bir mikrofon bağlandı mı
        if rotate:
            try:
                name, idx = _pick_mic(cfg)
            except SystemExit:
                continue
            if _mic_rank(cfg, name) < st["mic"].get("rank", 99):
                print(f"[guard {stamp}] daha öncelikli mikrofon bağlandı: {name} "
                      f"— mikrofon kanalı yeni parçaya taşınıyor", flush=True)
                _rotate_mic(cfg, st, session, name, idx)


# --------------------------------------------------------------------------
# guard'ın kaydı kendi kararıyla bitirdiği iki durum
# --------------------------------------------------------------------------
#
# NEDEN GEREKLİ (ölçüldü, 2026-10-21): otomatik izleyicinin durdurma sinyali
# ÇIKIŞ cihazının boşa düşmesi. 168 başlatmanın 140'ı böyle durmuş, ama 28'i hiç
# durmamış. Kanıt 2026-10-20-1619 kaydında:
#     17:46:31  mikrofon 2 dakikadır sessiz (HFP koptu)
#     18:13:26  guard: çıkış 'Meeting Output BT' -> 'Meeting Output SPK'
#               ^ bu satır tam olarak "kulaklık artık bağlı değil" demek
#     19:17:16  mic.wav'a son yazma
# Yani kulaklık 18:13'te kutuya girdi, kayıt 64 dakika daha sürdü. Sebep: kulaklık
# gidince izlenen cihaz Multi-Output SPK'ya kayıyor ve laptop hoparlöründen ses
# çıkan her şey (bildirim, tarayıcı, müzik) onu "kullanımda" tutuyor; 25 saniyelik
# boşluk hiç oluşmuyor. Kaydın son 5 dakikası dijital sessizlik DEĞİL (-25 dBFS),
# yani seviyeye bakarak anlamak da mümkün değildi.
#
# Eklenen sinyal eşiksiz ve ikili: kaydın mikrofonu olan CİHAZ ortadan kalktı mı.

_MIC_GONE: dict = {"watch": None, "seen": False, "since": None}


def mic_gone_decision(present: bool, seen: bool, since: float | None,
                      now: float, grace: float) -> tuple[bool, float | None, bool]:
    """(cihaz görüldü mü, ne zamandır yok, şimdi durdurulsun mu).

    `seen` koşulu kasıtlı: cihaz adını hiç eşleştiremediysek "yok" sonucu ad
    uyuşmazlığından da gelebilir ve kaydı sebepsiz keseriz. Kayıt sırasında cihazı
    bir kez görmeden asla durdurmayız.
    """
    if present:
        return True, None, False
    if not seen:
        return seen, None, False
    since = now if since is None else since
    return seen, since, (now - since) >= grace


def _check_mic_gone(cfg: dict, st: dict, stamp: str) -> bool:
    g = cfg.get("guard", {})
    if not g.get("stop_on_mic_gone", True):
        return False
    cur = (st.get("mic") or {}).get("device")
    if not cur:
        return False
    # Hangi cihazı izliyoruz: kaydın kullandığı EN ÖNCELİKLİ cihaz. Kulaklık
    # koptuktan sonra `_recover_mic` akışı MacBook mikrofonuna taşıyor; durumdaki
    # güncel adı izlersek kopan cihazı gözden kaçırırız.
    watch = _MIC_GONE["watch"]
    if watch is None or _mic_rank(cfg, cur) < _mic_rank(cfg, watch):
        _MIC_GONE.update(watch=cur, seen=False, since=None)
        watch = cur
    try:
        present = audiodev.input_present(watch)
        if present is None:
            return False      # cihaz listesi okunamadı — karar verme, bekle
    except Exception:  # noqa: BLE001  — cihaz listelenemiyorsa kaydı KESME
        return False
    seen, since, stop = mic_gone_decision(
        present, _MIC_GONE["seen"], _MIC_GONE["since"], time.time(),
        float(g.get("mic_gone_s", 90)))
    _MIC_GONE.update(seen=seen, since=since)
    if not stop:
        if since and _MIC_GONE.get("logged") != since:
            _MIC_GONE["logged"] = since
            print(f"[guard {stamp}] '{watch}' bağlantısı koptu — "
                  f"{float(g.get('mic_gone_s', 90)):.0f} sn içinde geri gelmezse "
                  f"kayıt durdurulacak", flush=True)
        return False
    return _guard_stop(cfg, st, stamp,
                       log=f"'{watch}' {float(g.get('mic_gone_s', 90)):.0f} sn önce "
                           f"koptu — toplantı bitti sayılıyor",
                       title="Kayıt durduruldu",
                       body=f"{watch} bağlantısı kesildi, toplantı bitti sayıldı.",
                       subtitle="Transkript arka planda çıkarılıyor")


def limit_expired(st: dict, now: float) -> bool:
    at = st.get("stop_at")
    return bool(at) and now >= float(at)


def _check_limit(cfg: dict, st: dict, stamp: str) -> bool:
    if not limit_expired(st, time.time()):
        return False
    mins = float(st.get("limit_min") or 0)
    return _guard_stop(cfg, st, stamp,
                       log=f"süre sınırı doldu ({mins:.0f} dk)",
                       title="Kayıt süresi doldu",
                       body=f"{mins:.0f} dakikalık sınıra ulaşıldı, kayıt durduruldu.",
                       subtitle="Transkript arka planda çıkarılıyor")


def _guard_stop(cfg: dict, st: dict, stamp: str, log: str, title: str,
                body: str, subtitle: str) -> bool:
    """Kaydı guard içinden durdurur.

    `meet stop` guard'ın kendisini öldürüyor; bu yüzden ayrı oturumda başlatıp
    hemen dönüyoruz (çağıran `return` ediyor). Durumu BİZ yazmıyoruz — guard'ın
    write_state() ile durdurulmuş kaydı diriltmesi bu projede bir kez yaşandı.
    """
    if read_state() is None:          # bu arada elle durdurulmuş olabilir
        return True
    print(f"[guard {stamp}] {log} — kayıt durduruluyor", flush=True)
    E.log(st.get("session_dir"), "guard.durdurdu", gerekce=log, baslik=title)
    set_snooze(float(cfg.get("guard", {}).get("stop_cooldown_s", 300)), "guard")
    meet = ROOT / "bin" / "meet"
    subprocess.Popen([str(meet), "stop", "guard"], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
    notify(title, body, subtitle=subtitle, level="info")
    return True


# --------------------------------------------------------------------------
# otomatik kaydı geçici duraklatma (snooze)
# --------------------------------------------------------------------------
#
# NEDEN BÖYLE: kullanıcı bazı konuşmaların kaydedilmesini istemiyor. "Kaydı
# durdur" yetmiyor çünkü mikrofon hâlâ aktifken izleyici 15 saniye sonra yeniden
# başlatıyor. Kalıcı anahtarı kapatmak da çözüm değil: "tekrar açmayı unuturum
# diye korkuyorum". Bu yüzden duraklatma SÜRELİ ve kendiliğinden geri açılıyor.

def set_snooze(seconds: float, reason: str = "kullanıcı") -> None:
    SNOOZE.write_text(json.dumps({"until": time.time() + float(seconds),
                                  "reason": reason}))


def snooze_info(now: float | None = None) -> dict | None:
    """Duraklatma sürüyorsa {'left': sn, 'reason': ...}; değilse None."""
    now = time.time() if now is None else now
    try:
        d = json.loads(SNOOZE.read_text())
        left = float(d["until"]) - now
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
        return None
    if left <= 0:
        return None
    return {"left": left, "reason": d.get("reason", "?")}


def snooze_left(now: float | None = None) -> float:
    """Otomatik kaydın yeniden başlaması için kalan süre (sn). 0 = serbest."""
    info = snooze_info(now)
    return info["left"] if info else 0.0


def clear_snooze() -> None:
    SNOOZE.unlink(missing_ok=True)


def cmd_snooze(arg: str | None) -> None:
    """Otomatik kaydı N dakika duraklatır; sürmekte olan kaydı da durdurur."""
    if arg is None:
        info = snooze_info()
        if info:
            print(f"Otomatik kayıt duraklatıldı — {info['left'] / 60:.0f} dakika "
                  f"kaldı ({info['reason']})")
        else:
            print("Otomatik kayıt aktif (duraklatma yok).")
        return

    if arg.strip().lower() in ("off", "kapat", "0", "devam", "iptal"):
        clear_snooze()
        print("Duraklatma kaldırıldı — otomatik kayıt yeniden aktif.")
        return

    mins = float(arg)
    # SIRA KRİTİK: önce duraklatmayı YAZ, sonra kaydı durdur.
    #
    # Tersi bir yarış açıyordu ve 2026-10-30'da kullanıcı bunu yaşadı: `cmd_stop`
    # daha ilk saniyelerinde durum dosyasını siliyor, ama mikrofon parçalarının
    # birleştirilmesi saniyeler (uzun toplantıda onlarca saniye) sürüyor. O
    # pencerede ortada ne kayıt durumu ne de duraklatma dosyası var — izleyici
    # "kayıt yok, mikrofon aktif" görüp yeni kayıt başlatabiliyor. Duraklatma
    # dosyası önce yazılırsa böyle bir an hiç oluşmuyor.
    set_snooze(mins * 60, "kullanıcı")
    stopped = False
    if read_state() is not None:
        try:
            cmd_stop("snooze")
            stopped = True
        except SystemExit:
            pass
    print(f"\nOtomatik kayıt {mins:.0f} dakika duraklatıldı"
          + (" (süren kayıt durduruldu)" if stopped else "")
          + f".\nKendiliğinden yeniden açılacak — elle açmak için: meet snooze off")
    notify(f"Otomatik kayıt {mins:.0f} dk duraklatıldı",
           "Süre dolunca kendiliğinden yeniden açılacak."
           + (" Süren kayıt durduruldu." if stopped else ""),
           subtitle="Kaydı unutma riski yok", level="info")


def cmd_limit(arg: str | None) -> None:
    """Süren kayda süre sınırı koyar/kaldırır (nadiren gerekir).

    Bu, 'bu konuşma kaydedilmesin' için DEĞİL — onun için `meet snooze`.
    Burası uzun bir kaydın kendiliğinden bitmesini istediğin durum.
    """
    st = read_state()
    if arg is None:
        if st and st.get("stop_at"):
            left = float(st["stop_at"]) - time.time()
            print(f"Sınır: {float(st.get('limit_min') or 0):.0f} dk · "
                  f"kalan {max(0, left) / 60:.0f} dk")
        elif st:
            print("Süren kayıtta sınır yok.")
        else:
            print("Kayıt yok. (Kaydın hiç başlamamasını istiyorsan: meet snooze <dk>)")
        return

    off = arg.strip().lower() in ("off", "kapat", "0", "yok", "sınırsız", "sinirsiz")
    mins = 0.0 if off else float(arg)
    if not st:
        die("Aktif kayıt yok. Kaydın hiç başlamamasını istiyorsan: meet snooze <dk>")

    # Yazmadan hemen önce bir kez daha bak: aradaki pencerede stop gelmiş olabilir
    # ve write_state() durdurulmuş kaydı diriltir.
    st = read_state()
    if st is None:
        die("Kayıt bu sırada durdu, sınır yazılmadı.")
    if off:
        st.pop("stop_at", None)
        st.pop("limit_min", None)
        write_state(st)
        print("Süre sınırı kaldırıldı — kayıt normal şekilde devam ediyor.")
        return
    started = dt.datetime.fromisoformat(st["started_at"]).timestamp()
    st["limit_min"] = mins
    st["stop_at"] = started + mins * 60
    write_state(st)
    left = (st["stop_at"] - time.time()) / 60
    if left <= 0:
        print(f"⚠ {mins:.0f} dakika zaten doldu — guard kaydı birkaç saniye içinde "
              f"durduracak.")
    else:
        print(f"Süre sınırı {mins:.0f} dk (kaydın başlangıcından) — kalan "
              f"{left:.0f} dk.")


def _loopback_selftest(cfg: dict, session: Path) -> None:
    """Loopback zincirini kayıt başında sınar.

    Neden gerekli: BlackHole sanal bir cihaz, hiçbir şey çalmazken TAM olarak
    -180 dBFS veriyor — yani "kimse konuşmuyor" ile "ses hiç BlackHole'a gelmiyor"
    seviyeden ayırt edilemiyor. Sessizliği izleyerek sorunu bulmak yanlış alarm üretiyor.
    Bunun yerine kısa ve kısık bir ton çalıp BlackHole'un onu duyup duymadığına bakıyoruz.
    Kesin, anında ve toplantı boyunca tekrar gerekmiyor.
    """
    st_cfg = cfg.get("guard", {})
    if not st_cfg.get("loopback_selftest", True):
        return
    tone = ROOT_TONE
    if not tone.exists():
        tone.parent.mkdir(parents=True, exist_ok=True)
        r = subprocess.run(
            [FFMPEG, "-hide_banner", "-y", "-f", "lavfi",
             "-i", "sine=frequency=880:duration=0.35", "-af", "volume=-26dB",
             "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(tone)],
            capture_output=True)
        if r.returncode != 0 or not tone.exists():
            return

    sysw = session / "sys.wav"
    before = _tail_rms_db(sysw, 1.0)
    try:
        size0 = sysw.stat().st_size
    except OSError:
        return
    bps = expected_bytes_per_s(cfg)
    t0 = time.time()
    subprocess.run(["afplay", str(tone)], capture_output=True, timeout=10)

    # TONU DOSYAYA YAZILDIKTAN SONRA ARA (2026-12-21). Eskiden afplay'den 1,2 sn
    # sonra dosyanın son 1,5 sn'sine bakılıyordu. ffmpeg wav çıktısını
    # tamponluyor; 2026-12-21-1559'da ton sys.wav'ın 20,25. saniyesinde -51
    # dBFS ile DURUYORDU ama okuma anında henüz yazılmamıştı, son 1,5 sn tondan
    # önceki -76 dBFS'ti (eşik -75) ve "Loopback çalışmıyor" yanlış alarmı çıktı.
    # Şimdi: afplay'den önceki dosya sonundan itibaren yeni yazılan bölgede,
    # 0,25 sn'lik pencerelerin en yükseği aranıyor; bulunana kadar ya da
    # `loopback_wait_s` dolana kadar beklenir. Uyarı ancak dosya en az o kadar
    # büyüdüğü halde hiçbir pencere eşiği geçmediyse verilir — büyümediyse
    # (akış yazmıyor) doğrulanamadı denir, tahmin edilmez.
    wait_s = float(cfg.get("guard", {}).get("loopback_wait_s", 8))
    after, grown = None, 0
    while True:
        peak, grown = _region_peak_db(sysw, size0, bps)
        if peak is not None and (after is None or peak > after):
            after = peak
        if after is not None and after > -75:
            break
        if time.time() - t0 >= wait_s:
            break
        time.sleep(0.25)
    waited = round(time.time() - t0, 1)
    grown_s = round(grown / bps, 1) if bps else 0.0
    verdict = ("tamam" if after is not None and after > -75 else
               "dogrulanamadi" if grown_s < wait_s * 0.5 else "ton-yok")
    E.log(session, "loopback.test", once_db=before,
          sonra_db=None if after is None else round(after, 1),
          bekledi_s=waited, yazilan_s=grown_s, sonuc=verdict)

    if verdict == "tamam":
        print(f"  ✓ loopback doğrulandı (test tonu {after:.0f} dBFS olarak yakalandı, "
              f"{waited:.1f} sn)")
        return
    if verdict == "dogrulanamadi":
        print(f"  ? loopback doğrulanamadı — sys.wav {waited:.0f} sn'de yalnızca "
              f"{grown_s:.1f} sn büyüdü (kanal sapması nöbetçisi izliyor)")
        return
    print("\n  ⚠⚠ LOOPBACK ÇALIŞMIYOR — karşı tarafın sesi KAYDEDİLMEYECEK.\n"
          f"     Test tonu BlackHole'a hiç ulaşmadı (önce {before}, sonra {after} dBFS, "
          f"{grown_s:.1f} sn yeni kayıt incelendi).\n"
          "     Sırayla kontrol et:\n"
          "       1. Teams > Settings > Devices > Speaker -> 'Meeting Output BT'\n"
          "          (kulaklıksızsan 'Meeting Output SPK')\n"
          "       2. Sistem ses çıkışı bir Multi-Output cihazında mı\n"
          "       3. Multi-Output içinde BlackHole 2ch işaretli mi\n")
    notify("⚠ Loopback çalışmıyor",
           "Teams > Settings > Devices > Speaker -> Meeting Output BT",
           subtitle="Karşı tarafın sesi kaydedilmeyecek", level="error")


_SILENT_STREAK: dict[str, int] = {"sys": 0, "mic": 0}
_WARNED: set[str] = set()
_MIC_WAS_LIVE = {"v": False}
_MIC_DEAD: dict = {"strikes": 0, "restarts": 0, "times": [],
                   # geri çekilme (bkz. _dead_strikes_needed): şu anki parça,
                   # bu parçada hiç ses duyuldu mu, ardışık "sessiz parça" sayısı
                   "part": None, "heard": False, "chain": 0, "ours": None}


def _far_quiet_db(g: dict) -> float:
    """Karşı taraf kanalı bu seviyenin altındaysa "kimse konuşmuyor".

    Ölçüldü, 2026-12-21-1559, sys.wav 4 sn'lik 881 pencere: konuşma -40'ın
    üstünde (%10'luk dilim -33 dBFS), sessizlik -76…-81; -70…-40 arasında
    yalnızca 23 pencere. -55 iki kümenin ortası.
    """
    return float(g.get("far_quiet_db", -55))


def _far_side_db(session: Path, seconds: float) -> float | None:
    """Karşı taraf kanalının (sys.wav) son N saniyesinin seviyesi."""
    return _tail_rms_db(session / "sys.wav", seconds)


def _dead_strikes_needed(g: dict, chain: int) -> int:
    """Bu parçayı sessizlik yüzünden yeniden kurmadan önce kaç tur beklenecek.

    NEDEN GERİ ÇEKİLME. Kullanılan Bluetooth kulaklık sen konuşmazken kendi
    kendine dijital sessizliğe (−90…−98 dBFS) iniyor; seviye bunu kopmuş HFP
    akışından ayıramıyor. Ölçüldü (2026-12-02…16):
      · 5 toplantıda ≥12 sn'lik 53 dijital sessizlik AYNI akışta kendiliğinden
        konuşmaya döndü (en uzunu 43 sn);
      · 6 toplantıda rotasyonla açılan 207 ara parçanın 130'u HİÇ ses üretmeden
        yeniden döndürüldü — sen dinlerken 43 sn'de bir zincirleme rotasyon;
      · 40'lık tavan dolunca rotasyonsuz kalan son akış 2026-12-15-1859'da
        49 dk boyunca 3058 kelime kaydetti.
    Ama gerçek HFP kopması da var (Teams testinde akış −94'te kaldı) ve
    2026-09-08'de kulaklık ancak beşinci kurulumda oturdu — yani yeniden kurmayı
    kapatmak yanlış olur. Orta yol: bir parça ses üretmişse eskisi gibi
    `mic_dead_strikes` turda kur; yeni parça da hiç ses üretmeden susuyorsa her
    seferinde iki kat bekle, `mic_dead_backoff_max_s`'de dur. Ses duyulunca sıfırlanır.
    """
    base = int(g.get("mic_dead_strikes", 3))
    poll = max(1.0, float(g.get("poll_s", 4)))
    cap = max(base, int(float(g.get("mic_dead_backoff_max_s", 300)) // poll))
    return min(cap, base * (2 ** max(0, chain)))


_MIC_RATE: dict = {"file": None, "size0": 0, "t0": 0.0, "warned": False}
_RATE_MIN_SPAN = 45.0

# --------------------------------------------------------------------------
# iki kanal birbirinden koptu mu
# --------------------------------------------------------------------------
ASK_NAME = ".ask.json"
_DRIFT: dict = {"mic": None, "sys": None, "mic_t": 0.0, "sys_t": 0.0,
                "asked": False, "mic_log": None}


def ask_user(session: Path, key: str, title: str, body: str, action: str,
             **extra) -> None:
    """Menü çubuğundan ONAY İSTE. Soruyu dosyaya yazar, menü gösterir.

    Guard ayrı bir süreç ve hiçbir penceresi yok; macOS'ta modal pencere
    YALNIZCA menü çubuğunun ana iş parçacığından açılabiliyor (bu kural bu
    projede bir kez `NSWindow should only be instantiated on the main thread`
    hatasıyla öğrenildi). Bu yüzden guard soruyu bırakıyor, menü soruyor.

    Kullanıcının isteği net: **onay almadan hiçbir kayıt durdurulmaz ya da
    kırpılmaz** — "yoksa önemli bir veriyi kaydedemeyebiliriz".
    """
    payload = {"key": key, "title": title, "body": body, "action": action,
               "session": str(session),
               "ts": dt.datetime.now().isoformat(timespec="seconds"), **extra}
    try:
        (session / ASK_NAME).write_text(json.dumps(payload, ensure_ascii=False),
                                        encoding="utf-8")
    except OSError:
        pass
    E.log(session, "onay.soruldu", key=key, action=action, **extra)


def drift_decision(mic_idle: float, sys_idle: float, stall_s: float) -> str | None:
    """Hangi kanal durdu? 'mic' · 'sys' · None.

    KURAL: biri durmuş ÖTEKİ SÜRÜYORSA sapma vardır. İkisi birden duraksadıysa
    (makine uykuya daldı, disk takıldı) bu bir kanal sorunu değildir ve burada
    karar verilmez — yanlış teşhis, teşhissizlikten kötüdür.
    """
    if mic_idle >= stall_s and sys_idle < stall_s:
        return "mic"
    if sys_idle >= stall_s and mic_idle < stall_s:
        return "sys"
    return None


def _watch_channel_drift(cfg: dict, st: dict, session: Path, stamp: str) -> None:
    """Bir kanal yazmayı bıraktı ama öteki sürüyor mu.

    Kullanıcının tarifi (2026-12-16): *"bazen sys.wav ile mic.wav'ın süreleri
    çok farklı olabiliyor — bir şekilde biri toplantının bittiğini anlıyor ama
    diğeri anlamadığı için devam ediyor ve toplantı kapanmıyor."*

    Ölçüt dosya boyutu DEĞİL, ffmpeg'in kendi ilerleme sayacı: wav çıktısı
    tamponlandığı için `stat` canlı bir yakalamada altı saniye boyunca 0
    gösterebiliyor (ölçüldü). İlerleme satırındaki `time=` ise
    `-use_wallclock_as_timestamps` sayesinde gerçek geçen süre.

    Karar vermiyoruz, SORUYORUZ: bildirim gider ve menü çubuğu "durdurayım mı"
    diye modal açar. Sessiz kalınırsa kayıt sürer.
    """
    g = cfg.get("guard", {})
    if not g.get("watch_channel_drift", True):
        return
    stall_s = float(g.get("channel_stall_s", 150))
    now = time.time()
    logs = {"mic": session / f"mic.part{st['mic']['part']:02d}.log",
            "sys": session / "sys.ffmpeg.log"}

    # PARÇA DÖNÜNCE SAYAÇ SIFIRLANIR. Yeni parçanın logu sıfırdan sayar, yani
    # `cur > _DRIFT["mic"]` koşulu bir daha hiç sağlanmaz ve kanal "durmuş"
    # görünür. Gerçek bir toplantıda tam olarak bu oldu (2026-12-16): kullanıcı
    # karşı tarafı dinlerken konuşmuyordu, kulaklık mikrofonu dijital sessizliğe
    # düştü, guard parçayı döndürdü ve 150 saniye sonra ekrana "kanal durdu"
    # penceresi çıktı — üstelik kullanıcı o sırada ekranını MÜŞTERİYLE
    # PAYLAŞIYORDU. Sessizlik zaten `_recover_mic`'in işi; burada rotasyon bir
    # sapma değil, yeni bir başlangıçtır.
    if _DRIFT["mic_log"] != logs["mic"].name:
        _DRIFT.update(mic_log=logs["mic"].name, mic=None, mic_t=now, asked=False)

    for ch, lg in logs.items():
        pts = _progress_points(lg)
        cur = pts[-1][1] if pts else None
        if cur is None:
            continue
        if _DRIFT[ch] is None or cur > _DRIFT[ch]:
            _DRIFT[ch], _DRIFT[f"{ch}_t"] = cur, now
    if _DRIFT["mic"] is None or _DRIFT["sys"] is None:
        return

    stalled = drift_decision(now - _DRIFT["mic_t"], now - _DRIFT["sys_t"], stall_s)
    if stalled is None or _DRIFT["asked"]:
        return
    _DRIFT["asked"] = True
    live = "sys" if stalled == "mic" else "mic"
    fark = abs(_DRIFT["mic"] - _DRIFT["sys"])
    adlar = {"mic": "mikrofon", "sys": "sistem sesi"}
    print(f"[guard {stamp}] {adlar[stalled]} kanalı {now - _DRIFT[stalled + '_t']:.0f} "
          f"saniyedir yazmıyor, {adlar[live]} sürüyor — kullanıcıya soruluyor",
          flush=True)
    E.log(session, "kanal.sapmasi", duran=stalled, suren=live,
          duran_idle_s=round(now - _DRIFT[stalled + "_t"]),
          mic_s=round(_DRIFT["mic"], 1), sys_s=round(_DRIFT["sys"], 1),
          fark_s=round(fark, 1))
    # BİLDİRİM YOK. Bu kontrol yalnızca kayıt sürerken çalışır ve macOS
    # bildirim bannerları ekran paylaşımında karşı tarafa da görünür. Uyarı
    # menü çubuğunda duruyor; kullanıcı hazır olduğunda oradan cevaplıyor.
    ask_user(session, "kanal-sapmasi", "Bir ses kanalı durmuş",
             f"{adlar[stalled].capitalize()} kanalı "
             f"{now - _DRIFT[stalled + '_t']:.0f} saniyedir hiç veri yazmıyor, "
             f"{adlar[live]} kanalı ise kaydetmeye devam ediyor "
             f"(aradaki fark {fark/60:.1f} dakika).\n\n"
             f"Toplantı bittiyse kaydı şimdi durdurabilirim. Sürüyorsa "
             f"'Kayda Devam Et' de — bir daha sormam.",
             action="stop", reason="kanal-sapmasi")


def _watch_mic_rate(cfg: dict, st: dict, session: Path, stamp: str) -> None:
    """Mikrofon dosyası saniyede DOĞRU kadar mı büyüyor.

    Yalnızca "çok hızlı" durumunu kovalar; "çok yavaş"ı zaten `_recover_mic`
    seviyeden yakalıyor. Çok hızlı akışın seviyesi SAĞLIKLI görünür — 2026-12-11
    kaydında 40 dakika boyunca -8 dBFS yazıyordu, yani sessizlik nöbetçisi de
    seviye kontrolü de hiçbir şey görmedi; dosya iki kat hızlı büyüyordu ve
    içerik gürültüydü. Bakılmayan tek sayı buydu.
    """
    if not cfg.get("guard", {}).get("watch_mic_rate", True):
        return
    wav = session / f"mic.part{st['mic']['part']:02d}.wav"
    if not wav.exists():
        return
    now, size = time.time(), wav.stat().st_size

    # PENCERE UZUN OLMALI. ffmpeg wav çıktısını tamponluyor; ölçüldü, dosya
    # boyutu saniyelerce hiç değişmiyor sonra bir anda sıçrıyor. İki ardışık
    # guard turunu (4 sn) karşılaştırmak bu yüzden hep yanlış sonuç verir.
    # Parçanın başından beri biriken ortalamaya bakılıyor: tampon sıçramaları
    # 45 saniyede önemsizleşiyor, bozuk akış ise ilk dakikada yakalanıyor.
    if _MIC_RATE["file"] != wav.name:
        _MIC_RATE.update(file=wav.name, size0=size, t0=now, warned=False)
        return
    span = now - _MIC_RATE["t0"]
    if span < _RATE_MIN_SPAN or _MIC_RATE["warned"]:
        return

    exp = expected_bytes_per_s(cfg)
    rate = (size - _MIC_RATE["size0"]) / span
    if rate_verdict(rate, exp) != "hizli":
        return
    _MIC_RATE["warned"] = True       # bu parça için bir kez
    E.log(session, "guard.mikrofon.hizi.bozuk", oran=round(rate / exp, 2),
          rate_bps=round(rate), expected_bps=exp, parca=st["mic"]["part"])
    print(f"[guard {stamp}] mikrofon akışı {rate/exp:.2f}x hızlı yazıyor "
          f"({rate/1000:.1f} kB/sn) — cihaz beklenen biçimde veri vermiyor, "
          f"kanal yeniden kuruluyor", flush=True)
    if "mic_rate" not in _WARNED:
        _WARNED.add("mic_rate")
        # BİLDİRİM YOK — kayıt sürüyor, bildirim bannerı ekran paylaşımında
        # karşı tarafa da görünür. Uyarı menü çubuğunda bekler.
        ask_user(session, "mikrofon-bicimi", "Mikrofon beklenen biçimde kaydetmiyor",
                 f"Mikrofon akışı beklenenin {rate/exp:.1f} katı hızda veri "
                 f"yazıyor; kanal yeniden kuruldu. Düzelmezse bu toplantının "
                 f"mikrofon kanalı boş ya da gürültü çıkabilir.",
                 action="info", oran=round(rate / exp, 2))
    try:
        name, idx = _pick_mic(cfg)
    except SystemExit:
        return
    _rotate_mic(cfg, st, session, name, idx)


def _recover_mic(cfg: dict, st: dict, session: Path, stamp: str) -> None:
    """Mikrofon dijital sessizliğe düştüyse akışı aynı cihazla yeniden kurar.

    Bluetooth kulaklıkta HFP profili, mikrofonu tutan başka bir uygulama (Teams)
    onu bıraktığında sökülüyor ve macOS A2DP'ye dönüyor. Bizim ffmpeg akışımız bu
    yeniden pazarlıktan sağ çıkmıyor: cihaz açık kalıyor ama sıfır örnek geliyor.
    Ölçüldü — bir Teams test çağrısında mikrofon 30. saniyede -94 dBFS'e düştü ve
    kaydın kalan 24 saniyesi boş kaldı.

    Eşik -80 dBFS: sessiz oda -50'lerde, dijital sessizlik -94'te. İkisi karışmaz.
    """
    g = cfg.get("guard", {})
    if not g.get("recover_mic", True):
        return
    # Kota SAYIYA değil HIZA bakmalı. Ölçüldü (2026-09-09, 68 dk toplantı):
    # rotasyonlar toplantıya yayılıyor, 11:13–12:09 arası 15'in hepsi tükendi ve
    # kayıt 12:18'e kadar sürdüğü için son 9 dakika korumasız kaldı. Sabit toplam
    # sayı, uzun toplantıyı cezalandırıyor. Amaç kaçak döngüyü durdurmak: dakikada
    # bir taneden fazlası anormal, saatlerce süren toplantıda 20 tanesi normal.
    max_restarts = int(g.get("max_mic_restarts", 15))
    window_s = float(g.get("restart_window_s", 300))
    burst = int(g.get("max_restarts_per_window", 6))
    now = time.time()
    _MIC_DEAD["times"] = [t for t in _MIC_DEAD["times"] if now - t < window_s]
    if len(_MIC_DEAD["times"]) >= burst:
        if "mic_burst" not in _WARNED:
            _WARNED.add("mic_burst")
            print(f"[guard] mikrofon {window_s/60:.0f} dakikada {burst} kez koptu — "
                  f"kaçak döngü sayılıyor, rotasyon duraklatıldı", flush=True)
            notify("⚠ Mikrofon sürekli kopuyor",
                   "Kulaklık yerine MacBook mikrofonuna geçmeyi düşün.",
                   subtitle=f"{window_s/60:.0f} dk içinde {burst} kopma", level="error",
                   key="mic-burst")
        return
    _WARNED.discard("mic_burst")
    if _MIC_DEAD["restarts"] >= max_restarts:
        return

    part = st["mic"]["part"]
    if _MIC_DEAD["part"] != part:
        # Yeni parça. Bizim sessizlik rotasyonumuz değilse (cihaz değişti, hız
        # kontrolü, elle) geri çekilme zinciri baştan başlar.
        if _MIC_DEAD["ours"] != part:
            _MIC_DEAD["chain"] = 0
        _MIC_DEAD["part"], _MIC_DEAD["heard"], _MIC_DEAD["strikes"] = part, False, 0

    wav = session / f"mic.part{part:02d}.wav"
    lvl = _tail_rms_db(wav, 8)
    if lvl is None:
        return
    if lvl >= float(g.get("mic_dead_db", -80)):
        _MIC_DEAD["strikes"] = 0
        _MIC_DEAD["heard"], _MIC_DEAD["chain"] = True, 0
        _MIC_DEAD["listening"] = False
        return

    _MIC_DEAD["strikes"] += 1
    need = _dead_strikes_needed(g, _MIC_DEAD["chain"])
    if _MIC_DEAD["strikes"] < need:
        return

    waited = _MIC_DEAD["strikes"] * float(g.get("poll_s", 4))
    _MIC_DEAD["strikes"] = 0
    try:
        name, idx = _pick_mic(cfg)
    except SystemExit:
        return
    # KARŞI TARAF KONUŞUYORSA YENİDEN KURMA (2026-12-21). Kullanıcı toplantıda
    # Teams'te mikrofonunu kapatıyor; Bluetooth kulaklık o sırada -97 dBFS
    # veriyor. 2026-12-21-1559'da bu yüzden 41 yeniden kurma ve 7 "sürekli
    # kopuyor" uyarısı oldu; ses 9 parçada 17–107 sn sonra AYNI akışta döndü.
    # Seviye bunu gerçek kopmadan (-94) ayıramıyor; karşı taraf ayırıyor: o
    # konuşurken senin susman normal, akış ölüyken sen konuşursan o susar ve
    # iki kanal birlikte sessiz kalır. Cihaz değiştiyse (kulaklık gitti) bu
    # bekleme YAPILMAZ — o durumda taşımak gerekiyor.
    if (g.get("rotate_only_when_both_quiet", True)
            and name == st.get("mic", {}).get("device")):
        far = _far_side_db(session, 8)
        if far is not None and far >= _far_quiet_db(g):
            if not _MIC_DEAD.get("listening"):
                _MIC_DEAD["listening"] = True
                E.log(session, "guard.mikrofon.sessiz.karsi.konusuyor",
                      seviye_db=round(lvl, 1), karsi_db=round(far, 1),
                      bekledi_s=waited, parca=part)
                print(f"[guard {stamp}] mikrofon sessiz ({lvl:.0f} dBFS, {waited:.0f} sn) "
                      f"ama karşı taraf konuşuyor ({far:.0f} dBFS) — dinliyorsun, "
                      f"akışa dokunulmuyor", flush=True)
            return
    # Bu parça hiç ses üretmediyse zincir uzar (bir sonraki bekleme iki kat);
    # ses üretmiş bir parçadan sonra açılan yeni parça ilk adımdan başlar.
    _MIC_DEAD["chain"] = (_MIC_DEAD["chain"] + 1) if not _MIC_DEAD["heard"] else 1
    _MIC_DEAD["restarts"] += 1
    _MIC_DEAD["times"].append(now)
    print(f"[guard {stamp}] ⚠ mikrofon dijital sessizlikte ({lvl:.0f} dBFS, "
          f"{waited:.0f} sn) — akış yeniden kuruluyor "
          f"({_MIC_DEAD['restarts']}/{max_restarts}; sonraki bekleme "
          f"{_dead_strikes_needed(g, _MIC_DEAD['chain']) * float(g.get('poll_s', 4)):.0f} sn)",
          flush=True)
    E.log(session, "guard.mikrofon.sessizlik.rotasyon", seviye_db=round(lvl, 1),
          bekledi_s=waited, zincir=_MIC_DEAD["chain"])
    _rotate_mic(cfg, st, session, name, idx)
    _MIC_DEAD["ours"] = st.get("mic", {}).get("part")
    if _MIC_DEAD["restarts"] >= max_restarts:
        notify("⚠ Mikrofon kopma sınırına ulaşıldı",
               "Kaydın kalanı korumasız. Kulaklık yerine MacBook mikrofonu daha güvenli.",
               subtitle=f"{max_restarts} kez yeniden kuruldu", level="error",
               key="mic-restart-limit")


# Mikrofonun SES VERDİĞİ görülünce kendiliğinden kalkan uyarılar. Hepsi aynı
# soruyu soruyor: "sesin kaydediliyor mu?" — ses kaydediliyorsa cevap evet.
# Burada OLMAYANLAR asla kendiliğinden kalkmaz:
#   mic-restart-limit  "kaydın kalanı korumasız": guard artık kurtarmıyor; şu an
#                      ses gelmesi sonradan kopunca kurtarılacağı anlamına gelmez.
#   sys-silent-long    karşı taraf kanalı — mikrofon seviyesi onu kanıtlamaz
#                      (o, karşı taraf duyulunca `_resolve_far_side_warning` ile kalkar).
#   anahtarsız her uyarı (çıkış düzeltilemedi, loopback çalışmıyor, …).
MIC_RECOVERABLE = ("mic-silent-early", "mic-quiet-early", "mic-silent-long")


def _mic_burst_active(g: dict, now: float | None = None) -> bool:
    """`_recover_mic`'in kaçak döngü freni şu an devrede mi (listeyi DEĞİŞTİRMEZ)."""
    now = time.time() if now is None else now
    window_s = float(g.get("restart_window_s", 300))
    burst = int(g.get("max_restarts_per_window", 6))
    return sum(1 for t in _MIC_DEAD["times"] if now - t < window_s) >= burst


def _resolve_mic_warnings(cfg: dict, st: dict, session: Path, stamp: str) -> None:
    """Mikrofon uyarısı verildiyse ve mikrofon artık SES taşıyorsa uyarıyı kaldır.

    Kullanıcı 2026-12-18'de bildirdi: konuşmadığı anlarda ⚠ çıkıyor, konuşmaya
    başlayınca gitmiyor, ve toplantı ortasında "sesim kaydedilmiyor mu"
    şüphesini doğrulamanın yolu yok. O toplantıda (2026-12-18-1416) iki uyarı
    vardı: kaydın 3. saniyesindeki erken kontrol ("Mikrofon sessiz", kullanıcı
    henüz konuşmuyordu) ve kaçak döngü freni ("sürekli kopuyor"). İkisi de
    toplantı sonuna kadar menüde kaldı, oysa mikrofon kanalında VAD 864 sn
    konuşma buldu.

    Eşik -60 dBFS (`guard.mic_ok_db`), -80 DEĞİL. -80 "dijital sessizlik değil"
    demek; uyarıyı kaldırmak için "ses kaydediliyor" demek gerekiyor. Ölçüldü,
    aynı toplantının mikrofon kanalı, 8 sn pencere / 4 sn adım (guard'ın
    baktığı gibi), 549 pencere:
        < -80 dBFS : 199  (dijital sessizlik, -97…-81)
      -80…-60 dBFS :  32  (konuşmanın kenarı ya da cızırtı — belirsiz)
        ≥ -60 dBFS : 318  (konuşma; zirveler -18…-30)
    Belirsiz bandı dışarıda bırakmak bir uyarıyı birkaç saniye geç kaldırır;
    içeri almak sesin kaydedilmediği bir anda "düzeldi" demek olabilir. Yanlış
    güvence, uyarıdan kötüdür. -60, erken kontrolün "çok kısık" eşiğiyle aynı:
    kaldırılan uyarının kendi koşulu artık sağlanmıyor.

    Seviye TEK BAŞINA yetmez (bkz. ENGINEERING-NOTES, "A microphone can record
    a healthy-looking level and no speech at all"): float32'yi s16 diye yazan
    bozuk akış -7…-15 dBFS'te gürültü üretir ve her seviye kontrolünü geçer.
    Ayırıcı, komşu örnekler arasındaki korelasyon (lag-1). Ölçüldü, 8 sn pencere:
      2026-12-18-1416, ilk 30 dk, ≥ -60 dBFS olan 264 pencere:
          lag-1 en düşük 0.49, %1'lik 0.81, ortanca 0.92 (konuşma)
      onarılmadan önceki 5 bozuk mikrofon kaydı, 448'er pencere, hepsi ≥ -60:
          lag-1 en yüksek 0.051 (gürültü)
    Eşik 0.3 (`guard.mic_ok_lag1`) iki tarafa da geniş pay bırakıyor. Lag-1
    kontrolü olmasaydı o beş kaydın beşi de uyarıyı "düzeldi" diye kaldırırdı.

    "Sürekli kopuyor" yalnızca fren BIRAKILINCA kalkar: fren devredeyken guard
    mikrofonu kurtarmıyor, o sırada ses gelse de kopunca kimse onarmaz.
    """
    g = cfg.get("guard", {})
    if not g.get("resolve_mic_warnings", True):
        return
    active = {NT._key(w) for w in NT.read_warnings(session)}
    keys = [k for k in MIC_RECOVERABLE if k in active]
    if "mic-burst" in active and not _mic_burst_active(g):
        keys.append("mic-burst")
    if not keys:
        return                        # uyarı yoksa dosya okunmaz bile
    part = st["mic"]["part"]
    m = _tail_voice(session / f"mic.part{part:02d}.wav", 8)
    if m is None:
        return
    lvl, lag1 = m
    ok_db = float(g.get("mic_ok_db", -60))
    ok_lag1 = float(g.get("mic_ok_lag1", 0.3))
    if lvl < ok_db or lag1 < ok_lag1:
        return
    for k in keys:
        if NT.resolve(session, k, reason="mikrofon-ses-veriyor",
                      seviye_db=round(lvl, 1), lag1=round(lag1, 2),
                      esik_db=ok_db, parca=part):
            print(f"[guard {stamp}] ✓ uyarı kalktı: {k} — mikrofon ses veriyor "
                  f"({lvl:.0f} dBFS, lag-1 {lag1:.2f}, parça {part})", flush=True)
            if k == "mic-silent-long":
                _WARNED.discard("mic")    # sorun dönerse yeniden uyarabilsin
                _SILENT_STREAK["mic"] = 0


def _tail_voice(wav: Path, seconds: float, sr: int = 16000) -> tuple[float, float] | None:
    """Büyüyen WAV'ın son N saniyesi: (RMS dBFS, lag-1 korelasyonu).

    lag-1 = Σ x[i]·x[i-1] / Σ x[i]². Konuşma ~0.9, beyaz gürültü ~0.
    `_tail_rms_db` ile aynı okuma; yalnızca bir uyarı bekliyorken çağrılır.
    """
    import struct
    want = int(seconds * sr) * 2
    try:
        size = wav.stat().st_size
        if size < 44 + want // 4:
            return None
        with open(wav, "rb") as fh:
            fh.seek(max(44, size - want))
            raw = fh.read()
    except OSError:
        return None
    n = len(raw) // 2
    if n < sr:
        return None
    vals = struct.unpack(f"<{n}h", raw[:n * 2])
    energy = cross = 0.0
    prev = 0
    for v in vals:
        energy += v * v
        cross += v * prev
        prev = v
    if energy <= 0:
        return -180.0, 0.0
    rms = (energy / n) ** 0.5 / 32768.0
    return 20 * __import__("math").log10(max(rms, 1e-9)), cross / energy


def _tail_rms_db(wav: Path, seconds: float, sr: int = 16000) -> float | None:
    """Büyümekte olan bir WAV'ın son N saniyesinin RMS'i.

    ffprobe kullanamayız çünkü dosya henüz kapanmadı ve başlıktaki süre yanlış.
    16-bit mono PCM olduğunu bildiğimiz için ham baytları sondan okuyoruz.
    """
    import struct
    want = int(seconds * sr) * 2
    try:
        size = wav.stat().st_size
        if size < 44 + want // 4:
            return None
        with open(wav, "rb") as fh:
            fh.seek(max(44, size - want))
            raw = fh.read()
    except OSError:
        return None
    n = len(raw) // 2
    if n < sr:
        return None
    vals = struct.unpack(f"<{n}h", raw[:n * 2])
    acc = 0.0
    for v in vals:
        acc += (v / 32768.0) ** 2
    rms = (acc / n) ** 0.5
    return 20 * __import__("math").log10(max(rms, 1e-9))


def _region_peak_db(wav: Path, start: int, bps: int, win_s: float = 0.25
                    ) -> tuple[float | None, int]:
    """`start` baytından sonra yazılmış bölgenin en yüksek kısa pencere seviyesi.

    (dBFS ya da bölge bir pencereden kısaysa None, bölgenin bayt uzunluğu).
    Yalnızca `start`tan SONRA yazılan baytlar sayılır. 16-bit mono PCM
    varsayılır (sys.wav böyle yazılıyor).
    """
    import struct
    try:
        size = wav.stat().st_size
        # GERİYE BAKIŞ YOK (2026-12-22). Tonun çalınmasından ÖNCE yazılmış
        # baytlarda ton olamaz. 1.3.5'te yarım saniyelik pay vardı; 2026-12-22-
        # 1334'te dosya hiç büyümeden (0,0 sn) o paydaki eski ses (-73,5 dBFS)
        # testi "doğrulandı" diye geçirdi. Yanlış güvence, uyarıdan kötüdür.
        lo = max(44, start)
        lo -= (lo - 44) % 2
        with open(wav, "rb") as fh:
            fh.seek(lo)
            raw = fh.read(max(0, size - lo))
    except OSError:
        return None, 0
    grown = max(0, size - start)
    win = max(2, int(win_s * bps) // 2 * 2)
    best = None
    for i in range(0, len(raw) - win + 1, win):
        vals = struct.unpack(f"<{win // 2}h", raw[i:i + win])
        acc = sum(v * v for v in vals) / len(vals)
        db = 20 * __import__("math").log10(max(acc ** 0.5 / 32768.0, 1e-9))
        if best is None or db > best:
            best = db
    return best, grown


def _watch_silence(cfg: dict, st: dict, session: Path, stamp: str) -> None:
    """Bir kanal ANLAMLI şekilde uzun süre sessizse bir kez uyarır.

    Dikkat: BlackHole sanal bir cihaz. Hiçbir şey çalmazken TAM -180 dBFS veriyor,
    yani "karşı taraf susuyor" ile "ses BlackHole'a hiç gelmiyor" seviye bakarak
    ayırt edilemez. Kayıt başındaki loopback self-test asıl teşhis aracıdır; burası
    sadece toplantı ortasında zincir kopan durumlar için geniş bir emniyet ağı.
    Bu yüzden eşikler dakika mertebesinde ve uyarı toplantı başına bir kez.

    Ek koşul: mikrofon kanalı en az bir kez ses görmüş olmalı — yani toplantı gerçekten
    başlamış olmalı. Sen konuşmuyorken karşı tarafın da susması normaldir.
    """
    g = cfg.get("guard", {})
    if not g.get("watch_silence", True):
        return
    poll = float(g.get("poll_s", 4))
    started = dt.datetime.fromisoformat(st["started_at"])
    if (dt.datetime.now() - started).total_seconds() < float(g.get("silence_grace_s", 240)):
        return
    thresh = float(g.get("silence_db", -70))
    need = max(1, int(float(g.get("silence_window_s", 180)) / poll))

    mic_wav = session / f"mic.part{st['mic']['part']:02d}.wav"
    mic_lvl = _tail_rms_db(mic_wav, 20)
    if mic_lvl is not None and mic_lvl > thresh:
        _MIC_WAS_LIVE["v"] = True

    # 2026-09-24: Google Meet toplantısının 46 dakikasında karşı tarafın sesi
    # HİÇ kaydedilmedi (sys ortalaması -71 dBFS). Meet sesi Multi-Output'a
    # değil doğrudan kulaklığa gönderiyordu. Bu uyarı o gün çalışamadı çünkü
    # kayıtlar 41 saniyede kesiliyordu ve silence_grace_s (240 sn) hiç dolmadı.
    # İpucu artık uygulamaya özel değil — Teams, Meet, Zoom hepsinde aynı ayar.
    #
    # SEN KONUŞURKEN SAYMA (2026-12-22). 2026-12-22-1334'te kullanıcı ekran
    # paylaşıp konuşurken karşı taraf 2 dk sustu ve "Karşı taraf KAYDEDİLMİYOR"
    # çıktı; oysa kanal sağlamdı (toplantının %33'ü konuşma, ≥60 sn'lik 13
    # sessizliğin hepsi kullanıcı konuşurken). Sen konuşurken karşı tarafın
    # susması normaldir: o turlar sayaca EKLENMEZ ama sayacı da sıfırlamaz;
    # yalnızca karşı tarafın sesi sıfırlar. Ölçüldü, 5 toplantı, 4 sn'lik
    # pencereler: bu şekilde biriken sessizlik en fazla 44 sn (eşik 120 sn).
    # Uzun Mikrofon uyarısı burada DEĞİL, `_watch_mic_both_silent` içinde.
    if not _MIC_WAS_LIVE["v"]:
        return
    far = _tail_rms_db(session / "sys.wav", poll)
    if far is None:
        return
    if far >= thresh:
        _SILENT_STREAK["sys"] = 0
        _SILENT_STREAK["sys_ended_logged"] = 0
        return
    you = _tail_rms_db(mic_wav, poll)
    if you is not None and you >= float(g.get("you_talk_db", -50)):
        return                         # sen konuşuyorsun: sayaç durur
    _SILENT_STREAK["sys"] += 1
    if _SILENT_STREAK["sys"] < need or "sys" in _WARNED:
        return
    secs = _SILENT_STREAK["sys"] * poll
    # Çağrı bittiyse (toplantı uygulaması çıkışı bıraktı) karşı tarafın
    # susması beklenir — `_watch_mic_both_silent` ile aynı kontrol.
    if _call_active(cfg) is False:
        if not _SILENT_STREAK.get("sys_ended_logged"):
            _SILENT_STREAK["sys_ended_logged"] = 1
            E.log(session, "guard.karsi.sessiz.cagri.bitmis", sure_s=secs)
        return
    _WARNED.add("sys")
    label = "Karşı taraf KAYDEDİLMİYOR"
    hint = ("Toplantı uygulamasının hoparlör ayarını 'Meeting Output BT/SPK' yap "
            "(Teams: Settings > Devices · Meet/Zoom: ayarlar > Ses > Hoparlör).")
    print(f"[guard {stamp}] ⚠ {label} — sen konuşmuyorken {secs:.0f} sn'dir sessiz "
          f"({far:.0f} dBFS)\n         {hint}", flush=True)
    E.log(session, "guard.karsi.sessiz", sure_s=secs, karsi_db=round(far, 1))
    notify("⚠ Kayıt sorunu", hint, subtitle=f"{label} ({secs / 60:.0f} dk)",
           level="error", open_path=session, key="sys-silent-long")


def _resolve_far_side_warning(cfg: dict, st: dict, session: Path, stamp: str) -> None:
    """"Karşı taraf KAYDEDİLMİYOR" uyarısı, karşı taraf kanalında yeniden SES
    duyulunca kalkar (2026-12-22: kullanıcı uyarının hiç kalkmadığını bildirdi).

    Mikrofon uyarılarıyla aynı ölçüt (`mic_ok_db`, `mic_ok_lag1`, 8 sn), ama
    sys.wav üzerinde: karşı tarafın sesi kaydediliyorsa sorun yok demektir.
    SENİN sesin bu uyarıyı kaldırmaz — karşı tarafı kanıtlamaz.
    """
    g = cfg.get("guard", {})
    if not g.get("resolve_mic_warnings", True):
        return
    if "sys-silent-long" not in {NT._key(w) for w in NT.read_warnings(session)}:
        return
    m = _tail_voice(session / "sys.wav", 8)
    if m is None:
        return
    lvl, lag1 = m
    ok_db = float(g.get("mic_ok_db", -60))
    ok_lag1 = float(g.get("mic_ok_lag1", 0.3))
    if lvl < ok_db or lag1 < ok_lag1:
        return
    if NT.resolve(session, "sys-silent-long", reason="karsi-taraf-ses-veriyor",
                  seviye_db=round(lvl, 1), lag1=round(lag1, 2), esik_db=ok_db):
        print(f"[guard {stamp}] ✓ uyarı kalktı: sys-silent-long — karşı taraf "
              f"duyuluyor ({lvl:.0f} dBFS, lag-1 {lag1:.2f})", flush=True)
        _WARNED.discard("sys")
        _SILENT_STREAK["sys"] = 0


_BOTH_QUIET: dict = {"s": 0.0, "far_heard": False}


def both_quiet_step(state: dict, mic_db: float | None, far_db: float | None,
                    poll: float, g: dict) -> bool:
    """Bir guard turu: iki kanal birlikte ne kadar süredir sessiz; uyarı zamanı mı.

    Saf fonksiyon — guard da, kayıtlı toplantılarda yeniden oynatma da bunu
    çağırıyor. Sayaç yalnızca karşı taraf en az bir kez duyulduktan sonra
    işler (toplantı başlamadan önceki bekleme odası sayılmaz) ve iki kanaldan
    biri ses verince sıfırlanır.
    """
    quiet_far = _far_quiet_db(g)
    if far_db is not None and far_db >= quiet_far:
        state["far_heard"] = True
    if mic_db is None or far_db is None:
        return False                   # okunamayan tur: sayaç olduğu gibi kalır
    if (state["far_heard"] and mic_db < float(g.get("silence_db", -70))
            and far_db < quiet_far):
        state["s"] += poll
    else:
        state["s"] = 0.0
        state["ended_logged"] = False
    return state["s"] >= float(g.get("mic_warn_both_silent_s", 20))


def _call_active(cfg: dict) -> bool | None:
    """Toplantı uygulaması çıkış cihazını hâlâ kullanıyor mu (izleyicinin
    durdurma sinyalinin aynısı). Okunamazsa None — o zaman uyarı engellenmez."""
    try:
        import audiowatch as AW
        name = (cfg.get("autostart", {}) or {}).get("stop_device") or \
            audiodev.pick_output_profile(cfg)[0]
        dev = AW._find_device(name, False) if name else None
        return None if dev is None else bool(AW.is_running(dev))
    except Exception:  # noqa: BLE001
        return None


def _watch_mic_both_silent(cfg: dict, st: dict, session: Path, stamp: str) -> None:
    """Mikrofon VE karşı taraf birlikte susuyorsa uyar — tek başına mikrofon değil.

    Kullanıcı 2026-12-21: "benden ses gitmediğinde karşı taraf konuşmak için
    30 sn beklemeyecektir, 15–20 sn daha makul." Yeniden oynatıldı (Bluetooth
    kulaklıkla 12 toplantı, ~8,5 saat): toplantı ortasında 16 sn eşiği 3, 20 sn
    eşiği 1 uyarı verirdi (hepsi kimsenin konuşmadığı duraklamalar); eski kural
    aynı kayıtlarda 244 kez yeniden kurmuştu. Yeniden kurma 12 sn'de olduğu
    için 20 sn kurtarmayı geciktirmiyor, yalnızca uyarıyı.
    Uyarı, mikrofon yeniden ses taşıyınca `_resolve_mic_warnings` ile kalkar.
    """
    g = cfg.get("guard", {})
    if not g.get("watch_mic_both_silent", True):
        return
    poll = float(g.get("poll_s", 4))
    mic_db = _tail_rms_db(session / f"mic.part{st['mic']['part']:02d}.wav", poll)
    far_db = _far_side_db(session, poll)
    if not both_quiet_step(_BOTH_QUIET, mic_db, far_db, poll, g):
        return
    if "mic" in _WARNED:
        return
    secs = _BOTH_QUIET["s"]
    # TOPLANTI BİTTİYSE UYARMA. Yeniden oynatma (13 toplantı) gösterdi: iki
    # kanalın birlikte sustuğu en yaygın an vedalaşmadan sonraki saniyeler —
    # izleyici kaydı çıkış 25 sn boşta kalınca durduruyor, uyarı ondan önce
    # çıkıyordu (12 toplantının 6'sında). Aynı sinyal: Teams çağrı boyunca
    # çıkış cihazını açık tutuyor; kapattıysa çağrı bitmiştir.
    if _call_active(cfg) is False:
        if not _BOTH_QUIET.get("ended_logged"):
            _BOTH_QUIET["ended_logged"] = True
            E.log(session, "guard.iki.kanal.sessiz.cagri.bitmis", sure_s=secs)
            print(f"[guard {stamp}] {secs:.0f} sn'dir iki kanal da sessiz ama çıkış "
                  f"boşta (çağrı bitmiş) — uyarı yok", flush=True)
        return
    _WARNED.add("mic")
    print(f"[guard {stamp}] ⚠ {secs:.0f} sn'dir ne mikrofon ne karşı taraf duyuluyor "
          f"(mic {mic_db:.0f}, karşı {far_db:.0f} dBFS)", flush=True)
    E.log(session, "guard.iki.kanal.sessiz", sure_s=secs, mic_db=round(mic_db, 1),
          karsi_db=round(far_db, 1), parca=st["mic"]["part"])
    notify("⚠ Kayıt sorunu",
           "Konuşuyorsan sesin kaydedilmiyor olabilir. Teams'te mikrofonun açık mı? "
           "Açıksa kulaklığı çıkarıp tak.",
           subtitle=f"{secs:.0f} sn'dir ne sen ne karşı taraf duyuluyor",
           level="error", open_path=session, key="mic-silent-long")


def _rotate_mic(cfg: dict, st: dict, session: Path, name: str, idx: int) -> None:
    """Loopback kaydını kesmeden mikrofon kanalını yeni cihaza taşır.

    KRİTİK: durumu yazmadan önce kaydın hâlâ sürdüğünü DOĞRULA.
    Bir kez şu oldu: `meet stop` durumu sildi, guard aynı döngüde ölmüş mikrofonu
    "dijital sessizlik" sanıp rotasyon yaptı ve write_state() ile durdurulmuş kaydı
    diriltti. İzleyici tekrar "kayıt var" görüp durdurdu, her durdurma bir transkript
    süreci doğurdu — altı süreç aynı toplantıyı işlemeye başladı ve makine kilitlendi.
    """
    if read_state() is None:
        print("[guard] kayıt durdurulmuş, rotasyon iptal", flush=True)
        return
    _stop_pid(st["mic"]["pid"])
    # Eski mikrofon süreci gerçekten ölmediyse yeni akışla aynı cihaz için yarışır.
    # Loopback'e dokunma: sys pid korunur.
    _reap_session_ffmpeg(session, keep={st["sys"]["pid"]})
    n = st["mic"]["part"] + 1
    out = session / f"mic.part{n:02d}.wav"
    log = session / f"mic.part{n:02d}.log"
    proc = _spawn(_mic_cmd(cfg, idx, out), log)
    time.sleep(2.5)
    if proc.poll() is not None:
        print(f"[guard] yeni mikrofon açılamadı, eski cihazla devam edilemiyor "
              f"(parça {n} boş kalacak)", flush=True)
    # Yazmadan hemen önce bir kez daha bak — bu iki nokta arasında stop gelmiş olabilir.
    if read_state() is None:
        print("[guard] kayıt bu sırada durdu, yeni parça bırakılıyor", flush=True)
        _stop_pid(proc.pid)
        return
    st["mic"] = {"pid": proc.pid, "log": log.name, "device": name, "part": n,
                 "rank": _mic_rank(cfg, name)}
    st["parts"].append({"n": n, "file": out.name, "log": log.name, "device": name})
    write_state(st)
    E.log(session, "guard.mikrofon.rotasyon", parca=n, device=name, index=idx)
    print(f"[guard] parça {n} başladı: {name}", flush=True)
    notify("Mikrofon değişti", f"Kayıt {name} üzerinden devam ediyor",
           subtitle=f"Parça {n} — toplantı kesilmedi", level="info")


# ==========================================================================
# stop
# ==========================================================================

class _Tee:
    """Yazılanı hem ekrana hem dosyaya geçirir, her satırda flush eder.

    GÜNLÜK YAZAMAMAK DURDURMAYI ENGELLEMEZ. İlk sürümde dosya doğrudan
    açılıyordu ve toplantı klasörü ortadan kalkmışsa `open()` FileNotFoundError
    atıp `cmd_stop`'u daha hiçbir şey yapmadan öldürüyordu: ffmpeg süreçleri
    çalışmaya devam ediyor, durum dosyası duruyor, menüdeki "Kaydı Durdur"
    hiçbir işe yaramıyordu.

    Yaşandı (2026-12-16): kullanıcı istemediği bir kaydın klasörünü Finder'dan
    çöp kutusuna attı. ffmpeg aynı inode'lara yazmayı sürdürdü (dosyalar çöpte
    büyümeye devam etti), ama hem izleyicinin 16:29'daki durdurması hem de
    kullanıcının 16:42'deki menü tıklaması bu satırda sessizce öldü. Klasörde
    ne `stop.log` ne `.stop.lock` oluşmuştu — kanıt tam olarak budur.
    """

    def __init__(self, path: Path, stream) -> None:
        self.s = stream
        self.f = None
        try:
            # Klasörü YENİDEN YARATMA. Kullanıcı sildiyse sebebi vardır; bu
            # proje bir kez "onarma" denedi ve kullanıcıyla savaştı. Günlük
            # yazılamıyorsa olay genel günlüğe düşer, klasör diriltilmez.
            self.f = open(path, "a", encoding="utf-8")
        except OSError as exc:
            # Dosyasız devam: durdurma günlükten ÖNEMLİDİR.
            with contextlib.suppress(Exception):
                stream.write(f"  ⚠ {path} yazılamıyor ({exc}); "
                             f"durdurma günlüksüz sürüyor\n")

    def write(self, b: str) -> int:
        try:
            self.s.write(b)
        except Exception:  # noqa: BLE001 — ekran yoksa dosya yine yazılsın
            pass
        if self.f is not None:
            with contextlib.suppress(Exception):
                self.f.write(b)
                self.f.flush()
        return len(b)

    def flush(self) -> None:
        for t in (self.s, self.f):
            if t is not None:
                with contextlib.suppress(Exception):
                    t.flush()

    def close(self) -> None:
        if self.f is not None:
            with contextlib.suppress(Exception):
                self.f.close()


def _claim_stop(session: Path) -> int | None:
    """Durdurmayı bu sürece kilitler. Kilit başkasındaysa onun pid'ini döner.

    Durdurma iki yoldan tetiklenebiliyor — menüdeki "Kaydı Durdur" ve izleyicinin
    "çıkış 25 sn boşta" kararı — ve ikisi aynı saniyeye denk gelebiliyor.
    2026-11-11-1448-auto'da tam olarak bu oldu: iki `meet stop` yan yana koştu,
    mikrofon parçalarını İKİ KEZ birleştirdiler (ikincisi birincinin sildiği
    parçayı arayıp hata verdi) ve transkript adımında birbirlerini "zaten
    çalışan transkript" sanıp ikisi de vazgeçti.

    Kilit dosyası `<toplantı>/.stop.lock`. Sahibi ölmüşse (çökmüş durdurma)
    devralınır — yoksa bir kaza bütün sonraki durdurmaları kilitler.
    """
    lock = session / ".stop.lock"
    if not session.is_dir():
        return None          # klasör yok: kilitlenecek bir şey de yok, engelleme
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        try:
            owner = int(lock.read_text().strip() or 0)
        except (OSError, ValueError):
            owner = 0
        if owner and owner != os.getpid() and _alive(owner):
            return owner
        with contextlib.suppress(OSError):   # bayat kilit: devral
            lock.unlink()
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except OSError:
            return None                      # kilit kurulamadı: engelleme
    os.write(fd, str(os.getpid()).encode())
    os.close(fd)
    return None


def cmd_stop(reason: str | None = None) -> None:
    """Kaydı durdurur ve NE OLDUĞUNU toplantı klasörüne yazar.

    `reason` ÇAĞIRAN TARAFI söyler ("menu", "izleyici", "guard", "snooze",
    "limit", "elle"). `_caller()` buna yetmiyor: izleyici de, menüdeki düğme de,
    duraklatma da aynı menü çubuğu süreci içinden çağırıyor, yani üçü de aynı
    satırı yazıyor. 2026-12-11'de kullanıcı "menüden durduramadım, duraklat da
    denedim" dedi ve loglardan hangi yolun gerçekten çalıştığı AYIRT EDİLEMEDİ.

    `stop.log` 2026-10-30'da eklendi. Sebep: iki toplantıda transkript hiç
    başlamamıştı ve NEDENİ ÖĞRENİLEMEDİ — çünkü bu fonksiyonun çıktısı hiçbir
    yere gitmiyordu. Otomatik izleyici `capture_output=True` ile çağırıp sonucu
    atıyor, guard ise DEVNULL'a yazıyor. Yani durdurma adımı sessiz bir kutuydu:
    merge başarısız mı oldu, transkript mi başlatılamadı, bir istisna mı atıldı —
    hiçbiri görünmüyordu.

    İZ BIRAKMAYAN OTOMASYON HATA AYIKLANAMAZ. Durdurma yolunda yeni kod yazarken
    `print` kullan; bu sarmalayıcı onu kalıcı hâle getiriyor.
    """
    cfg = load_config()
    st = read_state()
    if st is None:
        die("Aktif kayıt yok.")
    session = Path(st["session_dir"])
    # KLASÖR YOKSA DA DURDUR. Kullanıcı klasörü taşımış/çöpe atmış olabilir;
    # ffmpeg aynı inode'a yazmaya devam eder ve kayıt kendiliğinden hiç bitmez.
    # Durdurmanın klasöre ihtiyacı yok: öldürülecek pid'ler durum dosyasında.
    gone = not session.is_dir()
    if gone:
        E.log_global(meetings_dir(cfg), "durdurma.klasorsuz", session=session.name,
                     yol=str(session), istek=reason)
    tee = _Tee(session / "stop.log", sys.stdout)
    try:
        with contextlib.redirect_stdout(tee), contextlib.redirect_stderr(tee):
            print(f"\n=== meet stop · {dt.datetime.now():%Y-%m-%d %H:%M:%S} ===")
            print(f"istek: {reason or 'belirtilmedi'}")
            print(f"çağıran: {_caller()}")
            if gone:
                print(f"  ⚠ TOPLANTI KLASÖRÜ YOK: {session}\n"
                      f"    Süreçler durduruluyor ve durum temizleniyor; "
                      f"birleştirme ve transkript atlanacak.")
                notify("⚠ Kayıt klasörü bulunamadı",
                       "Kayıt durduruldu. Klasör taşınmış ya da çöp kutusuna "
                       "atılmış olabilir — ses dosyaları orada olabilir.",
                       subtitle=session.name, level="error")
            if (other := _claim_stop(session)) is not None:
                print(f"  Bu toplantıyı başka bir durdurma zaten kapatıyor "
                      f"(pid {other}); bu çağrı hiçbir şey yapmadı.")
                return
            _stop_body(cfg, st, session)
    except Exception:  # noqa: BLE001
        tee.write("\n!!! DURDURMA SIRASINDA İSTİSNA\n" + traceback.format_exc())
        notify("⚠ Kayıt durdurulurken hata",
               "Ses dosyaları yerinde olabilir ama transkript başlamamış olabilir.",
               subtitle=f"Ayrıntı: {session.name}/stop.log", level="error",
               open_path=session)
        raise
    finally:
        tee.close()


def _stop_body(cfg: dict, st: dict, session: Path) -> None:

    # İkisine de önce sinyali gönder, SONRA bekle. Sırayla durdurursak ikinci süreç
    # birincinin kapanışını beklediği kadar fazladan kaydediyor (ölçüldü: 3 sn).
    for pid in (st["mic"]["pid"], st["sys"]["pid"]):
        if _alive(pid):
            os.kill(pid, signal.SIGINT)
    _stop_pid(st["mic"]["pid"])
    _stop_pid(st["sys"]["pid"])
    parts = st["parts"]
    prev_out = st.get("prev_output")

    # Guard'ı ÖNCE ve AÇIKÇA öldür, sonra durumu sil. Guard'ın kendi kendine
    # fark etmesini beklemek yetmiyor: aradaki 4 saniyelik pencerede ölmüş mikrofonu
    # dijital sessizlik sanıp rotasyon yapıyor ve write_state() ile kaydı diriltiyor.
    if (gpid := st.get("guard_pid")):
        _stop_pid(gpid, sig=signal.SIGTERM, wait=5)
    subprocess.run(["pkill", "-f", "record.py guard"], capture_output=True)
    time.sleep(0.5)
    write_state(None)

    # Durum dosyası yalnızca SON mic pid'ini bilir. Rotasyonda geride kalan ya da
    # guard çökünce sahipsiz kalan ffmpeg'ler burada toplanır; yoksa mikrofonu
    # açık tutup sonraki toplantıları bozuyorlar.
    if (n := _reap_session_ffmpeg(session)):
        print(f"  {n} sahipsiz ffmpeg süreci toplandı")

    # Çıkışı geri al — yalnızca hâlâ bizim Multi-Output'taysa; hedef kayıt öncesi
    # cihaz, o yoksa dahili hoparlör (kurallar: restoreout.py, audiodev.idle_output).
    # Sonra bir dakika boyunca toplantı uygulamasının onu geri çevirip
    # çevirmediğine ayrı bir süreç bakar.
    if cfg["audio"].get("restore_output", True) and audiodev.available():
        target = restoreout.restore(cfg, prev_out, session)
        if target:
            try:
                restoreout.spawn_settle(target, session)
            except OSError as exc:
                print(f"  ⚠ çıkış izleyicisi başlatılamadı: {exc}")

    if not session.is_dir():
        # Süreçler öldü, durum temizlendi, çıkış cihazı geri alındı — asıl iş
        # buydu. Birleştirecek dosya yok; klasörü yeniden yaratmıyoruz.
        print("\n■ KAYIT DURDU (klasör yok)\n"
              f"  {session}\n"
              "  Ses dosyaları taşındıysa oradadır; klasörü ~/Meetings altına "
              "geri koyup 'meet transcribe <klasör>' ile işleyebilirsin.")
        return

    _assemble_mic(session, parts)

    print(f"\n■ KAYIT DURDU\n  {session}")
    for f in ("mic.wav", "sys.wav"):
        p = session / f
        if not p.exists() or p.stat().st_size < 1024:
            print(f"  ⚠ {f} oluşmadı ya da boş")
            continue
        lvl = _mean_db(p)
        flag = "  ⚠ SESSİZ" if lvl < -60 else ""
        print(f"  {f}: {_dur(p):6.1f} sn, {p.stat().st_size/1e6:5.1f} MB, "
              f"ortalama {lvl:6.1f} dBFS{flag}")

    if len(parts) > 1:
        print(f"  mikrofon {len(parts)} parçada kaydedildi "
              f"({', '.join(p['device'] for p in parts)}) ve birleştirildi")

    mic_s, sys_s = _dur(session / "mic.wav"), _dur(session / "sys.wav")
    gap_pct, lavf = _capture_deficit(session, sys_s)
    if gap_pct is not None:
        print(f"  yakalama açığı: sys.wav duvar saatinden %{gap_pct:.1f} kısa"
              f"  (ffmpeg {lavf or '?'})")
    E.both(session, meetings_dir(cfg), "kayit.durdu",
           mic_s=round(mic_s, 1), sys_s=round(sys_s, 1),
           fark_s=round(abs(mic_s - sys_s), 1), parcalar=len(parts),
           yakalama_acigi_yuzde=gap_pct, ffmpeg=lavf)
    E.log(session, "cihazlar", **E.snapshot(cfg, "kayit-sonrasi"))

    mins = int(sys_s // 60)
    notify("Kayıt durdu", f"{mins} dakika — transkript hazırlanıyor",
           subtitle=session.name, level="info", open_path=session)

    if cfg.get("post_process", {}).get("auto_transcribe", True):
        _start_transcription(session)
    else:
        print(f"  İşlemek için: meet transcribe \"{session}\"")


def _capture_deficit(session: Path, sys_s: float) -> tuple[float | None, str | None]:
    """sys.wav duvar saatinden yüzde kaç kısa · kaydı yazan ffmpeg sürümü.

    NEDEN HER DURDURMADA YAZILIYOR. Bu açık projenin en önemli bulgusuydu
    (medyan %6,4, en kötü %13,8) ve kök sebebi hiç bulunamadı. 2026-12-02…11
    arasındaki 26 toplantının hepsinde %5,5–11,6 idi; 2026-12-14 21:41'de
    Homebrew ffmpeg 8.x → 9.1'e (libavformat 62.12 → 63.16) güncellendi ve
    sonraki 8 toplantının hepsinde %0,0–0,1 oldu — başlama/durma saatleriyle
    de doğrulandı. Aynı gün bir HAL ses eklentisi de değişti; sebep KANITLANMADI.
    Geri dönerse hangi gün ve hangi ffmpeg ile döndüğü buradan okunacak.
    Okunamazsa (None, …) döner; hiçbir şey uydurmaz.
    """
    log = session / "sys.ffmpeg.log"
    lavf = None
    try:
        head = log.read_bytes()[:4096].decode("utf-8", "replace")
        m = re.search(r"Lavf([\d.]+)", head)
        lavf = f"Lavf{m.group(1)}" if m else None
    except OSError:
        pass
    pts = _progress_points(log)
    if not pts or sys_s <= 0:
        return None, lavf
    wall = pts[-1][1]
    if wall < 30:
        return None, lavf          # çok kısa kayıtta oran anlamsız
    return round((wall - sys_s) / wall * 100, 2), lavf


def _argv(pid: int) -> str:
    """Bir sürecin tam komut satırı; okunamıyorsa boş dize."""
    r = subprocess.run(["ps", "-o", "args=", "-p", str(pid)],
                       capture_output=True, text=True)
    return r.stdout.strip()


def _real_pids(out: str) -> list[int]:
    """pgrep çıktısından GERÇEK süreçleri süzer — pgrep'in kendisini eler.

    `pgrep -f DESEN` kendi sürecini elemekle yetinir; AYNI ANDA çalışan BAŞKA
    bir pgrep'i elemez, oysa desen o pgrep'in de komut satırında yazılıdır.
    İki süreç aynı anda bu kontrolü yaparsa her biri ÖTEKİ PGREP'i "çalışan
    transkript" sanır.

    Bu teorik değil, yaşandı (2026-11-11-1448-auto): menüden durdurma ile
    izleyicinin otomatik durdurması aynı saniyede çalıştı, iki `meet stop`
    doğdu, ikisi de "transkript zaten çalışıyor (pid 61592 / 61593)" yazıp
    vazgeçti — o iki pid birbirinin pgrep'iydi. 74 dakikalık toplantının
    transkripti hiç çıkmadı, klasörde `process.log` bile oluşmadı.
    """
    pids = [int(p) for p in out.split() if p.strip().isdigit()]
    return [p for p in pids
            if Path(_argv(p).split(" ")[0] or "x").name not in ("pgrep", "ps")]


def _transcription_running(session: Path) -> int | None:
    """Bu toplantı için zaten çalışan bir transkript süreci varsa pid'ini döner."""
    r = subprocess.run(["pgrep", "-f", f"pipeline.py --transcribe {session}"],
                       capture_output=True, text=True)
    pids = _real_pids(r.stdout)
    return pids[0] if pids else None


def _any_transcription_running() -> bool:
    """Herhangi bir toplantının transkripti sürüyor mu (hangisi olduğu fark etmez)."""
    r = subprocess.run(["pgrep", "-f", "pipeline.py --transcribe"],
                       capture_output=True, text=True)
    return bool(_real_pids(r.stdout))


def _start_transcription(session: Path) -> None:
    """Transkripti arka planda başlatır.

    Aynı toplantı için ikinci bir süreç ASLA başlatılmaz. Bir kez altı kopya birden
    çalıştı: her biri ~3 GB model yükledi, GPU ve bellek için yarıştılar, 50 dakikalık
    bir kayıt 2.5 saatlik tahmine çıktı ve altısı da aynı progress.json'a yazdığı için
    ilerleme göstergesi de anlamsızlaştı.
    """
    if (pid := _transcription_running(session)) is not None:
        E.log(session, "transkript.atlandi", sebep="zaten calisiyor", pid=pid)
        print(f"  Bu toplantı için transkript zaten çalışıyor (pid {pid}), "
              f"ikinci süreç başlatılmadı.")
        return
    meet = Path(__file__).resolve().parent.parent / "bin" / "meet"
    # Toplanmış bir klasör yeniden transkript edilirken log `_work/` içine gider;
    # köke yeni bir process.log açmak toplamayı bozardı.
    plog = work_path(session, "process.log")
    log = open(plog, "wb")
    proc = subprocess.Popen([str(meet), "transcribe", str(session)],
                            stdin=subprocess.DEVNULL,
                            stdout=log, stderr=log, start_new_session=True)
    E.log(session, "transkript.baslatildi", pid=proc.pid)
    print(f"\n  Transkript arka planda başladı (pid {proc.pid}).\n"
          f"  İlerleme: tail -f \"{plog}\"")

    # BAŞLADIĞINI DOĞRULA. İki toplantıda transkript hiç çıkmadı ve bunu fark
    # etmek günler sürdü; sessizce başlamayan bir süreç, hiç denenmemişten
    # ayırt edilemiyordu. Birkaç saniye bekleyip gerçekten ayakta mı diye bak.
    time.sleep(4)
    rc = proc.poll()
    if rc == 0:
        # ÇIKIŞ KODU 0 = BAŞARI. Kısa bir kayıt dört saniyeden önce bitebiliyor;
        # eskiden bu da "TRANSKRİPT BAŞLAMADI" sayılıp hata bildirimi gidiyordu
        # (2026-12-04-1831: 16 sn'lik kayıt, transkript yazılmıştı, alarm çaldı).
        E.log(session, "transkript.erken.bitti", exit=0)
        print("  Transkript birkaç saniyede bitti (kısa kayıt).")
        return
    if rc is not None or _transcription_running(session) is None:
        tail = ""
        try:
            tail = plog.read_text(
                encoding="utf-8", errors="replace").strip().splitlines()[-3:]
            tail = " | ".join(tail)
        except OSError:
            pass
        E.log(session, "transkript.baslamadi", exit=proc.poll(), tail=str(tail)[:300])
        print(f"  ⚠ TRANSKRİPT BAŞLAMADI (çıkış kodu {proc.poll()}). {tail}")
        notify("⚠ Transkript başlamadı", "Menüden 'Transkript Çıkar' ile elle "
               "başlatabilirsin.", subtitle=session.name, level="error",
               open_path=session)


def _assemble_mic(session: Path, parts: list[dict]) -> None:
    """Mikrofon parçalarını mutlak zaman damgalarına göre tek dosyada birleştirir.

    Referans saat sistem kanalının başlangıç epoch'u; her parça kendi ffmpeg logundaki
    epoch'a göre gecikmeyle yerleştirilir, aradaki boşluklar sessizlik olur.
    """
    out = session / "mic.wav"
    live = [p for p in parts if (session / p["file"]).exists()
            and (session / p["file"]).stat().st_size > 1024]
    if not live:
        print("  ⚠ hiçbir mikrofon parçası oluşmadı")
        return
    ref = _stream_epoch(session / "sys.ffmpeg.log")
    delays = []
    for p in live:
        ep = _stream_epoch(session / p["log"])
        d = max(0.0, (ep - ref)) if (ep and ref) else 0.0
        delays.append(int(d * 1000))

    repaired = _repair_f32_parts(session, live, delays)

    if len(live) == 1:
        # Tek parça: gecikme uygulanmadan olduğu gibi mic.wav olur. Yerleşim
        # haritası yine yazılmalı — timeline.py mikrofon kanalının zaman
        # düzeltmesini buradan kuruyor.
        _write_parts_map(session, live, delays, ref, repaired)
        (session / live[0]["file"]).replace(out)
        return

    inputs, filters, labels = [], [], []
    for i, (p, dly) in enumerate(zip(live, delays)):
        inputs += ["-i", str(session / p["file"])]
        filters.append(f"[{i}:a]adelay={dly}|{dly}[a{i}]")
        labels.append(f"[a{i}]")
    fc = ";".join(filters) + ";" + "".join(labels) + \
         f"amix=inputs={len(live)}:normalize=0:dropout_transition=0[out]"

    r = subprocess.run([FFMPEG, "-hide_banner", "-y", *inputs,
                        "-filter_complex", fc, "-map", "[out]",
                        "-c:a", "pcm_s16le", str(out)], capture_output=True, text=True)
    if r.returncode != 0:
        print("  ⚠ parça birleştirme başarısız, ilk parça kullanılıyor:\n" + r.stderr[-800:])
        (session / live[0]["file"]).replace(out)
        return

    print(f"  {len(live)} mikrofon parçası birleştirildi "
          f"(gecikmeler: {', '.join(f'{d/1000:.1f}s' for d in delays)})")
    _write_parts_map(session, live, delays, ref, repaired)
    _cleanup_parts(session, parts, out)


def _repair_f32_parts(session: Path, live: list[dict], delays: list[int]) -> set[str]:
    """float32'yi s16 diye yazılmış parçaları birleştirmeden ÖNCE onarır.

    2026-12-21-1559: guard 5. parçanın iki kat hızlı yazdığını gördü ve kanalı
    yeniden kurdu, ama o parça mic.wav'a 102 sn'lik -16 dBFS gürültü olarak
    girdi (gerçekte 51 sn'lik sessizlikti). Karar `repairmic.part_f32_verdict`
    içinde, `meet repair-mic` ile aynı ilkelerle: emin değilse dokunmaz.
    Orijinal `mic.partNN.f32-as-s16.wav` adıyla kalır; olay günlüğüne yazılır.
    Döner: onarılan parça dosyalarının adları (zaman haritası için).
    """
    from common import load_config
    if not load_config().get("post_process", {}).get("repair_f32_parts", True):
        return set()
    try:
        import repairmic as RM
    except Exception as exc:  # noqa: BLE001 — numpy yoksa birleştirme yine sürsün
        print(f"  ⚠ parça onarımı denetlenemedi: {exc}")
        return set()
    try:
        sys_end = _dur(session / "sys.wav")
    except Exception:  # noqa: BLE001
        sys_end = 0.0
    done: set[str] = set()
    for i, p in enumerate(live):
        start = delays[i] / 1000.0
        end = delays[i + 1] / 1000.0 if i + 1 < len(delays) else sys_end
        f = session / p["file"]
        try:
            v = RM.part_f32_verdict(f, end - start)
        except Exception as exc:  # noqa: BLE001
            print(f"  ⚠ {p['file']} denetlenemedi: {exc}")
            continue
        if not v.get("repairable"):
            continue
        try:
            orig = RM.convert_part(f, v)
        except Exception as exc:  # noqa: BLE001
            print(f"  ⚠ {p['file']} onarılamadı, olduğu gibi kullanılıyor: {exc}")
            continue
        done.add(p["file"])
        E.log(session, "mikrofon.parca.onarildi", parca=p["file"], orijinal=orig.name,
              dilim_s=v["slot_s"], s16_s=v["s16_s"], f32_s=v["f32_s"],
              hiza=v["f32"]["align"], sesli_blok=v["f32"]["loud"],
              konusma_blok=v["f32"]["speechlike"])
        print(f"  {p['file']}: float32 s16 diye yazılmıştı — onarıldı "
              f"({v['s16_s']:.1f} → {v['f32_s']:.1f} sn, dilim {v['slot_s']:.1f} sn; "
              f"orijinal {orig.name})")
    return done


def _write_parts_map(session: Path, live: list[dict], delays: list[int],
                     ref: float | None, repaired: set[str] | None = None) -> None:
    """Parçaların mic.wav içindeki yerleşimini kalıcı olarak yaz.

    `timeline.py` mikrofon kanalının zaman haritasını bu yerleşimden kuruyor.
    Parça loglarından yeniden türetmek yetmiyor: `meet audit --fix` eski/büyük
    logları siliyor ve geriye tek bir parça logu kalınca harita sessizce yanlış
    çıkıyor (ölçüldü: 17 parçalı bir kayıtta mic haritası 63 dakika kaydı).
    """
    try:
        (session / "mic.parts.json").write_text(json.dumps({
            "ref_epoch": ref,
            "parts": [{"file": p["file"], "log": p["log"],
                       "delay_s": round(d / 1000.0, 3),
                       "dur_s": round(_dur(session / p["file"]), 3),
                       # onarılan parçanın logundaki size= baytları 4 baytlık
                       # float32 örnekleri sayıyor (timeline.py bunu okur)
                       **({"log_bytes_per_sample": 4}
                          if p["file"] in (repaired or ()) else {})}
                      for p, d in zip(live, delays)],
        }, indent=2), encoding="utf-8")
    except OSError as exc:  # noqa: BLE001
        print(f"  ⚠ parça haritası yazılamadı: {exc}")


def _cleanup_parts(session: Path, parts: list[dict], merged: Path) -> None:
    """Birleştirme doğrulandıysa parçaları sil.

    Parçalar birikiyordu: 30 toplantıda 203 dosya / 2.7 GB, hepsi mic.wav'ın içinde
    zaten var olan sesin kopyası. Silmeden önce birleşik dosyanın parçaların toplam
    süresini kapsadığını doğruluyoruz — kapsamıyorsa dokunmuyoruz, çünkü o durumda
    parçalar tek kurtarma yolu.
    """
    from common import load_config
    if not load_config().get("post_process", {}).get("delete_mic_parts", True):
        return
    try:
        psum = sum(_dur(session / p["file"]) for p in parts
                   if (session / p["file"]).exists())
        if _dur(merged) < psum - 5:
            print("  ⚠ birleşik dosya parçalardan kısa — parçalar SİLİNMEDİ")
            return
        # YALNIZCA SES SİLİNİR, LOGLAR KALIR. Parça logları zaman ekseni
        # düzeltmesinin kaynağı (timeline.py, `size=`/`time=` çiftleri) ve
        # transkript bu fonksiyondan SONRA çalışıyor. Eskiden loglar da burada
        # siliniyordu; timeline "parça logları eksik" deyip mikrofon haritasını
        # kurmuyor, tek kanal düzeltilmediği için hiçbiri düzeltilmiyordu.
        # Ölçüldü: 2026-10-22'den 2026-12-16'ya 89 transkriptin 75'inde düzeltme
        # bu yüzden UYGULANMADI. Loglar küçük (40 dk'lık parça ≈ 0,4 MB); yer
        # kaplayan wav'lar. Büyük logları `meet audit`, harita yazıldıktan sonra
        # temizliyor.
        freed = 0
        for p in parts:
            f = session / p["file"]
            if f.exists():
                freed += f.stat().st_size
                f.unlink()
        if freed:
            print(f"  {len(parts)} parça sesi silindi ({freed/1e6:.0f} MB); "
                  f"loglar zaman haritası için tutuldu")
    except OSError as exc:
        print(f"  ⚠ parça temizliği yapılamadı: {exc}")


# ==========================================================================
# durum / cihazlar
# ==========================================================================

def cmd_status() -> None:
    st = read_state()
    if st is None:
        print("Kayıt yok.")
        return
    if not (_alive(st["sys"]["pid"]) or _alive(st["mic"]["pid"])):
        write_state(None)
        print("Kayıt yok (süreçler ölmüş, durum temizlendi).")
        return
    el = dt.datetime.now() - dt.datetime.fromisoformat(st["started_at"])
    s = int(el.total_seconds())
    print(f"● Kayıt sürüyor — {s//60} dk {s%60} sn\n"
          f"  {st['session_dir']}\n"
          f"  mikrofon: {st['mic']['device']} (parça {st['mic']['part']})\n"
          f"  sistem  : {st['sys']['device']}\n"
          f"  çıkış   : {audiodev.current_output() if audiodev.available() else '?'}")


def cmd_lang(code: str | None) -> None:
    """Kayıt sırasında dil işareti koyar: meet lang en / tr / auto

    Kaydı BÖLMEZ. Sadece toplantı klasörüne zaman damgalı bir işaret yazar; transkript
    aşaması o andan sonraki konuşma pencerelerini bu dille çözer. Aynı ses dosyası,
    farklı aralıklar farklı dil.
    """
    st = read_state()
    if st is None:
        die("Aktif kayıt yok. Dil işareti sadece kayıt sürerken konabilir.\n"
            "  Kayıt bittiyse: config.yaml -> transcribe.language ayarla ya da\n"
            "  meet transcribe --language en \"<klasör>\" çalıştır.")
    if not code:
        die("kullanım: meet lang {tr|en|auto}")
    code = code.lower()

    session = Path(st["session_dir"])
    started = dt.datetime.fromisoformat(st["started_at"])
    t = (dt.datetime.now() - started).total_seconds()

    f = session / "lang_markers.json"
    marks = json.loads(f.read_text()) if f.exists() else []
    if code == "auto":
        marks = [m for m in marks if m["t"] < t - 0.5]
        marks.append({"t": round(t, 2), "lang": None})
        marks = [m for m in marks if m["lang"]]
        f.write_text(json.dumps(marks, indent=2))
        print(f"  [{int(t)//60}:{int(t)%60:02d}] dil işaretleri kaldırıldı, "
              f"otomatik algılamaya dönüldü")
        return

    marks.append({"t": round(t, 2), "lang": code})
    f.write_text(json.dumps(marks, indent=2))
    print(f"  [{int(t)//60}:{int(t)%60:02d}] dil işareti kondu: {code}\n"
          f"  Bu andan sonraki konuşma {code} olarak çözülecek. Kayıt kesilmedi.")


def cmd_devices() -> None:
    cfg = load_config()
    print("Ses GİRİŞ cihazları (avfoundation):\n")
    for idx, name in list_audio_devices():
        ch = probe_channels(idx, cfg["audio"]["sample_rate"])
        print(f"  [{idx}] {name}  ({ch} kanal)" if ch else f"  [{idx}] {name}")
    if audiodev.available():
        print("\nSes ÇIKIŞ cihazları:\n")
        cur = audiodev.current_output()
        for name in audiodev.list_outputs():
            print(f"  {'●' if name == cur else ' '} {name}")
        target, why = audiodev.pick_output_profile(cfg)
        print(f"\nKayıt sırasında kullanılacak çıkış: {target or 'BELİRLENEMEDİ'}  ({why})")
        idle, iwhy = audiodev.idle_output(cfg, cur)
        print(f"Kayıt bitince dönülecek çıkış  : {idle or 'BELİRLENEMEDİ'}  ({iwhy})")
    prio = cfg["audio"].get("mic_priority") or []
    print(f"\nMikrofon önceliği: {' > '.join(prio)}")
    try:
        name, idx = _pick_mic(cfg)
        print(f"Şu an seçilecek: [{idx}] {name}")
    except SystemExit:
        print("Şu an seçilecek: HİÇBİRİ BAĞLI DEĞİL")


def _start_from_args(args: list[str]) -> None:
    """`start [başlık] [--for <dk>]` — başlık isteğe bağlı, sıra önemsiz."""
    rest, limit = [], None
    i = 1
    while i < len(args):
        a = args[i]
        if a in ("--for", "--sure", "--süre"):
            if i + 1 >= len(args):
                die("--for için dakika ver (örn: --for 30)")
            try:
                limit = float(args[i + 1])
            except ValueError:
                die(f"--for sayı bekliyor, '{args[i + 1]}' geldi")
            i += 2
            continue
        rest.append(a)
        i += 1
    cmd_start(rest[0] if rest else None, limit)


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args:
        die("kullanım: record.py {start|stop|status|devices|guard|lang|limit|snooze} [başlık]")
    {"start": lambda: _start_from_args(args),
     "stop": lambda: cmd_stop(args[1] if len(args) > 1 else None),
     "status": cmd_status, "devices": cmd_devices,
     "guard": cmd_guard,
     "lang": lambda: cmd_lang(args[1] if len(args) > 1 else None),
     "limit": lambda: cmd_limit(args[1] if len(args) > 1 else None),
     "snooze": lambda: cmd_snooze(args[1] if len(args) > 1 else None),
     }.get(args[0], lambda: die(f"bilinmeyen komut: {args[0]}"))()
