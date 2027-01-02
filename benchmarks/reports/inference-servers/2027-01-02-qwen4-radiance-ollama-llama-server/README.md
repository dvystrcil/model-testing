# qwen4:35b-a3b on Radiance, Ollama and llama-server

**Status: draft.** The speed comparison is complete. The 48-hour stability run ends on January 3, 2027 at 10:49 PM PST, and the decision follows it.

**Result so far:** from the same GGUF, Radiance generates 1.2x as fast as Ollama and reads prompts 2.3x to 2.7x as fast. With the Radiance author's own calibrated file, generation is 1.8x Ollama's. llama-server ties with Ollama. This test can't rank answer quality.

## Setup

One machine (Strix Halo, gfx1151, 128 GB shared memory), one server loaded at a time, 35 payloads, 3 runs each, through `model-sweep.yaml`.

| | Radiance 2.14.0 | Ollama 0.40.26 | llama-server b13681 |
|---|---|---|---|
| Model file | converted from Ollama's GGUF by `rad-convert` | `qwen4:35b-a3b` | the same GGUF, unchanged |
| Context limit | 65,536 | 262,144 | 65,536 |
| KV cache | int8 | q4_0 | q4_0 |

- **The conversion is not lossless.** It starts from the same GGUF, but Radiance stores the expert weights in its own 4-bit format. That adds about 12-13% error to those weights compared with the GGUF.
- **llama-server ran with the flags Ollama passes to its own built-in copy**, apart from the context limit.
- **All three use drafting**: a small model guesses the next tokens and the large one checks them. All use the MTP draft model that comes with qwen4.

## Same GGUF

| | Radiance | Ollama | llama-server |
|---|---|---|---|
| Generation, median of 33 payloads | **63.1 tok/s** | 53.1 tok/s | 52.4 tok/s |
| Generation, all tokens / all time | **67.3 tok/s** | 54.9 tok/s | 55.3 tok/s |
| Prompt, first run, 11 payloads of 300+ tokens | **2,781 tok/s** | 1,208 tok/s | 1,154 tok/s |
| Model load | **8.4-8.6 s** | 10.6 s | 9.2-9.6 s |
| System memory used | 44 GiB | 41 GiB | 36 GiB |
| Of that, GPU memory | 20 GiB | 27 GiB | 22 GiB |
| Mean facts score (33 payloads) | 0.85 | 0.82 | 0.88 |
| Agentic runs passed | 6 of 6 | 6 of 6 | 6 of 6 |

Every answer finished normally: no timeouts and no cut-off answers. The kernel log showed no GPU fault in any run.

### Long prompts

Mean of 2 runs, 256 tokens generated. Each cell is prompt tok/s, then generation tok/s.

| Prompt | Radiance | Ollama | llama-server |
|---|---|---|---|
| 1k | 3,117 / 72 | 1,277 / 65 | 1,323 / 63 |
| 8k | 3,007 / 72 | 1,210 / 59 | 1,208 / 57 |
| 32k | 2,798 / 67 | 1,104 / 49 | 1,102 / 52 |
| 60k | 2,684 / 63 | 1,048 / 49 | 1,048 / 44 |
| **Whole reply at 60k** | **27 s** | 63 s | 64 s |

## Side studies

### The author's calibrated file

`iq4r` is a different quantisation with a different draft model, so it does not belong in the same-GGUF table.

| | Calibrated | Converted | Ollama |
|---|---|---|---|
| Generation, median | **93.7 tok/s** | 63.1 tok/s | 53.1 tok/s |
| Prompt, first run | 2,672 tok/s | 2,781 tok/s | 1,208 tok/s |
| Whole reply, 60k prompt | **24.5 s** | 27 s | 63 s |
| Model load | 34 s | 8.5 s | 10.6 s |
| Mean facts score | 0.87 | 0.85 | 0.82 |

It beat Ollama on all 33 payloads, by 1.3x to 3.1x. The long load is not the disk: of 28 s spent loading weights, 3.5 s was reading. Radiance logs that it "laid out again" 41,524 weights, and it does this on every load and every restore.

### How much is drafting?

Same converted file on Radiance, 5 payloads. Ollama, with its own drafting on, is there for scale:

| | Generation |
|---|---|
| Radiance, drafting on | 64.3 tok/s (56 to 97, depending on the text) |
| Radiance, drafting off | 50.5 tok/s (constant) |
| Ollama, drafting on | 52.8 tok/s |

Without drafting, Radiance loses its generation lead. Its prompt speed stays at about 3,000 tok/s either way, so that lead has another cause. Drafting was not switched off on Ollama, so this does not show which server is faster without it.

### An old llama.cpp looks like a slow server

The first llama-server run used an image 297 commits behind the llama.cpp inside Ollama. Normal payloads were equal, but at 60k tokens it read prompts at 788 tok/s and took 84 s per reply. With b13681 the gap closed. Compare llama.cpp build numbers before you compare servers.

## Read before trusting this

- **The facts score does not rank the servers.** llama-server scored 0.83 and 0.88 in two runs with the same model file, which is wider than most gaps in the table.
- **One machine, one model, one request at a time.** Nothing here measures parallel requests.
- **Memory is not like for like.** Ollama holds a 262k context, and the other two hold 65k.
- **`qwen3-coder-next` was not compared.** Radiance 2.14.0 does not support it. llama-server cannot read Ollama's copy (`tensor 'blk.0.ssm_dt.bias' not found`), because Ollama repairs that older format when it loads it.

## Stability

Two Radiance models loaded at once left 27.7 GiB free.

| | Park | Restore | Answer after restore |
|---|---|---|---|
| Converted | 0.06 s | 4.0 s | correct |
| Calibrated | 0.05 s | 29.3 s | correct |

The 48-hour run started on January 1, 2027 at 10:49 PM PST. Radiance gets a question with a known answer every 10 minutes and a park and restore test every 6 hours, next to normal Ollama traffic.

**Pending:** requests answered, restarts, kernel log, and the start and end validator lines.

## Raw data

`raw/` has one file per server, `context-speed/` for the long prompts, and `drafting/` for the drafting study. Runs: [Radiance](https://github.com/dvystrcil/model-testing/actions/runs/53184248758), [Radiance calibrated](https://github.com/dvystrcil/model-testing/actions/runs/53255510040), [Ollama](https://github.com/dvystrcil/model-testing/actions/runs/53195383579), [llama-server v1.2.0](https://github.com/dvystrcil/model-testing/actions/runs/53225044865), [llama-server b13681](https://github.com/dvystrcil/model-testing/actions/runs/53237384479).
