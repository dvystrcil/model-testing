#!/usr/bin/env python3
"""Build benchmarks/payloads/release_notes_replay.json from real releases.

The payload replays open-terminal-docker's "Generate AI release notes" step
(.github/workflows/release.yml) over its most recent releases. That step is
the last live caller of gemma4:31b (the stable-diffution repos carry the same
step but have not released since 2026-08-01).

For each release it records what the step itself would have read: the tag,
the release before it (the step takes the newest release other than TAG),
and the first line of every commit message in GitHub's compare of the two.
The prompt template is vendored verbatim from release.yml at a pinned commit,
so the runner renders exactly what the step sent.

    python3 benchmarks/build_release_notes_replay.py --cases 20

Needs `gh` authenticated with read access to the repo (it is public).
"""

import argparse
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).parent.parent
OUT = ROOT / "benchmarks" / "payloads" / "release_notes_replay.json"
REPO = "dvystrcil/open-terminal-docker"
WORKFLOW = ".github/workflows/release.yml"
PRODUCTION_TIMEOUT_S = 120  # the step's `curl --max-time 120`


def gh_api(path: str):
    out = subprocess.run(["gh", "api", path], check=True, capture_output=True, text=True)
    return json.loads(out.stdout)


def workflow_source(commit: str) -> dict:
    """The step's PROMPT line and its Ollama request, verbatim."""
    out = subprocess.run(["gh", "api", f"repos/{REPO}/contents/{WORKFLOW}?ref={commit}",
                          "-H", "Accept: application/vnd.github.raw"],
                         check=True, capture_output=True, text=True).stdout
    prompt = [l.strip() for l in out.splitlines() if l.strip().startswith('PROMPT="')]
    model = re.findall(r'--arg model "([^"]+)"', out)
    timeout = re.findall(r"--max-time (\d+)", out)
    if len(prompt) != 1 or len(model) != 1 or timeout != [str(PRODUCTION_TIMEOUT_S)]:
        raise SystemExit(f"{WORKFLOW}@{commit} changed shape: prompt={len(prompt)} "
                         f"model={model} timeout={timeout}")
    return {"repo": REPO, "path": WORKFLOW, "commit": commit, "step": "Generate AI release notes",
            "prompt_line": prompt[0], "production_model": model[0],
            "production_endpoint": "/api/generate", "production_timeout_s": PRODUCTION_TIMEOUT_S}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", type=int, default=20)
    ap.add_argument("--commit", help="release.yml commit to vendor (default: main's)")
    args = ap.parse_args()

    commit = args.commit or gh_api(f"repos/{REPO}/commits?path={WORKFLOW}&per_page=1")[0]["sha"]
    # Newest first, as the step's own `releases` call returns them.
    releases = [r for r in gh_api(f"repos/{REPO}/releases?per_page=100") if not r["draft"]]
    cases = []
    for rel, prev in zip(releases, releases[1:]):
        if len(cases) == args.cases:
            break
        cmp = gh_api(f"repos/{REPO}/compare/{prev['tag_name']}...{rel['tag_name']}")
        cases.append({"id": rel["tag_name"], "tag": rel["tag_name"], "prev_tag": prev["tag_name"],
                      "published_at": rel["published_at"],
                      "commits": [c["commit"]["message"].split("\n")[0] for c in cmp["commits"]]})

    spec = {
        "name": "release_notes_replay",
        "type": "release_notes_replay",
        "on_demand": True,
        "description": (
            "Replays open-terminal-docker's `Generate AI release notes` step over its most recent "
            "releases. Each answer is scored without a model: empty answers, preamble, sign-off, "
            "a code-fence wrapper, references (#N, versions, SHAs) that are not in the prompt, "
            "commits the notes never mention, and wall time against the step's 120 s curl cap "
            "(past it the release keeps GitHub's generated notes and nothing reports it). "
            "ON DEMAND ONLY. The step posts {model, prompt, stream: false} to /api/generate "
            "with no options and no think field; this runner posts the same prompt as one user "
            "message to /api/chat with no think field and num_predict 4096 (the step has no "
            "cap). That mapping is an approximation of the production request, not the same "
            "call. Sweeps warm the model first, so wall time here excludes the cold load the "
            "step often pays; load_duration is recorded per call."),
        "role": "Release-notes writer (open-terminal-docker release.yml)",
        "prompt_source": workflow_source(commit),
        "payload": {"model": "REPLACED_BY_RUNNER", "stream": False,
                    "options": {"num_predict": 4096}},
        "cases": cases,
    }
    OUT.write_text(json.dumps(spec, indent=2, ensure_ascii=False) + "\n")
    print(f"wrote {OUT} ({len(cases)} cases, release.yml@{commit[:7]})")


if __name__ == "__main__":
    main()
