#!/usr/bin/env python3
"""
kb_strategy_hold.py — hold notes of numbered versions that nobody approved or that skip a
version, before anything is registered.

    kb_strategy_hold.py --kb <kb> --manifest <run>/manifest.json [--allow <raw_path> … --reason "<operator's words>"]

Runs between ``kb_detect.py`` and ``kb_register.py``. It looks only at libraries whose
contract manifest has ``version_series`` (one entry per version of a document, such as an
agreed strategy). That rule names the fields that make a series (``group_by``) and the
version number (``number``); the note states them in its frontmatter under the same names.

A note is held when:

- ``series``: a ``group_by`` field or the number is missing, or the number is not whole;
- ``approval``: its approval field (config ``review.approval_field``, ``approved_by_ref``)
  is missing, or does not name the operator's message or inbox item **with its date**;
- ``version``: its number is neither a version that is live (a corrected copy) nor the one
  after the last live version (1 for a new series). Earlier notes of the same run count.

A held note leaves the manifest before registration, so nothing about it is stored and the
next run finds it again. ``<run>/held.json`` and the summary list each with its reasons:
the operator gives the approval, corrects the note, or adds the missing version.
``--allow`` keeps a note in the run on the operator's word (attended runs only).

Exit: 0 nothing held · 1 notes held (listed; go on with the rest) · 2 stop (no manifest, no
graph, --allow without a reason, or any other error: nothing was checked).
"""
import argparse
import re
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402
import kbapi  # noqa: E402
import kb_detect  # noqa: E402
import kb_tuning  # noqa: E402

HELD_FILE = "held.json"
MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
DATE = re.compile(rf"\b\d{{4}}-\d{{2}}-\d{{2}}\b|\b\d{{1,2}}(?:st|nd|rd|th)?\s+{MONTH}\.?,?\s+\d{{4}}\b"
                  rf"|\b{MONTH}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}\b", re.I)
NAMES_NOTHING = re.compile(r"^(?:yes|ok|okay|approved|approval|final|agreed|confirmed|done|true|"
                           r"tbd|pending|none|null|n/?a|by|on|the)$", re.I)


def approval_problem(ref):
    """Why ``ref`` is not a named approval, or None when it is one."""
    ref = str(ref or "").strip().strip("<>").strip()
    if not ref or ref.lower() in ("null", "none", "~"):
        return "no approval is recorded"
    if not DATE.search(ref):
        return "the approval has no date"
    words = [w for w in re.findall(r"[^\W\d_]+", DATE.sub(" ", ref)) if not NAMES_NOTHING.match(w)]
    if not words:
        return "the approval does not say which message or inbox item it is"
    return None


def _norm(value):
    return re.sub(r"[\W_]+", " ", str(value or "").casefold()).strip()


def _number(value):
    s = str(value if value is not None else "").strip()
    return int(s) if re.fullmatch(r"[1-9]\d*", s) else None


def live_versions(client, library, rule):
    """``{series key: {numbers}}`` of the live entries."""
    out, offset = {}, 0
    while True:
        page = client.list_atoms([library], category=rule["category"], limit=100, offset=offset)
        items = page.get("items") or []
        for row in items:
            atom = client.get_atom(row["uid"])
            fields = dict(atom, **(atom.get("fields") or {}))
            fields.update(atom.get("properties") or {})
            n = _number(fields.get(rule["number"]))
            if n:
                out.setdefault(tuple(_norm(fields.get(f)) for f in rule["group_by"]), set()).add(n)
        offset += len(items)
        if not items or offset >= (page.get("total") or 0):
            return out


