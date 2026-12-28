# CLAUDE.md — guide for an AI agent working on this repo

Read this before changing anything. `README.md` is for users; this file is for
whoever (or whatever) edits the code. The measurements behind the decisions are
in **`ENGINEERING-NOTES.md`** — when a default looks arbitrary, it is in there
with the experiment that produced it.

Read any `*.local.md` next to this file too — `CLAUDE.local.md` holds the
operator's own setup (device names, customer and product vocabulary, glossary
paths) and there may be an installation note beside it. They are gitignored on
purpose: everything in them is specific to one machine or one company.

Things that live on the machine and **not** in this repo, so a fresh clone needs
them created: `.env` (the Hugging Face token), `config.yaml` (from
`config.example.yaml`), `glossary.md` (from `glossary.example.md`), the `venv`,
the `~/.local/bin/meet` symlink, the launchd agent, the optional
`HushScribe.app` (`meet install-app`), and the assistant skill that
writes action items. `meet check` tells you which of these is missing.

---

## What this is

A local macOS meeting recorder and transcriber. It captures two audio channels
at once — your microphone and everything the far side says (through a BlackHole
loopback) — as two independent ffmpeg processes. When the recording stops it
transcribes both with whisper (MLX), runs speaker diarization on the far-side
channel only, merges the two into one timestamped transcript, and leaves the
meeting ready for an action-item report. A menu bar app is the real interface;
a guard process watches the audio devices for the whole recording; a watcher can
start and stop recordings on its own when a meeting app takes the microphone.
Everything runs on the machine: no audio and no transcript leaves it.

The two-channel split is the design's one clever idea: "me" versus "everyone
else" falls out of the channel separation for free, so the microphone side never
needs diarization and is always labelled correctly.

---

## Rules

1. **Measure before you claim.** Every non-obvious default here came from an
   experiment, and twice a confident guess turned out wrong and had to be
   retracted. If you change a threshold, run the experiment that set it. If you
   say something works, say how you checked.
2. **Automation that leaves no trace cannot be debugged.** Every action writes
   where it came from: `start.log`, `stop.log`, `events.jsonl`, the guard log.
   New code on the recording path logs too — this rule was learned four separate
   times, each time after a failure whose cause was unrecoverable.
3. **Never destroy or stop something on the user's behalf without asking.**
   Stopping a recording, trimming audio, deleting parts: all of these go through
   a confirmation (`record.ask_user` → the menu bar asks). Losing a meeting is
   worse than recording too much.
4. **During a recording, the screen belongs to the meeting.** No dialogs, no
   notification banners — both are visible in a screen share, and this was
   reported from a live customer call. `notify()` enforces it for every caller:
   while a recording runs, warnings queue in the meeting folder and appear behind
   the `⚠` in the menu bar, and the queue is flushed as ordinary notifications
   once the recording stops. Deferred, not discarded — a warning you suppress is
   a meeting you lose later. A keyed warning the guard can *verify* is over
   (`notify.resolve`) leaves the menu and shows as `✓ … düzeldi`; one it cannot
   verify stays.
5. **Nothing blocking on the UI thread.** `rumps` runs the menu on the main
   thread; one stalled subprocess there freezes the menu, and a frozen menu is a
   recording that cannot be stopped. Device queries run in the background with
   timeouts.
6. **A wrong map is worse than no map.** Where a correction can't be verified
   (timeline mapping, fuzzy term matching, "the device disappeared"), do
   nothing rather than something plausible. Several guards exist purely to
   refuse.
7. **Don't hardcode paths.** The project folder moves. Find the root from
   `__file__` (or `common.ROOT`); `bin/meet` resolves `$0` through symlinks.
   `bin/relocate.sh` fixes the four things that genuinely need absolute paths
   (the venv, the PATH symlink, the launchd agent, the assistant skill).
8. **Tests guard behaviour, not implementation.** The most valuable assertions
   here are the negative ones: what must *not* be corrected, *not* be stopped,
   *not* be deleted. Add those first. `meet test` must pass before you ship.
9. **Ship the fix, don't just commit it.** `VERSION`, `CHANGELOG.md`, the tag
   and the GitHub release move together, or nobody receives the fix. Use
   `bin/_release.sh <version>`; `bin/_verifypublic.sh` fails if they drift.

---

## Architecture

Two independent ffmpeg processes:

- **mic** → `mic.partNN.wav` — split into parts, because the device can change
  mid-meeting (a headset connects and the channel moves to it)
- **sys** → `sys.wav` — BlackHole loopback, never interrupted

They are separate processes precisely so the microphone can be rebuilt without
cutting the loopback. Parts are aligned by **measurement, not assumption**:
ffmpeg writes an absolute epoch for each input into its log, and the parts are
merged with silence padding at the measured offsets.

Around them:

- **guard** (`meet guard`) runs for the whole recording: keeps the system output
  on the right Multi-Output device, rotates the microphone when a better one
  appears, watches for digital silence, for a stream writing at the wrong rate,
  and for one channel stalling while the other continues.
- **watcher** (`src/audiowatch.py`) starts and stops recordings from CoreAudio's
  "is this device in use" flag, with flapping protection and a pause that
  re-arms itself.
