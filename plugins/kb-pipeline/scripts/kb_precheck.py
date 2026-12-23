#!/usr/bin/env python3
"""
kb_precheck.py — check an assembled sub-batch against the LIVE graph before staging,
after another lane promoted (proposal A5 precheck half, B4).

    kb_precheck.py live   --work <W> [--write] [--backend <name>]
    kb_precheck.py stale  --work <W> [--write] [--backend <name>]
    kb_precheck.py facets --work <W> [--write] [--backend <name>]
    kb_precheck.py all    --work <W> [--write] [--backend <name>]

Reads ``<W>/groups.json`` (promote order) and ``<W>/staging/<item>.ops.json``; live
revs, libraries, Entities and facets through kbapi (``atom_heads``, ``get_atom``,
``live_facets``).

- ``live``: a ``create_atom`` ref that already exists live (an earlier promote
  created it), or that two items of ``W`` create. Same library: PATH COLLISION (read
  it, update_atom only what it lacks, else link_document only; repoint). Another
  library: UID CLASH WITH BASE (a distinct ref for this library's facet, attached to
  the base's Entity, or the Entity's live facet in this library when it has one).
- ``stale``: a live uid whose FIRST revising op in ``W`` (groups order) expects a rev
  other than the live rev. A chain with an update_atom: STALE REV notes to each item
  that updates it (re-author against the live text). A chain without one: listed
  under ``renumber``; ``--write`` renumbers it from the live rev
  (``kb_promote_tools.renumber``).
- ``facets`` (one facet per Entity per library): an ``attach_facet`` whose Entity
  already has a LIVE facet of the same library (FACET EXISTS), or a second distinct
  ref attached to one Entity in that library within ``W`` (FACET EXISTS IN BATCH);
  other items whose ops name a ref being folded away get FACET FOLD. Each in-batch
  fold gives a ``merge: [earlier_item, later_item]`` pair; ``--write`` merges the
  later item's whole author group into the earlier item's group in ``groups.json``
  (appended after it; one-time ``groups.json.bak``) so the assembler sees one
  planned chain.
- ``all``: live, facets, stale, in that order.

``--write`` merges coordinator ``block`` notes into ``<W>/fix/retry.json``
(``{item: {violations: [{check: "coordinator", severity: "block", evidence}]}}``, the
``kb_wf_script.py author --retry`` input); existing entries are kept and a note
already there is not added twice. Without ``--write`` nothing is written.

Output: one JSON summary line: ``items`` (to re-author), the hits, ``merge`` pairs,
``renumber`` chains and ``notes`` per item.

Exit codes: 0 nothing to re-author · 1 items to re-author (or a read error) ·
2 stop (work dir missing, config, backend) · 3 vacuous (no staging files).
"""
import argparse
import json
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kbapi  # noqa: E402
import kblib  # noqa: E402
import kb_promote_tools as T  # noqa: E402

CHECK = "coordinator"


class Stop(Exception):
    pass


def _work(work):
    w = Path(work).expanduser()
    if not w.is_dir():
        raise Stop(f"no work dir {w}")
    return w


def _file_library(d, libs):
    return d.get("library") or kblib.library_of(d.get("raw_path") or "", libs)


def merge_retry(work, notes):
    """Merge ``{item: [evidence]}`` into ``<work>/fix/retry.json`` as coordinator
    block notes; keeps every existing entry. Returns the items written."""
    if not notes:
        return []
    p = Path(work) / "fix" / "retry.json"
    r = kblib.read_json(p, {}) or {}
    for item, evs in notes.items():
        e = r.setdefault(item, {"violations": []})
        vs = e.get("violations")
        if isinstance(vs, dict):
            vs = vs.setdefault(CHECK, [])
        elif not isinstance(vs, list):
            vs = e["violations"] = []
        have = {v.get("evidence") for v in vs if isinstance(v, dict)}
        for ev in evs:
            if ev not in have:
                vs.append({"check": CHECK, "severity": "block", "evidence": ev})
                have.add(ev)
    kblib.write_json(p, r)
    return sorted(notes)


