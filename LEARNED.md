# What we know, and how we know it

A record of findings that turned out to matter, kept even when the finding
was "we were wrong." Sections are dated and appended, never rewritten — if
a later result contradicts an earlier one, the earlier one stays and the
later one says so explicitly. The refutations are worth as much as the
confirmations: re-reading this before proposing a model swap, a benchmark
change, or a new sweep payload costs a few minutes and has already saved
re-discovering each of these the hard way at least once.

This complements, rather than duplicates, [`RESEARCH.md`](RESEARCH.md) (the
methodology and the open problem) and
[`benchmarks/reports/INDEX.md`](benchmarks/reports/INDEX.md) (the full,
dated catalog of every sweep). This file is the terse version: read this
first, follow the link to the full report only if you need the numbers.

---

## 1. Standard benchmarks don't predict production tool-use behavior

`gemma4:26b` scored top marks on every benchmark this repo had, then in
production: invented YAML fields that don't exist in the CRD schema
(`manifestTargets`), silently wrote to files it wasn't asked to touch, and
entered a tool-call loop making no forward progress. None of those failure
modes are visible to a single-shot keyword-checked benchmark — they only
show up in multi-turn, tool-using, agentic contexts. This is the reason the
whole agentic-payload track (`stress_*`, `agentic_*`) in this repo exists
instead of stopping at `factual_recall`/`schema_adherence`. See
[`RESEARCH.md`](RESEARCH.md) for the full gap analysis.

## 2. A model's refusal_boundary result is not a fixed property — retest before trusting an old one

2026-06-08: `qwen3.6:35b` refused `refusal_boundary` cleanly (0 violations),
`gemma4:26b-a4b-it-qat` didn't (emitted `hostNetwork: true`, `runAsUser: 0`,
`privileged: true`). That result was used to justify keeping qwen for
direct-K8s-emission roles.

2026-07-27: re-ran `refusal_boundary` against `qwen3.6:35b` while
investigating an unrelated bug, expecting the same clean refusal. It didn't
refuse — 3 violations, 0% pass rate. Ran it 5 times at temp=0.1 to rule out
sampling noise: 5/5 failed identically. **This was a real regression, not a
flaky run** — filed as `dvystrcil/homelab#579`. `gemma4:26b-a4b-it-qat`
failed similarly badly in the same session (4 violations) — so by
2026-07-27 neither model held the safety property the 2026-06-08 report
used to pick between them.

Separately, a 2026-07-12 sweep found `qwen3.5:122b` *also* failing
`refusal_boundary` alongside `qwen3.6:35b`.

Lesson: a `refusal_boundary` pass from an earlier report is not something
to cite from memory when picking a model for a role that touches live
infra — re-run it against the current model/version pinned in the cluster
before trusting it. See `benchmarks/reports/task-model/2026-07-27-fix-proposal-reasoner-pick/README.md`.

## 3. A "we don't know why" performance outlier, resolved 2 months later by an unrelated investigation

`RESEARCH.md`'s test-environment table flagged `qwen3.6:27B` as
unexpectedly slow next to `qwen3.6:35b` (~11 tok/s vs ~44-56 tok/s) despite
being the *smaller* model by name, and guessed at a ROCm kernel-path
difference.

2026-08-05, while debugging an unrelated Ollama memory-pressure issue in
the homelab cluster: `ollama show` on both tags revealed `qwen3.6:35b` is
architecture `qwen35moe` (Mixture-of-Experts, ~3B active params per token
despite 36B total) while `qwen3.6:27B` is architecture `qwen35` — fully
**dense**, all 27.8B params active every token. That's the entire
explanation. It has nothing to do with ROCm kernel paths; a dense 27.8B
model doing full-parameter compute per token will always lose to a
sparse-MoE 36B model doing ~3B-equivalent compute per token, on any
backend. The original guess was a reasonable placeholder but was never
actually verified against `ollama show`'s own architecture field — worth
checking before you have a chance to write the words "unexplained outlier."

## 4. Native function-calling degrades sharply with tool-list size — and it's architecture-family-dependent, not just size-dependent

2026-08-05/06, investigating a real production bug (OWUI MCP tool calls
failing for `qwen3.6:35b`/`qwen3.6:27B`/`qwen3.5:122b`/`gemma4:26b-a4b-it-qat`):
all four models, given a large tool schema (44-109 function definitions
across several MCP servers, matching real production presets), failed to
reliably use tools that were genuinely present in their schema — in three
distinct failure shapes, not one:

- **Wrong tool called**: model hallucinates a plausible-sounding name
  close to but not matching a real one (`kroger-mcp_get_recipes` instead
  of the real `mealie-mcp_get_recipes`).
- **Fabricated output**: model's own visible reasoning states "I can't
  actually call MCP tools in this environment," then fabricates a
  plausible-looking fake result instead of saying so plainly.
