"""Script splitters. `line` is decision_probe.py's statements() from model-testing#237,
plus two drops it never met on its 4 fixtures: markdown table separator rows and code fences."""
import re
SEP = re.compile(r"^\|?[\s:|-]+\|?$")

def by_line(answer):
    out = []
    for ln in answer.splitlines():
        s = ln.strip()
        if not s or s.startswith("#") or s.startswith("```") or SEP.match(s): continue
        out.append(s.strip(" -*"))
    return [x for x in out if x]

# A sentence ends at . ! ? followed by space and an upper-case letter, a quote, a bracket or markup.
SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"'`(\[*])")

def by_sentence(answer):
    out = []
    for ln in by_line(answer):
        out.extend(p.strip() for p in SENT.split(ln) if p.strip())
    return out
