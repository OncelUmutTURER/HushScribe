# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the versions follow
[Semantic Versioning](https://semver.org/).

For this project a version number means:

- **MAJOR** — you have to do something by hand after `git pull` (a config key was
  renamed, a device must be reconfigured, recordings need migrating).
- **MINOR** — new capability; `git pull` is enough, old recordings keep working.
- **PATCH** — fixes only.

Entries that come from a measurement say so, and the number is the point. If a
default changed, the entry tells you what was measured.

## [Unreleased]

## [1.4.0] — 2026-12-28

### Added

- **Known voices get their name.** Put at least 20 seconds of someone's voice in
  `<meetings_dir>/_voices/<Name>/` and later transcripts say the name instead of
  `SPEAKER_01`. Measured on past meetings, each tested without its own sample: 66 of 69
  named correctly, 3 left as a label, none wrong. The header lists who was recognised
  and how close the match was.
- `meet voices` (who is known), `meet voices add` (cut a sample from a past meeting) and
  `meet voices test` (show what would happen, write nothing).

### Fixed

- **One person no longer shows up as two or three speakers** when their labels sound the
  same. Measured on 45 meetings: 176 labels became 140, with no two different people
  joined. The original labels are kept in `sys.diarization.json`.
- The "transcript ready" notification no longer counts `SPEAKER_??` as a person.
- **pyannote's usage reporting is switched off.** It was on by default and sent the
  recording's duration and the speaker settings (no audio, no text) to pyannote's server
  on every run, which the README said did not happen.

## [1.3.6] — 2026-12-22

### Fixed

- **"Karşı taraf KAYDEDİLMİYOR" no longer fires while you are presenting.**
  Measured on a 109-minute meeting: the far side was silent for minutes while
  you talked, the channel was fine (speech in 33% of it), and the warning
  stayed in the menu to the end. Far-side silence now counts only while you
  are not talking either. Replayed over 16 meetings: 1 warning instead of 3.
- **That warning now clears itself** once the far side is heard again.
- **The loopback self-test could say "verified" without hearing the tone.**
  Introduced in 1.3.5: the search also looked at half a second of audio
  written before the tone was played. On one recording the file did not
  grow at all and that older audio passed the test. Only audio written after
  the tone is played counts now; if none arrives the test says it could not
  verify.

## [1.3.5] — 2026-12-21

### Fixed

- **Muting yourself no longer looks like a broken microphone.** Muted in Teams,
  a Bluetooth headset delivers −97 dBFS, the same as a torn-down HFP stream. In
  one meeting the guard rebuilt the microphone 41 times and warned "Mikrofon
  sürekli kopuyor" seven times, although speech came back in the same stream
  every time and nothing was lost. Silence now counts only while the far side
  is silent too: while it talks, your silence is normal. The "Kayıt sorunu"
  warning now means both channels have been silent for 20 s during a call
  (not your microphone alone for 2 minutes). Replayed on 12 recorded meetings:
  rebuilds 244 → 25, mid-meeting warnings 1. A device change is still moved
  at once.
- **"Loopback çalışmıyor" at the start of a recording was a false alarm.** The
  self-test looked for its tone before ffmpeg had written it to the file (the
  tone was there, at −51 dBFS). It now searches everything written after the
  tone was played and waits up to 8 s; if nothing new was written it says it
  could not verify instead of warning.
- **A single float32 microphone part no longer puts noise into mic.wav.** When
  one part comes in as float32 (twice the byte rate), the merge now converts
  it first, under the same checks as `meet repair-mic` plus "fits its
  wall-clock slot". Measured on the meeting where it happened: 1 of 42 parts
  picked, 102 s of −16 dBFS noise avoided. The original is kept as
  `mic.partNN.f32-as-s16.wav`.

## [1.3.4] — 2026-12-21

### Fixed

- **`meet split` no longer refuses meetings where the bleed filter dropped a
  microphone line.** The header counts (`mic_segments`, `mic_langs`) are whisper's
  raw output; the rows are written after `drop_bleed` removes microphone lines
  that repeat the far side. The split's reconciliation compared row counts with
  the raw counts and stopped with "mic_segments: 371 ≠ 372". No row was lost.
  Measured: in 8 of 248 transcripts the filter had dropped at least one line,
  and in all 8 the difference was exactly `bleed_dropped`, so none of them could
  be split. The reconciliation now subtracts the dropped lines, but only when it
  can prove which ones they were: from `bleed_dropped_langs` (written by new
  transcripts), or by matching `mic.transcript.json` against the rows one to one.
  If that proof is missing or does not add up (an extra row loss, an edited
  line, an ambiguous language) the split still refuses and writes nothing.

## [1.3.3] — 2026-12-21

### Fixed

- **The speaker comes back after a meeting, and stays back.** Measured on 70
  stops: the restore always ran, but on 2026-12-17 it "restored" to Teams' own
  virtual device ("Microsoft Teams Audio"), and 6 s later the output was on
  "Meeting Output BT" again — where it stayed until the next meeting two hours
  later. The rule now needs no device names: return to the output used before
  the recording if it is still connected and a real device; otherwise to the
  built-in speaker, found by its ID so a localised name works too. A
  Multi-Output or a virtual device is never a return target. For a minute after
  the stop the output is checked again (3, 8, 15, 30, 60 s); if something put it
  back on the Multi-Output it is restored again, at most twice.
- **A device you chose yourself is no longer overridden.** The restore only
  switches away from the Multi-Output. If you, macOS or the meeting app picked
  another device before the stop, it is left alone — and nothing is touched while
  a new recording runs or when the device list cannot be read. Every decision is
  written to `events.jsonl` (`cikis.*`).
- `meet devices` shows where the output would return after a meeting.

### Changed

- `audio.idle_output_priority` is now optional and empty in the example config.
  A name in it that is not connected, or names a virtual device, is skipped.

## [1.3.2] — 2026-12-18

### Fixed

- **A microphone warning now leaves the menu once your voice is being recorded
  again.** Before, a `⚠` given while you were only listening (the start-up check
  at second 3, or the restart brake) stayed until the recording ended, and there
  was no way to tell mid-meeting whether your voice was being recorded. The guard
  now takes "Mikrofon sessiz", "Mikrofon çok kısık", "Mikrofon sürekli kopuyor"
  and the long microphone silence warning off the menu as soon as the last 8 s of
  the microphone carry voice, and the menu shows `✓ Mikrofon sessiz — düzeldi
  14:19 (-24 dBFS)` instead. Replayed on the 2026-12-18 14:16 meeting, the
  start-up warning would have cleared at 14:18:55, the first time you spoke.
- "Voice" is measured, not assumed: level ≥ −60 dBFS **and** lag-1 correlation
  ≥ 0.3. Level alone is not enough: the five float32-as-s16 broken recordings sit
  at −7…−15 dBFS but have lag-1 ≤ 0.051, while speech in the 14:16 meeting has
  0.49…0.99. Without the second test all five would have cleared the warning.
- What never clears on its own: "kopma sınırına ulaşıldı" (the guard has stopped
  recovering), anything about the far-side channel, and every warning without a
  key. "Sürekli kopuyor" waits until the restart brake has released. A cleared
  warning that comes back is shown again. A cleared warning is not flushed as a
  notification after the meeting either.
- The two "⚠ Kayıt sorunu" warnings (far side silent, your microphone silent)
  had the same title, so one hid the other in the menu. They are now separate.
- Trace: the start-up microphone check writes `kayit.erken.kontrol` to the event
  log (its result used to go only to a stdout nobody kept), every deferred warning
  writes `uyari.ertelendi`, and every cleared one `uyari.cozuldu` with the level
  and correlation that cleared it. Clearings go to their own file,
  `.warn.resolved.jsonl`, so a menu bar still running the old code is not
  confused by them.

### Changed

- The README opens with the HushScribe icon.

## [1.3.1] — 2026-12-18

### Added

- **The app has a name: HushScribe.** The menu shows it, with its icon, on the
  version line (`HushScribe 1.3.1`). The icon is the project owner's design, fitted to the macOS
  icon grid by `bin/_make_icon.py`.
- **`meet install-app`: a "HushScribe" icon in Applications.** Clicking it
  starts the menu bar if it is closed and restarts it if it is open — until now
  that took a `launchctl` command. It goes through the launch agent instead of
  starting Python itself, so the microphone permission stays with the menu bar as
  it is today. It does **not** restart an open menu bar while a recording runs (the
  restarted watcher would not own that recording and would skip the automatic
  stop); it does start a closed one, which brings the stop button back. It draws
  nothing on screen during a recording and logs what it did to
  `~/Library/Logs/meeting-pipeline-menubar.log`. The app holds no project path, so
  `relocate.sh` needs no change.

### Changed

- **The GitHub repository is now `OncelUmutTURER/HushScribe`** (was
  `MacOS-MeetingRecorder`). Existing clones need nothing: GitHub redirects git and
  the release check to the new name. To point a clone at it directly:
  `git remote set-url origin https://github.com/OncelUmutTURER/HushScribe.git`.
  Your local folder name does not matter.

## [1.3.0] — 2026-12-18

### Changed

- **A finished meeting folder shows only what you read.** After transcription the
  logs and work files are moved into `<meeting>/_work/`: `process.log`,
  `start.log`, `stop.log`, `guard.log`, `sys.ffmpeg.log`, `events.jsonl`, the
  per-channel transcripts, `sys.diarization.json`, `timeline.json`,
  `mic.parts.json`, the `mic.partNN` logs and leftovers, the term-fix raw backup and
  corrections list, set-aside reports, `SOURCE.md` and the repair-mic backup. The
  root keeps `mic.wav`, `sys.wav`, the transcript (`.md` and `.json`) and the
  action-item report. In 2026-12-17-1930-auto that is 5 files at the root instead of 31.
  Nothing is deleted and nothing is overwritten; only names the pipeline itself
  writes are moved, so a file you put in the folder stays where it is. A folder
  is not touched while it is being recorded, stopped or transcribed.
  `meet events`, `meet inspect`, `meet audit`, re-transcription, the timeline
  correction, `meet fixterms`, `meet split`, `meet trim` and `meet repair-mic` all
  look in `_work/` as well as the root, so old and new folders work the same.
  Turn it off with `post_process.tidy_folder: false`.

### Added

- **`meet tidy [folder] | --all [--dry-run]`** does the same for meetings recorded
  before this version.

## [1.2.1] — 2026-12-17

### Fixed

- **Transcribing a meeting again could put the old text back.** The term fixer
  re-applies its corrections from `*-transcript.raw.md`, and after a second
  transcription that file still belonged to the first one: the new
  `transcript.md` was overwritten seconds after it was written, silently, while
  `transcript.json` kept the new text. Measured over 129 raw files: 124 match
  their own `transcript.json` line for line, 5 do not, and in three of those the
  two files were written in the same second with different texts. The previous raw
  file is now set aside as `*.superseded.md` before the new transcript is written.
  `meet fixterms` and `--undo` use a raw file only if it matches
  `transcript.json` line for line; otherwise they leave `transcript.md` alone and
  say so. Already affected meetings are not changed: the correct text is in their
  `transcript.json`, and `meet fixterms --all --dry-run` lists them.
- **The pre-publish privacy check approved releases without looking at them.**
  `bin/_publishcheck.sh` only scanned staged changes, and a release is always
  committed first, so it reported "0 files, fine to publish". It now also scans
  every commit that is not on `origin/main` yet, one by one (a secret added in
  one commit and removed in the next is still published), including commit
  messages. Matching ignores case, as the post-publish check already did.

## [1.2.0] — 2026-12-17

Everything here came from reading the logs of the last two weeks' 40 meetings.

### Fixed

- **Every microphone rotation after the first lost 23 seconds of audio.** The
  guard waited for its own already-dead ffmpeg, because a zombie process passes
  the `kill(pid, 0)` check: 15 + 5 + 3 s of timeouts, then a false "still alive
  after SIGKILL". Measured over 29 meetings: first rotation 0.4 s gap, the next
  356 rotations 23.3–24.2 s — 2 h 19 min of the microphone not recorded in two
  weeks. Our own children are now reaped (`waitpid WNOHANG`); the gap returns to
  the first rotation's 0.4 s. Stopping a rotated recording also drops from ~22 s
  to near-instant, which removes the window for a second stop and a stray part.
- **The timeline correction ran on 14 of 89 transcripts since it shipped.** The
  stop deleted the microphone part logs the correction is built from, before the
  transcription ran. Part logs are now kept (only the audio is deleted), `meet
  audit` only removes a large log once both channel maps exist, and the warning
  says which map was missing instead of "progress log could not be read".
- A short recording that finished transcribing within four seconds raised a
  "transcript did not start" alarm (exit code 0 was treated as failure).

### Changed

- **Rebuilding a silent microphone backs off.** The headset goes digitally
  silent while you only listen; 130 of 207 rebuilt parts in six meetings were
  rebuilt again without ever producing a sound. A part that has produced sound
  is still rebuilt after 12 s; a fresh part that stays silent waits 24, 48, 96 …
  s, up to `guard.mic_dead_backoff_max_s` (300). Any sound resets it. The default
  applies without touching `config.yaml`.
- Every stop records the capture deficit and the ffmpeg version
  (`stop.log`, `events.jsonl` → `kayit.durdu`). The deficit, a median 6.4% short
  for months, went to 0.0–0.1% on 2026-12-14 — the day Homebrew upgraded ffmpeg
  to 9.1. Not proven to be the cause; if it returns, the record will show when.

### Added

- `meet repair-mic` recovers microphone channels stored at 512 kb/s. They are
  not noise: the device sent 32-bit float samples that ffmpeg wrote as 16-bit.
  Four past meetings are recoverable (85/86 loud blocks speech-like in the one
  that was written off as unrecoverable). It refuses unless the byte rate, the
  16-bit reading and the float reading all agree, and keeps the original.
- `ENGINEERING-NOTES.md` lists the proposals that were measured and rejected, so
  they are not re-proposed without new evidence.

## [1.1.4] — 2026-12-16

### Added

- The live end-to-end checks written while chasing this week's bugs are now part
  of the repo instead of living in a scratch folder: `bin/_stoptest.sh` (stop a
  recording whose folder was moved out from under it), `bin/_quiettest.sh`
  (nothing is drawn on screen while recording), `bin/_eventtest.sh` (the event log
  fills up on a real recording). Each reproduces a real incident and prints
  pass/fail. Some things a unit test cannot answer — whether a window appeared,
  whether ffmpeg actually died — and those are exactly the ones that bit us.

### Fixed

- The publication checks still listed `CLAUDE.md` as a file that must never be
  committed, from before it became the repo's agent guide in 1.1.0. The check
  failed on its own stale list — a verification that cries wolf is worse than
  none. `CLAUDE.local.md` is what it looks for now, and `*.local.md` is ignored
  as a family so installation-specific notes can sit beside the code without
  risk of being published.

## [1.1.3] — 2026-12-16

### Changed

- **Every notification now follows the "the screen belongs to the meeting" rule,
  not just the new ones.** 1.1.2 silenced the two checks added that day, but the
  older warnings — "the far side may not be recording", "the microphone keeps
  dropping" — still drew banners, and a banner is as visible in a screen share as
  a dialog. While a recording is running, `notify()` draws nothing: warnings go to
  a queue in the meeting folder and show up in the menu bar behind the `⚠`, with
  the title and message spelled out; informational ones are only written to the
  log. Each title appears once however often it fires.

  Nothing is discarded — it is **deferred**. When the recording stops, the queued
  warnings are shown as normal notifications (summarised past three) and the queue
  empties, so the `⚠` does not become permanent furniture.

  Verified on a live recording: a real loopback warning and a test error were both
  held back and queued, an informational one was dropped to the log only, and the
  same calls produced normal banners once the recording had stopped.

## [1.1.2] — 2026-12-16

### Fixed

- **Nothing appears on screen while a recording is running.** The channel-drift
  dialog added hours earlier popped up during a real meeting — while the user was
  listening rather than speaking, and **sharing his screen with a customer**. Two
  problems, both now fixed:

  - It was a **false alarm**. When the user stops speaking, a Bluetooth headset
    microphone drops to digital silence, the guard rotates the microphone to a new
    part, and the new part's log starts counting from zero — so the "has this
    channel advanced?" test could never be satisfied again and declared the
    channel stalled. A rotation is a fresh start, not a drift. Silence is already
    the level check's job.
  - It was **visible to the wrong people**. Notification banners show up in a
    screen share just as dialogs do, so neither is used any more while a recording
    is active: the warning waits in the menu bar (a `⚠` beside the recording
    time, and a menu entry with the action spelled out), and the question is only
    asked once the recording has stopped. The question file is not consumed in the
    meantime, so nothing is lost.

  Verified live: with a recording in progress, a pending question stayed untouched
  on disk for the whole wait — nothing was drawn on screen.

- The post-transcription "trim the silent tail?" dialog now waits for any active
  recording to finish, so it can't interrupt the next meeting.

## [1.1.1] — 2026-12-16

### Fixed

Caught live, while it was happening: a recording that would not stop, and a stop
button that did nothing. Three bugs in a row, each one hiding the next.

- **Stopping no longer depends on being able to write a log.** `cmd_stop` opened
  `stop.log` in the meeting folder as its very first act. If that folder was gone
  the open raised, and the command died before killing anything — the ffmpeg
  processes kept recording, the state file kept saying "recording", and the menu
  bar's Stop did nothing at all. The log is now best-effort: if it can't be
  written the stop says so and carries on. It does **not** recreate the folder;
  this project has already learned not to fight the user over their own files.
- **A stop that fails is no longer silent.** The watcher threw away the exit code
  of `meet stop`. The failed stop above went unnoticed, and the recording ran for
  another 25 minutes. The return code is now checked, logged, and notified, and
  the next round tries again.
- **"This recording isn't ours" is no longer a permanent lock.** After its own
  failed stop the watcher had cleared its internal start time while the state file
  survived, so every round for the next 25 minutes it announced a recording it
  "didn't start" and skipped stopping. The start time was in the state file the
  whole time; it is now adopted from there. The ghost protection it was guarding
  stays: if the state has no readable start time, the watcher still declines.
- Stopping a recording whose folder has vanished now also kills the processes,
  restores the output device, clears the state, logs `durdurma.klasorsuz`, and
  tells you where the audio probably is.

The sequence, from the event log and the files on disk: a recording started at
16:21:12; at 16:21:53 its folder was moved to the Trash from Finder, and ffmpeg
kept writing into the same inodes, so the audio went on growing in the Trash;
at 16:29:03 the watcher's stop died on the missing folder, leaving neither a
`stop.log` nor a lock file — which is how we know it never got past the first
line; from 16:29:31 the watcher skipped stopping every 28 seconds; at 16:42:40 the
user's menu click died the same way.

The meeting was recovered intact — the folder was put back from the Trash, the
processes were still writing to the same files, and the stop then merged 30
minutes of healthy audio on both channels.

- A regression test depended on the machine's live state: with a real pause
  active, the watcher test never started a recording and blamed the code for it.
  Tests must not read live state; that one now neutralises it, and the suite was
  verified to pass both with and without a pause active.

## [1.1.0] — 2026-12-16

### Added

- **An event log per meeting (`events.jsonl`), read with `meet events`.** Four
  separate investigations in this project ended with "the root cause could not be
  recovered", and every time the missing piece was the same: what the machine
  looked like at that moment, and what the user had actually clicked. The log now
  records a device snapshot before, during and after the recording (current
  output, every output, every input with its index, microphone priority), each
  microphone attempt with its measured data rate, every guard decision, every menu
  bar choice, each transcription stage with its start and end, and any exception
  with its traceback. A second log outside the meeting folders covers things not
  tied to one meeting.

  It proved itself on its first live test by catching a bug in the logging change
  itself — a six-second recording surfaced `transkript.baslamadi exit=1
  UnboundLocalError`, which under the old setup would have shown up days later as
  "this meeting has no transcript".

- **One channel stalling while the other records is now noticed, and you are
  asked.** The guard watches both ffmpeg progress counters; if one writes nothing
  for 150 seconds while the other continues, a notification goes out and the menu
  bar asks whether to stop. If *both* stall there is no verdict — that is a
  sleeping machine, not a channel fault. The guard never stops a recording itself;
  it leaves the question and the menu bar asks, because **nothing is stopped or
  cut without a confirmation**, and because macOS only allows a dialog from the
  main thread.

- **`meet trim --suggest`, and an offer after transcription.** If a recording ends
  with a long stretch containing no speech, the tool finds it and offers to trim.
  The test is the transcript, not the level: these tails usually contain
  notification sounds, a browser or music, and every level-based rule tried in this
  project produced a wrong answer. A measured mistake while building it is worth
  recording — taking the longer of the two channel durations as the recording
  length invented a 36-minute tail on a meeting whose microphone had been written
  at double rate, and offered to delete half of it. The reference is now the
  loopback channel converted to wall-clock time; across 235 meetings that is three
  false positives before and two genuine tails after.

- **`CLAUDE.md`** — a guide for AI agents working on this repo: what it is, the
  rules, the architecture, where things live, and how to diagnose a recording.
  Installation-specific detail (device names, customer vocabulary, glossary paths)
  belongs in `CLAUDE.local.md`, which stays out of git.

- **[docs/DIAGNOSTICS.md](docs/DIAGNOSTICS.md)** — what to run, in what order, when
  a recording goes wrong.

## [1.0.5] — 2026-12-16

### Added

- **The capture rate is now checked, not assumed.** A 40-minute meeting lost its
  microphone channel completely: ffmpeg reported the input as "16000 Hz, mono,
  256 kb/s" and then wrote **512 kb/s** for the whole recording. The file looked
  like 4800 seconds of audio where 2404 had elapsed, and the content was not
  speech — lag-1 correlation ≈ 0 (white noise) against 0.98 on the same meeting's
  healthy system channel. VAD found zero speech windows in forty minutes. Four
  reinterpretations were tried (s16 mono, s16 stereo, s32, f32); none recovered
  speech, so the channel was lost for good.

  Nothing in the pipeline was looking at the one number that would have caught
  it, and that number was present in ffmpeg's **first progress line, half a
  second in**. Now: the rate is measured when each stream starts, a microphone
  that does not produce the expected rate is retried and then tried on the next
  device in the priority list, and the guard keeps checking throughout the
  recording. Level checks cannot see this failure — the broken stream sat at
  −8 dBFS and looked perfectly healthy to every existing check.

  Measured while building this: reading the *file size* does not work. ffmpeg
  buffers its WAV output, and `stat` returned 0 for six seconds on a live
  capture. The rate is read from ffmpeg's own progress counter instead.

### Fixed

- **No blocking device query runs on the menu bar's main thread any more.** Every
  `SwitchAudioSource` call (measured: ~70 ms each) had no timeout and ran inside
  the two-second UI tick. If CoreAudio stalls, the menu freezes — and a frozen
  menu means a recording that cannot be stopped. That is what the user hit on the
  same meeting: the stop and pause he chose from the menu left no trace on disk at
  all, and what eventually stopped the recording was the watcher thread, which does
  not run on the UI thread. Device info is now collected in the background and the
  tick only reads the last value; all device calls have a timeout; and a watchdog
  logs any tick that takes over a second, because this time there was no evidence
  to work from. The exact trigger remains unproven and no guess was recorded.
- A device query that times out no longer counts as "the microphone is gone". It
  would have let a stalled CoreAudio stop a healthy recording.
- `stop.log` now records **which path asked** for the stop — menu, watcher, guard,
  pause, limit. The caller line could not distinguish them: all of those run inside
  the same menu bar process.
- `start.log` now records the candidate microphones with their device indices and
  the measured rate of both channels. Previously it was two lines, and ffmpeg's log
  only writes `-i :5` — device indices shift as devices come and go, so which
  device that was on the night in question could not be recovered.

## [1.0.4] — 2026-11-16

### Fixed

- **"Transcribe a meeting" in the menu bar was permanently greyed out**, so meetings
  the automatic step had missed could not be recovered from the UI at all — the
  feature added in 1.0.1 never actually worked. In rumps, a menu item that has never
  had a child has no submenu object yet and `clear()` raises `AttributeError`. The
  handler for that caught the error and *returned*, so the item never got a child, so
  the submenu was never created, so the next tick raised the same error. A permanent
  lock, and macOS greys out an item with neither a child nor a callback. The handler
  now falls through and adds the children, which is what creates the submenu. The
  lesson is general: **code that swallows an exception must not assume the next
  attempt will be any different.**
- **A meeting that had two stops racing never got a transcript.** The duplicate
  guard runs `pgrep -f "pipeline.py --transcribe <meeting>"`. `pgrep` excludes
  itself but not *another* `pgrep` running at the same moment, and the pattern is
  on that one's command line too. Two stops firing in the same second therefore each
  saw the other's `pgrep`, concluded a transcription was already running, and neither
  started one — a 74-minute meeting left with audio, no transcript, and not even a
  `process.log` to show it had been attempted. Candidate pids are now verified with
  `ps` and `pgrep`/`ps` processes are discarded.
- **Stopping is now exclusive per meeting.** The menu bar's "Stop recording" and the
  watcher's "output idle for 25 s" can land in the same second; both ran the full
  stop, merging the 33 microphone parts twice (the second merge failed looking for a
  part the first had already deleted). A lock file in the meeting folder makes the
  second stop a no-op, and it says so in `stop.log`. A stale lock from a crashed stop
  is taken over, so a single crash cannot block every later stop.

## [1.0.3] — 2026-11-03

### Added

- `docs/ACTION-ITEMS.md` now contains the two automation pieces in full, which were
  only alluded to before: a copy-pasteable **skill file** that teaches an assistant how
  to write a report, and the **daily scheduled task** prompt that runs it unattended.
  Both carry the rules learned from running this on a backlog of 80 meetings — newest
  first, five per run, and a log line on every run including the empty ones.
- A note on why the skill and the task repeat the report template instead of sharing it:
  the task runs with nobody present and must not depend on a skill being loaded.

## [1.0.2] — 2026-10-30

### Fixed

- Pausing automatic recording did not reliably keep it paused. Three separate
  holes, each able to produce it on its own:
  - The watcher only reset its "microphone has been active for N seconds" timer
    when **it** had started the recording. A recording started from the menu bar
    left that timer running for the whole meeting, so the moment the recording
    stopped the 15-second condition was already satisfied and a new one began
    instantly.
  - `meet snooze` stopped the recording *before* writing the pause. Stopping
    clears the recording state in its first second but merging the microphone
    parts takes seconds longer, and in that window there was neither a recording
    nor a pause on disk — enough for the watcher to start again. The pause is now
    written first.
  - A manual `meet start` ignored the pause entirely, so the menu bar could show
    "paused" and "recording" at the same time. Starting by hand now cancels the
    pause and says so; an automatic start during a pause is refused.
- Recordings left no record of who started them. The folder name only shows the
  title, which made it impossible to tell afterwards whether the menu bar, the
  watcher or a terminal had started a given meeting. `start.log` now records the
  caller, and `stop.log` does the same for the stop.

## [1.0.1] — 2026-10-30

### Fixed

- The menu bar could only transcribe the *last* meeting, so a meeting the
  automatic step had skipped could not be recovered from the UI — and the button
  happily re-transcribed a meeting that already had a transcript, loading 3 GB of
  models to compete with the work you actually wanted. It now lists every meeting
  that has audio but no transcript, newest first, and you pick one.
- `meet stop` wrote its output nowhere: the watcher captured and discarded it, the
  guard sent it to /dev/null. Two meetings ended up with no transcript and the
  reason could not be recovered. Every stop now leaves a `stop.log` in the meeting
  folder, including the traceback if it fails, and the transcription start is
  verified a few seconds later — if it did not come up, you get a notification
  instead of silence.
- Modal dialogs were created from background threads, which macOS refuses
  (`NSWindow should only be instantiated on the main thread`). The update-check
  dialog never appeared and the thread died silently. Alerts are now queued and
  shown from the main thread.

## [1.0.0] — 2026-10-26

First public release. Everything below already ran daily for months on bilingual
engineering meetings before being published.

### Recording

- Two-channel capture: microphone and system audio (BlackHole loopback) as two
  independent ffmpeg processes, so "me" and "everyone else" come free from the
  channel split and a headset dying mid-call only rebuilds one of them.
- Microphone parts are aligned by the absolute epoch ffmpeg writes to its log, not
  by assumption. Measured error: 0.5 s at a device change, 12 ms between channels
  at start.
- Guard process: keeps the system output on the right Multi-Output device, moves
  the microphone channel when a better device appears, and warns when a channel
  has been silent too long.
- Loopback self-test at the start of every recording — BlackHole reads exactly
  −180 dBFS when idle, so "nobody is talking" and "nothing is reaching us" cannot
  be told apart by level; a short quiet tone can.
- Automatic recording: starts when the microphone has been in use for 15 s and a
  meeting app is running, stops when the output device goes idle for 25 s.

### Transcription

- whisper large-v3 via MLX, VAD-gated. Silence is never handed to the model,
  which used to produce hallucination loops and 20-second timestamp shifts.
- Language decided per speech window, never locked — locking makes whisper
  translate instead of transcribe. Windows under 1.5 s are pulled to the meeting's
  dominant language, derived from the microphone channel's long windows (measured
  over 86 meetings: mislabelled windows had a median duration of 0.7 s, 2 words,
  and 39% were filler sounds).
