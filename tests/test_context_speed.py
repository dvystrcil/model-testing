#!/usr/bin/env python3
"""The long-prompt speed study (homelab#3070 AC3 side study).

Every sweep payload is short, so the sweep says nothing about the 8k-60k-token
prompts agents send. The number is only comparable when no server answers part
of a prompt from its cache; these tests protect that.
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "benchmarks"))
import context_speed as cs  # noqa: E402


def reply(prompt_n, predicted_n=256, prompt_s=2.0, gen_s=4.0):
    return {"prompt_eval_count": prompt_n, "prompt_eval_duration": int(prompt_s * 1e9),
            "eval_count": predicted_n, "eval_duration": int(gen_s * 1e9),
            "message": {"content": "x"}}


def test_two_prompts_differ_from_the_first_words():
    a, b = cs.make_prompt(2000, seed=1), cs.make_prompt(2000, seed=2)
    assert a[:40] != b[:40]


def test_same_seed_gives_every_server_the_same_prompt():
    assert cs.make_prompt(2000, seed=7) == cs.make_prompt(2000, seed=7)


def test_prompt_grows_with_the_requested_size():
    small, big = (len(cs.make_prompt(n, seed=1).split()) for n in (1000, 8000))
    assert 6 < big / small < 10


def test_row_holds_both_speeds():
    row = cs.measure(lambda p: reply(8000), "m", 8000, seed=1, gen_tokens=256)
    assert (row["prompt_tps"], row["gen_tps"]) == (4000.0, 64.0)
    assert row["prompt_tokens"] == 8000


def test_cached_prompt_is_refused():
    # 8000 asked for, 90 processed: the server reused its cache.
    with pytest.raises(ValueError, match="cache"):
        cs.measure(lambda p: reply(90), "m", 8000, seed=1, gen_tokens=256)


def test_short_answer_is_refused():
    with pytest.raises(ValueError, match="generated"):
        cs.measure(lambda p: reply(8000, predicted_n=12), "m", 8000, seed=1, gen_tokens=256)


def test_answer_length_and_sampling_are_pinned():
    seen = {}
    cs.measure(lambda p: seen.update(p) or reply(1000), "m", 1000, seed=1, gen_tokens=256)
    assert seen["options"] == {"num_predict": 256, "temperature": 0}
    assert seen["model"] == "m" and seen["stream"] is False
