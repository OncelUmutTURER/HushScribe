"""Kayıt bitince sistem çıkışının geri alınması — önce DOKUNULMAMASI gerekenler.

Gerçek vaka (2026-12-17-1618-auto): kayıt öncesi çıkış Teams'in sanal cihazı
"Microsoft Teams Audio" idi. Durdurma oraya "geri döndü"; 6 sn sonra çıkış
yeniden "Meeting Output BT" oldu ve iki saat sonraki kayda kadar orada kaldı.
Kullanıcı genelde hoparlörünü elle geri seçiyordu.

Kurallar (cihaz adı yazmadan):
  1. kayıt öncesi çıkış — hâlâ bağlıysa ve gerçek bir cihazsa
  2. yoksa dahili hoparlör (UID / taşıma türüyle bulunur, adıyla değil)
ve asla:
  · kayıt sürerken çıkışa dokunma
  · kullanıcının (ya da macOS'un) seçtiği gerçek bir cihazı ezme
  · çıkış ya da cihaz listesi okunamazken tahminle değiştirme
  · geri çeviren bir uygulamayla sonsuza kadar kavga etme

Cihaz adları ve UID'ler 2026-12-21'de gerçek bir Mac'ten ölçülenlerle aynı
biçimde; marka adları genel adlarla değiştirildi.
"""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import audiodev  # noqa: E402
import restoreout  # noqa: E402

CFG = {"audio": {"output_profiles": [
    {"match_input": "Bluetooth Headset", "output": "Meeting Output BT"},
    {"match_input": None, "output": "Meeting Output SPK"}]}}

V, B, U = ("coreaudio_device_type_virtual", "coreaudio_device_type_builtin",
           "coreaudio_device_type_unknown")
DEVICES = [  # (ad, uid, taşıma türü) — SwitchAudioSource + system_profiler biçimi
    ("Studio Monitor", "4C2D6374-0000-0000-2B21-010380772278_00000030",
     "coreaudio_device_type_hdmi"),
    ("USB Speaker", "AppleUSBAudioEngine:Vendor:USB Speaker:100000:2",
     "coreaudio_device_type_usb"),
    ("Bluetooth Headset", "B8-20-8E-00-00-00:output", "coreaudio_device_type_bluetooth"),
    ("Background Music", "BGMDevice", V),
    ("BlackHole 2ch", "BlackHole2ch_UID", V),
    ("MacBook Pro Speakers", "BuiltInSpeakerDevice", B),
    ("Microsoft Teams Audio", "MSLoopbackDriverDevice_UID", V),
    ("Meeting Output BT", "~:AMS2_StackedOutput:0", U),
    ("Meeting Output SPK", "~:AMS2_StackedOutput:1", U),
]


class World:
    """Sahte ses ortamı: bağlı cihazlar, şu anki çıkış, kayıt durumu."""

    def __init__(self, current, present=None, recording=False, profiler=True):
        self.devs = [d for d in DEVICES if present is None or d[0] in present]
        self.current = current
        self.recording = recording
        self.profiler = profiler
        self.sets = []          # set_output çağrıları
        self.unreadable = False
        self.list_unreadable = False
        self.on_set = None      # set'ten sonra dünyayı değiştiren kanca
        self.on_check = []      # settle'ın her bakışından ÖNCE çalışacak olaylar

    def install(self):
        audiodev._outputs_json = lambda: None if self.list_unreadable else [
            {"name": n, "uid": u} for n, u, _ in self.devs]
        audiodev._transports = lambda: ({n.lower(): t for n, _, t in self.devs}
                                        if self.profiler else {})
        audiodev.current_output = lambda: None if self.unreadable else self.current
        audiodev.set_output = self._set
        restoreout.read_state = lambda: ({"session_dir": "/tmp/x"}
                                         if self.recording else None)
        return self

    def _set(self, name):
        self.sets.append(name)
        if any(n == name for n, _, _ in self.devs):
            self.current = name
            if self.on_set:
                self.on_set(self)
            return True
        return False

    def sleep(self, _s):
        if self.on_check:
            self.on_check.pop(0)(self)


def session() -> Path:
    s = Path(tempfile.mkdtemp()) / "2026-12-21-1007-auto"
    s.mkdir()
    return s


def quiet(*_a, **_k):
    pass


def check(label, got, want) -> bool:
    ok = got == want
    print(f"  {'✓' if ok else '✗'}  {label}"
          + ("" if ok else f"   (={got!r}, beklenen {want!r})"))
    return ok


