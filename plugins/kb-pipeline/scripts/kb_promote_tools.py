#!/usr/bin/env python3
"""
kb_promote_tools.py — the serial promote loop's mechanics for parallel sub-batches
(proposal D3). Each subcommand works on ONE assembled sub-batch's work dir.

    kb_promote_tools.py can-promote     --work <W> [--run <R>]
    kb_promote_tools.py drift           --work <W> [--backend <name>]
    kb_promote_tools.py rebase-links    --work <W>
    kb_promote_tools.py rebase-chain    --work <W> --uid <U> --authored-rev <N> [--backend <name>]
    kb_promote_tools.py renumber        --work <W> --uid <U> --start-rev <N|live> [--dry-run]
                                        [--backend <name>]
    kb_promote_tools.py drop-dup-edges  --work <W>
    kb_promote_tools.py promote-ready   --work <W> [--run <R>] [--dry-run] [--backend <name>]

Inputs: ``<W>/groups.json`` (author groups in promote order; staging files not in it
come after, by name), ``<W>/staging/<item>.ops.json``, ``<W>/batch.json`` (``run``),
the run dir's ``batch.json`` (``sub_batches``), and the last validate's report
``<W>/gate-report.json`` (``kb_batch.py validate``) and/or
``<W>/validate-violations.json`` (``{item: ["<code>: <message>", ...]}``). Live revs,
sources, section headings and a past revision's section texts are read through
kbapi (``atom_heads``, ``revision_sections``).

Revising ops (they bump an atom's rev): update_atom, link_document,
transition_status, set_stage.

- ``can-promote``: the earlier sub-batches of the same run (the run dir's
  ``sub_batches`` order, else name order) that are not promoted or closed and
  revise (an op above, with ``expected_rev``) a uid ``W`` revises too:
  ``blocked_on: {sub: {stage, shared: [uid]}}``. Promote ``W`` only when it is empty.
- ``drift``: for each existing uid ``W`` revises (not created in ``W``), the first
  ``expected_rev`` the files use against the live rev. A drifted uid's verdict is
  ``renumber`` (renumber it from the live rev) or ``reauthor``: an update_atom
  replaces a section whose live text changed since the authored rev (it would drop
  newer text), listed in ``replaces: [[item, [headings]]]``.
- ``rebase-links``: per validate ``rev_mismatch`` uid, shift ``expected_rev`` by
  current − expected of its first mismatch, only when every revising op on that uid
  in ``W`` is link_document; others are ``refused``.
- ``rebase-chain``: shift every ``expected_rev`` on ``U`` by live − ``N``, union the
  live ``sources`` into each update_atom's ``patch.fields.sources``; refuses (exit 1,
  nothing written) when a patched section heading was added to ``U`` since rev ``N``.
- ``renumber``: recompute ``expected_rev`` on ``U`` across ``W``'s files in groups
  order from ``--start-rev`` (``live`` reads the live rev: a validate
  ``current rev N`` is the SIMULATED rev after earlier ops of the batch, not the live
  one). REV COUNTING: a file whose only touches on ``U`` are link_document /
  append_lines goes to the attach pass and does not bump (its link gets the current
  rev); any other touch of ``U`` (an op whose uid, from or to is ``U``) keeps it in the
  main batch and each of its revising ops bumps by one. Live ``sources`` are unioned
  into update_atom ``patch.fields.sources``. Check validate after every renumber.
- ``drop-dup-edges``: drop add_edge ops validate reported as
  ``duplicate: A -[T]-> B already exists`` (an earlier sub-batch promoted it).
- ``promote-ready``: can-promote, then drift, then renumber every ``renumber`` uid
  from live, then drop-dup-edges; prints the plan. Never stages or promotes.
  ``--dry-run`` writes nothing.

Every writer keeps a one-time ``<file>.bak`` (the first original) and reports what it
changed. Output: one JSON summary line.

Exit codes: 0 done / safe (can-promote: not blocked; drift: nothing to re-author;
promote-ready: ready to stage) · 1 blocked, a re-author needed, a refusal
(rebase-chain) or a read error · 2 stop (work dir or input missing, config) ·
3 vacuous (nothing to check: no staging files, no validate report).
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

import kbapi  # noqa: E402
import kblib  # noqa: E402

REVISING_OPS = ("update_atom", "link_document", "transition_status", "set_stage")
ATTACH_ONLY_OPS = ("link_document", "append_lines")
DONE_STAGES = ("promoted", "closed")

_LINE_REV = re.compile(r"(\S+?):? expected_rev (\d+), current rev (\d+)")
_DUP_EDGE = re.compile(r"(\S+) -\[(\w+)\]-> (\S+) already exists")


class Stop(Exception):
    """Exit 2: the work dir or an input it needs is missing."""


# ------------------------------------------------------------ work-dir helpers

def staging_files(work):
    """``{item: path}`` for ``<work>/staging/<item>.ops.json``."""
    d = Path(work) / "staging"
    if not d.is_dir():
        return {}
    return {p.name[:-len(".ops.json")]: p for p in sorted(d.glob("*.ops.json"))}


def load_groups(work):
    """``groups.json``'s groups (a list), [] when absent."""
    g = kblib.read_json(Path(work) / "groups.json", None)
    if g is None:
        return []
    return list(g.get("groups") or []) if isinstance(g, dict) else list(g)


