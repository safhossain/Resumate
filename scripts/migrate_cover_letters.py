"""Move cover letters embedded in sessions into the cover-letter library.

    python scripts/migrate_cover_letters.py            # dry run: print the plan
    python scripts/migrate_cover_letters.py --apply    # do it (backs up first)
    python scripts/migrate_cover_letters.py --restore  # put backups back

Sessions saved before the library hold their uploaded cover letter inside
session.json (``cover_letter`` with placeholders etc.) and cl_original.* in
the session folder. They keep working as they are; migrating lets other
sessions reuse the letter. Letters with byte-identical files become ONE saved
letter, using the mapping (placeholders) of the most recently updated session
in that group; the dry run lists which sessions had a different mapping.
Each session keeps its own generated letters.

Stop the API (npm run dev) before --apply or --restore. Standard library
only. Prints names and counts, never document text.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.api import session_store as store

BACKUP = "backup_pre_library"
# Saved letters this script created (so --restore removes only those).
MANIFEST = "migrated_cover_letters.json"


def _manifest_path() -> Path:
    return store.DOCUMENTS_DIR / MANIFEST


def _manifest() -> list[str]:
    path = _manifest_path()
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
_SUFFIX = {"docx": ".docx", "txt": ".txt", "tex": ".tex"}


def _read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _candidates() -> list[dict]:
    found = []
    if not store.SESSIONS_DIR.exists():
        return found
    for sdir in sorted(store.SESSIONS_DIR.iterdir()):
        sf = sdir / "session.json"
        if not sf.exists():
            continue
        data = _read(sf)
        cl = data.get("cover_letter")
        if not (isinstance(cl, dict) and cl.get("uploaded") and not cl.get("document_id")):
            continue
        original = sdir / f"cl_original{_SUFFIX.get(cl.get('file_format'), '')}"
        found.append({
            "sdir": sdir, "data": data, "cl": cl, "original": original,
            "hash": hashlib.sha256(original.read_bytes()).hexdigest() if original.exists() else None,
        })
    return found


def _mapping(cl: dict) -> list:
    return sorted((k, p.get("type"), p.get("start_offset"), p.get("end_offset"))
                  for k, p in (cl.get("placeholders") or {}).items())


def _groups(cands: list[dict]) -> list[list[dict]]:
    groups: dict[str, list[dict]] = {}
    for c in cands:
        if c["hash"]:
            groups.setdefault(c["hash"], []).append(c)
    out = []
    for members in groups.values():
        members.sort(key=lambda c: c["data"].get("updated_at", ""), reverse=True)
        out.append(members)
    return out


def plan() -> list[list[dict]]:
    cands = _candidates()
    groups = _groups(cands)
    missing = [c for c in cands if not c["hash"]]
    print(f"{len(cands)} session(s) with an embedded cover letter -> {len(groups)} saved letter(s)\n")
    for i, members in enumerate(groups, 1):
        rep = members[0]
        print(f"[{i}] {rep['cl'].get('original_filename')} ({rep['cl'].get('file_format')}): "
              f"mapping from '{store.effective_name(rep['data'])}' ({rep['sdir'].name}, "
              f"{len(rep['cl'].get('placeholders') or {})} placeholders)")
        for c in members:
            same = _mapping(c["cl"]) == _mapping(rep["cl"])
            print(f"     - {store.effective_name(c['data'])} ({c['sdir'].name}): "
                  f"{len(c['cl'].get('placeholders') or {})} placeholders"
                  f"{'' if same else ' -> uses the mapping above instead of its own'}, "
                  f"keeps {len(c['cl'].get('outputs') or [])} generated letter(s)")
    for c in missing:
        print(f"skip: {c['sdir'].name}: cover-letter file missing")
    return groups


def apply(groups: list[list[dict]]) -> None:
    created = _manifest()
    for members in groups:
        rep = members[0]
        document_id = store.new_document_id()
        ddir = store.document_dir(document_id)
        ddir.mkdir(parents=True)
        shutil.copy2(rep["original"], ddir / rep["original"].name)
        old_revisions = rep["sdir"] / "revisions" / "cover_letter"
        if old_revisions.exists():
            shutil.copytree(old_revisions, ddir / "revisions")
        fields = {k: v for k, v in rep["cl"].items() if k not in store.SESSION_CL_KEYS}
        doc = store.create_document(
            document_id, "cover_letter", fields,
            fallback_name=store.default_session_name(rep["cl"].get("original_filename") or "cover_letter"),
        )
        for c in members:
            backup = c["sdir"] / BACKUP
            backup.mkdir(exist_ok=True)
            shutil.copy2(c["sdir"] / "session.json", backup / "session.json")
            for f in list(c["sdir"].glob("cl_original.*")) + list(c["sdir"].glob("cl_template.*")):
                shutil.move(str(f), backup / f.name)
            data = c["data"]
            data["cover_letter"] = {k: c["cl"][k] for k in store.SESSION_CL_KEYS if k in c["cl"]}
            data["cover_letter"]["document_id"] = document_id
            store._atomic_write_json(c["sdir"] / "session.json", data)
        created.append(document_id)
        _manifest_path().write_text(json.dumps(created, indent=2), encoding="utf-8")
        print(f"saved '{doc['name']}' ({document_id}), linked from {len(members)} session(s)")


def restore() -> None:
    restored = 0
    for sdir in sorted(store.SESSIONS_DIR.iterdir()) if store.SESSIONS_DIR.exists() else []:
        backup = sdir / BACKUP
        if not (backup / "session.json").exists():
            continue
        linked = (_read(sdir / "session.json").get("cover_letter") or {}).get("document_id")
        for f in backup.iterdir():
            if f.name != "session.json":
                shutil.move(str(f), sdir / f.name)
        shutil.copy2(backup / "session.json", sdir / "session.json")
        shutil.rmtree(backup)
        restored += 1
        print(f"restored {sdir.name}" + (f" (was linked to {linked})" if linked else ""))
    kept = []
    for document_id in _manifest():
        try:
            name = store.get_document(document_id).get("name")
            store.delete_document(document_id)
            print(f"deleted saved letter '{name}' (created by the migration)")
        except FileNotFoundError:
            pass
        except store.DocumentInUse:
            kept.append(document_id)
            print(f"kept saved letter {document_id}: a session now uses it")
    if kept:
        _manifest_path().write_text(json.dumps(kept, indent=2), encoding="utf-8")
    else:
        _manifest_path().unlink(missing_ok=True)
    print(f"{restored} session(s) restored")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--apply", action="store_true", help="migrate (backs up each session first)")
    group.add_argument("--restore", action="store_true", help="undo a migration from the backups")
    args = parser.parse_args()
    if args.restore:
        restore()
        return
    groups = plan()
    if args.apply:
        print()
        apply(groups)
    elif groups:
        print("\nDry run: nothing changed. Re-run with --apply to migrate.")


if __name__ == "__main__":
    main()
