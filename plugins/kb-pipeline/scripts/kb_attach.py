#!/usr/bin/env python3
"""
kb_attach.py — the post-promote attach pass of kb-ingest (ops-spec §4.28,
learning #39), and ref → uid remapping of files written against a batch's refs.

    kb_attach.py build --work <work> [--kb <kb>] [--backend <name>]
    kb_attach.py remap --work <work> --file <json> [--from-work <earlier work>]... [--kb <kb>]

build
    Reads ``<work>/attach-ops.json`` (written by ``kb_batch.py assemble``: every
    item's ``append_lines`` and the ``link_document`` on the same atom) once the
    sub-batch is promoted, and writes the attach batch as its own work dir,
    ``<kb>/_state/work/<batch>-attach/`` (``batch.json`` at ``stage: assembled``,
    ``batch-ops.json``, ``atom-map.json``). The orchestrator then runs
    ``kb_batch.py stage|validate|promote --work <that dir>`` as for any batch.

    Per atom, entries are taken in event-date order (then item order). Refs a
    sibling item created are mapped to their uids through the promote result's
    ``created``. Each atom is read live (``get_atom``): its rev, its sections, its
    cited documents and ``sources``. Then, from that rev:
      - one ``link_document`` per item whose doc_id the atom does not cite yet;
      - one ``update_atom`` holding every new line: a line already in the section
        (whitespace-trimmed) is skipped, so a re-run adds nothing twice; a dated line
        (``- YYYY-MM-DD …``) goes before the first later-dated line that follows
        the section's last line dated on or before it (else at the end), so old
        lines keep their order and a late-arriving note lands in date order; new
        ``sources`` entries are appended; ``updated`` moves to the latest
        event date when the atom carries ``updated`` and it is later.
    A retired atom, an atom of another library and an unmapped ref are reported
    under ``unresolved`` and their entries are left out.

    Exit 0 built (or the attach dir is already promoted: nothing to do) ·
    1 built, but some entries unresolved (listed) · 2 stop (the sub-batch is not
    promoted, or the attach batch is staged on the write layer: discard it first)
    · 3 nothing to attach.

    A stale-rev rejection at promote (another session wrote the atom since build)
    is retried by ``kb_batch.py discard --work <attach dir>`` and ``build`` again:
    build re-reads every atom.

remap
    Rewrites every string in ``--file`` (JSON) that equals a ref the sub-batch
    created to the uid the write layer gave it (``batch.json`` ``promote.created``;
    learning #28: server uids can differ from the refs). For
    ``<work>/kb-edit-followups.json`` and anything else written against refs.
    ``--from-work <dir>`` (repeatable) also uses an earlier sub-batch's
    ``promote.created``: for items carried between sub-batches, whose files name refs
    an earlier sub-batch created. With it, ``--work`` need not be promoted yet (its
    map is used when it is). A source whose promote was recovered without a full map
    (``created_unknown``) is named under ``created_unknown`` with a warning.
    Exit 0 (``replaced`` counts the strings), 2 when the sub-batch (or a
    ``--from-work`` dir) is not promoted.
"""
import argparse
import json
import re
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402
import kbapi  # noqa: E402
import kb_batch as B  # noqa: E402
import kb_validate_ops as V  # noqa: E402

ATTACH_SUFFIX = "-attach"
DATED = re.compile(r"^\s*[-*]\s+\**(\d{4}-\d{2}-\d{2})")
BY = "kb_attach.py"


class Stop(Exception):
    pass


def line_date(line):
    m = DATED.match(line)
    return m.group(1) if m else None


def merge_lines(text, new_lines):
    """``(new_text, added, skipped)``: ``new_lines`` merged into a section's text
    (see the module doc)."""
    lines = text.rstrip("\n").split("\n") if isinstance(text, str) and text.strip() else []
    have = {ln.strip() for ln in lines}
    added = skipped = 0
    for nl in new_lines:
        if nl.strip() in have:
            skipped += 1
            continue
        d = line_date(nl)
        pos = len(lines)
        if d:
            dated = [(i, line_date(ln)) for i, ln in enumerate(lines)]
            dated = [(i, x) for i, x in dated if x]
            le = [i for i, x in dated if x <= d]
            after = le[-1] if le else -1
            later = [i for i, x in dated if x > d and i > after]
            if later:
                pos = later[0]
        lines.insert(pos, nl)
        have.add(nl.strip())
        added += 1
    return "\n".join(lines), added, skipped


def _heading(h):
    h = h.strip()
    return h if h.startswith("## ") else "## " + h


def _sections(atom):
    out = {}
    for row in atom.get("sections") or []:
        if isinstance(row, (list, tuple)) and len(row) >= 2:
            out[_heading(str(row[0]))] = row[1] or ""
        elif isinstance(row, dict):
            out[_heading(str(row.get("heading", "")))] = row.get("text") or ""
    return out


def _kb(args, work):
    if args.kb:
        return Path(args.kb).expanduser()
    return kblib.kb_dir_of_work(work) or kblib.kb_dir()


