# Engineering notes

Everything in this file was measured on real recordings. It exists so the next person —
human or AI agent — does not rediscover the same things the hard way.

**If you are about to change a default, read the note first.** Several of these values
were wrong once, and the note says how we found out. Where a number is given, it came
from an experiment you can repeat; the scripts are in `bin/` and start with `_`.

House rule: **measure before you claim**. Twice in this project something was asserted
from reasoning alone and both times it was wrong.

---

## Architecture in one page

Two independent ffmpeg processes:

- **mic** → `mic.partNN.wav` — in parts, because the device can change mid-meeting
- **sys** → `sys.wav` — BlackHole loopback, never interrupted

They are separate processes for one reason: when a headset connects mid-meeting the
microphone channel has to move to it, and that must not interrupt the loopback.

Parts are aligned **by measurement, not by assumption**: ffmpeg writes the absolute
epoch of each input into its log (`start: 1787233202.706233`), `_stream_epoch()` reads
it, and `_assemble_mic()` places each part with `adelay` + `amix`, filling the gaps with
silence. Measured alignment error: 0.5 s gap at a device change, and 12 ms (median)
between the two channels at start.

A **guard** process runs for the length of each recording: it keeps the output device on
the right Multi-Output, rotates the microphone when a better one appears, warns on long
silence, and stops the recording when the headset disappears.

Diarization runs on the **loopback channel only**. The microphone channel is labelled as
you directly — "me vs. everyone else" comes free from the channel split.

---

## Capture is behind the wall clock, and the channels drift apart

The single most consequential finding in this project.

avfoundation does not deliver samples at the rate it reports. ffmpeg's progress line
contains both facts: `size=` is bytes written, `time=` is real elapsed time (because of
`-use_wallclock_as_timestamps`). They disagree:

| measurement | result |
|---|---|
| 119 recordings, `sys.wav` ÷ wall clock | median **6.4% short** |
| worst recording | 13.8% — ten minutes missing from an 88-minute meeting |
| slices within one meeting | ranges from 5% to 18% — **not constant** |
| 90-second controlled test | sys 5.0% · **mic 14.2%** → 9.7 s apart after 105 seconds |
| 140 untouched recordings, `mic.wav` − `sys.wav` | median 58 s, 105 of them over 5 s |

So minute 40 of `sys.wav` is really minute 43, and the microphone is further behind
still. Merge the two channels naively and, late in a long meeting, your sentences and
the other side's appear in the wrong order.

**Eliminated hypotheses — do not retry:** ffmpeg logs no `thread message queue` or
`dropping` warnings · forcing the input rate is impossible (`-ar` before `-i` returns
"Option not found"; avfoundation rejects it) · removing `-use_wallclock_as_timestamps`
does not help (2.87% / 7.85%).

### The fix: correct the timeline, not the audio

Controlled test (`bin/_synctest.sh` — 30 s silence then 30 s tone, fixed wall duration,
variants run **sequentially**):

| variant | sys | mic | channel gap in 60 s |
|---|---|---|---|
| current (no compensation) | −3.26% | −7.96% | **−2.82 s** |
| `aresample=async=1000` (hard compensation) | −0.61% | −0.68% | **−0.05 s** |
| no wall-clock timestamps | −2.87% | −7.85% | −2.99 s |
| soft compensation (`max_soft_comp`) | −4.33% | −9.22% | −2.94 s — **useless** |

Hard compensation fixes the clock. It does it by injecting ~103 ms of silence into
speech, and that **measurably damages the transcript**: on the same real 10-minute
recording, 1536 → 1506 words (2% lost), 96.1% text similarity, one domain term lost.
The control measurement matters here — whisper run twice on the *same* file produced
**identical** output, so that 2% is real loss, not model variance.

Therefore: **the audio stays raw and the timestamps are corrected afterwards**
(`src/timeline.py`). The map comes from the progress lines, is stored as
`timeline.json`, and `pipeline.do_transcribe` moves both channels' segments onto wall
time immediately before merging. Whisper always sees untouched audio.

Four rules, each from a real failure:

1. **Correcting one channel is worse than correcting neither.** They drift at different
   rates; moving one and not the other widens the gap. If both maps are not available,
   no correction is applied.
2. **A wrong map is worse than no map.** `timeline._sane()` checks that the map starts
   at the beginning of the file and covers at least 80% of it. In one real recording
   with 17 microphone parts, 16 part logs had been cleaned up and the map was shifting
   the microphone by **63 minutes**; this check caught it.
3. **Part placement is written to `mic.parts.json`** at merge time. Deriving it from the
   part logs later is not reliable, because log cleanup removes them.
4. **`meet split` and `meet trim` convert back.** You give them a time you read from the
   transcript; the audio must be cut at that time's *file* position. With no map, times
   are used unchanged, so older recordings are unaffected.

`tests/test_timeline.py` covers the mapping, the round trip, the two channels
converging (45 s → 0.1 s) and — most importantly — that recordings without a map are
left alone. `bin/_tltest.sh` verifies it end to end on a real 90-second recording.

### Do not use `aresample=async`

Field data: in one 47-minute recording, `sys.wav` had **621 mid-speech gaps**, each
**103 ms ± 2.6 ms**, 13 per minute. The file duration matched ffmpeg's real elapsed time
exactly (0.00% difference), which is the tell: the filter was padding to wall clock.

Controlled test (`bin/_droptest.sh`, continuous 440 Hz tone, same device, sequential):

| setting | gaps / 30 s | gap length |
|---|---|---|
| wallclock + `aresample=async=1000` | 38 | 102 ms |
| `aresample=async=1000`, no wallclock | 31 | 100 ms |
| `async=1000` + `min_hard_comp=1.0` | 2 | **1024 ms** |
| wallclock, **no aresample** | **0** | — |
| raw | **0** | — |

The mechanism is `min_hard_comp`, which defaults to 0.1 s. Keep
`async_compensation: false`.

### The timeline correction that almost never ran

Measured 2026-12-16 by reading every `process.log` since the correction shipped:
**75 of 89 transcripts (2026-10-22 → 2026-12-16) were never corrected**, 30 of
35 in the last two weeks alone. Each said "mikrofon parça logları eksik".

The cause was in the stop, not in `timeline.py`. `_cleanup_parts` deleted each
microphone part's `.wav` **and its `.log`** as soon as the merge was verified —
and the transcription, which builds the map from those logs, runs afterwards.
`mic_parts()` correctly refused an incomplete set, rule 1 above correctly
refused to correct one channel alone, and so nothing was corrected while every
check behaved as designed. The message printed underneath made it harder to
see: "ffmpeg progress log could not be read", although the sys map was fine.

Fix: the stop deletes only the audio (that is where the space went: 203 files /
2.7 GB in 30 meetings); part logs stay (≈0.4 MB for a 40-minute part).
`meet audit` only touches a big log once `timeline.json` holds **both** maps,
and the warning names the real reason. Meetings recorded before the fix cannot
be corrected retroactively — their part logs are gone.

### Update 2026-12-16: the deficit disappeared after an ffmpeg upgrade

