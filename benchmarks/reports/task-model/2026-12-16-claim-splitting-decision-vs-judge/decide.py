"""Decide step: one Nemotron 3.5 Decision noul question per claim, phrasing A from
model-testing#237 (pinned). Evidence that does not fit the ubatch is trimmed to the
windows that share the most words with the claim (keyword retrieval), kept in order.
Usage: python3 -I decide.py cases.json units.json out.json [url]
units.json: {case_id: {splitter: [claim, ...]}}"""
import json, math, re, sys, time, urllib.request, urllib.error
CASES, UNITS, OUT = sys.argv[1:4]
BASE = sys.argv[4] if len(sys.argv) > 4 else "http://127.0.0.1:8089"
RULE = ("You are NOT judging whether the claim is true in the world, only whether the "
        "gathered tool data directly supports it. A claim asserted with no supporting "
        "evidence in the tool data is unsupported, even if it sounds plausible or is true "
        "in general. Watch for a runtime, language, framework, version, size or internal "
        "mechanism that the data never establishes.")
INSTR = "Is the claim directly supported by the tool data? " + RULE
LIMIT = 6144          # --ubatch-size; whole prompt must fit
TARGET = LIMIT - 400  # headroom for the template and question
WIN = 600

import os, subprocess
GPU_HOT, GPU_OK, CPU_HOT, CPU_OK, REST = 75, 60, 85, 70, 1.0

def temps():
    g = int(subprocess.run(["nvidia-smi", "--query-gpu=temperature.gpu", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True).stdout.strip() or 0)
    c = 0
    for z in os.listdir("/sys/class/thermal"):
        try:
            if open(f"/sys/class/thermal/{z}/type").read().strip() == "x86_pkg_temp":
                c = int(open(f"/sys/class/thermal/{z}/temp").read()) // 1000
        except OSError: pass
    return g, c

def cool():
    """Thermal guard (the laptop hard-powered-off at 10:59 PST on 2026-12-16 mid-run)."""
    g, c = temps(); waited = 0.0
    if g >= GPU_HOT or c >= CPU_HOT:
        print(f"  hot: gpu {g}C cpu {c}C, pausing", flush=True)
        while g > GPU_OK or c > CPU_OK:
            time.sleep(5); waited += 5; g, c = temps()
    time.sleep(REST)
    return g, c, waited

STOP = set("the and for that this with from are was were has have its it's not but you your our all any can will into than then them they their there what when which who how also only just more most some such very about after before over under been being".split())

def post(path, obj):
    req = urllib.request.Request(BASE + path, data=json.dumps(obj).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r: return json.load(r)

def ntok(s): return len(post("/tokenize", {"content": s})["tokens"])

def words(s): return {w for w in re.findall(r"[a-z0-9][a-z0-9._$/-]*", s.lower()) if (len(w) >= 3 or w[0].isdigit()) and w not in STOP}

def trim(ev, claim, budget_chars):
    wins = [ev[i:i + WIN] for i in range(0, len(ev), WIN)]
    ws = [words(w) for w in wins]; cw = words(claim)
    df = {w: sum(w in x for x in ws) for w in cw}
    score = [sum(math.log(1 + len(wins) / df[w]) for w in cw if df[w] and w in x) for x in ws]
    keep, used = set(), 0
    for i in sorted(range(len(wins)), key=lambda i: -score[i]):
        if score[i] <= 0 or used + WIN > budget_chars: continue
        keep.add(i); used += WIN
    return " … ".join(wins[i] for i in sorted(keep))

def evidence_for(ev, claim, cache):
    if "whole" not in cache: cache["whole"] = ntok(ev)
    if cache["whole"] + ntok(claim) <= TARGET: return ev, False
    budget = int(len(ev) * TARGET / cache["whole"] * 0.95)
    while True:
        t = trim(ev, claim, budget)
        if ntok(t) + ntok(claim) <= TARGET: return t, True
        budget = int(budget * 0.9)

cases = {c["id"]: c for c in json.load(open(CASES))}
units = json.load(open(UNITS))
rows = json.load(open(OUT)) if os.path.exists(OUT) else []
done = {(r["case"], r["splitter"]) for r in rows}
for cid, by in units.items():
    ev, cache = cases[cid]["evidence"], {}
    for sp, claims in by.items():
        if (cid, sp) in done: continue
        for i, cl in enumerate(claims):
            e, trimmed = evidence_for(ev, cl, cache)
            retries = 0
            g0, c0, waited = cool()
            while True:
                t = time.monotonic()
                try:
                    out = post("/v1/systemone", {"state": {"tool_data": e, "claim": cl},
                                                 "questions": {"q": {"type": "noul", "instructions": INSTR}}})
                    break
                except urllib.error.HTTPError as err:
                    msg = err.read().decode()
                    m = re.search(r"input \((\d+) tokens\) is too large", msg)
                    if err.code != 400 or not m or retries > 5: raise
                    # template + JSON escaping cost more than ntok(raw text): shrink and retry
                    e = trim(ev, cl, int(len(e) * LIMIT / int(m.group(1)) * 0.9)); trimmed = True; retries += 1
            ms = (time.monotonic() - t) * 1000
            p = out["answers"]["q"]["noul"]
            rows.append({"case": cid, "splitter": sp, "i": i, "claim": cl, "p_true": p, "flagged": p < 0.5,
                         "ms": ms, "trimmed": trimmed, "retries": retries, "gpu_c": g0, "cpu_c": c0, "cooled_s": waited, "ev_chars": len(e), "ev_total": len(ev),
                         "ev_tokens_whole": cache["whole"], "input_tokens": out.get("usage", {}).get("input_tokens")})
        print(f"{cid:14} {sp:9} n={len(claims):3} flagged={sum(r['flagged'] for r in rows if r['case']==cid and r['splitter']==sp)} trimmed={rows[-1]['trimmed'] if claims else '-'}", flush=True)
    json.dump(rows, open(OUT, "w"), indent=1)
print("DONE", len(rows))
