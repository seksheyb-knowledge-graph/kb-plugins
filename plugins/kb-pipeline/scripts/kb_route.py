#!/usr/bin/env python3
"""
kb_route.py — kb-ingest's drop files and mid-run re-routes (learnings #20, #21).

    kb_route.py drops --work <work> [--force]
    kb_route.py move  --work <work> --run <run> --id i012[,i013] --to author|drop|next
                      [--why "<class-only reason>"] [--kb <kb>]

drops
    Writes ``<work>/staging/<id>.ops.json`` for every ``batch.json`` item routed
    ``drop``, ``noise`` or ``vanished`` that has none yet (``--force``: rewrite them):
    one ``record_ledger dropped`` op whose reason is **class-only**. The reason comes
    from the route (noise, vanished, injection), else the triage ``drop_reason`` when
    it passes ``class_only`` (no digits, amounts, emails, quotes or long prose), else
    ``not atom-worthy: <doc_kind>``. Triage text is never copied into the ledger
    when it fails the check.

move
    Re-routes items after Checkpoint 1 and keeps the run's files consistent:

    - ``batch.json``: the item's ``route`` and ``status``, and a ``history`` row;
    - the item's current staging file moves to ``<work>/superseded/`` (a drop file
      when moving to author, an authored ops file when moving to drop);
    - ``--to drop`` writes the class-only drop file (``--why`` overrides the reason;
      it must pass ``class_only``);
    - ``owners.json`` is recomputed from the new routes (``kb_identity_prepass``
      owners rule) and ``author-items.json`` rebuilt (``kb_wf_script`` author-items);
    - ``groups.json`` is never regenerated: a moved-out item leaves its group (an
      emptied group is removed), a moved-in item gets new groups appended
      (``kb_author_groups`` rules over the moved items alone, gids continuing), and
      every remaining member is refreshed from the new ``author-items.json``.

    Summary: ``new_groups`` (author them: ``kb_wf_script.py author --only <ids>``),
    ``reauthor`` (items already authored whose ``creates`` / ``pointsAt`` changed:
    re-author them with the new owner; an owner already chosen keeps the Entity while
    it stays authored, so this is rare), ``orphaned`` (new Entities no authored or
    deferred item mentions any more).

move --to next (learning #71b)
    Carries items (route ``author`` or ``deferred``) out of sub-batch ``<run>.<n>`` into
    the follow-up ``<run>.<n+1>``, the step the SKILL's rev-chain deferral describes:

    - the source ``batch.json`` row: ``route`` / ``status`` ``deferred``, ``carried_to``,
      a ``history`` row (``event: carry``); its staging file moves to ``superseded/``;
      ``owners.json``, ``author-items.json`` and ``groups.json`` as for ``move`` (a
      promoted source is left as it is, its row aside, and only ``deferred`` items carry);
    - the target is created (``batch.json`` per batch-record.md: ``kind: sub-batch``,
      ``run``, ``started_at``, ``stage: authoring``, ``reason``, ``history``) or appended
      to while its stage is ``packs`` … ``authoring`` / ``assemble-failed`` and it holds no
      ``write_batch_id``; later than that it refuses. Each item row keeps its triage
      decisions and ``planEdits``, with ``route: author``, ``status: pending``,
      ``carried_from``; its manifest row (``pack_path`` re-pointed), ``triaged.json`` row,
      identity rows (its library, names in its triage ``entities``) and ``packs/<id>.json``
      (plus ``alias-table.json``) are copied; the excerpts stay in the run dir;
    - the run's ``batch.json`` lists the target in ``sub_batches``;
    - a ``new`` Entity a source item still creates is not created again: its identity
      row becomes ``existing`` (``carried: {from, ref, server_uid, new_proposal}``) at the
      server uid from the source's ``promote.created`` when it promoted
      (``mapped_refs``), else at the ref, with a plan edit, and the target stages only
      after the source promotes (``pending_refs``, ``wait_for``). A ``new`` Entity only
      carried items mention stays ``new`` and a carried item owns it (``new_entities``).
    - the target's ``owners.json``, ``author-items.json`` and ``groups.json`` are rebuilt.

    ``--why`` is a free note on both rows here (not class-only). Summary: ``carried``,
    ``from``, ``into``, ``created``, ``target_stage``, ``superseded``, ``copied``,
    ``source_promoted``, ``wait_for``, ``mapped_refs``, ``pending_refs``,
    ``new_entities``, ``new_groups``, ``source: {reauthor, restage}`` (``restage``: the
    source was staged: discard and re-assemble it), ``registered_in_run``, ``orphaned``.

partition / overlap (parallel mode, every Phase 4 wave)
    ``partition`` cuts one library's items into lanes by raw folder (and, with ``--apply``,
    writes each lane's work dirs); ``overlap`` lists what sub-batches of different lanes both
    write. Both are documented in ``kb_lanes.py`` and SKILL.md, "Parallel mode". On top of
    kb_lanes' folder lanes, ``partition`` (proposal A5, kb-pipeline 2.2.0):

    - **shared decks into one lane**: items of one leaf container (kb_author_groups'
      ``container_key``: the deepest folder, ``grouping.fold_folders`` such as ``Demo/`` or
      ``1_Archive/`` folded into their parent) or one document family (``doc_family_key``
      versions: one folder, or an equal key of 3+ words across folders) that the folder cut
      put in different lanes move to the lane holding most of them (a tie: the earlier
      lane); each lane lists ``moved_in``. A family's versions are also pinned into one
      sub-batch at ``--apply``;
    - **hubs** (with ``--triaged``): an Entity named by items of at least
      ``grouping.hub_min_families`` lanes (``--hub-min`` overrides; default 3) is a hub. An
      item whose primary (first) triage entity is a hub is hub-changing (it is about the hub;
      items that only mention it cite it, and the attach pass takes their links). The
      Entity key is the identity row's eid / proposed uid (``--identities``), else the name;
    - **promote order**: ``promote_order`` in lanes.json lists every lane, the lanes holding
      hub-changing items first (most such items first, then lane id), then the others in
      lane order. The one promoter promotes in that order, so a hub is written once before
      the lanes that cite it read it. Each lane has ``hub_items`` and ``hub``.
    Deterministic: the same inputs give the same lanes, moves and order.

Exit 0 done · 1 orphaned new Entities (settle them as Checkpoint 1 says) ·
2 a file or item is missing, ``--why`` is not class-only (drop), or a carry is refused
(route, promoted with it, target past authoring or already holding 40 items to author; items routed drop, noise or vanished, path-excluded drops included, are not counted) · 3 nothing to do
(``--to next``: every item is in the target already).
"""
import argparse
import json
import re
import shutil
import sys
import types
from datetime import datetime, timezone
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402
import kb_author_groups  # noqa: E402
import kb_identity_prepass  # noqa: E402
import kb_wf_script  # noqa: E402
import kb_lanes  # noqa: E402
import kb_review  # noqa: E402
import kb_tuning  # noqa: E402

