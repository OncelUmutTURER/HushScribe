"""Ses cihazı yönetimi: varsayılan çıkışı okumak/değiştirmek, cihaz varlığını sorgulamak.

Kayıt sırasında sistem çıkışının doğru Multi-Output cihazında kalmasını sağlar.
Bluetooth kulaklık bağlanınca macOS varsayılan çıkışı ona çeviriyor; bu Multi-Output
zincirini kırıp BlackHole'a giden kolu kesiyor ve loopback kaydı sessizliğe düşüyor.
"""
from __future__ import annotations

import json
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


# --------------------------------------------------------------------------
# çıkış cihazlarını SINIFLAMA — adla değil, cihazın kendi kimliğiyle
# --------------------------------------------------------------------------
#
# NEDEN AD DEĞİL. Kayıt bitince dönülecek cihaz eskiden "kayıt öncesi neyse o"
# ya da config'teki bir ad listesiydi. Ölçüldü (2026-12-21, 70 durdurma):
#   · 2026-12-17-1618'de kayıt öncesi çıkış "Microsoft Teams Audio" idi — Teams'in
#     kendi SANAL cihazı. Durdurma oraya "geri döndü", 6 sn sonra çıkış yeniden
#     "Meeting Output BT" oldu ve 19:30'daki bir sonraki kayda kadar orada kaldı.
#   · `idle_output_priority` listesindeki hoparlör adı hiçbir durdurmada
#     eşleşmedi: listeye üretici adıyla yazılmıştı, macOS cihazı üreticisiz
#     adıyla gösteriyor. Ad yazmak, başka makinede hiç çalışmamak demek.
# Sınıf, CoreAudio'nun söylediği taşıma türünden (system_profiler, ölçüldü
# 0,14–0,22 sn) ve cihaz UID'sinden (SwitchAudioSource -f json, ~0,08 sn) gelir.

MULTI, VIRTUAL, BUILTIN, REAL, UNKNOWN = "multi", "virtual", "builtin", "real", "unknown"

# macOS'un Audio MIDI Setup'ta yarattığı Multi-Output ve Aggregate cihazların
# UID öneki (ölçüldü: "~:AMS2_StackedOutput:0" / ":1").
_AMS_PREFIX = "~:AMS2_"
# Apple Silicon Mac'lerde dahili hoparlörün UID'si (ölçüldü: "MacBook Pro
# Speakers" → "BuiltInSpeakerDevice"). Ad yerelleştirilir, UID değişmez.
BUILTIN_SPEAKER_UID = "BuiltInSpeakerDevice"
PROFILER = "/usr/sbin/system_profiler"


def _decode_json_lines(text: str) -> list[dict]:
    """SwitchAudioSource -f json satır satır nesne basar; araya ne girerse girsin."""
    dec, i, out = json.JSONDecoder(), 0, []
    while True:
        j = text.find("{", i)
        if j < 0:
            return out
        try:
            obj, i = dec.raw_decode(text, j)
        except ValueError:
            i = j + 1
            continue
        if isinstance(obj, dict):
            out.append(obj)


def _outputs_json() -> list[dict] | None:
    """[{name, uid}] ya da liste OKUNAMADIYSA None."""
    out = _run([SWITCH, "-a", "-t", "output", "-f", "json"])
    if out is None:
        return None
    return [{"name": (d.get("name") or "").strip(), "uid": d.get("uid") or ""}
            for d in _decode_json_lines(out) if d.get("name")]


def _transports() -> dict[str, str]:
    """{cihaz adı (küçük harf): coreaudio taşıma türü}. Okunamazsa boş sözlük."""
    try:
        r = subprocess.run([PROFILER, "SPAudioDataType", "-json"],
                           capture_output=True, text=True, timeout=TIMEOUT)
        data = json.loads(r.stdout) if r.returncode == 0 else {}
    except (subprocess.TimeoutExpired, OSError, ValueError):
        return {}
    res = {}
    for grp in data.get("SPAudioDataType") or []:
        for it in grp.get("_items") or []:
            name, tr = it.get("_name"), it.get("coreaudio_device_transport")
            if name and tr:
                res[name.strip().lower()] = tr
    return res


