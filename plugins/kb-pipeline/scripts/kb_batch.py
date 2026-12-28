#!/usr/bin/env python3
"""
kb_batch.py — join a sub-batch's ops files into ONE write-layer batch and carry it
through stage → validate → promote (or discard). The plugin's only write path.

    kb_batch.py assemble --work <work> [--extra <ops-file>…] [--link-only-to-attach]
                         [--live-titles <json>] [--discard-staged]
    kb_batch.py stage    --work <work> --reason <text> [--kind <kind>]
    kb_batch.py validate --work <work> [--out <work>/gate-report.json]
    kb_batch.py release  --work <work>
    kb_batch.py promote  --work <work>
    kb_batch.py discard  --work <work>
    kb_batch.py status   --work <work>
    common: [--kb <kb>] [--backend <name>]

``<work>`` is ``<kb>/_state/work/<batch-id>/``; its name is the plugin batch id.

assemble
    Reads ``<work>/staging/*.ops.json`` in item-id order (``i001``, ``i002``, …),
    then each ``--extra`` file, then ``staging/dedupe.ops.json`` last. Every file
    gets kb_validate_ops' writer-neutral local checks (the dedupe file, written by
    kb_dedupe.py, gets a ledger-only check). Ops without a ``reason`` take the
    file's. Across the batch: every ref is created once, never used before its
    create, and exists (created here or already in the graph) — ``ref_errors``;
    two items touching one uid or edge id is a ``rev_chain`` conflict, unless both
    are in one author group of ``<work>/groups.json`` (kb_author_groups.py: one
    author wrote them in item order, so the chain is planned; listed as
    ``group_chains``, and a ``state-supersede:`` op in it must be the last op on
    its uid). Items of one group are read in the group's member order
    (``groups.json`` ``items``), not item-id order (learning #40).

    Attach ops (ops-spec §4.28, learning #39): an item's ``append_lines`` and its
    ``link_document`` on the same atom never enter the write batch. They go to
    ``<work>/attach-ops.json`` for ``kb_attach.py`` after promote, so they are no
    ``rev_chain``; with ``--link-only-to-attach`` (or ``link_only_to_attach: true`` in
    ``batch.json``) a ``link_document`` on an atom the file does nothing else to and does
    not create (a twin or one-pager citing the atoms a sibling item or another folder's
    author writes, or an existing hub) goes the same way, with or without ``append_lines``
    (listed in ``batch.json`` ``link_only_routed`` and the summary's ``link_only_routed``); the atom stays in the item's ``refs_or_uids`` (the gatekeeper
    audits the appended lines) and is listed in its ``attach_uids``. Without the flag
    (kb-pipeline 2.2.0, D2) a link-only touch still goes there when items of two or more
    author groups touch that uid (``link_only_routed`` rows carry ``why: cross-group``; with
    the flag ``why: flag``); a link inside its own group's planned chain, or in a file that
    also adds an edge, event or outcome on the uid, stays (REV COUNTING). Writes
    ``<work>/batch-ops.json``, ``<work>/attach-ops.json`` and
    ``<work>/atom-map.json``. Exit 1 on any error, 3 when there is nothing to
    assemble.

    Also (kb-pipeline 2.2.0): ``near_duplicates`` (D1, report only, never failing, shown at
    Checkpoint 2 like ``possible_duplicates``): pairs of new atoms of one library from
    different items whose title or an alias read as one subject (``near_duplicate_why``:
    same name after normalising; one name's 3+ words a run inside the other's; word-set
    Jaccard >= 0.8), and new atoms that read as a live atom (``search(title)`` in the
    create's library, or the rows of ``--live-titles``); rows ``{refs, items, categories,
    why, names, against: batch|graph}``. Retire order (D6): ``ref_errors`` kinds
    ``edge_to_retired`` (another item adds an edge to or from an atom this batch retires)
    and ``incoming_not_removed`` (the retired atom's incoming edge, read with ``get_atom``,
    from an atom the batch touches, not ``remove_edge``d). ``remove_edge`` / ``update_edge``
    written with ``edge_id`` are sent as ``id``; a file with no raw note may leave out the
    envelope keys kb_validate_ops fills (D5). A batch held on the write layer (staged …
    validated-failed) is refused (exit 2) unless ``--discard-staged``, which discards it
    first and reports ``discarded: {write_batch_id, stage}`` (D3).

stage
    ``stage_batch(ops, reason, kind)``; the write-layer id goes into ``batch.json``
    as ``write_batch_id``, the kind as ``write_kind``. ``--kind`` is the write-layer
    batch kind (``build_status`` reports the last batch per kind): ``ingest``
    (default), ``edit``, ``remediate``, ``resolve`` or ``register``. Idempotent: a batch already staged is not staged twice. Refuses (exit 2) when
    ``batch-ops.json`` changed since assemble (sha check), and (exit 3) an empty
    batch.

validate
    ``validate_batch``; the report goes to ``--out``. Exit 0 ok, 1 not ok, 3 when
    the write layer checked nothing (vacuous, never a pass). Failing ops and gate
    failures are mapped to items through ``atom-map.json``.

release
    After a clean validate: discard the staged copy and set ``stage: reviewing``, so other
    batches can load while the gatekeeper reads this one. Assemble, stage and validate
    again before promote.

promote
    Only after a clean validate and, for an ingest batch, only when ``kb_review.py`` finds
    that every atom has a passing verdict on exactly these ops (else exit 1 with
    ``review_problems``, ``regate_items`` and ``review-report.json``; nothing is written
    and the batch stays validated). ``promote_batch`` is all or nothing: a rejection
    (stale ``expected_rev`` or any failing check) changes nothing and leaves the
    batch staged at ``validated-failed`` (exit 1). Success writes the result to
    ``batch.json`` and the close record ``<kb>/_state/batches/<batch>.json``.
    Re-running on a promoted batch is a no-op (exit 0). Crash safety:
    ``batch.json`` says ``promoting`` before the call; a re-run that finds it
    asks the write layer whether the batch is still staged (retry), or looks for
    revisions / ledger rows carrying the write-layer batch id (record it as
    promoted); with neither it stops at ``promote-unknown`` (exit 2). A recovered
    promote rebuilds ``promote.created`` ({ref: uid}) from the graph (learning #28:
    the ref's own history, else the op's documents' FED rows of this write batch
    matched by title, category and library); refs it cannot map set
    ``promote.created_unknown: true`` and ``created_missing``, with a warning on
    stderr and in the summary, never a silent ``{}``.

discard
    ``discard_batch`` for a staged batch; ``write_batch_id`` back to null (the old
    id goes into ``history``) and ``stage`` back to ``authoring``. A promoted
    batch cannot be discarded.

status
    Prints ``batch.json`` as the summary line. Exit 2 when there is none.

The shape of ``batch.json`` (the keys this script writes and its stage values),
of ``atom-map.json`` and of the close record is documented in ONE place:
``skills/kb-ingest/references/batch-record.md``. This script follows it; it
re-reads ``batch.json`` before every write and changes only its own keys. A
subcommand the current stage does not allow exits 2 and changes nothing but the
history.
"""
import argparse
import copy
import hashlib
import json
import re
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402
import kbapi  # noqa: E402
import kb_tuning  # noqa: E402
import kb_validate_ops as V  # noqa: E402
import kb_review  # noqa: E402

ATTACH_FILE = "attach-ops.json"
DEDUPE_FILE = "dedupe.ops.json"
DEDUPE_ITEM = "dedupe"
OPS_SUFFIX = ".ops.json"
GROUPS_FILE = "groups.json"
STATE_SUPERSEDE = "state-supersede:"
BY = "kb_batch.py"

# Every stage value this script writes (batch-record.md "stage values").
WRITTEN_STAGES = ("assembled", "assemble-failed", "staging", "staged", "validated",
                  "validated-failed", "promoting", "promoted", "promote-unknown",
                  "authoring", "reviewing")
# Stages in which a batch is held on the write layer (checkpoint-2 is the
# orchestrator's, set on a validated batch).
STAGED_STAGES = ("staged", "validated", "validated-failed", "checkpoint-2")
CRASH_STAGES = ("staging", "promoting", "promote-unknown")
DONE_STAGES = ("promoted", "closed")
# Stages a discard returns to authoring (the orchestrator's earlier stages stay).
DISCARDABLE_STAGES = ("assembled", "assemble-failed", "staging", "authoring",
                      "reviewing") + STAGED_STAGES
PROMOTABLE_STAGES = ("validated", "checkpoint-2")
# Off the write layer while the gatekeeper reads it (``release``). Not in
# ``INFLIGHT_STAGES``: other batches may stage and promote meanwhile.
REVIEW_STAGE = "reviewing"

# Keys of batch.json this script owns (batch-record.md "Writer" column).
OWN_KEYS = ("stage", "write_batch_id", "write_kind", "reason", "staged_at", "ops_count", "ops_sha256",
            "ref_errors", "rev_chain", "group_chains", "reauthor", "file_errors",
            "possible_duplicates", "near_duplicates", "type_proposals", "link_only_routed", "validate",
            "promote")

GLOBAL_REF_CODES = ("ref_before_create", "ref_created_twice")
REF_FIELDS = {"uid": V.UID_READ_OPS + tuple(V.LOCAL_OPS), "from": ("add_edge",), "to": ("add_edge",),
              "other_uid_or_doc": ("mark_contradiction",)}
REF_SHAPE = re.compile(r"^kb:[a-z0-9]+(?:-[a-z0-9]+)*/[a-z0-9]+(?:-[a-z0-9]+)*$")


class Refused(Exception):
    """A subcommand the batch's state does not allow (or a stop condition)."""

    def __init__(self, message, code=kblib.EXIT_STOP):
        super().__init__(message)
        self.code = code


