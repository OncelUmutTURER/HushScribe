"""Menü çubuğu uygulaması — pipeline'ın asıl arayüzü.

Terminal gerekmeden: kayıt başlat/durdur, dil işareti koy, mikrofon kontrolü yap,
son toplantıyı işle, cihaz durumunu gör.

Başlatma:  meet menubar        (elle)
           meet install-agent  (açılışta otomatik başlasın)
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import subprocess
import threading
import time
from pathlib import Path

import rumps

import audiodev
import audiowatch
import events as E
import notify as NT
import progress as P
import record as R
import update as U
from common import (find_output, has_output, load_config, meetings_dir,
                    read_state)
from notify import notify

ROOT = Path(__file__).resolve().parent.parent
MEET = str(ROOT / "bin" / "meet")
LOCK = ROOT / ".menubar.lock"

IDLE, REC = "○", "●"
APP_TITLE = "HushScribe"   # uygulamanın adı (2026-12-18); Applications'taki simgeyle aynı
# İşlem sürerken dönen çeyrek daireler; yüzde bilinmiyorsa canlılık göstergesi olur.
SPIN = ["◜", "◝", "◞", "◟"]
LANGS = [("Otomatik algıla", "auto"), ("Türkçe", "tr"), ("İngilizce", "en")]
# Otomatik kaydı GEÇİCİ duraklatma. Kalıcı anahtarı kapatmak çözüm değildi:
# "tekrar açmayı unuturum diye korkuyorum". Süre dolunca kendiliğinden açılır.
SNOOZES = [("15 dakika", 15), ("30 dakika", 30), ("60 dakika", 60)]
RESUME = "Şimdi Devam Ettir"


def hide_from_dock() -> None:
    """Uygulamayı Dock'tan ve ⌘-Tab listesinden kaldır, sadece menü çubuğunda yaşasın.

    rumps çıplak script olarak çalıştırıldığında Python normal bir uygulama gibi
    görünüyor. Accessory politikası bunu düzeltir; .app paketlemeye gerek yok.
    """
    try:
        from AppKit import NSApplication, NSApplicationActivationPolicyAccessory
        NSApplication.sharedApplication().setActivationPolicy_(
            NSApplicationActivationPolicyAccessory)
    except Exception:  # noqa: BLE001 — ikon görünmesi çalışmamasından iyidir
        pass


def acquire_single_instance() -> object | None:
    """Aynı anda tek menü çubuğu kopyası çalışsın.

    Bir kez iki kopya birden çalıştı (biri launchd'den, biri elle başlatılmış) ve
    Dock'ta iki ikon göründü. flock süreç ölünce kendiliğinden serbest kalır, bayat
    pid dosyası derdi yok.
    """
    import fcntl
    fh = open(LOCK, "w")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    fh.write(str(os.getpid()))
    fh.flush()
    return fh          # referansı tut, yoksa GC kilidi bırakır


class MeetingApp(rumps.App):
    def __init__(self) -> None:
        super().__init__(IDLE, quit_button=None)
        self.cfg = load_config()
        self.busy = False
        self.lang_choice = "auto"

        self.i_toggle = rumps.MenuItem("Kaydı Başlat", callback=self.toggle)
        self.i_lang = rumps.MenuItem("Toplantı Dili")
        for label, code in LANGS:
            self.i_lang.add(rumps.MenuItem(label, callback=self.set_lang))
        self.i_snooze = rumps.MenuItem("Otomatik Kaydı Duraklat")
        for label, mins in SNOOZES:
            self.i_snooze.add(rumps.MenuItem(label, callback=self.set_snooze))
        self.i_snooze.add(rumps.separator)
        self.i_snooze.add(rumps.MenuItem(RESUME, callback=self.resume_auto))
        self.i_auto = rumps.MenuItem("Toplantıda Otomatik Kaydet", callback=self.toggle_auto)
        # Alt menü: 31 toplantıyı topluca işlemek istemiyorsun; son toplantı, tümü
        # ve tek tek seçim ayrı seçenekler.
        self.i_actions = rumps.MenuItem("Action Item Raporu")
        self._menu_index: dict[str, Path] = {}
        self._menu_sig: str = ""
        self.i_mic = rumps.MenuItem("Mikrofon Kontrolü", callback=self.miccheck)
        # "İşle" belirsizdi: kullanıcı action item de bekliyordu ama bu sadece
        # transkript üretiyor. Adı ne yaptığını söylesin.
        # Ayrıca "son toplantı" yetmiyordu: otomatik işleme bir toplantıyı
        # atlayınca geriye dönmenin menüden yolu yoktu. Artık BEKLEYENLERİ
        # listeleyip seçtiriyor.
        self.i_process = rumps.MenuItem("Transkript Çıkar")
        self._proc_index: dict[str, Path] = {}
        self._proc_sig: str = ""
        self.i_folder = rumps.MenuItem("Meetings Klasörünü Aç", callback=self.open_folder)
        # Uygulamanın adı ve simgesi sürüm satırında (kullanıcı, 2026-12-18).
        # Simge dosyası yoksa yalnızca yazı — menü bunun için açılmamazlık etmesin.
        icon = ROOT / "assets" / "hushscribe-menu.png"
        self.i_update = rumps.MenuItem(f"{APP_TITLE} {U.current_version()}",
                                       callback=self.check_update,
                                       icon=str(icon) if icon.exists() else None,
                                       dimensions=[18, 18], template=False)
        self.i_stat_mic = rumps.MenuItem("")
        self.i_stat_out = rumps.MenuItem("")
        # Kayıt SÜRERKEN ekrana hiçbir pencere ya da bildirim çıkmaz; uyarı
        # yalnızca burada durur. Sebep kullanıcıdan: "ekranımı paylaştığım
        # durumlarda bu uyarı müşteriye sıkıntı olabilir." Menü çubuğu
        # başlığındaki ⚠ dışında dışarıya hiçbir şey sızmaz.
        self.i_ask = rumps.MenuItem("Uyarı yok")
        self._ask_sig: str = ""
        self._ask_pending: list = []
        self._warn_pending: list = []
        self._warn_resolved: list = []     # bu kayıtta verilip düzelen uyarılar
        self._warn_dirs: list = []         # `.warn.jsonl` olan klasörler

        self.menu = [
            self.i_stat_mic, self.i_stat_out,
            None,
            self.i_ask,
            self.i_toggle,
            self.i_lang,
            self.i_auto,
            self.i_snooze,
            None,
            self.i_mic,
            self.i_process,
            self.i_actions,
            self.i_folder,
            None,
            self.i_update,
            rumps.MenuItem("Çık", callback=rumps.quit_application),
        ]
        self._refresh_lang_marks()
        self._refresh_snooze_item()
        # `_refresh_process_item()` BURADA ÇAĞRILMAZ: alt menü henüz ana menüye
        # eklenmediği için rumps'ın iç `_menu`'sü None ve `clear()` patlıyor
        # (AttributeError: 'NoneType' object has no attribute 'removeAllItems').
        # İlk `tick()` iki saniye içinde zaten kuruyor.
        self._alerts: list[tuple[str, str]] = []
        self._update_info: dict | None = None
        self._update_check_background()
        self._watcher: threading.Thread | None = None
        self._dev: dict | None = None
        self._start_dev_poller()
        self.i_auto.state = 1 if audiowatch.autostart_on(self.cfg) else 0
        if self.i_auto.state:
            self._start_watcher()

    # ------------------------------------------------------------------
    # durum döngüsü
    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # cihaz bilgisi: ANA İŞ PARÇACIĞINDAN SORULMAZ
    # ------------------------------------------------------------------
    # `audiodev.*` çağrıları SwitchAudioSource'u çalıştırıyor (ölçüldü: her biri
    # ~70 ms) ve o da CoreAudio'ya soruyor. Bunlar `tick()` içinde, yani rumps'ın
    # ANA iş parçacığında, iki saniyede bir çağrılıyordu. CoreAudio bir kez
    # takılırsa menü çubuğu tamamen donar — ve donmuş bir menü, DURDURULAMAYAN
    # bir kayıt demektir. Kullanıcı 2026-12-11'de bunu yaşadı: "durdurmaya
    # çalıştım, bir süre emirlerimi dikkate almadı". O akşam ne ikinci bir
    # stop.log bloğu ne de bir duraklatma dosyası oluştu, yani menüden verilen
    # komutların HİÇBİRİ çalışmadı; kaydı sonunda arka plandaki izleyici iş
    # parçacığı durdurdu (o ana iş parçacığına bağlı değil).
    #
    # Artık cihaz bilgisi arka planda toplanıyor, tick yalnızca son değeri OKUR.
    def _start_dev_poller(self) -> None:
        def work() -> None:
            while True:
                try:
                    prio = self.cfg["audio"].get("mic_priority") or []
                    self._dev = {
                        "out": audiodev.current_output(),
                        "mic": next((p for p in prio if audiodev.input_exists(p)), None),
                        "t": time.time(),
                    }
                except Exception:  # noqa: BLE001
                    pass
                time.sleep(3)
        threading.Thread(target=work, daemon=True).start()

    def _dev_label(self, key: str, prefix: str, missing: str) -> str:
        d = getattr(self, "_dev", None)
        if not d:
            return f"{prefix}: …"
        stale = "  (eski bilgi)" if time.time() - d["t"] > 20 else ""
        return f"{prefix}: {d[key] or missing}{stale}"

    @rumps.timer(2)
    def tick(self, _) -> None:
        t0 = time.time()
        try:
            self._tick_body()
        finally:
            # NÖBETÇİ: tick uzun sürerse menü o kadar süre cevap vermiyor demektir.
            # Bir donma yaşandığında elde hiçbir kanıt olmadığı için eklendi.
            dt_s = time.time() - t0
            if dt_s > 1.0:
                print(f"[{dt.datetime.now():%H:%M:%S}] ⚠ menü döngüsü {dt_s:.1f} sn "
                      f"sürdü — bu süre boyunca menü cevap vermiyordu", flush=True)

    def _tick_body(self) -> None:
        self._drain_alerts()
        self._drain_asks()
        self._spin = (getattr(self, "_spin", 0) + 1) % len(SPIN)

        # KAYIT HER ZAMAN ÖNCE GELİR. Arka arkaya iki toplantıya girildiğinde
        # öncekinin transkripti çalışırken yenisi kaydediliyor olabiliyor; eskiden
        # burada yalnızca ilerleme gösterilip `return` ediliyordu ve kullanıcı
        # "kaydetmiyor" sanıyordu. İki durum aynı anda gösterilir:  ● 3:41 ◜42%
        st = read_state()
        prog = P.latest(meetings_dir(self.cfg))

        # Dil seçimi TOPLANTIYA özeldir, kalıcı ayar değil. Eskiden elle "Türkçe"
        # seçilince bir sonraki toplantı da ona kilitli başlıyordu; kullanıcı bunu
        # bildirdi. Kayıt biter bitmez otomatik algılamaya dön.
        was = getattr(self, "_was_recording", False)
        if was and not st:
            if self.lang_choice != "auto":
                prev = self.lang_choice
                self.lang_choice = "auto"
                self._refresh_lang_marks()
                notify("Dil otomatiğe döndü",
                       f"'{prev}' seçimi bu toplantıya özeldi.",
                       subtitle="Sonraki kayıt otomatik algılama ile başlayacak",
                       level="quiet")
        self._was_recording = bool(st)
        self._refresh_snooze_item()
        self._refresh_update_item()

        rec_part = ""
        if st:
            el = int((dt.datetime.now()
                      - dt.datetime.fromisoformat(st["started_at"])).total_seconds())
            rec_part = f"{REC} {el // 60}:{el % 60:02d}"
            if st.get("stop_at"):   # meet limit ile konmuş nadir süre sınırı
                left = max(0, float(st["stop_at"]) - dt.datetime.now().timestamp())
                rec_part += f" ⏱{int(left // 60) + (1 if left % 60 else 0)}dk"
        prog_part = f"{SPIN[self._spin]}{prog['pct']:.0f}%" if prog else ""

        # Bekleyen uyarı varsa başlıkta tek bir ⚠. Ekran paylaşımında menü
        # çubuğu görünse bile bu, müşteriye hiçbir şey anlatmaz.
        warn = " ⚠" if (self._ask_pending or self._warn_pending) else ""
        if st or prog:
            self.title = " ".join(x for x in (rec_part, prog_part) if x) + warn
        elif self.busy:
            self.title = SPIN[self._spin]
            return
        elif (snz := R.snooze_info()):
            # Duraklatma MENÜ ÇUBUĞUNDAN görünmeli. Kullanıcı kalıcı anahtarı
            # kapatmaktan "unuturum" diye çekindiği için süreli yaptık; görünmezse
            # aynı belirsizlik sürer.
            self.title = f"⏸{snz['left'] / 60:.0f}" + warn
        else:
            self.title = IDLE + warn

        # Kayıt sürerken durdurma her zaman açık kalmalı — işleme sürüyor diye
        # kullanıcının kaydı durduramaması kabul edilemez.
        self.i_toggle.set_callback(self.toggle if st or not prog else None)
        self.i_toggle.title = "Kaydı Durdur" if st else "Kaydı Başlat"

        if prog:
            eta = P.human_eta(prog.get("eta_s"))
            detail = ("   " + (prog.get("detail") or "")
                      + (f"   ·   kalan {eta}" if eta else ""))
            if st:
                # İkisi birden: mikrofon satırı kaydı, çıkış satırı işlemeyi gösterir.
                self.i_stat_mic.title = (f"● KAYITTA — {st['mic']['device']}"
                                         + (f"  (parça {st['mic']['part']})"
                                            if st["mic"]["part"] > 1 else ""))
                self.i_stat_out.title = f"Aynı anda işleniyor: {prog['label']}{detail}"
            else:
                self.i_stat_mic.title = f"İşleniyor: {prog['label']}"
                self.i_stat_out.title = detail
            self.i_mic.set_callback(None)
            self._refresh_actions_item()
            self._refresh_process_item()
            return

        if st:
            self.i_toggle.title = "Kaydı Durdur"
            self.i_stat_mic.title = f"Mikrofon: {st['mic']['device']}"
            if st["mic"]["part"] > 1:
                self.i_stat_mic.title += f"  (parça {st['mic']['part']})"
            self.i_mic.set_callback(None)
        else:
            self.i_toggle.title = "Kaydı Başlat"
            self.i_mic.set_callback(self.miccheck)
            self.i_stat_mic.title = self._dev_label("mic", "Mikrofon", "BULUNAMADI")
        if (snz := R.snooze_info()):
            self.i_stat_out.title = (f"⏸ Otomatik kayıt duraklatıldı — "
                                     f"{snz['left'] / 60:.0f} dk kaldı")
        else:
            self.i_stat_out.title = self._dev_label("out", "Çıkış", "?")
        self._refresh_actions_item()
        self._refresh_process_item()

    MAX_LISTED = 12

    def _refresh_actions_item(self) -> None:
        """Alt menüyü bekleyen toplantılara göre yeniden kurar.

        Sadece bekleyen küme değiştiğinde yeniden kurulur — her 2 saniyede menüyü
        yeniden inşa etmek hem gereksiz hem de menü açıkken sorun çıkarır.
        """
        try:
            pending = self._pending_meetings()
        except Exception:  # noqa: BLE001
            return
        sig = "|".join(p.name for p in pending)
        if sig == self._menu_sig:
            return
        self._menu_sig = sig

        self.i_actions.title = (f"Action Item Komutu Hazırla  ({len(pending)} bekliyor)"
                                if pending else "Action Item Komutu Hazırla  (bekleyen yok)")
        # rumps'ta hiç çocuğu olmayan bir MenuItem'ın alt menüsü henüz yaratılmamış
        # oluyor ve clear() AttributeError atıyor. İlk kurulumda temizlenecek bir şey
        # zaten yok.
        try:
            self.i_actions.clear()
        except AttributeError:
            pass
        self._menu_index = {}
        if not pending:
            self.i_actions.add(rumps.MenuItem("Bekleyen toplantı yok"))
            return

        # Başlıklar ne YAPTIĞINI söylesin: bu menü raporu üretmiyor, komutu hazırlıyor.
        last = rumps.MenuItem(f"Son Toplantı — {self._label(pending[-1])}",
                              callback=self.action_last)
        self.i_actions.add(last)
        self.i_actions.add(rumps.MenuItem(
            f"Bekleyen Tümü ({len(pending)}) — 5'erli turlar hâlinde",
            callback=self.action_all))
        self.i_actions.add(rumps.separator)

        # Tek tek seçim — en yeniden eskiye, en fazla MAX_LISTED tane
        for d in reversed(pending[-self.MAX_LISTED:]):
            title = self._label(d)
            self._menu_index[title] = d
            self.i_actions.add(rumps.MenuItem(title, callback=self.action_one))
        if len(pending) > self.MAX_LISTED:
            self.i_actions.add(rumps.MenuItem(
                f"…ve {len(pending) - self.MAX_LISTED} tane daha eski"))

        self.i_actions.add(rumps.separator)
        self.i_actions.add(rumps.MenuItem("Bekleyenleri Atla…", callback=self.skip_all))

    # ------------------------------------------------------------------
    # eylemler
    # ------------------------------------------------------------------
    def toggle(self, _) -> None:
        if read_state():
            self._run(["stop", "menu"], "Kayıt durduruldu")
        else:
            self._run(["start"], "Kayıt başladı")

    def set_lang(self, sender) -> None:
        code = dict((l, c) for l, c in LANGS)[sender.title]
        self.lang_choice = code
        self.ev("menu.dil", secim=code, kayit_var=bool(read_state()))
        self._refresh_lang_marks()
        if read_state():
            r = subprocess.run([MEET, "lang", code], capture_output=True, text=True)
            if r.returncode == 0:
                notify("Dil işareti kondu",
                       "Bu andan sonraki konuşma bu dilde çözülecek. Kayıt kesilmedi.",
                       subtitle={"auto": "Otomatik algılama", "tr": "Türkçe",
                                 "en": "İngilizce"}[code], level="quiet")
        else:
            notify("Dil tercihi kaydedildi",
                   "Kayıt başlayınca uygulanacak, toplantı bitince otomatiğe dönecek."
                   if code != "auto" else "Otomatik algılamaya dönüldü.",
                   level="quiet")

    def _refresh_lang_marks(self) -> None:
        for label, code in LANGS:
            self.i_lang[label].state = 1 if code == self.lang_choice else 0

    def set_snooze(self, sender) -> None:
        """Otomatik kaydı N dakika duraklat; sürmekte olan kaydı da durdur.

        Kullanıcının ihtiyacı: "bazı konuşmaları kaydetmek istemiyorum, ama
        kaydı durdur demem yeterli olmuyor, kayıt tekrar başlıyor. Otomatik
        kaydet toggle'ını kapatırsam da tekrar açmayı unuturum diye korkuyorum."
        Bu yüzden duraklatma SÜRELİ ve kendiliğinden geri açılıyor.
        """
        mins = dict(SNOOZES)[sender.title]
        self._run_async([MEET, "snooze", str(mins)],
                        f"Otomatik kayıt {mins} dk duraklatıldı")

    def resume_auto(self, _) -> None:
        self._run_async([MEET, "snooze", "off"], "Otomatik kayıt yeniden aktif")
        notify("Otomatik kayıt yeniden aktif", "Duraklatma kaldırıldı.",
               level="quiet")

    def _run_async(self, args: list[str], _label: str) -> None:
        """Komutu arka planda çalıştır — `snooze` kaydı durdurabilir, bu sürüyor."""
        self.ev("menu.komut", komut=[str(a) for a in args[1:]])

        def work() -> None:
            r = subprocess.run(args, capture_output=True, text=True)
            self.ev("menu.komut.bitti", komut=[str(a) for a in args[1:]],
                    rc=r.returncode)
            if r.returncode != 0:
                notify("⚠ Komut başarısız", (r.stderr or r.stdout).strip()[:180],
                       level="error")
        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------------
    # sürüm / güncelleme
    # ------------------------------------------------------------------
    def _update_check_background(self) -> None:
        """Açılışta bir kez, arka planda. İNDİRME YOK, yalnızca haber.

        Ağ çağrısı menü çubuğu döngüsünü ASLA bloklamamalı: kayıt sürerken
        donan bir menü, kaydı durduramamak demek.
        """
        def work() -> None:
            try:
                res = U.check(self.cfg)      # kendi aralığına uyar, kapalıysa None
            except Exception:                # noqa: BLE001 — haber hiç kritik değil
                return
            if res and res.get("newer"):
                self._update_info = res
                notify(f"Yeni sürüm: {res['version']}",
                       "Menü çubuğundan 'Yeni Sürüm Var' maddesine tıkla.",
                       subtitle=f"Şu an {U.current_version()} kullanıyorsun",
                       level="quiet", open_url=res.get("url"))
        threading.Thread(target=work, daemon=True).start()

    def _refresh_update_item(self) -> None:
        info = getattr(self, "_update_info", None)
        if info and info.get("newer"):
            self.i_update.title = f"▸ Yeni Sürüm Var: {info['version']}"
        else:
            self.i_update.title = f"{APP_TITLE} {U.current_version()}"

    def check_update(self, _) -> None:
        """Elle kontrol. Kurulumu YAPMAZ — komutu panoya koyar.

        Kendi kendini güncelleyen bir kayıt yazılımı, toplantının ortasında kendi
        kodunu değiştirme riski taşır. Kurulum `git clone` olduğu için güncelleme
        de `git pull`; onu kullanıcı (ya da bir ajan) çalıştırır.
        """
        def work() -> None:
            try:
                res = U.check(self.cfg, force=True)
            except Exception as exc:  # noqa: BLE001
                self.alert_main("Kontrol edilemedi", str(exc)[:200])
                return
            if res is None:
                self.alert_main(
                    f"Sürüm {U.current_version()}",
                    "Yayın bilgisi alınamadı: ağ yok, GitHub'da henüz bir yayın yok "
                    "ya da kontrol config'ten kapatılmış (updates.enabled).")
                return
            self._update_info = res
            self._refresh_update_item()
            if not res["newer"]:
                self.alert_main(f"Güncel — {U.current_version()}",
                                f"GitHub'daki son yayın: {res['version']}")
                return
            cmd = U.update_command()
            try:
                subprocess.run(["pbcopy"], input=cmd.encode(), check=True)
                copied = True
            except Exception:  # noqa: BLE001
                copied = False
            notes = (res.get("notes") or "").strip()
            self.alert_main(
                f"Yeni sürüm: {res['version']}",
                (f"Şu an {U.current_version()} kullanıyorsun.\n\n"
                         + (f"{notes[:400]}\n\n" if notes else "")
                         + ("Güncelleme komutu panoya kopyalandı — Terminal'de "
                            "yapıştır:\n\n" if copied else "Terminal'de çalıştır:\n\n")
                         + f"    {cmd}\n\n"
                 "Bu uygulama kendini güncellemez; kurulumu sen (ya da bir "
                 "ajan) yaparsın."))
            if res.get("url"):
                subprocess.run(["open", res["url"]], check=False)
        threading.Thread(target=work, daemon=True).start()

    def _refresh_snooze_item(self) -> None:
        """Duraklatma varsa kalan süreyi başlıkta göster, yoksa sade hâline dön."""
        info = R.snooze_info()
        if info:
            self.i_snooze.title = (f"Otomatik Kayıt Duraklatıldı — "
                                   f"{info['left'] / 60:.0f} dk")
            self.i_snooze[RESUME].set_callback(self.resume_auto)
        else:
            self.i_snooze.title = "Otomatik Kaydı Duraklat"
            self.i_snooze[RESUME].set_callback(None)

    def toggle_auto(self, _) -> None:
        """Toplantıda otomatik kayıt: mikrofon kullanıma girince kaydı başlat."""
        on = not bool(self.i_auto.state)
        self.ev("menu.otomatik_kayit", acik=on)
        audiowatch.set_autostart(on)
        self.i_auto.state = 1 if on else 0
        if on:
            self._start_watcher()
            w = self.cfg.get("autostart", {})
            notify("Otomatik kayıt açık",
                   f"{w.get('require_apps') or ['herhangi bir uygulama']} mikrofonu "
                   f"{w.get('start_after_s', 15)} sn açık tutunca kayıt başlar.",
                   subtitle="Toplantıya girdiğinde kendiliğinden kaydeder", level="info")
        else:
            notify("Otomatik kayıt kapalı", "Kaydı menüden elle başlatacaksın.",
                   level="quiet")

    def _start_watcher(self) -> None:
        if self._watcher and self._watcher.is_alive():
            return

        def work() -> None:
            try:
                audiowatch.watch_loop(self.cfg, Path(MEET),
                                      should_run=lambda: bool(self.i_auto.state))
            except Exception as exc:  # noqa: BLE001
                notify("⚠ Otomatik kayıt durdu", str(exc)[:180], level="error")

        self._watcher = threading.Thread(target=work, daemon=True)
        self._watcher.start()

    def miccheck(self, _) -> None:
        def work() -> None:
            self.busy = True
            notify("Mikrofon kontrolü", "10 saniye normal sesinle konuş.", level="info")
            r = subprocess.run([MEET, "miccheck", "--auto"], capture_output=True, text=True)
            self.busy = False
            body = (r.stdout or r.stderr).strip()
            summary = body.split("── Değerlendirme")[-1].strip() if "── Değerlendirme" in body else body[-400:]
            self.alert_main("Mikrofon Kontrolü", body[-1500:])
            notify("Mikrofon kontrolü bitti", summary.splitlines()[-1][:120] if summary else "—",
                   level="info")
        threading.Thread(target=work, daemon=True).start()


    # ------------------------------------------------------------------
    # modal uyarılar — YALNIZCA ana iş parçacığından
    # ------------------------------------------------------------------
    # macOS kuralı: NSWindow (dolayısıyla rumps.alert) arka plan iş parçacığında
    # oluşturulamaz. Loglarda gerçekten patladı:
    #   objc.error: NSInternalInconsistencyException -
    #   NSWindow should only be instantiated on the main thread!
    # Uyarı hiç görünmedi, iş parçacığı sessizce öldü. Arka plandaki iş artık
    # uyarıyı KUYRUĞA koyuyor, `tick()` (rumps zamanlayıcısı = ana iş parçacığı)
    # bir sonraki turda gösteriyor.
    def alert_main(self, title: str, message: str) -> None:
        self._alerts.append((title, message))

    def _pending_asks(self) -> list[tuple[Path, dict]]:
        """Cevap bekleyen onay soruları — dosyayı SİLMEDEN okur."""
        root = meetings_dir(self.cfg)
        if not root.exists():
            return []
        out: list[tuple[Path, dict]] = []
        for d in sorted(root.iterdir(), reverse=True)[:40]:
            f = d / R.ASK_NAME
            if not f.is_file():
                continue
            try:
                out.append((d, json.loads(f.read_text(encoding="utf-8"))))
            except (OSError, ValueError):
                with contextlib.suppress(OSError):
                    f.unlink()
        return out

    def _pending_warnings(self) -> list[tuple[Path, dict]]:
        """Kayıt sürerken ERTELENMİŞ bildirimler.

        `notify()` kayıt aktifken ekrana hiçbir şey çizmiyor; uyarı seviyesinde
        olanları toplantı klasörüne yazıyor. Burada toplanıp menüde ⚠ olarak
        gösteriliyorlar — "karşı taraf kaydedilmiyor olabilir" gibi gerçekten
        önemli uyarılar böylece kaybolmuyor, sadece ekrana çıkmıyor.
        """
        root = meetings_dir(self.cfg)
        self._warn_dirs = []
        if not root.exists():
            return []
        out: list[tuple[Path, dict]] = []
        for d in sorted(root.iterdir(), reverse=True)[:40]:
            if not ((d / NT.WARN_NAME).is_file() or (d / NT.RESOLVED_NAME).is_file()):
                continue
            self._warn_dirs.append(d)
            out += [(d, w) for w in NT.read_warnings(d)]
        return out

    def _resolved_warnings(self) -> list[tuple[Path, dict]]:
        """SÜREN kaydın kendiliğinden düzelen uyarıları (guard kaldırdı).

        Yalnızca süren kayıt: amaç toplantı SIRASINDA "sesim kaydediliyor mu"
        sorusunu cevaplamak. Kayıt bitince bu bilgi menüde kalmaz; izi
        olay günlüğünde (`uyari.cozuldu`).
        """
        st = read_state()
        if not st:
            return []
        d = Path(st["session_dir"])
        return [(d, w) for w in NT.read_resolved(d)]

    def clear_warnings(self, _) -> None:
        dirs = {d for d, _w in self._warn_pending} | set(self._warn_dirs)
        for d in sorted(dirs):
            for name in (NT.WARN_NAME, NT.RESOLVED_NAME):
                with contextlib.suppress(OSError):
                    (d / name).unlink()
            # Menüden tıklanınca rumps göndereni verir; kayıt bitince
            # boşaltılırken None gelir.
            E.log(d, "uyari.okundu", kaynak="menu" if _ is not None else "kayit-bitti")
        self._warn_pending = []
        self._warn_resolved = []
        self._warn_dirs = []
        self._ask_sig = ""

    def _clear_ask(self, d: Path) -> None:
        with contextlib.suppress(OSError):
            (d / R.ASK_NAME).unlink()

    def _answer(self, d: Path, q: dict, onay: bool, kaynak: str) -> None:
        E.log(d, "onay.cevap", key=q.get("key"), action=q.get("action"),
              onay=onay, kaynak=kaynak)
        if not onay:
            return
        if q.get("action") == "stop":
            self._run(["stop", q.get("reason", "kullanici-onayi")], "Kayıt durduruldu")
        elif q.get("action") == "info":
            pass                      # yalnızca bilgi: okundu, iş yok
        elif q.get("action") == "trim":
            self._run_async([MEET, "trim", str(d), "--to", q["to"]], "Kuyruk kırpıldı")

    def answer_from_menu(self, sender) -> None:
        """Menüdeki uyarı satırına tıklandı: ne yapılacağı başlıkta yazıyor."""
        for d, q in self._ask_pending:
            self._clear_ask(d)
            self._answer(d, q, True, "menu-uyari")
            return

    def dismiss_ask(self, _) -> None:
        for d, q in self._ask_pending:
            self._clear_ask(d)
            self._answer(d, q, False, "menu-yoksay")
        self._ask_sig = ""

    def _refresh_ask_item(self) -> None:
        """Bekleyen soruları ve ertelenmiş uyarıları MENÜDE göster.

        Ekrana hiçbir şey çizmez — kayıt sürerken tek görünür iz, menü çubuğu
        başlığındaki ⚠ ve bu madde.
        """
        pend, warns = self._ask_pending, self._warn_pending
        done = self._warn_resolved
        sig = ("|".join(f"{d.name}:{q.get('key')}" for d, q in pend) + "##"
               + "|".join(f"{d.name}:{w.get('title')}" for d, w in warns) + "##"
               + "|".join(f"{d.name}:{w.get('title')}:{w.get('resolved_ts')}"
                          for d, w in done))
        if sig == self._ask_sig:
            return
        self._ask_sig = sig
        try:
            self.i_ask.clear()
        except AttributeError:
            pass
        if not pend and not warns:
            self.i_ask.title = "Uyarı yok"
            if done:
                # Uyarı verilmişti, guard sorunun geçtiğini GÖRDÜ: kullanıcı
                # toplantı sırasında sesinin kaydedildiğini buradan doğrular.
                self._add_resolved_lines(done)
            else:
                self.i_ask.add(rumps.MenuItem("Bekleyen bir şey yok"))
            return

        n = len(pend) + len(warns)
        if pend:
            d, q = pend[0]
            evet = {"stop": "Kaydı Durdur", "trim": "Kuyruğu Kırp"}.get(
                q.get("action"), "Anladım")
            self.i_ask.title = (f"⚠ {q.get('title', 'Onay bekleniyor')}"
                                + (f"  (+{n - 1})" if n > 1 else ""))
            self.i_ask.add(rumps.MenuItem(d.name))
            self.i_ask.add(rumps.separator)
            self.i_ask.add(rumps.MenuItem(evet, callback=self.answer_from_menu))
            self.i_ask.add(rumps.MenuItem("Yoksay", callback=self.dismiss_ask))
        else:
            self.i_ask.title = f"⚠ {warns[0][1].get('title', 'Uyarı')}" + (
                f"  (+{n - 1})" if n > 1 else "")

        if warns:
            if pend:
                self.i_ask.add(rumps.separator)
            for d, w in warns[:self.MAX_LISTED]:
                line = f"{w.get('title', '')} — {w.get('message', '')}"
                self.i_ask.add(rumps.MenuItem(line[:110]))
            if done:
                self.i_ask.add(rumps.separator)
                self._add_resolved_lines(done)
            self.i_ask.add(rumps.separator)
            self.i_ask.add(rumps.MenuItem("Uyarıları Temizle",
                                          callback=self.clear_warnings))

    def _add_resolved_lines(self, done: list) -> None:
        """'✓ Mikrofon sessiz — düzeldi 14:20 (-24 dBFS)' satırları."""
        for _d, w in done[:self.MAX_LISTED]:
            title = str(w.get("title", "")).lstrip("⚠ ").strip()
            when = str(w.get("resolved_ts") or "")[11:16]
            db = w.get("seviye_db")
            extra = f" ({db:.0f} dBFS)" if isinstance(db, (int, float)) else ""
            self.i_ask.add(rumps.MenuItem(f"✓ {title} — düzeldi {when}{extra}"[:110]))

    def _drain_asks(self) -> None:
        """Onay sorularını göster ve cevabı uygula.

        KAYIT SÜRERKEN HİÇBİR PENCERE AÇILMAZ. Kullanıcı 2026-12-16'da bildirdi:
        *"toplantıdayken, konuşmayıp karşı tarafı dinlediğim durumlarda bu
        pop-up çıkabiliyor… ekranımı paylaştığım durumlarda bu uyarı müşteriye
        sıkıntı olabilir."* Bildirim bannerları da ekran paylaşımında görünür,
        o yüzden onlar da yok: kayıt sürerken uyarı yalnızca menüde durur
        (başlıkta ⏺ yanında ⚠). Soru dosyası silinmez, kayıt bitince sorulur.

        Guard ayrı bir süreç ve penceresi yok; macOS'ta modal YALNIZCA buradan
        (ana iş parçacığından) açılabiliyor. **Onay olmadan hiçbir şey
        durdurulmaz ya da kırpılmaz.**
        """
        self._ask_pending = self._pending_asks()
        self._warn_pending = self._pending_warnings()
        self._warn_resolved = self._resolved_warnings()
        self._refresh_ask_item()
        if read_state() is not None:
            return            # kayıt sürüyor: ekrana hiçbir şey çıkarma

        # Kayıt bitti: ertelenen uyarılar ŞİMDİ gösterilir ve kuyruk boşalır.
        # Menüde kalıcı bir ⚠ bırakmak gürültü olurdu; amaç bastırmak değil,
        # ERTELEMEKTİ. Kayıt sırasında kendiliğinden ÇÖZÜLEN uyarılar burada
        # gösterilmez (`read_warnings` yalnızca etkinleri verir): toplantıdan
        # sonra "kulaklığı çıkarıp tak" demek, düzelmiş bir sorun için yanlış
        # alarm olurdu. İzleri olay günlüğünde (`uyari.cozuldu`).
        if self._warn_pending or self._warn_dirs:
            for _d, w in self._warn_pending[:3]:
                notify(w.get("title", "Uyarı"), w.get("message", ""),
                       subtitle=w.get("subtitle", ""), level=w.get("level", "warn"))
            if len(self._warn_pending) > 3:
                notify("⚠ Toplantı sırasında başka uyarılar da vardı",
                       f"{len(self._warn_pending) - 3} uyarı daha — ayrıntı: "
                       f"meet events", level="warn")
            self.clear_warnings(None)
        if not self._ask_pending:
            return
        for d, q in self._ask_pending:
            self._clear_ask(d)
            evet = {"stop": "Kaydı Durdur", "trim": "Evet, Kırp"}.get(
                q.get("action"), "Tamam")
            try:
                resp = rumps.alert(title=q.get("title", "Onay"),
                                   message=q.get("body", ""),
                                   ok=evet, cancel="Kayda Devam Et"
                                   if q.get("action") == "stop" else "Dokunma")
            except Exception as exc:  # noqa: BLE001
                print(f"[menubar] onay penceresi açılamadı: {exc}", flush=True)
                notify(q.get("title", "Onay"), str(q.get("body"))[:180], level="warn")
                continue
            self._answer(d, q, bool(resp), "menu-modal")
        self._ask_pending = []
        self._ask_sig = ""

    def _drain_alerts(self) -> None:
        while self._alerts:
            title, message = self._alerts.pop(0)
            try:
                rumps.alert(title=title, message=message, ok="Tamam")
            except Exception as exc:  # noqa: BLE001
                notify(title, str(message)[:180], level="warn")
                print(f"[menubar] uyarı gösterilemedi: {exc}", flush=True)

    def untranscribed(self) -> list[Path]:
        """Sesi olup transkripti OLMAYAN toplantılar, YENİDEN ESKİYE.

        Eskiden menüde yalnızca "son toplantıyı işle" vardı ve kullanıcı bunu
        bildirdi: otomatik işleme bir toplantıyı atlarsa (iki kez oldu) geriye
        dönüp onu işlemenin menüden yolu yoktu, üstelik düğme zaten transkripti
        olan en son toplantıyı yeniden işliyordu — boşuna 3 GB model yükleyip
        makineyi meşgul ediyordu.

        `.skip` olanlar sayılmaz: kullanıcı o kaydı bilerek dışarıda bırakmış.
        """
        root = meetings_dir(self.cfg)
        if not root.exists():
            return []
        out = []
        for d in root.iterdir():
            if not d.is_dir() or (d / ".skip").exists():
                continue
            if has_output(d, "transcript.md"):
                continue
            wav = d / "sys.wav"
            mic = d / "mic.wav"
            if (wav.exists() and wav.stat().st_size > 1024) or \
               (mic.exists() and mic.stat().st_size > 1024):
                out.append(d)
        return sorted(out, key=lambda p: p.name, reverse=True)

    def _refresh_process_item(self) -> None:
        """Alt menüyü bekleyen toplantılara göre kur.

        Menü her tıklamada değil, liste DEĞİŞİNCE yeniden kuruluyor; aksi halde
        rumps menüyü sürekli söküp takıyor ve açık menü kapanıyor.
        """
        pend = self.untranscribed()
        sig = "|".join(p.name for p in pend[:self.MAX_LISTED])
        if sig == getattr(self, "_proc_sig", None):
            return
        self._proc_sig = sig
        self._proc_index = {}
        # rumps'ta hiç çocuğu OLMAYAN bir MenuItem'ın alt menüsü (iç `_menu`)
        # henüz yaratılmamıştır ve `clear()` AttributeError atar. Temizlenecek
        # bir şey de yoktur: devam et ve çocukları ekle — ilk `add()` alt menüyü
        # kendisi yaratır.
        #
        # Burada bir ara `return` vardı ve KALICI BİR KİLİT yarattı: madde hiç
        # çocuk almadığı için `_menu` hep None kaldı, her turda aynı istisna
        # atıldı, alt menü hiç kurulmadı. macOS çocuğu ve callback'i olmayan bir
        # maddeyi gri gösterdiği için "Transkript Çıkar" 17 gün boyunca tıklanamaz
        # durdu ve kullanıcı bekleyen toplantıları göremedi (2026-11-16).
        # İstisnayı yutan kod, yutulan şeyin bir dahaki tura kendiliğinden
        # düzeleceğini VARSAYMAMALI.
        try:
            self.i_process.clear()
        except AttributeError:
            pass

        if not pend:
            self.i_process.title = "Transkripti Bekleyen Yok"
            self.i_process.add(rumps.MenuItem("Tüm toplantıların transkripti var"))
            return

        self.i_process.title = f"Transkript Çıkar ({len(pend)} bekliyor)"
        for d in pend[:self.MAX_LISTED]:
            title = self._audio_label(d)
            self._proc_index[title] = d
            self.i_process.add(rumps.MenuItem(title, callback=self.transcribe_one))
        if len(pend) > self.MAX_LISTED:
            self.i_process.add(rumps.MenuItem(
                f"… ve {len(pend) - self.MAX_LISTED} tane daha "
                f"(meet pending ile gör)"))

    @staticmethod
    def _audio_label(d: Path) -> str:
        """Transkript YOKKEN etiket: süreyi ses dosyasının boyutundan tahmin et.

        `_label` süreyi transcript.json'dan okuyor; burada o dosya henüz yok.
        16 kHz mono 16-bit → saniyede 32000 bayt.
        """
        try:
            size = max((d / f).stat().st_size for f in ("sys.wav", "mic.wav")
                       if (d / f).exists())
            mins = int(size / 32000 // 60)
            return f"{d.name.replace('-auto', '')}  (~{mins} dk)"
        except (OSError, ValueError):
            return d.name.replace("-auto", "")

    def transcribe_one(self, sender) -> None:
        d = self._proc_index.get(sender.title)
        if d is None:
            return
        if self.busy:
            notify("Zaten bir işleme sürüyor",
                   "Bitmesini bekle — iki transkript aynı anda çalışınca ikisi de "
                   "yavaşlar.", level="warn")
            return

        self.ev("menu.transkript.secildi", toplanti=d.name)
        E.log(d, "transkript.elle.istendi", kaynak="menu")

        def work() -> None:
            self.busy = True
            t0 = time.time()
            try:
                r = subprocess.run([MEET, "transcribe", str(d)],
                                   capture_output=True, text=True)
            finally:
                self.busy = False
            E.log(d, "transkript.elle.bitti", rc=r.returncode,
                  saniye=round(time.time() - t0, 1))
            if r.returncode != 0:
                tail = "\n".join((r.stderr or r.stdout).strip().splitlines()[-4:])
                notify("⚠ İşleme başarısız", tail[:200], level="error",
                       subtitle=d.name)
                return
            tpath = find_output(d, "transcript.md")
            notify("Transkript hazır", d.name, level="info",
                   open_path=tpath or d)
            if tpath:
                subprocess.run(["open", str(tpath)], check=False)
        threading.Thread(target=work, daemon=True).start()
        notify("Transkript başladı", f"{d.name} arka planda işleniyor",
               subtitle="Menü çubuğunda ilerleme görünecek", level="quiet")

    # ------------------------------------------------------------------
    # Action item raporu
    # ------------------------------------------------------------------
    def _pending_meetings(self) -> list[Path]:
        """Rapor bekleyen toplantılar, eskiden yeniye.

        `.skip` işaretli klasörler sayılmaz — kullanıcı bazı toplantıların raporunu
        istemiyor ve onların listeyi sonsuza kadar şişirmesi anlamsız.
        """
        root = meetings_dir(self.cfg)
        if not root.exists():
            return []
        return sorted(
            (d for d in root.iterdir()
             if d.is_dir() and has_output(d, "transcript.md")
             and not has_output(d, "action-items.md")
             and not (d / ".skip").exists()),
            key=lambda p: p.name)

    @staticmethod
    def _label(d: Path) -> str:
        """Menüde gösterilecek kısa etiket: tarih-saat + süre."""
        try:
            import json
            meta = json.loads(find_output(d, "transcript.json").read_text())["meta"]
            mins = int(float(meta.get("duration", 0)) // 60)
            return f"{d.name.replace('-auto', '')}  ({mins} dk)"
        except Exception:  # noqa: BLE001
            return d.name.replace("-auto", "")

    def _copy_and_open(self, cmd: str, subtitle: str) -> None:
        """Komutu panoya koyar, Claude'u öne getirir ve NE OLDUĞUNU açıkça söyler.

        Bu menü rapor ÜRETMEZ — üretemez. Action item adımı Cowork skill'i üzerinden
        kullanıcının Claude aboneliğiyle çalışıyor (API key yok, ek maliyet yok), yani
        bir Claude oturumu gerekiyor. Menünün yapabileceği tek şey komutu hazırlamak.

        Eskiden bunu yalnızca bir bildirimle söylüyordu. Kullanıcı "hiçbir işlem
        yapıyormuş gibi görünmüyor" dedi ve haklıydı: Claude zaten açıkken `open`
        görünür bir şey yapmıyor, bildirim de kaçırılabiliyor. Artık modal uyarı
        çıkıyor — kaçırılması mümkün değil.
        """
        try:
            subprocess.run(["pbcopy"], input=cmd.encode(), check=True)
            copied = True
        except Exception:  # noqa: BLE001
            copied = False
        subprocess.run(["open", "-b", "com.anthropic.claudefordesktop"], check=False)

        if copied:
            rumps.alert(
                title="Komut panoya kopyalandı",
                message=(f"{subtitle}\n\n"
                         f"Claude açıldı. Sohbete geç ve ⌘V ile yapıştırıp Enter'a bas:\n\n"
                         f"    {cmd}\n\n"
                         "Raporu Claude üretiyor — bu menü yalnızca komutu hazırlar."),
                ok="Tamam")
        else:
            rumps.alert(
                title="Panoya kopyalanamadı",
                message=(f"{subtitle}\n\n"
                         f"Claude'da şu komutu elle yaz:\n\n    {cmd}"),
                ok="Tamam")
        notify("Komut panoya kopyalandı" if copied else "Kopyalanamadı",
               cmd, subtitle=subtitle, level="info")

    def action_last(self, _) -> None:
        pending = self._pending_meetings()
        if not pending:
            return
        d = pending[-1]
        self._copy_and_open(f"/meeting-actions {d.name}", f"Son toplantı: {self._label(d)}")

    def action_all(self, _) -> None:
        pending = self._pending_meetings()
        if not pending:
            return
        self._copy_and_open("/meeting-actions",
                            f"{len(pending)} toplantı — skill turda en fazla 5 işler")

    def action_one(self, sender) -> None:
        d = self._menu_index.get(sender.title)
        if d:
            self._copy_and_open(f"/meeting-actions {d.name}", self._label(d))

    def skip_all(self, _) -> None:
        pending = self._pending_meetings()
        if not pending:
            return
        w = rumps.alert(
            title="Bekleyenleri Atla",
            message=(f"{len(pending)} toplantı rapor beklemekten çıkarılacak.\n\n"
                     "Ses kayıtları ve transkriptler SİLİNMEZ — sadece bu listede "
                     "görünmezler. Sonradan raporunu istersen klasördeki .skip "
                     "dosyasını silmen yeterli."),
            ok="Atla", cancel="Vazgeç")
        if not w:
            return
        for d in pending:
            try:
                (d / ".skip").touch()
            except OSError:
                pass
        notify("Liste temizlendi", f"{len(pending)} toplantı atlandı olarak işaretlendi.",
               level="quiet")

    def open_folder(self, _) -> None:
        subprocess.run(["open", str(meetings_dir(self.cfg))], check=False)

    # ------------------------------------------------------------------
    def ev(self, kind: str, **fields) -> None:
        """Menüde YAPILAN SEÇİMİ kaydet.

        Bir kaydı sonradan incelerken en çok eksik olan şey buydu: kullanıcının
        o sırada neye tıkladığı hiçbir yerde yazmıyordu, dolayısıyla "menüden
        durdurdum ama olmadı" gibi bir şikâyet doğrulanamıyordu.
        """
        try:
            E.log_global(meetings_dir(self.cfg), kind, kaynak="menu", **fields)
        except Exception:  # noqa: BLE001
            pass

    def _run(self, args: list[str], ok_msg: str) -> None:
        self.ev("menu.komut", komut=list(args))

        def work() -> None:
            self.busy = True
            t0 = time.time()
            r = subprocess.run([MEET, *args], capture_output=True, text=True)
            self.busy = False
            self.ev("menu.komut.bitti", komut=list(args), rc=r.returncode,
                    saniye=round(time.time() - t0, 1))
            if r.returncode != 0:
                tail = "\n".join((r.stderr or r.stdout).strip().splitlines()[-4:])
                notify("⚠ Hata", tail[:220], level="error")
                return
            if args[0] == "start":
                st = read_state()
                sub = f"{st['mic']['device']} · {audiodev.current_output()}" if st else ""
                notify(ok_msg, "Menü çubuğundan durdurabilirsin.", subtitle=sub, level="info")
                if self.lang_choice != "auto":
                    subprocess.run([MEET, "lang", self.lang_choice], capture_output=True)
        threading.Thread(target=work, daemon=True).start()

    def _latest(self) -> Path | None:
        root = meetings_dir(self.cfg)
        dirs = [p for p in root.iterdir() if p.is_dir()] if root.exists() else []
        return max(dirs, key=lambda p: p.stat().st_mtime) if dirs else None


if __name__ == "__main__":
    _lock = acquire_single_instance()
    if _lock is None:
        print("Menü çubuğu zaten çalışıyor, ikinci kopya başlatılmadı.")
        raise SystemExit(0)
    hide_from_dock()
    MeetingApp().run()
