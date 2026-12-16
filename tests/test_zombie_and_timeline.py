"""Rotasyonda 23 saniyelik mikrofon kaybı, ve hiç uygulanmayan zaman düzeltmesi.

İkisi de 2026-12-02…16 arasındaki 40 toplantının loglarından ölçüldü.

1. ZOMBİ. Guard'ın başlattığı mikrofon ffmpeg'i SIGINT'le hemen ölüyor ama guard
   onu `wait` etmediği için zombi kalıyor; `os.kill(pid, 0)` zombi için de
   başarılı döndüğünden `_stop_pid` onu canlı sanıp 15 + 5 + 3 sn bekliyordu.
   29 toplantının ilk rotasyonu 0,4 sn, sonraki 356 rotasyon 23,3–24,2 sn boşluk
   bıraktı: mikrofonun 2 sa 19 dk'sı kaydedilmedi.
2. ZAMAN EKSENİ. Durdurma, parça wav'larıyla birlikte parça LOGLARINI da
   siliyordu; transkript sonra çalıştığında mikrofon haritası kurulamıyor ve
   tek kanal düzeltilmediği için hiçbiri düzeltilmiyordu (89 transkriptin 75'i).

Negatif testler önce: BAŞKA bir sürecin pid'i asla "öldü" sayılmamalı, SIGINT'i
yutan bir süreç yine öldürülmeli, logu gerçekten olmayan eski bir kayıt yine
DÜZELTİLMEDEN bırakılmalı, ve transkript gerçekten başlamadıysa alarm YİNE çalmalı.
"""
import io
import json
import os
import struct
import subprocess
import sys
import tempfile
import time
import wave
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import record as R  # noqa: E402
import timeline as TL  # noqa: E402


def check(label: str, got, want) -> bool:
    ok = got == want
    print(f"  {'✓' if ok else '✗'}  {label}"
          + ("" if ok else f"   (={got!r}, beklenen {want!r})"))
    return ok


# --------------------------------------------------------------------------
# 1. zombi
# --------------------------------------------------------------------------

def test_alive_negative() -> bool:
    ok = True
    # ÖNCE NEGATİF: çocuğumuz olmayan canlı bir süreç canlı kalmalı.
    ok &= check("çocuğumuz olmayan canlı süreç (ebeveyn) canlı sayılıyor",
                R._alive(os.getppid()), True)
    ok &= check("kendi sürecimiz canlı sayılıyor", R._alive(os.getpid()), True)
    ok &= check("pid None → canlı değil", R._alive(None), False)
    # Yaşayan çocuk WNOHANG ile toplanmamalı, canlı kalmalı.
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                         start_new_session=True)
    try:
        ok &= check("yaşayan çocuk canlı sayılıyor", R._alive(p.pid), True)
        ok &= check("…ve ikinci soruşta da (yanlışlıkla toplanmadı)",
                    R._alive(p.pid), True)
    finally:
        p.kill()
        p.wait()
    return ok


def test_zombie_is_dead() -> bool:
    ok = True
    # Guard'ın yaptığı gibi: başlat, Popen nesnesini bekleme.
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                         start_new_session=True)
    pid = p.pid
    time.sleep(0.3)
    buf = io.StringIO()
    t0 = time.time()
    with redirect_stdout(buf):
        dead = R._stop_pid(pid)          # SIGINT → python KeyboardInterrupt ile ölür
    took = time.time() - t0
    ok &= check("ölen çocuk durdurulmuş sayılıyor", dead, True)
    ok &= check(f"beklemeden döndü ({took:.1f} sn < 2 sn; eskiden 23 sn)",
                took < 2.0, True)
    ok &= check("'SIGKILL'den sonra da hayatta' yalanı yazılmadı",
                "hayatta" in buf.getvalue(), False)
    try:
        p.wait(timeout=1)               # Popen zaten toplanmış olabilir: hata vermemeli
    except Exception as exc:            # noqa: BLE001
        ok &= check(f"Popen.wait sonrası istisna yok ({exc!r})", False, True)
    return ok