def item_order(work):
    """Items in promote order: groups.json's, then staging files it misses, by name."""
    files = staging_files(work)
    order = []
    for grp in load_groups(work):
        for it in grp.get("items") or []:
            if it not in order:
                order.append(it)
    order += [it for it in files if it not in order]
    return order


def read_ops_file(path):
    return kblib.read_json(path, {}) or {}


def ops_in_order(work):
    """``[(item, path, data)]`` for the staging files that exist, in promote order."""
    files = staging_files(work)
    return [(it, files[it], read_ops_file(files[it])) for it in item_order(work) if it in files]


def backup_once(path):
    """Copy ``path`` to ``path.bak`` unless that exists (the first original stays)."""
    p = Path(path)
    bak = p.with_name(p.name + ".bak")
    if p.exists() and not bak.exists():
        shutil.copy2(p, bak)
    return bak


def write_ops_file(path, data):
    backup_once(path)
    kblib.write_json(path, data)


def created_refs(work):
    """The refs (and uids) the sub-batch's create_atom ops create."""
    out = set()
    for _, _, d in ops_in_order(work):
        for o in d.get("ops") or []:
            if o.get("op") == "create_atom" and (o.get("ref") or o.get("uid")):
                out.add(o.get("ref") or o.get("uid"))
    return out


def revised_uids(work):
    """Uids a revising op with ``expected_rev`` names (what can-promote compares)."""
    out = set()
    for _, _, d in ops_in_order(work):
        for o in d.get("ops") or []:
            if o.get("op") in REVISING_OPS and o.get("expected_rev") is not None and o.get("uid"):
                out.add(o["uid"])
    return out


def section_keys(sections):
    """Headings of a ``sections`` value (a map, or ``[[heading, text]]`` /
    ``[{heading, text}]``), as written."""
    if isinstance(sections, dict):
        return list(sections)
    out = []
    for s in sections or []:
        if isinstance(s, (list, tuple)) and s:
            out.append(s[0])
        elif isinstance(s, dict) and s.get("heading"):
            out.append(s["heading"])
    return out


def violations(work):
    """Validate findings of the last run as ``[{code, uid, expected_rev, current_rev,
    message}]``, from ``<work>/gate-report.json`` (op results, in op order) and
    ``<work>/validate-violations.json`` lines. Second value: whether any source exists."""
    work = Path(work)
    out, found = [], False
    rep = kblib.read_json(work / "gate-report.json", None)
    if isinstance(rep, dict):
        found = True
        for r in sorted(rep.get("op_results") or [], key=lambda x: x.get("index") or 0):
            for v in r.get("violations") or []:
                out.append({"code": v.get("code"), "uid": r.get("ref_or_uid"),
                            "expected_rev": v.get("expected_rev"),
                            "current_rev": v.get("current_rev"),
                            "message": v.get("message") or ""})
        for g in rep.get("gates") or []:
            for f in g.get("failures") or []:
                if isinstance(f, dict):
                    out.append({"code": g.get("name"), "uid": f.get("uid"),
                                "message": f.get("message") or ""})
    vv = kblib.read_json(work / "validate-violations.json", None)
    if isinstance(vv, dict):
        found = True
        for lines in vv.values():
            for line in lines or []:
                if not isinstance(line, str):
                    continue
                code = "rev_mismatch" if "rev_mismatch" in line else (
                    "duplicate" if _DUP_EDGE.search(line) else None)
                out.append({"code": code, "uid": None, "message": line})
    for v in out:
        if v.get("code") == "rev_mismatch" and (v.get("expected_rev") is None
                                                 or v.get("current_rev") is None):
            m = _LINE_REV.search(v["message"].split("rev_mismatch:", 1)[-1])
            if m:
                v.update(uid=v.get("uid") or m.group(1), expected_rev=int(m.group(2)),
                         current_rev=int(m.group(3)))
    return out, found


