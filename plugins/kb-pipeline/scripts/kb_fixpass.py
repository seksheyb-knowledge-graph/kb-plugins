#!/usr/bin/env python3
"""
kb_fixpass.py — build a Checkpoint 2 fix round from the gatekeeper's return
(learning #29), and route deferred State supersessions to kb-edit (#27, #41).

    kb_fixpass.py build --work <work> [--gate <work>/gatekeeper.json]
                        [--items i011 i020 | --items i011,i020]
                        [--blocks-only (default) | --flag-warns | --include-warn]

2.2.0 (proposal G): a fix round pulls in **block findings only** by default; every warn
goes to ``kb-edit-followups.json``. ``--flag-warns`` restores the 2.1 default (a flag
verdict's warns join the round too); ``--include-warn`` also pulls pass verdicts' warns.

Reads the Workflow #3 return (``verdicts`` of GatekeeperSchema; a scoped re-gate's
return works the same) and, per item (from each verdict's ``ops_path``):

- ``defer`` findings (a State supersession the run's State policy does not let it
  write) are appended to ``<work>/kb-edit-followups.json`` as
  ``{kind: "kb-edit", uid, what, state_supersede: {...}, item, check}`` (deduplicated)
  and resolve nothing else: they never start a fix round.
- The round's items (#58) are the items with a ``flag`` verdict (its ``block`` and
  ``warn`` findings; ``--blocks-only``: its ``block`` findings) plus the items of
  atoms the gatekeeper did not return (the return's ``unreturned``, mapped to items
  through ``<work>/atom-map.json``; finding ``check: "unreturned"``). A ``block``
  finding always fixes, whatever the verdict.
- ``warn`` findings that do not join the round (a ``pass`` verdict's, or any under
  ``--blocks-only``) are appended to ``<work>/kb-edit-followups.json`` as
  ``{kind: "warn", uid, item, check, what, evidence, suggestion}`` (deduplicated on
  uid, check and suggestion). ``--include-warn`` pulls a ``pass`` verdict's warns
  into the round instead.
- Each round item: ``<work>/fix/<id>.json`` = ``{item, round, violations:
  {gatekeeper_findings: [{atom, check, severity, evidence, suggestion}]}}``, and the
  item's current ops file is copied to ``<work>/fix/<id>.round<n>.ops.json`` (the ops
  before this fix; ``n`` counts up per item).

It also writes ``<work>/fix/retry.json`` (``{id: {manifest, violations}}``), the
``--retry`` input of ``kb_wf_script.py author``. Then:

    kb_wf_script.py author --work <work> --only <ids> --retry <work>/fix/retry.json
    (re-author; re-assemble, stage, validate)
    kb_wf_script.py gate --work <work> --run <run> --only <ids> --scoped

Exit 0 a round to run · 1 a findings file is missing or unreadable · 3 nothing to fix
(deferrals and warn follow-ups, if any, were still written).
"""
import argparse
import json
import re
import shutil
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402

_DATE = re.compile(r"\b(20\d\d-\d\d-\d\d)\b")


def _load(p, default=None):
    p = Path(p)
    if not p.is_file():
        return default
    return json.loads(p.read_text(encoding="utf-8"))


def item_of(verdict):
    m = re.search(r"([^/\\]+)\.ops\.json$", verdict.get("ops_path") or "")
    return m.group(1) if m else None


def followup(uid, item, f):
    sugg = f.get("suggestion") or ""
    d = _DATE.search(sugg)
    return {"kind": "kb-edit", "uid": uid, "item": item, "check": f.get("check"),
            "what": "State supersession deferred by the run's State policy",
            "state_supersede": {"new_line": sugg, "date": d.group(1) if d else None,
                                "evidence": f.get("evidence")}}


def warn_followup(uid, item, f):
    """A ``warn`` finding that does not start a fix round (a ``pass`` verdict's, or
    any warn under ``--blocks-only``), kept for kb-edit (#58)."""
    return {"kind": "warn", "uid": uid, "item": item, "check": f.get("check"),
            "what": "gatekeeper warn finding not fixed in this run",
            "evidence": f.get("evidence"), "suggestion": f.get("suggestion")}


def _fu_key(x):
    if x.get("kind") == "warn":
        return ("warn", x.get("uid"), x.get("check"), x.get("suggestion"))
    return ("kb-edit", x.get("uid"), (x.get("state_supersede") or {}).get("new_line"))


def _finding(uid, f):
    return {"atom": uid, "check": f.get("check"), "severity": f.get("severity"),
            "evidence": f.get("evidence"), "suggestion": f.get("suggestion")}


def _atom_items(work):
    """``{ref_or_uid: item}`` from ``<work>/atom-map.json`` (for unreturned atoms)."""
    rows = _load(Path(work) / "atom-map.json", [])
    out = {}
    for r in rows if isinstance(rows, list) else []:
        for u in r.get("refs_or_uids") or []:
            out.setdefault(u, r.get("item"))
    return out


