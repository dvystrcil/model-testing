"""AC1 follow-up: re-run the decide calls whose evidence AC1 trimmed, now with the WHOLE
evidence on max-01's llama-server (ctx/batch/ubatch 49152). Same model, quant, phrasing A
and INSTR as decide.py in 2026-12-16-claim-splitting-decision-vs-judge (copied verbatim).

Untrimmed AC1 rows keep their AC1 answer (same model, same whole input). They are also
re-run once as a CONTROL, stored in p_true_max01 only, to measure laptop-CUDA vs
max-01-ROCm agreement on identical input. Scoring uses the AC1 values for those rows.

No trimming: a call that does not fit raises. Resume per row; a dropped port-forward
is retried. Usage: python3 -I decide_whole.py cases.json ac1_decide.json out.json [url]"""
import json, os, sys, time, urllib.request, urllib.error
CASES, AC1, OUT = sys.argv[1:4]
BASE = sys.argv[4] if len(sys.argv) > 4 else "http://127.0.0.1:18089"
RULE = ("You are NOT judging whether the claim is true in the world, only whether the "
        "gathered tool data directly supports it. A claim asserted with no supporting "
        "evidence in the tool data is unsupported, even if it sounds plausible or is true "
        "in general. Watch for a runtime, language, framework, version, size or internal "
        "mechanism that the data never establishes.")
INSTR = "Is the claim directly supported by the tool data? " + RULE
LIMIT = 49152         # --ubatch-size on max-01; whole prompt must fit
TARGET = LIMIT - 400  # headroom for the template and question (as AC1)

def post(path, obj, timeout=900):
    req = urllib.request.Request(BASE + path, data=json.dumps(obj).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r: return json.load(r)

def retrying(fn, *a):
    """Retry connection failures (port-forward restarts); a 4xx/5xx from the server raises."""
    for n in range(120):
        try: return fn(*a)
        except urllib.error.HTTPError: raise
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as e:
            print(f"  connection: {e!r}; retry {n + 1} in 15 s", flush=True); time.sleep(15)
    raise SystemExit("server unreachable for 30 min")

def ntok(s): return len(retrying(post, "/tokenize", {"content": s})["tokens"])

def save(rows):
    tmp = OUT + ".tmp"; json.dump(rows, open(tmp, "w"), indent=1); os.replace(tmp, OUT)

cases = {c["id"]: c for c in json.load(open(CASES))}
rows = json.load(open(OUT)) if os.path.exists(OUT) else [
    {**r, "ac1_trimmed": r["trimmed"], "ac1_p_true": r["p_true"], "ac1_flagged": r["flagged"], "ac1_ms": r["ms"]}
    for r in json.load(open(AC1))]
# control rows (small, fast) first, then the large ones in order of size
order = sorted(range(len(rows)), key=lambda k: (rows[k]["ac1_trimmed"], rows[k]["ev_tokens_whole"]))
whole_tok, t0, n_done = {}, time.monotonic(), 0
todo = [k for k in order if "p_true_max01" not in rows[k]]
for k in todo:
    r = rows[k]; ev = cases[r["case"]]["evidence"]
    if r["case"] not in whole_tok: whole_tok[r["case"]] = ntok(ev)
    need = whole_tok[r["case"]] + ntok(r["claim"])
    if need > TARGET: raise SystemExit(f"{r['case']} {r['splitter']} #{r['i']}: {need} tokens > {TARGET}; not trimming")
    t = time.monotonic()
    out = retrying(post, "/v1/systemone", {"state": {"tool_data": ev, "claim": r["claim"]},
                                           "questions": {"q": {"type": "noul", "instructions": INSTR}}})
    ms = (time.monotonic() - t) * 1000
    p = out["answers"]["q"]["noul"]
    r.update({"p_true_max01": p, "ms_max01": ms, "input_tokens_max01": out.get("usage", {}).get("input_tokens"),
              "ev_tokens_whole_max01": whole_tok[r["case"]]})
    if r["ac1_trimmed"]:  # the re-run replaces the trimmed answer
        r.update({"p_true": p, "flagged": p < 0.5, "ms": ms, "trimmed": False, "ev_chars": len(ev),
                  "input_tokens": r["input_tokens_max01"], "rerun_whole": True})
    save(rows); n_done += 1
    if n_done % 10 == 0 or ms > 30000:
        el = time.monotonic() - t0
        print(f"{n_done}/{len(todo)} {r['case']:14} {r['splitter']:8} tok={need:6} {ms/1000:6.1f}s "
              f"p={p:.3f} ac1={r['ac1_p_true']:.3f} trimmed={r['ac1_trimmed']} elapsed={el/3600:.2f}h", flush=True)
print("DONE", len(rows), "rerun", sum(1 for r in rows if r.get("rerun_whole")), flush=True)