def _need_work(work):
    w = Path(work).expanduser()
    if not w.is_dir():
        raise Stop(f"no work dir {w}")
    return w


# ------------------------------------------------------------------ can-promote

def run_dir_of(work, run=None):
    """The run dir: ``--run`` (a path, or a name next to the work dir), else
    ``batch.json``'s ``run`` next to the work dir; None when neither exists."""
    work = Path(work)
    if run:
        p = Path(run).expanduser()
        if not p.is_dir():
            p = work.parent / str(run)
        return p if p.is_dir() else None
    rec = kblib.read_json(work / "batch.json", {}) or {}
    if rec.get("run"):
        p = work.parent / rec["run"]
        return p if p.is_dir() else None
    return None


def sub_batch_order(work, run=None):
    """Sub-batch names of ``work``'s run in promote order."""
    work = Path(work)
    rdir = run_dir_of(work, run)
    if rdir is not None:
        subs = (kblib.read_json(rdir / "batch.json", {}) or {}).get("sub_batches")
        if subs:
            return [s if isinstance(s, str) else (s.get("batch") or s.get("name"))
                    for s in subs]
        name = rdir.name
    else:
        name = (kblib.read_json(work / "batch.json", {}) or {}).get("run")
    sibs = []
    for d in sorted(work.parent.iterdir()):
        if d.is_dir() and (d / "batch.json").is_file():
            rec = kblib.read_json(d / "batch.json", {}) or {}
            if rec.get("kind", "sub-batch") != "run" and (name is None or rec.get("run") == name):
                sibs.append(d.name)
    return sibs


def can_promote(work, run=None):
    work = _need_work(work)
    order = sub_batch_order(work, run)
    me = work.name
    earlier = order[:order.index(me)] if me in order else \
        [s for s in order if s < me]
    mine = revised_uids(work)
    blocked = {}
    for s in earlier:
        d = work.parent / s
        rec = kblib.read_json(d / "batch.json", {}) or {}
        if rec.get("stage") in DONE_STAGES:
            continue
        shared = sorted(mine & revised_uids(d))
        if shared:
            blocked[s] = {"stage": rec.get("stage"), "shared": shared}
    code = kblib.EXIT_FAIL if blocked else kblib.EXIT_OK
    return code, {"blocked_on": blocked, "earlier": len(earlier), "revised": len(mine)}


# ------------------------------------------------------------------------ drift

def drift(work, client):
    work = _need_work(work)
    files = ops_in_order(work)
    if not files:
        return kblib.EXIT_VACUOUS, {"error": "no staging files"}
    created, first, repl = set(), {}, {}
    for it, _, d in files:
        for o in d.get("ops") or []:
            if o.get("op") == "create_atom":
                created.add(o.get("ref") or o.get("uid"))
                continue
            u = o.get("uid")
            if not u or u in created or o.get("op") not in REVISING_OPS \
                    or o.get("expected_rev") is None:
                continue
            first.setdefault(u, o["expected_rev"])
            if o.get("op") == "update_atom":
                ks = section_keys((o.get("patch") or {}).get("sections"))
                if ks:
                    repl.setdefault(u, []).append((it, ks))
    heads = client.atom_heads(list(first))
    rows, renum, reauthor, missing = [], [], {}, []
    for u, f in first.items():
        h = heads.get(u)
        if h is None:
            missing.append(u)
            continue
        live = h["rev"]
        if live == f:
            continue
        live_heads = set(h.get("section_headings") or [])
        try:
            then = client.revision_sections(u, f)
            now = client.revision_sections(u, live)
        except kbapi.NotFound:
            then = now = None

        def changed(k):
            b = kbapi.bare_heading(k)
            if b not in live_heads:
                return False
            if then is None or now is None:
                return True
            return (then.get(b) or "") != (now.get(b) or "")

        hits = [[it, [k for k in ks if changed(k)]] for it, ks in repl.get(u, [])]
        hits = [x for x in hits if x[1]]
        verdict = "reauthor" if hits else "renumber"
        rows.append({"uid": u, "authored_from": f, "live": live, "replaces": hits,
                     "verdict": verdict})
        if hits:
            reauthor[u] = [x[0] for x in hits]
        else:
            renum.append(u)
    code = kblib.EXIT_FAIL if reauthor else kblib.EXIT_OK
    return code, {"checked": len(first), "drifted": rows, "renumber": renum,
                  "reauthor": reauthor, "missing": missing}