DROP_ROUTES = ("drop", "noise", "vanished")
_BAD = re.compile(r"\d|@|[$€£₹]|\"|“|”|«|»|https?://|\brs\.?\b|\binr\b|\busd\b", re.I)


class Bad(Exception):
    pass


def authorable_count(rows):
    """Items that take author capacity: every row but the ones routed drop, noise or vanished
    (a path-excluded note is dropped in step 6.1 and costs no author, so it never counts toward
    the sub-batch cap; 3a needed a driver command to shift them out of the way)."""
    return sum(1 for r in rows if isinstance(r, dict) and r.get("route") not in DROP_ROUTES)


def class_only(text, max_len=120):
    """A reason safe for a LEDGER row: short, no figures, amounts, emails, links or quotes."""
    t = (text or "").strip()
    return bool(t) and len(t) <= max_len and not _BAD.search(t)


def drop_reason(row, tri):
    tr = (tri or {}).get("triage") or {}
    route = row.get("route")
    if route == "noise":
        return f"noise: formatting drift of {row.get('prev_doc_id') or 'the previous document'}"
    if route == "vanished":
        return "vanished: no atom work"
    if tr.get("injection_suspected"):
        return "injection suspected"
    r = tr.get("drop_reason")
    if class_only(r):
        return r.strip()
    kind = tr.get("doc_kind") or "note"
    kind = kind if class_only(kind, 60) else "note"
    excl = [c for c in tr.get("excluded_classes") or [] if class_only(c, 60)]
    return f"not atom-worthy: {kind}" + (f"; holds {', '.join(excl)} only" if excl else "")


def drop_file(row, reason, batch):
    return {"raw_path": row["raw_path"], "doc_id": row["doc_id"], "library": row["library"],
            "reason": f"ingest {batch}", "status": "dropped",
            "ops": [{"op": "record_ledger", "doc_id": row["doc_id"], "library": row["library"],
                     "status": "dropped", "reason": reason}],
            "drops": [{"reason": reason}], "unbanked": [], "injection_reports": [],
            "open_questions_logged": False}


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _staging(work, i):
    return Path(work) / "staging" / f"{i}.ops.json"


def _supersede(work, i):
    p = _staging(work, i)
    if not p.is_file():
        return None
    d = Path(work) / "superseded"
    d.mkdir(exist_ok=True)
    dst = d / p.name
    n = 1
    while dst.exists():
        dst, n = d / f"{i}.{n}.ops.json", n + 1
    shutil.move(str(p), str(dst))
    return str(dst)


def cmd_drops(a):
    work = Path(a.work)
    rec = kb_wf_script._load(work / "batch.json")
    tri = kb_wf_script._triaged(work)
    written = []
    for row in rec.get("items") or []:
        if row.get("route") not in DROP_ROUTES:
            continue
        p = _staging(work, row["id"])
        if p.is_file() and not a.force:
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        kblib.write_json(p, drop_file(row, drop_reason(row, tri.get(row["id"])), work.name))
        row["ops_file"], row["status"] = f"staging/{p.name}", "dropped"
        written.append(row["id"])
    if not written:
        kblib.emit_summary({"written": 0})
        return kblib.EXIT_VACUOUS
    kblib.write_json(work / "batch.json", rec)
    kblib.emit_summary({"written": len(written), "ids": written})
    return kblib.EXIT_OK


def _owners(work):
    out = Path(work) / "owners.json"
    old = kb_wf_script._load(out) if out.is_file() else {}
    ns = types.SimpleNamespace(identities=str(Path(work) / "identities.json"),
                               triaged=str(Path(work) / "triaged.json"),
                               manifest=str(Path(work) / "manifest.json"),
                               author_items=str(Path(work) / "batch.json"), out=str(out),
                               keep=str(out) if out.is_file() else None)
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()):
        kb_identity_prepass.cmd_owners(ns)
    return old, kb_wf_script._load(out)