def classify(dev: dict, transport: str | None, managed: set[str]) -> str:
    """Bir çıkış cihazının sınıfı. Ada bakan tek kural config'teki Multi-Output'lar."""
    name, uid = dev.get("name", "").lower(), dev.get("uid", "")
    if name in managed or uid.startswith(_AMS_PREFIX) \
            or transport == "coreaudio_device_type_aggregate":
        return MULTI
    if transport == "coreaudio_device_type_virtual":
        return VIRTUAL
    if uid == BUILTIN_SPEAKER_UID or transport == "coreaudio_device_type_builtin":
        return BUILTIN
    if transport and transport != "coreaudio_device_type_unknown":
        return REAL
    # Taşıma türü okunamadı ya da "unknown" (Multi-Output'lar böyle görünüyor).
    return UNKNOWN


def output_inventory(cfg: dict) -> list[dict] | None:
    """Bağlı çıkışlar ve sınıfları, SwitchAudioSource'un sırasıyla. Okunamazsa None."""
    devs = _outputs_json()
    if devs is None:
        return None
    tr = _transports()
    managed = managed_outputs(cfg)
    for d in devs:
        d["transport"] = tr.get(d["name"].lower())
        d["class"] = classify(d, d["transport"], managed)
    return devs


def is_ours(cfg: dict, name: str | None, inv: list[dict] | None = None) -> bool:
    """Bu çıkış bizim kayıt için seçtiğimiz türden mi (Multi-Output/Aggregate)?

    Kayıt bitince yalnızca böyle bir cihazdan geri dönülür. Kullanıcının ya da
    macOS'un seçtiği gerçek bir cihaz ASLA ezilmez.
    """
    if not name:
        return False
    if name.lower() in managed_outputs(cfg):
        return True
    for d in inv if inv is not None else (_outputs_json() or []):
        if d["name"].lower() == name.lower():
            return d.get("uid", "").startswith(_AMS_PREFIX) or d.get("class") == MULTI
    return False


def idle_output(cfg: dict, prev: str | None,
                inv: list[dict] | None = None) -> tuple[str | None, str]:
    """Kayıt bitince dönülecek çıkış: (cihaz adı ya da None, gerekçe).

    Sıra, hiçbir cihaz adı yazmadan:
      1. kayıttan önceki çıkış — hâlâ bağlıysa ve gerçek bir cihazsa
         (Multi-Output ya da sanal cihaz DEĞİLSE: Teams Audio, BlackHole …)
      2. config'te `idle_output_priority` verilmişse, oradaki ilk bağlı gerçek cihaz
      3. dahili hoparlör (UID ya da taşıma türü "builtin")
      4. bağlı ilk gerçek cihaz
    Cihaz listesi okunamazsa None: bilmediğimiz bir duruma tahminle geçmiyoruz.

    NEDEN ÖNCEKİ CİHAZ KÖRÜ KÖRÜNE DEĞİL: kayıt öncesi Multi-Output'ta takılı
    kalınmışsa "geri dönmek" orada kalmak demekti (cırcır dişlisi). Teams'in
    sanal cihazına dönmek de 2026-12-17'de çıkışı Multi-Output'a geri bıraktı.
    """
    if inv is None:
        inv = output_inventory(cfg)
    if inv is None:
        return None, "çıkış cihazları okunamadı"
    by = {d["name"].lower(): d for d in inv}
    ok = (BUILTIN, REAL, UNKNOWN)

    p = by.get((prev or "").lower())
    if p and p["class"] in ok:
        return p["name"], "önceki cihaz"
    if not prev:
        why = "önceki cihaz bilinmiyor"
    elif not p:
        why = f"'{prev}' artık bağlı değil"
    elif p["class"] == MULTI:
        why = f"önceki cihaz '{prev}' bir Multi-Output"
    else:
        why = f"önceki cihaz '{prev}' sanal bir cihaz"

    for name in cfg.get("audio", {}).get("idle_output_priority") or []:
        d = by.get(str(name).lower())
        if d and d["class"] in (BUILTIN, REAL):
            return d["name"], why + ", listedeki cihaz"
    spk = [d for d in inv if d["class"] == BUILTIN]
    spk.sort(key=lambda d: d.get("uid") != BUILTIN_SPEAKER_UID)
    if spk:
        return spk[0]["name"], why + ", dahili hoparlör"
    for d in inv:
        if d["class"] == REAL:
            return d["name"], why + ", dahili hoparlör yok"
    return None, why + ", dönülecek gerçek bir cihaz yok"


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
