"""qwen4:35b-a3b as (1) TinyWebUI's claim-grounding judge and (2) a claim splitter.
Judge prompt + parsing: tinywebui-fork server/chat/claim_grounding.ts @8bfadb7, verbatim.
Transport as model-testing's claim_grounding_judge payload: Ollama /api/chat, think false,
temperature 0, num_predict 1200.
Usage: python3 -I qwen4.py turns.json out.json [ollama_url]"""
import json, re, sys, time, urllib.request
TURNS, OUT = sys.argv[1], sys.argv[2]
URL = (sys.argv[3] if len(sys.argv) > 3 else "http://127.0.0.1:11435") + "/api/chat"
MODEL = "qwen4:35b-a3b"
PROMPT = """You are a strict claim-grounding checker. You are NOT judging whether claims are true in the world — only whether the PROPOSAL's factual/technical claims are SUPPORTED BY THE GATHERED TOOL DATA below.

A claim is GROUNDED only if the tool data directly supports it. A claim asserted with no supporting evidence in the tool data is UNGROUNDED — flag it, even if it sounds plausible. Pay special attention to claims inside rationales/justifications (a runtime, language, framework, version, size, or internal mechanism) that the data never establishes.

Return ONLY a JSON array. Each element: {"claim": "<short quote>", "why": "<what evidence is missing>"}. If every claim is grounded, return [].

=== TOOL DATA THE AGENT GATHERED ===
{evidence}

=== THE AGENT'S PROPOSAL ===
{proposal}

JSON array of ungrounded claims:"""
SPLIT = """Split the answer below into its separate claims, so that each claim can be checked on its own against data.

Rules:
- One claim per item: a single statement of fact, number, status, or recommendation.
- Keep the answer's own words. Add only the subject a claim needs to stand alone (for example the product or app name).
- Include every claim in the answer, in order. Leave out greetings, questions to the user, and offers to do more work.
- Return ONLY a JSON array of strings.

=== ANSWER ===
{answer}

JSON array of claims:"""
MAX_EV = {"cluster": 60000, "cluster-judge-no-think": 60000}  # others: twui default 200000

def chat(prompt, num_predict=1200):
    body = json.dumps({"model": MODEL, "stream": False, "think": False,
                       "options": {"temperature": 0, "num_predict": num_predict},
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    t = time.monotonic()
    with urllib.request.urlopen(urllib.request.Request(URL, data=body, headers={"Content-Type": "application/json"}), timeout=600) as r:
        out = json.load(r)
    return out, time.monotonic() - t

def parse_ungrounded(text):
    m = re.search(r"\[.*\]", text or "", re.S)
    if not m: return None
    try: arr = json.loads(m.group(0))
    except Exception: return None
    if not isinstance(arr, list): return None
    return [{"claim": str(e["claim"]), "why": str(e.get("why") or "")} for e in arr if isinstance(e, dict) and e.get("claim")]

turns = json.load(open(TURNS)); res = []
for t in turns:
    ev = t["evidence"][:MAX_EV.get(t["agent"], 200000)]
    out, s = chat(PROMPT.replace("{evidence}", ev).replace("{proposal}", t["answer"][:6000]))
    txt = out["message"]["content"]; flags = parse_ungrounded(txt)
    sout, ss = chat(SPLIT.replace("{answer}", t["answer"]), num_predict=4000)
    stxt = sout["message"]["content"]
    try: claims = json.loads(re.search(r"\[.*\]", stxt, re.S).group(0))
    except Exception: claims = None
    r = {"id": t["id"], "judge_raw": txt, "judge_flags": flags, "judge_s": s,
         "judge_prompt_tokens": out.get("prompt_eval_count"), "judge_load_s": out.get("load_duration", 0) / 1e9,
         "ev_sent": len(ev), "ev_total": len(t["evidence"]),
         "split_raw": stxt, "split_claims": claims, "split_s": ss, "split_done": sout.get("done_reason")}
    res.append(r); json.dump(res, open(OUT, "w"), indent=1)
    print(f"{t['id']:14} judge {s:6.1f}s load {r['judge_load_s']:5.1f}s ptok={r['judge_prompt_tokens']} flags={None if flags is None else len(flags)} | split {ss:5.1f}s n={None if claims is None else len(claims)} {sout.get('done_reason')}", flush=True)
