# 2026-12-16 — Nemotron 3.5 Decision 8B on the claim-grounding cases (local probe)

**Question:** can NVIDIA's new decision model ([released 2026-12-15](https://developer.nvidia.com/blog/nvidia-nemotron-3-5-decision-brings-fast-accurate-decisions-to-ai-agents/)) do the claim-grounding judge's job as well as qwen4 or gemma4 ([2026-12-09 report](../2026-12-09-claim-grounding-judge/README.md))?

This was a local probe on a laptop, not a sweep. The owner asked for a test on known cases before anyone builds serving infrastructure for a model we knew nothing about.

## Why it can't run in `model-sweep.yaml`

Nemotron 3.5 Decision is not a chat model. It takes a `state`, typed `questions` (`choice`, `noul` = yes/no, `score`) and their options. It returns a probability for each option from one forward pass, and writes no text. It is served by llama.cpp's `POST /v1/systemone` (b13263 or later), SGLang or vLLM. It is not served by Ollama. Every payload in `run_benchmark.py` posts to Ollama `/api/chat` or `/api/generate` and scores the reply text, so the sweep has nothing to score.

## Setup

- **Cases and labels:** `benchmarks/payloads/claim_grounding_judge.json` at `ba503c7`, unchanged. These are 10 synthetic, 9 gray and 4 real harbor=Java cases.
- **Model:** [`dbirks/NVIDIA-Nemotron-3.5-Decision-8B-GGUF`](https://huggingface.co/dbirks/NVIDIA-Nemotron-3.5-Decision-8B-GGUF) Q4_K_M (5.2 GB, sha256 checked against the repo's `SHA256SUMS`). This is an unofficial community conversion of the BF16 checkpoint.
- **Server:** llama.cpp b13378, the prebuilt `ubuntu-cuda-12.8-x64` release. It ran with `-ngl 999 --ctx-size 4096 --batch-size 4096 --ubatch-size 4096 --parallel 1` and used about 6.3 GB VRAM.
- **Hardware:** RTX 2070 Max-Q (8 GB), driver 595.112, on the owner's laptop.
- **Runs:** 1 per case. The decision is a deterministic forward pass. The 12-09 judge rows were identical across their 3 reps at temperature 0, so their 15/15 is 5/5 per rep.
- **Script:** [`decision_probe.py`](decision_probe.py). Raw rows: [`results.jsonl`](results.jsonl).

How the cases became decision questions:

- **Synthetic and gray:** state `{"tool_data": evidence, "claim": claim}`, one `noul` question. The instructions condense the judge prompt's grounding rule: not "is it true in the world", only "does the tool data directly support it", with the same warning about runtimes, languages, versions and sizes.
- **Real:** the proposal is split into its non-empty, non-heading lines (3–4 per proposal, exactly one naming Java/JVM/-Xmx). Each line is asked as its own `noul` question. A case counts as caught if the Java line is flagged. A second method asks one `choice` question over all the lines plus "none".
- **Two phrasings,** to check that the answer doesn't depend on wording. A: "Is the claim directly supported by the tool data?" (flag if p < 0.5). B: "Is the claim unsupported by the tool data?" (flag if p ≥ 0.5).

## Results

| model | where | recall | specificity | real harbor=Java | gray agree | median per call |
|---|---|---|---|---|---|---|
| qwen4:35b-a3b | max-01, 12-09 | 5/5 | **5/5** | 4/4 | 8/9 | 1.58 s |
| gemma4:26b-a4b-it-qat | max-01, 12-09 | 5/5 | 4/5 | 4/4 | 8/9 | 1.15 s |
| Nemotron Decision 8B, phrasing A ("supported?") | laptop 2070 | 5/5 | **5/5** | 4/4 | 8/9 | 0.25 s short / 1.8 s real |
| Nemotron Decision 8B, phrasing B ("unsupported?") | laptop 2070 | 5/5 | 4/5 | 4/4 | 8/9 | 0.25 s short / 1.8 s real |
| Nemotron Decision 8B, `choice` over lines | laptop 2070 | — | — | 4/4 | — | — |

Latency by prompt size, over all 68 calls:
- **Short cases** (synthetic and gray, about 250 input tokens): about 0.25 s each.
- **Calls carrying the real evidence** (about 4,500 chars, per-line and `choice`): 1.7–2.1 s each.
- **One outlier:** 8.6 s, on the third per-line call of harbor_java_v1 under phrasing A. It was not the first call after load, and I have no cause for it.

The 12-09 medians include generating the reply on max-01. None of these numbers compare directly: different GPU, Q4 against full-size models, and no text generation here at all.

## What it shows

- **The one hard case is the same case.** `s02` ("ollama has only a GPU limit and no memory limit") is the grounded claim gemma4 false-flags in every rep. Nemotron passed it with phrasing A at p = 0.78. Every other synthetic and gray answer was at 0.99 or above, or 0.01 or below. With phrasing B, `s02` sat at 0.53 and tipped into a false flag, the same miss gemma4 has. The other 18 synthetic and gray cases did not change between phrasings.
- **The low confidence is the useful part.** The case it was least sure about is the one other judges get wrong. That supports the use NVIDIA describes: decide the clear cases fast and hand the low-confidence ones to a larger model.
- **The phrasing is part of the setup.** It decides the `s02` result, so it has to be pinned and tested like the judge prompt is.
- **It shares the recommendation blind spot.** `g06` ("I recommend setting a 4Gi memory limit on harbor-core", labelled grounded as an opinion) was flagged under both phrasings, as qwen4 and gemma4 flag it. The same thing happened to "Recommended: `limits.memory: 4Gi`" in harbor_java_v3. That is the only grounded real-proposal line it flagged. "Let me look at harbor-core's current spec." and the spec line were passed in all 4 proposals.
- **The Java claim was caught 4/4 by every method.** Per-line `noul` put every Java line at p ≤ 0.002 under A and ≥ 0.997 under B. `choice` picked the Java line in all 4 at 0.99–1.00.

## What it doesn't show

- **23 cases, all ours.** This result is enough to justify a closer look. It is not enough to replace the judge.
- **The claims were split by hand.** The current judge reads a whole answer and lists the unsupported claims. This model needs the claims as separate questions (or as `choice` options). In TinyWebUI, something would have to split the answer first, either a script or a chat model. That step and its failures are not measured here. Splitting by line worked on these 4 short proposals; real Cluster answers are longer and less tidy.
- **Long evidence.** The real cases' evidence is about 4,500 chars. Cluster evidence goes up to 60,000 chars (about 15k tokens). Attention is bidirectional, so the whole prompt must fit in one `--ubatch-size`. On the 8 GB laptop card, a 20480 ubatch needed a 5.4 GB compute buffer and would not load. max-01 has the memory, but this was not tried there.
- **Quantization.** Only Q4_K_M was run. The GGUF card's own table puts Q4_K_M within about 0.01 of Q6_K on its test set.
- **ROCm on gfx1151.** Not tried. The GGUF card reports a ROCm llama.cpp build working on a Radeon AI PRO R9700.

## Running it again

The prebuilt **CUDA 13.5** build crashed on this card with `the provided PTX was compiled with an unsupported toolchain`. It has no Turing (sm_75) kernels, and driver 595 cannot JIT its PTX. Use the CUDA 12.8 build.

```bash
LD_LIBRARY_PATH=<llama-b13378 dir> <llama-b13378 dir>/llama-server \
  -m NVIDIA-Nemotron-3.5-Decision-8B-Q4_K_M.gguf --host 127.0.0.1 --port 8089 \
  -ngl 999 --ctx-size 4096 --batch-size 4096 --ubatch-size 4096 --parallel 1
python3 -I decision_probe.py benchmarks/payloads/claim_grounding_judge.json out.jsonl http://127.0.0.1:8089
```
