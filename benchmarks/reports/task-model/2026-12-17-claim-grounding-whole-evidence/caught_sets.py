"""Per-reference caught sets (private analysis; prints ids and counts, claim text only with SHOW=1)."""
import json, os, sys
SCORE, CASES, LABELS, UNITS, QWEN = sys.argv[1:6]; DECS = sys.argv[6:]
src = open(SCORE).read().split("\nres = {}")[0]
def load(dec):
    sys.argv = ["score.py", CASES, LABELS, UNITS, dec, QWEN, "/dev/null"]; g = {}; exec(src, g); return g
out = {}
for dec in DECS:
    g = load(dec); caught = set(); jc = set()
    for cid in g["units"]:
        refs = g["ref_for"](cid)
        U = {k for k, r in enumerate(refs) if r["label"] == "U"}
        for sp in g["units"][cid]:
            if sp == "sentence": continue
            for d in (d for d in g["dec"] if d["case"] == cid and d["splitter"] == sp):
                if sp == "llm" and cid in g["LMAP"]:
                    nk = {r["n"]: k for k, r in enumerate(refs)}; cov = [nk[n] for n in g["LMAP"][cid][d["i"]]["refs"]]
                else:
                    cov = g["by_position"](cid, d["claim"], refs) if sp != "llm" else None
                    if cov is None: cov = g["by_words"](d["claim"], refs)
                if d["flagged"]: caught |= {(cid, k) for k in cov if k in U}
        q = g["qw"].get(cid)
        if q and q["judge_flags"] is not None:
            for f in q["judge_flags"]: jc |= {(cid, k) for k in g["by_words"](f["claim"], refs, 0.5) if k in U}
    out[dec] = (caught, jc)
names = list(out)
for n in names:
    c, j = out[n]
    print(f"{os.path.basename(n):26} decide {len(c)} judge {len(j)} both {len(c & j)} decide-only {len(c - j)} judge-only {len(j - c)} union {len(c | j)}")
if len(names) == 2:
    a, b = out[names[0]][0], out[names[1]][0]
    print("lost (trimmed caught, whole missed):", len(a - b), " gained:", len(b - a))
    print("lost ones the judge caught:", len((a - b) & out[names[0]][1]))