# ----------------------------------------------------------------- rebase-links

def rebase_links(work):
    work = _need_work(work)
    vs, found = violations(work)
    if not found:
        return kblib.EXIT_VACUOUS, {"error": "no validate report (gate-report.json or "
                                             "validate-violations.json)"}
    shift = {}
    for v in vs:
        if v.get("code") == "rev_mismatch" and v.get("uid") and v.get("expected_rev") is not None \
                and v.get("current_rev") is not None and v["uid"] not in shift:
            shift[v["uid"]] = int(v["current_rev"]) - int(v["expected_rev"])
    files = ops_in_order(work)
    rebased, refused = [], []
    for uid, delta in shift.items():
        ops = [o for _, _, d in files for o in d.get("ops") or []
               if o.get("op") in REVISING_OPS and uid in (o.get("uid"), o.get("ref"))]
        if any(o.get("op") != "link_document" for o in ops):
            refused.append({"uid": uid, "ops": sorted({o["op"] for o in ops})})
            continue
        if not delta:
            continue
        for it, path, d in files:
            ch = False
            for o in d.get("ops") or []:
                if o.get("op") == "link_document" and uid in (o.get("uid"), o.get("ref")) \
                        and o.get("expected_rev") is not None:
                    o["expected_rev"] += delta
                    ch = True
            if ch:
                write_ops_file(path, d)
                rebased.append({"uid": uid, "item": it, "shift": delta})
    return kblib.EXIT_OK, {"rebased": rebased, "refused": refused, "mismatched": len(shift)}


# ----------------------------------------------------------------- rebase-chain

def rebase_chain(work, uid, authored_rev, client):
    work = _need_work(work)
    head = client.atom_heads([uid]).get(uid)
    if head is None:
        return kblib.EXIT_FAIL, {"uid": uid, "error": "not a live atom"}
    live = head["rev"]
    delta = live - int(authored_rev)
    try:
        old = client.revision_sections(uid, int(authored_rev))
    except kbapi.NotFound:
        old = None
    new_heads = [h for h in head.get("section_headings") or [] if h not in old] \
        if old is not None else []
    touched, refused = [], []
    for it, path, d in ops_in_order(work):
        ch = False
        for o in d.get("ops") or []:
            if o.get("uid") != uid:
                continue
            if o.get("expected_rev") is not None and delta:
                o["expected_rev"] += delta
                ch = True
            if o.get("op") == "update_atom":
                p = o.get("patch") or {}
                hit = [k for k in section_keys(p.get("sections"))
                       if kbapi.bare_heading(k) in new_heads]
                if hit:
                    refused.append([it, hit])
                fs = p.get("fields") or {}
                if isinstance(fs.get("sources"), list):
                    merged = list(dict.fromkeys(list(fs["sources"]) + list(head["sources"])))
                    if merged != fs["sources"]:
                        fs["sources"] = merged
                        ch = True
        if ch:
            touched.append((it, path, d))
    out = {"uid": uid, "authored_rev": int(authored_rev), "live": live, "delta": delta,
           "new_headings": new_heads, "authored_rev_found": old is not None}
    if refused:
        out.update(refused=refused, written=[])
        return kblib.EXIT_FAIL, out
    for it, path, d in touched:
        write_ops_file(path, d)
    out["written"] = [it for it, _, _ in touched]
    return kblib.EXIT_OK, out