def ops_sha256(ops):
    blob = json.dumps(ops, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _item_key(path):
    stem = path.name[:-len(OPS_SUFFIX)]
    m = re.match(r"^i(\d+)$", stem)
    return (0, int(m.group(1)), stem) if m else (1, 0, stem)


def _subjects(op):
    """uids / edge ids an op changes (create refs included)."""
    name = op.get("op")
    out = []
    if name == "create_atom" and isinstance(op.get("ref"), str):
        out.append(op["ref"])
    if V.revises_atom(op) and isinstance(op.get("uid"), str):  # a stage-change add_event revises too
        out.append(op["uid"])
    if name in V.EDGE_TOUCH_OPS and isinstance(op.get("id"), str):
        out.append(op["id"])
    return out


def link_only_targets(ops):
    """uids this file only cites: it has ``link_document`` on them and no other op
    (``append_lines`` apart) and does not create them. Such a touch changes nothing on the
    atom but its document list, so it is attach-pass work, never a write-batch op: the atom
    may be created by a sibling item (or another folder's author) or be an existing hub."""
    created = {op.get("ref") for op in ops
               if isinstance(op, dict) and op.get("op") == "create_atom"}
    linked, other = set(), set()
    for op in ops:
        if not isinstance(op, dict):
            continue
        uid = op.get("uid")
        if op.get("op") in V.ATTACH_COMPANIONS and isinstance(uid, str):
            linked.add(uid)
        elif op.get("op") in V.LOCAL_OPS:
            continue
        else:
            for k in ("uid", "from", "to", "ref"):          # any other op naming the atom
                if isinstance(op.get(k), str):
                    other.add(op[k])
    return {u for u in linked if u not in created and u not in other}


def split_attach(ops, route_link_only=False, extra=()):
    """``(main, attach)``: an item's ops split per ops-spec §4.28. ``attach`` holds
    its ``append_lines`` and the ``link_document`` on the same atoms, in file order.
    With ``route_link_only`` a ``link_document`` on an atom the file does nothing else to
    (see ``link_only_targets``) goes to the attach pass as well, with or without
    ``append_lines``: it is how a twin or one-pager cites the atoms a sibling writes without
    chaining revs with it (Phase 4 waves: the 3a coordinator moved these by hand)."""
    targets = V.append_targets(ops) | set(extra or ())
    if route_link_only:
        targets = targets | link_only_targets(ops)
    main, attach = [], []
    for op in ops:
        if isinstance(op, dict) and op.get("uid") in targets and (
                op.get("op") in V.LOCAL_OPS or op.get("op") in V.ATTACH_COMPANIONS):
            attach.append(op)
        else:
            main.append(op)
    return main, attach


def _group_order(work):
    """item id -> (its group's first member by item id, position in the group)."""
    data = kblib.read_json(Path(work) / GROUPS_FILE)
    groups = data.get("groups") if isinstance(data, dict) else data
    out = {}
    for g in groups if isinstance(groups, list) else []:
        its = [i for i in (g.get("items") or []) if isinstance(i, str)] \
            if isinstance(g, dict) else []
        if len(its) < 2:
            continue
        head = min(its, key=lambda x: _item_key(Path(x + OPS_SUFFIX)))
        for pos, it in enumerate(its):
            out.setdefault(it, (head, pos))
    return out


def _item_groups(work):
    """item id -> gid from ``<work>/groups.json`` (kb_author_groups.py); {} without it."""
    data = kblib.read_json(Path(work) / GROUPS_FILE)
    groups = data.get("groups") if isinstance(data, dict) else data
    out = {}
    for g in groups if isinstance(groups, list) else []:
        if isinstance(g, dict) and isinstance(g.get("gid"), str):
            for it in g.get("items") or []:
                if isinstance(it, str):
                    out.setdefault(it, g["gid"])
    return out


def _is_state_supersede(op):
    return isinstance(op, dict) and op.get("op") == "update_atom" \
        and isinstance(op.get("reason"), str) and op["reason"].startswith(STATE_SUPERSEDE)


def _uniq(seq):
    out = []
    for x in seq:
        if x not in out:
            out.append(x)
    return out


def _dedupe_checks(data):
    """kb_dedupe.py's ledger-only file: record_ledger duplicate ops, library per op."""
    out = []
    for k in sorted(set(data) - V.TOP_KEYS):
        out.append(V._v("unknown_key", f"unknown top-level key {k!r}"))
    ops = data.get("ops")
    if not isinstance(ops, list):
        return out + [V._v("bad_ops", "ops must be a list")]
    for i, op in enumerate(ops):
        if not isinstance(op, dict) or op.get("op") != "record_ledger":
            out.append(V._v("bad_op", "the dedupe file holds record_ledger ops only", i))
            continue
        missing = [a for a in kbapi.OP_REQUIRED["record_ledger"] if a not in op]
        for a in missing:
            out.append(V._v("missing_arg", f"record_ledger needs {a!r}", i))
        if missing:
            continue
        if op["library"] not in kblib.libraries():
            out.append(V._v("bad_library", f"unknown library {op['library']!r}", i))
        if op["status"] != "duplicate" or not V._is_str(op.get("duplicate_of")):
            out.append(V._v("bad_status", "dedupe ops are status duplicate with duplicate_of", i))
        if not (isinstance(op["doc_id"], str) and V.HEX64.match(op["doc_id"])):
            out.append(V._v("bad_doc_id", "doc_id must be a doc_id", i))
        if not V._is_str(op["reason"]):
            out.append(V._v("missing_arg", "record_ledger needs a reason", i))
        for k in sorted(set(op) - {"op", "doc_id", "library", "status", "reason",
                                   "duplicate_of"}):
            out.append(V._v("unknown_arg", f"record_ledger: unknown argument {k!r}", i))
    return out


def type_proposals(all_ops, owners):
    """The batch's ``propose_type`` ops, listed for Checkpoint 2 and the run summary."""
    return [{"item": owners[g], "proposed_type": V.type_slug(op.get("proposed_type")),
             "nearest": op.get("nearest"), "section": op.get("section"),
             "example": op.get("example"), "why": op.get("why")}
            for g, op in enumerate(all_ops)
            if isinstance(op, dict) and op.get("op") == "propose_type"]


def batch_counts(ops):
    """The close record's ``counts``, from the assembled ops."""
    c = {"ops": len(ops), "atoms_created": 0, "atoms_updated": 0, "edges_added": 0,
         "documents_linked": 0, "transitions": 0, "stages": 0, "contradictions": 0,
         "ledger_rows": {}}
    updated, docs = set(), set()
    for op in ops:
        if not isinstance(op, dict):
            continue
        name = op.get("op")
        if name == "create_atom":
            c["atoms_created"] += 1
            docs.update(d for d in op.get("documents") or [] if isinstance(d, str))
        elif name == "update_atom":
            if isinstance(op.get("uid"), str):
                updated.add(op["uid"])
            docs.update(d for d in op.get("documents") or [] if isinstance(d, str))
        elif name == "add_edge":
            c["edges_added"] += 1
        elif name == "link_document" and isinstance(op.get("doc_id"), str):
            docs.add(op["doc_id"])
        elif name == "transition_status":
            c["transitions"] += 1
        elif name == "set_stage":
            c["stages"] += 1
        elif name == "mark_contradiction":
            c["contradictions"] += 1
        elif name == "record_ledger":
            st = str(op.get("status"))
            c["ledger_rows"][st] = c["ledger_rows"].get(st, 0) + 1
    c["atoms_updated"] = len(updated)
    c["documents_linked"] = len(docs)
    return c


# --------------------------------------------------------------------- context

class Ctx:
    def __init__(self, args, client, argv):
        self.args = args
        self._client = client
        self._argv = argv
        self.work = Path(args.work).expanduser()
        self.batch = self.work.name
        self.staging = self.work / "staging"
        self.batch_ops = self.work / "batch-ops.json"
        self.atom_map = self.work / "atom-map.json"
        self.record_path = self.work / "batch.json"
        self.kb = self._kb_dir()
        self.rec = kblib.read_json(self.record_path)
        self.items_touched = False
        self.created_record = False

    def _kb_dir(self):
        if self.args.kb:
            return Path(self.args.kb).expanduser()
        return kblib.kb_dir_of_work(self.work) or kblib.kb_dir()

    def client(self):
        if self._client is None:
            if self._argv is None:
                kbapi.reexec_if_needed(self.args.backend)
            self._client = kbapi.connect(backend=self.args.backend)
        return self._client

    def need_record(self):
        if self.rec is None:
            raise Refused(f"no batch.json in {self.work}; run assemble first")
        return self.rec

    def flush(self, history=None):
        """Write this script's keys into a fresh read of batch.json (the
        orchestrator's keys stay as the file has them), plus one history row."""
        if self.rec is None:
            return
        fresh = kblib.read_json(self.record_path)
        if not isinstance(fresh, dict) or self.created_record:
            fresh = dict(self.rec)
        for k in OWN_KEYS:
            if k in self.rec:
                fresh[k] = self.rec[k]
        if self.items_touched:
            fresh["items"] = self.rec.get("items", [])
        fresh.setdefault("history", [])
        if history:
            fresh["history"].append(history)
        self.rec = fresh
        self.created_record = False
        kblib.write_json(self.record_path, fresh)

    def save(self, sub, before, code, note=None):
        if self.rec is None:
            return
        entry = {"at": kblib.now_iso(), "by": BY, "stage": self.rec.get("stage"),
                 "note": note or f"{sub}: exit {code}", "subcommand": sub, "from": before,
                 "exit": code}
        self.flush(entry)

    def rel(self, p):
        try:
            return str(Path(p).resolve().relative_to(self.work.resolve()))
        except ValueError:
            return str(p)

    def load_ops(self):
        data = kblib.read_json(self.batch_ops)
        if not isinstance(data, dict) or not isinstance(data.get("ops"), list):
            raise Refused(f"{self.batch_ops} is missing or malformed; re-run assemble")
        ops = data["ops"]
        if ops_sha256(ops) != self.rec.get("ops_sha256"):
            raise Refused(f"{self.batch_ops} changed since assemble; discard and re-assemble")
        return ops

    def load_map(self):
        rows = kblib.read_json(self.atom_map)
        return rows if isinstance(rows, list) else []


def item_for(rows, index=None, subject=None):
    """Map an op index (or, failing that, a uid / ref / edge id) to its item id
    through ``atom-map.json`` rows."""
    if isinstance(index, int):
        for r in rows:
            a, b = (r.get("ops") or [0, 0])[:2]
            if a <= index < b:
                return r.get("item")
    if isinstance(subject, str):
        for r in rows:
            if subject in (r.get("refs_or_uids") or []):
                return r.get("item")
    return None


def _new_record(batch):
    return {"batch": batch, "started_at": kblib.now_iso(), "stage": None,
            "write_batch_id": None, "items": [], "ref_errors": [], "rev_chain": [],
            "validate": None, "promote": None, "history": []}


def _on_write_layer(rec):
    st = rec.get("stage")
    return st in CRASH_STAGES or (st in STAGED_STAGES and bool(rec.get("write_batch_id")))


def _is_promoted(rec):
    return rec.get("stage") in DONE_STAGES or \
        (rec.get("promote") or {}).get("status") == "promoted"


# -------------------------------------------------------------------- size split

def _ref_slug(v):
    """The slug of ``kb:<category>/<slug>`` or ``ent:<kind>/<slug>``, else None."""
    if isinstance(v, str) and v.startswith(("kb:", "ent:")) and "/" in v:
        return v.split("/", 1)[1]
    return None


def split_parts(all_ops, owners, attach_ops, attach_owners, limit):
    """Item ids in parts of at most ``limit`` write ops, each part independent of the
    others so it can be staged, validated and promoted as its own batch. Items stay
    together when one points at a ref another creates (attach-pass ops included), when
    two revise one atom (an ``expected_rev`` chain), when one retires an atom another
    touches, or when one attaches a facet to the Entity another's create makes. A set
    of tied items larger than ``limit`` is a part of its own. Returns
    ``[{items, ops}]`` in item order; the dedupe ops count in the first part."""
    items = _uniq(o for o in owners if o != DEDUPE_ITEM)
    parent = {i: i for i in items}
    for i in attach_owners:
        parent.setdefault(i, i)

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    pairs = [(op, o) for op, o in zip(list(all_ops) + list(attach_ops),
                                      list(owners) + list(attach_owners))
             if isinstance(op, dict) and o != DEDUPE_ITEM]
    creator, by_slug = {}, {}
    for op, o in pairs:
        if op.get("op") == "create_atom" and isinstance(op.get("ref"), str):
            creator.setdefault(op["ref"], o)
            by_slug.setdefault(_ref_slug(op["ref"]), o)
    revises, retired, touched = {}, set(), {}
    for op, o in pairs:
        values = []
        for v in op.values():
            values.extend(v if isinstance(v, list) else [v])
        for v in values:
            if isinstance(v, str):
                if v in creator:
                    union(creator[v], o)
                touched.setdefault(v, []).append(o)
        if op.get("expected_rev") is not None and isinstance(op.get("uid"), str):
            revises.setdefault(op["uid"], []).append(o)
        if op.get("op") == "retire_atom" and isinstance(op.get("uid"), str):
            retired.add(op["uid"])
        if op.get("op") == "attach_facet" and _ref_slug(op.get("eid")) in by_slug:
            union(by_slug[_ref_slug(op["eid"])], o)
    for group in list(revises.values()) + [touched.get(u, []) for u in retired]:
        for o in group[1:]:
            union(group[0], o)

    count = {}
    for o in owners:
        if o != DEDUPE_ITEM:
            count[o] = count.get(o, 0) + 1
    tied = {}
    for i in sorted(parent, key=lambda x: _item_key(Path(x + OPS_SUFFIX))):
        tied.setdefault(find(i), []).append(i)
    parts = []
    spare = sum(1 for o in owners if o == DEDUPE_ITEM)
    for group in tied.values():
        n = sum(count.get(i, 0) for i in group)
        home = next((p for p in parts if p["ops"] + n <= limit), None)
        if home is None:
            home = {"items": [], "ops": 0 if parts else spare}
            parts.append(home)
        home["items"] += group
        home["ops"] += n
    return parts


def _write_limit(ctx, rec):
    """The op limit of one write batch for an ingest sub-batch, else 0 (no limit: only a
    sub-batch with authored items can be split)."""
    if not any(isinstance(r, dict) and r.get("route") == "author"
               for r in rec.get("items") or []):
        return 0
    flag = getattr(ctx.args, "max_ops", None)
    return int(flag if flag is not None else kb_tuning.concurrency()["max_write_ops"])


# -------------------------------------------------------------------- assemble

def _missing_refs(ctx, all_ops, owners, creates):
    """Ref-shaped values used but created nowhere in the batch and absent from
    the graph. Returns ``(errors, skipped_reason)``."""
    users = {}
    for g, op in enumerate(all_ops):
        if not isinstance(op, dict):
            continue
        for field, names in REF_FIELDS.items():
            val = op.get(field)
            if op.get("op") in names and isinstance(val, str) and REF_SHAPE.match(val) \
                    and val not in creates:
                users.setdefault(val, [])
                if owners[g] not in users[val]:
                    users[val].append(owners[g])
    if not users:
        return [], None
    try:
        client = ctx.client()
    except (kblib.KblibError, NotImplementedError, kbapi.KbapiError) as e:
        return [], f"graph not reachable, missing-ref check skipped: {e}"
    errors = []
    for ref, its in users.items():
        try:
            client.get_atom(ref)
        except kbapi.NotFound:
            errors.append({"ref": ref, "kind": "missing", "items": its})
        except (NotImplementedError, kbapi.KbapiError) as e:
            return errors, f"graph not reachable, missing-ref check incomplete: {e}"
    return errors, None


IDENTITY_CATEGORIES = ("client", "person", "competitor", "product", "service", "practice")


def _norm_name(s):
    """The identity gate's normalisation: lowercase, runs outside [a-z0-9] -> one space."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(s).lower()).split())


def _alias_collisions(ctx, all_ops, owners):
    """Learning #25: a new identity atom's title or alias that another identity atom of
    the same category already carries (a bare first name such as "Vivek"), or that two
    creates of this batch share, fails the write layer's identity gate at validate.
    Caught here, it costs a re-author instead of a stage/validate/discard cycle.
    Returns ``(errors, skipped_reason)``."""
    names, errors = {}, []
    attached = {op.get("uid"): op.get("eid") for op in all_ops
                if isinstance(op, dict) and op.get("op") == "attach_facet"}
    for g, op in enumerate(all_ops):
        if not (isinstance(op, dict) and op.get("op") == "create_atom"
                and op.get("category") in IDENTITY_CATEGORIES
                and isinstance(op.get("fields"), dict)):
            continue
        f = op["fields"]
        for n in [f.get("title")] + list(f.get("aliases") or []):
            if isinstance(n, str) and _norm_name(n):
                names.setdefault((op.get("library"), op["category"], _norm_name(n)),
                                 []).append((owners[g], op.get("ref"), n))
    for (lib, cat, key), hits in names.items():
        refs = _uniq(h[1] for h in hits)
        if len(refs) > 1:
            errors.append({"ref": refs[0], "kind": "alias_collision", "alias": hits[0][2],
                           "items": _uniq(h[0] for h in hits),
                           "with": refs[1:], "why": "two new atoms share this name"})
    if not names:
        return errors, None
    try:
        client = ctx.client()
        for (lib, cat, key), hits in names.items():
            own = {h[1] for h in hits}
            eids = {attached.get(r) for r in own} - {None}
            found = [r for r in client.resolve_alias(hits[0][2], libraries=[lib]) or []
                     if r.get("category") == cat and r.get("uid") not in own
                     and r.get("eid") not in eids]
            if found:
                errors.append({"ref": hits[0][1], "kind": "alias_collision",
                               "alias": hits[0][2], "items": _uniq(h[0] for h in hits),
                               "with": [r.get("uid") for r in found],
                               "why": "an existing atom already carries this name: drop the "
                                      "alias (a bare first name never goes in aliases when "
                                      "another person has it) or resolve to that Entity"})
    except (kblib.KblibError, NotImplementedError, kbapi.KbapiError) as e:
        return errors, f"graph not reachable, alias check skipped: {e}"
    return errors, None


DUP_CATEGORIES = ("meeting",)


def _duplicate_meetings(all_ops, owners):
    """Learning #38: two items' new meetings (same library and date) that share an edge
    target may be one event seen through several notes. Reported, never failing."""
    made = {}
    for g, op in enumerate(all_ops):
        if isinstance(op, dict) and op.get("op") == "create_atom" \
                and op.get("category") in DUP_CATEGORIES and isinstance(op.get("ref"), str):
            f = op.get("fields") if isinstance(op.get("fields"), dict) else {}
            made[op["ref"]] = {"item": owners[g], "library": op.get("library"),
                               "date": f.get("date"), "category": op.get("category"),
                               "targets": set()}
    for op in all_ops:
        if isinstance(op, dict) and op.get("op") == "add_edge":
            a, b = op.get("from"), op.get("to")
            if a in made and isinstance(b, str):
                made[a]["targets"].add(b)
            if b in made and isinstance(a, str):
                made[b]["targets"].add(a)
    out, refs = [], sorted(made)
    for x, r1 in enumerate(refs):
        for r2 in refs[x + 1:]:
            m1, m2 = made[r1], made[r2]
            if m1["item"] == m2["item"] or m1["library"] != m2["library"] \
                    or m1["category"] != m2["category"] or not m1["date"] \
                    or m1["date"] != m2["date"]:
                continue
            shared = sorted((m1["targets"] & m2["targets"]) - {r1, r2})
            if shared:
                out.append({"refs": [r1, r2], "items": [m1["item"], m2["item"]],
                            "date": m1["date"], "shared": shared})
    return out


NEAR_DUP_JACCARD = 0.8        # token Jaccard at or above this is a near duplicate
NEAR_DUP_MIN_WORDS = 3        # a name inside another counts from this many words
NEAR_DUP_STOP = frozenset(("a", "an", "the", "of", "and", "for", "to", "in", "on", "with",
                           "by", "at", "from"))
NEAR_DUP_LIVE_LIMIT = 10
# a new case study named after its client is no duplicate of the client: a pair with exactly
# one side in these (identity) categories is never reported
# (parties only: a product and a capability of one name ARE the 3a duplicate case)
NEAR_DUP_NAME_CATEGORIES = frozenset(("client", "person", "organisation", "competitor"))


def _mixed_identity(c1, c2):
    return (c1 in NEAR_DUP_NAME_CATEGORIES) != (c2 in NEAR_DUP_NAME_CATEGORIES)


def _name_words(s):
    return _norm_name(s).split()


def near_duplicate_why(a, b):
    """Why two names read as one subject (proposal D1), or None. Deterministic, strongest
    first: ``same-name`` (equal after the identity gate's normalisation), ``contained``
    (one name's words, at least ``NEAR_DUP_MIN_WORDS``, a contiguous run inside the
    other's), ``token-overlap`` (Jaccard of the word sets without stop words at least
    ``NEAR_DUP_JACCARD``, two words or more on each side)."""
    wa, wb = _name_words(a), _name_words(b)
    if not wa or not wb:
        return None
    if wa == wb:
        return "same-name"
    short, long_ = (wa, wb) if len(wa) <= len(wb) else (wb, wa)
    if len(short) >= NEAR_DUP_MIN_WORDS and any(
            long_[k:k + len(short)] == short for k in range(len(long_) - len(short) + 1)):
        return "contained"
    ta, tb = set(wa) - NEAR_DUP_STOP, set(wb) - NEAR_DUP_STOP
    if len(ta) >= 2 and len(tb) >= 2 and len(ta & tb) / len(ta | tb) >= NEAR_DUP_JACCARD:
        return "token-overlap"
    return None


_WHY_RANK = {"same-name": 0, "contained": 1, "token-overlap": 2}


def _best_why(names_a, names_b):
    best = None
    for x in names_a:
        for y in names_b:
            w = near_duplicate_why(x, y)
            if w and (best is None or _WHY_RANK[w] < _WHY_RANK[best[0]]):
                best = (w, x, y)
    return best


def _create_names(op):
    f = op.get("fields") if isinstance(op.get("fields"), dict) else {}
    out = []
    for n in [f.get("title")] + list(f.get("aliases") or []):
        if isinstance(n, str) and _norm_name(n) and n not in out:
            out.append(n)
    return out


def _load_live_titles(path):
    """``--live-titles``: ``[{uid, library, category?, title, aliases?}]`` or
    ``{uid: {library, title, aliases}}``. Returns the row list."""
    data = kblib.read_json(Path(path).expanduser())
    rows = []
    if isinstance(data, dict):
        data = [dict(v, uid=k) for k, v in data.items() if isinstance(v, dict)]
    for r in data if isinstance(data, list) else []:
        if isinstance(r, dict) and isinstance(r.get("uid"), str):
            rows.append(r)
    return rows


def near_duplicates(ctx, all_ops, owners, live_rows=None, read_graph=True):
    """Proposal D1 (3a b.11, b.17): new atoms of one library whose title or an alias reads
    as another new atom's (two items creating one subject under two slugs) or as a live
    atom's. Report only, never failing (like ``possible_duplicates``); Checkpoint 2 shows
    them. Pairs of one item are left out (its author chose both). Against the graph: the
    ``--live-titles`` rows, else ``search(title)`` in the create's library through the
    assemble client. Returns ``(rows, skipped_reason)``."""
    made = []
    for g, op in enumerate(all_ops):
        if isinstance(op, dict) and op.get("op") == "create_atom" \
                and isinstance(op.get("ref"), str):
            names = _create_names(op)
            if names:
                made.append({"ref": op["ref"], "item": owners[g], "library": op.get("library"),
                             "category": op.get("category"), "names": names})
    out = []
    for x, a in enumerate(made):
        for b in made[x + 1:]:
            if a["ref"] == b["ref"] or a["item"] == b["item"] or a["library"] != b["library"] \
                    or _mixed_identity(a["category"], b["category"]):
                continue
            best = _best_why(a["names"], b["names"])
            if best:
                out.append({"refs": [a["ref"], b["ref"]], "items": [a["item"], b["item"]],
                            "categories": [a["category"], b["category"]],
                            "why": best[0], "names": [best[1], best[2]], "against": "batch"})
    refs = {m["ref"] for m in made}
    skipped = None
    if live_rows is None and read_graph and made:
        try:
            client = ctx.client()
            live_rows = []
            seen = set()
            for m in made:
                res = client.search(m["names"][0], libraries=[m["library"]],
                                    limit=NEAR_DUP_LIVE_LIMIT)
                hits = res.get("items") if isinstance(res, dict) else res
                for h in hits or []:
                    if isinstance(h, dict) and h.get("uid") not in seen \
                            and not h.get("retired"):
                        seen.add(h.get("uid"))
                        live_rows.append(dict(h, library=m["library"]))
        except (kblib.KblibError, NotImplementedError, kbapi.KbapiError) as e:
            live_rows, skipped = None, f"graph not reachable, live near-duplicate check skipped: {e}"
    for m in made:
        for r in live_rows or []:
            libs = r.get("libraries") or [r.get("library")]
            if r.get("uid") in refs or m["library"] not in libs \
                    or _mixed_identity(m["category"], r.get("category")):
                continue
            names = [n for n in [r.get("title")] + list(r.get("aliases") or [])
                     if isinstance(n, str)]
            best = _best_why(m["names"], names)
            if best:
                out.append({"refs": [m["ref"], r["uid"]], "items": [m["item"], None],
                            "categories": [m["category"], r.get("category")],
                            "why": best[0], "names": [best[1], best[2]], "against": "graph"})
    out.sort(key=lambda d: (_WHY_RANK[d["why"]], d["refs"]))
    return out, skipped


def retire_conflicts(ctx, all_ops, owners):
    """Proposal D6 (5a-2 R30): a retire in this batch must come after every edge into the
    atom is re-pointed. Errors (``ref_errors`` rows): an ``add_edge`` to or from an atom
    this batch retires (``edge_to_retired``), and an incoming edge of the retired atom
    whose source the batch touches (revises it, or adds an edge from it) and does not
    ``remove_edge`` by id (``incoming_not_removed``: the write layer's reconciliation gate
    fails on exactly that). The incoming edges are read with ``get_atom``. Returns
    ``(errors, skipped_reason)``."""
    retired = {}
    for g, op in enumerate(all_ops):
        if isinstance(op, dict) and op.get("op") == "retire_atom" \
                and isinstance(op.get("uid"), str):
            retired.setdefault(op["uid"], owners[g])
    if not retired:
        return [], None
    errors, removed, touched = [], set(), set()
    for g, op in enumerate(all_ops):
        if not isinstance(op, dict):
            continue
        name = op.get("op")
        if name == "remove_edge":
            removed.add(op.get("id") or op.get("edge_id"))
        if name == "add_edge":
            touched.update((op.get("from"), op.get("to")))
            for end in ("from", "to"):        # one file's own case is a file error
                if op.get(end) in retired and owners[g] != retired[op[end]]:
                    errors.append({"ref": op[end], "kind": "edge_to_retired",
                                   "items": _uniq([owners[g], retired[op[end]]]),
                                   "why": "this batch retires the atom: point the edge at the "
                                          "keeper instead"})
        elif V.revises_atom(op) and isinstance(op.get("uid"), str):
            touched.add(op["uid"])
    try:
        client = ctx.client()
        for uid, item in retired.items():
            try:
                atom = client.get_atom(uid)
            except kbapi.NotFound:
                continue                    # a missing atom is _missing_refs' finding
            left = []
            for e in atom.get("edges") or []:
                if not isinstance(e, dict) or e.get("direction") not in ("in", "incoming"):
                    continue
                other = e.get("uid") or e.get("other") or e.get("from")
                if e.get("id") not in removed and other in touched:
                    left.append({"id": e.get("id"), "from": other, "type": e.get("type")})
            if left:
                errors.append({"ref": uid, "kind": "incoming_not_removed", "items": [item],
                               "edges": left,
                               "why": "re-point each incoming edge, remove_edge the old one by "
                                      "its id, then retire (the reconciliation gate fails on an "
                                      "edge from a touched atom onto a retired one)"})
    except (kblib.KblibError, NotImplementedError, kbapi.KbapiError) as e:
        return errors, f"graph not reachable, retire check incomplete: {e}"
    return errors, None


def _normalise_edge_ids(ops):
    """``remove_edge`` / ``update_edge`` may name the edge ``edge_id`` (the write layer's own
    argument name); the batch sends ``id`` (kbapi maps it back)."""
    for op in ops:
        if isinstance(op, dict) and op.get("op") in V.EDGE_TOUCH_OPS \
                and "edge_id" in op and "id" not in op:
            op["id"] = op.pop("edge_id")
    return ops


def cross_item_link_only(loaded, group_of):
    """Proposal D2 (3a b.20): ``{item: {uid}}`` link-only touches that go to the attach pass
    by default: a ``link_document`` on a uid the file only cites (``link_only_targets``) when
    items of two or more author groups touch that uid. Touches are every ``_subjects`` uid of
    the main ops (after the always-on append split) plus the link-only uids themselves. Kept
    in the main batch: a file that also adds an edge, event or outcome on the uid (it is not
    link-only: REV COUNTING, ops-spec §4.28), and a link inside its own group's planned chain
    (another item of the same group changes the uid: that author counted the link's bump)."""
    touch, lo = {}, {}
    for item, ops in loaded:
        own = link_only_targets(ops)
        lo[item] = own
        main, _ = split_attach(ops, False)
        for s in {s for op in main if isinstance(op, dict) for s in _subjects(op)} | own:
            touch.setdefault(s, {})[item] = "link" if s in own else "change"
    out = {}
    for item, own in lo.items():
        mine = group_of.get(item)
        for uid in own:
            its = touch.get(uid) or {}
            groups = {group_of.get(i) or ("item", i) for i in its}
            if len(its) < 2 or len(groups) < 2:
                continue
            if mine is not None and any(k == "change" and group_of.get(j) == mine
                                        for j, k in its.items() if j != item):
                continue
            out.setdefault(item, set()).add(uid)
    return out


def cmd_assemble(ctx):
    rec = ctx.rec
    if rec is not None and _is_promoted(rec):
        raise Refused("batch is already promoted; start a new work dir")
    discarded = None
    if rec is not None and _on_write_layer(rec):
        st = rec.get("stage")
        if not (getattr(ctx.args, "discard_staged", False) and st in STAGED_STAGES):
            raise Refused(f"batch is {st} on the write layer ({rec.get('write_batch_id')}); "
                          f"discard it before re-assembling (kb_batch.py discard, or assemble "
                          f"--discard-staged)")
        _, out = cmd_discard(ctx)       # D3: a validated-failed (or held) batch goes first
        discarded = {"write_batch_id": out.get("write_batch_id"), "stage": st}
        ctx.flush({"at": kblib.now_iso(), "by": BY, "stage": "authoring", "subcommand": "assemble",
                   "from": st, "note": f"assemble --discard-staged: discarded write-layer batch "
                                       f"{out.get('write_batch_id')} (was {st}) before "
                                       f"re-assembling"})
        rec = ctx.rec
    if rec is None:
        ctx.rec = rec = _new_record(ctx.batch)
        ctx.created_record = True

    files = []
    if ctx.staging.is_dir():
        order = _group_order(ctx.work)

        def _key(p):
            stem = p.name[:-len(OPS_SUFFIX)]
            head, pos = order.get(stem, (stem, 0))
            return (_item_key(Path(head + OPS_SUFFIX)), pos)
        files = sorted((p for p in ctx.staging.glob("*" + OPS_SUFFIX)
                        if p.is_file() and p.name != DEDUPE_FILE), key=_key)
    files += [Path(x).expanduser() for x in (ctx.args.extra or [])]
    dedupe = ctx.staging / DEDUPE_FILE
    if dedupe.is_file():
        files.append(dedupe)

    all_ops, owners, rows, file_errors = [], [], [], []
    attach_rows, attach_ops, attach_owners = [], [], []
    route_lo = bool(getattr(ctx.args, "link_only_to_attach", False)
                    or (rec.get("link_only_to_attach") if isinstance(rec, dict) else False))
    routed = []                                   # link-only touches moved to the attach pass
    group_of = _item_groups(ctx.work)
    loaded = []                                   # (path, is_dedupe, item_id, data, err)
    for path in files:
        is_dedupe = path.name == DEDUPE_FILE and path.parent == ctx.staging
        item_id = DEDUPE_ITEM if is_dedupe else path.name[:-len(OPS_SUFFIX)] \
            if path.name.endswith(OPS_SUFFIX) else path.stem
        data, err = V.load_ops_file(path)
        if not err and not is_dedupe:
            data = V.with_envelope_defaults(data)
            if isinstance(data.get("ops"), list):
                _normalise_edge_ids(data["ops"])
        loaded.append((path, is_dedupe, item_id, data, err))
    # D2: a link-only touch on a uid that items of two or more author groups touch goes to
    # the attach pass by default (everything link-only with --link-only-to-attach)
    cross_lo = {} if route_lo else cross_item_link_only(
        [(it, d["ops"]) for _, dd, it, d, e in loaded
         if not e and not dd and isinstance(d.get("ops"), list)], group_of)
    for path, is_dedupe, item_id, data, err in loaded:
        if err:
            file_errors.append({"ops_file": ctx.rel(path), "item": item_id,
                                "code": "unparseable", "message": err, "index": None})
            continue
        if is_dedupe:
            viol = _dedupe_checks(data)
        else:
            viol, _ = V.local_checks(data, None, None)
            viol = [v for v in viol if v["code"] not in GLOBAL_REF_CODES]
            raw_ops = data.get("ops") if isinstance(data.get("ops"), list) else []
            lo_uids = link_only_targets(raw_ops) if route_lo else cross_lo.get(item_id, set())
            if lo_uids:
                # a link-only link_document is rev-set by the attach pass: no expected_rev needed
                viol = [v for v in viol if not (
                    v.get("code") == "missing_expected_rev" and isinstance(v.get("index"), int)
                    and 0 <= v["index"] < len(raw_ops) and isinstance(raw_ops[v["index"]], dict)
                    and raw_ops[v["index"]].get("op") in V.ATTACH_COMPANIONS
                    and raw_ops[v["index"]].get("uid") in lo_uids)]
        for v in viol:
            file_errors.append(dict(v, ops_file=ctx.rel(path), item=item_id))
        ops = data.get("ops") if isinstance(data.get("ops"), list) else []
        attach = []
        if not is_dedupe:
            lo = link_only_targets(ops) if route_lo else cross_lo.get(item_id, set())
            ops, attach = split_attach(ops, route_lo, extra=lo)
            for op in attach:
                if isinstance(op, dict) and op.get("op") in V.ATTACH_COMPANIONS \
                        and op.get("uid") in lo:
                    routed.append({"item": item_id, "uid": op.get("uid"),
                                   "doc_id": op.get("doc_id"),
                                   "why": "flag" if route_lo else "cross-group"})
            for op in attach:
                op = copy.deepcopy(op)
                if isinstance(op, dict) and "reason" not in op and V._is_str(data.get("reason")):
                    op["reason"] = data["reason"]
                attach_ops.append(op)
                attach_owners.append(item_id)
                attach_rows.append(dict(op, item=item_id, doc_id=data.get("doc_id"),
                                        library=data.get("library"),
                                        raw_path=data.get("raw_path")))
        start = len(all_ops)
        for op in ops:
            op = copy.deepcopy(op)
            if isinstance(op, dict) and "reason" not in op and V._is_str(data.get("reason")):
                op["reason"] = data["reason"]
            all_ops.append(op)
            owners.append(item_id)
        if is_dedupe:
            for k, op in enumerate(ops):
                op = op if isinstance(op, dict) else {}
                rows.append({"item": item_id, "raw_path": None, "doc_id": op.get("doc_id"),
                             "library": op.get("library"), "status": op.get("status"),
                             "refs_or_uids": [], "ops_file": ctx.rel(path),
                             "ops": [start + k, start + k + 1]})
        else:
            touched = _uniq(s for op in ops if isinstance(op, dict) for s in _subjects(op))
            att = _uniq(op["uid"] for op in attach
                        if isinstance(op, dict) and isinstance(op.get("uid"), str))
            rows.append({"item": item_id, "raw_path": data.get("raw_path"),
                         "doc_id": data.get("doc_id"), "library": data.get("library"),
                         "status": data.get("status"), "refs_or_uids": _uniq(touched + att),
                         "attach_uids": att,
                         "ops_file": ctx.rel(path), "ops": [start, len(all_ops)]})

    # refs across the whole batch, in assembled order
    creates, create_owners = {}, {}
    for g, op in enumerate(all_ops):
        if isinstance(op, dict) and op.get("op") == "create_atom" \
                and isinstance(op.get("ref"), str):
            creates.setdefault(op["ref"], g)
            create_owners.setdefault(op["ref"], []).append(owners[g])
    ref_errors = []
    for ref, its in create_owners.items():
        if len(its) > 1:
            ref_errors.append({"ref": ref, "kind": "collision", "items": _uniq(its)})
    ref_ops, ref_owners = all_ops + attach_ops, owners + attach_owners
    early = {}
    for g, op in enumerate(ref_ops):
        if not isinstance(op, dict):
            continue
        for field, names in REF_FIELDS.items():
            val = op.get(field)
            if op.get("op") in names and isinstance(val, str) and creates.get(val, -1) > g:
                early.setdefault(val, [])
                if ref_owners[g] not in early[val]:
                    early[val].append(ref_owners[g])
    for ref, its in early.items():
        ref_errors.append({"ref": ref, "kind": "before_create", "items": its,
                           "created_by": owners[creates[ref]]})
    missing, missing_skipped = _missing_refs(ctx, ref_ops, ref_owners, creates)
    ref_errors.extend(missing)
    collisions, alias_skipped = _alias_collisions(ctx, all_ops, owners)
    ref_errors.extend(collisions)
    retire_errs, retire_skipped = retire_conflicts(ctx, all_ops, owners)
    ref_errors.extend(retire_errs)

    # rev_chain: two items touching one subject. Items of ONE author group
    # (<work>/groups.json) were written by one author in item order, so their
    # chain is planned: accepted, unless a State supersession proposal on that
    # uid is not the last op on it in the whole chain.
    touch, positions = {}, {}
    for g, op in enumerate(all_ops):
        if isinstance(op, dict):
            for s in _subjects(op):
                lst = touch.setdefault(s, [])
                positions.setdefault(s, []).append(g)
                if owners[g] not in lst:
                    lst.append(owners[g])
    rev_chain, group_chains, reauthor = [], [], []
    for s, its in touch.items():
        if len(its) < 2:
            continue
        gids = _uniq(group_of.get(i) for i in its)
        if len(gids) == 1 and gids[0] is not None:
            last = positions[s][-1]
            early_state = [g for g in positions[s] if g != last and _is_state_supersede(all_ops[g])]
            if not early_state:
                group_chains.append({"uid": s, "items": its, "group": gids[0]})
                continue
            rev_chain.append({"uid": s, "items": its, "reauthor": its[0], "group": gids[0],
                              "why": "state-supersede-not-last"})
            reauthor.extend(its)          # the whole chain goes back to its group author
            continue
        first = group_of.get(its[0])
        later = [i for i in its[1:] if first is None or group_of.get(i) != first]
        rev_chain.append({"uid": s, "items": its, "reauthor": later[0]})
        reauthor.extend(later)
    reauthor = _uniq(reauthor)
    # cascade (learning #24): an item that points at a ref a deferred item creates
    # cannot promote without it, so it is deferred too, to a fixed point
    users = {}
    for g, op in enumerate(ref_ops):
        if not isinstance(op, dict):
            continue
        for field, names in REF_FIELDS.items():
            val = op.get(field)
            if op.get("op") in names and isinstance(val, str) and val in creates \
                    and owners[creates[val]] != ref_owners[g]:
                users.setdefault(val, [])
                if ref_owners[g] not in users[val]:
                    users[val].append(ref_owners[g])
    grew = True
    while grew:
        grew = False
        for ref, its in users.items():
            maker = owners[creates[ref]]
            if maker not in reauthor:
                continue
            for i in its:
                if i not in reauthor:
                    reauthor.append(i)
                    rev_chain.append({"uid": ref, "items": [maker, i], "reauthor": i,
                                      "why": "points-at-deferred-create"})
                    grew = True
    possible_duplicates = _duplicate_meetings(all_ops, owners)
    proposals = type_proposals(all_ops, owners)
    live_file = getattr(ctx.args, "live_titles", None)
    near, near_skipped = near_duplicates(
        ctx, all_ops, owners, live_rows=_load_live_titles(live_file) if live_file else None)

    sha = ops_sha256(all_ops)
    kblib.write_json(ctx.batch_ops, {"batch": ctx.batch, "assembled_at": kblib.now_iso(),
                                     "ops_sha256": sha, "ops": all_ops})
    kblib.write_json(ctx.atom_map, rows)
    kblib.write_json(ctx.work / ATTACH_FILE, {"batch": ctx.batch,
                                              "assembled_at": kblib.now_iso(),
                                              "entries": attach_rows})

    # the orchestrator's item rows: ops_file and status only
    items = rec.setdefault("items", [])
    for r in rows:
        if r["item"] == DEDUPE_ITEM:
            continue
        row = next((it for it in items if isinstance(it, dict) and it.get("id") == r["item"]),
                   None)
        if row is None:
            row = {"id": r["item"], "raw_path": r["raw_path"], "doc_id": r["doc_id"],
                   "library": r["library"]}
            items.append(row)
        row["ops_file"] = r["ops_file"]
        row["status"] = r["status"]
    ctx.items_touched = True

    limit = _write_limit(ctx, rec)
    split = None
    if limit and len(all_ops) > limit:
        parts = split_parts(all_ops, owners, attach_ops, attach_owners, limit)
        if len(parts) > 1:                       # one tied set cannot be cut
            split = {"ops": len(all_ops), "max_ops": limit, "parts": parts}
    failed = bool(file_errors or ref_errors or rev_chain or split)
    prev_validate = rec.get("validate") if isinstance(rec.get("validate"), dict) else None
    rec.update(stage="assemble-failed" if failed else "assembled", write_batch_id=None,
               ops_count=len(all_ops), ops_sha256=sha, ref_errors=ref_errors,
               rev_chain=rev_chain, group_chains=group_chains, reauthor=reauthor,
               file_errors=file_errors, possible_duplicates=possible_duplicates,
               near_duplicates=near, type_proposals=proposals,
               link_only_routed=routed, promote=None, split=split,
               validate=None if prev_validate is None else
               {"ok": None, "report": None, "attempts": prev_validate.get("attempts", 0),
                "checked": None, "failing_items": []})
    summary = {"items": len([r for r in rows if r["item"] != DEDUPE_ITEM]),
               "files": len(files), "ops": len(all_ops), "ref_errors": len(ref_errors),
               "rev_chain": len(rev_chain), "group_chains": len(group_chains),
               "file_errors": len(file_errors), "attach_ops": len(attach_rows),
               "reauthor": reauthor, "possible_duplicates": len(possible_duplicates),
               "near_duplicates": len(near), "type_proposals": len(proposals),
               "link_only_routed": len(routed)}
    if split:
        summary["split"] = split
    elif limit and len(all_ops) > limit:
        summary["over_limit"] = {"ops": len(all_ops), "max_ops": limit,
                                 "note": "the items are tied together and cannot be split; "
                                         "validate may time out"}
    if discarded:
        summary["discarded"] = discarded
    if near_skipped:
        summary["near_duplicate_check"] = near_skipped
    if retire_skipped:
        summary["retire_check"] = retire_skipped
    if missing_skipped:
        summary["missing_check"] = missing_skipped
    if alias_skipped:
        summary["alias_check"] = alias_skipped
    if failed:
        return kblib.EXIT_FAIL, summary
    if not all_ops and not attach_rows:
        return kblib.EXIT_VACUOUS, dict(summary, error="nothing to assemble")
    return kblib.EXIT_OK, summary


# ----------------------------------------------------------------------- stage

INFLIGHT_DAYS = 3
# Learning #85: only a batch that has assembled ops (and may be staging, held or
# promoting them) counts as in flight. A dir at authoring (a discarded plan falls
# back there), triage, packs or assemble-failed has written nothing; when it stages
# later, the guard runs on its side.
INFLIGHT_STAGES = ("assembled", "staging", "promoting", "promote-unknown") + STAGED_STAGES


def inflight_overlap(work, days=INFLIGHT_DAYS):
    """Learning #37: other work dirs (any skill, any session) whose unfinished batch
    touches an atom this batch touches. Staging past one makes one of the two fail at
    promote with stale revs (or, worse, land between the other's reads and writes).
    A dir idle longer than ``days`` is not counted (an abandoned run; kb_doctor lists it).
    Every uid counts, ``kb:`` ones included (learning #85: before, ``kb:`` uids were
    skipped, so atoms created since the cutover were never guarded); only dirs in
    ``INFLIGHT_STAGES`` count."""
    import time
    work = Path(work)
    mine_map = work / "atom-map.json"
    if not mine_map.is_file():
        return []
    def _subjects_of(d):
        try:
            rows = json.loads((d / "atom-map.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return set()
        return {u for r in rows if isinstance(r, dict)
                for u in (r.get("refs_or_uids") or []) + (r.get("attach_uids") or [])
                if isinstance(u, str) and u}
    mine = _subjects_of(work)
    out, now = [], time.time()
    for d in sorted(work.parent.iterdir()) if work.parent.is_dir() else []:
        if d == work or not d.is_dir() or not (d / "batch.json").is_file() \
                or not (d / "atom-map.json").is_file():
            continue
        try:
            rec = json.loads((d / "batch.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if rec.get("stage") not in INFLIGHT_STAGES \
                or now - (d / "batch.json").stat().st_mtime > days * 86400:
            continue
        shared = sorted(mine & _subjects_of(d))
        if shared:
            out.append({"work": d.name, "stage": rec.get("stage"), "uids": shared})
    return out


def cmd_stage(ctx):
    rec = ctx.need_record()
    st = rec.get("stage")
    if st in STAGED_STAGES and rec.get("write_batch_id"):
        return kblib.EXIT_OK, {"write_batch_id": rec["write_batch_id"], "already_staged": True}
    if st not in ("assembled", "staging", REVIEW_STAGE):
        raise Refused(f"cannot stage a batch that is {st}"
                      + ("; fix the errors and re-assemble" if st == "assemble-failed" else ""))
    if not rec.get("ops_count"):
        raise Refused("the batch has no ops; nothing to stage", kblib.EXIT_VACUOUS)
    ops = ctx.load_ops()
    reason = ctx.args.reason
    if not V._is_str(reason):
        raise Refused("stage needs a non-empty --reason", kblib.EXIT_FAIL)
    busy = inflight_overlap(ctx.work)
    if busy and not getattr(ctx.args, "allow_overlap", False):
        raise Refused("another unfinished batch touches the same atoms: "
                      + "; ".join(f"{b['work']} ({b['stage']}): {', '.join(b['uids'][:5])}"
                                  for b in busy)
                      + ". Let it promote or close first, or re-run with --allow-overlap "
                        "once you know it is abandoned", kblib.EXIT_FAIL)
    note = None
    if st == "staging":
        note = ("an earlier stage was interrupted; if build_status lists an orphan staged "
                "batch, discard it on the write layer")
    kind = ctx.args.kind
    # Connect (and so re-exec under kb-graph's python) BEFORE recording "staging": a
    # re-exec after the flush made every first stage look like an interrupted one (D7).
    client = ctx.client()
    rec.update(stage="staging", reason=reason, write_kind=kind)
    ctx.flush()
    try:
        bid = client.stage_batch(ops, reason, kind=kind)
    except BaseException:
        ctx.rec["stage"] = "assembled" if st == "staging" else st
        raise
    ctx.rec.update(stage="staged", write_batch_id=bid, staged_at=kblib.now_iso(),
                   promote=None)
    out = {"write_batch_id": bid, "ops": len(ops), "kind": kind}
    if note:
        out["note"] = note
    return kblib.EXIT_OK, out


# -------------------------------------------------------------------- validate

def cmd_validate(ctx):
    rec = ctx.need_record()
    st = rec.get("stage")
    if st not in STAGED_STAGES or not rec.get("write_batch_id"):
        raise Refused(f"cannot validate a batch that is {st}; stage it first")
    report = ctx.client().validate_batch(rec["write_batch_id"])
    out_path = Path(ctx.args.out).expanduser() if ctx.args.out else ctx.work / "gate-report.json"
    kblib.write_json(out_path, report)
    rows = ctx.load_map()
    op_viol = [r for r in report.get("op_results") or [] if r.get("violations")]
    gate_fail = [g for g in report.get("gates") or [] if g.get("failures")]
    checked = report.get("checked") or 0
    ok = bool(report.get("ok")) and checked > 0
    failing = []
    for r in op_viol:
        failing.append(item_for(rows, r.get("index"), r.get("ref_or_uid")))
    for g in gate_fail:
        for f in g.get("failures") or []:
            failing.append(item_for(rows, f.get("index"),
                                    f.get("uid") or f.get("from") or f.get("id")))
    failing_items = _uniq(it for it in failing if it is not None)
    prev = rec.get("validate") if isinstance(rec.get("validate"), dict) else {}
    rec["validate"] = {"ok": ok, "report": ctx.rel(out_path),
                       "attempts": int(prev.get("attempts") or 0) + 1, "checked": checked,
                       "failing_items": failing_items, "at": kblib.now_iso(),
                       "op_violations": sum(len(r["violations"]) for r in op_viol),
                       "gate_failures": sum(len(g["failures"]) for g in gate_fail)}
    # report-only gates (API v1.1 P7) and op warnings: shown at Checkpoint 2, never failing
    warnings = list(report.get("warnings") or [])
    warn_items = _uniq(it for it in (item_for(rows, w.get("index"), w.get("subject"))
                                     for w in warnings) if it is not None)
    rec["validate"].update(warnings=len(warnings), warning_items=warn_items)
    rec["stage"] = "validated" if ok else "validated-failed"
    if ok and kb_review.review_required(rec):
        rec["validate"]["context"] = kb_review.context(ctx.client(), ctx.work)
    summary = {"ok": ok, "checked": checked, "op_violations": rec["validate"]["op_violations"],
               "gate_failures": rec["validate"]["gate_failures"],
               "failing_items": failing_items, "warnings": len(warnings),
               "out": str(out_path)}
    if checked == 0:
        return kblib.EXIT_VACUOUS, dict(summary, error="the write layer checked nothing")
    return (kblib.EXIT_OK if ok else kblib.EXIT_FAIL), summary


# --------------------------------------------------------------------- promote

def _promoted_evidence(client, ops, wbid):
    """True when a revision or ledger row carries the write-layer batch id."""
    def has_rev(subject):
        try:
            revs = client.history(subject, limit=200)
        except kbapi.KbapiError:
            return False
        return any(r.get("batch_id") == wbid for r in revs or [])

    def has_row(doc_id):
        try:
            rows = client.ledger(doc_id)
        except kbapi.KbapiError:
            return False
        return any(r.get("batch") == wbid for r in rows or [])

    for op in ops:
        if not isinstance(op, dict):
            continue
        for key in ("ref", "uid", "id"):
            if isinstance(op.get(key), str) and has_rev(op[key]):
                return True
        if op.get("op") == "register_document" and isinstance(op.get("doc_id"), str) \
                and has_rev(op["doc_id"]):
            return True
        docs = []
        if op.get("op") in ("record_ledger", "link_document"):
            docs.append(op.get("doc_id"))
        if op.get("op") == "create_atom" and isinstance(op.get("documents"), list):
            docs.extend(op["documents"])
        if any(isinstance(d, str) and has_row(d) for d in docs):
            return True
    return False


def _recover_created(client, ops, wbid, info=None):
    """Rebuild a recovered promote's ``created`` (``{ref: uid}``; learning #28).

    ``info`` is the write layer's ``get_batch`` answer. First choice: its ``result``
    (``promote_batch``'s answer rebuilt from the per-op results the write layer keeps
    on the Batch, #28a): every ``create_atom`` ref it names is taken from it. Without
    a result, a top-level ``created`` map is used whole. Any ref still unmapped
    (no result, or a result keyed by uid because the batch's translation sidecar was
    lost) falls back to the graph, per ``create_atom``: the ref itself when its
    history has a revision of this write batch (a write layer that keeps the proposed
    uid); else the one atom fed by the op's documents in this batch (ledger FED rows),
    created in this batch, with the op's title, category and library. Returns
    ``(created, missing_refs)``."""
    result = info.get("result") if isinstance(info, dict) else None
    known = result.get("created") if isinstance(result, dict) else None
    if not isinstance(known, dict):
        if isinstance(info, dict) and isinstance(info.get("created"), dict):
            return dict(info["created"]), []
        known = {}
    created, missing, claimed = {}, [], set()
    for op in ops:
        ref = op.get("ref") if isinstance(op, dict) and op.get("op") == "create_atom" else None
        if isinstance(ref, str) and isinstance(known.get(ref), str) and known[ref]:
            created[ref] = known[ref]
            claimed.add(known[ref])

    def revs_of(uid):
        try:
            return client.history(uid, limit=200) or []
        except (kbapi.KbapiError, NotImplementedError):
            return []

    def made_here(uid):
        return any(r.get("batch_id") == wbid and "create" in str(r.get("op") or "")
                   for r in revs_of(uid))

    for op in ops:
        if not isinstance(op, dict) or op.get("op") != "create_atom" \
                or not isinstance(op.get("ref"), str):
            continue
        ref = op["ref"]
        if ref in created:
            continue
        if made_here(ref):
            created[ref] = ref
            claimed.add(ref)
            continue
        fields = op.get("fields") if isinstance(op.get("fields"), dict) else {}
        cands = []
        for d in op.get("documents") or []:
            if not isinstance(d, str):
                continue
            try:
                rows = client.ledger(d) or []
            except (kbapi.KbapiError, NotImplementedError):
                rows = []
            for r in rows:
                u = r.get("uid")
                if r.get("kind") == "FED" and r.get("batch") == wbid and u \
                        and u not in claimed and u not in cands:
                    cands.append(u)
        match = []
        for u in cands:
            try:
                a = client.get_atom(u)
            except (kbapi.KbapiError, NotImplementedError):
                continue
            if (a.get("fields") or {}).get("title") == fields.get("title") \
                    and a.get("category") == op.get("category") \
                    and (not op.get("library") or op["library"] in (a.get("libraries") or [])) \
                    and made_here(u):
                match.append(u)
        if len(match) == 1:
            created[ref] = match[0]
            claimed.add(match[0])
        else:
            missing.append(ref)
    return created, missing


def _write_close_record(ctx, ops, recovered=False):
    rec = ctx.rec
    pr = rec.get("promote") or {}
    created = pr.get("created") or {}
    items = []
    for r in ctx.load_map():
        items.append({"id": r.get("item"), "raw_path": r.get("raw_path"),
                      "doc_id": r.get("doc_id"), "library": r.get("library"),
                      "status": r.get("status"),
                      "uids": [created.get(x, x) for x in r.get("refs_or_uids") or []]})
    close = {"batch": ctx.batch, "run": rec.get("run"),
             "write_batch_id": rec.get("write_batch_id"), "write_kind": rec.get("write_kind"),
             "reason": rec.get("reason"), "promoted_at": pr.get("at"), "counts": batch_counts(ops), "created": created,
             "revisions": pr.get("revisions") or [],
             "revision_count": pr.get("revision_count"),
             "unblocked": pr.get("unblocked") or [], "items": items}
    if recovered:
        close["recovered"] = True
    if pr.get("created_unknown"):
        close.update(created_unknown=True, created_missing=pr.get("created_missing") or [])
    path = ctx.kb / kblib.STATE_DIRNAME / "batches" / f"{ctx.batch}.json"
    kblib.write_json(path, close)
    return path


def _record_success(ctx, ops, result, recovered=False, client=None, info=None):
    rec = ctx.rec
    rec["stage"] = "promoted"
    if recovered:
        created, missing = (_recover_created(client, ops, rec.get("write_batch_id"), info)
                            if client is not None else ({}, None))
        rec["promote"] = {"status": "promoted", "at": kblib.now_iso(), "recovered": True,
                          "created": created, "revisions": [], "revision_count": None,
                          "unblocked": [], "counts": {},
                          "note": "promote was interrupted; the write layer shows the batch's "
                                  "revisions, so it is recorded as promoted without its "
                                  "result; created was rebuilt from the graph"}
        res = info.get("result") if isinstance(info, dict) else None
        if isinstance(res, dict):       # the write layer kept the per-op results (#28a)
            revs = [{"uid": r.get("uid"), "rev": r.get("rev"), "op": r.get("op")}
                    for r in res.get("revisions") or []]
            rec["promote"].update(
                revisions=revs, revision_count=len(revs),
                unblocked=list(res.get("unblocked") or []), flags=res.get("flags") or {},
                disputes=res.get("disputes") or {},
                counts=res.get("counts") or {}, result_from="get_batch",
                note="promote was interrupted; its result was rebuilt from the write "
                     "layer's batch record (get_batch)")
        if missing is None:
            missing = [op["ref"] for op in ops if isinstance(op, dict)
                       and op.get("op") == "create_atom" and isinstance(op.get("ref"), str)]
        if missing:
            rec["promote"].update(created_unknown=True, created_missing=missing)
            sys.stderr.write(
                f"warning: {ctx.batch}: recovered promote could not map {len(missing)} "
                f"created ref(s) to uids ({', '.join(missing[:5])}"
                f"{' …' if len(missing) > 5 else ''}); promote.created_unknown is set, "
                f"remap by hand before using refs\n")
    else:
        revs = [{"uid": r.get("uid"), "rev": r.get("rev"), "op": r.get("op")}
                for r in result.get("revisions") or []]
        rec["promote"] = {"status": "promoted", "at": kblib.now_iso(),
                          "created": result.get("created", {}), "revisions": revs,
                          "revision_count": len(revs),
                          "unblocked": result.get("unblocked", []),
                          "flags": result.get("flags") or {},
                          "disputes": result.get("disputes") or {},
                          "counts": result.get("counts", {})}
    ctx.flush()   # batch.json before the close record: crash order
    path = _write_close_record(ctx, ops, recovered)
    ctx.rec["promote"]["close_record"] = str(path)
    return path


def _promote_now(ctx, client, ops):
    rec = ctx.rec
    rec["stage"] = "promoting"
    rec["promote"] = {"status": "promoting", "at": kblib.now_iso()}
    ctx.flush()
    rec = ctx.rec
    try:
        result = client.promote_batch(rec["write_batch_id"])
    except kbapi.BatchRejected as e:
        rows = ctx.load_map()
        conflicts = [{"index": c.get("index"), "uid": c.get("uid"),
                      "expected_rev": c.get("expected_rev"),
                      "current_rev": c.get("current_rev", c.get("actual_rev")),
                      "item": item_for(rows, c.get("index"), c.get("uid"))}
                     for c in getattr(e, "conflicts", None) or []]
        rpath = ctx.work / "promote-report.json"
        kblib.write_json(rpath, {"error": str(e), "rev_conflicts": conflicts,
                                 "report": e.report})
        etype = "RevConflict" if isinstance(e, kbapi.RevConflict) else "BatchRejected"
        rec["stage"] = "validated-failed"
        rec["validate"] = dict(rec.get("validate") or {}, ok=False)
        rec["promote"] = {"status": "rejected", "at": kblib.now_iso(), "error": etype,
                          "message": str(e), "rev_conflicts": conflicts,
                          "report": ctx.rel(rpath)}
        return kblib.EXIT_FAIL, {"promoted": False, "rejected": True, "error_type": etype,
                                 "rev_conflicts": len(conflicts),
                                 "items": _uniq(c["item"] for c in conflicts if c["item"]),
                                 "report": str(rpath)}
    except NotImplementedError:
        rec["stage"] = "validated"
        rec["promote"] = None
        raise
    path = _record_success(ctx, ops, result)
    return kblib.EXIT_OK, {"promoted": True, "write_batch_id": ctx.rec["write_batch_id"],
                           "created": len(result.get("created") or {}),
                           "revisions": len(result.get("revisions") or []),
                           "close_record": str(path)}


def _recovered_summary(ctx, wbid, path):
    pr = ctx.rec.get("promote") or {}
    out = {"promoted": True, "recovered": True, "write_batch_id": wbid,
           "close_record": str(path), "created": len(pr.get("created") or {})}
    if pr.get("created_unknown"):
        out.update(created_unknown=True, created_missing=pr.get("created_missing") or [],
                   warning="created refs not all mapped to uids; see created_missing")
    return out


def cmd_promote(ctx):
    rec = ctx.need_record()
    st = rec.get("stage")
    if _is_promoted(rec):
        return kblib.EXIT_OK, {"promoted": True, "already_promoted": True,
                               "write_batch_id": rec.get("write_batch_id")}
    if st in ("promoting", "promote-unknown"):
        client = ctx.client()
        ops = ctx.load_ops()
        wbid = rec["write_batch_id"]
        # API v1 get_batch tells the batch's status directly (A39).
        try:
            info = client.get_batch(wbid)
            status = info.get("status")
        except (kbapi.KbapiError, NotImplementedError):
            info, status = None, None
        if status == "promoted":
            path = _record_success(ctx, ops, None, recovered=True, client=client, info=info)
            return kblib.EXIT_OK, _recovered_summary(ctx, wbid, path)
        if status in ("invalid", "failed", "discarded"):
            # the write layer did not commit it: nothing changed
            rec["validate"] = dict(rec.get("validate") or {}, ok=False)
            rec["promote"] = {"status": "rejected", "at": kblib.now_iso(),
                              "error": f"write batch is {status}",
                              "message": "promote was interrupted; the write layer did not "
                                         "commit the batch", "rev_conflicts": []}
            if status == "discarded":
                rec["stage"] = "assembled"          # stage again
                rec["write_batch_id"] = None
            else:
                rec["stage"] = "validated-failed"   # validate again, or discard
            return kblib.EXIT_FAIL, {"promoted": False, "recovered": True,
                                     "write_batch_status": status, "write_batch_id": wbid}
        staged = [wbid] if status in ("staged", "validated") else None
        if staged is None and status is None:
            try:
                staged = client.build_status().get("staged_batches")
            except (kbapi.KbapiError, NotImplementedError):
                staged = None
        if isinstance(staged, list) and wbid in staged:
            code, out = _promote_now(ctx, client, ops)
            return code, dict(out, resumed=True)
        if _promoted_evidence(client, ops, wbid):
            path = _record_success(ctx, ops, None, recovered=True, client=client, info=info)
            return kblib.EXIT_OK, _recovered_summary(ctx, wbid, path)
        rec["stage"] = "promote-unknown"
        raise Refused(f"promote of {wbid} was interrupted and the write layer shows it "
                      f"neither staged nor promoted; check build_status and history before "
                      f"anything else")
    if st not in PROMOTABLE_STAGES or not rec.get("write_batch_id") \
            or not (rec.get("validate") or {}).get("ok"):
        raise Refused(f"cannot promote a batch that is {st}; it needs a clean validate first")
    ops = ctx.load_ops()
    if kb_review.review_required(rec):
        held = kb_review.problems(ctx.work)
        if held:
            return kblib.EXIT_FAIL, dict(
                kb_review.report(ctx.work, held), promoted=False,
                error="the batch is not what the gatekeeper reviewed and passed; nothing was "
                      "written. Gate the items in regate_items again (or fix them first)")
    return _promote_now(ctx, ctx.client(), ops)


# --------------------------------------------------------------------- release

def cmd_release(ctx):
    """Take a validated batch off the write layer for its review, so that other batches can
    load. The ops stay as they are; the review ledger ties the verdicts to them."""
    rec = ctx.need_record()
    st = rec.get("stage")
    if st == REVIEW_STAGE:
        return kblib.EXIT_OK, {"released": True, "already_released": True}
    if st not in PROMOTABLE_STAGES or not rec.get("write_batch_id") \
            or not (rec.get("validate") or {}).get("ok"):
        raise Refused(f"cannot release a batch that is {st}; it needs a clean validate first")
    ctx.load_ops()                       # refuses ops that changed since assemble
    wbid = rec["write_batch_id"]
    ctx.client().discard_batch(wbid)
    rec["write_batch_id"] = None
    rec["stage"] = REVIEW_STAGE
    return kblib.EXIT_OK, {"released": True, "discarded_write_batch": wbid,
                           "history_note": f"released for review: discarded write-layer batch "
                                           f"{wbid}; assemble, stage and validate again before "
                                           f"promote"}


# --------------------------------------------------------------------- discard

def cmd_discard(ctx):
    rec = ctx.need_record()
    st = rec.get("stage")
    if _is_promoted(rec):
        raise Refused("a promoted batch cannot be discarded; retire or update in a new batch")
    if st in ("promoting", "promote-unknown"):
        raise Refused(f"batch is {st}: whether it promoted is unknown; run promote to "
                      f"resolve it first")
    wbid = rec.get("write_batch_id")
    out = {"discarded": True}
    note = None
    if st in STAGED_STAGES and wbid:
        ctx.client().discard_batch(wbid)
        out["write_batch_id"] = wbid
        note = f"discarded write-layer batch {wbid}"
    elif st == "staging":
        out["orphan_possible"] = True
        out["note"] = ("stage was interrupted before its id was recorded; if build_status "
                       "lists an orphan staged batch, discard it on the write layer")
        note = out["note"]
    else:
        out["nothing_staged"] = True
    rec["write_batch_id"] = None
    if st in DISCARDABLE_STAGES:
        rec["stage"] = "authoring"
    return kblib.EXIT_OK, dict(out, history_note=note) if note else out


# ---------------------------------------------------------------------- status

def cmd_status(ctx):
    rec = ctx.need_record()
    return kblib.EXIT_OK, {"batch_json": rec}


# ------------------------------------------------------------------------ main

BATCH_KINDS = ("ingest", "edit", "remediate", "resolve", "register")

COMMANDS = {"assemble": cmd_assemble, "stage": cmd_stage, "validate": cmd_validate,
            "release": cmd_release, "promote": cmd_promote, "discard": cmd_discard, "status": cmd_status}


def _parser():
    ap = argparse.ArgumentParser(description="Assemble, stage, validate, release, promote or discard "
                                             "one kb-pipeline batch.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in COMMANDS:
        p = sub.add_parser(name)
        p.add_argument("--work", required=True, help="<kb>/_state/work/<batch-id>/")
        p.add_argument("--kb", help="the kb dir (default: derived from --work)")
        p.add_argument("--backend", choices=kbapi.BACKENDS)
        if name == "assemble":
            p.add_argument("--extra", action="append", default=[],
                           help="another ops file to join after the staging items")
            p.add_argument("--max-ops", type=int,
                           help="ops one write batch may hold before assemble asks for a "
                                "split (default concurrency.max_write_ops, 400; 0 = no limit)")
            p.add_argument("--link-only-to-attach", action="store_true",
                           help="send an item's link_document on an atom it does nothing else to "
                                "(and does not create) to the attach pass, with or without "
                                "append_lines (parallel mode; also batch.json "
                                "link_only_to_attach: true). Without it, a link-only touch "
                                "on a uid items of two or more author groups touch goes "
                                "there anyway (D2)")
            p.add_argument("--live-titles",
                           help="JSON [{uid, library, category, title, aliases}] to check "
                                "new atoms' names against, instead of search() on the graph")
            p.add_argument("--discard-staged", action="store_true",
                           help="a batch held on the write layer (staged, validated, "
                                "validated-failed, checkpoint-2) is discarded first")
        if name == "stage":
            p.add_argument("--reason", required=True)
            p.add_argument("--kind", choices=BATCH_KINDS, default="ingest",
                           help="write-layer batch kind; build_status reports the last "
                                "batch per kind (default ingest)")
            p.add_argument("--allow-overlap", action="store_true",
                           help="stage although another unfinished work dir touches the "
                                "same atoms (learning #37; only for an abandoned dir)")
        if name == "validate":
            p.add_argument("--out", help="validate report (default <work>/gate-report.json)")
    return ap


@kblib.stops_on_config_error
def main(argv=None, client=None):
    args = _parser().parse_args(argv)
    kblib.pin_kb_from_work(args.work)     # #51: --work <kb>/_state/work/<id> pins the root
    ctx = Ctx(args, client, argv)
    before = (ctx.rec or {}).get("stage")
    summary = {"subcommand": args.cmd, "batch": ctx.batch}
    note = None
    try:
        code, extra = COMMANDS[args.cmd](ctx)
        note = extra.pop("history_note", None)
        summary.update(extra)
    except Refused as e:
        code, note = e.code, str(e)
        summary["error"] = note
    except kblib.KblibError as e:
        code, note = e.exit_code, str(e)
        summary["error"] = note
    except NotImplementedError as e:
        code, note = kblib.EXIT_STOP, f"live backend not available: {e}"
        summary["error"] = note
    except kbapi.KbapiError as e:
        code, note = kblib.EXIT_FAIL, f"{type(e).__name__}: {e}"
        summary["error"] = note
    if args.cmd == "status":
        if code == kblib.EXIT_OK:
            kblib.emit_summary(summary.pop("batch_json"))
            return code
    else:
        ctx.save(args.cmd, before, code, note)
    rec = ctx.rec or {}
    summary.update(stage=rec.get("stage"), write_batch_id=rec.get("write_batch_id"), exit=code)
    kblib.emit_summary(summary)
    return code


if __name__ == "__main__":
    sys.exit(main())
