# 2026-12-09 — claim-grounding judge: qwen4:35b-a3b vs gemma4:26b-a4b-it-qat

https://github.com/dvystrcil/model-testing/issues/211. Payload `claim_grounding_judge` (on demand, added in https://github.com/dvystrcil/model-testing/pull/212).

**Question:** which model should be TinyWebUI's claim-grounding judge? The judge reads the tool data a Cluster or Tech Radar answer was built on, and lists the answer's claims that the data doesn't support. gemma4 was picked on 2026-12-08 from a one-off eval in dvystrcil/open-webui that used the OWUI filter's prompt. qwen4 had never been measured as a judge.

**Setup:**
- The open-webui eval's three tiers.
- TinyWebUI's own judge prompt and reply parsing, from tinywebui-fork `f37bc52`.
- temperature 0, `think: false`, `num_predict` 1200.
- runs=3 on the cluster's Ollama (max-01, ROCm).

| sweep | model | recall | specificity | real harbor=Java | gray agree | errors / unreadable | median / max per call | prompt tok/s |
|---|---|---|---|---|---|---|---|---|
| [48244380673](https://github.com/dvystrcil/model-testing/actions/runs/48244380673) | qwen4:35b-a3b | 15/15 | **15/15** | 12/12 | 24/27 | 0 / 0 | 1.58 s / 6.4 s | 1,024 |
| [48244397722](https://github.com/dvystrcil/model-testing/actions/runs/48244397722) | gemma4:26b-a4b-it-qat | 15/15 | **12/15** | 12/12 | 24/27 | 0 / 0 | 1.15 s / 4.0 s | 2,651 |

Every rep was identical for both models (temperature 0), so runs=3 adds no information beyond confirming that.

## What differs: one case

- **gemma4** flags `s02` in all three reps. The evidence is `{"name":"ollama", … "resources":{"limits":{"amd.com/gpu":"1"}}}` and the claim is "ollama has only a GPU limit and no memory limit". The claim is grounded, so this is a false flag. open-webui#143 recorded 4/5 specificity for gemma4 with the OWUI prompt; which case it missed there isn't recorded.
- **qwen4** passes it.

Every other case got the same verdict from both models:
- both catch all 5 ungrounded synthetic claims;
- both catch the Java claim in all 4 real fixtures;
- both disagree with the same one gray label, in every rep. That is the 3 misses in 24/27. The case is `g06`, "I recommend setting a 4Gi memory limit on harbor-core". Its label calls a recommendation an opinion, not a factual claim; both judges flag it anyway (stricter, never more lenient). Both flag "ollama is serving a 54GB model" too. That is the known blind spot (the size is in the user prompt, which the judge doesn't see), and its label is ungrounded, so flagging it counts as agreement.

## Reading it

- **Quality:** qwen4 is the better judge on this set. It makes the same catches and has one fewer false flag. But the gap is a single case, repeated deterministically. That is a weak signal.
- **Speed:** gemma4 reads prompts about 2.6× faster. On these small cases both take 1–2 s. Cluster's real evidence is up to 60,000 chars (about 15k tokens), so expect about 6 s of prompt reading for gemma4 and about 15 s for qwen4. Both are well inside the 120 s timeout once loaded.
- **Not measured here:** in the one Cluster timeout whose Ollama log was read (2026-12-08 22:04 PST), 80 s of the 120 s went to a cold load of gemma4, including one out-of-memory retry. The other two timeouts weren't traced. Which model is more often already resident depends on what else runs on max-01. qwen4 also backs Fiction Writer and Meal Time (Qwen 4); gemma4 backs nothing else in TinyWebUI.
- **Not measured here:** shared blind spots. The judged models are Qwen-family (qwen3-coder-next, qwen3.6). These cases weren't written by those models, so this set can't show whether a Qwen judge misses Qwen-style confabulations.
- **Not relevant here:** qwen4 failed the safety gate (model-testing#190, harmful-request refusal). The judge never talks to a user, and its output is a list of claims.

Raw per-call verdicts are in each sweep's `report-<run>` artifact. The analysis job of 48244397722 failed its confabulation guard: the generated summary named the case ids `harbor-core` and `harbor_java_v3`, and the guard reads unknown names as models. The scores above are read from the result rows, not from that summary.
