#!/usr/bin/env python3
"""
kb_review.py — proof that an ingest batch was reviewed, and that what promotes is what
the gatekeeper read.

    kb_review.py check  --work <work>
    kb_review.py accept --work <work> (--key <key> [<key> …] | --all) --reason "<operator's words>"

Why: ``promote`` used to need only a clean validate. Nothing checked that the gatekeeper
ran, that it passed, or that the ops were still the ones it read. With that gap a batch
could not be taken off the write layer during its review either, because nothing could
show afterwards that nothing had changed.

How it works (``<work>/review-ledger.json``):

1. ``kb_batch.py validate`` records the review context in ``batch.json``
   ``validate.context``: a hash of each library's contract, and a hash of the name, type
   and state of every live atom the batch's edges point at.
2. ``kb_wf_script.py gate`` calls ``snapshot``: every op of every gated atom, as
   assembled (``batch-ops.json`` and ``attach-ops.json``), its validate warnings, its
   word-check omissions and the context. It refuses when a staging file is not what was
   assembled, because the gatekeeper reads the staging file.
3. ``kb_wf_script.py save gate`` calls ``record``: each verdict joins its snapshot in the
   ledger. A scoped re-gate replaces only the atoms it returned.
4. ``kb_batch.py promote`` calls ``problems`` and refuses the batch when the list is not
   empty.

The batch may leave the write layer between 2 and 4 (``kb_batch.py release``): the
ledger is about the ops, not about one staged copy of them.

Problems, each with a stable ``key``:

- ``not_reviewed``: an atom, or an op of an item, that no saved gate read.
- ``changed``: the ops on the atom are not the ones the gatekeeper read.
- ``block``: the verdict has a ``block`` finding (a flag with only warns does not hold
  the batch here; Checkpoint 2 decides on those).
- ``unruled_omission``: a word-check omission the gatekeeper did not rule on.
- ``new_warning``: validate now warns about the atom in a way the gatekeeper did not see.
- ``contract_changed``: the library's contract changed since the review.
- ``target_changed``: an atom an edge points at has another name, type or state now.
- ``new_near_duplicate``: assemble now lists the atom beside a near duplicate that the
  gatekeeper was not shown.

A new gate over the named items clears every kind except ``block``, which needs a fix.

Changes that keep a verdict, because a script can show that they do not touch what the
gatekeeper judged:

- ``expected_rev`` (the write layer checks revs itself);
- a proposed edge (``props.rule`` = ``proposed:<verb>``) that a ruling gave a type, with
  the same two ends and the same evidence (kb-ingest §7.5), also when it was flipped;
- an op that was removed and only proposed something or repeated an edge: a State
  supersession proposal, ``propose_type``, ``add_edge``;
- a ``raise_flag`` that §7.5 added for a ruling;
- a ``link_document`` or ``append_lines`` that assemble now sends to the attach pass, or no
  longer sends there (its place among the atom's ops changes, its content does not).

``accept`` records the operator's decision to promote in spite of a problem. It holds
only for the problem as it is now: when the ops change again, it no longer applies.
Never use it in an unattended run.

Only an ingest batch needs a review (``review_required``): ``write_kind`` is ``ingest``
and it is not an attach batch (its lines were reviewed with the batch it belongs to).

Exit: 0 nothing holds the batch · 1 problems (listed) · 2 stop (no batch, no such key,
or any other error: nothing was checked).
"""
import argparse
import copy
import hashlib
import json
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402

LEDGER_FILE = "review-ledger.json"
SNAPSHOT_FILE = "review-snapshot.json"
REPORT_FILE = "review-report.json"
GATE_FILE = "gatekeeper.json"
REVIEWED_KIND = "ingest"
ATTACH_KIND = "attach"
REST = "(no atom)"                       # ops of an item that touch no atom
PROPOSED = "proposed:"
STATE_SUPERSEDE = "state-supersede:"
FLAG_KIND = "ontology-review"
ATTACH_ROW_KEYS = ("item", "library", "raw_path")
ROUTED_OPS = ("link_document", "append_lines")      # assemble may send these to the attach pass
ORDER_FREE = ("add_edge",) + ROUTED_OPS
# What an edge target must still be for a verdict on the edge to hold. Its rev is not
# here: a hub gets a new rev each time a note adds a line to it.
TARGET_FIELDS = ("title", "category", "subtype", "status", "lifecycle", "retired", "eid")