def _promoted_record(work):
    rec = kblib.read_json(work / "batch.json")
    if not isinstance(rec, dict):
        raise Stop(f"no batch.json in {work}")
    if not B._is_promoted(rec):
        if rec.get("ops_count") == 0 and rec.get("stage") == "assembled":
            return rec, {}          # an attach-only sub-batch: nothing was promoted
        raise Stop(f"the sub-batch is {rec.get('stage')}; attach runs after promote")
    return rec, dict((rec.get("promote") or {}).get("created") or {})


def attach_dir(kb, batch):
    return Path(kb) / kblib.STATE_DIRNAME / kblib.WORK_DIRNAME / (batch + ATTACH_SUFFIX)


def build(args, client):
    work = Path(args.work).expanduser()
    kb = _kb(args, work)
    rec, created = _promoted_record(work)
    data = kblib.read_json(work / B.ATTACH_FILE)
    entries = data.get("entries") if isinstance(data, dict) else None
    if not entries:
        return kblib.EXIT_VACUOUS, {"error": "nothing to attach"}
    adir = attach_dir(kb, work.name)
    old = kblib.read_json(adir / "batch.json")
    if isinstance(old, dict):
        if B._is_promoted(old):
            return kblib.EXIT_OK, {"attach_work": str(adir), "already_promoted": True}
        if B._on_write_layer(old):
            raise Stop(f"the attach batch is {old.get('stage')} on the write layer "
                       f"({old.get('write_batch_id')}); discard it before building again")

    order = {it: n for n, it in enumerate(_uniq(e.get("item") for e in entries))}
    by_uid, unresolved = {}, []
    for e in entries:
        uid = e.get("uid")
        uid = created.get(uid, uid)
        by_uid.setdefault(uid, []).append(e)

    ops, rows, counts = [], [], {"atoms": 0, "links": 0, "lines_added": 0,
                                 "lines_skipped": 0, "sources_added": 0}
    for uid, es in by_uid.items():
        try:
            atom = client.get_atom(uid)
        except kbapi.NotFound:
            unresolved.append({"uid": uid, "items": _uniq(e["item"] for e in es),
                               "why": "not found (an unmapped ref, or an atom that is gone)"})
            continue
        if atom.get("retired"):
            unresolved.append({"uid": uid, "items": _uniq(e["item"] for e in es),
                               "why": "retired"})
            continue
        libs = atom.get("libraries") or []
        es_ok = [e for e in es if not libs or e.get("library") in libs]
        for e in es:
            if e not in es_ok:
                unresolved.append({"uid": uid, "items": [e["item"]],
                                   "why": f"atom is not in library {e.get('library')}"})
        if not es_ok:
            continue
        es_ok.sort(key=lambda e: (_event_date(e, es_ok), order.get(e["item"], 0)))
        rev = atom.get("rev")
        cited = set(atom.get("documents") or [])
        start = len(ops)
        items = _uniq(e["item"] for e in es_ok)
        # citations first, item by item
        for e in es_ok:
            if e.get("op") == "link_document" and e.get("doc_id") not in cited:
                op = {"op": "link_document", "uid": uid, "doc_id": e["doc_id"],
                      "expected_rev": rev, "reason": e.get("reason") or f"ingest {work.name}"}
                if e.get("archive_reason"):
                    op["archive_reason"] = e["archive_reason"]
                ops.append(op)
                cited.add(e["doc_id"])
                rev += 1
                counts["links"] += 1
        # one update with every new line
        secs = _sections(atom)
        patch_secs, latest = {}, None
        fields = atom.get("fields") or {}
        sources = list(fields.get("sources") or [])
        src_added = 0
        for e in es_ok:
            if e.get("op") not in V.LOCAL_OPS:
                continue
            ed = e.get("event_date")
            if ed and (latest is None or ed > latest):
                latest = ed
            for h, lines in (e.get("sections") or {}).items():
                h = _heading(h)
                base = patch_secs.get(h, secs.get(h, ""))
                text, added, skipped = merge_lines(base, lines)
                counts["lines_added"] += added
                counts["lines_skipped"] += skipped
                if added:
                    patch_secs[h] = text
            for s in e.get("sources") or []:
                if s not in sources:
                    sources.append(s)
                    src_added += 1
        patch_fields = {}
        if src_added:
            patch_fields["sources"] = sources
            counts["sources_added"] += src_added
        if (patch_secs or patch_fields) and "updated" in fields and latest \
                and str(fields.get("updated") or "") < latest:
            patch_fields["updated"] = latest
        if patch_secs or patch_fields:
            patch = {}
            if patch_secs:
                patch["sections"] = patch_secs
            if patch_fields:
                patch["fields"] = patch_fields
            ops.append({"op": "update_atom", "uid": uid, "expected_rev": rev, "patch": patch,
                        "reason": f"ingest {work.name} attach: {', '.join(items)}"})
            rev += 1
        if len(ops) > start:
            counts["atoms"] += 1
            first = es_ok[0]
            rows.append({"item": first["item"], "items": items, "raw_path": first.get("raw_path"),
                         "doc_id": first.get("doc_id"), "library": first.get("library"),
                         "status": "ingested", "refs_or_uids": [uid], "ops_file": B.ATTACH_FILE,
                         "ops": [start, len(ops)]})

    adir.mkdir(parents=True, exist_ok=True)
    batch = adir.name
    sha = B.ops_sha256(ops)
    kblib.write_json(adir / "batch-ops.json", {"batch": batch, "assembled_at": kblib.now_iso(),
                                               "ops_sha256": sha, "ops": ops})
    kblib.write_json(adir / "atom-map.json", rows)
    item_rows = []
    for it in (rec.get("items") or []):
        if isinstance(it, dict) and it.get("id") in order:
            item_rows.append({k: it.get(k) for k in ("id", "raw_path", "doc_id", "library")})
    history = (old.get("history") if isinstance(old, dict) else None) or []
    history.append({"at": kblib.now_iso(), "by": BY, "stage": "assembled",
                    "note": f"build: {len(ops)} ops on {counts['atoms']} atoms from "
                            f"{work.name}; unresolved {len(unresolved)}"})
    started = old.get("started_at") if isinstance(old, dict) else None
    new = {"batch": batch, "parent_batch": work.name, "kind": "attach",
           "started_at": started or kblib.now_iso(),
           "stage": "assembled", "write_batch_id": None, "items": item_rows,
           "ops_count": len(ops), "ops_sha256": sha, "ref_errors": [], "rev_chain": [],
           "unresolved": unresolved, "validate": None, "promote": None, "history": history}
    kblib.write_json(adir / "batch.json", new)
    summary = dict(counts, ops=len(ops), attach_work=str(adir), unresolved=unresolved)
    if not ops:
        new["stage"] = "closed"
        kblib.write_json(adir / "batch.json", new)
        return (kblib.EXIT_FAIL if unresolved else kblib.EXIT_VACUOUS), dict(
            summary, error="every line and citation is already on its atom")
    return (kblib.EXIT_FAIL if unresolved else kblib.EXIT_OK), summary