- Prompt-echo filter: whisper wrote the jargon prompt into the transcript as if
  spoken, three times in one 97-minute recording.
- Jargon prompt capped at 16 terms. Measured on the same audio with 10 target
  terms: no prompt 0/10, 10 terms 9/10, 27 terms 6/10, 40 terms 6/10.
- Speaker diarization with `pyannote/speaker-diarization-community-1` (free,
  local, MPS with CPU fallback).
- Glossary-driven term correction, applied after the transcript is written and
  fully reversible. Only explicit mappings — a fuzzy matcher was measured against
  82 transcripts and would have destroyed hundreds of ordinary words.

### Timeline correction

- The capture is behind the wall clock and the two channels drift apart at
  different rates: measured across 119 recordings, `sys.wav` is a median 6.4%
  short, up to 13.8%, and a 90-second controlled test put the two channels 9.7 s
  apart after 105 seconds.
- Fixed without touching the audio: a file-time ↔ wall-clock map is built from
  ffmpeg's own progress output and applied to the transcript timestamps. The
  alternative (`aresample` compensation) fixes the clock but injects ~103 ms of
  silence into speech, which measurably costs 2% of the words.

### Tools

- `meet split` — two meetings recorded into one file, separated at the transcript
  level with no re-transcription, audio cut losslessly, metadata reconciled.
  Re-splitting a part extends the series instead of starting a new one.
