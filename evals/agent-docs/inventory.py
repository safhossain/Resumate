"""Split agent-facing docs into claims; flag claims that only point at code."""
import re, subprocess, sys, json
from pathlib import Path
root = Path(sys.argv[1])
docs = sys.argv[2:]
code_files = [root/f for f in subprocess.run(["git","ls-files"],cwd=root,capture_output=True,text=True).stdout.split()
              if f.endswith((".py",".ts",".vue",".cjs",".json")) and not f.startswith(("prototyping","fixtures"))]
code = "\n".join(p.read_text(encoding="utf-8",errors="ignore") for p in code_files if p.exists())
tick = re.compile(r"`([^`\n]{2,80})`")
def blocks(text):
    cur=[]; out=[]; fence=False
    for line in text.splitlines():
        if line.startswith("```"): fence = not fence; continue
        if fence: continue
        if not line.strip() or line.startswith("#") or re.match(r"\s*([-*]|\d+\.)\s|\|", line) and not line.startswith("  "):
            if cur: out.append(" ".join(cur)); cur=[]
            if line.strip() and not line.startswith("#") and not re.match(r"\|[-| ]+\|$", line.strip()): cur=[line.strip()]
            continue
        cur.append(line.strip())
    if cur: out.append(" ".join(cur))
    return [b for b in out if len(b) > 25]
rows=[]
for d in docs:
    p = root/d
    text = p.read_text(encoding="utf-8")
    bs = blocks(text)
    refs = 0
    for b in bs:
        toks = [t.strip("()") for t in tick.findall(b)]
        toks = [re.split(r"[ (=:/]", t.split("/")[-1])[0] for t in toks]
        toks = [t for t in toks if len(t) > 3]
        if toks and any(t in code for t in toks): refs += 1
    rows.append({"file": d, "bytes": p.stat().st_size, "claims": len(bs), "code_ref_claims": refs})
print(json.dumps(rows, indent=1))
