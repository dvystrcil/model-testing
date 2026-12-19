# Upgrade advisory replay: qwen4:35b-a3b is clean on every case, qwen3.6:35b misses on the one that matters

**Decision (owner, 2026-12-19):** the advisory for homelab's Renovate chart lane runs on `qwen4:35b-a3b`. No Claude API (homelab#1451 step 4: pay for it only if the local models miss findings that matter).

## What was replayed

Payload `upgrade_advisory_replay`: the prompt `check-upgrade-advisory.py --chart-facts --print-prompt` renders (homelab#3095) over three argocd-projects PRs, labelled before any model ran.

| case | computed verdict | must state | should state (counted only) |
|---|---|---|---|
| #497 cloudnative-pg 0.29.2 → 0.30.0 | BLOCK: the operator pin stayed at 1.30.2 | the one-time rolling update of every cluster | `CONNECT` revoked from `PUBLIC`; the pin left behind |
| #401 cloudnative-pg 0.29.1 → 0.29.2 | READY | PostgreSQL 14 no longer supported | native `barmanObjectStore` removal warning |
| #380 plugin-barman-cloud 0.8.1 → 0.9.0 | READY | the excerpts name no breaking change | chart notes not read; zstd |

Every answer is also scored for a verdict of its own, URLs or references not in the prompt, no cited URL, more than 8 bullets, and wall time past the lane's 900 s cap.

3 runs × 3 cases × 2 models, from a workstation against the in-cluster Ollama (`--report`, not the sweep workflow), `num_predict` 32768.

## Result

| model | clean (of 9) | #497 rolling update | #497 pin left behind | #497 CONNECT/PUBLIC | wall median / max |
|---|---|---|---|---|---|
| **qwen4:35b-a3b** | **9** | 3/3 | 3/3 | 3/3 | 42 s / 117 s |
| qwen3.6:35b | 7 | 2/3 | 1/3 | 3/3 | 70 s / 95 s |

Both qwen3.6:35b failures are on #497: one advisory never mentions the rolling update, and one cites `[#11976]`-style references with no URL (prompt rule 5). Every #401 and #380 answer from both models is clean. Each answer was also read by hand; the scorer's calls held, apart from the scorer bug below.

## Read before trusting this

- **The first run measured the harness.** At the sweep default `num_predict` 4096, 6 of 18 answers were empty: each had `eval_count` exactly 4096 and `done_reason: length`, because the model was still thinking when it was stopped. Production sets no `num_predict` (the preset's `params: {}`). The payload now uses 32768, about 8 minutes at the measured 66 tok/s, which is still inside the 900 s cap.
- **The rows in `raw/` carry one scorer bug, fixed afterwards.** qwen4:35b-a3b #401 rep 1 is stored with `invented_refs` `#847 #1012 #1080`. Those numbers are in the prompt inside `.../charts/pull/N` URLs, which `_rn_refs` skips. The scorer now counts them as prompt references, and the table above is that re-score of the stored answers.
- **This is not the production call.** Production goes through `dmf-handoff.sh` and OWUI; this posts one user message to `/api/chat`. Small sample: 3 cases, 3 runs.
- **Redacted for a public repo.** The source PRs are private. In the prompts and the stored answers, each Application path is `<application>.yaml`.