class Stop(Exception):
    """The review state cannot be read or used (exit 2)."""


def digest(value):
    blob = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def review_required(rec):
    """True for a batch whose atoms the gatekeeper must have read."""
    rec = rec or {}
    return rec.get("write_kind") == REVIEWED_KIND and rec.get("kind") != ATTACH_KIND


# ------------------------------------------------------------------ the ops of a batch

def _clean(op):
    """An op without what the review does not depend on."""
    return {k: v for k, v in op.items() if k != "expected_rev"}


def op_atom(op):
    """The atom an op acts on, else None (``record_ledger``, ``raise_flag`` …)."""
    keys = {"create_atom": ("ref",), "add_edge": ("from",)}.get(op.get("op"), ("uid", "id"))
    return next((op[k] for k in keys if isinstance(op.get(k), str)), None)


def item_ops(work):
    """``{item: {atom: [ops]}}`` of the ingested items, as assembled: the write batch's
    ops, then the ones that wait for the attach pass."""
    work = Path(work)
    ops = (kblib.read_json(work / "batch-ops.json") or {}).get("ops") or []
    out, ingested = {}, set()
    for row in kblib.read_json(work / "atom-map.json") or []:
        if row.get("status") != "ingested":
            continue
        ingested.add(row["item"])
        atoms = out.setdefault(row["item"], {})
        start, end = row.get("ops") or (0, 0)
        for op in ops[start:end]:
            atoms.setdefault(op_atom(op) or REST, []).append(_clean(op))
    for row in (kblib.read_json(work / "attach-ops.json") or {}).get("entries") or []:
        if row.get("item") in ingested:
            op = {k: v for k, v in _clean(row).items() if k not in ATTACH_ROW_KEYS}
            if op.get("op") != "link_document":
                op.pop("doc_id", None)       # the row's own, not the op's
            out[row["item"]].setdefault(op_atom(op) or REST, []).append(op)
    return out


def _flat(atoms):
    """Every op of an item as a sorted list of digests, ``reason`` left out: assemble
    fills it in from the file."""
    return sorted(digest({k: v for k, v in op.items() if k != "reason"})
                  for ops in atoms.values() for op in ops)


def stale_staging(work, items):
    """Items whose staging file no longer holds the ops that were assembled."""
    out = []
    for item, atoms in items.items():
        data = kblib.read_json(Path(work) / "staging" / f"{item}.ops.json")
        ops = data.get("ops") if isinstance(data, dict) else None
        if ops is None:
            continue                         # an --extra file: no agent reads it from staging
        rows = []
        for op in ops:
            op = _clean(op)
            if "edge_id" in op and "id" not in op:   # as assemble normalises it
                op["id"] = op.pop("edge_id")
            rows.append(op)
        if _flat({REST: rows}) != _flat(atoms):
            out.append(item)
    return sorted(out)


# ------------------------------------------------------------------------- the context

def _target_state(client, uid):
    try:
        atom = client.get_atom(uid)
    except Exception as e:                   # not found, or not visible: that is its state
        return digest({"error": type(e).__name__})
    fields = atom.get("fields") if isinstance(atom.get("fields"), dict) else {}
    return digest({k: atom.get(k, fields.get(k)) for k in TARGET_FIELDS})


def context(client, work):
    """What a verdict depends on outside the ops: ``{contracts, targets}``."""
    items = item_ops(work)
    libraries, targets, created = set(), set(), set()
    for row in kblib.read_json(Path(work) / "atom-map.json") or []:
        if row.get("status") == "ingested" and row.get("library"):
            libraries.add(row["library"])
    for atoms in items.values():
        for ops in atoms.values():
            for op in ops:
                if op.get("op") == "create_atom":
                    created.add(op.get("ref"))
                    targets.update(e.get("to") for e in op.get("edges") or []
                                   if isinstance(e, dict))
                elif op.get("op") == "add_edge":
                    targets.update((op.get("from"), op.get("to")))
    targets = {t for t in targets if isinstance(t, str)} - created
    contracts = {lib: digest([client.get_contract(lib), client.get_contract(lib, "rules")])
                 for lib in sorted(libraries)}
    return {"contracts": contracts,
            "targets": {t: _target_state(client, t) for t in sorted(targets)}}


def _edge_targets(ops):
    out = set()
    for op in ops:
        if op.get("op") == "add_edge":
            out.update((op.get("from"), op.get("to")))
        elif op.get("op") == "create_atom":
            out.update(e.get("to") for e in op.get("edges") or [] if isinstance(e, dict))
    return {t for t in out if isinstance(t, str)}