- `meet trim` — cut a tail or a head, audio and transcript together.
- `meet inspect` — levels, RMS profile over time, guard log, dropout counts,
  channel drift, the device formats ffmpeg actually opened.
- `meet audit [--fix]` — ghost processes, leftovers, stale state.
- `meet check` — 14 checks covering the whole installation.
- `meet snooze <min>` — pause automatic recording for a while; it re-arms itself.
- `meet test` — 10 regression test files.

### Safety and hygiene

- ffmpeg processes are escalated to SIGKILL and verified dead. Before this, 10
  orphaned processes were found running, the oldest 9 days old, all holding a
  microphone input.
- The guard can no longer resurrect a stopped recording — a race that once spawned
  six transcription processes for the same meeting.
- Flapping protection: one meeting produced 67 folders in 73 minutes because the
  stop signal was wrong. Worst case is now 3.
- Recording stops when the microphone device disappears (the headset went into its
  case). 28 of 168 recordings used to never stop on their own.
- The output device is never left stuck on a Multi-Output.

### Documentation

- `README.md`, `docs/SETUP.md`, `docs/GLOSSARY.md`, `docs/ACTION-ITEMS.md`.
- `ENGINEERING-NOTES.md` — the measurements behind every non-obvious default,
  including the hypotheses that were eliminated, so they are not retried.

### Added in this release for publication

- Update check (`meet version`, and a menu bar item). It reports a newer release
  and hands you the `git pull` command; it never downloads or installs anything.
  Off with `updates.enabled: false`.
- `config.example.yaml` and `glossary.example.md`; the real ones stay local.
- MIT licence.