def _rebuild(work, a, run=None):
    """owners.json recomputed from the routes, author-items.json rebuilt from it."""
    old, new = _owners(work)
    items = kb_wf_script.author_items(
        types.SimpleNamespace(work=str(work), run=str(run or a.run)),
        kb_wf_script._kb(types.SimpleNamespace(kb=a.kb, work=str(work))))
    kblib.write_json(Path(work) / "author-items.json", items)
    return old, new, {it["id"]: it for it in items}


def _groups_of(work, ids):
    """The author groups of ``work`` cut down to ``ids``: same gid, same member order."""
    out = []
    for g in _load_or(Path(work) / "groups.json", {}).get("groups") or []:
        mem = [m for m in g.get("members") or [] if m["id"] in set(ids)]
        if mem:
            out.append(dict(g, items=[m["id"] for m in mem], members=mem))
    return out


def _patch_groups(work, by_id, gone=(), added=(), carried=()):
    """groups.json is never regenerated: ``gone`` items leave their groups (an emptied
    group is removed), ``added`` items get new groups appended (kb_author_groups rules
    over them alone, gids continuing), every remaining member is refreshed. ``carried``:
    group rows of another sub-batch to take over as they are (a size split: the files were
    written in that member order, and their rev chains hold only inside those groups)."""
    gp = Path(work) / "groups.json"
    fresh = not gp.is_file()
    groups = {"groups": [], "deferred": [], "stats": {}} if fresh else kb_wf_script._load(gp)
    gone = set(gone)
    kept = []
    for g in (groups.get("groups") or []) + list(carried):
        mem = [by_id.get(m["id"], m) for m in g.get("members") or [] if m["id"] not in gone]
        if mem:
            kept.append(dict(g, items=[m["id"] for m in mem], members=mem))
    groups["deferred"] = [d for d in groups.get("deferred") or [] if d.get("id") not in gone]
    new_groups = []
    have = {i for g in kept for i in g["items"]}
    added = [i for i in added if i not in have]
    if added:
        nums = [int(m.group(1)) for g in kept for m in [re.match(r"g(\d+)$", g["gid"])] if m]
        nxt = max(nums, default=0) + 1
        res = kb_author_groups.group_items([by_id[i] for i in added if i in by_id])
        for g in res["groups"]:
            g["gid"], nxt = f"g{nxt}", nxt + 1
            new_groups.append(g)
        kept += new_groups
        groups["deferred"].extend(res["deferred"])
        if fresh:
            groups["stats"] = dict(res["stats"])
    groups["groups"] = kept
    groups.setdefault("stats", {})["groups"] = len(kept)
    kblib.write_json(gp, groups)
    return new_groups


def _reauthor(work, rows, moving, old, new):
    oi, ni = (old.get("items") or {}), (new.get("items") or {})
    return sorted(
        (i for i, r in rows.items()
         if r.get("route") == "author" and i not in moving and _staging(work, i).is_file()
         and (oi.get(i) or {}) != (ni.get(i) or {})),
        key=kb_wf_script._id_key)


def cmd_move(a):
    work = Path(a.work)
    ids = kblib.split_ids(a.id)
    rec = kb_wf_script._load(work / "batch.json")
    rows = {r["id"]: r for r in rec.get("items") or []}
    missing = [i for i in ids if i not in rows]
    if missing:
        raise Bad(f"not in batch.json: {', '.join(missing)}")
    if a.to == "next":
        return cmd_carry(a)
    if a.keep_ops:
        raise Bad("--keep-ops goes with --to next only")
    if a.why and not class_only(a.why):
        raise Bad("--why must be class-only: no figures, amounts, emails, links or quotes")
    moving = [i for i in ids if (rows[i].get("route") == "author") != (a.to == "author")]
    if not moving:
        kblib.emit_summary({"moved": 0})
        return kblib.EXIT_VACUOUS
    tri = kb_wf_script._triaged(work)
    superseded = {}
    for i in moving:
        row = rows[i]
        superseded[i] = _supersede(work, i)
        prev = row.get("route")
        row["route"] = a.to
        if a.to == "author":
            row["status"], row["ops_file"] = "pending", f"staging/{i}.ops.json"
            row.pop("note", None)
        else:
            reason = a.why.strip() if a.why else drop_reason(row, tri.get(i))
            kblib.write_json(_staging(work, i), drop_file(row, reason, work.name))
            row["status"], row["ops_file"] = "dropped", f"staging/{i}.ops.json"
        rec.setdefault("history", []).append(
            {"at": _now(), "event": "reroute", "item": i, "from": prev, "to": a.to,
             "superseded": superseded[i]})
    kblib.write_json(work / "batch.json", rec)

    old, new, by_id = _rebuild(work, a)
    new_groups = _patch_groups(work, by_id, gone=set(moving) if a.to == "drop" else set(),
                               added=moving if a.to == "author" else [])

    summary = {"moved": moving, "to": a.to,
               "new_groups": [{"gid": g["gid"], "items": g["items"]} for g in new_groups],
               "reauthor": _reauthor(work, rows, moving, old, new),
               "orphaned": new.get("orphaned") or []}
    kblib.emit_summary(summary)
    return kblib.EXIT_FAIL if summary["orphaned"] else kblib.EXIT_OK


