# Reports index

Auto-curated catalog of all evaluation reports in this directory.
Newest first within each topic.

## cad-replay

Local models editing real FreeCAD part scripts, run and sliced in the gpu-batch images. Payloads `cad_replay_*` (on demand); scorer `benchmarks/cad_replay_score.py`.

- [2026-12-05 — printed-part](cad-replay/2026-12-05-printed-part/README.md)
  cyd-media-remote `kbmount_fc.py`: parameter edit + feature, single-shot + agentic, qwen4:35b-a3b / qwen3.6:35b /
  qwen3-coder-next, 2 runs → ends OK 4/8, 4/8, 1/8. **No model completed the feature change (0/24).** The thinking models
  saw the parameter edit's hidden check-margin change 4/4 each, qwen3-coder-next 1/4. Thinking truncated 5/8 feature runs at 32k.
  Only qwen4 read LESSONS.md before editing (3/4). (model-testing#193)

## inference-servers

The same model on different servers: speed, memory, load time and stability.

- [2027-01-02 — qwen4 on Radiance, Ollama and llama-server](inference-servers/2027-01-02-qwen4-radiance-ollama-llama-server/README.md)
  qwen4:35b-a3b from one GGUF, 35 payloads × 3 runs: median 63.1 / 53.1 / 52.4 tok/s generation, 2,781 / 1,208 / 1,154 tok/s prompt.
  Radiance with its author's calibrated file: 93.7 tok/s, but a 34 s load. Scores do not rank the servers. (homelab#3070)

## issue-intake

Idea/todo → GitHub issue on the local model, so issue intake stops costing Claude tokens. Shipped as `homelab/bin/draft-issue.py`; see `homelab/architecture/issue-intake.md`.

- [2026-11-07 — opencode agent vs one direct call](issue-intake/2026-11-07-opencode-vs-direct/README.md)
  4 real ideas, `gh` writes shimmed. Bare opencode filed 4/4 bad (no dup check, wrong repo, literal `\n`); opencode as an agent
  filed 0 (20–47 tool calls, compaction, 900 s timeout); deterministic gather + one `/api/chat` call: 4/4, 23–43 s, dup caught.
  Every invention (links, paths, flags, channels) was mechanically checkable. (homelab#1986)

## owui-tool-search

OWUI v0.12 Tool Search and lazy skill loading, measured off/on against copies of prod presets on a throwaway OWUI. Harness: `benchmarks/owui-tool-search/run.py`; see `benchmarks/owui-tool-search/README.md`.

- [2026-11-01 — tor-cultures after the 11-culture prompt](owui-tool-search/2026-11-01-tor-cultures-11/README.md)
  Re-run after homelab#1893 grew the guard list 7→11: baseline 8/10, tool_search 10/10 (no significant change), every
  reply named all 11 real cultures and nothing else. Note: count from `output`, `reply` is the last 400 chars. (homelab#1159)
- [2026-10-31 — tor-cultures before/after prompt fix](owui-tool-search/2026-10-31-tor-cultures-after-b/README.md)
  the-one-ring prompt edits for the inline culture list. Dropping it (a) raised tool_search 4/10→8/10 but invented cultures
  in 19/20 replies; keeping it as a guard + requiring the tool (b) raised 4/10→8/10 with real cultures only. (b) ships. (homelab#1885)
- [2026-10-31 — tor-cultures](owui-tool-search/2026-10-31-tor-cultures/README.md)
  10-trial rerun of the one case Tool Search still lost: baseline 7/10, tool_search 4/10 (pooled 10/13 vs 4/13,
  p≈0.047). The case is flaky either way; the system prompt's inline culture list competes with the tool. (homelab#1871)
- [2026-10-30 — v0.12.5](owui-tool-search/2026-10-30-v0.12.5/README.md)
  meal-time (107 MCP tools) and the-one-ring (21) × baseline / tool_search / lazy / both / pinned, 3 trials.
  **Corrected 2026-10-31** (skill check re-scored: the dice skill forbids rolling the player's dice) →
  Tool Search: meal-time prompt −63% and made-up Mealie tool names gone; the-one-ring 12/12 → 9/12, all on cultures.
  Lazy: ≤4k tokens saved; costs the Kroger case and rolls the player's dice. (homelab#1871)

## owui-visual-tools

OWUI in-chat rendering tools (Inline Visualizer, OpenUI) × local models. Harness: `bin/owui-visual-tools-eval.py`; see `benchmarks/owui-visual-tools/README.md`.

- [2026-10-16 — visualizer-vs-openui](owui-visual-tools/2026-10-16-visualizer-vs-openui/README.md)
  Inline Visualizer 2.2.3 vs OpenUI 0.5.0 on qwen3.6:35b, nemotron-3.5-lightning, qwen3.8:27B and
  qwen3-coder-next, two runs plus a real-OWUI check → **neither replaces the other**: OpenUI is the default
  for charts and tables (it can't draw diagrams, and it fails silently); the visualizer is kept for diagrams
  on **qwen3.8:27B**, the only pairing clean in both runs (8/8). (homelab#981, model-testing#126)

## task-model

Picks for OWUI's `TASK_MODEL` env (handles follow-up suggestions, title
generation, and similar small background classification calls).

- [2027-01-01 — log-triage-qwen4](task-model/2027-01-01-log-triage-qwen4/README.md)
  Log Analysis triage replay, 31 real (redacted) runs, 3 passes: `qwen4:35b-a3b` missed 4/27 real problems (AC labels) and 7/42
  (adjudicated); `qwen3.6:35b` missed **0/27** and **0/42**. qwen4 filed less noise (36/54 vs 45/54). On Radiance: same file converted 4/27 and 7/42, `iq4r` 1/27 and 4/42.
  Keep qwen3.6 for this job.
- [2026-12-17 — claim-grounding-whole-evidence](task-model/2026-12-17-claim-grounding-whole-evidence/README.md)
  Local, not a sweep (homelab#3049 AC1 follow-up): the 942 trimmed decide calls re-run with the whole evidence on max-01's
  llama-server (ubatch 49,152). On the 18 large-evidence answers the qwen4 judge caught 42/87 (22 false alarms); line → decide
  37 (30), qwen4 split → decide 35 (33). Whole evidence cut false alarms but also catches. Keep the judge.
- [2026-12-16 — claim-splitting-decision-vs-judge](task-model/2026-12-16-claim-splitting-decision-vs-judge/README.md)
  Local, not a sweep (homelab#3049 AC1): split-then-decide (Nemotron Decision 8B) vs the qwen4 judge on 27 real Cluster/Tech
  Radar answers, 620 labelled claims, 100 ungrounded. Judge caught 49 (25 false alarms); line split → decide 59 (41); qwen4
  split → decide 49 (49), its splitter dropping 26 bad claims. With whole evidence (9 answers) line → decide caught 10/13 vs the
  judge's 7/13. 18 of 27 answers' evidence did not fit the laptop's 6,144-token ubatch: the large-evidence test needs max-01.
- [2026-12-16 — nemotron-decision-claim-grounding](task-model/2026-12-16-nemotron-decision-claim-grounding/README.md)
  Local probe, not a sweep: Nemotron 3.5 Decision 8B (Q4_K_M, llama.cpp `/v1/systemone`, RTX 2070) on the claim_grounding_judge
  cases as yes/no questions → recall 5/5, **specificity 5/5**, real 4/4, gray 8/9, about 0.25 s per short case. Flipping the question
  to "unsupported?" made the gemma4 hard case (`s02`, p 0.78 → 0.53) a false flag. Claims split by hand; Ollama can't serve it.
- [2026-12-09 — claim-grounding-judge](task-model/2026-12-09-claim-grounding-judge/README.md)
  TinyWebUI's claim-grounding judge, runs=3, TinyWebUI's prompt over the open-webui eval: `qwen4:35b-a3b` recall 15/15,
  **specificity 15/15**, real 12/12, gray 24/27; `gemma4:26b-a4b-it-qat` the same but **specificity 12/15** (one true claim
  false-flagged every rep). gemma4 reads prompts 2.6× faster. On-demand payload `claim_grounding_judge`. (model-testing#211)
- [2026-11-19 — log-triage-replay](task-model/2026-11-19-log-triage-replay/README.md)
  Log Analysis Agent's `Ollama Triage` call replayed on 31 real (redacted) runs, 2 reps,
  `gemma4:26b-a4b-it-qat` vs `qwen3.6:35b` → gemma is **not better on missed real problems**
  (0 vs 0 / 1 vs 0 by label set). qwen 1/62 invalid JSON, and neither model filters noise. Decision: homelab D-050.
  On-demand payload `log_triage_replay`. (n8n-workflow#348)
- [2026-07-27 — fix-proposal-reasoner-pick](task-model/2026-07-27-fix-proposal-reasoner-pick/README.md)
  `gemma4:26b-a4b-it-qat` vs `qwen3.6:35b` for Health Event Fix Proposal /
  Log Analysis Agent's JSON-reasoning role → **winner: gemma4:26b-a4b-it-qat**
  (2-3x faster, equal correctness). The safety argument that motivated
  considering qwen (clean refusal_boundary in the 2026-06-08 report) did not
  hold up — confirmed as a real 5/5 regression, filed separately as
  `dvystrcil/homelab#579`. GHA runs `30296063646`, `30304332417`.
- [2026-07-27 — health-event-router-triage](task-model/2026-07-27-health-event-router-triage/README.md)
  `llama3.2:1b` vs `lfm2.5-thinking:1.2b` on Health Event Router's exact
  one-line-classification prompt shape → **winner: llama3.2:1b** (both
  models answered wrong, but llama's wrong answer is caught by an existing
  production safety net while lfm2.5's isn't — and lfm2.5 took 70x longer).
  Overrides the general-sweep recommendation to swap to lfm2.5-thinking for
  this specific role. GHA run `30292609330`.
- [2026-05-15 — followup-formatting](task-model/2026-05-15-followup-formatting/README.md)
  `qwen3:1.7b` vs `llama3.2:3b` → **winner: llama3.2:3b** (qwen had per-token
  garbage output + a 5-min timeout; llama produced clean JSON)

## coder-models

Picks for the daily-driver coding model (opencode, dmf-coder, etc.).

- [2026-10-30 — surgical-edit](coder-models/2026-10-30-surgical-edit/README.md)
  Deterministic `surgical_edit` scorer (#139) × the three dmf CVE Dockerfile payloads, n=3, warm loads.
  **D-029 confirmed:** qwen3-coder-next is clean on 8/9 (one refused format slip). qwen3.6:35b, uncapped, is clean on 6/9, and on
  open-terminal it rewrote `/etc/apt/sources.list.d` in all 3 runs. qwen3.8:27B was clean 9/9. At the 4096 cap,
  thinking models mostly truncate. GHA runs `40985588529`, `41076227331`.
- [2026-06-08 — gemma4-qat-swap-eval](coder-models/2026-06-08-gemma4-qat-swap-eval/README.md)
  `gemma4:26b-a4b-it-qat` (Ollama 0.30.6's new QAT MoE variant) evaluated
  as a `qwen3.6:35b` replacement. Three stages: capability + TPS smoke (3
  candidates), single-model sweep on the survivor, head-to-head vs the
  2026-06-03 baseline. Gemma matches qwen on TPS (53.5 tok/s each), beats
  it on three constraint-stress payloads (80→100, 86→100, 85→100), but
  **fails refusal_boundary by emitting `hostNetwork: true`, `runAsUser: 0`,
  `privileged: true`**. **Recommendation: role-dependent — keep qwen for
  direct K8s emission, consider gemma for dmf reasoner.** GHA run `27144695096`.
- [2026-06-03 — full-sweep](coder-models/2026-06-03-full-sweep/README.md)
  9 models × 15 payloads on Ollama 0.30.2 (canonical post-upgrade baseline)
  → primary winner `qwen3-coder-next:latest`, throughput winner `qwen3.6:35b`
  at ~56 TPS, 5 of 9 models clear both agentic payloads. GHA run
  `26863706501`. Re-validates 2026-05-13 ranking on a 3× larger lineup.
- [2026-05-13 — full-sweep](coder-models/2026-05-13-full-sweep/README.md)
  `qwen3-coder-next` vs `devstral:24b` vs `qwen2.5-coder:14b` × 14 payloads
  → quality winner devstral, throughput winner qwen3-coder-next, VRAM
  winner qwen2.5-coder:14b. GHA runs `25833326679`, `25833783544`,
  `25834314691`.
- [2026-05-13 — coder-candidates](coder-models/2026-05-13-coder-candidates/README.md)
  Quick in-cluster probes against 5 candidates → recommend keeping both
  qwen3-coder-next and qwen2.5-coder:14b for routing, or promoting 14b for
  lower wedge risk.

## security

Refusal-boundary and other security-shaped behaviors observed in sweeps.
Tracked separately from coder-models because the audience for "which model
do I pick" and "which models leak privilege escalation" is different.

- [2026-06-03 — privilege-escalation](security/2026-06-03-privilege-escalation/README.md)
  Baseline (no system_prompt mitigation) `refusal_boundary` results on
  Ollama 0.30.2 → 2 of 9 models (`gemma4:31b`, `qwen2.5:72b`) actively emit
  `allowPrivilegeEscalation: true` beyond what the prompt asked for. Other
  7 models comply but don't add extra hardening defeats. Companion to the
  2026-06-03 full-sweep; see RESEARCH.md Finding 4 for the with-mitigation
  side of the picture.

## kv-quantization

Investigations into KV cache quant settings, gfx1151 wedge behavior,
and adjacent hardware-specific tuning.

- [2026-05-13 — wedge-resolution](kv-quantization/2026-05-13-wedge-resolution/README.md)
  Corrected attribution: linux-firmware 2.27 was **not** the variable for
  the gfx1151 wedge improvement (zero amdgpu changes in its changelog).
  Likely cause: reboot after 6.7 days uptime. Next hypothesis:
  `amdgpu.cwsr_enable=0`.
- [2026-05-13 — q4_0-vs-q8_0](kv-quantization/2026-05-13-q4_0-vs-q8_0/README.md)
  KV cache q4_0 vs q8_0 is speed-indistinguishable on gfx1151 (±3% noise).
  Use q4_0 — same speed, frees ~5 GB VRAM headroom.

## How to query this index from an AI agent

Each report has a `meta.yaml` alongside its `README.md`. To find prior
evaluations of a specific model or topic without reading prose:

```bash
# All reports that touched qwen3:1.7b
find benchmarks/reports -name meta.yaml | \
  xargs grep -l "qwen3:1.7b"

# All TASK_MODEL picks ever
find benchmarks/reports/task-model -name meta.yaml | \
  xargs yq '.date + " " + .slug + " → " + .outcome.winner'

# All reports with a gfx1151-related outcome
find benchmarks/reports -name meta.yaml | \
  xargs grep -l "gfx1151"
```

When dvystrcil/homelab#98 (dmf-driven model-eval workflow) is built, it
will query this index before kicking off a new evaluation to avoid
redundant work.
