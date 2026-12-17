"""Judge + split-then-decide together: a claim counts as caught if either flags it; false alarms add up."""
import json, os, sys
SCORE, CASES, LABELS, UNITS, QWEN, DEC = sys.argv[1:7]
src = open(SCORE).read().split("\nres = {}")[0]
sys.argv = ["s", CASES, LABELS, UNITS, DEC, QWEN, "/dev/null"]; g = {}; exec(src, g)
large = set()
for f in os.environ["LARGE_FROM"].split(","):
    large |= {d["case"] for d in json.load(open(f)) if d["trimmed"]}
sp = os.environ["SP"]; agg = {}
for cid in g["units"]:
    refs = g["ref_for"](cid)
    if not refs or sp not in g["units"][cid]: continue
    q = g["qw"].get(cid)
    if not q or q["judge_flags"] is None: continue
    U = {k for k, r in enumerate(refs) if r["label"] == "U"}
    items = []
    for d in (d for d in g["dec"] if d["case"] == cid and d["splitter"] == sp):
        if sp == "llm" and cid in g["LMAP"]:
            nk = {r["n"]: k for k, r in enumerate(refs)}; cov = [nk[n] for n in g["LMAP"][cid][d["i"]]["refs"]]
        else:
            cov = g["by_position"](cid, d["claim"], refs) if sp != "llm" else None
            if cov is None: cov = g["by_words"](d["claim"], refs)
        items.append((cov, d["flagged"]))
    jit = [(g["by_words"](f["claim"], refs, 0.5), True) for f in q["judge_flags"]]
    dc = {k for c, f in items if f for k in c if k in U}; jc = {k for c, _ in jit for k in c if k in U}
    dfa = sum(1 for c, f in items if f and not set(c) & U); jfa = sum(1 for c, _ in jit if not set(c) & U)
    for grp in ("large" if cid in large else "small", "all"):
        a = agg.setdefault(grp, {"U": 0, "judge": 0, "decide": 0, "union": 0, "judge_fa": 0, "decide_fa": 0})
        a["U"] += len(U); a["judge"] += len(jc); a["decide"] += len(dc); a["union"] += len(dc | jc)
        a["judge_fa"] += jfa; a["decide_fa"] += dfa
for k, a in agg.items(): a["union_fa"] = a["judge_fa"] + a["decide_fa"]
print(sp, json.dumps(agg))