# ------------------------------------------------------------------ carry (--to next)

CARRY_ROUTES = ("author", "deferred")
EARLY_STAGES = (None, "packs", "triage", "checkpoint-1", "authoring", "assemble-failed")
DONE_STAGES = ("promoted", "closed")
MAX_SUB_ITEMS = 40


def _manifest_rows(man):
    """(list key or None, row) for every item row of a sub-batch manifest."""
    if isinstance(man, list):
        return [(None, r) for r in man]
    if isinstance(man, dict) and isinstance(man.get("items"), list):
        return [("items", r) for r in man["items"]]
    return [(k, r) for k in ("new", "changed") for r in (man or {}).get(k) or []]


def _load_or(path, default):
    return kb_wf_script._load(path) if Path(path).is_file() else default


def _promoted(rec):
    return rec.get("stage") in DONE_STAGES or (rec.get("promote") or {}).get("status") == "promoted"


def _carry_identities(rows, lib, ents, src, src_creates, created, promoted):
    """The carried item's identity rows (its library, names in its triage entities).
    A ``new`` Entity the source sub-batch creates is not created again: the row
    becomes ``existing`` at the server uid (source promoted: ``promote.created``) or
    at the ref, with a plan edit. Returns (rows, plan edits, mapped, pending)."""
    out, notes, mapped, pending = [], [], [], []
    for r in rows:
        if r.get("library") != lib or r.get("name") not in ents:
            continue
        c = json.loads(json.dumps(r))
        ref = (r.get("new_proposal") or {}).get("proposed_uid")
        made = r.get("resolution") == "new" and ref and (
            ref in created if promoted else (lib, ref) in src_creates)
        if made:
            server = created.get(ref) if promoted else None
            c["resolution"], c["uid"] = "existing", server or ref
            c.setdefault("eid", None)
            c["carried"] = {"from": src, "ref": ref, "server_uid": server,
                            "new_proposal": c.pop("new_proposal", None)}
            if server:
                mapped.append({"name": r["name"], "ref": ref, "uid": server})
                notes.append(f"{r['name']} was created by {src} as {server}: point at that "
                             f"uid; never create it again.")
            else:
                pending.append({"name": r["name"], "ref": ref})
                notes.append(f"{r['name']} is created by {src} as ref {ref}, not promoted "
                             f"when this item was carried: point at {ref}, never create it; "
                             f"before staging, map it to the server uid in {src}'s "
                             f"batch.json promote.created.")
        out.append(c)
    return out, notes, mapped, pending


