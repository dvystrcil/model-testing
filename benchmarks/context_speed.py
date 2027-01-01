#!/usr/bin/env python3
"""Prompt and generation speed at growing prompt lengths (homelab#3070 AC3).

The sweep's payloads are all short. Agents send 8k-60k tokens, where servers
differ most. Each request is a new pseudo-document, different from its first
words, so no prefix cache can answer it. The same seed gives the same prompt on
every server. A reply that reused a cache or stopped early raises instead of
recording a wrong speed.

    python3 benchmarks/context_speed.py --url http://radiance.ollama \\
        --backend openai --model qwen4-35b-a3b --out radiance.jsonl
"""
import argparse
import json
import random
import sys
import time

import run_benchmark as rb

WORDS = ("server disk packet queue memory thread cluster replica schema index volume "
         "latency token budget router kernel driver socket buffer cursor ledger "
         "window branch commit deploy metric sample signal backup restore").split()
TOKENS_PER_LINE = 17       # qwen4 tokenizer: 17.2 at 1000 tokens, 17.8 at 8000


def make_prompt(tokens: int, seed: int) -> str:
    rng = random.Random(seed)
    lines = [f"Report {rng.getrandbits(64):016x}."]
    for i in range(tokens // TOKENS_PER_LINE):
        lines.append(f"Record {i}: {' '.join(rng.choices(WORDS, k=10))}.")
    lines.append("Write a long essay on how a team could organise these records. "
                 "Explain each step in full sentences.")
    return "\n".join(lines)


def measure(chat, model: str, tokens: int, seed: int, gen_tokens: int) -> dict:
    t0 = time.monotonic()
    r = chat({"model": model, "stream": False,
              "options": {"num_predict": gen_tokens, "temperature": 0},
              "messages": [{"role": "user", "content": make_prompt(tokens, seed)}]})
    wall = time.monotonic() - t0
    if r["prompt_eval_count"] < tokens * 0.7:
        raise ValueError(f"only {r['prompt_eval_count']} of ~{tokens} prompt tokens "
                         f"were processed: the rest came from a cache")
    if r["eval_count"] < gen_tokens * 0.9:
        raise ValueError(f"generated {r['eval_count']} of {gen_tokens} tokens: too few to time")
    return {"model": model, "target_tokens": tokens, "seed": seed,
            "prompt_tokens": r["prompt_eval_count"], "gen_tokens": r["eval_count"],
            "prompt_tps": round(r["prompt_eval_count"] / (r["prompt_eval_duration"] / 1e9), 1),
            "gen_tps": round(r["eval_count"] / (r["eval_duration"] / 1e9), 1),
            "wall_s": round(wall, 2)}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--url", required=True)
    p.add_argument("--backend", choices=["ollama", "openai"], required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--sizes", default="1000,8000,30000,55000")
    p.add_argument("--runs", type=int, default=2)
    p.add_argument("--gen-tokens", type=int, default=256)
    p.add_argument("--out", required=True)
    a = p.parse_args()
    rb.BACKEND = a.backend
    chat = lambda payload: rb.ollama_chat(a.url, payload)  # noqa: E731
    measure(chat, a.model, 1000, seed=0, gen_tokens=a.gen_tokens)      # warm-up, not recorded
    with open(a.out, "w") as f:
        for size in (int(s) for s in a.sizes.split(",")):
            for run in range(1, a.runs + 1):
                row = measure(chat, a.model, size, seed=size + run, gen_tokens=a.gen_tokens)
                print(json.dumps(row), flush=True)
                f.write(json.dumps(row) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
