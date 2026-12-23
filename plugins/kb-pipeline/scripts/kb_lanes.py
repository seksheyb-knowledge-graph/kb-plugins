#!/usr/bin/env python3
"""
kb_lanes.py — Parallel mode (every Phase 4 wave): split one wave's authoring into parallel LANES
by raw folder, and check lanes against each other before the one promoter promotes them.
Reached as ``kb_route.py partition`` and ``kb_route.py overlap`` (skills/kb-ingest/SKILL.md,
"Parallel mode").

    kb_route.py partition --manifest <run>/manifest.json --library <lib> --out <run>/lanes.json
                          [--depth 1] [--max-items 400] [--min-items 25]
                          [--identities <run>/identities.json] [--triaged <run>/triaged.json]
                          [--apply --run <run dir> --sub-size 36]
    kb_route.py overlap   --work <sub-batch work dir> --work <another> … [--out <file>]

partition
    Cuts the library's items into lanes. A lane is the unit one authoring session works:
    every sub-batch of a lane is authored and gated by that session, in order, with the
    ordinary steps 6–8 (a lane's work dirs are ``<run>-L01.1``, ``<run>-L01.2`` …). Lanes only
    author: ONE promoter promotes every sub-batch of every lane, one at a time.

    The key of an item is its folder below ``<kb>/_raw/<library>/`` cut to ``--depth``
    components. A folder holding more than ``--max-items`` items is cut one component deeper
    (its own files become the lane ``<folder>/``); a folder with at least ``--min-items`` is a lane;
    smaller folders are packed together in path order, up to ``--max-items`` items, into one
    lane per library (a folder group). Ids are ``L01``, ``L02`` … in path order.

    Pins. Two items that must be authored by one author in one sub-batch because they
    name an Entity nobody has created yet (an unseeded ``new`` identity row: its owner item
    creates it and the others point at it) are unioned (``--identities``): their lanes
    are merged (``merged_for``) and ``--apply`` keeps them in one sub-batch. A pin set larger
    than ``--sub-size`` is reported under ``pinned_oversize`` (exit 1). After the seed batch
    (``kb_seed_plan.py``) there are normally no such rows. With ``--triaged`` the plan also lists
    ``shared_entities``: names triage found in more than one lane (existing Entities there
    are safe: authors link to them and the attach pass appends).

    ``--apply`` writes each lane's work dirs from the run's files: ``<run>-L01/batch.json`` (the lane's run
    record) and ``<run>-L01.<n>/`` with ``manifest.json``, ``batch.json`` (``kind: sub-batch``,
    ``run`` = the lane run id, ``lane``, ``link_only_to_attach: true``, ``stage: authoring``),
    ``triaged.json`` and ``identities.json`` rows of its items, ``packs/``, and an
    ``owners.json`` computed for the sub-batch. Triage and identity are NOT run again.

overlap
    For two or more sub-batches (any lanes), lists the uids and refs they both write in the
    write batch (``batch-ops.json``, else ``staging/*.ops.json``; attach ops are append-only and
    ignored): ``update`` (both revise one uid: a true update conflict), ``create`` (both
    create one ref), ``create_update`` (one creates what the other revises) and, per
    pair, the items to carry and the dir that should promote first (the first ``--work``). A
    uid both touch only through ``link_document`` or ``append_lines`` is not an overlap (the
    attach pass). Exit 0 none, 1 overlaps (listed; the second dir's named items carry to its
    next sub-batch with ``kb_route.py move --to next``, or re-author after the first promotes).

Exit: 0 done · 1 overlaps or oversize pins · 2 an input is missing · 3 nothing to do.
"""
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

import kblib
import kb_identity_prepass as P
import kb_wf_script as W

LANE_FMT = "L%02d"


class Bad(Exception):
    pass


def _now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _load(path, what):
    p = Path(path)
    if not p.is_file():
        raise Bad(f"missing {what}: {p}")
    return json.loads(p.read_text(encoding="utf-8"))


def _manifest_rows(man):
    if isinstance(man, list):
        return list(man)
    if isinstance(man, dict) and isinstance(man.get("items"), list):
        return list(man["items"])
    return list((man or {}).get("new") or []) + list((man or {}).get("changed") or [])


def folder_parts(raw_path, library):
    """The folder components of a raw path below ``_raw/<library>/`` (the file name left out)."""
    parts = str(raw_path).split("/")
    for i, seg in enumerate(parts[:-1]):
        if seg == library and i >= 1 and parts[i - 1] == "_raw":
            return parts[i + 1:-1]
    return parts[:-1]


