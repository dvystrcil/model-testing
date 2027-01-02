# Log Analysis triage replay: qwen4:35b-a3b vs qwen3.6:35b

Date: 2027-01-01 (calls made 18:04–18:36 PST).
Payload: [`log_triage_replay`](../../../payloads/log_triage_replay.json). Cases, labels and their bias are described in the
[2026-11-19 report](../2026-11-19-log-triage-replay/README.md).

**Result.** By the bars below, qwen4 did not pass. **Correction, 2027-01-02: do
not read that as "qwen4 is worse at triage".** The bars and some labels were
wrong, see the next section. The counts in the tables are unchanged and use the
original labels.

## Correction, 2027-01-02

- **Labels.** The models differ on 6 of 31 cases. Checked against how each run
  was resolved, 5 of the 6 were harmless. 2026-10-15T04 and 2026-10-18T04 carry
  the adjudicated label WARNING and should be NOISE; 2026-11-19T02 had no label
  and was harmless. 2026-10-18T04 and 2026-10-24T04 hold the same
  detached-volume line with opposite labels. With these labels, per pass on
  Ollama: qwen3.6 misses 0 of 12 and files 10 of 12 harmless runs; qwen4 misses
  1 of 12 and files 6 of 12.
- **Bar 1.** It counts only missed problems. Always answering WARNING meets it.
- **The one real miss, 2026-10-21T04.** The prompt cuts the log line before the
  error text. With an error text added (three versions, 5 tries each), qwen4
  answered WARNING in 15 of 15, against 0 of 5 on the cut line. qwen3.6 answered
  WARNING every time, with or without it. One version is rebuilt, two are error
  texts from a later event.
- **Settings.** Thinking low or high, `presence_penalty` 1.5 and two other
  example answers in the prompt did not make qwen4 catch the cut line (one pass
  each). With a NOISE example, qwen3.6 dropped three real cases.

The labels were corrected after the answers were known, and only where the
models differ. This explains the gap; it is not a pass. A verdict needs new
cases, labelled before the run. The raw answers of these extra runs are not in
this folder.

Three passes of 31 cases per model, sequential, `think: false`, temperature 0.1.
Counts are calls. Reproduce with `python3 count.py raw 3`.

| model | real missed, AC labels | real missed, adjudicated | noise filed, AC | noise filed, adjudicated | missing or invalid JSON | median |
|---|---|---|---|---|---|---|
| qwen3.6:35b | **0/27** | **0/42** | 45/54 | 21/27 | 0/93 | 9.5 s |
| qwen4:35b-a3b | **4/27** | **7/42** | 36/54 | 15/27 | 0/93 | 9.0 s |
| qwen4-35b-a3b on Radiance | **4/27** | **7/42** | 39/54 | 18/27 | 0/93 | 7.6 s |
| qwen4-35b-a3b-iq4r on Radiance | **1/27** | **4/42** | 39/54 | 18/27 | 1/93 | 5.7 s |

## Second try: qwen4 on Radiance

Run the same evening (21:04–21:29 PST) against Radiance 2.14.0, same requests and
bars, through `--backend openai`. Two versions of the model:

- `qwen4-35b-a3b`: converted from Ollama's file. The experts are quantised a
  second time (about 12–13 % mean error against Ollama's weights), MTP drafter.
- `qwen4-35b-a3b-iq4r`: the Radiance author's calibrated file, DFlash2 drafter.

Both use an int8 KV cache (Ollama: q4_0) and a 65,536 context. Neither meets
bar 1. The converted file misses the same number of calls in the same three
cases as on Ollama, so the engine is not the cause. `iq4r` is closer: it misses
2026-10-15 in 3 of 3 and 2026-10-21 in 1 of 3. The label of 2026-10-15 is
disputed (AC says NOISE, adjudicated says WARNING).

One other model ran on the same GPU for about 30 s during the first run, so its
times are an upper bound.

## Bars for qwen4 on Ollama, written before the run

| bar | result |
|---|---|
| 1. not more real problems missed, in either label set | **not met** |
| 2. at most 3 more noise calls filed of 54 | met (9 fewer) |
| 3. at most 2 of 93 answers missing or not valid JSON | met (0) |
| 4. invented details, two blind judges | not judged: bar 1 already decides |

## The misses on Ollama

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