# --------------------------------------------------------------------- renumber

def _touches(o, uid):
    return uid in (o.get("uid"), o.get("from"), o.get("to"))


def renumber(work, uid, start_rev, client=None, dry_run=False):
    """Recompute ``expected_rev`` on ``uid`` (module doc, REV COUNTING). ``start_rev``
    an int, or "live" (needs ``client``)."""
    work = _need_work(work)
    head = client.atom_heads([uid]).get(uid) if client is not None else None
    if start_rev == "live":
        if head is None:
            return kblib.EXIT_FAIL, {"uid": uid, "error": "not a live atom; give --start-rev N"}
        start_rev = head["rev"]
    rev = start = int(start_rev)
    live_src = list((head or {}).get("sources") or [])
    changed, written, attach = [], [], []
    for it, path, d in ops_in_order(work):
        ops = d.get("ops") or []
        on = [o for o in ops if _touches(o, uid)]
        if not on:
            continue
        link_only = all(o.get("op") in ATTACH_ONLY_OPS for o in on)
        if link_only:
            attach.append(it)
        ch = False
        for o in ops:
            if o.get("uid") != uid or o.get("op") not in REVISING_OPS:
                continue
            new = rev
            if not link_only:
                rev += 1
            if o.get("op") == "update_atom" and live_src:
                fs = (o.get("patch") or {}).get("fields") or {}
                if isinstance(fs.get("sources"), list):
                    merged = list(dict.fromkeys(live_src + fs["sources"]))
                    if merged != fs["sources"]:
                        fs["sources"] = merged
                        ch = True
            if link_only and o.get("expected_rev") is None:
                continue                      # the attach pass sets it
            if o.get("expected_rev") != new:
                changed.append([it, o.get("op"), o.get("expected_rev"), new])
                o["expected_rev"] = new
                ch = True
        if ch:
            if not dry_run:
                write_ops_file(path, d)
            written.append(it)
    return kblib.EXIT_OK, {"uid": uid, "start": start, "end": rev, "changed": changed,
                           "files": written, "attach_pass": attach, "dry_run": dry_run}


# --------------------------------------------------------------- drop-dup-edges

def drop_dup_edges(work):
    work = _need_work(work)
    vs, found = violations(work)
    if not found:
        return kblib.EXIT_VACUOUS, {"error": "no validate report (gate-report.json or "
                                             "validate-violations.json)"}
    dups = set()
    for v in vs:
        m = _DUP_EDGE.search(v.get("message") or "")
        if m:
            dups.add((m.group(1), m.group(2).lower(), m.group(3)))
    dropped = []
    for it, path, d in ops_in_order(work):
        ops = d.get("ops") or []
        keep = []
        for o in ops:
            if o.get("op") == "add_edge" and \
                    (o.get("from"), str(o.get("type", "")).lower(), o.get("to")) in dups:
                dropped.append([it, o.get("from"), o.get("type"), o.get("to")])
                continue
            keep.append(o)
        if len(keep) != len(ops):
            d["ops"] = keep
            write_ops_file(path, d)
    return kblib.EXIT_OK, {"duplicates": len(dups), "dropped": dropped}


# ---------------------------------------------------------------- promote-ready

