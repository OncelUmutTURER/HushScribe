"""Ses cihazı yönetimi: varsayılan çıkışı okumak/değiştirmek, cihaz varlığını sorgulamak.

Kayıt sırasında sistem çıkışının doğru Multi-Output cihazında kalmasını sağlar.
Bluetooth kulaklık bağlanınca macOS varsayılan çıkışı ona çeviriyor; bu Multi-Output
zincirini kırıp BlackHole'a giden kolu kesiyor ve loopback kaydı sessizliğe düşüyor.
"""
from __future__ import annotations

import shutil
import subprocess

SWITCH = shutil.which("SwitchAudioSource") or "/opt/homebrew/bin/SwitchAudioSource"

# HER ÇAĞRIDA ZAMAN AŞIMI. SwitchAudioSource CoreAudio'ya soruyor; CoreAudio
# takılırsa süresiz bekler. Bu fonksiyonlar menü çubuğunun ana iş parçacığından
# da çağrılıyordu ve orada süresiz bekleyen tek bir çağrı MENÜYÜ TAMAMEN
# DONDURUR — yani kullanıcı kaydı durduramaz. 2026-12-11'de kullanıcı tam olarak
# bunu yaşadı: menüden durdurma ve duraklatma denemelerinin HİÇBİRİ diske iz
# bırakmadı (ne stop.log'a ikinci blok, ne duraklatma dosyası), kaydı sonunda
# arka plan izleyici iş parçacığı durdurdu. Ana iş parçacığının asılı kaldığına
# dair kanıt bu; kesin tetikleyici kaydedilmediği için KANITLANMADI.
TIMEOUT = 4.0


def _run(args: list[str]) -> str | None:
    """SwitchAudioSource çağrısı; takılırsa None döner, ASLA süresiz beklemez."""
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=TIMEOUT)
    except (subprocess.TimeoutExpired, OSError):
        return None
    return r.stdout if r.returncode == 0 else None


def available() -> bool:
    return shutil.which(SWITCH) is not None or SWITCH.startswith("/opt")


def current_output() -> str | None:
    out = _run([SWITCH, "-c", "-t", "output"])
    return (out.strip() or None) if out is not None else None


def list_outputs() -> list[str]:
    out = _run([SWITCH, "-a", "-t", "output"])
    return [l.strip() for l in out.splitlines() if l.strip()] if out else []


def set_output(name: str) -> bool:
    return _run([SWITCH, "-s", name, "-t", "output"]) is not None


def input_exists(name: str) -> bool:
    return input_present(name) is True


def input_present(name: str) -> bool | None:
    """True/False, ya da cihaz listesi OKUNAMADIYSA None.

    Üçüncü durum şart: `_check_mic_gone` "cihaz kayboldu" diye kaydı
    durduruyor. Zaman aşımına uğramış bir sorguyu "cihaz yok" saymak, CoreAudio
    bir süre yanıt vermediğinde sağlam bir kaydı kesmek demektir.
    """
    out = _run([SWITCH, "-a", "-t", "input"])
    if out is None:
        return None
    return any(name.lower() == l.strip().lower() for l in out.splitlines())


def managed_outputs(cfg: dict) -> set[str]:
    """config'te tanımlı Multi-Output adları (küçük harf)."""
    return {(p.get("output") or "").lower()
            for p in (cfg["audio"].get("output_profiles") or []) if p.get("output")}


def sane_idle_output(cfg: dict, candidate: str | None) -> tuple[str | None, str]:
    """Toplantı dışında kalınacak çıkış cihazını seçer.

    NEDEN VAR: `cmd_start` kaydın öncesindeki cihazı `prev_output` diye saklıyor,
    `cmd_stop` da ona geri dönüyordu. Ama bir kez Multi-Output'ta takılı kalındığında
    (temiz durmayan kayıt, çökme, ya da guard'ın çıkışı zorlaması) bir sonraki kayıt
    `prev_output = "Meeting Output SPK"` diye kaydediyor ve bitince oraya "geri
    dönüyor". Cırcır dişlisi gibi: bir kere takıldı mı bir daha kendiliğinden
    çıkamıyor. Kullanıcının "toplantılar bitince ses cihazım hep multi-output'ta
    oluyor" gözleminin sebebi tam olarak bu.

    Çözüm: aday bir Multi-Output ise ya da artık mevcut değilse, `idle_output_priority`
    listesindeki ilk BAĞLI cihaza dön.
    """
    outs = list_outputs()
    lower = {o.lower(): o for o in outs}
    managed = managed_outputs(cfg)

    if candidate and candidate.lower() in lower and candidate.lower() not in managed:
        return lower[candidate.lower()], "önceki cihaz"

    why = "önceki cihaz Multi-Output'tu" if (candidate and candidate.lower() in managed) \
        else (f"'{candidate}' artık bağlı değil" if candidate else "önceki cihaz bilinmiyor")

    for name in cfg["audio"].get("idle_output_priority") or []:
        if name.lower() in lower and name.lower() not in managed:
            return lower[name.lower()], why
    for o in outs:                      # son çare: Multi-Output olmayan ilk cihaz
        if o.lower() not in managed:
            return o, why + ", listedekilerin hiçbiri bağlı değil"
    return None, why + ", uygun cihaz bulunamadı"


def pick_output_profile(cfg: dict) -> tuple[str | None, str]:
    """Bağlı cihazlara göre hangi Multi-Output kullanılmalı.

    Dönen: (cihaz adı ya da None, gerekçe)
    """
    profiles = cfg["audio"].get("output_profiles") or []
    outs = {o.lower() for o in list_outputs()}
    for p in profiles:
        need = p.get("match_input")
        if need and not input_exists(need):
            continue
        target = p.get("output")
        if target and target.lower() in outs:
            return target, (f"{need} bağlı" if need else "varsayılan profil")
        if target:
            return None, (f"'{target}' adlı çıkış cihazı yok — Audio MIDI Setup'ta "
                          f"oluşturman gerekiyor")
    return None, "eşleşen çıkış profili yok"