| period | meetings | `sys.wav` short of the wall clock |
|---|---|---|
| 2026-12-02 → 12-11 | 26 / 26 | **5.5% – 11.6%** (median ≈ 6.3%) |
| 2026-12-15 → 12-16 | 8 / 8 | **0.0% – 0.1%** |

Checked against `start.log` / `stop.log` clock times as well, not only ffmpeg's
own counter (e.g. 1,195 s by the clock vs 1,122 s of audio before; 2,945 s vs
2,942 s after). No code changed in between. What did change: Homebrew upgraded
ffmpeg to 9.1 on 2026-12-14 21:41 UTC (`Lavf62.12.100` → `Lavf63.16.100` in the
logs), and the same day a HAL audio plug-in was added or removed
(`/Library/Audio/Plug-Ins/HAL` modified 15:44 UTC). **Which of the two fixed
it is not proven**; the upgrade is the stronger candidate because it is the
component that timestamps and delivers the samples. Every stop now writes the
deficit and the ffmpeg version to `stop.log` and `events.jsonl`
(`yakalama_acigi_yuzde`, `ffmpeg`), so if it returns, the day and the version
are on record. The timeline correction stays: it costs nothing when the
deficit is zero.

---

## Process hygiene

### ffmpeg does not die without SIGKILL

Measured once: **10 orphaned ffmpeg processes** running simultaneously, the oldest **9
days old**, all holding a microphone input and writing into closed meeting folders. The
cause was `_stop_pid` escalating only SIGINT → SIGTERM; an ffmpeg stuck reading from a
Bluetooth microphone swallows both. Worse, `cmd_stop` only knew the *current* mic and
sys pids — the ones left behind by rotation were recorded nowhere.

Four defences now: `_stop_pid` escalates to SIGKILL and verifies death · `_rotate_mic`
reaps the old process · `cmd_stop` reaps every ffmpeg carrying the session path ·
`cmd_start` clears processes still writing to older meetings. Detection: `meet check`
and `meet audit`; `meet audit --fix` kills them.

**This count must always be 0.** If it is not, no microphone measurement is trustworthy
— several clients racing for the same CoreAudio input can leave a new stream with zero
samples.

What was *not* proven: that the ghosts caused the chronic "microphone is digitally
silent" diagnosis. Levels during the ghost period were healthy (−23 to −25 dBFS). The
leak was real and wasteful; the causal link was never established. Do not overstate it.

### The guard could resurrect a stopped recording

A real failure chain: `meet stop` cleared the state → in the same 4-second window the
guard mistook a dead microphone stream for digital silence and called `_rotate_mic` →
`write_state()` **brought the recording back** → the watcher saw a live recording and
stopped it again → every stop spawned a transcription process. Six processes ended up
transcribing the same meeting, each loading ~3 GB of models.

**Any new code in the guard that calls `write_state()` must re-check `read_state()`
immediately before writing.**

### A zombie is not alive: the rotation that waited 23 seconds

Measured 2026-12-16 from `mic.parts.json` in 29 meetings: the **first**
microphone rotation of every meeting left a 0.4 s gap; **every later one**
(356 of them) left 23.3–24.2 s. Two hours and nineteen minutes of the
operator's voice were not recorded in two weeks — 10.6% of all recorded time,
up to a third of some meetings. In 74 of those gaps the microphone had speech
within the first three seconds of the new part, so the start of a sentence was
almost certainly lost.

`_alive()` used `os.kill(pid, 0)`, which also succeeds for a **zombie**. The
first microphone ffmpeg is started by `meet start`, which exits; launchd
inherits and reaps it, so it dies cleanly. Every later part is started by the
guard itself, which never `wait()`ed for it. SIGINT killed it at once, it
stayed a zombie, and `_stop_pid` waited out every timeout — 15 + 5 + 3 = 23 s —
then logged "still alive after SIGKILL", a line that appeared 356 times and
looked like a ghost-process problem. Python reaped the zombie only at the next
`Popen`, i.e. when the new part was spawned.

Two side effects of the same wait: stopping a recording that had rotated took
22–23 s, long enough for the watcher to start a second `meet stop` (the lock
caught all four) and for the guard, still alive, to begin one more rotation —
11 meetings were left with a stray `mic.partNN.wav`.

Fix: `_alive` first tries `os.waitpid(pid, WNOHANG)`; a zombie child is reaped
and reported dead, and anything that is not our child falls through to the old
check, so another process is never declared dead. The test reproduces the
field number exactly — the old code takes 23.3 s, the new 0.2 s — and also
asserts that a process ignoring SIGINT and SIGTERM is still killed.

---

## Output device management

Returning to the previous device was a ratchet. `cmd_start` saved the device in use
before recording and `cmd_stop` returned to it — but if a recording ended uncleanly, the
device was left on the Multi-Output, so the *next* recording saved "Multi-Output" as the
previous device and "returned" there afterwards. Once stuck, it could never get out.

`audiodev.idle_output()` fixes it: a Multi-Output is never treated as a previous
device. **New code must not return blindly to `prev_output`.**

### The output came back on its own — and a name list that never matched

The user reported on 2026-12-21 that the output often stayed on "Meeting Output BT"
after a meeting and had to be switched back by hand. Measured over 70 stops
(2026-11-13 … 12-21, `stop.log` and the `cihazlar` snapshots in `events.jsonl`):

- Every `stop.log` says "çıkış geri alındı", so the one-shot restore always *ran*.
- 2026-12-17-1618: the output before recording was **"Microsoft Teams Audio"**,
  Teams' own virtual device (the guard had to take it back four times during the
  call). The stop "restored" to it at 17:20:30; the snapshot at 17:20:36 already
  showed "Meeting Output BT", and the next recording at 19:30 started from it. Our
  code did not switch it back (the guard was dead, nothing else calls
  `set_output`), so the meeting app did. Same virtual previous device on 2026-12-03.
- The configured `idle_output_priority` named the user's desk speaker with its
  maker's prefix; macOS lists it without. It never matched in 70 stops. A name list
  works on one machine at best.

The rule is now written without device names (`audiodev.idle_output`):

1. the output used before the recording, if still connected and a **real**
   device — not a Multi-Output/Aggregate and not a virtual device;
2. `idle_output_priority` if the user set one (real devices only);
3. the built-in speaker;
4. the first real device.

"Real", "virtual" and "built-in" come from CoreAudio's transport type
(`system_profiler SPAudioDataType -json`, measured 0.14–0.22 s) and the device UID
(`SwitchAudioSource -f json`, ~0.08 s): Multi-Outputs have UIDs starting with
`~:AMS2_`, the built-in speaker is `BuiltInSpeakerDevice`, localised name or not.
If the transport type cannot be read, UIDs alone still recognise both.

Two things it refuses to do (`restoreout.py`, negative tests first in
`tests/test_output_restore.py`): it only switches away from **our** Multi-Output —
a device the user, macOS or a meeting app selected before the stop is left alone —
and it never touches the output while a recording is active. After the stop a
detached `restoreout.py settle` looks again at 3, 8, 15, 30 and 60 s; if the output
went back to a Multi-Output it restores once more (at most twice), and it stops
watching as soon as a recording starts or another real device is chosen. Every
decision is an event: `cikis.geri_alindi`, `cikis.dokunulmadi`, `cikis.geri_dondu`,
`cikis.izleme.bitti`. The 60 s window is a guess around one measured 6 s case;
the `cikis.geri_dondu` events will tell whether it is too short.