# ------------------------------------------------------------------ pins

class _UF:
    def __init__(self):
        self.p = {}

    def find(self, x):
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        self.p[self.find(a)] = self.find(b)


def pins(identities, rows, library):
    """``[(name, [item ids])]``: items that share an unseeded ``new`` Entity (one library)."""
    by_path = {r.get("raw_path"): r["id"] for r in rows if r.get("id")}
    out = []
    for r in P_rows(identities):
        if r.get("resolution") != "new" or r.get("library") != library:
            continue
        ids = sorted({by_path[p] for p in r.get("items") or [] if p in by_path},
                     key=W._id_key)
        if len(ids) > 1:
            out.append((r.get("name"), ids))
    return out


def P_rows(identities):
    return (identities.get("identities") if isinstance(identities, dict) else identities) or []


# --------------------------------------------------------------- partition

def _split(rows, library, depth, max_items):
    """``{key tuple: [rows]}``: folders cut to ``depth``; an over-full one cut one deeper."""
    groups = {}
    for r in rows:
        parts = folder_parts(r["raw_path"], library)
        groups.setdefault(tuple(parts[:depth]), []).append(r)
    out = {}
    for key, rs in groups.items():
        deeper = {len(folder_parts(r["raw_path"], library)) > len(key) for r in rs}
        if len(rs) > max_items and True in deeper:
            sub = {}
            own = []
            for r in rs:
                parts = folder_parts(r["raw_path"], library)
                if len(parts) > len(key):
                    sub.setdefault(tuple(parts[:len(key) + 1]), []).append(r)
                else:
                    own.append(r)
            if own:
                out[key] = own
            for k2, r2 in sub.items():
                out.update(_split_one(r2, library, k2, max_items))
        else:
            out[key] = rs
    return out


def _split_one(rows, library, key, max_items):
    if len(rows) <= max_items:
        return {key: rows}
    sub, own = {}, []
    for r in rows:
        parts = folder_parts(r["raw_path"], library)
        if len(parts) > len(key):
            sub.setdefault(tuple(parts[:len(key) + 1]), []).append(r)
        else:
            own.append(r)
    out = {key: own} if own else {}
    if not sub:
        return {key: rows}
    for k2, r2 in sub.items():
        out.update(_split_one(r2, library, k2, max_items))
    return out


def plan_lanes(rows, library, depth=1, max_items=400, min_items=25, pin_sets=()):
    """``(lanes, merged)``: the lanes (see the module doc) and the pins that merged some."""
    rows = [r for r in rows if r.get("library") in (None, library) and r.get("raw_path")]
    keyed = _split(rows, library, max(1, depth), max_items)
    big = sorted(k for k, v in keyed.items() if len(v) >= min_items)
    small = sorted(k for k, v in keyed.items() if len(v) < min_items)
    lanes = [{"keys": [k], "items": list(keyed[k])} for k in big]
    cur = None
    for k in small:                                   # a folder group, in path order
        if cur is None or len(cur["items"]) + len(keyed[k]) > max_items:
            cur = {"keys": [], "items": []}
            lanes.append(cur)
        cur["keys"].append(k)
        cur["items"].extend(keyed[k])
    lanes.sort(key=lambda ln: ln["keys"][0])
    lane_of = {r["id"]: i for i, ln in enumerate(lanes) for r in ln["items"] if r.get("id")}
    uf, merged = _UF(), []
    for name, ids in pin_sets:
        ls = {lane_of[i] for i in ids if i in lane_of}
        for a, b in zip(sorted(ls), sorted(ls)[1:]):
            uf.union(a, b)
        if len(ls) > 1:
            merged.append({"entity": name, "items": ids, "lanes": len(ls)})
    comp = {}
    for i in range(len(lanes)):
        comp.setdefault(uf.find(i), []).append(i)
    out = []
    for members in sorted(comp.values(), key=min):
        keys = [k for m in members for k in lanes[m]["keys"]]
        items = [r for m in members for r in lanes[m]["items"]]
        out.append({"keys": sorted(keys), "items": items, "merged": len(members) > 1})
    out.sort(key=lambda ln: ln["keys"][0])
    final = []
    for n, ln in enumerate(out, 1):
        items = sorted(ln["items"], key=lambda r: (str(r.get("mtime") or ""), W._id_key(r.get("id"))))
        final.append({"lane": LANE_FMT % n, "library": library,
                      "folders": ["/".join(k) or "(library root)" for k in ln["keys"]],
                      "n": len(items), "ids": [r["id"] for r in items],
                      "merged": ln["merged"], "rows": items})
    return final, merged


