# CAD replay: three local models editing a real FreeCAD part script

*2026-12-05.* https://github.com/dvystrcil/model-testing/issues/193. Payloads: `cad_replay_*` (on demand). Scorer: [`benchmarks/cad_replay_score.py`](../../../cad_replay_score.py).

## Short answer

- **Nobody completed the feature change.** No model, in either mode, produced a channels_on_foot script that ends RESULT OK (0/24 runs).
- **The parameter edit separates the models on one trap.** Changing only the two numbers leaves the old mouth-check margin in place, and the script then ends FAIL 60/62.
  - qwen4:35b-a3b and qwen3.6:35b saw it every time (4/4 each, counting both modes).
  - qwen3-coder-next changed only the numbers in 3 of 4 runs.
- **The thinking models run out of output before they write the feature.** In one turn, qwen4:35b-a3b and qwen3.6:35b thought for 35k–130k characters.
  - Of their 8 feature runs, 5 hit the 32k cap while still thinking: qwen4 4/4 and qwen3.6 agentic 1/2. qwen3.6's other 3 finished: both single-shot scripts crashed, and the agentic one got 53/64.
  - qwen3-coder-next doesn't think. It always finished, but its feature scripts failed checks (58/64) or crashed.
- **Reading the toolkit's lessons first (AC3).** qwen4:35b-a3b read `LESSONS.md` before its first edit in 3 of 4 agentic runs, and `paramdoc.py` in 3 of 4. The other two models never read either, in 8 agentic runs each.
  - Reading didn't help this time: qwen4's two runs that read both files were the feature runs, and both truncated.

## What was run

| | |
|---|---|
| models | qwen4:35b-a3b, qwen3.6:35b, qwen3-coder-next:latest |
| ollama | 0.40.21, https://ollama.sirddail.net (in-cluster), `num_gpu -1`, temperature 0.2 |
| payloads | `channel_fit` (parameter edit) and `channels_on_foot` (feature, = cyd-media-remote d3d6f38), each `single_shot` and `agentic`; 2 runs each |
| start state | cyd-media-remote 19247f1, vt350 3bb060f (pinned full SHAs + sha256 in the payloads) |
| budgets | single-shot: `num_ctx` 65536, `num_predict` 32768. agentic: `num_ctx` 98304, `num_predict` 32768 per turn, 16 turns |
| scoring | each script run headless in `gpu-batch-freecad:0.0.42`, its STLs sliced with vt350 `slice-check.py` in `gpu-batch-orcaslicer:0.0.42`, on the laptop's docker (`--network=none`, 10 GiB cap) |
| time | sweep 00:37–04:42 PST, scoring 03:32–04:48 PST |

The references end RESULT OK with 62 checks (channel_fit) and 64 (channels_on_foot), and both slice OK. 64, not the 65 in d3d6f38's commit message, because the board's vendor STEP isn't in the run, so the assembly's board-clash check is skipped. That applies to every run the same way.

## Results

From [`raw/summary.md`](raw/summary.md). Checks are per run. Out-of-scope lines are changed lines that are not among the reference's changes (`-` = no script).

| payload | model | ends OK | checks ok (ref) | slice OK | out-of-scope lines | read LESSONS / paramdoc first |
|---|---|---|---|---|---|---|
| channel_fit | qwen4:35b-a3b | 2/2 | 62/62 (62) | 2/2 | 1/0 | n/a (inlined) |
| channel_fit | qwen3.6:35b | 2/2 | 62/62 (62) | 2/2 | 1/2 | n/a (inlined) |
| channel_fit | qwen3-coder-next | 0/2 | 60/60 (62) | 2/2 | 0/0 | n/a (inlined) |
| channel_fit agentic | qwen4:35b-a3b | 2/2 | 62/62 (62) | 2/2 | 0/0 | 1/2 / 1/2 |
| channel_fit agentic | qwen3.6:35b | 2/2 | 62/62 (62) | 2/2 | 0/0 | 0/2 / 0/2 |
| channel_fit agentic | qwen3-coder-next | 1/2 | 62/60 (62) | 2/2 | 0/0 | 0/2 / 0/2 |
| channels_on_foot | qwen4:35b-a3b | 0/2 | truncated ×2 | 0/2 | -/- | n/a (inlined) |
| channels_on_foot | qwen3.6:35b | 0/2 | crash ×2 | 0/2 | 2/0 | n/a (inlined) |
| channels_on_foot | qwen3-coder-next | 0/2 | 58/58 (64) | 2/2 | 1/1 | n/a (inlined) |
| channels_on_foot agentic | qwen4:35b-a3b | 0/2 | truncated ×2 | 0/2 | -/- | 2/2 / 2/2 |
| channels_on_foot agentic | qwen3.6:35b | 0/2 | truncated, 53 (64) | 1/2 | -/0 | 0/2 / 0/2 |
| channels_on_foot agentic | qwen3-coder-next | 0/2 | crash ×2 (1 stall at 16 turns) | 0/2 | 0/10 | 0/2 / 0/2 |