def merge_groups(work, pairs):
    """For each ``[earlier, later]``: append the later item's whole author group to the
    earlier item's group in ``groups.json`` (one-time ``groups.json.bak``)."""
    p = Path(work) / "groups.json"
    g = kblib.read_json(p, None)
    if g is None or not pairs:
        return []
    gs = g["groups"] if isinstance(g, dict) else g
    done = []
    for a, b in pairs:
        ga = next((x for x in gs if a in (x.get("items") or [])), None)
        gb = next((x for x in gs if b in (x.get("items") or [])), None)
        if ga is None or gb is None or ga is gb:
            continue
        ga["items"] = list(ga["items"]) + [i for i in gb["items"] if i not in ga["items"]]
        for k, v in gb.items():
            if k in ("items", "gid") or not isinstance(v, list) or not isinstance(ga.get(k), list):
                continue
            ga[k] = ga[k] + [x for x in v if x not in ga[k]]
        gs.remove(gb)
        done.append({"into": ga.get("gid"), "from": gb.get("gid"), "items": ga["items"]})
    if done:
        T.backup_once(p)
        kblib.write_json(p, g)
    return done


def _add(notes, item, text):
    notes.setdefault(item, [])
    if text not in notes[item]:
        notes[item].append(text)


# ------------------------------------------------------------------------ live

def check_live(work, client):
    libs = list(kblib.libraries())
    refs = {}                       # ref -> [(item, library)]
    for it, _, d in T.ops_in_order(work):
        flib = _file_library(d, libs)
        for o in d.get("ops") or []:
            if o.get("op") == "create_atom" and o.get("ref"):
                refs.setdefault(o["ref"], []).append((it, o.get("library") or flib))
    heads = client.atom_heads(list(refs))
    hits, notes = [], {}
    for ref, owners in refs.items():
        h = heads.get(ref)
        if h is not None:
            for it, lib in owners:
                if lib in h["libraries"] or not lib:
                    hits.append({"item": it, "ref": ref, "kind": "path-collision",
                                 "rev": h["rev"]})
                    _add(notes, it,
                         f"PATH COLLISION: {ref} ('{h.get('title')}') is now LIVE at rev "
                         f"{h['rev']} (an earlier sub-batch created it). Do NOT create_atom or "
                         f"attach_facet it. Read it with get_atom. If your note adds a fact it "
                         f"lacks, update_atom it (expected_rev {h['rev']}) adding ONLY that, then "
                         f"link_document; else link_document only. Repoint every edge, outcome "
                         f"and ref in your file from the old ref to the live uid.")
                    continue
                try:
                    eid = client.get_atom(ref).get("entity")
                except kbapi.NotFound:
                    eid = None
                mine = (client.live_facets([eid], lib).get(eid) or []) if eid else []
                hits.append({"item": it, "ref": ref, "kind": "uid-clash", "base_libraries":
                             h["libraries"], "eid": eid,
                             "facet": mine[0]["uid"] if mine else None})
                if mine:
                    f = mine[0]
                    _add(notes, it,
                         f"UID CLASH WITH BASE: {ref} is a {'/'.join(h['libraries'])} atom "
                         f"('{h.get('title')}'), not yours to create or edit. Its Entity {eid} "
                         f"already has a LIVE {lib} facet {f['uid']} at rev {f.get('rev')}: do "
                         f"not create a new {lib} atom; if your note adds a fact that facet "
                         f"lacks, update_atom {f['uid']} (expected_rev {f.get('rev')}) with ONLY "
                         f"that, then link_document; else link_document only. Repoint your "
                         f"edges/outcomes to {f['uid']}.")
                else:
                    _add(notes, it,
                         f"UID CLASH WITH BASE: your create_atom ref {ref} equals the uid of a "
                         f"{'/'.join(h['libraries'])} atom ('{h.get('title')}') on Entity {eid}. "
                         f"Use a distinct ref for your {lib} facet: create_atom + attach_facet "
                         f"to {eid}, holding ONLY what your note adds beyond it. Repoint your "
                         f"edges/outcomes to the new ref. Never edit the other library's atom.")
        if len(owners) > 1:
            first = owners[0][0]
            for it, _ in owners[1:]:
                if it == first:
                    continue
                hits.append({"item": it, "ref": ref, "kind": "in-batch", "by": first})
                _add(notes, it,
                     f"PATH COLLISION: {ref} is created by item {first}, earlier in this "
                     f"sub-batch. Do NOT create it again: treat it as created by {first} (rev 1 "
                     f"after create; attach_facet and add_edge do not bump); update_atom only "
                     f"to add a fact it lacks (expected_rev per the chain), else link_document "
                     f"only.")
    return {"hits": hits, "notes": notes, "merge": [[h["by"], h["item"]] for h in hits
                                                    if h["kind"] == "in-batch"]}