def cmd_carry(a):
    """``move --to next``: carry items to the follow-up sub-batch ``<run>.<n+1>``."""
    work = Path(a.work)
    kb = kb_wf_script._kb(a)
    ids = kblib.split_ids(a.id)
    rec = kb_wf_script._load(work / "batch.json")
    run_name = rec.get("run") or Path(a.run).name
    m = re.match(re.escape(run_name) + r"\.(\d+)(?:-p\d+)?$", work.name)
    if not m:
        raise Bad(f"{work.name} is not a sub-batch <run>.<n> of {run_name}")
    keep = bool(a.keep_ops)
    if keep:        # a size split: a part of its own, so nothing in it is authored again
        base = work.name.split("-p")[0] if re.search(r"-p\d+$", work.name) else work.name
        k = 2
        while (work.parent / f"{base}-p{k}" / "batch.json").exists():
            k += 1
        target = work.parent / f"{base}-p{k}"
    else:
        target = work.parent / f"{run_name}.{int(m.group(1)) + 1}"
    rows = {r["id"]: r for r in rec.get("items") or []}
    missing = [i for i in ids if i not in rows]
    if missing:
        raise Bad(f"not in batch.json: {', '.join(missing)}")
    promoted = _promoted(rec)
    for i in ids:
        route = rows[i].get("route")
        if route not in CARRY_ROUTES:
            raise Bad(f"{i}: route {route}: only author or deferred items carry")
        if promoted and route != "deferred":
            raise Bad(f"{i}: {work.name} promoted with it (route {route}); nothing to carry")
    if not promoted and rec.get("stage") in ("staging", "promoting", "promote-unknown"):
        raise Bad(f"{work.name} is at {rec.get('stage')}: settle it first")

    tb = target / "batch.json"
    trec = _load_or(tb, None)
    if trec is not None:
        if trec.get("stage") not in EARLY_STAGES or trec.get("write_batch_id"):
            raise Bad(f"{target.name} is past authoring (stage {trec.get('stage')}"
                      + (f", staged as {trec['write_batch_id']}" if trec.get("write_batch_id")
                         else "") + "): carry into a later sub-batch by hand")
    t_ids = {r.get("id") for r in (trec or {}).get("items") or []}
    moving = [i for i in ids if i not in t_ids]
    if not moving:
        kblib.emit_summary({"carried": 0, "into": target.name})
        return kblib.EXIT_VACUOUS
    held = authorable_count((trec or {}).get("items") or [])
    if held + len(moving) > MAX_SUB_ITEMS:
        raise Bad(f"{target.name} would hold {held + len(moving)} items to author "
                  f"(at most {MAX_SUB_ITEMS}; items routed {', '.join(DROP_ROUTES)} do not count)")

    man = kb_wf_script._load(work / "manifest.json", "sub-batch manifest")
    man_rows = {r.get("id"): (k, r) for k, r in _manifest_rows(man)}
    tri = kb_wf_script._triaged(work)
    ident = (kb_wf_script._load(work / "identities.json").get("identities") or [])
    for i in moving:
        if i not in man_rows or i not in tri:
            raise Bad(f"{i}: not in {work.name}'s manifest.json or triaged.json")
        mr = man_rows[i][1]
        kb_wf_script.excerpt_for(a.run, mr["library"], mr.get("family"))   # Missing -> 2

    # 1. the source: route deferred, ops superseded, owners / author-items / groups
    src_rows = {i: json.loads(json.dumps(rows[i])) for i in moving}   # as they were
    superseded = {}
    for i in moving:
        row = rows[i]
        if keep:                    # the authored file moves with its item
            src_ops = _staging(work, i)
            if src_ops.is_file():
                dst = _staging(target, i)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src_ops), str(dst))
            report = work / "validate" / f"{i}.json"
            if report.is_file():
                (target / "validate").mkdir(parents=True, exist_ok=True)
                shutil.copyfile(report, target / "validate" / report.name)
            superseded[i] = None
        else:
            superseded[i] = None if promoted else _supersede(work, i)
        prev = row.get("route")
        row["route"], row["status"] = "deferred", "deferred"
        row["carried_to"] = target.name
        row["note"] = f"carried to {target.name}" + (f": {a.why.strip()}" if a.why else "")
        rec.setdefault("history", []).append(
            {"at": _now(), "by": "kb_route.py", "stage": rec.get("stage"),
             "event": "carry", "item": i, "from": prev, "to": "next", "into": target.name,
             "superseded": superseded[i], "note": f"{i} carried to {target.name}"})
    kblib.write_json(work / "batch.json", rec)
    reviewed = kb_review.move(work, target, moving) if keep else 0
    src_groups = _groups_of(work, moving) if keep else []
    if promoted:
        src_old = src_new = _load_or(work / "owners.json", {})
    else:
        src_old, src_new, by_id = _rebuild(work, a)
        _patch_groups(work, by_id, gone=moving)
    src_creates = {(o.get("library"), o.get("proposed_uid")) for o in src_new.get("owners") or []
                   if o.get("owner") not in moving}
    created = ((rec.get("promote") or {}).get("created") or {}) if promoted else {}

    # 2. the target: manifest, packs, triaged, identities, batch.json
    target.mkdir(parents=True, exist_ok=True)
    tman = _load_or(target / "manifest.json", None)
    if tman is None:
        tman = {"kb": man.get("kb") if isinstance(man, dict) else str(kb),
                "generated_at": _now(), "carried_from": work.name,
                "new": [], "changed": [], "vanished": [], "outside": [], "errors": []}
    ttri = _load_or(target / "triaged.json", {"triaged": [], "lost": []})
    if isinstance(ttri, list):
        ttri = {"triaged": ttri, "lost": []}
    tid = _load_or(target / "identities.json", {"identities": [], "unresolved": [],
                                                 "counts": {}, "new_for_checkpoint": []})
    created_target = trec is None
    if trec is None:
        trec = {"batch": target.name, "kind": "sub-batch", "run": run_name,
                "started_at": _now(), "stage": "authoring", "reason": f"ingest {target.name}",
                "write_batch_id": None, "items": [],
                "workflow_run_ids": {"triage": None, "identity": [], "author": [],
                                     "gate": None},
                "history": []}
    if keep and rec.get("link_only_to_attach"):
        trec["link_only_to_attach"] = True
    packs = target / "packs"
    mapped, pending, copied = [], [], []
    for i in moving:
        key, mr = man_rows[i]
        mr = json.loads(json.dumps(mr))
        mr["carried_from"] = work.name
        src_pack = kb_wf_script._abs(kb, mr.get("pack_path"))
        new_pack_abs = None
        if src_pack and Path(src_pack).is_file():
            packs.mkdir(exist_ok=True)
            dst = packs / f"{i}.json"
            shutil.copyfile(src_pack, dst)
            copied.append(f"packs/{i}.json")
            try:
                mr["pack_path"] = str(dst.relative_to(kb))
            except ValueError:
                mr["pack_path"] = str(dst)
            new_pack_abs = str(dst)
        alias = work / "packs" / "alias-table.json"
        if alias.is_file() and not (packs / "alias-table.json").is_file():
            packs.mkdir(exist_ok=True)
            shutil.copyfile(alias, packs / "alias-table.json")
            copied.append("packs/alias-table.json")
        if isinstance(tman, list):
            tman = [r for r in tman if r.get("id") != i] + [mr]
        else:
            lk = key if key in ("items", "new", "changed") else (
                "changed" if mr.get("prev_doc_id") else "new")
            if "items" in tman and lk != "items":
                lk = "items"
            tman[lk] = [r for r in tman.get(lk) or [] if r.get("id") != i] + [mr]

        t = json.loads(json.dumps(tri[i]))
        if new_pack_abs:
            t.setdefault("item", {})["packPath"] = new_pack_abs
        ttri["triaged"] = [r for r in ttri.get("triaged") or []
                           if (r.get("item") or {}).get("id") != i] + [t]

        ents = (t.get("triage") or {}).get("entities") or []
        rows_i, notes, mp, pd = _carry_identities(ident, mr["library"], ents, work.name,
                                                  src_creates, created, promoted)
        have = {(r.get("library"), r.get("name")) for r in tid.get("identities") or []}
        tid.setdefault("identities", []).extend(
            r for r in rows_i if (r.get("library"), r.get("name")) not in have)
        mapped += [dict(x, item=i) for x in mp]
        pending += [dict(x, item=i) for x in pd]

        row = src_rows[i]
        row.update({"route": "author", "status": "pending", "ops_file": f"staging/{i}.ops.json",
                    "attempts": 0, "carried_from": work.name,
                    "note": f"carried from {work.name}"
                            + (f": {a.why.strip()}" if a.why else "")})
        row.pop("carried_to", None)
        row["planEdits"] = list(row.get("planEdits") or []) + [
            n for n in notes if n not in (row.get("planEdits") or [])]
        trec["items"] = [r for r in trec.get("items") or [] if r.get("id") != i] + [row]
    if not promoted:   # an earlier carry's ref the source no longer creates is new again
        for r in tid.get("identities") or []:
            c = r.get("carried") or {}
            if c.get("from") == work.name and not c.get("server_uid") \
                    and (r.get("library"), c.get("ref")) not in src_creates:
                r["resolution"], r["new_proposal"] = "new", c.get("new_proposal")
                r.pop("uid", None)
                r.pop("carried", None)
                pending = [x for x in pending if x["ref"] != c.get("ref")]
                for row in trec["items"]:
                    row["planEdits"] = [e for e in row.get("planEdits") or []
                                        if f"as ref {c.get('ref')}," not in e]
    trec["items"].sort(key=lambda r: kb_wf_script._id_key(r.get("id")))
    tally = {}
    for r in tid.get("identities") or []:
        tally[r.get("resolution")] = tally.get(r.get("resolution"), 0) + 1
    tid["counts"] = dict({k: 0 for k in (tid.get("counts") or {})}, **tally)
    trec.setdefault("history", []).append(
        {"at": _now(), "by": "kb_route.py", "stage": trec.get("stage"),
         "note": f"carried {', '.join(moving)} from {work.name} with their triage, "
                 f"identities and plan edits"
                 + ("; ops files kept (size split)" if keep else
                    "" if promoted else f"; stage only after {work.name} promotes")})
    kblib.write_json(target / "manifest.json", tman)
    kblib.write_json(target / "triaged.json", ttri)
    kblib.write_json(target / "identities.json", tid)
    kblib.write_json(tb, trec)

    rb = Path(a.run) / "batch.json"
    run_rec = _load_or(rb, None)
    if run_rec is not None:
        subs = run_rec.setdefault("sub_batches", [])
        if target.name not in subs:
            subs.append(target.name)
            run_rec.setdefault("history", []).append(
                {"at": _now(), "by": "kb_route.py", "stage": run_rec.get("stage"),
                 "note": f"follow-up sub-batch {target.name} for {', '.join(moving)} "
                         f"carried from {work.name}"})
        kblib.write_json(rb, run_rec)

    # 3. the target's owners, author-items and groups
    _, t_new, t_by_id = _rebuild(target, a)
    new_groups = _patch_groups(target, t_by_id, added=moving, carried=src_groups)

    orphaned = (src_new.get("orphaned") or []) + (t_new.get("orphaned") or [])
    summary = {"carried": moving, "from": work.name, "into": target.name,
               "created": created_target, "target_stage": trec.get("stage"),
               "superseded": {i: v for i, v in superseded.items() if v},
               "copied": sorted(set(copied)),
               "source_promoted": promoted,
               "wait_for": None if promoted or keep else work.name,
               "mapped_refs": mapped, "pending_refs": pending,
               "new_entities": [{"proposed_uid": o.get("proposed_uid"), "owner": o.get("owner")}
                                for o in t_new.get("owners") or []],
               "new_groups": [] if keep else
                             [{"gid": g["gid"], "items": g["items"]} for g in new_groups],
               "kept_ops": keep, "kept_verdicts": reviewed,
               "source": {"reauthor": [] if promoted or keep else
                          _reauthor(work, rows, moving, src_old, src_new),
                          "restage": bool(rec.get("write_batch_id")) and not promoted},
               "registered_in_run": run_rec is not None,
               "orphaned": orphaned}
    kblib.emit_summary(summary)
    return kblib.EXIT_FAIL if orphaned else kblib.EXIT_OK


