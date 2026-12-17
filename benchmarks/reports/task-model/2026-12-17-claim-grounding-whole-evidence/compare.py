"""Compare split-then-decide with the qwen4 judge, by evidence group, for one decide file.
Reuses score.py's claim-to-reference mapping (exec'd from its source, so the two cannot drift).
Set LARGE_FROM=a.json,b.json to define 'large' as trimmed in ANY of those AC1 runs.
Usage: LLM_MAP=llm_map.json python3 -I compare.py score.py cases.json labels.json units.json decide.json qwen4.json
Groups: 'small' = the 9 answers AC1 never trimmed; 'large' = the 18 it trimmed (by AC1's ac1_trimmed,
or 'trimmed' for an AC1 file)."""
import json, sys
SCORE, CASES, LABELS, UNITS, DECIDE, QWEN = sys.argv[1:7]
src = open(SCORE).read().split("\nres = {}")[0]
sys.argv = ["score.py", CASES, LABELS, UNITS, DECIDE, QWEN, "/dev/null"]
g = {}; exec(src, g)
cases, units, dec, qw, LMAP = g["cases"], g["units"], g["dec"], g["qw"], g["LMAP"]
ref_for, by_position, by_words = g["ref_for"], g["by_position"], g["by_words"]

def was_trimmed(d): return d.get("ac1_trimmed", d["trimmed"])
import os
large = {d["case"] for d in dec if was_trimmed(d)}
for f in filter(None, os.environ.get("LARGE_FROM", "").split(",")):  # union across splitter runs
    large |= {d["case"] for d in json.load(open(f)) if was_trimmed(d)}
agg = {}
def add(key, U, G, items):
    a = agg.setdefault(key, {"U": 0, "caught": 0, "flags": 0, "false_flags": 0, "G_only": 0, "G_only_flagged": 0, "answers": 0})
    caught = {k for c, f in items if f for k in c if k in U}
    a["U"] += len(U); a["caught"] += len(caught); a["answers"] += 1
    a["flags"] += sum(f for _, f in items)
    a["false_flags"] += sum(1 for c, f in items if f and not set(c) & U)
    for c, f in items:
        if c and set(c) <= G:
            a["G_only"] += 1; a["G_only_flagged"] += f

for cid in units:
    refs = ref_for(cid)
    if not refs: continue
    U = {k for k, r in enumerate(refs) if r["label"] == "U"}; G = {k for k, r in enumerate(refs) if r["label"] == "G"}
    grp = "large" if cid in large else "small"
    for sp in units[cid]:
        items = []
        for d in (d for d in dec if d["case"] == cid and d["splitter"] == sp):
            if sp == "llm" and cid in LMAP:
                nk = {r["n"]: k for k, r in enumerate(refs)}; cov = [nk[n] for n in LMAP[cid][d["i"]]["refs"]]
            else:
                cov = by_position(cid, d["claim"], refs) if sp != "llm" else None
                if cov is None: cov = by_words(d["claim"], refs)
            items.append((cov, d["flagged"]))
        add((sp, grp), U, G, items); add((sp, "all"), U, G, items)
    q = qw.get(cid)
    if q and q["judge_flags"] is not None:
        items = [(by_words(f["claim"], refs, 0.5), True) for f in q["judge_flags"]]
        add(("judge", grp), U, G, items); add(("judge", "all"), U, G, items)

out = {f"{k[0]}/{k[1]}": v for k, v in sorted(agg.items())}
for v in out.values():
    v["fa_rate_G_only"] = round(v["G_only_flagged"] / v["G_only"], 3) if v["G_only"] else None
print(json.dumps(out, indent=1))