def chunk_sub_batches(lane, size, pin_sets):
    """Sub-batches of at most ``size`` items in mtime order; a pin set stays whole.
    Returns ``(chunks of rows, oversize pin sets)``."""
    rows = lane["rows"]
    ids = {r["id"] for r in rows}
    uf = _UF()
    over = []
    for name, pid in pin_sets:
        pid = [i for i in pid if i in ids]
        if len(pid) > size:
            over.append({"entity": name, "items": pid, "limit": size})
        for a, b in zip(pid, pid[1:]):
            uf.union(a, b)
    units = {}
    order = []
    for r in rows:
        k = uf.find(r["id"])
        if k not in units:
            units[k] = []
            order.append(k)
        units[k].append(r)
    chunks, cur = [], []
    for k in order:
        u = units[k]
        if cur and len(cur) + len(u) > size:
            chunks.append(cur)
            cur = []
        cur += u
        while len(cur) > size and len(u) > size:      # an oversize pin set: cut it, reported above
            chunks.append(cur[:size])
            cur = cur[size:]
    if cur:
        chunks.append(cur)
    return chunks, over


def cmd_partition(a):
    man = _load(a.manifest, "manifest.json")
    rows = _manifest_rows(man)
    ident = _load(a.identities, "identities.json") if a.identities else None
    tri = _load(a.triaged, "triaged.json") if a.triaged else None
    pin_sets = pins(ident, rows, a.library) if ident else []
    lanes, merged = plan_lanes(rows, a.library, a.depth, a.max_items, a.min_items, pin_sets)
    if not lanes:
        kblib.emit_summary({"lanes": 0, "error": "no item of this library in the manifest"})
        return kblib.EXIT_VACUOUS
    over = []
    for ln in lanes:
        _, o = chunk_sub_batches(ln, a.sub_size, pin_sets)
        over += o
    shared = []
    if tri:
        lane_of = {i: ln["lane"] for ln in lanes for i in ln["ids"]}
        seen = {}
        for r in (tri.get("triaged") if isinstance(tri, dict) else tri) or []:
            i = (r.get("item") or {}).get("id")
            for n in P.entity_names((r.get("triage") or {}).get("entities")):
                seen.setdefault(n, set()).add(lane_of.get(i))
        shared = sorted(({"name": n, "lanes": sorted(x for x in ls if x)}
                         for n, ls in seen.items() if len({x for x in ls if x}) > 1),
                        key=lambda d: (-len(d["lanes"]), d["name"]))
    out = {"library": a.library, "depth": a.depth, "max_items": a.max_items,
           "min_items": a.min_items, "sub_size": a.sub_size,
           "lanes": [{k: v for k, v in ln.items() if k != "rows"} for ln in lanes],
           "merged_for": merged, "pinned_oversize": over,
           "shared_entities": shared[:200],
           "stats": {"lanes": len(lanes), "items": sum(ln["n"] for ln in lanes),
                     "largest": max(ln["n"] for ln in lanes), "merged_lanes": sum(
                         1 for ln in lanes if ln["merged"]),
                     "shared_entities": len(shared), "pinned_oversize": len(over)}}
    applied = None
    if a.apply:
        applied = materialize(a, man, lanes, pin_sets)
        out["applied"] = applied
    kblib.write_json(a.out, out)
    kblib.emit_summary(dict(out["stats"], out=str(a.out),
                            sub_batches=(applied or {}).get("sub_batches")))
    return kblib.EXIT_FAIL if over else kblib.EXIT_OK


# ------------------------------------------------------------- materialize

def _run_dir(a):
    if not a.run:
        raise Bad("--apply needs --run <run dir>")
    return Path(a.run)