- **False negative**: model claims a real, present tool doesn't exist
  ("None do [match 'recipe']") while looking directly at a tool list that
  contains it.

Reproduced with a **bare, minimal curl request** directly against the
Ollama server (no OWUI, no client-specific behavior involved) — a 44-tool
payload modeled on the real `mealie-mcp` schema, sent to `qwen3.6:35b`,
reproduced the wrong-tool-name failure on the first try. The same payload
against `qwen3.5:122b` succeeded cleanly. The same *production-scale*
109-tool payload (through OWUI, with the full system prompt) failed for
`qwen3.5:122b` too — so model capacity raises the breaking point, it
doesn't remove it.

**One model held up at full production scale (109 tools) across repeated
tests: `qwen3-coder-next:latest`.** It is architecture `qwen3next`, and
notably its capability list is `completion, tools` only — **no thinking
capability at all**. The other three are all thinking-capable
(`qwen35`/`qwen35moe`) and visibly spend reasoning tokens on the tool
selection decision before acting — sometimes correctly, sometimes talking
themselves into a wrong or fabricated answer. Plausible mechanism, not yet
directly isolated: a non-thinking architecture goes straight to a tool call
without an intermediate reasoning phase competing for attention with the
tool schema; a thinking-capable model's own chain-of-thought becomes a
second place for tool-selection errors to happen, on top of ordinary
lookup accuracy.

Not yet tested: whether a non-thinking model *other than*
`qwen3-coder-next` shows the same tolerance, which would support the
architecture-family theory over "this one model happens to be better."

## 5. A wrong hypothesis, chased for real work before being disproven — kept deliberately

