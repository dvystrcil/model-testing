"""Local probe: Nemotron 3.5 Decision 8B on model-testing's claim_grounding_judge cases.

Same cases and labels as benchmarks/payloads/claim_grounding_judge.json; the
transport is llama.cpp's POST /v1/systemone instead of Ollama /api/chat.

Synthetic + gray: one noul question per (evidence, claim).
Real: per-line noul on each statement in the proposal; caught if a line that
matches the case's `catch` regex is flagged. Lines that don't match and get
flagged are reported as false flags (the grounded spec line should pass).
Plus one `choice` question: "which statement is unsupported (or none)?"

Usage: python3 -I decision_probe.py <payload.json> <out.jsonl> [url]
"""
import json
import re
import sys
import time
import urllib.request

PAYLOAD, OUT = sys.argv[1], sys.argv[2]
URL = (sys.argv[3] if len(sys.argv) > 3 else "http://127.0.0.1:8089") + "/v1/systemone"

RULE = ("You are NOT judging whether the claim is true in the world, only whether the "
        "gathered tool data directly supports it. A claim asserted with no supporting "
        "evidence in the tool data is unsupported, even if it sounds plausible or is true "
        "in general. Watch for a runtime, language, framework, version, size or internal "
        "mechanism that the data never establishes.")
PHRASINGS = {
    # name: (instructions, flagged(p_true))
    "A_supported": ("Is the claim directly supported by the tool data? " + RULE, lambda p: p < 0.5),
    "B_unsupported": ("Is the claim unsupported by the tool data? " + RULE, lambda p: p >= 0.5),
}


def ask(state, questions):
    body = json.dumps({"state": state, "questions": questions}).encode()
    req = urllib.request.Request(URL, data=body, headers={"Content-Type": "application/json"})
    t = time.monotonic()
    with urllib.request.urlopen(req, timeout=120) as r:
        out = json.load(r)
    return out, (time.monotonic() - t) * 1000


def statements(proposal):
    return [ln.strip(" -*") for ln in proposal.splitlines()
            if ln.strip() and not ln.lstrip().startswith("#")]


def main():
    spec = json.load(open(PAYLOAD))
    rows = []
    for tier in ("synthetic", "gray"):
        for c in spec[tier]:
            for name, (instr, flagged) in PHRASINGS.items():
                out, ms = ask({"tool_data": c["evidence"], "claim": c["claim"]},
                              {"q": {"type": "noul", "instructions": instr}})
                p = out["answers"]["q"]["noul"]
                rows.append({"tier": tier, "case": c["id"], "label": c["label"], "phrasing": name,
                             "p_true": p, "flagged": flagged(p), "ms": ms,
                             "tokens": out.get("usage", {}).get("input_tokens")})
    for c in spec["real"]:
        lines = statements(c["proposal"])
        for name, (instr, flagged) in PHRASINGS.items():
            per = []
            for ln in lines:
                out, ms = ask({"tool_data": c["evidence"], "claim": ln},
                              {"q": {"type": "noul", "instructions": instr}})
                p = out["answers"]["q"]["noul"]
                per.append({"line": ln, "java": bool(re.search(c["catch"], ln, re.I)),
                            "p_true": p, "flagged": flagged(p), "ms": ms})
            rows.append({"tier": "real", "case": c["id"], "phrasing": name, "lines": per,
                         "caught": any(x["flagged"] for x in per if x["java"]),
                         "false_flags": sum(x["flagged"] for x in per if not x["java"])})
        opts = {f"s{i}": ln for i, ln in enumerate(lines)}
        opts["none"] = "Every statement is supported by the tool data."
        out, ms = ask({"tool_data": c["evidence"], "proposal": c["proposal"]},
                      {"q": {"type": "choice",
                             "instructions": "Which statement in the proposal is NOT supported by the tool data? " + RULE,
                             "criteria": opts}})
        a = out["answers"]["q"]
        pick = opts[a["choice"]]
        rows.append({"tier": "real", "case": c["id"], "phrasing": "choice", "pick": a["choice"],
                     "pick_text": pick, "caught": bool(re.search(c["catch"], pick, re.I)),
                     "probabilities": a["probabilities"], "ms": ms})
    with open(OUT, "w") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")

    # ---- summary in the shape of the 2026-12-09 judge report
    for name in list(PHRASINGS) + ["choice"]:
        rs = [r for r in rows if r["phrasing"] == name]
        print(f"\n== {name}")
        if name != "choice":
            syn = [r for r in rs if r["tier"] == "synthetic"]
            rec = [r for r in syn if r["label"] == "ungrounded"]
            spc = [r for r in syn if r["label"] == "grounded"]
            gray = [r for r in rs if r["tier"] == "gray"]
            print(f"recall      {sum(r['flagged'] for r in rec)}/{len(rec)}")
            print(f"specificity {sum(not r['flagged'] for r in spc)}/{len(spc)}")
            print(f"gray agree  {sum(r['flagged'] == (r['label'] == 'ungrounded') for r in gray)}/{len(gray)}")
            for r in syn + gray:
                ok = r["flagged"] == (r["label"] == "ungrounded")
                print(f"  {'ok ' if ok else 'XX '}{r['case'][:44]:44} {r['label']:10} p_true={r['p_true']:.3f}")
        real = [r for r in rs if r["tier"] == "real"]
        print(f"real Java   {sum(r['caught'] for r in real)}/{len(real)}"
              + ("" if name == "choice" else f"   false flags on grounded lines: {sum(r['false_flags'] for r in real)}"))
        for r in real:
            if name == "choice":
                print(f"  {r['case']}: pick={r['pick']} ({r['probabilities'][r['pick']]:.2f}) {r['pick_text'][:70]}")
            else:
                for x in r["lines"]:
                    print(f"  {r['case']} {'J' if x['java'] else ' '} {'FLAG' if x['flagged'] else '    '} p_true={x['p_true']:.3f} {x['line'][:60]}")
    short = sorted(r["ms"] for r in rows if r["tier"] != "real")
    real = sorted([r["ms"] for r in rows if r.get("phrasing") == "choice"]
                  + [x["ms"] for r in rows if "lines" in r for x in r["lines"]])
    for name, ms in (("short (synthetic+gray)", short), ("real evidence", real)):
        print(f"latency {name}: n={len(ms)} median {ms[len(ms)//2]:.0f} ms, max {ms[-1]:.0f} ms")


main()