def _event_date(e, es):
    """An entry's event date; a link_document takes its item's append_lines date."""
    if e.get("event_date"):
        return e["event_date"]
    for o in es:
        if o.get("item") == e.get("item") and o.get("event_date"):
            return o["event_date"]
    return ""


def _uniq(seq):
    out = []
    for x in seq:
        if x not in out:
            out.append(x)
    return out


def remap(args):
    work = Path(args.work).expanduser()
    created, unknown = {}, []
    sources = [Path(f).expanduser() for f in getattr(args, "from_work", None) or []]
    for fw in sources:                       # earlier sub-batches: must be promoted
        rec, c = _promoted_record(fw)
        created.update(c)
        if (rec.get("promote") or {}).get("created_unknown"):
            unknown.append(str(fw))
    try:
        rec, c = _promoted_record(work)
    except Stop:
        if not sources:
            raise
        rec, c = None, {}                    # the current sub-batch is not promoted yet
    created.update(c)
    if rec is not None and (rec.get("promote") or {}).get("created_unknown"):
        unknown.append(str(work))
    path = Path(args.file).expanduser()
    data = kblib.read_json(path)
    if data is None:
        raise Stop(f"{path} is missing or not JSON")
    count = [0]

    def walk(x):
        if isinstance(x, str) and x in created and created[x] != x:
            count[0] += 1
            return created[x]
        if isinstance(x, list):
            return [walk(v) for v in x]
        if isinstance(x, dict):
            return {k: walk(v) for k, v in x.items()}
        return x
    new = walk(data)
    if count[0]:
        kblib.write_json(path, new)
    out = {"file": str(path), "replaced": count[0]}
    if sources:
        out["from_work"] = [str(f) for f in sources]
    if unknown:
        out.update(created_unknown=unknown,
                   warning="a recovered promote could not map every created ref; refs "
                           "it missed are left as they are")
    return kblib.EXIT_OK, out


def _parser():
    ap = argparse.ArgumentParser(description="kb-ingest's post-promote attach pass.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("build", "remap"):
        p = sub.add_parser(name)
        p.add_argument("--work", required=True, help="<kb>/_state/work/<batch-id>/")
        p.add_argument("--kb", help="the kb dir (default: derived from --work)")
        p.add_argument("--backend", choices=kbapi.BACKENDS)
        if name == "remap":
            p.add_argument("--file", required=True, help="a JSON file written against refs")
            p.add_argument("--from-work", action="append", default=[], metavar="DIR",
                           help="an earlier sub-batch's work dir whose promote.created maps "
                                "the refs (items carried between sub-batches); repeatable")
    return ap


@kblib.stops_on_config_error
def main(argv=None, client=None):
    args = _parser().parse_args(argv)
    kblib.pin_kb_from_work(args.work)     # #51: --work <kb>/_state/work/<id> pins the root
    summary = {"subcommand": args.cmd, "batch": Path(args.work).name}
    try:
        if args.cmd == "remap":
            code, extra = remap(args)
        else:
            if client is None:
                if argv is None:
                    kbapi.reexec_if_needed(args.backend)
                client = kbapi.connect(backend=args.backend)
            code, extra = build(args, client)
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