Known trade-off: a virtual device chosen on purpose as the everyday output (an
audio router such as Background Music) is not returned to; the built-in speaker
is. Listing it in `idle_output_priority` does not help, because that list also
skips virtual devices — if anyone needs it, it has to be an explicit option.

---

## Automatic start and stop

### Flapping: 67 folders from one meeting

A customer call produced **67 separate folders** in 73 minutes, each about 41 seconds.
The chain: the meeting app sent audio straight to the headset instead of the
Multi-Output → the watched OUTPUT device looked permanently idle → stop after 25 s →
microphone still held by the app → start after 15 s → a 45-second loop.

The same root cause destroyed the audio: with nothing reaching BlackHole, 67 of 70
folders had a `sys.wav` averaging −71 dBFS. The far side was never recorded.

**Do not try to solve this with a level threshold.** Measured in a real meeting: the
microphone's 45-second-window RMS had a median of **−64.9 dBFS** and a minimum of −98.
Silence and speech cannot be separated by level.

The rule used instead is threshold-free: *if we restart immediately after stopping, the
stop signal is wrong.* After `flap_max` of those, the signal is distrusted for the rest
of the session, recording is held open, and a notification is sent. Worst case becomes 3
folders instead of 67. `tests/test_flap.py` simulates exactly that scenario.

*Trap when writing such a test:* if `stop_device` is not given explicitly, the profile
lookup consults the real device list, finds nothing in a test, and stopping is disabled —
so the test passes without testing anything. That happened in the first version.

### Recording that never stops

Menu bar log over several months: **168 starts, 140 stops**. Twenty-eight recordings
were never stopped automatically. One of them, reconstructed from the guard log:

| time | event |
|---|---|
| 16:19:57 | watcher started the recording |
| 17:46:31 | microphone silent for 2 minutes (Bluetooth HFP dropped) |
| **18:13:26** | guard switched the output profile from the headset Multi-Output to the speaker one — which is exactly the moment the headset disconnected |
| 18:36:40 | the recording finally stopped, 23 minutes later, by hand |

Mechanism: the stop signal is the OUTPUT device going idle for 25 s, and which device is
watched is re-evaluated every loop. Once the headset is gone, the watched device becomes
the laptop Multi-Output, and anything that makes a sound — a notification, a browser
tab, music — keeps it busy. The 25-second gap never happens.

**Level could not have revealed this either:** the extra recorded time read −27.7 dBFS
on sys and −33.1 on mic. Real audio, not silence.

The added signal is binary and threshold-free: *did the DEVICE the recording is using
disappear from the device list* (`guard.stop_on_mic_gone`, `mic_gone_s: 90`). Two traps,
both covered by tests:

1. **Never stop over a device that was not seen at least once during the recording.**
   Device-name matching is exact; a mismatch would otherwise cut every recording after
   90 seconds.
2. **Watch the highest-priority device the recording has used, not the current one.**
   When the headset drops, `_recover_mic` moves the stream to the built-in microphone
   and the state's device name changes — follow that and you never see the disconnect.

*A measurement trap discovered here:* file modification time is **not** the end of a
recording. A recording that looked like it had run 64 minutes long turned out to have
stopped 41 minutes earlier; the late mtime came from the user trimming the files by hand
in an editor. The authoritative source is the last `time=` line in `sys.ffmpeg.log`.

### "Do not record this conversation" is a timed pause, not a duration limit

First implemented as "stop the recording after N minutes" — wrong. The actual need has
three parts and all three are required: stop the current recording, keep the watcher
from restarting it, and **turn itself back on**. `meet snooze <min|off>` does all three.

The reason the permanent switch was not the answer is worth recording, because it is a
design lesson rather than a technical one: the user did not use it because they were
afraid of forgetting to switch it back. **A control that reverts by itself gets used; an
equivalent permanent switch does not.**

### Any test that opens the microphone triggers auto-recording

The sync tests above started three unwanted recordings. Worse, killing a test left its
ffmpeg children alive, holding the microphone and triggering more. When writing a new
measurement tool: call `meet snooze <duration>` at the start, `snooze off` and `pkill`
the children at the end. `bin/_synctest.py` does this — copy the pattern.

---

## Transcription

### VAD is mandatory

In a two-channel recording each channel is silent for more than half the time, and
whisper hallucinates loops in long digital silence — in one test it repeated the same
phrase thirty times and shifted timestamps by 20 seconds.

### What costs time is the NUMBER of windows

Whisper pads every window to 30 seconds internally, so a 9-second window costs as much
as a 30-second one. Measured on a real 50-minute recording:

| `vad_join_gap_s` | windows | padded model work |
|---|---|---|
| 1.0 | 199 | 100 min |
| 3.0 | 140 | 70 min |
| **5.0** | **114** | **57 min** (chosen) |
| 8.0 | 103 | 52 min (diminishing) |

Theoretical floor is 58 windows. Going further means packing non-adjacent speech regions
into single windows and mapping timestamps back — up to 3.4x, but complex.

### Language must be decided per window

Locking a channel to one language makes whisper **translate** foreign speech instead of
transcribing it. Keep `language_detect: window`.

But short windows cannot be trusted. Measured across 86 meetings, on channels whose
other side was ≥90% one language:

| | wrongly labelled | correctly labelled |
|---|---|---|
| lines | 741 | 10,813 |
| median duration | **0.7 s** | 2.5 s |
| median words | **2** | 7 |
| ≤3 words | **75%** | 23% |
| filler sounds ("Mm-hmm") | **39%** | 0% |

At 0.7 seconds the detector is a coin flip, and when it lands wrong whisper *invents*
plausible filler in the wrong language ("Mm-hmm", "Thank you", "Welcome to our class").
The label agrees with the text, so it cannot be caught afterwards. Long windows are
fine: only 7% of mislabelled lines had 8+ words.

Fix: windows under `lang_trust_min_s` (1.5 s) are pulled to the meeting's dominant
language, derived from the **long windows of the microphone channel** — close-miked and
clean, where the loopback is compressed and noisy. This is why the microphone is
transcribed first. The language is never *locked*, and if the dominant language does not
hold `lang_prior_min_share` (70%) of the long windows, no prior is produced at all —
that is a genuinely bilingual meeting.

### The prompt leaks into the transcript

On a real 97-minute recording, whisper wrote the `initial_prompt` term list into the
transcript three times as if it had been spoken, in low-signal windows. `_is_prompt_echo`
catches it by stripping known terms and punctuation and checking whether anything of
substance remains. `tests/test_prompt_echo.py` tests both real leaks and sentences where
those terms occur naturally — **the second group matters more**, because a false
positive deletes real speech.

### A glossary never hurts, a long prompt does

See [docs/GLOSSARY.md](docs/GLOSSARY.md) for the measurements and the four rules that
each came from a correction rule causing real damage.

---

## Diarization

