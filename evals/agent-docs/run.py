"""Run the ablation: 6 waves (t1/t2 x 3 replicates), each wave = one fresh
replicate per condition A/B/C run concurrently (balanced load).

    python run.py            # all waves not yet in runs.jsonl
"""
import json
import random
import subprocess
import sys
import time
from pathlib import Path

EVAL = Path(__file__).resolve().parent
sys.path.insert(0, str(EVAL))
import build  # noqa: E402

AGENT_MODEL = "sonnet"
TIMEOUT_S = 45 * 60
ALLOWED = ("Read Edit Write Glob Grep TodoWrite "
           "Bash(python:*) Bash(python3:*) Bash(py:*) Bash(npx:*) Bash(npm:*) Bash(node:*) "
           "Bash(git status:*) Bash(git diff:*) Bash(git log:*) Bash(git show:*) Bash(ls:*) Bash(cat:*) "
           "Bash(head:*) Bash(tail:*) Bash(grep:*) Bash(rg:*) Bash(find:*) Bash(wc:*) Bash(sed:*) "
           "Bash(cd:*) Bash(echo:*) Bash(pwd:*)")
DENIED = "WebFetch WebSearch Agent Task PowerShell"
WAVES = [("t1", 1), ("t2", 1), ("t1", 2), ("t2", 2), ("t1", 3), ("t2", 3)]


def launch(rep_dir: Path, rid: str, task: str):
    prompt = (EVAL / "tasks" / f"{task}.txt").read_text(encoding="utf-8").strip()
    cmd = ["claude", "-p", prompt, "--model", AGENT_MODEL, "--output-format", "stream-json", "--verbose",
           "--setting-sources", "project", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
           "--disable-slash-commands", "--no-session-persistence", "--permission-mode", "acceptEdits",
           "--allowedTools", *ALLOWED.split(), "--disallowedTools", *DENIED.split()]
    out = open(EVAL / "transcripts" / f"{rid}.jsonl", "w", encoding="utf-8")
    err = open(EVAL / "transcripts" / f"{rid}.err", "w", encoding="utf-8")
    exe = subprocess.list2cmdline  # noqa: F841 (Windows: resolve claude via shell-less lookup)
    return subprocess.Popen(cmd, cwd=rep_dir, stdout=out, stderr=err, stdin=subprocess.DEVNULL,
                            shell=False), out, err


def save_diff(rep_dir: Path, rid: str):
    subprocess.run(["git", "add", "-A"], cwd=rep_dir, capture_output=True)
    diff = subprocess.run(["git", "diff", "--cached", "HEAD", "--", ".", ":(exclude)frontend/resumate-webapp/node_modules"],
                          cwd=rep_dir, capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    (EVAL / "grades" / f"{rid}.diff").write_text(diff, encoding="utf-8")
    subprocess.run(["git", "reset", "-q"], cwd=rep_dir, capture_output=True)


def main():
    done = set()
    log = EVAL / "runs.jsonl"
    if log.exists():
        done = {(r["task"], r["rep"]) for r in map(json.loads, log.read_text(encoding="utf-8").splitlines())}
    for task, rep in WAVES:
        if (task, rep) in done:
            continue
        conds = ["A", "B", "C"]
        random.shuffle(conds)
        procs = []
        for cond in conds:
            d = build.build(cond, task, rep)
            rid = d.name[1:]
            p, o, e = launch(d, rid, task)
            procs.append((cond, rid, d, p, o, e, time.time()))
            print(f"[{time.strftime('%H:%M:%S')}] {task} rep{rep} launched {rid}", flush=True)
        for cond, rid, d, p, o, e, t0 in procs:
            try:
                code = p.wait(timeout=max(1, TIMEOUT_S - (time.time() - t0)))
            except subprocess.TimeoutExpired:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
                code = "timeout"
            o.close(); e.close()
            save_diff(d, rid)
            rec = {"id": rid, "cond": cond, "task": task, "rep": rep, "exit": code,
                   "seconds": round(time.time() - t0)}
            with open(log, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")
            print(f"[{time.strftime('%H:%M:%S')}] {task} rep{rep} {rid} exit={code} {rec['seconds']}s", flush=True)


if __name__ == "__main__":
    main()