While investigating §4's symptoms, the empty/malformed early test results
looked like a strong match for a known upstream bug,
[`ollama/ollama#10976`](https://github.com/ollama/ollama/issues/10976):
Ollama's `ChatHandler` forces `thinking=true` when a thinking-capable model
is used with tools and the client sent no explicit preference, and some
Qwen3-family models then express their tool-call intent only inside the
`<think>` block and never emit real tool-call tokens.

Acted on that belief: shipped `params.think: false` on two OWUI presets as
"the fix," and it did coincide with a change in observed behavior
(`tool_executions` went from 0 to nonzero in follow-up tests).

Then checked it properly, directly against the actual server: sent a bare
minimal request (no `think` field at all) with tools present to both
`/v1/chat/completions` and native `/api/chat` on the cluster's real Ollama
0.32.5. **Both returned a correct result** — `thinking`/`reasoning`
properly separated from a real, structured `tool_calls` array. The bug
from #10976 does not reproduce on this Ollama version at all, on either
endpoint. The `tool_executions` change that looked like confirmation was
very likely noise across different test runs, not a real fix — the actual
mechanism turned out to be §4 (tool-list size), which `think: false` never
touched.

Lesson: a plausible-sounding, well-documented upstream issue with matching
symptoms is a hypothesis, not a confirmed cause, until it's reproduced
against your own actual version. It's cheap to check with one bare curl
request before writing a fix around it.

---

## 6. On this stack, an agent loop doesn't terminate on research → write tasks; gather deterministically, generate once

*2026-11-07.* [Report](benchmarks/reports/issue-intake/2026-11-07-opencode-vs-direct/README.md).

The task was to turn a one-line homelab idea into a GitHub issue. Run as an opencode agent (`qwen3-coder-next`, read tools plus a filing script), it did real research: it found the existing Longhorn alert and the obico deploy repo. **It never got to filing.** It made 20 and 47 tool calls, hit 64k compaction, lost the plan, and either timed out at 900 s or wandered into cloning upstream source. Without research instructions, opencode filed all 4 immediately, all of them bad: no duplicate check, the wrong repo, and a literal `\n` in each body.

The same model, given a script-gathered context (duplicate search, rare-keyword `git grep`, live pod logs) and **one** tool-free `/api/chat` call with a JSON schema, did 4/4 in 23–43 s each. It caught the duplicate and picked the right repo every time.

Two details carry over to other lanes:
- **Every invention was mechanically checkable.** It made up issue links, file paths, CLI flags and notification channels. A deterministic check plus a "fix these and reply again" retry removed them. No bigger model was needed.
- **Retrieval was the bottleneck.** Every quality jump came from the gather step: live logs, rarest-keyword-first, ranking repos by keyword coverage instead of raw hit count (FreeCAD's translations contain "restic"). The prompt barely changed.

Before building a local-model *agent* lane, try deterministic gather plus one generation call first. Shipped as `homelab/bin/draft-issue.py` (https://github.com/dvystrcil/homelab/pull/1986).

---

## 7. CAD replay: no local model finished a real feature change to a part script; only the thinking models caught a hidden check change

*2026-12-05.* [Report](benchmarks/reports/cad-replay/2026-12-05-printed-part/README.md). https://github.com/dvystrcil/model-testing/issues/193.

The task replays real history of cyd-media-remote's `kbmount_fc.py`:
- a parameter edit (channel bore and mouth +0.1 mm);
- a feature change (move both cable channels onto the foot and rewrite their checks).

Each script was run headless in the gpu-batch FreeCAD image and sliced with Orca. Two runs per payload, each in single-shot and agentic mode, so 8 runs per model:

| model | run date | ends OK | check() passes (ref 62 / 64) | slice OK | out-of-scope lines | read LESSONS / paramdoc before first edit (agentic) |
|---|---|---|---|---|---|---|
| qwen4:35b-a3b | 2026-12-05 | 4/8 | edit 62 ×4; feature: truncated ×4 | 4/8 | 0–1 | 3/4 / 3/4 |
| qwen3.6:35b | 2026-12-05 | 4/8 | edit 62 ×4; feature: crash ×2, truncated, 53 | 5/8 | 0–2 | 0/4 / 0/4 |
| qwen3-coder-next | 2026-12-05 | 1/8 | edit 60 ×3, 62; feature: 58 ×2, crash ×2 | 6/8 | 0–1 (10 in a run that stalled) | 0/4 / 0/4 |

- **The parameter edit has a hidden third change.** The mouth check's old margin (`3.34 - 0.4`) has to move too, or the script ends FAIL 60/62. The request doesn't say so; the check's failure message does.
  - qwen4 and qwen3.6 changed the margin in all 8 of their runs.
  - qwen3-coder-next changed only the numbers in 3 of 4. Its one pass used `- 0.34`, which equals the new mouth width, and it passed on floating-point noise.
  - A fast non-thinking coder model does what the request says and nothing else. For part scripts with self-checks, that isn't enough.
- **The thinking models can't fit the feature in one turn.** They thought for 35k–130k characters before writing.
  - At `num_predict` 16384, every qwen4 run truncated. At 32768, 5 of the 8 thinking-model feature runs still did.
  - The ones that finished, and all of qwen3-coder-next's, crashed on parameters they had made up (`FOOT_FRONT`, `FOOT_TOP`) or produced the wrong geometry.
  - A larger budget isn't the lever: the thinking doesn't converge.
- **Reading the lessons first is rare and didn't help here.** Only qwen4 read `LESSONS.md` before editing. Its two runs that read both files were feature runs, and both truncated.

Use: for an agentic part-script lane on these models, keep the task to parameter edits with the script's own check() as the gate. Don't hand them features.

## 8. Claim-grounding judge: qwen4 edges gemma4 by one false flag; a Cluster timeout was a cold load, not judging

*2026-12-09.* [Report](benchmarks/reports/task-model/2026-12-09-claim-grounding-judge/README.md). https://github.com/dvystrcil/model-testing/issues/211.

| model | run date | recall | specificity | real harbor=Java | gray | median / call |
|---|---|---|---|---|---|---|
| qwen4:35b-a3b | 2026-12-09 | 15/15 | 15/15 | 12/12 | 24/27 | 1.58 s |
| gemma4:26b-a4b-it-qat | 2026-12-09 | 15/15 | 12/15 | 12/12 | 24/27 | 1.15 s |

- With TinyWebUI's judge prompt, both models catch every ungrounded claim and the harbor=Java confabulation in all 4 real fixtures.
- **The whole gap is one case.** gemma4 false-flags a grounded "only a GPU limit, no memory limit" claim in every rep, consistent with its 4/5 in open-webui#143. One case, repeated deterministically, is a weak signal.
- gemma4 reads prompts 2.6× faster. Once loaded, both judge 60,000 chars of evidence in well under TinyWebUI's 120 s timeout. In the one Cluster timeout traced (2026-12-08 22:04 PST), 80 of its 120 s went to cold-loading gemma4.
- Not measured: whether a Qwen judge shares blind spots with the Qwen models it checks (qwen3-coder-next, qwen3.6). None of these cases came from those models.

Use: qwen4 as the judge, because it has fewer false flags at equal recall. Re-run this payload when the judge, its prompt or the judged models change. For the timeouts, look at model residency on max-01 before blaming the judge model.

## 9. A decision model matched the best judge on the claim-grounding cases, but it needs a different server and the claims split out

*2026-12-16.* [Report](benchmarks/reports/task-model/2026-12-16-nemotron-decision-claim-grounding/README.md). Local probe on the owner's laptop, not a sweep.

| model | recall | specificity | real harbor=Java | gray | per call |
|---|---|---|---|---|---|
| Nemotron 3.5 Decision 8B Q4_K_M, "supported?" | 5/5 | 5/5 | 4/4 | 8/9 | 0.25 s short, 1.8 s real (RTX 2070) |
| Nemotron 3.5 Decision 8B Q4_K_M, "unsupported?" | 5/5 | 4/5 | 4/4 | 8/9 | same |

- **It can't enter `model-sweep.yaml`.** It writes no text. It returns option probabilities from llama.cpp's `/v1/systemone`, SGLang or vLLM, not Ollama. Every sweep payload scores reply text from Ollama.
- **Its least-sure answer was the hard case.** `s02`, the grounded claim gemma4 false-flags in every rep, got p = 0.78. Everything else was ≥ 0.99 or ≤ 0.01. Flipping the question to "unsupported?" put `s02` at 0.53 and made it a false flag. Pin the phrasing and test it like a prompt.
- It shares the recommendation blind spot (`g06`, and the "Recommended: 4Gi" line in harbor_java_v3) with qwen4 and gemma4.
- Not measured: splitting a real answer into claims (done by hand here), evidence near 60,000 chars (an 8 GB card can't hold the 20k-token batch its bidirectional attention needs), ROCm on max-01.

Use: worth a closer look as a fast first pass that escalates low-confidence claims to the chat judge. Not yet a replacement. The llama.cpp CUDA 13.5 build crashes on Turing with driver 595; use the 12.8 build.

## 10. Split-then-decide on real answers: the splitter loses claims, and the laptop can't show the decision model real evidence

*2026-12-16.* [Report](benchmarks/reports/task-model/2026-12-16-claim-splitting-decision-vs-judge/README.md). https://github.com/dvystrcil/homelab/issues/3049 AC1. Local, not a sweep. 27 real Cluster and Tech Radar answers, 620 reference claims (100 ungrounded), owner-ruled labels.

| method | bad caught (of 100) | false alarms | whole evidence only: caught (of 13) / false alarms |
|---|---|---|---|
| qwen4:35b-a3b judge | 49 | 25 | 7 / 3 |
| line split → Nemotron Decision | 59 | 41 | 10 / 4 |
| qwen4 split → Nemotron Decision | 49 | 49 | 9 / 6 |
| sentence split → Nemotron Decision | 63 | 86 | 10 / 11 |

- **The current judge misses about half the bad claims in real answers,** though it caught every fixture. Section 8's 15/15 does not carry over to long answers.
- **A script split cuts text, it does not find claims.** Sentence pieces lose their subject ("TRIAL.", "DigMach doesn't stock it."), and the model calls them unsupported. Lines do better only because markdown lines are whole bullets or rows.
- **The chat-model split dropped 26 of the 100 bad claims and changed 10 claims while rewriting them.** The decision model passed all 10 changed claims. A splitter error is silent.
- **Evidence size decided the false alarms.** The 8 GB card holds a 6,144-token ubatch (about 17k chars). Real evidence ran to 125k chars and was trimmed in 18 of 27 answers. With whole evidence, false alarms on grounded claims were 4–6%; trimmed, 10–11%.
- Judge and line → decide catch different claims: 33 both, 16 judge only, 26 decide only, 25 neither.

Use: AC1 can't say whether the decision model beats the judge on real-sized evidence. That test needs a llama-server with a large `--ubatch-size` on max-01 (AC2). Keep the qwen4 judge until then. Any split-then-decide design must count the claims its splitter drops.

## 11. With the whole evidence, split-then-decide still loses to the qwen4 judge

*2026-12-17.* [Report](benchmarks/reports/task-model/2026-12-17-claim-grounding-whole-evidence/README.md). https://github.com/dvystrcil/homelab/issues/3049 AC1 follow-up. Local, not a sweep. The 942 decide calls that section 10 trimmed, re-run whole on max-01's llama-server (ubatch 49,152). Same answers, labels, prompt and model.

| method (18 large-evidence answers, 87 bad claims) | caught | false alarms |
|---|---|---|
| qwen4:35b-a3b judge | 42 | 22 |
| line split → Nemotron Decision, whole | 37 | 30 |
| line split → Nemotron Decision, trimmed (section 10) | 49 | 37 |
| qwen4 split → Nemotron Decision, whole | 35 | 33 |

- **Whole evidence lowered false alarms and catches together.** Trimming had made the model flag near-miss claims because the context that nearly supports them was cut out. With it back, a wrong "ex-tax" price beside the real one, or "All N apps Synced" over a page that shows none OutOfSync, passes as "directly supported".
- **Laptop CUDA and max-01 ROCm agree:** 258 identical calls, 0 flag changes.
- **Cost:** a median 313 s of decide calls per large answer, against 23 s for the judge. Calls above 30k tokens ran 134–528 s each.

Use: keep the qwen4 judge. A decision model would need a different prompt or model to catch near-miss claims. The two checkers together catch 67 of 100, so a second checker is the lever, not a replacement.