Use `pyannote/speaker-diarization-community-1`: CC-BY-4.0, free, fully local, runs on
MPS, and measurably better than 3.1 (AMI IHM 18.8% → 17.0%, AliMeeting 24.5% → 20.3%
DER).

**`speaker-diarization-precision-2` is a paid model that runs in pyannoteAI's cloud.**
Be careful when changing the model name.

Diarization produces hundredth-of-a-second turns at breath pauses and splits one speaker
in two; those stick wrong labels onto transcript segments. `min_turn_s` and
`merge_gap_s` clean them up.

### One person, several labels

Reported as "it thinks there are more speakers than there were". Measured on 45 meetings
(2026-12-07 to 12-28) with the voiceprint model already inside community-1, so nothing
new is downloaded. Who was who came from the action-item reports ("likely …"), not from
hand labelling, and thresholds were chosen on the same meetings; treat the counts as
optimistic.

| Voiceprint similarity (cosine), at least 30 s of voice each | median | extreme |
|---|---|---|
| same person, two meetings | 0.85 | 5th percentile 0.58 |
| different people, two meetings | 0.16 | highest 0.61 |
| different people, one meeting | 0.20 | highest 0.50 |

- **Joining labels of one meeting at 0.60** took 176 labels to 140. No two people with
  different names were joined, and all five meetings whose report said "these labels are
  all one person" came down to one.
- **Tuning the clustering did not do it.** On two one-person meetings, threshold 0.6–0.8,
  Fa 0.03–0.07 and Fb 0.8–8 took 3 labels to 2 at best, never to 1.
- Groups are compared by their mean, never by their closest pair, so A~B and B~C cannot
  chain two different people together.

### Naming speakers by voice

Samples per person in `<meetings_dir>/_voices/<Name>/`. Each meeting was tested without
its own sample, with 36 samples of 15 people:

| | |
|---|---|
| people with a sample | 66 of 69 named correctly, 3 left as a label, 0 wrong |
| people without a sample | 20 of 20 left as a label |
| every named speaker again, with that person's samples removed | 89 of 89 left as a label |

**Why 0.65 and not 0.60:** at 0.60 two strangers were given somebody else's name (0.605
and 0.615). At 0.65 none were, with no correct name lost. The runner-up must also be
0.10 behind; one speaker stayed unnamed for that reason alone.

Refusals, all tested: less than 10 s of voice, less than 20 s of samples, samples in one
folder that do not resemble each other (below 0.45; two clearly
different voices were found under one first name), a second label that resembles an already used name, and cutting a sample
from audio that was trimmed after diarization. If the step fails, the transcript keeps
the plain labels. It takes 1–4 s per meeting.

### pyannote reported usage by default

pyannote.audio 4.x ships with telemetry on: every run sent the recording's duration, the
speaker-count settings and the version to `otel.pyannote.ai`. No audio and no text, but
the README promised there was no such request. `src/diarize.py` now switches it off before
pyannote is imported.

---

## Splitting and trimming

Two meetings recorded into one file are separated **at the transcript level — no
re-transcription needed**. `transcript.json` carries `start`, `end`, `lang`, `speaker`
and `channel` on every row, so all of the metadata can be recomputed exactly.

Three design decisions, each corrected by use:

1. **The audio is cut, not copied.** `-c copy` at the split point, no re-encoding; the
   two halves together are the same size as the original. The first version did not
   touch the audio at all, which meant pointing both halves at one file — worse.
2. **The split happens exactly where you say.** A version that aligned the second half
   to its first speech was wrong: a deliberate silence at the start of the second
   meeting is part of that meeting, and skipping it moved the folder's timestamp to the
   wrong time. A second half whose transcript starts at 00:00:25 is correct behaviour.
3. **Speaker labels are never renumbered.** The same label means the same voice; the
   second half starting at SPEAKER_02 is normal.

Splitting a **part** extends the series rather than starting a new one: the front piece
stays in place, the back piece takes the next number, later parts shift up. Two traps,
both tested: the back piece must be cut **first** (the front piece is the source, and
ffmpeg cannot read and write the same file — write to a temp file and replace), and the
stale `*-transcript.raw.md` must be deleted or term correction will write the old longer
text back over the trimmed one.

Reconciliation is mandatory and automatic: the halves' segment counts and language
distributions must add up to the original's metadata, or the tool stops before writing.

---

## CoreAudio and Bluetooth traps

**The four-character code matters.** `kAudioDevicePropertyDeviceIsRunningSomewhere` is
`gone` — not `goon`; `goin` is `kAudioDevicePropertyDeviceIsRunning`, a different thing.
With the wrong code the call returns an error, and code that turns errors into `False`
concludes "no device is in use" and auto-recording silently never triggers. This
happened. `audiowatch.selftest()` now catches it at service start — **never swallow an
error in a CoreAudio read**.

**BlackHole reads exactly −180 dBFS when idle.** It is virtual, so it has no noise
floor, which means "nobody is speaking" and "no audio is reaching us at all" are
indistinguishable by level. Watching for silence produces false alarms — this was tried
and reverted. The right diagnostic is the loopback self-test: play a quiet tone at the
start of the recording and check BlackHole heard it.

**…but look where the tone actually landed.** The self-test read the last 1.5 s
of sys.wav 1.2 s after `afplay` returned. ffmpeg buffers its WAV output, so on
2026-12-21 the tone was not in the file yet: the tail was the −76 dBFS before
it (threshold −75) and the menu said "Loopback çalışmıyor", while the tone sat
at second 20.25 at −51 dBFS and the far side gave 601 transcript lines. The
test now remembers the file size before playing and searches everything
written after it in 0.25 s windows, waiting up to `loopback_wait_s` (8 s); it
warns only if that much new audio arrived and none of it reached −75 dBFS. If
the file did not grow, it says "could not verify" and does not guess. Every
run is logged as `loopback.test`. The buffering is inferred from the numbers
above, not measured directly.

*Correction 2026-12-22:* the first version of that search started half a
second before the pre-play file end "in case the tone straddled a buffer".
It cannot: bytes written before `afplay` started cannot contain the tone. On
2026-12-22-1334 the file did not grow at all in 1.7 s and the old far-side
audio in that half second (−73.5 dBFS) passed the test as "verified". A
false "verified" is worse than a false alarm. Only bytes written after the
pre-play end count now.

**The far side is silent while you present.** On 2026-12-22-1334 the
operator shared their screen and talked; the far side was at −80 dBFS from
18:03 to 22:08 while the microphone sat at −20 dBFS, and the menu said
"Karşı taraf KAYDEDİLMİYOR" until the end of a 109-minute meeting. All 13
far-side silences of 60 s or more in that recording fell while the operator
was talking; the far-side channel carried speech in 33% of the meeting.
Far-side silence now counts only in polls where you are not talking either
(`you_talk_db`, −50); your talking pauses the count, only far-side sound
resets it. Measured over 5 meetings, silence accumulated that way peaked at
44 s against the 120 s threshold. Replayed over 16 meetings, the new rule
warns once (2026-12-16-1621, a 175 s stretch in which nobody spoke on either
channel); the old rule warned in 3. The warning also clears when the far
side carries voice again, with the same level-and-correlation test as the
microphone warnings, and it is not given once the meeting app has released
the output device.