# ------------------------------------------------------------------ partition (A5)

def _kin_sets(rows, fold_folders):
    """``[(kind, [row ids])]``: items of one leaf container, and versions of one document
    (kb_author_groups' family rule), as union-find sets of two or more items."""
    uf = kb_lanes._UF()
    by_container, fams = {}, []
    for r in rows:
        uf.find(r["id"])
        c = kb_author_groups.container_key(r, None, fold_folders)
        if c:
            by_container.setdefault(c, []).append(r["id"])
        f = kb_author_groups._family(r)
        if f:
            fams.append((r["id"], f))
    for ids in by_container.values():
        for a_, b_ in zip(ids, ids[1:]):
            uf.union(a_, b_)
    fam_uf = kb_lanes._UF()
    by_key = {}
    for i, f in fams:
        by_key.setdefault(f["key"], []).append((i, f))
    for members in by_key.values():
        for x, (i, fi) in enumerate(members):
            for j, fj in members[x + 1:]:
                if kb_author_groups.family_related(fi, fj):
                    uf.union(i, j)
                    fam_uf.union(i, j)
    def _sets(u, ids):
        out = {}
        for i in ids:
            out.setdefault(u.find(i), []).append(i)
        return [sorted(v, key=kb_wf_script._id_key) for v in out.values() if len(v) > 1]
    every = [r["id"] for r in rows]
    return _sets(uf, every), _sets(fam_uf, [i for i, _ in fams])