def promote_ready(work, client, run=None, dry_run=False):
    work = _need_work(work)
    plan = []
    code, cp = can_promote(work, run)
    out = {"can_promote": cp, "dry_run": dry_run}
    if code != kblib.EXIT_OK:
        plan.append(f"wait: earlier sub-batches {sorted(cp['blocked_on'])} share revised "
                    "uids; promote them first")
        out.update(ready=False, plan=plan)
        return kblib.EXIT_FAIL, out
    dcode, dr = drift(work, client)
    out["drift"] = dr
    out["renumbered"] = []
    for u in dr.get("renumber") or []:
        _, r = renumber(work, u, "live", client, dry_run=dry_run)
        out["renumbered"].append({k: r.get(k) for k in ("uid", "start", "end", "changed")})
    if dr.get("renumber"):
        plan.append(("would renumber " if dry_run else "renumbered ")
                    + ", ".join(dr["renumber"]) + " from the live rev")
    _, found = violations(work)
    if found:
        if dry_run:
            vs, _ = violations(work)
            n = sum(1 for v in vs if _DUP_EDGE.search(v.get("message") or ""))
            out["duplicate_edges"] = n
            if n:
                plan.append(f"would drop {n} duplicate add_edge op(s)")
        else:
            _, dd = drop_dup_edges(work)
            out["duplicate_edges"] = len(dd["dropped"])
            if dd["dropped"]:
                plan.append(f"dropped {len(dd['dropped'])} duplicate add_edge op(s)")
    if dr.get("reauthor"):
        items = sorted({i for its in dr["reauthor"].values() for i in its})
        plan.append("re-author " + ", ".join(items) + " against the live text "
                    "(sections changed since authoring), then renumber")
        out.update(ready=False, reauthor_items=items, plan=plan)
        return kblib.EXIT_FAIL, out
    plan.append("discard a staged or validate-failed batch, re-assemble, stage with "
                "--allow-overlap (this sub-batch only), validate, then promote")
    out.update(ready=True, plan=plan)
    return kblib.EXIT_OK, out


# ------------------------------------------------------------------------- CLI

_NEEDS_CLIENT = ("drift", "rebase-chain", "renumber", "promote-ready")


def _parser():
    ap = argparse.ArgumentParser(description="Promote-loop mechanics for one sub-batch.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("can-promote", "drift", "rebase-links", "rebase-chain", "renumber",
                 "drop-dup-edges", "promote-ready"):
        p = sub.add_parser(name)
        p.add_argument("--work", required=True, help="<kb>/_state/work/<sub-batch>/")
        p.add_argument("--kb", help="the kb dir (default: derived from --work)")
        if name in ("can-promote", "promote-ready"):
            p.add_argument("--run", help="the run dir or name (default: batch.json run)")
        if name in _NEEDS_CLIENT:
            p.add_argument("--backend", choices=kbapi.BACKENDS)
        if name in ("rebase-chain", "renumber"):
            p.add_argument("--uid", required=True)
        if name == "rebase-chain":
            p.add_argument("--authored-rev", required=True, type=int)
        if name == "renumber":
            p.add_argument("--start-rev", required=True, help="an int, or 'live'")
        if name in ("renumber", "promote-ready"):
            p.add_argument("--dry-run", action="store_true")
    return ap


@kblib.stops_on_config_error
def main(argv=None, client=None):
    args = _parser().parse_args(argv)
    kblib.pin_kb_from_work(args.work)
    summary = {"subcommand": args.cmd, "batch": Path(args.work).name}
    try:
        if args.cmd in _NEEDS_CLIENT and client is None:
            if argv is None:
                kbapi.reexec_if_needed(args.backend)
            client = kbapi.connect(backend=args.backend)
        if args.cmd == "can-promote":
            code, extra = can_promote(args.work, args.run)
        elif args.cmd == "drift":
            code, extra = drift(args.work, client)
        elif args.cmd == "rebase-links":
            code, extra = rebase_links(args.work)
        elif args.cmd == "rebase-chain":
            code, extra = rebase_chain(args.work, args.uid, args.authored_rev, client)
        elif args.cmd == "renumber":
            start = args.start_rev
            if start != "live":
                try:
                    start = int(start)
                except ValueError:
                    raise Stop(f"--start-rev must be an int or 'live', not {start!r}")
            code, extra = renumber(args.work, args.uid, start, client, args.dry_run)
        elif args.cmd == "drop-dup-edges":
            code, extra = drop_dup_edges(args.work)
        else:
            code, extra = promote_ready(args.work, client, args.run, args.dry_run)
        summary.update(extra)
    except Stop as e:
        code, summary["error"] = kblib.EXIT_STOP, str(e)
    except NotImplementedError as e:
        code, summary["error"] = kblib.EXIT_STOP, f"live backend not available: {e}"
    except kbapi.KbapiError as e:
        code, summary["error"] = kblib.EXIT_FAIL, f"{type(e).__name__}: {e}"
    summary["exit"] = code
    kblib.emit_summary(summary)
    return code


if __name__ == "__main__":
    sys.exit(main())