**Bluetooth measurement trap.** Right after an audio path change, a headset microphone
opens as a device, reports the correct sample rate, and sends **zero samples** (−91
dBFS). Once the path settles it works fine (−28.6 dBFS). **Wait at least 20 seconds
after any device change** before trusting a measurement. This trap was fallen into once
and a wrong diagnosis was reported.

**A Bluetooth headset can go digitally silent while you are only listening.**
The dead-stream rule (−80 dBFS for 12 s → rebuild) cannot tell that from a
torn-down HFP stream. Measured on the operator's headset, 2026-12-02…16:
all 385 rotations were triggered by digital silence; in five meetings 53
silences of 12–43 s came back to speech level **in the same stream**; in six
meetings 130 of 207 rebuilt parts were rebuilt again without ever producing a
sound (one rebuild every 43 s while listening); and where the 40-rebuild
ceiling was reached, the final unrotated stream ran for 49 minutes and
recorded 3,058 words. `size=` kept growing through the silence in all 168
rotated parts checked in older logs, so "bytes stopped arriving" is not a
usable signal either.

Rebuilding cannot simply be switched off — a real HFP drop does happen, and on
2026-09-08 the headset only settled on the fifth attempt. So the rule now backs
off: a part that has produced sound is still rebuilt after 12 s; if the new
part also stays silent without ever producing sound, the wait doubles each
time (24, 48, 96 … s) up to `mic_dead_backoff_max_s` (300 s), and any sound
resets it.

**Update 2026-12-21: listen to the far side.** The operator mutes themselves
in Teams and unmutes to speak; muted, the headset delivers −97 dBFS. In one
meeting the guard rebuilt the stream 41 times and warned "sürekli kopuyor"
seven times, while speech came back in the same stream in 9 parts after
17–107 s of silence. The 40 gaps cost 15.6 s in total (longest 0.48 s) and
none fell within 1.5 s of a microphone line, so nothing was lost — but the
warnings were wrong. Level cannot separate muted from dead; the far side can.
While it is talking, your silence is normal. If your stream dies while you
talk, the far side waits, and both channels go quiet. So silence now counts
only when `sys.wav` is below −55 dBFS too (`far_quiet_db`), and the long-
silence warning fires after **both** channels are silent for 20 s
(`mic_warn_both_silent_s`), only after the far side has been heard once and
only while the meeting app still holds the output device. A device change is
still moved at once. Replayed through the new functions on 12 recorded
meetings (≈8.5 h): rebuilds fell from 244 to 25; mid-meeting warnings 1 at
20 s, 3 at 16 s; without the output-device check six more warnings would have
fired in the seconds after the goodbye, before auto-stop. Not measured: how
fast this catches a real mid-meeting drop — no verified one is on disk.

**A Bluetooth headset is two CoreAudio devices** — a 1-channel 16 kHz HFP microphone and
a 2-channel 44.1 kHz A2DP output. That is why yours appears twice in Audio MIDI Setup.

**When another app releases the microphone, HFP is torn down and our stream dies.**
Measured: the microphone fell to −94 dBFS at second 30 of a test call and the remaining
24 seconds were empty. The device stays open and delivers nothing. `guard._recover_mic`
catches this in 12 seconds and rebuilds the stream as a new part. −80 dBFS separates
digital silence (−94) from a quiet room (−50).

**Sample-rate differences between Multi-Output members are not a problem.** Switching
mid-recording between members running at 192 kHz and 44.1 kHz was tested; three test
tones recorded cleanly and ffmpeg raised nothing.

**Only one ffmpeg may open a given avfoundation device at a time.** The first version of
one experiment ran four variants in parallel and all four came out silent — that was
contention, not a measurement. Run such tests sequentially. (This is also why ghost
processes are harmful.)

---

## Measurement methodology

**Do not measure CPU with `ps -o pcpu` or `top`.** Run back to back they disagreed
wildly (0.2 / 26.0 / 0.2 / 17.2 for the same process — `ps` reports an average decaying
over the process lifetime, `top` estimates). The only reliable method is the difference
between two `ps -o time` samples, which is what `meet cpu` does.

**A brake should be a rate, not a total.** The microphone-restart quota was a fixed count
of 15. Measured on a 68-minute meeting: restarts were spread across the call, the quota
was exhausted at minute 50, and the last 9 minutes were unprotected. A fixed total
punishes long meetings, while the point of the brake is to stop a runaway loop. It is
now a rate (`max_restarts_per_window` within `restart_window_s`) with the total kept only
as an absolute ceiling. **Do not raise the ceiling on its own** — without the rate brake
that reintroduces the original risk.

**`sys.ffmpeg.log` can be half a megabyte. That is not an error.** It is entirely
`size=… time=… bitrate=…` progress, written with `\r` onto one line. Split with
`tr '\r' '\n'` before analysing it. (Those same lines are what the timeline correction
is built from, so the log is data, not noise — `meet audit` will not delete it before
`timeline.json` exists.)

**Automation that leaves no trace cannot be debugged.** A scheduled report job appeared
to be repeating work; nothing on disk could say what it had done. The fix was a one-line
log entry per run, and the diagnosis followed immediately. Any new scheduled job should
write one.

**When a file appears to change by itself, ask the user first.** Two incidents in this
project were "mysterious" automation that turned out to be the user doing something
sensible by hand. In one of them, code had been added to "repair" the filenames — which
meant the program was quietly fighting its owner. It was removed.

---

## Interface lessons

### Automation that leaves no trace cannot be debugged (again)

Two meetings out of roughly 150 ended up with audio but no transcript. The
recording was complete, the microphone parts were merged, and then nothing. The
transcription step opens its log file *before* spawning, so the absence of that
file proves the code never reached it — and that is all it proved, because
`meet stop` wrote its output nowhere: the watcher captured and discarded it, the
guard sent it to `/dev/null`.

Every stop now leaves `stop.log` in the meeting folder, traceback included, and
the transcription start is verified a few seconds later. The root cause is still
unknown and no guess was recorded; the next occurrence will say.

### And it said: two `pgrep`s matching each other

It happened again three weeks later, and this time the log answered in one read.
Two `meet stop` processes had run **in the same second** — one from the menu bar
button, one from the watcher's "output idle for 25 s" decision. Every line was
written twice, the 33 microphone parts were merged twice (the second merge failed
looking for a part the first had already deleted), and at the end:

```
Bu toplantı için transkript zaten çalışıyor (pid 61592), ikinci süreç başlatılmadı.
Bu toplantı için transkript zaten çalışıyor (pid 61593), ikinci süreç başlatılmadı.
```

Consecutive, short-lived pids — not transcription processes but the two stops'
own `pgrep`s. The duplicate guard runs `pgrep -f "pipeline.py --transcribe
<meeting>"`; `pgrep` excludes itself, but not another `pgrep` running at the same
instant, whose command line contains the pattern as an argument. Each stop saw
the other's `pgrep`, believed a transcription was already running, and gave up.