def build(work, gate, only=None, blocks_only=False, include_warn=False):
    """Fix items: every item with a ``flag`` verdict (its block and warn findings;
    ``--blocks-only``: its block findings) plus every item with an atom the gatekeeper
    did not return. A ``pass`` verdict's warn findings go to the follow-ups
    (``kind: "warn"``) unless ``include_warn``; a block finding always fixes."""
    work = Path(work)
    verdicts = gate.get("verdicts") or []
    fixes, defers, warns = {}, [], []
    for v in verdicts:
        item = item_of(v)
        if not item or (only and item not in only):
            continue
        uid = v.get("ref_or_uid")
        flagged = v.get("verdict") == "flag"
        for f in v.get("findings") or []:
            sev = f.get("severity")
            if sev == "defer":
                defers.append(followup(uid, item, f))
            elif sev == "block":
                fixes.setdefault(item, []).append(_finding(uid, f))
            elif sev == "warn":
                if blocks_only or not (flagged or include_warn):
                    warns.append(warn_followup(uid, item, f))
                else:
                    fixes.setdefault(item, []).append(_finding(uid, f))
        if flagged and not any(f.get("severity") in ("block", "warn")
                               for f in v.get("findings") or []):
            # a flag with no block or warn finding still holds the item
            fixes.setdefault(item, []).append(
                {"atom": uid, "check": "flag", "severity": "warn",
                 "evidence": "the gatekeeper flagged this atom without a block or warn finding",
                 "suggestion": v.get("notes") or "re-check this atom against the raw note"})

    unreturned = list(gate.get("unreturned") or [])
    unmapped = []
    if unreturned:
        amap = _atom_items(work)
        for uid in unreturned:
            item = amap.get(uid)
            if not item:
                unmapped.append(uid)
                continue
            if only and item not in only:
                continue
            fixes.setdefault(item, []).append(
                {"atom": uid, "check": "unreturned", "severity": "warn",
                 "evidence": "the gatekeeper returned no verdict for this atom",
                 "suggestion": "re-check this atom against the raw note; keep it unless "
                               "it is wrong"})

    fp = work / "kb-edit-followups.json"
    fu = _load(fp, {"batch": work.name, "followups": []})
    seen = {_fu_key(x) for x in fu.get("followups") or []}
    added = {"kb-edit": 0, "warn": 0}
    for d in defers + warns:
        k = _fu_key(d)
        if k not in seen:
            fu.setdefault("followups", []).append(d)
            seen.add(k)
            added[d["kind"]] += 1
    if any(added.values()):
        kblib.write_json(fp, fu)

    fix_dir = work / "fix"
    retry, rounds = {}, {}
    for item, found in sorted(fixes.items()):
        fix_dir.mkdir(exist_ok=True)
        n = 1
        while (fix_dir / f"{item}.round{n}.ops.json").exists():
            n += 1
        src = work / "staging" / f"{item}.ops.json"
        if src.is_file():
            shutil.copyfile(src, fix_dir / f"{item}.round{n}.ops.json")
        kblib.write_json(fix_dir / f"{item}.json",
                         {"item": item, "round": n,
                          "violations": {"gatekeeper_findings": found}})
        retry[item] = {"manifest": {"ops_path": str(src),
                                    "note": "previous ops file is at the same path; overwrite it"},
                       "violations": found}
        rounds[item] = n
    if retry:
        kblib.write_json(fix_dir / "retry.json", retry)
    out = {"items": sorted(fixes), "rounds": rounds, "deferred_to_kb_edit": added["kb-edit"],
           "warn_followups": added["warn"], "unreturned": unreturned}
    if unmapped:
        out["unreturned_unmapped"] = unmapped
    return out


def _parser():
    ap = argparse.ArgumentParser(description="Build a kb-ingest gatekeeper fix round.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--work", required=True)
    b.add_argument("--gate", help="the Workflow #3 return (default <work>/gatekeeper.json)")
    b.add_argument("--items", nargs="+", metavar="ID",
                   help="item ids, space- or comma-separated (default: every flagged item)")
    sev = b.add_mutually_exclusive_group()
    sev.add_argument("--blocks-only", action="store_true",
                     help="the default since 2.2.0: fix block findings only; warns are "
                          "kb-edit follow-ups")
    sev.add_argument("--flag-warns", action="store_true",
                     help="also fix a flag verdict's warn findings (the 2.1 default)")
    sev.add_argument("--include-warn", action="store_true",
                     help="also pull every warn finding, pass verdicts' too, into the round")
    b.add_argument("--kb")
    return ap


@kblib.stops_on_config_error
def main(argv=None):
    a = _parser().parse_args(argv)
    kblib.pin_kb_from_work(a.work)        # #51: --work <kb>/_state/work/<id> pins the root
    work = Path(a.work)
    gp = Path(a.gate) if a.gate else work / "gatekeeper.json"
    try:
        gate = _load(gp)
    except json.JSONDecodeError as e:
        kblib.emit_summary({"error": f"unreadable {gp}: {e}"})
        return kblib.EXIT_FAIL
    if gate is None:
        kblib.emit_summary({"error": f"missing {gp}"})
        return kblib.EXIT_FAIL
    only = set(kblib.split_ids(a.items)) if a.items else None
    blocks_only = not (a.flag_warns or a.include_warn)
    res = build(work, gate, only, blocks_only, a.include_warn)
    kblib.emit_summary(res)
    return kblib.EXIT_OK if res["items"] else kblib.EXIT_VACUOUS


if __name__ == "__main__":
    sys.exit(main())