# ----------------------------------------------------------------------- stale

def check_stale(work, client, write=False):
    first, upd = {}, {}
    for it, _, d in T.ops_in_order(work):
        for o in d.get("ops") or []:
            u = o.get("uid")
            if u and o.get("op") in T.REVISING_OPS and o.get("expected_rev") is not None:
                first.setdefault(u, (it, o["expected_rev"]))
                if o["op"] == "update_atom" and it not in upd.get(u, []):
                    upd.setdefault(u, []).append(it)
    heads = client.atom_heads(list(first))
    stale, ren, notes = [], [], {}
    for u, (it, er) in first.items():
        h = heads.get(u)
        if h is None or h["rev"] == er:
            continue
        row = {"uid": u, "first_item": it, "expected": er, "live": h["rev"],
               "updaters": upd.get(u, [])}
        if u in upd:
            stale.append(row)
            for i in upd[u]:
                _add(notes, i,
                     f"STALE REV: {u} is now LIVE at rev {h['rev']} (other sub-batches promoted "
                     f"changes since you read it at rev {er}). Re-read it with get_atom. Rewrite "
                     f"your update_atom against the live text: add only what it still lacks, "
                     f"never replace a section's newer text with older wording (extend the "
                     f"section instead). Chain expected_rev from {h['rev']} in your group order.")
        else:
            ren.append(row)
    renumbered = []
    if write:
        for row in ren:
            _, r = T.renumber(work, row["uid"], "live", client)
            renumbered.append({k: r.get(k) for k in ("uid", "start", "end", "changed")})
    return {"stale": stale, "renumber": ren, "renumbered": renumbered, "notes": notes}


# ---------------------------------------------------------------------- facets

def check_facets(work, client):
    libs = list(kblib.libraries())
    files = T.ops_in_order(work)
    created_lib = {}
    for _, _, d in files:
        for o in d.get("ops") or []:
            if o.get("op") == "create_atom" and o.get("ref"):
                created_lib[o["ref"]] = o.get("library") or _file_library(d, libs)
    att = []                                       # (item, ref, eid, library)
    unknown = []
    for it, _, d in files:
        for o in d.get("ops") or []:
            if o.get("op") == "attach_facet":
                ref = o.get("uid") or o.get("ref")
                att.append([it, ref, o.get("eid") or o.get("entity"),
                            created_lib.get(ref)])
                if att[-1][3] is None:
                    unknown.append(ref)
    if unknown:
        heads = client.atom_heads(unknown)
        for a in att:
            if a[3] is None and a[1] in heads and len(heads[a[1]]["libraries"]) == 1:
                a[3] = heads[a[1]]["libraries"][0]
    for a in att:                                  # last resort: the file's library
        if a[3] is None:
            d = next(x[2] for x in files if x[0] == a[0])
            a[3] = _file_library(d, libs)
    live = client.live_facets(sorted({a[2] for a in att if a[2]}))
    hits, first, notes, merge = [], {}, {}, []
    for it, ref, eid, lib in att:
        if not eid:
            continue
        lv = [f for f in live.get(eid) or []
              if f.get("uid") != ref and lib in (f.get("libraries") or [])]
        if lv:
            f = lv[0]
            hits.append({"item": it, "ref": ref, "eid": eid, "library": lib,
                         "live": f["uid"], "rev": f.get("rev")})
            _add(notes, it,
                 f"FACET EXISTS: Entity {eid} already has a LIVE {lib} facet {f['uid']} "
                 f"('{f.get('title')}', rev {f.get('rev')}). Do NOT create the new {lib} "
                 f"layer {ref} or attach_facet it. Read {f['uid']} with get_atom; if your note "
                 f"adds a fact it lacks, update_atom {f['uid']} (expected_rev {f.get('rev')}) "
                 f"with ONLY that, then link_document; else link_document only. Repoint your "
                 f"edges/outcomes from {ref} to {f['uid']}.")
        elif (eid, lib) in first and first[(eid, lib)][1] != ref:
            fi, fr = first[(eid, lib)]
            hits.append({"item": it, "ref": ref, "eid": eid, "library": lib,
                         "batch_first": fr, "by": fi})
            _add(notes, it,
                 f"FACET EXISTS IN BATCH: item {fi} (earlier in your group chain) creates the "
                 f"{lib} facet {fr} for Entity {eid}. Do NOT create a second {lib} layer {ref}. "
                 f"Treat {fr} as created by {fi} (rev 1 after create; attach_facet and add_edge "
                 f"do not bump); update_atom it only to add a fact it lacks (expected_rev per "
                 f"the chain), else link_document only. Repoint your edges/outcomes from {ref} "
                 f"to {fr}.")
            if fi != it and [fi, it] not in merge:
                merge.append([fi, it])
        else:
            first.setdefault((eid, lib), (it, ref))
    fold = {h["ref"]: (h.get("live") or h.get("batch_first")) for h in hits}
    hit_pairs = {(h["item"], h["ref"]) for h in hits}
    for it, path, _ in files:
        txt = Path(path).read_text(encoding="utf-8")
        for ref, to in fold.items():
            if (it, ref) in hit_pairs or json.dumps(ref) not in txt:
                continue
            hits.append({"item": it, "ref": ref, "eid": None, "dependent_of": to})
            hit_pairs.add((it, ref))
            _add(notes, it,
                 f"FACET FOLD: the layer ref {ref} that your ops point at is being folded into "
                 f"{to} (one facet per Entity per library). Repoint every op of yours that uses "
                 f"{ref} to {to}; if you updated or linked {ref}, apply that to {to} instead "
                 f"(live rev from get_atom, or per the in-batch chain). Keep everything else "
                 f"unchanged.")
    return {"hits": hits, "notes": notes, "merge": merge}