- **pipeline** (`src/pipeline.py`) — whisper per VAD window, language decided per
  window with a prior from the microphone's long windows, diarization on the
  far-side channel only, timeline correction, then merge.
- **menu bar** (`src/menubar.py`) — the actual interface. It is also the only
  place allowed to open a modal dialog (macOS requires the main thread).

Diarization runs on the loopback channel only. The microphone channel is
labelled with the operator's name directly.

---

## Where things are

| | |
|---|---|
| CLI entry point | `bin/meet` (every command dispatches from here) |
| recording, guard, device selection | `src/record.py` |
| automatic start/stop | `src/audiowatch.py` |
| transcription and merge | `src/pipeline.py`, `src/transcribe.py`, `src/diarize.py` |
| joining split speakers, names by voice | `src/voices.py`, samples in `<meetings_dir>/_voices` |
| wall-clock correction | `src/timeline.py` |
| editing a recording | `src/splitmeeting.py`, `src/trimmeeting.py` |
| glossary corrections | `src/fixterms.py` |
| event log | `src/events.py`, read with `meet events` |
| menu bar | `src/menubar.py`, installed by `src/agent.py` |
| measurements and history | `ENGINEERING-NOTES.md` |
| user docs | `README.md`, `docs/SETUP.md`, `docs/GLOSSARY.md`, `docs/ACTION-ITEMS.md` |

Recordings live outside the repo, in `paths.meetings_dir` (default `~/Meetings`).
Each meeting is one folder named `YYYY-MM-DD-HHMM[-title]`, and **output files
carry that stamp in their name** (`2026-08-20-1430-transcript.md`) because they
get emailed around and a dozen attachments called `transcript.md` are useless.
Write with `output_path()`, read with `find_output()`; never hardcode those
three names.

Everything else the pipeline writes into a meeting folder — logs, `events.jsonl`,
channel transcripts, `timeline.json`, `mic.parts.json`, part logs, raw backups —
is a **work file**. It is written next to the audio while recording and
transcribing, and moved (not deleted) into `<meeting>/_work/` when the transcript
is done (`src/tidy.py`, `post_process.tidy_folder`). So **read and write work
files with `common.work_path(session, name)`**, glob with `work_glob()`, never
`session / "guard.log"`: a tidied folder has no logs at its root, and a missed
call site reads nothing or, worse, writes a second copy that the next reader
ignores. Only names listed in `common.is_work_file()` are moved; a file a user put
in the folder never is. Shell scripts use the same two-place lookup (`wp` in
`bin/audit.sh` and `bin/inspect.sh`).

---

## Diagnosing a recording

Start here, in this order:

```bash
meet events <folder>        # what happened: devices, menu choices, steps, errors
meet inspect <folder>       # levels, RMS over time, dropouts, channel drift
meet check                  # is the installation itself healthy (14 checks)
meet audit [--fix]          # ghost processes, leftovers, stale state
meet repair-mic --scan      # microphone stored as float-as-16-bit ("512 kb/s")
```

`events.jsonl` is the first stop. It records the device snapshot before, during
and after the recording, every menu choice, each pipeline step with its start and
end, and any error with its traceback. It exists because four separate
investigations ended in "the cause could not be recovered".

Two file-level habits worth keeping:

- **A file's mtime is not when the recording ended.** The authoritative source is
  the last `time=` line in `sys.ffmpeg.log`. Assuming otherwise once produced a
  wrong answer that had to be corrected.
- **"Still alive after SIGKILL" in a guard log meant a zombie, not a ghost.**
  `_alive()` reaps our own children now; if that line comes back, it is real.
- **ffmpeg progress lines are `\r`-separated**, so a half-megabyte
  `sys.ffmpeg.log` is normal. Split with `tr '\r' '\n'` before counting.

---

## Working on the code

```bash
meet test              # the regression suite — must pass before shipping
meet check             # installation health
bin/_publishcheck.sh   # nothing private staged or in unpushed commits
bin/_release.sh 1.2.3  # VERSION + CHANGELOG + tag + release, together
```

Some things cannot be unit-tested — whether a window appeared on screen, whether
ffmpeg actually died. Those have live end-to-end scripts, each reproducing a real
incident and printing pass/fail:

```bash
bin/_stoptest.sh    # stop a recording whose folder was moved out from under it
bin/_quiettest.sh   # nothing is drawn on screen while a recording runs
bin/_eventtest.sh   # the event log fills up on a real recording
bin/_snoozetest.sh  # the pause really holds
bin/_synctest.sh    # capture-variant comparison (runs variants sequentially)
```

Experiments that open the microphone will trigger automatic recording. Start them
with `meet snooze <minutes>`, end them with `snooze off`, and reap child ffmpeg
processes on exit — `bin/_synctest.py` is the pattern to copy. Two ffmpeg
processes cannot open the same avfoundation device at once, so run capture
variants sequentially; a parallel run produces silence and looks like a result.

When you add a config key, add it to **both** `config.yaml` and
`config.example.yaml`, with the comment explaining why it exists rather than what
it does.