def near_duplicates(rec, atom):
    """``assemble``'s near-duplicate rows that name ``atom``."""
    return [row for row in (rec or {}).get("near_duplicates") or []
            if isinstance(row, dict) and atom in (row.get("refs") or [])]


def _near_refs(rec, atom):
    return sorted({str(r) for row in near_duplicates(rec, atom) for r in row["refs"]} - {atom})


# ----------------------------------------------------------------- snapshot and record

def snapshot(work, gate_rows):
    """Write what the gatekeeper is about to read. ``gate_rows`` are the rows of
    ``kb_wf_script.py gate``. Returns the snapshot, or None when the work dir holds no
    assembled batch."""
    work = Path(work)
    if not (work / "batch-ops.json").is_file():
        return None
    rec = kblib.read_json(work / "batch.json") or {}
    items = item_ops(work)
    wanted = {r["item"] for r in gate_rows}
    stale = stale_staging(work, {i: a for i, a in items.items() if i in wanted})
    if stale:
        raise Stop(f"staging changed since assemble for {', '.join(stale)}: discard, assemble, "
                   f"stage and validate again before the gate")
    ctx = (rec.get("validate") or {}).get("context") or {}
    atoms = {}
    for row in gate_rows:
        ops = items.get(row["item"], {}).get(row["refOrUid"], [])
        library = row.get("library")
        targets = {t: h for t, h in (ctx.get("targets") or {}).items() if t in _edge_targets(ops)}
        atoms.setdefault(row["item"], {})[row["refOrUid"]] = {
            "ops": ops, "warnings": row.get("validateWarnings") or [],
            "omissions": [o["id"] for o in row.get("omissions") or []],
            "near": _near_refs(rec, row["refOrUid"]),
            "library": library, "contract": (ctx.get("contracts") or {}).get(library),
            "targets": targets}
    rest = {i: items[i][REST] for i in wanted if items.get(i, {}).get(REST)}
    snap = {"at": kblib.now_iso(), "atoms": atoms, "rest": rest}
    kblib.write_json(work / SNAPSHOT_FILE, snap)
    return snap


def record(work, verdicts):
    """Join the saved verdicts to the snapshot, in the ledger. Returns how many atoms were
    recorded, or None when no snapshot exists."""
    work = Path(work)
    snap = kblib.read_json(work / SNAPSHOT_FILE)
    if not isinstance(snap, dict):
        return None
    led = load(work)
    done = 0
    for v in verdicts:
        item = Path(str(v.get("ops_path") or "")).name.replace(".ops.json", "")
        row = (snap["atoms"].get(item) or {}).get(v.get("ref_or_uid"))
        if row is None:
            continue
        findings = v.get("findings") or []
        ruled = {o.get("id") for o in v.get("omissions") or []
                 if o.get("ruling") in ("kept", "allowed", "must-fix")}
        led["atoms"].setdefault(item, {})[v["ref_or_uid"]] = dict(
            row, at=snap["at"], verdict=v.get("verdict"),
            blocks=[f.get("check") for f in findings if f.get("severity") == "block"]
            + ["omission" for o in v.get("omissions") or [] if o.get("ruling") == "must-fix"],
            unruled=[i for i in row.get("omissions") or [] if i not in ruled])
        led["rest"][item] = snap["rest"].get(item) or []
        done += 1
    kblib.write_json(work / LEDGER_FILE, led)
    return done


def load(work):
    led = kblib.read_json(Path(work) / LEDGER_FILE)
    led = led if isinstance(led, dict) else {}
    for key, empty in (("atoms", {}), ("rest", {}), ("accepted", [])):
        led.setdefault(key, copy.deepcopy(empty))
    return led


# --------------------------------------------------------------------------- comparing

def _proposed_edge(op):
    rule = (op.get("props") or {}).get("rule") if op.get("op") == "add_edge" else None
    return isinstance(rule, str) and rule.startswith(PROPOSED)


def _edge_core(op):
    """An edge without its type, rule and direction: what a ruling may not change."""
    props = {k: v for k, v in (op.get("props") or {}).items() if k != "rule"}
    rest = {k: v for k, v in op.items() if k not in ("type", "from", "to", "props")}
    return digest([sorted((str(op.get("from")), str(op.get("to")))), props, rest])


