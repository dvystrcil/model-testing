"""Split dumped twui chats into judged turns; port of extractEvidence (claim_grounding.ts @8bfadb7)."""
import json, re, sys
DIGEST_HEAD, DIGEST_TAIL = 400, 200
NOTE = re.compile(r"\n\n---\n> ⚠️ \*\*Unverified claims\*\*.*\Z", re.S)
MF = re.compile(r'"managedFields":\s*\[.*?\]\s*,?', re.S)

def drop_mf(s): return MF.sub('', s)
def one_line(s): return re.sub(r'\s+', ' ', s).strip()

def pointer(tool, aid, content):
    text = drop_mf(content); elided = len(text) - DIGEST_HEAD - DIGEST_TAIL
    label = f"[{tool} result {aid} ({len(content):,} chars) was read through expand_context; what the agent read is below."
    if elided <= 0: return f"{label} Whole result:]\n{text}"
    return f"{label} Its head and tail:]\n{text[:DIGEST_HEAD]}\n… {elided:,} chars elided …\n{text[-DIGEST_TAIL:]}"

def evidence(turn):
    parts, expanded, names = [], set(), {}
    for m in turn:
        if m['role'] != 'assistant': continue
        for c in m['tool_calls']:
            if c['function']['name'] == 'expand_context':
                try:
                    a = str(json.loads(c['function'].get('arguments') or '{}').get('artifact_id', '')).strip()
                    if a: expanded.add(a)
                except Exception: pass
    for m in turn:
        if m['role'] == 'assistant':
            for c in m['tool_calls']:
                names[c['id']] = c['function']['name']
                parts.append(f"{c['function']['name']} {c['function'].get('arguments') or ''}")
        elif m['role'] == 'tool' and isinstance(m['content'], str):
            parts.append(pointer(names.get(m['tool_call_id'] or '', 'tool'), m['artifact_id'], m['content'])
                         if m['artifact_id'] and m['artifact_id'] in expanded else m['content'])
    return one_line(drop_mf('\n'.join(parts)))

def turns(chats):
    for c in chats:
        cur = None
        for m in c['messages']:
            m['tool_calls'] = json.loads(m['tool_calls_json']) if m['tool_calls_json'] else []
            if m['role'] == 'user':
                if cur: yield cur
                cur = {'chat': c['id'], 'agent': c['model'], 'title': c['title'], 'user': m['content'], 'msgs': [], 'seq': m['seq']}
            elif cur: cur['msgs'].append(m)
        if cur: yield cur

if __name__ == '__main__':
    chats = json.load(open(sys.argv[1])); out = []
    for t in turns(chats):
        if not any(m['role'] == 'assistant' and m['tool_calls'] for m in t['msgs']): continue
        finals = [m for m in t['msgs'] if m['role'] == 'assistant' and not m['tool_calls'] and (m['content'] or '').strip()]
        if not finals: continue
        raw = finals[-1]['content']; note = NOTE.search(raw)
        ans = NOTE.sub('', raw)
        ev = evidence(t['msgs'])
        flags = re.findall(r'^> - \*(.*?)\*', note.group(0), re.M) if note else []
        out.append({'id': f"{t['chat'][:8]}#{t['seq']}", 'chat': t['chat'], 'agent': t['agent'], 'title': t['title'],
                    'question': t['user'], 'answer': ans, 'evidence': ev, 'live_judge_flags': flags,
                    'answer_model': finals[-1]['model']})
        print(f"{out[-1]['id']:14} {t['agent']:22} ev={len(ev):7} ans={len(ans):5} flags={len(flags)} {t['title'][:40]}")
    json.dump(out, open(sys.argv[2], 'w'), indent=1)