def materialize(a, man, lanes, pin_sets):
    """Write the lanes' work dirs from the run's files (see the module doc)."""
    run = _run_dir(a)
    kb = kblib.kb_dir_of_work(run) or kblib.kb_dir()
    tri = _load(run / "triaged.json", "the run's triaged.json")
    tri_rows = {(r.get("item") or {}).get("id"): r
                for r in (tri.get("triaged") if isinstance(tri, dict) else tri) or []}
    ident_all = P_rows(_load(run / "identities.json", "the run's identities.json"))
    packs_src = run / "packs"
    made = []
    for ln in lanes:
        lane_run = f"{run.name}-{ln['lane']}"
        lane_dir = run.parent / lane_run
        chunks, _ = chunk_sub_batches(ln, a.sub_size, pin_sets)
        subs = []
        for n, chunk in enumerate(chunks, 1):
            sub = run.parent / f"{lane_run}.{n}"
            subs.append(sub.name)
            sub.mkdir(parents=True, exist_ok=True)
            (sub / "packs").mkdir(exist_ok=True)
            for f in ("alias-table.json", "alias-guards.json"):
                if (packs_src / f).is_file():
                    shutil.copyfile(packs_src / f, sub / "packs" / f)
            items, trows, mrows = [], [], []
            for r in chunk:
                i = r["id"]
                m = json.loads(json.dumps(r))
                src_pack = W._abs(kb, m.get("pack_path")) if m.get("pack_path") else None
                if not src_pack or not Path(src_pack).is_file():
                    cand = packs_src / f"{i}.json"
                    src_pack = str(cand) if cand.is_file() else None
                if src_pack:
                    dst = sub / "packs" / f"{i}.json"
                    shutil.copyfile(src_pack, dst)
                    try:
                        m["pack_path"] = str(dst.relative_to(kb))
                    except ValueError:
                        m["pack_path"] = str(dst)
                mrows.append(m)
                t = tri_rows.get(i)
                if t is not None:
                    t = json.loads(json.dumps(t))
                    if src_pack:
                        t.setdefault("item", {})["packPath"] = m.get("pack_path")
                    trows.append(t)
                tr = (t or {}).get("triage") or {}
                drop = t is not None and (tr.get("atom_worthy") is False
                                          or tr.get("injection_suspected"))
                items.append({"id": i, "raw_path": m["raw_path"], "doc_id": m.get("doc_id"),
                              "library": m.get("library") or a.library, "family": m.get("family"),
                              "change": "changed" if m.get("prev_doc_id") else "new",
                              "prev_doc_id": m.get("prev_doc_id"),
                              "route": "drop" if drop else "author",
                              "complexity": tr.get("complexity"), "ops_file": f"staging/{i}.ops.json",
                              "status": "pending", "attempts": 0, "note": None})
            ents = {(m.get("library") or a.library, n_)
                    for t in trows for n_ in P.entity_names((t.get("triage") or {}).get("entities"))}
            idrows = [json.loads(json.dumps(r)) for r in ident_all
                      if (r.get("library"), r.get("name")) in ents]
            tally = {}
            for r in idrows:
                tally[r.get("resolution")] = tally.get(r.get("resolution"), 0) + 1
            kblib.write_json(sub / "manifest.json", {
                "kb": str(kb), "generated_at": _now(), "lane": ln["lane"],
                "new": [m for m in mrows if not m.get("prev_doc_id")],
                "changed": [m for m in mrows if m.get("prev_doc_id")],
                "vanished": [], "outside": [], "errors": []})
            kblib.write_json(sub / "triaged.json", {"triaged": trows, "lost": []})
            kblib.write_json(sub / "identities.json", {
                "identities": idrows, "unresolved": [], "counts": tally,
                "new_for_checkpoint": [r for r in idrows if r.get("resolution") == "new"]})
            kblib.write_json(sub / "batch.json", {
                "batch": sub.name, "kind": "sub-batch", "run": lane_run, "lane": ln["lane"],
                "started_at": _now(), "stage": "authoring", "reason": f"ingest {sub.name}",
                "write_batch_id": None, "link_only_to_attach": True, "items": items,
                "workflow_run_ids": {"triage": None, "identity": [], "author": [], "gate": None},
                "history": [{"at": _now(), "by": "kb_route.py", "stage": "authoring",
                             "note": f"lane {ln['lane']} sub-batch {n} of {len(chunks)}: "
                                     f"{len(items)} items from the library-wide triage and identity pass"}]})
            _owners(sub, items)
        lane_dir.mkdir(parents=True, exist_ok=True)
        kblib.write_json(lane_dir / "batch.json", {
            "batch": lane_run, "kind": "run", "lane": ln["lane"], "parent_run": run.name,
            "started_at": _now(), "stage": "register", "manifest": None, "sub_batches": subs,
            "folders": ln["folders"],
            "history": [{"at": _now(), "by": "kb_route.py", "stage": "register",
                         "note": f"lane {ln['lane']}: {ln['n']} items in {len(subs)} sub-batches"}]})
        made.append({"lane": ln["lane"], "run": lane_run, "sub_batches": subs, "items": ln["n"]})
    return {"lanes": made, "sub_batches": sum(len(m["sub_batches"]) for m in made)}


