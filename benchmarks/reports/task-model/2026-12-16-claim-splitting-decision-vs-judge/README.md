# 2026-12-16 — Claim splitting: split-then-decide (Nemotron 3.5 Decision 8B) vs the qwen4 judge, on real answers

**Question** (AC1 of https://github.com/dvystrcil/homelab/issues/3049): the decision model checks one claim at a time, but TinyWebUI's claim-grounding judge reads a whole answer. Something has to split the answer first. How well does split-then-decide do against the current judge (qwen4:35b-a3b) on **real** Cluster and Tech Radar answers, and what does the splitting step cost?

This follows the [local probe on the 4 harbor=Java fixtures](../2026-12-16-nemotron-decision-claim-grounding/README.md). That probe split the claims by hand. This one measures the split. It was run on the owner's laptop only. No serving infrastructure was built.

## Answer, short

- **On small evidence, split-then-decide beat the judge.** In the 9 answers whose whole tool data fit the decision model's window, line split → decide caught 10 of 13 bad claims, against the judge's 7, with 4 false alarms against the judge's 3.
- **On large evidence, this laptop could not show it the data.** Real Cluster and Tech Radar evidence is 19,000–125,000 chars. The decision model's bidirectional attention needs the whole prompt in one ubatch, and the 8 GB card holds at most 6,144 tokens (about 17,000 chars). In 18 of 27 answers the evidence was trimmed, for some or all claims, to keyword-matched windows. Trimming doubled its false-alarm rate on grounded claims, from 4–6% to 10–11%.
- **So AC1 cannot settle the question.** The whole-evidence test needs a server with more memory: the max-01 `llama-server` of AC2.
- **The splitter is a real cost.** A script split by line or sentence makes pieces without their subject ("TRIAL.", "DigMach doesn't stock it.", table headers), which the model cannot check. A chat-model split (qwen4) writes stand-alone claims, but it dropped 26 of the 100 bad claims before any check ran and changed 10 claims while rewriting them.
- **The current judge misses about half the bad claims** in real answers (49 of 100). The 4 harbor=Java fixtures did not show that.

## Data

- **Answers:** every TinyWebUI turn on the `cluster`, `cluster-judge-no-think`, `tech-radar` and `tech-radar-nemotron` workspaces that called tools and gave a text answer. They were read read-only from the live SQLite store (`/data/tinywebui.db` in the `tinywebui-fork` pod) on 2026-12-16. That made 27 turns: 14 Cluster and 13 Tech Radar (6 hotend price questions from 2026-11-24, 7 radar digest turns from 2026-12-15). 3 turns with no real answer were dropped: an "I'll check…" with no follow-up, a tool-budget stop, and a one-line "let me try another approach".
- **Evidence:** the tool data each turn's judge sees, rebuilt with a port of `extractEvidence` from `server/chat/claim_grounding.ts` (tinywebui-fork `feat/model-mcp-servers` at `8bfadb7`, the deployed line). It keeps the expand_context pointers (head 400 + tail 200) and drops managedFields. The `context` blocks were not included. Evidence ranged from 160 to 125,644 chars, with 18 of 27 turns above 17,000.
- **Privacy:** this repo is public. The answers, tool output and per-claim labels are the owner's chats, so they are **not committed**. This report carries the method, the scripts and aggregate counts ([`summary.json`](summary.json), per case id). The raw data is on the owner's laptop under `~/.cache/ac1-3049/`.

## Labels

Grading against labels the session wrote itself would be grading its own guesses. So:

1. Three agents drafted reference claims. Each claim is a verbatim span of the answer, labelled G (grounded in that turn's tool data), U (ungrounded) or O (opinion or advice, scored apart), with the evidence quote or the searches that failed. The agents saw only the answers and the evidence, never any model's verdict. That gave 620 claims, 144 of them marked low confidence.
2. The owner ruled on the four choices behind most of the doubtful labels:

   | # | Choice | Ruling |
   |---|---|---|
   | 1 | "All 246 apps are Synced" when the agent never saw every app marked Synced | U |
   | 2 | A conversion or arithmetic on grounded numbers ("~$116", "763B at 4-bit is ~400 GB") | U, first answered G, then revised to match the judge prompt ("directly supports"; it names "size"). G is shown as an alternate row below. |
   | 3 | Facts about the owner's setup that are not in this turn's tool data | U |
   | 4 | Repeating the digest's own verdicts (TRIAL, SKIP) | G |

3. Final labels: 479 G, 100 U, 41 O. **The owner has not yet reviewed every remaining low-confidence label.** A label change re-scores in seconds, with no new model runs.

**Sensitivity:** flipping any one rule changes the counts by up to 6, but not the ranking of the methods.

| labels | judge caught / false alarms | line → decide caught / false alarms |
|---|---|---|
| as used | 49 / 25 of 100 | 59 / 41 |
| rule 2 = G (the owner's first answer) | 45 / 29 of 94 | 55 / 41 |
| rule 1 flipped | 40 / 34 of 87 | 51 / 44 |
| rule 3 flipped (setup facts excluded) | 41 / 32 of 88 | 50 / 41 |
| rule 4 flipped | unchanged | unchanged |

## Methods

| method | split | check |
|---|---|---|
| judge | none: the whole answer | qwen4:35b-a3b with TinyWebUI's judge prompt, verbatim. Ollama `/api/chat`, `think: false`, temperature 0, `num_predict` 1200, as the `claim_grounding_judge` payload. Evidence cut at 60,000 chars for Cluster (its `maxEvidenceChars`) and 200,000 for Tech Radar. Ran on max-01. |
| line → decide | [`splitters.py`](splitters.py) `by_line`: the #237 rule (non-empty, non-heading lines), plus table separator rows and code fences dropped | Nemotron 3.5 Decision 8B Q4_K_M, one `noul` question per piece, with phrasing A from #237 ("Is the claim directly supported by the tool data?"), flagged if p < 0.5 ([`decide.py`](decide.py)). Ran on the laptop. |
| sentence → decide | `by_sentence`: each line split at `. ! ?` + capital | same |
| qwen4 split → decide | qwen4 lists the answer's claims as stand-alone statements, adding only the subject a claim needs ([`qwen4.py`](qwen4.py)) | same |

**Evidence that does not fit.** Before each claim, [`decide.py`](decide.py) counts tokens with llama-server's `/tokenize`. If the evidence fits under 5,744 tokens, it goes in whole. If not, the evidence is cut into 600-char windows. The windows sharing the most claim words (idf-weighted) are kept, in their original order. A prompt over 6,144 tokens fails cleanly with HTTP 400 (`input (9967 tokens) is too large to process. increase the physical batch size`). When the JSON escaping pushed a prompt over, it was retried smaller (18 times).

**Scoring** ([`score.py`](score.py)). A piece covers a reference claim if it holds at least half of the claim's span: by position for script splits, and by meaning for the qwen4 split. Those were mapped by an agent that never saw which pieces were flagged (word overlap missed too many rewrites). A U claim is **caught** if any flagged piece covers it. A **false alarm** is a flagged piece that covers no U claim. Judge flags (short quotes) were mapped by word overlap, and 5 of 68 matched no claim.

## Results

| method | bad claims caught (of 100) | flags | false alarms | of those, on grounded claims | bad claims never checked |
|---|---|---|---|---|---|
| qwen4 judge | **49** | 68 | **25** | 20 | — |
| line → decide | 59 | 78 | 41 | 16 | 0 |
| sentence → decide | 63 | 141 | 86 | 31 | 0 |
| qwen4 split → decide | 49 | 93 | 49 | 36 | **26** (dropped by the splitter) |

**Whole evidence vs trimmed** (whole means the 9 turns where no claim needed trimming, so the decision model saw everything the judge saw; c384177b#6, at 19,753 chars, sat on the limit and is counted as trimmed):

| method | whole: caught / false alarms (13 bad claims) | trimmed: caught / false alarms (87 bad claims) |
|---|---|---|
| qwen4 judge | 7 / 3 | 42 / 22 |
| line → decide | **10** / 4 | 49 / 37 |
| qwen4 split → decide | 9 / 6 | 40 / 43 |
| sentence → decide | 10 / 11 | 53 / 75 |

False-alarm rate on pieces that hold only grounded claims: line split 6% with whole evidence (18 pieces) and 11% trimmed (117 pieces); qwen4 split 4% (76) and 10% (325).

**The two catch different claims.** Line → decide and the judge both caught 33. The judge alone caught 16, line → decide alone 26, and 25 were caught by neither. Together they would catch 75 of 100.

**Time:**

- The judge took 0.4–48 s per answer (median 16 s) on max-01.
- The qwen4 split took 0.4–40 s per answer (median 6 s).
- A decide call took a median 1.45 s with whole evidence and 5.7 s with trimmed (about 5,700 tokens) on the RTX 2070.

A 15-claim answer therefore costs about 20–90 s of decide time on this card. The GPUs differ, so these times do not compare directly.

## What it shows

- **A script split cuts text; it does not find claims.** A "line" works better than a sentence only because these answers are markdown, where a line is usually a whole bullet, paragraph or table row. Only 25 of 341 line breaks fell mid-sentence, and 97 of 287 lines hold two or more sentences. Sentence pieces lose their subject ("TRIAL.", "WATCH.", "DigMach doesn't stock it.", "| Quant | Size (GB) | RAM needed |"). The decision model sees only the piece and the tool data, so it calls those unsupported. 58 lines mix a grounded and an ungrounded claim, which flatters the line split's catch count.
- **A chat-model split is what the literature does, and it has its own failures.** FActScore, SAFE and RAGAS faithfulness all use a language model to split into self-contained claims. Here the qwen4 split dropped 143 of the 620 reference claims, mostly reasoning, advice, sources and table fragments, including 26 of the 100 bad ones. It changed 10 claims, such as pairing CVE ids with scores by list order and turning "the digest says X" into "X". The decision model passed all 10, so a rewrite can hide a bad claim.
- **Trimming, not the model, drives most extra false alarms.** With the whole evidence, the decision model's false-alarm rate on grounded claims (4–6%) is near the judge's. Keyword windows lose the line that proves a claim.
- **The judge is weaker on real answers than on the fixtures.** It caught 4/4 harbor=Java and 15/15 synthetic cases (2026-12-09), but only 49 of 100 here. It missed about as often with small evidence (6 of 13) as with large (45 of 87).

## What it doesn't show

- **Large evidence.** Every Cluster and Tech Radar turn with real-sized evidence (19k–125k chars) was trimmed. Whether split-then-decide beats the judge there is the open question. It needs a llama-server with a much larger `--ubatch-size`, which means max-01 (AC2). On the laptop, a CPU-only run could hold a 20k-token prompt in RAM, but it would take an estimated 5–10 minutes per claim (not measured).
- **A large sample.** 27 answers and 100 bad claims, one labeller, all from the owner's own traffic. Published checkers are qualified on thousands of human-labelled answers: [RAGTruth](https://arxiv.org/abs/2401.00396) (about 18,000 RAG answers with span-level labels) and [LLM-AggreFact](https://llm-aggrefact.github.io/) (11 datasets). Running both the judge and the decision model on LLM-AggreFact would place them against outside checkers.
- **Repeat runs.** 1 run each: the judge at temperature 0, and the decision model as a deterministic forward pass.
- **Escalation.** The probabilities would allow "decide the clear claims, send the unsure ones to the judge". With trimmed evidence that is not worth tuning.

## Running it again

The laptop overheated once. The CPU and GPU share heatpipes on this GS66, and the CPU package reached 98 °C against a 100 °C limit. It powered off hard at 10:59 PST, and the reboot cleared `/tmp`. [`decide.py`](decide.py) now pauses when the GPU reaches 75 °C or the CPU 85 °C, rests 1 s between calls, and resumes per case. The full run spent 192 minutes cooling. Keep work out of `/tmp`.

1. Dump the chats with [`dump_chats.js`](dump_chats.js): `kubectl -n tinywebui-fork exec -i deploy/tinywebui -- node --no-warnings - < dump_chats.js > chats.json`.
2. Run [`turns.py`](turns.py) to turn them into cases with evidence.
3. Run [`qwen4.py`](qwen4.py) through a port-forward to the cluster Ollama. The laptop cannot resolve `*.svc.cluster.local`: `kubectl -n ollama port-forward svc/ollama 11435:80`.
4. Run [`decide.py`](decide.py) against llama-server b13378, CUDA 12.8 build (the CUDA 13.5 build crashes on Turing with driver 595):
   ```bash
   LD_LIBRARY_PATH=<dir> <dir>/llama-server -m NVIDIA-Nemotron-3.5-Decision-8B-Q4_K_M.gguf \
     -ngl 999 --ctx-size 6144 --batch-size 6144 --ubatch-size 6144 --parallel 1 --host 127.0.0.1 --port 8089
   ```
   6144 is the largest ubatch that loads on 8 GB (7.1 GB used). 8192 fails to allocate its 1,984 MiB compute buffer.
5. Run [`score.py`](score.py). For the qwen4 split, pass the claim map with `LLM_MAP=llm_map.json`.
