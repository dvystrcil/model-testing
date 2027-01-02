# Log Analysis triage replay: qwen4:35b-a3b vs qwen3.6:35b

Date: 2027-01-01 (calls made 18:04–18:36 PST).
Payload: [`log_triage_replay`](../../../payloads/log_triage_replay.json). Cases, labels and their bias are described in the
[2026-11-19 report](../2026-11-19-log-triage-replay/README.md).

**Result.** qwen4 is not a replacement for qwen3.6 in this job. It dropped real
problems as NOISE that qwen3.6 filed every time. It also filed less noise.

Three passes of 31 cases per model, sequential, `think: false`, temperature 0.1.
Counts are calls. Reproduce with `python3 count.py raw 3`.

| model | real missed, AC labels | real missed, adjudicated | noise filed, AC | noise filed, adjudicated | missing or invalid JSON | median |
|---|---|---|---|---|---|---|
| qwen3.6:35b | **0/27** | **0/42** | 45/54 | 21/27 | 0/93 | 9.5 s |
| qwen4:35b-a3b | **4/27** | **7/42** | 36/54 | 15/27 | 0/93 | 9.0 s |

## Bars, written before the run

| bar | result |
|---|---|
| 1. not more real problems missed, in either label set | **not met** |
| 2. at most 3 more noise calls filed of 54 | met (9 fewer) |
| 3. at most 2 of 93 answers missing or not valid JSON | met (0) |
| 4. invented details, two blind judges | not judged: bar 1 already decides |

## The misses

| case | label (AC / adjudicated) | qwen4 | what qwen4 wrote |
|---|---|---|---|
| 2026-10-15T04:00 | NOISE / WARNING | NOISE in 3 of 3 | "known benign warning" (Longhorn cannot read the filesystem device type) |
| 2026-10-18T04:00 | WARNING / WARNING | NOISE in 1 of 3 | "expected behavior" (a nightly backup skipped a detached volume) |
| 2026-10-21T04:00 | WARNING / WARNING | NOISE in 3 of 3 | "transient", no sustained failure (CSI plugin volume stats errors) |

These are quiet signals in windows with one to three error groups, not outages.
They are also the case where a wrong NOISE matters, because nothing else in the
window keeps the run from being dropped.

The prompt cuts each log sample at 200 characters. In the 2026-10-21 case that
leaves out the error itself, so both models judged it without seeing it.
