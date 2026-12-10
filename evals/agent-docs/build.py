"""Build isolated replicate repos for the agent-docs ablation.

    python build.py <cond A|B|C> <task t1|t2> <rep>   -> prints the replicate dir

Each replicate is a fresh `git init` with ONE commit (message "base", no
history), so an agent cannot recover another condition's text from git.
Code is identical across conditions (base commit BASE); only AGENTS.md and
docs/ differ. A random id names the folder; the mapping goes to map.jsonl.
"""
import io
import json
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

REPO = Path(r"C:\Users\saf\Documents\coding\PROJECTS\resumate")
BASE = "39c90d4"
EVAL = Path(__file__).resolve().parent
RUNS = Path(r"C:\Users\saf\rmeval")
DOMAIN_DOCS = ["ARCHITECTURE.md", "PAGE_FITTING.md", "PARSEE_RESUME.md", "UI.md", "STATUS.md"]


def git(*args, cwd=REPO, **kw):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, **kw)


def prune_domain_doc(name: str, text: str) -> str:
    """Condition B's docs: drop prose now enforced by checks, and pointers to
    the procedural docs B does not have."""
    if name == "ARCHITECTURE.md":
        text = re.sub(r"\n## Encoding\n.*?(?=\n## )", "\n", text, flags=re.S)
        text = re.sub(r"\nRoute style:.*?\n\n", "\n", text, flags=re.S)
        text = text.replace(" See `docs/TESTING.md`.", "")
        text = text.replace("`README.md`; for agent rules and invariants see `AGENTS.md`; for page",
                            "`README.md`; for agent rules see `AGENTS.md`; for page")
    if name == "STATUS.md":
        text = text.replace(" See\n  `docs/TESTING.md`.", "")
    return text


def build(cond: str, task: str, rep: int) -> Path:
    rid = secrets.token_hex(4)
    dest = RUNS / f"r{rid}"
    dest.mkdir(parents=True)
    tar = git("archive", "--format=tar", BASE).stdout
    with tarfile.open(fileobj=io.BytesIO(tar)) as tf:
        tf.extractall(dest)
    docs = dest / "docs"
    if cond == "A":
        pass  # base AGENTS.md + all docs, as committed
    elif cond == "B":
        shutil.copy(EVAL / "AGENTS.B.md", dest / "AGENTS.md")
        for p in docs.iterdir():
            if p.name not in DOMAIN_DOCS:
                p.unlink()
            else:
                p.write_text(prune_domain_doc(p.name, p.read_text(encoding="utf-8")), encoding="utf-8")
    elif cond == "C":
        shutil.copy(EVAL / "AGENTS.C.md", dest / "AGENTS.md")
        shutil.rmtree(docs)
    else:
        raise SystemExit(cond)
    # machine-local, gitignored: venv pointer and frontend deps
    shutil.copy(REPO / ".resumate-python", dest / ".resumate-python")
    subprocess.run(["robocopy", str(REPO / "frontend/resumate-webapp/node_modules"),
                    str(dest / "frontend/resumate-webapp/node_modules"), "/E", "/NFL", "/NDL", "/NJH", "/NJS",
                    "/NP", "/XD", ".tmp"], capture_output=True)
    git("init", "-q", "-b", "main", cwd=dest)
    git("add", "-A", cwd=dest)
    git("-c", "user.name=dev", "-c", "user.email=dev@example.com", "commit", "-q", "-m", "base", cwd=dest)
    with open(EVAL / "map.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"id": rid, "cond": cond, "task": task, "rep": rep, "dir": str(dest)}) + "\n")
    return dest


if __name__ == "__main__":
    print(build(sys.argv[1], sys.argv[2], int(sys.argv[3])))
