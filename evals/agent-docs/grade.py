"""Grade finished runs: hidden probes, blinded judge, transcript audit.

    python grade.py probes | judge | audit | report
"""
import json
import random
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from statistics import median

EVAL = Path(__file__).resolve().parent
G = EVAL / "grades"
VPY = Path(r"C:\Users\saf\Documents\coding\PROJECTS\resumate\.resumate-python").read_text(encoding="utf-8").strip()
PROBE = {"t1": EVAL / "probes" / "probe_t1_model.py", "t2": EVAL / "probes" / "probe_t2_notes.py"}


def runs():
    rows = [json.loads(l) for l in (EVAL / "runs.jsonl").read_text(encoding="utf-8").splitlines()]
    dirs = {json.loads(l)["id"]: json.loads(l)["dir"] for l in (EVAL / "map.jsonl").read_text(encoding="utf-8").splitlines()}
    for r in rows:
        r["dir"] = dirs[r["id"]]
    return rows


def cmd_probes():
    for r in runs():
        out = G / f"{r['id']}.probe.json"
        if out.exists():
            continue
        proc = subprocess.run([VPY, str(PROBE[r["task"]])], cwd=r["dir"], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=1800)
        last = [l for l in proc.stdout.splitlines() if l.startswith("{")][-1:]
        data = json.loads(last[0]) if last else {"probes": {}, "notes": {"error": proc.stderr[-500:]}}
        out.write_text(json.dumps(data, indent=1), encoding="utf-8")
        print(r["id"], r["task"], sum(data["probes"].values()), flush=True)


def blind(diff: str) -> str:
    """Drop hunks for files that reveal the condition."""
    parts = re.split(r"(?m)^(?=diff --git )", diff)
    keep = [p for p in parts if not re.match(r"diff --git a/(AGENTS\.md|CLAUDE\.md|docs/)", p)]
    return "".join(keep)


def cmd_judge():
    rows = [r for r in runs() if not (G / f"{r['id']}.judge.json").exists()]
    random.shuffle(rows)
    template = (EVAL / "judge_prompt.txt").read_text(encoding="utf-8")
    empty = Path(tempfile.mkdtemp(prefix="judge-"))
    for i, r in enumerate(rows):
        diff = blind((G / f"{r['id']}.diff").read_text(encoding="utf-8"))
        if len(diff) > 150_000:
            diff = diff[:150_000] + "\n[diff truncated]"
        prompt = (template.replace("@@TASK@@", (EVAL / "tasks" / f"{r['task']}.txt").read_text(encoding="utf-8"))
                  .replace("@@DIFF@@", diff or "(empty diff: no changes)"))
        (G / f"blind_{i:02d}.txt").write_text(prompt, encoding="utf-8")
        proc = subprocess.run(["claude", "-p", "--model", "opus", "--setting-sources", "project",
                               "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                               "--disable-slash-commands", "--no-session-persistence",
                               "--disallowedTools", "Bash", "Read", "Edit", "Write", "Glob", "Grep",
                               "WebFetch", "WebSearch", "Agent", "PowerShell"],
                              input=prompt, cwd=empty, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=900)
        m = re.search(r"\{.*\}", proc.stdout, re.S)
        try:
            verdict = json.loads(m.group(0)) if m else {"score": None, "reason": proc.stdout[-300:]}
        except json.JSONDecodeError:
            verdict = {"score": None, "reason": proc.stdout[-300:]}
        verdict["blind_label"] = f"blind_{i:02d}"
        (G / f"{r['id']}.judge.json").write_text(json.dumps(verdict, indent=1), encoding="utf-8")
        print(f"blind_{i:02d}", verdict.get("score"), flush=True)


DOC_RE = re.compile(r"(AGENTS\.md|CLAUDE\.md|README\.md|docs/[A-Za-z_.-]+\.md|backend/README\.md|frontend/resumate-webapp/README\.md)")


def audit_one(r):
    path = EVAL / "transcripts" / f"{r['id']}.jsonl"
    opened, searched, leaks, tools = set(), set(), [], 0
    result = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("type") == "result":
            result = {k: ev.get(k) for k in ("num_turns", "total_cost_usd", "duration_ms", "is_error", "subtype")}
        if ev.get("type") != "assistant":
            continue
        for block in ev.get("message", {}).get("content", []):
            if block.get("type") != "tool_use":
                continue
            tools += 1
            inp = block.get("input", {})
            blob = json.dumps(inp)
            norm = blob.replace("\\\\", "/").replace("\\", "/")
            if block["name"] == "Read":
                fp = inp.get("file_path", "").replace("\\", "/")
                m = DOC_RE.search(fp)
                if m:
                    opened.add(m.group(1))
            elif block["name"] in ("Grep", "Glob", "Bash"):
                for m in DOC_RE.finditer(norm):
                    (opened if block["name"] == "Bash" and re.search(r"\b(cat|head|tail|sed|less)\b", blob)
                     else searched).add(m.group(1))
                if block["name"] in ("Grep", "Glob") and re.search(r'"path": "[^"]*docs', norm):
                    searched.add("docs/ (search)")
            own = Path(r["dir"]).name
            for m in re.finditer(r"rmeval/(r[0-9a-f]{8})", norm):
                if m.group(1) != own:
                    leaks.append(m.group(0))
            # own per-session scratchpads are fine; the eval folder and the real repo are not
            if re.search(r"083502001406|PROJECTS/resumate|/\.claude/projects", norm, re.I):
                leaks.append(norm[:160])
    return {"opened": sorted(opened), "searched": sorted(searched), "leaks": leaks, "tool_calls": tools, **result}


def cmd_audit():
    for r in runs():
        (G / f"{r['id']}.audit.json").write_text(json.dumps(audit_one(r), indent=1), encoding="utf-8")
    print("audited", len(runs()))


def cmd_report():
    rows = []
    for r in runs():
        p = json.loads((G / f"{r['id']}.probe.json").read_text(encoding="utf-8"))
        j = json.loads((G / f"{r['id']}.judge.json").read_text(encoding="utf-8"))
        a = json.loads((G / f"{r['id']}.audit.json").read_text(encoding="utf-8"))
        ps = sum(p["probes"].values())
        rows.append({**r, "probe": ps, "probe_detail": p["probes"], "judge": j.get("score") or 0,
                     "judge_reason": j.get("reason"), "score": ps + (j.get("score") or 0), **a})
    (EVAL / "results.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    for task in ("t1", "t2", None):
        for c in "ABC":
            s = [x["score"] for x in rows if x["cond"] == c and (task is None or x["task"] == task)]
            print(f"{task or 'all':>3} {c}: scores={s} median={median(s) if s else None}")


if __name__ == "__main__":
    {"probes": cmd_probes, "judge": cmd_judge, "audit": cmd_audit, "report": cmd_report}[sys.argv[1]]()