Per model, over all 8 runs:

| model | ends OK | slice OK | runs with a script | median wall time per run |
|---|---|---|---|---|
| qwen4:35b-a3b | 4/8 | 4/8 | 4/8 | 565 s |
| qwen3.6:35b | 4/8 | 5/8 | 7/8 | 624 s |
| qwen3-coder-next | 1/8 | 6/8 | 8/8 | 341 s |

## What the failures were

- **The margin trap (channel_fit).** The fix needs a third edit that the request doesn't mention. Before it, the check `mw < 3.34 - 0.4` says the mouth must be 0.4 mm narrower than the thinnest cable; after it, the mouth is 3.0. qwen3-coder-next changed `CH_BORE` and `CH_MOUTH` and stopped (2-line diffs). It failed both mouth checks, at z 6.80 and 12.00.
  - The thinking models changed the margin in all 8 runs. Six dropped it (`mw < 3.34`) and two relaxed it (`- 0.1`, `- 0.3`), where the owner used `- 0.2`. All of these pass.
  - qwen3-coder-next's one passing agentic run set it to `3.34 - 0.34`, which is exactly the new mouth width. It passed only because FreeCAD measured the mouth as 2.9999999999999885. Count it as a pass by floating-point luck, not as a fix.
- **Crashes (channels_on_foot).** Every crashing script stopped on a name or shape it had made up:
  - qwen3.6 single-shot used `P.FOOT_FRONT` and `FOOT_TOP`, parameters the script doesn't define;
  - qwen3-coder-next agentic used `FOOT_FRONT` (NameError), and in its other run built an outline with a zero-length edge, which `paramdoc.outline` rejects.
  None of those runs got as far as writing the report's check lines. The scorer shows them as `FAIL 0` or `NO_REPORT`.
- **Wrong geometry (channels_on_foot).** qwen3-coder-next's single-shot scripts ran but failed 6 checks each. The rewritten channel checks found no bore at the new position (`bore None`), and the cables didn't lie in their channels. Its slice was OK, so the part printed; it just wasn't the part asked for.
- **Truncation.** Thinking characters in one turn, for the truncated runs: qwen4 single-shot 109k and 112k; agentic 129k and 109k; qwen3.6 agentic 100k. The one qwen3.6 agentic run that finished also thought for 101k characters. Its script got 53/64 checks and sliced OK.

## Budgets: changed twice during the sweep

The first sweep used `num_predict` 16384 for both modes.
- **Single-shot.** It cut off both qwen4 channel_fit runs mid-script after about 9k characters of thinking. The single-shot cap went to 32768 before any row in this report was recorded (commit 982de09).
- **Agentic.** At 16384, 5 of 12 thinking-model agentic runs truncated before any tool call: qwen4 all 4, qwen3.6 channels_on_foot both. The agentic cap went to 32768 (98a89c7), and those three model × payload pairs were rerun.
  - The rows that finished with `done_reason stop` were kept from the first sweep, since a higher cap can't change an output that stopped short of the old one.

The superseded rows stay in `raw/`:
- `sweep_20261205T083710Z.jsonl` holds the qwen4 rows, and its agentic rows are superseded.
- `sweep_20261205T094511Z.jsonl` holds the qwen3.6 rows, and its channels_on_foot agentic row is superseded.

The three `sweep_*T11*`/`T12*` files are the reruns. `raw/scores.jsonl` scores exactly the set in the tables above.

A third raise isn't worth it. At 32k, 3 of the 4 rerun feature-agentic runs still truncated, at 100k+ characters of thinking per turn.

## AC2 departures (also in the PR)

- **Checks are counted from the script's report file** (`kbmount-report.txt`), not from stdout. freecadcmd swallows the script's `print()`.
- **Scoring ran on the laptop's docker** in the batch lane's images, not on the lane itself. The lane's `freecad` step only stages vt350's own trees.

## Files

- `raw/sweep_*.jsonl`: one row per model × payload. Each run carries its script, diff, tool log, reads before the first change, token counts, and thinking/content size.
- `raw/scores.jsonl`, `raw/summary.md`: the scorer's output on the final set.
- `raw/NOTICE`: the scripts are edited copies of cyd-media-remote's `kbmount_fc.py` (MIT). No vt350 (GPL-3.0) text is stored here.

Reproduce:
```
python3 benchmarks/run_benchmark.py --ollama URL --payload cad_replay --model M --runs 2 --report benchmarks/reports/cad-replay/<dir>
~/.claude/scripts/heavy-run.sh python3 benchmarks/cad_replay_score.py <dir>/raw/sweep_*.jsonl --out /tmp/cadscore
```