def colocate_shared(lanes, fold_folders):
    """Move the members of a container or document family that sit in several lanes into
    the lane holding most of them (tie: the earlier lane). Returns the moves."""
    rows = [r for ln in lanes for r in ln["rows"]]
    lane_of = {r["id"]: n for n, ln in enumerate(lanes) for r in ln["rows"]}
    kin, _ = _kin_sets(rows, fold_folders)
    moves = []
    for ids in sorted(kin, key=lambda v: kb_wf_script._id_key(v[0])):
        held = {}
        for i in ids:
            held[lane_of[i]] = held.get(lane_of[i], 0) + 1
        if len(held) < 2:
            continue
        dest = min(held, key=lambda n: (-held[n], n))
        for i in ids:
            if lane_of[i] != dest:
                moves.append({"id": i, "from": lanes[lane_of[i]]["lane"],
                              "to": lanes[dest]["lane"]})
                lane_of[i] = dest
    if moves:
        by_id = {r["id"]: r for r in rows}
        for ln in lanes:
            ln["rows"] = []
        for i, n in lane_of.items():
            lanes[n]["rows"].append(by_id[i])
        for ln in lanes:
            ln["rows"].sort(key=lambda r: (str(r.get("mtime") or ""), kb_wf_script._id_key(r["id"])))
            ln["ids"], ln["n"] = [r["id"] for r in ln["rows"]], len(ln["rows"])
            ln["moved_in"] = [m for m in moves if m["to"] == ln["lane"]]
    return moves


def _norm_key(s):
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(s).lower()).split())


def hubs_and_order(lanes, triaged, identities, library, hub_min):
    """``(hubs, promote_order)``: see the module doc (A5). Sets each lane's ``hub_items``
    and ``hub``."""
    ident = {}
    for r in kb_lanes.P_rows(identities or {}):
        if r.get("library") in (None, library) and isinstance(r.get("name"), str):
            ident.setdefault(r["name"], r)

    def key(name):
        r = ident.get(name)
        if r and r.get("resolution") == "existing" and r.get("eid"):
            return r["eid"]
        prop = ((r or {}).get("new_proposal") or {}).get("proposed_uid")
        if r and r.get("resolution") == "new" and prop:
            return prop
        return "name:" + _norm_key(name)

    lane_of = {i: ln["lane"] for ln in lanes for i in ln["ids"]}
    names, lanes_of, changing = {}, {}, {}
    rows = (triaged.get("triaged") if isinstance(triaged, dict) else triaged) or []
    for t in rows:
        i = (t.get("item") or {}).get("id")
        if i not in lane_of:
            continue
        ents = kb_identity_prepass.entity_names((t.get("triage") or {}).get("entities"))
        for pos, n in enumerate(ents):
            k = key(n)
            names.setdefault(k, n)
            lanes_of.setdefault(k, set()).add(lane_of[i])
            if pos == 0:
                changing.setdefault(k, set()).add(i)
    hubs = []
    for k in sorted(lanes_of):
        if len(lanes_of[k]) >= hub_min:
            hubs.append({"key": k, "name": names[k], "lanes": sorted(lanes_of[k]),
                         "changing_items": sorted(changing.get(k) or [],
                                                  key=kb_wf_script._id_key)})
    hub_items = {i for h in hubs for i in h["changing_items"]}
    for ln in lanes:
        ln["hub_items"] = [i for i in ln["ids"] if i in hub_items]
        ln["hub"] = bool(ln["hub_items"])
    first = sorted((ln for ln in lanes if ln["hub"]), key=lambda ln: (-len(ln["hub_items"]),
                                                                       ln["lane"]))
    rest = [ln for ln in lanes if not ln["hub"]]
    return hubs, [ln["lane"] for ln in first + rest]


