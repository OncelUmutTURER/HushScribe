# When a recording goes wrong

Four tools, in the order you should reach for them.

```bash
meet events <folder>     # what happened, step by step
meet inspect <folder>    # what the audio actually looks like
meet check               # is the installation itself healthy
meet audit [--fix]       # leftovers, ghost processes, stale state
```

---

## 1. `meet events` — the log of what happened

Every meeting folder carries an `events.jsonl` (in `_work/` once the transcript is
done, with the other logs; `meet events` finds it either way). It is the first thing to read,
because it answers the questions that audio files cannot:

- which output device was selected **before**, **during** and **after** the
  recording, and every input device with its index
- which microphone was opened, on which attempt, and at what measured data rate
- every decision the guard made: output corrections, microphone rotations,
  silence warnings, stalled channels
- every choice made in the menu bar — start, stop, pause, language, "transcribe
  this meeting"
- each transcription stage with its start and end, and any error with its
  traceback

```bash
meet events                      # the folder you're in, or the latest meeting
meet events ~/Meetings/2026-08-20-1430-weekly
meet events --global -n 40       # things not tied to one meeting
meet events <folder> --json      # raw lines, for piping into something else
```

Device indices shift as devices come and go, which is why the snapshot records
names *and* indices: ffmpeg's own log only says `-i :5`, and six weeks later
nobody can say what `:5` was.

## 2. `meet inspect` — what the audio looks like

Channel levels, an RMS profile over time (so you can see where digital silence
starts), dropout counts, channel drift against the wall clock, the guard log,
and the device formats ffmpeg actually opened.

Useful rules when reading a folder by hand:

- **A file's mtime is not when the recording ended.** The authoritative source is
  the last `time=` line in `sys.ffmpeg.log`.
- **A half-megabyte `sys.ffmpeg.log` is normal.** It is all progress lines,
  written over each other with `\r`. Split with `tr '\r' '\n'` before counting.
- **BlackHole reads exactly −180 dBFS when idle.** "Nobody is talking" and
  "nothing is reaching us" cannot be told apart by level alone.

## 3. Things that get noticed for you

Some failures are invisible to a human watching the menu bar, so the tool
watches for them and asks:

| what | how it shows up |
|---|---|
| the microphone is producing the wrong amount of data | caught in the first seconds, retried, then tried on the next device; written to `start.log` and `events.jsonl` |
| one channel stops while the other keeps recording | notification, and the menu bar asks whether to stop |
| the recording ends with a long stretch of no speech | after transcription, the menu bar offers to trim it |
| the microphone device disappears (headset in its case) | the recording stops on its own after 90 seconds |
| the loopback is receiving nothing | a warning a few minutes in, with what to check |

**Nothing is stopped, trimmed or deleted without a confirmation.** Every answer,
yes or no, is written to the event log.

## 4. Trimming a tail yourself

```bash
meet trim <folder> --suggest              # find it, change nothing
meet trim <folder> --to 00:36:03 --dry-run   # show exactly what would go
meet trim <folder> --to 00:36:03             # do it
```

Trimming cuts audio and transcript together, re-derives the metadata from the
remaining rows, and marks any existing report as superseded so it gets
regenerated.

## 5. A microphone channel that is twice as long and sounds like noise

Some recordings wrote the microphone at 512 kb/s instead of 256: the file looks
twice as long as the meeting, the transcript has no microphone lines at all, and
`process.log` says the channel has energy but VAD found no speech. In four of
the six known cases the device had sent 32-bit float samples that ffmpeg stored
as 16-bit — the audio is all there.

```bash
meet repair-mic --scan              # list candidates in every meeting, change nothing
meet repair-mic <folder> --dry-run  # measure one
meet repair-mic <folder>            # repair it, then: meet transcribe <folder>
```

It refuses unless three things hold: the byte rate is twice the declared one,
the data is noise when read as 16-bit, and it is speech when read as float.
The original is kept as `mic.f32-as-s16.wav` (renamed, never deleted), and
`mic.repair.json` records what was done. Since the start-time rate check exists
this should not recur; the tool is for recordings made before it.

## 6. If the installation itself is the problem

`meet check` runs 14 checks: the project root, the tools on `PATH`, BlackHole,
the heavy dependencies, the CoreAudio flag, the Multi-Output devices, microphone
selection, the token file's permissions, the meetings folder, the symlink, the
launchd agent, and whether any ghost ffmpeg processes are running.

That last count **must be zero**. If it isn't, no microphone measurement can be
trusted — several clients fighting over one CoreAudio input is enough to make a
freshly opened stream return zero samples. `meet audit --fix` kills them.