def events(s: Path) -> list[str]:
    import json
    p = s / "events.jsonl"
    return [json.loads(l)["kind"] for l in p.read_text().splitlines()] if p.exists() else []


def main() -> int:
    ok = True
    print("DOKUNULMAMASI GEREKENLER")

    # 1. Kayıt sürüyor (izleyici durdurmadan hemen sonra yeni kayıt başlattı):
    #    çıkış onun Multi-Output'u — geri almak loopback'i keser.
    w = World("Meeting Output BT", recording=True).install()
    s = session()
    ok &= check("kayıt sürerken çıkışa dokunulmaz",
                (restoreout.restore(CFG, "USB Speaker", s, say=quiet), w.sets),
                (None, []))
    ok &= check("  ve bu karar olay olarak yazılır", events(s), ["cikis.dokunulmadi"])

    # 2. Kullanıcı kayıt bitmeden kendi hoparlörünü seçmiş: ezilmez.
    w = World("Studio Monitor").install()
    ok &= check("kullanıcının seçtiği gerçek cihaz ezilmez",
                (restoreout.restore(CFG, "USB Speaker", session(), say=quiet), w.sets),
                (None, []))

    # 3. macOS kulaklık bağlanınca çıkışı ona çevirmiş: o da bir seçim, ezilmez.
    w = World("Bluetooth Headset").install()
    ok &= check("macOS'un seçtiği gerçek cihaz ezilmez",
                (restoreout.restore(CFG, "USB Speaker", session(), say=quiet), w.sets),
                (None, []))

    # 4. Teams sanal cihazını kendisi seçmiş (ekran paylaşımında ses): ezilmez.
    w = World("Microsoft Teams Audio").install()
    ok &= check("bir uygulamanın seçtiği sanal cihaz ezilmez",
                (restoreout.restore(CFG, "USB Speaker", session(), say=quiet), w.sets),
                (None, []))

    # 5. Çıkış okunamıyor (CoreAudio zaman aşımı): tahminle değiştirilmez.
    w = World("Meeting Output BT").install()
    w.unreadable = True
    ok &= check("çıkış okunamazken değiştirilmez",
                (restoreout.restore(CFG, "USB Speaker", session(), say=quiet), w.sets),
                (None, []))

    # 6. Cihaz listesi okunamıyor: hedef seçilemez, değiştirilmez.
    w = World("Meeting Output BT").install()
    w.list_unreadable = True
    ok &= check("cihaz listesi okunamazken değiştirilmez",
                (restoreout.restore(CFG, "USB Speaker", session(), say=quiet), w.sets),
                (None, []))

    # 7. Önceki çıkış Teams'in sanal cihazı → oraya DÖNÜLMEZ (2026-12-17 vakası).
    w = World("Meeting Output BT").install()
    ok &= check("sanal cihaz 'önceki cihaz' sayılmaz",
                restoreout.restore(CFG, "Microsoft Teams Audio", session(), say=quiet),
                "MacBook Pro Speakers")

    # 8. Önceki çıkış bir Multi-Output (önceki kayıtta takılı kalmış) → oraya dönülmez.
    w = World("Meeting Output SPK").install()
    ok &= check("Multi-Output 'önceki cihaz' sayılmaz (cırcır)",
                restoreout.restore(CFG, "Meeting Output BT", session(), say=quiet),
                "MacBook Pro Speakers")

    # 9. Config'te ADI geçmeyen bir Multi-Output da UID'sinden tanınır.
    w = World("Meeting Output SPK").install()
    ok &= check("config'te olmayan Multi-Output UID'den tanınır",
                audiodev.is_ours({"audio": {}}, "Meeting Output SPK"), True)
    ok &= check("  ve gerçek bir cihaz Multi-Output sanılmaz",
                audiodev.is_ours({"audio": {}}, "USB Speaker"), False)

    # 10. Settle: kullanıcı geri almadan sonra başka bir hoparlör seçti → bırakılır.
    w = World("USB Speaker").install()
    w.on_check = [lambda w: setattr(w, "current", "Studio Monitor")]
    s = session()
    ok &= check("izleme: kullanıcı başka cihaz seçince dokunulmaz",
                (restoreout.settle(CFG, "USB Speaker", s, at_s=(3, 8), sleep=w.sleep),
                 w.sets, w.current), (0, [], "Studio Monitor"))
    ok &= check("  ve izleme orada biter", events(s), ["cikis.izleme.bitti"])

    # 11. Settle: arada yeni kayıt başladı ve çıkışı Multi-Output'a aldı → dokunulmaz.
    w = World("USB Speaker").install()
    w.on_check = [lambda w: (setattr(w, "current", "Meeting Output BT"),
                             setattr(w, "recording", True))]
    ok &= check("izleme: yeni kayıt başladıysa Multi-Output'a dokunulmaz",
                (restoreout.settle(CFG, "USB Speaker", session(), at_s=(3, 8),
                                   sleep=w.sleep), w.sets), (0, []))

    # 12. Settle: bir uygulama inatla geri çeviriyor → en fazla MAX_CORRECTIONS kez.
    w = World("USB Speaker").install()
    w.on_check = [lambda w: setattr(w, "current", "Meeting Output BT")] * 5
    w.on_set = lambda w: None
    fixes = restoreout.settle(CFG, "USB Speaker", session(), at_s=(1, 2, 3, 4, 5),
                              sleep=w.sleep)
    ok &= check("izleme: geri çeviren uygulamayla sınırsız kavga edilmez",
                (fixes, len(w.sets)), (restoreout.MAX_CORRECTIONS,) * 2)

    print("\nYAPILMASI GEREKENLER")

    # 13. Önceki cihaz hâlâ bağlı ve gerçek → ona dönülür.
    w = World("Meeting Output BT").install()
    s = session()
    ok &= check("önceki gerçek cihaza dönülür",
                (restoreout.restore(CFG, "USB Speaker", s, say=quiet), w.current),
                ("USB Speaker", "USB Speaker"))
    ok &= check("  ve doğrulanmış olarak yazılır", events(s), ["cikis.geri_alindi"])

    # 14. Önceki cihaz (kulaklık) artık bağlı değil → dahili hoparlör.
    w = World("Meeting Output SPK",
              present={d[0] for d in DEVICES} - {"Bluetooth Headset"}).install()
    ok &= check("önceki cihaz gidince dahili hoparlöre düşülür",
                restoreout.restore(CFG, "Bluetooth Headset", session(), say=quiet),
                "MacBook Pro Speakers")

    # 15. Dahili hoparlör adından değil kimliğinden bulunur (yerelleştirilmiş ad).
    w = World("Meeting Output SPK").install()
    w.devs = [("Dahili Hoparlör" if n == "MacBook Pro Speakers" else n, u, t)
              for n, u, t in w.devs]
    ok &= check("dahili hoparlör adıyla değil UID'siyle bulunur",
                restoreout.restore(CFG, None, session(), say=quiet), "Dahili Hoparlör")

    # 16. system_profiler okunamazsa UID'ler yine yeter: Multi-Output ve dahili
    #     hoparlör tanınır, hiçbir şey çökmez.
    w = World("Meeting Output BT", profiler=False).install()
    ok &= check("taşıma türü okunamazsa UID'lerle devam edilir",
                restoreout.restore(CFG, "Meeting Output SPK", session(), say=quiet),
                "MacBook Pro Speakers")

    # 17. 2026-12-17 tekrarı: geri alındıktan 6 sn sonra uygulama çıkışı
    #     Multi-Output'a çeviriyor → izleme bir kez düzeltir, sonra sessiz kalır.
    w = World("Meeting Output BT").install()
    s = session()
    target = restoreout.restore(CFG, "Microsoft Teams Audio", s, say=quiet)
    w.on_check = [lambda w: None, lambda w: setattr(w, "current", "Meeting Output BT")]
    fixes = restoreout.settle(CFG, target, s, at_s=(3, 8, 15, 30, 60), sleep=w.sleep)
    ok &= check("2026-12-17: Multi-Output'a geri dönen çıkış düzeltilir",
                (fixes, w.current), (1, "MacBook Pro Speakers"))
    ok &= check("  ve izi kalır", events(s), ["cikis.geri_alindi", "cikis.geri_dondu"])

    # 18. İsteğe bağlı liste yalnızca gerçek bir cihazı seçtirebilir.
    cfg = {"audio": dict(CFG["audio"], idle_output_priority=[
        "Microsoft Teams Audio", "Studio Monitor"])}
    w = World("Meeting Output BT").install()
    ok &= check("idle_output_priority sanal cihazı atlar, gerçeği seçer",
                restoreout.restore(cfg, None, session(), say=quiet), "Studio Monitor")

    print("\n" + ("tümü geçti" if ok else "BAŞARISIZ"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