# ------------------------------------------------------------------------- run

def run(cmd, work, client, write=False):
    work = _work(work)
    if not T.staging_files(work):
        return kblib.EXIT_VACUOUS, {"error": "no staging files", "items": []}
    out, notes, merge = {}, {}, []
    checks = ["live", "facets", "stale"] if cmd == "all" else [cmd]
    for c in checks:
        if c == "live":
            r = check_live(work, client)
            out["live"] = r["hits"]
        elif c == "facets":
            r = check_facets(work, client)
            out["facets"] = r["hits"]
        else:
            r = check_stale(work, client, write)
            out["stale"] = r["stale"]
            out["renumber"] = r["renumber"]
            if write:
                out["renumbered"] = r["renumbered"]
        for it, evs in r["notes"].items():
            for ev in evs:
                _add(notes, it, ev)
        new = [p for p in r.get("merge") or [] if p not in merge]
        merge += new
        if write and new:        # before stale renumbers: it follows the groups order
            out.setdefault("groups_merged", []).extend(merge_groups(work, new))
    out["merge"] = merge
    out["items"] = sorted(notes)
    out["notes"] = notes
    if write:
        out.setdefault("groups_merged", [])
        out["retry_written"] = merge_retry(work, notes)
    out["write"] = write
    return (kblib.EXIT_FAIL if notes else kblib.EXIT_OK), out


def _parser():
    ap = argparse.ArgumentParser(description="Prechecks of an assembled sub-batch "
                                             "against the live graph.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("live", "stale", "facets", "all"):
        p = sub.add_parser(name)
        p.add_argument("--work", required=True, help="<kb>/_state/work/<sub-batch>/")
        p.add_argument("--kb", help="the kb dir (default: derived from --work)")
        p.add_argument("--write", action="store_true",
                       help="merge notes into fix/retry.json (facets: merge groups; "
                            "stale: renumber link-only chains)")
        p.add_argument("--backend", choices=kbapi.BACKENDS)
    return ap


@kblib.stops_on_config_error
def main(argv=None, client=None):
    args = _parser().parse_args(argv)
    kblib.pin_kb_from_work(args.work)
    summary = {"subcommand": args.cmd, "batch": Path(args.work).name}
    try:
        if client is None:
            if argv is None:
                kbapi.reexec_if_needed(args.backend)
            client = kbapi.connect(backend=args.backend)
        code, extra = run(args.cmd, args.work, client, args.write)
        summary.update(extra)
    except (Stop, T.Stop) as e:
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