def test_stubborn_still_killed() -> bool:
    """SIGINT ve SIGTERM'i yutan süreç YİNE öldürülmeli (9 günlük hayaletler)."""
    ok = True
    code = ("import signal,time;"
            "signal.signal(signal.SIGINT,signal.SIG_IGN);"
            "signal.signal(signal.SIGTERM,signal.SIG_IGN);"
            "time.sleep(60)")
    p = subprocess.Popen([sys.executable, "-c", code], start_new_session=True)
    time.sleep(0.5)
    buf = io.StringIO()
    with redirect_stdout(buf):
        dead = R._stop_pid(p.pid, wait=1.0)
    ok &= check("sinyal yutan süreç sonunda öldü", dead, True)
    ok &= check("SIGKILL'e gerçekten gidildi", "SIGKILL" in buf.getvalue(), True)
    ok &= check("öldükten sonra 'hayatta' denmedi", "hayatta" in buf.getvalue(), False)
    return ok


# --------------------------------------------------------------------------
# 2. parça logları ve zaman ekseni
# --------------------------------------------------------------------------

def _wav(path: Path, seconds: float, sr: int = 16000) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(struct.pack("<h", 0) * int(seconds * sr))


def _log(path: Path, start: float, secs: int) -> None:
    lines = [f"Input #0, avfoundation, from ':1':\n  Duration: N/A, start: {start:.6f}\n"]
    for t in range(1, secs + 1):
        kib = t * 32000 // 1024
        lines.append(f"size=  {kib}KiB time=00:00:{t:02d}.00 bitrate= 256.0kbits/s\r")
    path.write_text("".join(lines), encoding="utf-8")


def _wav_dur(path: Path) -> float:
    try:
        with wave.open(str(path)) as w:
            return w.getnframes() / w.getframerate()
    except (OSError, wave.Error):
        return 0.0


def test_cleanup_keeps_logs() -> bool:
    saved = R._dur
    R._dur = _wav_dur                 # ffprobe'a bağlı kalmasın
    try:
        return _cleanup_cases()
    finally:
        R._dur = saved


def _cleanup_cases() -> bool:
    ok = True
    s = Path(tempfile.mkdtemp())
    parts = []
    for i, (delay, dur) in enumerate([(0.0, 20), (20.4, 20)], start=1):
        f, lg = f"mic.part{i:02d}.wav", f"mic.part{i:02d}.log"
        _wav(s / f, dur)
        _log(s / lg, 1000.0 + delay, dur)
        parts.append({"file": f, "log": lg, "delay_s": delay, "dur_s": dur})
    _wav(s / "mic.wav", 40.4)
    (s / "mic.parts.json").write_text(json.dumps({"parts": parts}), encoding="utf-8")
    with redirect_stdout(io.StringIO()):
        R._cleanup_parts(s, [{"file": p["file"], "log": p["log"]} for p in parts],
                         s / "mic.wav")
    ok &= check("parça wav'ları silindi", any(s.glob("mic.part*.wav")), False)
    ok &= check("parça logları KALDI", len(list(s.glob("mic.part*.log"))), 2)
    _, complete = TL.mic_parts(s)
    ok &= check("zaman haritası için parça listesi tam", complete, True)

    # NEGATİF: birleşik dosya kısaysa hiçbir şey silinmez (tek kurtarma yolu).
    s2 = Path(tempfile.mkdtemp())
    _wav(s2 / "mic.part01.wav", 30)
    _log(s2 / "mic.part01.log", 1000.0, 30)
    _wav(s2 / "mic.wav", 10)
    with redirect_stdout(io.StringIO()):
        R._cleanup_parts(s2, [{"file": "mic.part01.wav", "log": "mic.part01.log"}],
                         s2 / "mic.wav")
    ok &= check("birleşik dosya kısaysa parça silinmedi",
                (s2 / "mic.part01.wav").exists(), True)
    return ok