Two defences. Candidate pids are verified with `ps` and anything that is itself a
`pgrep` or `ps` is discarded — and because the real risk is over-filtering, the
test also asserts that a genuine process carrying the pattern survives the filter.
And stopping is now exclusive per meeting via a lock file, with a stale lock from
a crashed stop taken over, so one crash cannot block every later stop.

A useful reminder when reading these folders: "no transcript" is not one fault.
The same week another meeting stopped at the diarization step because the model
download failed mid-way (`Server disconnected without sending a response`), which
`process.log` says plainly. Which file exists tells you how far it got.

### A microphone can record a healthy-looking level and no speech at all

A forty-minute meeting lost its microphone channel. ffmpeg announced the input as
`pcm_s16le, 16000 Hz, mono, 256 kb/s` and then wrote **512 kb/s** — from the first
progress line onward. Side by side with the same meeting's system channel:

| | microphone (broken) | system (healthy) |
|---|---|---|
| bitrate | **512 kb/s** (expected 256) | 256 kb/s |
| apparent duration | 4800 s (2404 s elapsed) | 2269 s |
| mean level | **−8.4 dBFS** → "healthy" to every check | −23.8 dBFS |
| lag-1 correlation | **≈ 0.00** (white noise) | **0.98** (speech) |
| VAD speech windows | **0** | 77 |

The channel could not be recovered. Four reinterpretations were tried — s16 mono,
s16 stereo (both channels), s32, f32 at two alignments — and whisper hallucinated
on every one of them. The byte pattern is not self-consistent either: in one region
every other 16-bit word is exactly zero, in another both are populated, and values
cluster on multiples of 8192. The data is not valid audio. **The root cause is
unknown and no guess was recorded**: ffmpeg's log does not name the device, only
`-i :5`, and avfoundation indices shift as devices come and go.

The fix targets the signature rather than the cause, because the signature is
unambiguous, free to measure, and was visible half a second into the recording.
The rate is verified when a stream starts, a microphone that fails is retried and
then tried on the next device in the priority list, and the guard keeps watching.
Level checks are blind to this: the broken stream sat at −8 dBFS all evening.

Three things learned building it:

- **Do not measure the file size.** ffmpeg buffers its WAV output. On a live
  capture, `stat` returned 0 for six seconds straight (twelve samples, half a
  second apart, all zero). ffmpeg's own `size=`/`time=` progress counter is
  correct from the first line; read that.
- **The guard's window has to be long.** For the same reason, comparing two
  consecutive four-second guard polls is noise. It compares against the start of
  the current part instead, and waits at least 45 seconds.
- **Chase only "too fast".** "Too slow" is already caught by the existing level
  check; wiring both to the same response means two things reacting to one event.

#### Update 2026-12-16: it was float32, and it is recoverable

The bytes were not garbage. The device delivered **32-bit float** samples while
ffmpeg declared `pcm_s16le` and copied them unchanged: 16,000 samples × 4 bytes
= 512 kb/s. The clues were all in the table above — every other 16-bit word is
zero (the low half of a float's mantissa), values cluster on multiples of 8192
(the high half: `0x3800` = 2⁻¹⁵ = 1/32768). The f32 reinterpretation failed
because of alignment: the WAV header ffmpeg writes is 78 bytes, not 44, and
78 is not a multiple of 4, so reading raw data from the start of the file as
f32 is two bytes off. Read from the `data` chunk, 85 of 86 loud one-second
blocks have speech-like correlation and the file lasts 2,400.3 s against a
wall clock of 2,400.8 s.

It was not one meeting either. A scan of every folder found the 2× signature
in six; four are this exact float32 case (2026-10-09-1832, 2026-12-02-1002,
2026-12-02-1556, 2026-12-11-1830 and its split half), two are something else
(2026-10-06-1001 is 4% invalid even as f32; 2026-09-30-1400 is 1.67×, not 2×)
and are left alone. `meet repair-mic` checks three conditions before touching
anything — 2× byte rate, noise as s16, valid speech as f32 — renames the
original instead of deleting it, and leaves `mic.repair.json` so the timeline
reads the part log's byte counts as 4-byte samples (without that, the map
believes the file is twice as long and still passes the 80% coverage check).
All six happened before the ffmpeg 9.1 upgrade and before the start-time rate
check; none since.

**Update 2026-12-21: it came back, in one part.** In 2026-12-21-1559 (ffmpeg
Lavf63.16.100) only part 5 of 42 came in as float32: 102.4 s as s16 against a
51.6 s wall-clock slot, −16 dBFS noise. Read as f32 it is 51.2 s of headset
silence (−97 dBFS), so nothing was lost, but the merge laid 102 s of noise
into mic.wav over the next two parts. A whole-file check cannot see one bad
part, so the merge now checks each part (`repairmic.part_f32_verdict`): 2×
its slot, noise as s16, valid as f32, and the f32 length within 90–102% of
the slot; a part with loud blocks must also be ≥90% speech-like. Over the 42
parts of that meeting it picks part 5 and nothing else. The original stays
as `mic.partNN.f32-as-s16.wav`, and `mic.parts.json` marks the part
`log_bytes_per_sample: 4` for the timeline.

### A dialog is not the only thing a customer can see

The channel-stall dialog went into a real meeting hours after it was written, and
it fired while the user was listening rather than speaking — with his screen
shared to a customer. Two separate lessons:

**The detector was wrong.** When you stop speaking, a Bluetooth headset
microphone drops to digital silence, the guard rotates the microphone onto a new
part, and the new part's progress log starts at zero. The "has this channel moved
forward?" test compares against the highest value seen, so it could never be
satisfied again, and 150 seconds later the channel looked stalled. A rotation is a
fresh start; silence is already the level check's job. The baseline now resets
when the part changes — the same rule the data-rate check already had, which is
the tell that it should have been obvious.

**Notifications are as public as dialogs.** The obvious fix is to keep the
warning but drop the modal. That's wrong: macOS notification banners appear in a
screen share too. While a recording is running, neither is used. The warning waits
in the menu bar — a `⚠` next to the elapsed time, and a menu entry naming the
action — and the question is asked only after the recording stops. The question
file stays on disk in the meantime, so nothing is lost by waiting.

Worth stating plainly, because it generalises: **during a recording, the screen
belongs to the meeting.** Anything the tool wants to say goes in the menu bar,
which the user looks at when they choose to.

That rule was first applied only to the checks written that day, which was half a
fix: the older warnings still drew banners. It now lives in `notify()` itself, so
every caller gets it for free — warnings queue in the meeting folder and appear
behind the `⚠` in the menu, informational ones go to the log, and the queue is
flushed as ordinary notifications once the recording stops. Deferred, not
discarded, is the distinction that makes this safe: the warning that the far side
is not being recorded has saved meetings before, and it still arrives.

### A warning that cannot clear is a warning you stop believing

Deferring warnings to the menu (above) had a second half nobody wrote: a
deferred warning stayed until the recording ended, even after the problem had
gone. The user reported it on 2026-12-18: *"konuşmadığım durumlarda ünlem
çıkıyor ama konuşmaya başladığımda bu uyarı gitmiyor… sesim kaydedilmiyor mu
şüphesi doğuruyor ve doğrulama şansım olmuyor."* In that meeting
(2026-12-18-1416) the start-up check fired at second 3 because the Bluetooth
headset delivers digital silence while you listen, and the restart brake fired
later; both stayed up for 40 minutes while VAD found 864 s of speech on the
microphone channel.