def _droppable(op):
    return op.get("op") in ("propose_type", "add_edge") or (
        op.get("op") == "update_atom" and str(op.get("reason") or "").startswith(STATE_SUPERSEDE))


def _addable(op):
    return op.get("op") == "raise_flag" and op.get("kind") == FLAG_KIND


def _same_op(a, b):
    """Equal ops. An op assemble routes to the attach pass carries no ``reason`` of its own."""
    if digest(a) == digest(b):
        return True
    if a.get("op") not in ROUTED_OPS or (a.get("reason") and b.get("reason")):
        return False
    return digest(dict(a, reason=None)) == digest(dict(b, reason=None))


def same_ops(reviewed, current, pool=()):
    """True when ``current`` is what was reviewed, apart from the changes the module
    docstring allows. ``pool``: the item's other reviewed ops (a flipped edge moves to the
    atom at its other end)."""
    left = list(reviewed)
    others = [op for op in pool if _proposed_edge(op)]
    kept = -1
    for op in current:
        if _addable(op):
            continue
        free = op.get("op") in ORDER_FREE
        hit = next((n for n, r in enumerate(left) if r is not None and _same_op(r, op)), None)
        if hit is None and op.get("op") == "add_edge":
            core = _edge_core(op)
            hit = next((n for n, r in enumerate(left) if r is not None and _proposed_edge(r)
                        and _edge_core(r) == core), None)
            if hit is None and any(_edge_core(r) == core for r in others):
                continue
        if hit is None or (hit < kept and not free):
            return False
        left[hit] = None
        if not free:
            kept = hit
    return all(r is None or _droppable(r) for r in left)


def problems(work, warnings=None):
    """Everything that holds the batch, ``[{key, kind, item, atom, detail}]``; accepted
    problems are left out. ``warnings`` is ``kb_wf_script.validate_warnings``' answer for
    the present validate report."""
    work = Path(work)
    rec = kblib.read_json(work / "batch.json") or {}
    led, items = load(work), item_ops(work)
    ctx = (rec.get("validate") or {}).get("context") or {}
    if warnings is None:
        import kb_wf_script
        warnings = kb_wf_script.validate_warnings(work, kblib.read_json(work / "atom-map.json") or [])
    out = []

    def add(kind, item, atom, detail, bind):
        out.append({"key": f"{kind}:{item}:{atom}", "kind": kind, "item": item, "atom": atom,
                    "detail": detail, "bind": digest([kind, item, atom, bind])})

    for item, atoms in items.items():
        seen = led["atoms"].get(item) or {}
        pool = [op for row in seen.values() for op in row["ops"]]
        if REST in atoms and any(op.get("op") != "record_ledger" for op in atoms[REST]):
            if item not in led["rest"]:
                if any(not _addable(op) for op in atoms[REST]):
                    add("not_reviewed", item, REST, "no saved gate read these ops", atoms[REST])
            elif not same_ops(led["rest"][item], atoms[REST]):
                add("changed", item, REST, "these ops changed since the review", atoms[REST])
        for atom, ops in atoms.items():
            if atom == REST:
                continue
            row = seen.get(atom)
            if row is None:
                if not same_ops([], ops, pool):
                    add("not_reviewed", item, atom, "no saved gate has a verdict on it", ops)
                continue
            if not same_ops(row["ops"], ops, pool):
                add("changed", item, atom, "its ops changed since the review", ops)
                continue
            if row.get("blocks"):
                add("block", item, atom, "open block finding: " + ", ".join(map(str, row["blocks"])),
                    [ops, row["blocks"]])
            if row.get("unruled"):
                add("unruled_omission", item, atom,
                    f"{len(row['unruled'])} omission(s) without a ruling: "
                    + ", ".join(row["unruled"][:8]), [ops, row["unruled"]])
            known = {digest(w) for w in row.get("warnings") or []}
            fresh = [w for w in warnings.get((item, atom)) or [] if digest(w) not in known]
            if fresh:
                add("new_warning", item, atom,
                    "; ".join(str(w.get("message")) for w in fresh[:3]), fresh)
            close = sorted(set(_near_refs(rec, atom)) - set(row.get("near") or []))
            if close:
                add("new_near_duplicate", item, atom,
                    "reads like an entry the review was not shown: " + ", ".join(close), close)
            now = (ctx.get("contracts") or {}).get(row.get("library"))
            if row.get("contract") and now and now != row["contract"]:
                add("contract_changed", item, atom,
                    f"the {row['library']} contract changed since the review", now)
            moved = sorted(t for t, h in (row.get("targets") or {}).items()
                           if (ctx.get("targets") or {}).get(t, h) != h)
            if moved:
                add("target_changed", item, atom, "changed since the review: " + ", ".join(moved),
                    [ctx["targets"][t] for t in moved])
    accepted = {a.get("bind") for a in led["accepted"]}
    return [p for p in out if p["bind"] not in accepted]