def cmd_partition(a):
    """kb_lanes' partition with the A5 steps (module doc): shared decks into one lane, hubs,
    ``promote_order``."""
    L = kb_lanes
    man = L._load(a.manifest, "manifest.json")
    rows = L._manifest_rows(man)
    ident = L._load(a.identities, "identities.json") if a.identities else None
    tri = L._load(a.triaged, "triaged.json") if a.triaged else None
    pin_sets = L.pins(ident, rows, a.library) if ident else []
    lanes, merged = L.plan_lanes(rows, a.library, a.depth, a.max_items, a.min_items, pin_sets)
    if not lanes:
        kblib.emit_summary({"lanes": 0, "error": "no item of this library in the manifest"})
        return kblib.EXIT_VACUOUS
    gcfg = kb_tuning.grouping()
    folds = gcfg.get("fold_folders") or ()
    moves = colocate_shared(lanes, folds)
    lanes = [ln for ln in lanes if ln["rows"]]
    _, fam_sets = _kin_sets([r for ln in lanes for r in ln["rows"]], folds)
    pin_sets = list(pin_sets) + [(f"document family of {ids[0]}", ids) for ids in fam_sets]
    hub_min = int(a.hub_min if getattr(a, "hub_min", None) else gcfg.get("hub_min_families") or 3)
    hubs, order = hubs_and_order(lanes, tri, ident, a.library, hub_min) if tri else \
        ([], [ln["lane"] for ln in lanes])
    over = []
    for ln in lanes:
        _, o = L.chunk_sub_batches(ln, a.sub_size, pin_sets)
        over += o
    shared = []
    if tri:
        lane_of = {i: ln["lane"] for ln in lanes for i in ln["ids"]}
        seen = {}
        for r in (tri.get("triaged") if isinstance(tri, dict) else tri) or []:
            i = (r.get("item") or {}).get("id")
            for n in kb_identity_prepass.entity_names((r.get("triage") or {}).get("entities")):
                seen.setdefault(n, set()).add(lane_of.get(i))
        shared = sorted(({"name": n, "lanes": sorted(x for x in ls if x)}
                         for n, ls in seen.items() if len({x for x in ls if x}) > 1),
                        key=lambda d: (-len(d["lanes"]), d["name"]))
    out = {"library": a.library, "depth": a.depth, "max_items": a.max_items,
           "min_items": a.min_items, "sub_size": a.sub_size, "hub_min_families": hub_min,
           "lanes": [{k: v for k, v in ln.items() if k != "rows"} for ln in lanes],
           "promote_order": order, "hubs": hubs, "moved": moves,
           "merged_for": merged, "pinned_oversize": over,
           "shared_entities": shared[:200],
           "stats": {"lanes": len(lanes), "items": sum(ln["n"] for ln in lanes),
                     "largest": max(ln["n"] for ln in lanes), "merged_lanes": sum(
                         1 for ln in lanes if ln["merged"]),
                     "shared_entities": len(shared), "pinned_oversize": len(over),
                     "hubs": len(hubs), "hub_lanes": sum(1 for ln in lanes if ln.get("hub")),
                     "moved_items": len(moves)}}
    applied = None
    if a.apply:
        applied = L.materialize(a, man, lanes, pin_sets)
        rank = {lane: n for n, lane in enumerate(order, 1)}
        run = Path(a.run)
        for m in applied.get("lanes") or []:
            lb = run.parent / m["run"] / "batch.json"
            if lb.is_file():
                rec = kb_wf_script._load(lb)
                rec["promote_rank"] = rank.get(m["lane"])
                kblib.write_json(lb, rec)
        out["applied"] = applied
    kblib.write_json(a.out, out)
    kblib.emit_summary(dict(out["stats"], out=str(a.out), promote_order=order,
                            sub_batches=(applied or {}).get("sub_batches")))
    return kblib.EXIT_FAIL if over else kblib.EXIT_OK


def _parser():
    ap = argparse.ArgumentParser(description="kb-ingest drop files and mid-run re-routes.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("drops")
    d.add_argument("--work", required=True)
    d.add_argument("--force", action="store_true")
    d.add_argument("--kb")
    m = sub.add_parser("move")
    m.add_argument("--work", required=True)
    m.add_argument("--run", required=True, help="the run dir (holds excerpts/)")
    m.add_argument("--id", required=True, nargs="+", help="item ids, space- or comma-separated")
    m.add_argument("--to", required=True, choices=["author", "drop", "next"])
    m.add_argument("--why", help="class-only drop reason (move --to drop); with --to next, "
                                 "a note on both rows")
    m.add_argument("--keep-ops", action="store_true",
                   help="with --to next: split an authored sub-batch that is too big for one "
                        "write batch. The items and their ops files move to <sub-batch>-p<k>, "
                        "with nothing to author or review again (assemble's split summary names them)")
    m.add_argument("--kb")
    pt = sub.add_parser("partition", help="Parallel mode: cut a wave's items into parallel lanes")
    pt.add_argument("--manifest", required=True)
    pt.add_argument("--library", required=True)
    pt.add_argument("--out", required=True)
    pt.add_argument("--depth", type=int, default=1)
    pt.add_argument("--max-items", type=int, default=400)
    pt.add_argument("--min-items", type=int, default=25)
    pt.add_argument("--sub-size", type=int, default=36)
    pt.add_argument("--identities")
    pt.add_argument("--triaged")
    pt.add_argument("--apply", action="store_true", help="write the lanes' work dirs")
    pt.add_argument("--run", help="the run dir (with --apply)")
    pt.add_argument("--hub-min", type=int,
                    help="lanes an Entity must be named in to be a hub (default: "
                         "kb-pipeline.json grouping.hub_min_families, 3)")
    ov = sub.add_parser("overlap", help="Parallel mode: what sub-batches of different lanes both write")
    ov.add_argument("--work", required=True, action="append", default=[],
                    help="a sub-batch work dir; the first promotes first (repeatable)")
    ov.add_argument("--out")
    return ap


@kblib.stops_on_config_error
def main(argv=None):
    a = _parser().parse_args(argv)
    try:
        if a.cmd == "partition":
            return cmd_partition(a)
        if a.cmd == "overlap":
            return kb_lanes.cmd_overlap(a)
        return cmd_drops(a) if a.cmd == "drops" else cmd_move(a)
    except (Bad, kb_lanes.Bad, kb_wf_script.Missing) as e:
        kblib.emit_summary({"error": str(e)})
        return kblib.EXIT_STOP


if __name__ == "__main__":
    sys.exit(main())
