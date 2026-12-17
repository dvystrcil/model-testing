"""Score split+decide and the qwen4 judge against owner-confirmed reference claims.
Usage: python3 -I score.py cases.json labels.json units.json decide.json qwen4.json out.json"""
import json, re, sys
CASES, LABELS, UNITS, DECIDE, QWEN, OUT = sys.argv[1:7]
cases = {c["id"]: c for c in json.load(open(CASES))}
labels = json.load(open(LABELS)); units = json.load(open(UNITS))
dec = json.load(open(DECIDE)); qw = {r["id"]: r for r in json.load(open(QWEN))}
import os
LMAP = json.load(open(os.environ["LLM_MAP"])) if os.environ.get("LLM_MAP") else {}
W = lambda s: set(re.findall(r"[a-z0-9][a-z0-9.$%/-]*", s.lower().replace("**", "").replace("`", "")))

def ref_for(cid):
    ans = cases[cid]["answer"]; out = []
    for l in labels:
        if l["case"].replace("_", "#") != cid: continue
        i = ans.find(l["span"]); out.append({**l, "a": i, "b": i + len(l["span"])})
    return out

def by_position(cid, unit, refs):
    ans = cases[cid]["answer"]; i = ans.find(unit)
    if i < 0: return None
    j = i + len(unit)
    return [k for k, r in enumerate(refs) if min(j, r["b"]) - max(i, r["a"]) >= 0.5 * (r["b"] - r["a"])]

def by_words(text, refs, thr=0.6):
    tw = W(text)
    return [k for k, r in enumerate(refs) if W(r["span"]) and len(W(r["span"]) & tw) / len(W(r["span"])) >= thr]

def evaluate(items, refs):
    """items: [(covered_ref_idx_list, flagged)]"""
    U = {k for k, r in enumerate(refs) if r["label"] == "U"}
    G = {k for k, r in enumerate(refs) if r["label"] == "G"}
    covered = set().union(*[set(c) for c, _ in items]) if items else set()
    caught = {k for c, f in items if f for k in c if k in U}
    flagged = [c for c, f in items if f]
    return {"U": len(U), "G": len(G), "caught": len(caught), "missed_U": sorted(U - caught),
            "uncovered_U": sorted(U - covered), "uncovered_G": sorted(G - covered),
            "flags": len(flagged),
            "false_flags": sum(1 for c in flagged if not (set(c) & U)),
            "false_flags_on_G": sum(1 for c in flagged if (set(c) & G) and not (set(c) & U)),
            "flags_on_O_or_nothing": sum(1 for c in flagged if not (set(c) & (U | G))),
            "mixed_units": sum(1 for c, _ in items if set(c) & U and set(c) & G),
            "multi_claim_units": sum(1 for c, _ in items if len(c) > 1), "units": len(items)}

res = {}
for cid in units:
    refs = ref_for(cid)
    if not refs: continue
    r = {"refs": len(refs)}
    for sp in units[cid]:
        rows = [d for d in dec if d["case"] == cid and d["splitter"] == sp]
        items = []
        for d in rows:
            if sp == "llm" and cid in LMAP:
                nk = {r["n"]: k for k, r in enumerate(refs)}
                cov = [nk[n] for n in LMAP[cid][d["i"]]["refs"]]
            else:
                cov = by_position(cid, d["claim"], refs) if sp != "llm" else None
                if cov is None: cov = by_words(d["claim"], refs)
            items.append((cov, d["flagged"]))
        r[sp] = evaluate(items, refs)
        r[sp]["decide_s"] = sum(d["ms"] for d in rows) / 1000
        r[sp]["trimmed"] = sum(d["trimmed"] for d in rows)
        r[sp]["unsure"] = sum(0.2 < d["p_true"] < 0.8 for d in rows)
    q = qw.get(cid)
    if q and q["judge_flags"] is not None:
        r["judge"] = evaluate([(by_words(f["claim"], refs, 0.5), True) for f in q["judge_flags"]], refs)
        r["judge"]["judge_s"] = q["judge_s"]; r["judge"]["load_s"] = q["judge_load_s"]
    res[cid] = r
json.dump(res, open(OUT, "w"), indent=1)
keys = [k for k in ("line", "sentence", "llm", "judge")]
print(f"{'method':10} {'U':>4} {'caught':>6} {'uncovU':>6} {'flags':>5} {'FF':>4} {'FF_G':>5} {'FF_O/none':>9} {'mixed':>5} {'units':>5}")
for k in keys:
    rs = [r[k] for r in res.values() if k in r]
    if not rs: continue
    s = lambda f: sum(x[f] if isinstance(x[f], int) else len(x[f]) for x in rs)
    print(f"{k:10} {s('U'):4} {s('caught'):6} {s('uncovered_U'):6} {s('flags'):5} {s('false_flags'):4} {s('false_flags_on_G'):5} {s('flags_on_O_or_nothing'):9} {s('mixed_units'):5} {s('units'):5}")