def report(work, rows):
    """The refusal's report file and its short form for a summary line."""
    path = Path(work) / REPORT_FILE
    kblib.write_json(path, {"at": kblib.now_iso(), "problems": rows})
    kinds = {}
    for r in rows:
        kinds[r["kind"]] = kinds.get(r["kind"], 0) + 1
    return {"review_problems": kinds, "review_report": str(path),
            "regate_items": sorted({r["item"] for r in rows})}


def accept(work, keys, reason):
    """Record the operator's decision on problems, as they are now."""
    rows = problems(work)
    known = {r["key"]: r for r in rows}
    missing = [k for k in keys or [] if k not in known]
    if missing:
        raise Stop(f"no such problem now: {', '.join(missing)}")
    chosen = rows if keys is None else [known[k] for k in keys]
    led = load(work)
    for r in chosen:
        led["accepted"].append({"key": r["key"], "bind": r["bind"], "reason": reason,
                                "detail": r["detail"], "at": kblib.now_iso()})
    kblib.write_json(Path(work) / LEDGER_FILE, led)
    return [r["key"] for r in chosen]


def move(work, target, items):
    """Take the review of ``items`` along to the sub-batch their staged files move to
    (``kb_route.py move --keep-ops``). Returns how many atoms' verdicts moved."""
    work, target, moved = Path(work), Path(target), 0
    if (work / LEDGER_FILE).is_file():
        led, new = load(work), load(target)
        for item in items:
            for part in ("atoms", "rest"):
                if item in led[part]:
                    new[part][item] = led[part].pop(item)
            moved += len(new["atoms"].get(item) or {})
        new["accepted"] = new["accepted"] + led["accepted"]
        kblib.write_json(target / LEDGER_FILE, new)
        kblib.write_json(work / LEDGER_FILE, led)
    gate = kblib.read_json(work / GATE_FILE)
    if isinstance(gate, dict):
        mine = {f"{i}.ops.json" for i in items}
        rows = [dict(v, ops_path=str(target / "staging" / Path(str(v.get("ops_path"))).name))
                for v in gate.get("verdicts") or []
                if Path(str(v.get("ops_path") or "")).name in mine]
        old = kblib.read_json(target / GATE_FILE)
        old = old if isinstance(old, dict) else {}
        kblib.write_json(target / GATE_FILE, {
            "verdicts": (old.get("verdicts") or []) + rows,
            "sampled": (old.get("sampled") or []) + [v.get("ref_or_uid") for v in rows],
            "skipped": [], "unreturned": []})
    return moved


@kblib.stops_on_any_error
def main(argv=None):
    ap = argparse.ArgumentParser(description="Check that an ingest batch was reviewed as it stands.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("check", "accept"):
        p = sub.add_parser(name)
        p.add_argument("--work", required=True)
        if name == "accept":
            which = p.add_mutually_exclusive_group(required=True)
            which.add_argument("--key", nargs="+", help="keys as `check` lists them")
            which.add_argument("--all", action="store_true")
            p.add_argument("--reason", required=True, help="the operator's own words")
    a = ap.parse_args(argv)
    kblib.pin_kb_from_work(a.work)
    out = {"subcommand": a.cmd, "work": a.work}
    try:
        rec = kblib.read_json(Path(a.work) / "batch.json")
        if rec is None:
            raise Stop(f"no batch.json in {a.work}")
        if a.cmd == "accept":
            if not a.reason.strip():
                raise Stop("accept needs the operator's words in --reason")
            out["accepted"] = accept(a.work, None if a.all else a.key, a.reason)
        rows = problems(a.work)
        out.update(report(a.work, rows), problems=[{k: r[k] for k in ("key", "detail")} for r in rows])
        code = kblib.EXIT_FAIL if rows else kblib.EXIT_OK
    except Stop as e:
        out["error"], code = str(e), kblib.EXIT_STOP
    out["exit"] = code
    kblib.emit_summary(out)
    return code


if __name__ == "__main__":
    sys.exit(main())