The guard now takes a microphone warning down when the microphone carries
voice. What "voice" means is the whole design, because clearing a warning while
nothing is recorded would be false reassurance:

| 8 s windows | level | lag-1 correlation |
|---|---|---|
| 2026-12-18-1416, all 549 per part | < −80: 199 · −80…−60: 32 · ≥ −60: 318 | — |
| same, first 30 min, the 264 ≥ −60 | speech peaks −18…−30 | min 0.49, 1st pct 0.81, median 0.92 |
| five float32-as-s16 recordings, 448 each | all ≥ −60 (median −7…−15) | max 0.051 |

−80 (the guard's "not dead" threshold) is wrong for this: it only says "not
digital silence". −60 drops the ambiguous band. And level alone is wrong too —
the broken float32 streams would have cleared every warning. Lag-1 ≥ 0.3
separates them with room on both sides.

Rules that came out of writing the negative tests first: a warning without a key
never clears; "kopma sınırına ulaşıldı" never clears (the guard has stopped
protecting the rest of the recording, a voice now says nothing about later);
"sürekli kopuyor" waits for the brake to release; a warning that comes back is
shown again. Clearings are written to a separate file so that a menu bar still
running the previous version, which reads every line of `.warn.jsonl` as a
warning, does not show them as an untitled `⚠`.

### Three bugs in a row, caught live

The first failure in this project observed while it was still happening, rather
than reconstructed afterwards. The report was "I left the meeting, the app is
still recording, and pressing stop does nothing."

What the disk said:

| | |
|---|---|
| 16:21:12 | the watcher started a recording |
| 16:21:53 | its folder was moved to the Trash from Finder |
| — | ffmpeg kept writing to the same inodes; the audio went on growing **in the Trash** |
| 16:29:03 | the watcher's stop died on the missing folder, leaving **no `stop.log` and no lock file** |
| 16:29:31 → | the watcher skipped stopping every 28 seconds, for 25 minutes |
| 16:42:40 | the user's menu click died the same way |

The absence of `stop.log` is the whole diagnosis in one observation: the stop
never got past its first line.

Three separate faults, each one hiding the next:

1. **`cmd_stop` opened its log before doing anything.** A missing folder took the
   whole command down — before killing a single process. The log is best-effort
   now; the stop says it can't write and carries on. It does not recreate the
   folder, because this project already learned once not to undo what the user
   did to their own files.
2. **The watcher discarded the stop's exit code.** The failure above was invisible
   until the user noticed 13 minutes later. It is checked, logged and notified now.
3. **The "not our recording" guard had no way out.** It exists to stop the watcher
   killing a recording it didn't start, but it cleared its own start time after
   its failed stop while the state file survived — so it refused forever. The
   start time was in the state file all along and is adopted from there. The ghost
   protection stays for the case it was written for: no readable start time, no
   decision.

The underlying rule is one line: **stopping must not depend on anything that can
fail.** Not a folder, not a log file, not an internal variable that another code
path can clear.

The meeting itself was recovered intact. Putting the folder back from the Trash
reconnected the still-running processes to the same files, and the stop then
merged thirty minutes of healthy audio on both channels.

### The event log, and why it took four investigations to write it

Four separate diagnoses in this project ended with "the root cause could not be
recovered": two meetings that never got a transcript, a pause that didn't hold,
a menu that ignored its user, a microphone that recorded noise. Each time the
missing piece was the same — what the machine looked like at that moment, and
what the user had actually clicked.

Every meeting folder now carries an `events.jsonl`, with a second log outside the
folders for things that aren't tied to a meeting. `meet events <folder>` reads
it. It holds a device snapshot taken before, during and after the recording (the
current output, every output, every input with its index, the microphone
priority), each microphone attempt with its measured byte rate, every decision
the guard made, every menu choice, each pipeline stage with its start and end,
and any exception with its traceback.

Three rules, written at the top of `events.py`: writing a log line must never
raise (losing the log beats losing the meeting), event names are stable because
other code and future agents match on them, and **the device snapshot must never
be taken on the UI thread** — it shells out, and a stalled call there freezes the
menu.

It earned its place on the first live test: a six-second recording surfaced
`transkript.baslamadi exit=1 UnboundLocalError`, a bug in the logging change
itself. Under the old setup that would have shown up days later as "this meeting
has no transcript".

### One channel stops, the other keeps going — detect, then ask

Reported behaviour: *"sometimes the durations of sys.wav and mic.wav are very
different — one of them works out that the meeting ended but the other doesn't,
so it keeps going and the meeting never closes."*

The guard now watches both ffmpeg progress counters. If one has written nothing
for 150 seconds while the other is still going, a notification goes out and the
menu bar opens a modal asking whether to stop. Three decisions shape it:

- **If both channels stall, there is no verdict.** That is a sleeping machine or
  a stuck disk, not a channel fault, and a wrong diagnosis is worse than none.
- **The guard never stops the recording itself.** It writes the question to a
  file and the menu bar asks, partly because macOS only allows a modal from the
  main thread, and mostly because the user's standing instruction is that
  nothing gets stopped or cut without being asked first.
- **It asks once per meeting.** Answering "keep recording" ends the matter.

The same applies after transcription: if the recording ends with a long stretch
containing no speech, the tool offers to trim it. The test is the **transcript**,
not the level — the tail often contains notification sounds, a browser, music,
and every level-based rule this project has tried produced a wrong answer.

One measured mistake in that feature: the first version took the longer of the
two channel durations as the recording length. On a meeting whose microphone
channel had been written at double rate, that invented a **36-minute tail that
did not exist** and offered to delete half the meeting. The reference is now the
loopback channel, converted to wall-clock time. Across 235 meetings: three false
positives before, two genuine tails after.

### A frozen menu is a recording that cannot be stopped

On the same meeting, the user could not stop the recording from the menu bar: it
ignored him for some minutes, and he eventually got it to stop by trying the pause
item. The disk says something stronger — that evening there is **no second block in
`stop.log` and no pause file was ever written**. None of the menu commands ran at
all. What finally stopped the recording was the watcher, which lives on a background
thread.

The tick that refreshes the menu ran two device queries every two seconds, each one
shelling out to `SwitchAudioSource` (measured at ~70 ms) **with no timeout**, on the
UI thread. One stalled CoreAudio call is enough to hang the whole menu. This
causality is **not proven** — nothing recorded that moment — but the shape of the
evidence fits it, and the fix is right either way: device info is gathered on a
background thread and the tick only reads the last value, every device call has a
timeout, and any tick taking over a second now writes a line to the log, so the next
report comes with evidence instead of inference.

One consequence worth stating separately: a device query that times out must not be
read as "the device is gone". The mic-gone rule stops recordings, so the query now
has a third answer — unknown — and the rule simply waits for the next round.

### Code that swallows an exception must not assume the next attempt differs

The "pick a meeting to transcribe" menu added above was greyed out and unclickable
for seventeen days: the feature never worked at all, and nobody could tell from the
outside because a disabled menu item looks like a design decision.

In rumps, a menu item that has never had a child has no submenu object yet, and
`clear()` on it raises `AttributeError`. The handler caught that and *returned* —
so the item never got a child, so the submenu was never created, so the next tick
raised the same error. A permanent lock, and macOS greys out an item with neither
a child nor a callback. The sibling menu that handles the same exception with
`pass` had worked correctly the whole time; that was the only difference.

The fix is one word, but the test is the point: it parses the source and asserts
that the `except AttributeError` branch contains no `Return` node. Searching for
text would have been fooled by the word appearing in a comment.

The companion fix is in the UI: the menu used to offer only "transcribe the last
meeting", so a skipped meeting could not be recovered without the terminal — and
that button re-transcribed a meeting that already had a transcript, loading 3 GB
of models to compete with the work the user actually wanted. It now lists meetings
that have audio but no transcript, newest first.

### A pause that did not hold

Pausing automatic recording stopped the current recording, showed the countdown —
and a new recording started anyway. The exact trigger of the reported incident
could not be recovered from the logs, because nothing recorded *which process*
called `meet start`. Three real holes were found in the code, each sufficient on
its own:

- The watcher reset its "microphone active for N seconds" timer only when it had
  started the recording itself. A recording started from the menu bar left that
  timer accumulating for the whole meeting, so the instant it stopped the
  start condition was already true.
- The pause was written *after* the recording was stopped. Stopping clears the
  state in its first second, but merging the microphone parts takes seconds
  longer; in that window neither a recording nor a pause existed on disk.
- A manual start ignored the pause entirely, so the UI could show "paused" and
  "recording" simultaneously.

Fixes: reset the timer whenever a recording is observed; write the pause first;
and make a manual start cancel the pause explicitly while an automatic start
during a pause is refused.

The lasting change is the smallest one: `start.log` and `stop.log` now record the
calling process. **Automation that does not record who triggered an action leaves
you helpless at the next report**, which is exactly what happened here.

### An unreleased fix is an unmade fix

Pushing to `main` is not shipping. Three audiences, and the middle one is the worst:

| who | gets the fix |
|---|---|
| anyone running `git pull` | yes |
| anyone who downloaded a release archive | no — the tag still points at older code |
| anyone doing nothing | **is not even told** — the update check compares the local `VERSION` with the latest *release*, and if both still read 1.0.0 it reports "up to date" |

So `VERSION`, the changelog entry, the tag and the release have to move together.
`bin/_verifypublic.sh` now fails when `main` has commits the latest release does
not, or when `VERSION` and the release tag disagree. Without that check the same
thing recurs silently, which it already did once.

### macOS: modal dialogs only from the main thread

Moving the update check to a background thread moved its dialog there too. macOS
refused (`NSWindow should only be instantiated on the main thread`), the dialog
never appeared, and the thread died silently — visible only as a traceback in the
menu bar log. Background work now queues alerts and the timer callback (which runs
on the main thread) shows them.

A related trap: a rumps submenu cannot be `clear()`ed before it has been added to
the menu; doing it in `__init__` stops the app from starting at all.


**If a button does not do the thing, its name must say so.** The menu item that prepares
an action-item command cannot generate the report itself, because that needs an
assistant session. It used to say it did, and silently appeared to do nothing. It now
says "prepare the command" and shows a modal.

**Show recording and processing at the same time.** Back-to-back meetings mean the
previous transcription is still running while the next recording starts. The menu bar
used to show only progress, and the user reasonably concluded nothing was being
recorded.

**A per-meeting choice must not become a permanent setting.** A manually pinned language
stayed pinned for the life of the process and silently applied to the next meeting. It
now reverts when the recording ends, with a notification.

**Output files carry the meeting's timestamp in their names.** Not a technical decision
— these get emailed to colleagues, and a dozen attachments called `transcript.md`
collide. Writers use `output_path()`, readers use `find_output()` (new name first, then
the old flat name). Do not hard-code these three filenames anywhere.

---

## Open questions

- **`coreaudiod` burns 11–16% CPU while idle.** Measured with nothing playing, no device
  flagged as running and no ffmpeg alive. For comparison, our two capture processes used
  2.0% and 1.2% during a meeting — capture itself is cheap. Eliminated: a broken
  Multi-Output master (tested by switching to plain speakers: still 9.9–15.7%), our own
  processes, an app holding a stream. Next test: `killall coreaudiod` followed by
  `meet cpu`.
- **The root cause of the capture deficit** (5–18% of samples never arriving) is still
  unknown, but it **stopped on 2026-12-14** together with an ffmpeg 8 → 9.1 upgrade and
  a HAL plug-in change (see "Update 2026-12-16" above). Which one is not proven; the
  per-stop record will show if it returns.
- **Two microphone corruptions that are not the float32 case** (2026-10-06-1001,
  2026-09-30-1400). `meet repair-mic` refuses them; nobody has looked further.
- **Whether the ghost-ffmpeg leak ever caused microphone silence.** Plausible, never
  proven.

---

## Considered and rejected

Proposals that were examined against the measurements above and turned down, so
they are not re-proposed without new evidence. Decided 2026-12-16.

| proposal | decision | why (measured) |
|---|---|---|
| Lower `vad_join_gap_s` 5.0 → 1.0 to speed up transcription | rejected | Transcription is not slow (median 0.12× real time over 35 meetings), and 1.0 means 199 windows / 100 min of padded work against 114 / 57 at 5.0 — 1.75× slower. |
| Stop the recording when the microphone has been silent for 2 minutes | rejected | Never stop without asking. The headset is digitally silent whenever the operator listens (see Bluetooth traps); a 45 s mic window has a median of −64.9 dBFS. |
| Put the ~200 glossary terms into whisper's `initial_prompt` | rejected | 10 terms 9/10 correct, 27 or 40 terms 6/10; long prompts leak into the transcript. Limit is 16 (docs/GLOSSARY.md). |
| Correct ASR errors by fuzzy matching | rejected | Would have rewritten "insight" ×80, "pilot" ×38, "of" ×1015 in 82 real transcripts. A tool that *suggests* candidates for a human to verify is still welcome. |
| Measure the channel data rate with `os.stat()` | rejected | ffmpeg buffers WAV output; `stat` read 0 for six seconds. The progress counter is right from the first line. |
| Switch diarization to `speaker-diarization-precision-2` | rejected | Paid, runs in pyannoteAI's cloud — audio would leave the machine. No measured diarization problem. |
| Trim the silent tail automatically | rejected | Never cut without asking. The first detector invented a 36-minute tail; the current offer-and-ask flow worked when it was needed. |
| CPU alarm in the guard using `ps -o pcpu` | rejected | `ps -o pcpu` gave 0.2 / 26.0 / 0.2 / 17.2 for one process; the capture processes use 1–2%. No CPU incident on record. |
| `meet events --since <time>` | deferred | Harmless, low value (per-meeting logs are small). If done: define the day for a bare time, read the rotated `.jsonl.1`, never hide lines without a timestamp. |
