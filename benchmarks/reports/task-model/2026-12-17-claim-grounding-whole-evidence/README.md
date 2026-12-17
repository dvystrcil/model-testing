# 2026-12-17 — Claim grounding with the whole evidence: split-then-decide does not beat the qwen4 judge

**Question** (AC1 follow-up, https://github.com/dvystrcil/homelab/issues/3049): in [AC1](../2026-12-16-claim-splitting-decision-vs-judge/README.md), the laptop could not show the decision model real-sized evidence. In 18 of 27 answers, it was trimmed to keyword windows. Does split-then-decide beat the qwen4 judge when the decision model sees **all** the evidence?

This re-runs only the 942 trimmed decide calls, with the whole evidence, on max-01's `llama-server` (AC2). Everything else is AC1's: answers, labels, splits, prompt, model, the qwen4 judge's results and the scorer.

## Answer, short

- **No.** On the 18 answers with large evidence, the judge caught **42 of 87** bad claims with **22** false alarms. Line split → decide caught **37** with **30**; qwen4 split → decide caught **35** with **33**.
- **Over all 27 answers, the judge still leads:** 49 caught / 25 false alarms, against 47 / 34 (line split) and 44 / 39 (qwen4 split).
- **The whole evidence cut false alarms, as AC1 expected.** On pieces that hold only grounded claims, line split went from 10.5% to 8.1% flagged, and qwen4 split from 9.4% to 6.5%.
- **It also cut catches.** AC1's trimmed runs caught 12 more bad claims (line) and 5 more (qwen4 split). They caught them because the trimming hid the context. With all the context, the model passes claims that are *nearly* supported: an "ex-tax" price that is really the tax-included one, "All 247 apps are Synced" when the data only shows none OutOfSync, a non-verbatim quote.
- **AC1's small-evidence lead (10 vs 7 of 13) is unchanged, but it does not hold at scale.** Those 9 answers were not re-run.
- **The two still catch different claims.** Judge and line → decide together catch 67 of 100. Either one alone catches at most 49.
- **Split-then-decide is much slower on real evidence.** A line split → decide pass over one large answer took a median 313 s on max-01 (54–1,720 s). The judge took a median 23 s per answer.

So keep the qwen4 judge. Split-then-decide with Nemotron Decision 8B is not a replacement on real Cluster and Tech Radar evidence.

## What was run

| | AC1 (2026-12-16) | this run |
|---|---|---|
| server | laptop RTX 2070 8 GB, llama-server b13378 CUDA | max-01 Radeon 8060S (ROCm0), `ggml-org/llama.cpp:server-rocm-v1.2.0` pinned by digest (llama.cpp `7b923e60`) |
| ctx / batch / ubatch | 6,144 | 49,152 |
| model, prompt | Nemotron 3.5 Decision 8B Q4_K_M, phrasing A + the same `INSTR` | identical (the `RULE`/`INSTR` text was compared byte for byte) |
| evidence | trimmed to keyword windows when over 5,744 tokens | whole; the largest call was 43,852 tokens. A call that did not fit would have stopped the run, never been trimmed (none did). |
| calls | 1,200 | the 942 trimmed ones (545 line/sentence, 397 qwen4 split) |

[`decide_whole.py`](decide_whole.py) reads AC1's decide output. For each trimmed row, it replaces the answer with the whole-evidence one. It keeps AC1's answer for every untrimmed row, because the model and input were already the same.

**Control.** To check that keeping those rows is sound, the 258 untrimmed rows were also run on max-01. None of the 258 flags changed, and the largest change in `p_true` was 0.059. The laptop CUDA build and max-01's ROCm build answer identically on the same input.

**Groups.** "Small" is the 9 answers that neither AC1 run trimmed (13 bad claims). "Large" is the 18 answers trimmed in either AC1 run (87 bad claims). AC1's table used this grouping. [`compare.py`](compare.py) reproduces every AC1 number in it before it scores this run.

## Results

Bad claims caught and false alarms, by evidence group. The judge's numbers are AC1's own (not re-run).

| method | large: caught / false alarms (87 bad) | small: caught / false alarms (13 bad) | all 27 answers (100 bad) |
|---|---|---|---|
| qwen4 judge | **42** / **22** | 7 / 3 | **49** / **25** |
| line → decide, whole | 37 / 30 | 10 / 4 | 47 / 34 |
| line → decide, AC1 trimmed | 49 / 37 | 10 / 4 | 59 / 41 |
| qwen4 split → decide, whole | 35 / 33 | 9 / 6 | 44 / 39 |
| qwen4 split → decide, AC1 trimmed | 40 / 43 | 9 / 6 | 49 / 49 |
| sentence → decide, whole | 45 / 70 | 10 / 11 | 55 / 81 |
| sentence → decide, AC1 trimmed | 53 / 75 | 10 / 11 | 63 / 86 |

The qwen4 split still drops 26 bad claims before any check runs (AC1), so its ceiling is 74.

**False-alarm rate on pieces that hold only grounded claims** (large group):

| splitter | pieces | AC1 trimmed | whole |
|---|---|---|---|
| line | 124 | 13 (10.5%) | 10 (8.1%) |
| qwen4 split | 340 | 32 (9.4%) | 22 (6.5%) |
| sentence | 189 | 29 (15.3%) | 24 (12.7%) |

AC1's README gave 11% / 10% here, from 117 and 325 pieces. It assigned some pieces to the other group, probably per call rather than per answer. The flagged counts are the same (13 and 32).

**What changed when the evidence went whole** (re-run calls only):

| splitter | calls | flagged, trimmed → whole | flag → pass | pass → flag |
|---|---|---|---|---|
| line | 218 | 66 → 50 | 25 | 9 |
| sentence | 327 | 115 → 104 | 35 | 24 |
| qwen4 split | 397 | 76 → 61 | 21 | 6 |

**Overlap with the judge** ([`caught_sets.py`](caught_sets.py)):

| | both | decide only | judge only | together |
|---|---|---|---|---|
| line → decide, AC1 trimmed | 33 | 26 | 16 | 75 |
| line → decide, whole | 29 | 18 | 20 | **67** |
| qwen4 split → decide, AC1 trimmed | 30 | 19 | 19 | 68 |
| qwen4 split → decide, whole | 27 | 17 | 22 | 66 |

The whole evidence made line → decide lose 13 catches and gain 1. The judge caught 4 of the 13 lost ones.

**Judge and decision model together** ([`union.py`](union.py)): a bad claim counts as caught if either one flags it, and the false alarms add up. No new model calls were needed.

| | large: caught / false alarms (87 bad) | all 27 answers (100 bad) |
|---|---|---|
| qwen4 judge alone | 42 / 22 | 49 / 25 |
| judge + line → decide, whole | 56 / 52 | 67 / 59 |
| judge + qwen4 split → decide, whole | 56 / 55 | 66 / 64 |

Adding line → decide to the judge catches 18 more bad claims and raises 34 more false alarms: about 2 false alarms per extra catch. It also adds a median 313 s of decide calls per large answer.

## What it shows

- **Trimming made the decision model flag claims it could not see support for.** That raised false alarms and, by chance, caught some bad claims that sit close to real evidence. AC1 counted those as catches. With the whole evidence, most of them pass.
- **The lost catches need reasoning, not lookup.** The 10 lost line pieces checked by hand (locally; the text stays private) are: wrong "ex-tax" prices next to the real tax-included ones, plus their currency conversions; 3 "All N apps Synced" claims (owner rule 1); a non-verbatim quote; "the only in-stock source"; "not on any deal list"; and a date that contradicts the digest. In each, the evidence holds something close to the claim. A model that answers "is this directly supported?" against 20–40k tokens of related text passes them.
- **The two checkers miss different claims.** 20 bad claims only the judge caught, and 18 only line → decide caught. Running both catches 67, at the cost of both false-alarm sets and the decision model's run time.

## What it doesn't show

- **Label sensitivity.** AC1's table of rule flips was not recomputed: the alternate label sets are not in the saved data. 3 of the 13 lost catches are rule-1 "All Synced" claims, so flipping rule 1 would narrow the gap. It would not reverse it: the judge leads by 5 on large evidence and has fewer false alarms.
- **Another decision prompt or model.** Phrasing A was kept so the runs compare. A prompt that names "a near match is not support" might win back the lost catches. That is a new experiment.
- **Why long calls slowed down.** Per call: median 18 s under 10k tokens, 26 s at 10–20k, 42 s at 20–30k, 134 s at 30–40k and 524 s at 40–44k. Yesterday's single measurement was 95 s at 37,196 tokens. Ollama shared the GPU (time-slicing) during the run, so contention is possible. This was not investigated. The 942 calls took 9.65 h, against an estimated 6.3 h.

## Running it again

1. Set llama-server `replicas: 1` in a dvystrcil/ollama PR (as https://github.com/dvystrcil/ollama/pull/72), and wait for the pod to be ready. The `ollama` app self-heals, so `kubectl scale` is reverted.
2. Confirm the GPU: `kubectl -n ollama exec deploy/llama-server -- /app/llama-server --list-devices` lists ROCm0.
3. Keep a port-forward up in a loop: `kubectl -n ollama port-forward svc/llama-server 18089:80`.
4. Run [`decide_whole.py`](decide_whole.py) once per AC1 decide file. It resumes per row and retries a dropped connection:
   ```bash
   python3 -I decide_whole.py cases.json decide_script.json decide_script_whole.json http://127.0.0.1:18089
   python3 -I decide_whole.py cases.json decide_llm.json decide_llm_whole.json http://127.0.0.1:18089
   ```
5. Score with AC1's [`score.py`](../2026-12-16-claim-splitting-decision-vs-judge/score.py). Compare by group with [`compare.py`](compare.py), with `LARGE_FROM=decide_script.json,decide_llm.json` (the AC1 files). For the qwen4 split, pass `LLM_MAP=llm_map.json`.
6. Set `replicas: 0` again as soon as it ends (as https://github.com/dvystrcil/ollama/pull/73). llama-server holds about 28 GB of GTT on a control-plane node.