def check(items, rule, live, approval_field, allowed=()):
    """``[{id, raw_path, problems: [{kind, detail}]}]`` of the held notes of one library.
    ``items``: manifest rows with their frontmatter in ``fm``."""
    held, live = [], {k: set(v) for k, v in live.items()}
    for it in sorted(items, key=lambda i: (_number(i["fm"].get(rule["number"])) or 0, i["raw_path"])):
        fm, problems = it["fm"], []
        missing = [f for f in rule["group_by"] if not _norm(fm.get(f))]
        n = _number(fm.get(rule["number"]))
        if missing:
            problems.append({"kind": "series", "detail": f"no {' and no '.join(missing)} in the note"})
        if n is None:
            problems.append({"kind": "series", "detail": f"no whole-number {rule['number']} in the note"})
        why = approval_problem(fm.get(approval_field))
        if why:
            problems.append({"kind": "approval", "detail": why})
        key = tuple(_norm(fm.get(f)) for f in rule["group_by"])
        if n and not missing:
            have = live.get(key) or set()
            last = max(have, default=0)
            if n not in have and n != last + 1:
                problems.append({"kind": "version", "detail":
                                 f"{rule['number']} {n} does not follow "
                                 + (f"{rule['number']} {last}, the last one loaded" if last else
                                    f"any version: the first one must be {rule['number']} 1")})
        if problems and it["raw_path"] not in allowed:
            held.append({"id": it.get("id"), "raw_path": it["raw_path"], "problems": problems})
        elif n and not missing:
            live.setdefault(key, set()).add(n)
    return held


@kblib.stops_on_any_error
def main(argv=None, client=None):
    ap = argparse.ArgumentParser(description="Hold version notes with no named approval or a skipped version.")
    ap.add_argument("--kb", help="the kb dir (default: <KB root>/kb)")
    ap.add_argument("--manifest", required=True, help="the run manifest kb_detect.py wrote")
    ap.add_argument("--allow", action="append", default=[], help="keep this raw_path in the run (repeatable)")
    ap.add_argument("--reason", default="", help="the operator's own words, with --allow")
    ap.add_argument("--backend", choices=kbapi.BACKENDS)
    a = ap.parse_args(argv)
    if a.kb:
        kblib.pin_kb_dir(Path(a.kb).expanduser())
    kb, path = kblib.kb_dir(), Path(a.manifest)
    out = {"manifest": str(path)}

    def stop(why):
        kblib.emit_summary(dict(out, error=why, exit=kblib.EXIT_STOP))
        return kblib.EXIT_STOP

    man = kblib.read_json(path)
    if not isinstance(man, dict):
        return stop(f"no manifest at {path}")
    if a.allow and not a.reason.strip():
        return stop("--allow needs the operator's words in --reason")
    lists = {k: man.get(k) or [] for k in ("new", "changed")}
    by_lib = {}
    for row in lists["new"] + lists["changed"]:
        by_lib.setdefault(row["library"], []).append(row)
    held, checked = [], 0
    try:
        for library, rows in sorted(by_lib.items()):
            if client is None:
                kbapi.reexec_if_needed(a.backend)
                client = kbapi.connect(backend=a.backend)
            rule = kblib.load_manifest(library, client=client).get("version_series")
            if not rule:
                continue
            notes = []
            for row in rows:
                src = Path(row.get("abs_path") or kb.parent / row["raw_path"])
                notes.append(dict(row, fm=kb_detect.fm_scalars(kblib.read_text(src))))
            checked += len(notes)
            held += [dict(h, library=library) for h in check(
                notes, rule, live_versions(client, library, rule),
                kb_tuning.review()["approval_field"], set(a.allow))]
    except (kbapi.KbapiError, OSError) as e:
        return stop(f"{type(e).__name__}: {e}")
    if held:
        gone = {h["raw_path"] for h in held}
        for k, rows in lists.items():
            man[k] = [r for r in rows if r["raw_path"] not in gone]
        man["held"] = [h for h in man.get("held") or [] if h["raw_path"] not in gone] + held
        kblib.write_json(path, man)
    kblib.write_json(path.parent / HELD_FILE, {"at": kblib.now_iso(), "held": held, "allowed": a.allow,
                                              "reason": a.reason.strip()})
    code = kblib.EXIT_FAIL if held else kblib.EXIT_OK
    kblib.emit_summary(dict(out, checked=checked, held=held, exit=code))
    return code


if __name__ == "__main__":
    sys.exit(main())