def _owners(sub, items):
    """owners.json of one lane sub-batch (an unseeded new Entity is created by one item of it)."""
    import contextlib
    import io
    import types
    ns = types.SimpleNamespace(identities=str(sub / "identities.json"),
                               triaged=str(sub / "triaged.json"),
                               manifest=str(sub / "manifest.json"),
                               author_items=str(sub / "batch.json"),
                               out=str(sub / "owners.json"), keep=None, contract_dir=None, kb=None)
    with contextlib.redirect_stdout(io.StringIO()):
        P.cmd_owners(ns)


# ----------------------------------------------------------------- overlap

def _ops_of(work):
    """``[(item or None, op)]`` of a sub-batch's write batch: batch-ops.json with atom-map
    ownership, else the staging files (attach ops, which never reach the write batch,
    are left out as ``kb_batch.split_attach`` would)."""
    work = Path(work)
    bo = work / "batch-ops.json"
    am = work / "atom-map.json"
    if bo.is_file() and am.is_file():
        ops = (json.loads(bo.read_text(encoding="utf-8")) or {}).get("ops") or []
        rows = json.loads(am.read_text(encoding="utf-8")) or []
        out = []
        for g, op in enumerate(ops):
            item = next((r.get("item") for r in rows
                         if (r.get("ops") or [0, 0])[0] <= g < (r.get("ops") or [0, 0])[1]), None)
            out.append((item, op))
        return out
    import kb_batch as B
    out = []
    for f in sorted((work / "staging").glob("*.ops.json")):
        if f.name == B.DEDUPE_FILE:
            continue
        data = json.loads(f.read_text(encoding="utf-8"))
        main, _ = B.split_attach([o for o in data.get("ops") or [] if isinstance(o, dict)],
                                 route_link_only=True)
        out += [(f.name[:-len(".ops.json")], op) for op in main]
    return out


def touches(work):
    """``({uid: {kind: [items]}}, name)`` of what a sub-batch's write batch creates and revises."""
    creates, updates = {}, {}
    for item, op in _ops_of(work):
        name = op.get("op")
        if name == "create_atom" and isinstance(op.get("ref"), str):
            creates.setdefault(op["ref"], []).append(item)
        else:
            for k in ("uid", "id"):
                if isinstance(op.get(k), str) and name not in ("record_ledger",):
                    updates.setdefault(op[k], []).append(item)
    return creates, updates


def overlaps(works):
    """``[{a, b, create, update, create_update}]`` per pair of sub-batch dirs (a promotes first)."""
    info = [(Path(w).name, *touches(w)) for w in works]
    out = []
    for x in range(len(info)):
        for y in range(x + 1, len(info)):
            (an, ac, au), (bn, bc, bu) = info[x], info[y]
            row = {"first": an, "second": bn, "create": [], "update": [], "create_update": []}
            for u in sorted(set(ac) & set(bc)):
                row["create"].append({"uid": u, "items": sorted({i for i in ac[u] + bc[u] if i}),
                                      "carry": sorted({i for i in bc[u] if i})})
            for u in sorted(set(au) & set(bu)):
                row["update"].append({"uid": u, "first": sorted({i for i in au[u] if i}),
                                      "carry": sorted({i for i in bu[u] if i})})
            for u in sorted((set(ac) & set(bu)) | (set(au) & set(bc))):
                row["create_update"].append({"uid": u,
                                             "first": sorted({i for i in (ac.get(u, []) + au.get(u, [])) if i}),
                                             "carry": sorted({i for i in (bc.get(u, []) + bu.get(u, [])) if i})})
            if row["create"] or row["update"] or row["create_update"]:
                out.append(row)
    return out


def cmd_overlap(a):
    works = [Path(w) for w in a.work]
    for w in works:
        if not w.is_dir():
            raise Bad(f"not a work dir: {w}")
    if len(works) < 2:
        raise Bad("overlap needs at least two --work dirs")
    rows = overlaps(works)
    carry = {}
    for r in rows:
        ids = {i for k in ("create", "update", "create_update") for e in r[k] for i in e["carry"]}
        carry.setdefault(r["second"], set()).update(ids)
    out = {"works": [w.name for w in works], "overlaps": rows,
           "carry": {k: sorted(v, key=W._id_key) for k, v in sorted(carry.items())}}
    if a.out:
        kblib.write_json(a.out, out)
    kblib.emit_summary({"overlaps": len(rows), "carry": out["carry"], "out": a.out})
    return kblib.EXIT_FAIL if rows else kblib.EXIT_OK