def test_old_recording_left_alone() -> bool:
    """NEGATİF: logları gerçekten silinmiş eski bir kayıt YİNE düzeltilmemeli."""
    s = Path(tempfile.mkdtemp())
    (s / "mic.parts.json").write_text(json.dumps({"parts": [
        {"file": "mic.part01.wav", "log": "mic.part01.log", "delay_s": 0.0},
        {"file": "mic.part02.wav", "log": "mic.part02.log", "delay_s": 300.0},
    ]}), encoding="utf-8")
    _log(s / "mic.part02.log", 1300.0, 10)          # part01.log yok
    _, complete = TL.mic_parts(s)
    return check("eksik logla parça listesi 'tam' sayılmıyor", complete, False)


def test_audit_requires_both_maps() -> bool:
    txt = (ROOT / "bin" / "audit.sh").read_text(encoding="utf-8")
    return check("audit, iki harita yoksa logu silinecekler arasına almıyor",
                 "'mic' in m and 'sys' in m" in txt, True)


# --------------------------------------------------------------------------
# 3. transkript başlatma doğrulaması
# --------------------------------------------------------------------------

class _FakeProc:
    def __init__(self, rc):
        self.pid = 4242
        self._rc = rc

    def poll(self):
        return self._rc


def _run_start(rc) -> list[str]:
    s = Path(tempfile.mkdtemp())
    alarms: list[str] = []
    saved = (R.subprocess.Popen, R.time.sleep, R._transcription_running, R.notify)
    calls = {"n": 0}

    def running(_s):
        calls["n"] += 1
        return None                  # ilk kontrol (önce): çalışan yok

    R.subprocess.Popen = lambda *a, **k: _FakeProc(rc)
    R.time.sleep = lambda *_a: None
    R._transcription_running = running
    R.notify = lambda title, *a, **k: alarms.append(title)
    try:
        with redirect_stdout(io.StringIO()):
            R._start_transcription(s)
    finally:
        R.subprocess.Popen, R.time.sleep, R._transcription_running, R.notify = saved
    return alarms


def test_exit_zero_not_alarm() -> bool:
    ok = True
    ok &= check("çıkış kodu 0 (hızlı biten kısa kayıt) alarm DEĞİL",
                any("BAŞLAMADI" in a or "başlamadı" in a for a in _run_start(0)), False)
    # NEGATİF: gerçek hata alarmı susturulmamalı.
    ok &= check("çıkış kodu 1 hâlâ 'Transkript başlamadı' alarmı",
                any("başlamadı" in a for a in _run_start(1)), True)
    return ok


# --------------------------------------------------------------------------
# 4. yakalama açığı
# --------------------------------------------------------------------------

def test_capture_deficit() -> bool:
    ok = True
    s = Path(tempfile.mkdtemp())
    log = s / "sys.ffmpeg.log"
    log.write_text("Output #0, wav:\n    ISFT : Lavf63.16.100\n"
                   "size=  1000KiB time=00:01:40.00 bitrate=\r", encoding="utf-8")
    pct, lavf = R._capture_deficit(s, 94.0)
    ok &= check("açık yüzdesi (100 sn duvar, 94 sn dosya → %6)", pct, 6.0)
    ok &= check("ffmpeg sürümü okundu", lavf, "Lavf63.16.100")
    ok &= check("log yoksa uydurmaz", R._capture_deficit(Path(tempfile.mkdtemp()), 90.0),
                (None, None))
    log.write_text("size=  10KiB time=00:00:05.00 bitrate=\r", encoding="utf-8")
    ok &= check("30 sn'den kısa kayıtta oran verilmez", R._capture_deficit(s, 4.0)[0], None)
    return ok


def main() -> int:
    print("canlı süreç yanlışlıkla 'öldü' sayılmıyor:")
    ok = test_alive_negative()
    print("\nzombi beklenmiyor:")
    ok &= test_zombie_is_dead()
    print("\ninatçı süreç yine öldürülüyor:")
    ok &= test_stubborn_still_killed()
    print("\nparça logları zaman haritası için kalıyor:")
    ok &= test_cleanup_keeps_logs()
    ok &= test_old_recording_left_alone()
    ok &= test_audit_requires_both_maps()
    print("\ntranskript başlatma doğrulaması:")
    ok &= test_exit_zero_not_alarm()
    print("\nyakalama açığı:")
    ok &= test_capture_deficit()
    print("\nSONUÇ: " + ("hepsi geçti" if ok else "BAŞARISIZ"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
