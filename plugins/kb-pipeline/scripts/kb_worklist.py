#!/usr/bin/env python3
"""
kb_worklist.py — read Session 1's remediation worklists and turn one item into a
kb-remediate ops file (docs/design.md §7, assumption A13).

    kb_worklist.py list    [--dir <worklists>] [--kind <k>…] [--status open|done] [--out <path>]
    kb_worklist.py plan    --item <id> --reason <text> --out <work>/staging/<id>.ops.json
                           [--dir <worklists>] [--decision apply|confirm|leave|split]
                           [--select 0,2,…] [--type <edge type>] [--edge-type <edge id>=<type>…]
                           [--replace] [--facet-groups <json or file>] [--counterpart <uid>]
                           [--facet-library <library>]
    kb_worklist.py refresh [--out <dir>] [--profile <p>]
    kb_worklist.py mark    --item <id> --decision <text> --reason <text> [--batch <id>]
                           [--type <t>] [--flip] [--details <json or file>]   (ontology-review)
    kb_worklist.py workdir [--date YYYY-MM-DD]
    common: [--kb <kb>] [--backend <name>]
    list, plan, mark: [--ontology-dir <dir>] [--ontology-only]

The worklists are written read-only by kb-graph (``kbgraph worklists build`` and
``kbgraph retype worklist``): ``mixed-atoms``, ``inferred-merges``, ``entity-review``,
``misfiled-documents`` and ``retype`` as ``.jsonl`` (``misfiled-documents``: Documents
flagged with ``set_misfiled``; items ``{id, kind: "misfiled-document", status, doc_id,
file_name, reason, flagged_at, expected_folder, locations, actions}``, no
``suggested_action``; the raw note is moved outside this plugin, which has no
``set_misfiled`` op, so ``plan`` has nothing to draft, exit 3; or ``--decision leave``),
plus the hand-written ``cross-library-text.md`` and
``cross-library-edges.jsonl`` (API v1.1 §9.8 P8: imported edges ``recheck`` reports as
``cross-library-target``; items ``{id, kind: "cross-library-target", status, edge_id,
type, from_uid, from_title, to_uid, to_title, to_libraries, actions}``, no
``suggested_action``, and a ``{"note"}`` entry among the actions), and the snapshot
``recheck-failing-atoms.jsonl`` (atoms failing ``kbgraph recheck``, from ``recheck
--json``; items ``{id, kind: "recheck-failing-atom", status, uid, title, category, rev,
libraries, reasons, violations, suggested_action}``, no ``actions``: ``plan`` has
nothing to draft, exit 3; fix the atom with kb-edit, or ``--decision leave``). The
default ``--dir`` is ``<kbgraph_root>/worklists/``; it is only ever read. Item shape
(the checkout's ``worklists/README.md``): ``id``, ``kind``, ``status``, the list's own
fields, ``suggested_action`` and ``actions``, drafts ``{op, args, when?}`` in API v1's
op shapes. Every item is checked against the shape this script knows (A13); an unknown
list file, item kind or op shape stops with exit 2.

list
    Counts per kind (open / done / total) and one compact row per item. "done" comes
    from Session 2's own state, ``<kb>/_state/remediation.jsonl`` (rows ``mark``
    writes); the worklist files are never edited.

plan
    One item's drafts → plugin ops (``skills/kb-ingest/references/ops-spec.md`` §2.1:
    ``raw_path`` null, ``status: "edited"``), API v1 argument names translated back
    (``from_uid``/``to_uid`` → ``from``/``to``, ``edge_id`` → ``id``). ``"<reason>"``
    placeholders take ``--reason``; every ``expected_rev`` is read from the live graph
    (the draft's is as of generation time); a split's ``facet_groups`` keeps the
    draft's first guess and is marked ``needs_review`` unless ``--facet-groups`` gives
    the refined groups. A retype's typed edge cites, as ``props.evidence``, the
    ``doc_id`` of the Document that supports it (one the ``from`` atom cites; preferred:
    the item's example's raw paths, then one the ``to`` atom cites too; several left is
    ``needs_review``); the generic edge it comes from is provenance only, the sidecar's
    ``retype`` rows (``from_edge``, ``replaces``, ``evidence``, ``evidence_basis``).
    Targets are re-read: a facet set, a source edge (the generic edge a retype item names) or a
    section that changed since the list was built is reported (stale: exit 1). For an
    atom the plan retires (a mixed atom split by library) it lists every inbound edge
    (``backlinks``) and drafts its re-point to the part of the source's library, and
    copies the outgoing edges onto every part. One file per library: when the ops span
    several, the files are ``<out stem>.<k>-<library>.ops.json`` in an order where
    every create precedes its uses. A plan sidecar ``<work>/plans/<id>.plan.json``
    holds what the ops file cannot: ``needs_review`` entries, ``backlinks``,
    ``evidence`` (raw paths of the Documents each touched atom cites), warnings.
    ``--decision confirm`` (or ``leave``) writes no ops file: the item is closed with
    ``mark`` and no graph change (an inferred merge has no confirm op: request R16).
    A ``cross-library-target`` item: ``--decision keep`` writes no ops file (the edge
    stays; recheck keeps listing it); ``remove`` (or ``apply``) drafts its
    ``remove_edge``; ``retarget --target <uid>`` drafts ``remove_edge`` + ``add_edge`` of
    the same type to an atom of the source's own library only. The edge is re-read: gone,
    or no longer crossing, is exit 1 / 3.
    An atom of several libraries (a shared-document atom: every Document it cites is
    stored in each) takes one change here, an entity review's ``counterpart`` patch
    (pilot D14): the write layer validates ``update_atom`` against every library of the
    atom, so the file is filed under one of them, ``--facet-library`` or else the most
    restrictive, and the op's reason names them all. Any other op on such an atom is
    refused (exit 1).

refresh
    Runs ``kbgraph worklists build`` and ``kbgraph retype worklist`` (the kb-graph
    CLI; read-only against the graph) into ``--out`` (default
    ``<kb>/_state/work/worklists-<date>/``), copies the hand-written
    ``cross-library-text.md`` from the checkout, rebuilds ``cross-library-edges.jsonl``
    from ``recheck()`` (operator audience, read-only; the same item ids as kb-graph's
    file, ``sha256("cross-library-target|<edge id>")[:16]``), then checks every item's
    shape.
    Never writes inside the kb-graph checkout. Profile: ``--profile``, else env
    ``KBAPI_PROFILE``, else the config's ``profile``, else ``main``.

mark
    Appends ``{item, kind, decision, reason, batch, at}`` to
    ``<kb>/_state/remediation.jsonl``.

workdir
    Allocates one remediation batch's own work dir, ``<kb>/_state/work/rem-<date>-<x>/``
    with ``staging/`` and ``plans/``: ``<x>`` is the letter after the highest one any
    ``rem-<date>-*`` work dir or close record (``<kb>/_state/batches/<name>.json``)
    already uses, so a name is never reused, even after its dir is gone. The dir name
    is the batch id and so the close record's name. Exit 1 when ``z`` is taken.

ontology-review (governed emergence, atlas v2)
    One item per relation the relation arbiter ruled ``unsure`` and nobody has ruled on
    since: ``{id, kind: "ontology-review", status, ruling, library, verb, from_category,
    to_category, candidates, reasoning, quote, seen, suggested_action, actions: []}``. The
    items are read live from the rulings store (``kb_rulings.py``: ``<kb>/_state/ontology/
    rulings.jsonl``, config ``rulings_file``), not from the kb-graph worklists; ``refresh``
    also snapshots them as ``ontology-review.jsonl``, and ``--ontology-only`` lists, plans
    or marks them without any worklist directory. ``plan --decision map --type <t>
    [--flip]`` drafts, for every edge still waiting on the ruling (rule
    ``proposed:<verb>``, the item's category pair, the item's library), ``remove_edge`` +
    ``add_edge`` of type ``<t>`` (from and to swapped with ``--flip``; the rule dropped);
    ``--decision create --type <t> --details <json>`` drafts the same edges re-added with
    ``rule: provisional:<t>`` (the type enters the contract at the end of the library,
    ``kb_emergent_type.py``); ``--decision hold`` (or ``leave``) drafts nothing. ``mark
    --decision map|create|hold`` (with the same ``--type``, ``--flip``, ``--details``)
    records the operator's ruling in the rulings store, which closes the item and rules
    every later edge of the key; the open ``ontology-review`` flag is closed with
    kb-resolve (``resolve_flag`` is not kb-remediate's).

Exit 0 clean · 1 stale targets, unresolved placeholders, errors · 2 stop (unknown
item shape, config, a refresh into the checkout) · 3 nothing to plan or list.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import string
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402
import kbapi  # noqa: E402
import kb_validate_ops as V  # noqa: E402
import kb_rulings  # noqa: E402

PLACEHOLDER_REASON = "<reason>"
PLACEHOLDER_TYPE = "<type>"
STATE_NAME = "remediation.jsonl"
OPS_SUFFIX = ".ops.json"
CROSS_LIBRARY_MD = "cross-library-text.md"

# list file -> item kinds it may hold (README "Item shape"; kbgraph/worklists.py,
# kbgraph/analysis/retype.py)
LIST_KINDS = {
    "mixed-atoms": ("mixed-atom", "shared-document-atom"),
    "inferred-merges": ("inferred-merge",),
    "entity-review": ("entity-review",),
    "misfiled-documents": ("misfiled-document",),
    "retype": ("retype",),
    "cross-library-text": ("cross-library-text",),
    "cross-library-edges": ("cross-library-target",),
    "recheck-failing-atoms": ("recheck-failing-atom",),
    "ontology-review": ("ontology-review",),
}
COMMON_KEYS = ("id", "kind", "status", "suggested_action", "actions")
KIND_KEYS = {
    "mixed-atom": ("uid", "title", "category", "rev", "libraries", "cited_libraries",
                   "parts", "informational"),
    "shared-document-atom": ("uid", "title", "category", "rev", "libraries",
                             "cited_libraries", "parts", "informational"),
    "inferred-merge": ("eid", "name", "entity_kind", "rules", "facets", "evidence"),
    "entity-review": ("reason", "detail", "atoms", "eids"),
    "misfiled-document": ("doc_id", "file_name", "reason", "flagged_at", "expected_folder",
                          "locations"),
    "retype": ("source", "target", "libraries", "count", "proposed_type", "proposal_status",
               "confidence", "examples"),
    "cross-library-text": ("uid", "mentions"),
    "cross-library-target": ("edge_id", "type", "from_uid", "from_title", "to_uid", "to_title",
                             "to_libraries"),
    "recheck-failing-atom": ("uid", "title", "category", "rev", "libraries", "reasons",
                             "violations"),
    "ontology-review": ("ruling", "library", "verb", "from_category", "to_category",
                        "candidates", "reasoning", "quote", "seen"),
}
# Kinds whose items carry no suggested_action (the decision note is an action entry)
MISFILED_KIND = "misfiled-document"
NO_SUGGESTED_ACTION = ("cross-library-target", MISFILED_KIND)
# Kinds whose items carry no ``actions`` (a ``recheck --json`` snapshot: no drafts)
NO_ACTIONS = ("recheck-failing-atom",)
RECHECK_KIND = "recheck-failing-atom"
ONTOLOGY_KIND = "ontology-review"
ONTOLOGY_DECISIONS = ("map", "create", "hold")
# the write layer's generic edge props a re-added edge keeps (the rule changes or goes)
EDGE_KEEP_PROPS = ("since", "evidence", "inferred")
CROSS_EDGES = "cross-library-edges"
CROSS_EDGE_KIND = "cross-library-target"
# API v1 argument names -> the plugin's (kbapi's module docstring, in reverse)
API_ARG_ALIASES = {
    "add_edge": {"from_uid": "from", "to_uid": "to"},
    "update_edge": {"edge_id": "id"},
    "remove_edge": {"edge_id": "id"},
    "mark_contradiction": {"other": "other_uid_or_doc"},
}
NO_CHANGE_DECISIONS = ("confirm", "leave", "keep")
# the one field kb-remediate patches on an atom of several libraries (pilot D14)
COUNTERPART = "counterpart"
DECISIONS = ("apply", "split", "remove", "retarget") + ONTOLOGY_DECISIONS + NO_CHANGE_DECISIONS
# fields a part copied from a live atom never sends (write layer, own ops)
PART_DROP_FIELDS = set(V.NEVER_FIELDS) | set(V.OWN_OP_FIELDS) | {"tags"}
REM_PREFIX = "rem"
REM_LETTERS = string.ascii_lowercase
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
EVIDENCE_DOCS_PER_ATOM = 5
RAW_PATHS_PER_DOC = 2


class ShapeError(Exception):
    """An item, op or list file this script does not know (A13): exit 2."""


class PlanError(Exception):
    """A plan that cannot be made as asked (stale target, placeholder left): exit 1."""


class NothingToPlan(Exception):
    """The item holds no change to plan: exit 3."""


# ----------------------------------------------------------------- reading

def default_dir():
    return kblib.kbgraph_root() / "worklists"


def _uid_mention_rows(text):
    """``[(uid, [(path, library)])]`` from cross-library-text.md's table."""
    rows = []
    for line in text.splitlines():
        if not line.startswith("| `"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 2:
            continue
        uid = cells[0].strip("`")
        mentions = [(m.group(1), m.group(2)) for m in
                    re.finditer(r"`([^`]+)`\s*\(([^)]+)\)", cells[1])]
        rows.append((uid, mentions))
    return rows


def cross_library_items(path):
    text = Path(path).read_text(encoding="utf-8")
    rows = _uid_mention_rows(text)
    if "| Atom" in text and not rows:
        raise ShapeError(f"{path}: a table with no row this script can read")
    items = []
    for uid, mentions in rows:
        if not mentions:
            raise ShapeError(f"{path}: row for {uid!r} names no `path` (library)")
        items.append({
            "id": hashlib.sha256(f"cross-library-text\x1f{uid}".encode()).hexdigest()[:16],
            "kind": "cross-library-text", "status": "open", "uid": uid,
            "mentions": [{"path": p.rstrip("…").rstrip("/"), "library": lib}
                         for p, lib in mentions],
            "suggested_action": "rewrite the passage without the out-of-library path "
                                "(update_atom)",
            "actions": []})
    return items


def translate_args(op, args):
    """API v1 args → plugin argument names. ShapeError on an unknown op or argument."""
    if op not in kbapi.OP_REQUIRED:
        raise ShapeError(f"unknown op {op!r}")
    if not isinstance(args, dict):
        raise ShapeError(f"{op}: args is not an object")
    alias = API_ARG_ALIASES.get(op, {})
    out = {alias.get(k, k): v for k, v in args.items()}
    allowed = set(kbapi.OP_REQUIRED[op]) | set(kbapi.OP_OPTIONAL.get(op, ())) | {"reason",
                                                                                "dry_run"}
    unknown = sorted(set(out) - allowed)
    if unknown:
        raise ShapeError(f"{op}: unknown argument(s) {unknown}")
    out.pop("dry_run", None)
    return out


def check_item(item, list_name=None):
    """Raise ShapeError unless the item has the shape A13 records for its kind."""
    if not isinstance(item, dict):
        raise ShapeError("an item is not a JSON object")
    kind = item.get("kind")
    missing = [k for k in COMMON_KEYS if k not in item
               and not (k == "suggested_action" and kind in NO_SUGGESTED_ACTION)
               and not (k == "actions" and kind in NO_ACTIONS)]
    if missing:
        raise ShapeError(f"item {item.get('id')!r}: missing {missing}")
    if kind not in KIND_KEYS:
        raise ShapeError(f"item {item['id']!r}: unknown kind {kind!r}")
    if list_name and kind not in LIST_KINDS.get(list_name, ()):
        raise ShapeError(f"item {item['id']!r}: kind {kind!r} in list {list_name!r}")
    missing = [k for k in KIND_KEYS[kind] if k not in item]
    if missing:
        raise ShapeError(f"item {item['id']!r} ({kind}): missing {missing}")
    if not isinstance(item.get("actions", []), list):
        raise ShapeError(f"item {item['id']!r}: actions is not a list")
    for a in item.get("actions", []):
        if kind == CROSS_EDGE_KIND and isinstance(a, dict) and set(a) == {"note"} \
                and isinstance(a["note"], str):
            continue        # the decision note kb-graph puts among the actions
        if not isinstance(a, dict) or "op" not in a or "args" not in a or \
                set(a) - {"op", "args", "when"}:
            raise ShapeError(f"item {item['id']!r}: an action is not {{op, args, when?}}")
        if kind == MISFILED_KIND:
            args = a["args"]
            if a["op"] != "set_misfiled" or not isinstance(args, dict) \
                    or set(args) != {"doc_id", "misfiled", "reason"}:
                raise ShapeError(f"item {item['id']!r} ({kind}): the draft is not set_misfiled "
                                 "{doc_id, misfiled, reason}")
            continue        # read only: the plugin has no set_misfiled op
        translate_args(a["op"], a["args"])
    return item


def suggested_action(item):
    """The item's ``suggested_action``, or its decision note (``cross-library-target``)."""
    if item.get("suggested_action"):
        return item["suggested_action"]
    if item["kind"] == MISFILED_KIND:
        folder = item.get("expected_folder") or "the right folder"
        return f"move the raw note to {folder}, then clear the flag (not done by this plugin)"
    return next((a["note"] for a in item.get("actions") or []
                 if isinstance(a, dict) and set(a) == {"note"}), None)


def op_actions(item):
    """The item's ``{op, args, when?}`` drafts this plugin can plan (notes left out)."""
    if item.get("kind") == MISFILED_KIND:
        return []
    return [a for a in item.get("actions") or [] if isinstance(a, dict) and "op" in a]


def cross_edge_id(edge_id):
    """kb-graph's id of a cross-library-target item (worklists/cross-library-edges.jsonl)."""
    return hashlib.sha256(f"{CROSS_EDGE_KIND}|{edge_id}".encode("utf-8")).hexdigest()[:16]


def cross_edge_items(client):
    """``cross-library-edges`` items from ``recheck()`` (operator only, read-only): every
    edge item with violation ``cross-library-target``, in kb-graph's item shape."""
    rep = client.recheck()
    items, atoms = [], {}

    def atom(uid):
        if uid not in atoms:
            try:
                atoms[uid] = client.get_atom(uid)
            except kbapi.NotFound:
                atoms[uid] = None
        return atoms[uid]

    for it in rep.get("items") or []:
        if it.get("kind") != "edge" or not any(
                v.get("code") == kbapi.CROSS_LIBRARY_TARGET for v in it.get("violations") or []):
            continue
        src, dst = atom(it.get("from_uid")), atom(it.get("to_uid"))
        lib = ", ".join((src or {}).get("libraries") or it.get("libraries") or [])
        items.append({
            "id": cross_edge_id(it["id"]), "kind": CROSS_EDGE_KIND, "status": "open",
            "edge_id": it["id"], "type": it.get("type"), "from_uid": it.get("from_uid"),
            "from_title": ((src or {}).get("fields") or {}).get("title"),
            "to_uid": it.get("to_uid"), "to_title": ((dst or {}).get("fields") or {}).get("title"),
            "to_libraries": list((dst or {}).get("libraries") or []),
            "actions": [{"note": f"decide: keep, remove_edge, or retarget to an atom of {lib} "
                                 "only"},
                        {"op": "remove_edge", "args": {"edge_id": it["id"],
                                                       "reason": PLACEHOLDER_REASON}}]})
    return sorted(items, key=lambda i: (i["from_uid"] or "", i["type"] or "", i["to_uid"] or ""))


def load_items(wdir):
    """Every item of every list in ``wdir``, shape-checked. ``(items, files)``."""
    wdir = Path(wdir)
    if not wdir.is_dir():
        raise kblib.KblibError(f"worklist directory not found: {wdir}")
    items, files = [], []
    for p in sorted(wdir.glob("*.jsonl")):
        name = p.name[:-len(".jsonl")]
        if name not in LIST_KINDS:
            raise ShapeError(f"unknown worklist file {p.name}")
        files.append(p.name)
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except ValueError as e:
                raise ShapeError(f"{p.name}:{n}: not JSON ({e})") from e
            items.append(check_item(item, name))
    md = wdir / CROSS_LIBRARY_MD
    if md.is_file():
        files.append(md.name)
        items.extend(check_item(i, "cross-library-text") for i in cross_library_items(md))
    return items, files


def ontology_item_id(key):
    return hashlib.sha256(f"{ONTOLOGY_KIND}|{key}".encode("utf-8")).hexdigest()[:16]


def ontology_items(paths):
    """``ontology-review`` items: the keys whose latest ruling is ``unsure``."""
    items = []
    for key, r in sorted(kb_rulings.effective(kb_rulings.load_rulings(paths)).items()):
        if r.get("ruling") != "unsure":
            continue
        cands = [str(c) for c in r.get("candidates") or []]
        items.append({
            "id": ontology_item_id(key), "kind": ONTOLOGY_KIND, "status": "open",
            "ruling": r.get("id"), "library": r.get("library"), "verb": r.get("verb"),
            "from_category": r.get("from_category"), "to_category": r.get("to_category"),
            "candidates": cands, "reasoning": r.get("reasoning"),
            "quote": r.get("quote") or ((r.get("examples") or [{}])[0]).get("quote"),
            "seen": r.get("seen") or {},
            "suggested_action": "rule on it: map to a type (" + (", ".join(cands) or
                                                                 "none named") +
                                "), create a type, or hold; then retype the waiting edges",
            "actions": []})
    return items


def gather_items(args):
    """Worklist items (unless ``--ontology-only``) plus the live ``ontology-review``
    items, shape-checked. ``(items, files)``. A refreshed snapshot's
    ``ontology-review.jsonl`` gives way to the live rulings store."""
    items, files = [], []
    if not getattr(args, "ontology_only", False):
        wdir = Path(args.dir) if args.dir else default_dir()
        items, files = load_items(wdir)
        items = [i for i in items if i["kind"] != ONTOLOGY_KIND]
    paths = kb_rulings.Paths(args.kb, getattr(args, "ontology_dir", None))
    live = [check_item(i, ONTOLOGY_KIND) for i in ontology_items(paths)]
    if live or getattr(args, "ontology_only", False):
        files.append(str(paths.rulings))
    return items + live, files


def state_path(kb=None):
    kb = Path(kb) if kb else kblib.kb_dir()
    return kb / kblib.STATE_DIRNAME / STATE_NAME


def done_ids(kb=None):
    """``{item id: last state row}`` from Session 2's own state, or {} without a KB."""
    try:
        rows = kblib.read_jsonl(state_path(kb))
    except kblib.KblibError:
        return {}
    return {r["item"]: r for r in rows if isinstance(r, dict) and r.get("item")}


def _label(item):
    k = item["kind"]
    if k in ("mixed-atom", "shared-document-atom", "cross-library-text", RECHECK_KIND):
        return item["uid"]
    if k == MISFILED_KIND:
        return item["file_name"] or item["doc_id"]
    if k == "inferred-merge":
        return item["eid"]
    if k == "entity-review":
        return f"{item['reason']}: " + ", ".join(item.get("eids") or [])
    if k == "retype":
        return f"{item['source']} -> {item['target']} ({item['libraries']}, {item['count']} edges)"
    if k == CROSS_EDGE_KIND:
        return f"{item['from_uid']} -[{item['type']}]-> {item['to_uid']}"
    if k == ONTOLOGY_KIND:
        return (f"{item['library']}: {item['verb']} ({item['from_category']} -> "
                f"{item['to_category']}), seen {(item.get('seen') or {}).get('relations', 0)}")
    return item["id"]


def _kinds_for(names):
    out = set()
    for n in names or ():
        out.update(LIST_KINDS.get(n, (n,)))
    return out


# ---------------------------------------------------------------- planning

def _slug(text, limit=80):
    s = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")
    return (s[:limit].rstrip("-")) or "part"


class Planner:
    def __init__(self, client, item, args):
        self.c = client
        self.item = item
        self.args = args
        self.reason = args.reason
        self.atoms = {}
        self.needs_review = []
        self.warnings = []
        self.stale = []
        self.backlinks = []
        self.uids = []
        self.docs = {}
        self.retype = []

    # -- reads --
    def atom(self, uid):
        if uid not in self.atoms:
            try:
                self.atoms[uid] = self.c.get_atom(uid)
            except kbapi.NotFound:
                self.atoms[uid] = None
        if uid not in self.uids:
            self.uids.append(uid)
        return self.atoms[uid]

    def need_atom(self, uid, what):
        a = self.atom(uid)
        if a is None:
            raise PlanError(f"{what} {uid!r} is not in the graph (retired, deleted or "
                            "invisible); rebuild the worklists")
        return a

    def library(self, uid):
        a = self.need_atom(uid, "atom")
        libs = list(a.get("libraries") or [])
        if len(libs) != 1:
            raise PlanError(f"{uid!r} belongs to {libs}: an ops file writes one library, and "
                            f"only an entity review's {COUNTERPART} patch is planned on an "
                            "atom of several libraries")
        return libs[0]

    def patch_library(self, op):
        """The file library of an ``update_atom`` on an existing atom (pilot D14).

        One library: that one. Several (a shared-document atom): the write layer checks
        the patch against every library's manifest and the operator audience sees them
        all, so the library is only where the plugin files the op. It is
        ``--facet-library`` (one of the atom's) or else the most restrictive, the patch
        must touch ``counterpart`` alone, and the op's reason names every library."""
        uid = op["uid"]
        libs = list(self.need_atom(uid, "atom").get("libraries") or [])
        want = getattr(self.args, "facet_library", None)
        if not libs:
            raise PlanError(f"{uid!r} has no library")
        if len(libs) == 1:
            if want and want != libs[0]:
                raise PlanError(f"--facet-library {want}: {uid!r} is in {libs[0]} only")
            return libs[0]
        patch = op.get("patch")
        fields = patch.get("fields") if isinstance(patch, dict) else None
        if set(patch or {}) != {"fields"} or not isinstance(fields, dict) \
                or set(fields) != {COUNTERPART}:
            raise PlanError(f"{uid!r} belongs to {libs}: on an atom of several libraries only "
                            f"a patch of {COUNTERPART} alone is planned; anything else is "
                            "kb-edit's, by hand")
        if want and want not in libs:
            raise PlanError(f"--facet-library {want}: {uid!r} belongs to {libs}")
        lib = want or most_restrictive(libs)
        op["reason"] = f"{op['reason']} [{uid} is in {', '.join(libs)}; filed under {lib}]"
        self.warnings.append(f"{uid} belongs to {libs}: the {COUNTERPART} patch is filed under "
                             f"{lib}; validate it with --library {lib}")
        return lib

    def documents(self, uid):
        """The Documents ``uid`` cites (visible ones; [] when unreadable), cached."""
        if uid not in self.docs:
            try:
                self.docs[uid] = list(self.c.get_documents(uid) or [])
            except kbapi.KbapiError:
                self.docs[uid] = []
        return self.docs[uid]

    def evidence(self):
        out = {}
        for uid in self.uids:
            if self.atoms.get(uid) is None:
                continue
            docs = self.documents(uid)
            out[uid] = [{"doc_id": d.get("doc_id"), "file_name": d.get("file_name"),
                         "raw_paths": list(d.get("raw_paths") or [])[:RAW_PATHS_PER_DOC]}
                        for d in docs[:EVIDENCE_DOCS_PER_ATOM]]
        return out

    def op(self, action):
        a = translate_args(action["op"], action["args"])
        a = {k: v for k, v in a.items() if not (k == "reason" and v == PLACEHOLDER_REASON)}
        a["reason"] = self.reason
        return dict({"op": action["op"]}, **a)

    def live_rev(self, op, i):
        uid = op.get("uid")
        if op["op"] in kbapi.EXPECTED_REV_OPS and isinstance(uid, str):
            a = self.need_atom(uid, f"{op['op']} target")
            if a.get("retired"):
                raise PlanError(f"{uid!r} is retired; rebuild the worklists")
            draft = op.get("expected_rev")
            op["expected_rev"] = a["rev"]
            if draft is not None and draft != a["rev"]:
                self.warnings.append(f"action {i}: {uid} moved from rev {draft} (list) to "
                                     f"{a['rev']} (live): re-read it before approving")
        return op

    # -- per kind --
    def selected(self):
        acts = op_actions(self.item)
        if self.args.select is None:
            return list(enumerate(acts))
        out = []
        for i in self.args.select:
            if not 0 <= i < len(acts):
                raise PlanError(f"--select {i}: the item has {len(acts)} actions")
            out.append((i, acts[i]))
        return out

    def plan(self):
        kind = self.item["kind"]
        decision = self.args.decision
        if decision in NO_CHANGE_DECISIONS:
            return []
        if kind == "retype":
            return self.plan_retype()
        if kind in ("inferred-merge", "entity-review"):
            return self.plan_entity()
        if kind == "mixed-atom" or (kind == "shared-document-atom" and decision == "split"):
            return self.plan_split_atom()
        if kind == "shared-document-atom":
            raise NothingToPlan("informational item: nothing to change (--decision split "
                                "plans a split by library)")
        if kind == "cross-library-text":
            return self.plan_rewrite()
        if kind == CROSS_EDGE_KIND:
            return self.plan_cross_edge()
        if kind == ONTOLOGY_KIND:
            return self.plan_ontology()
        if kind == MISFILED_KIND:
            raise NothingToPlan(f"{_label(self.item)}: {suggested_action(self.item)}; or close "
                                "the item with --decision leave")
        if kind == RECHECK_KIND:
            raise NothingToPlan(f"{self.item['uid']}: a recheck snapshot item carries no "
                                "drafts; fix the atom with kb-edit (update_atom, the live "
                                "expected_rev) or close it with --decision leave")
        raise ShapeError(f"no planner for kind {kind!r}")

    def plan_ontology(self):
        """map / create: re-add every edge waiting on this key (module docstring)."""
        it, decision = self.item, self.args.decision
        if decision == "hold":
            return []
        if decision not in ("map", "create"):
            raise PlanError(f"an {ONTOLOGY_KIND} item takes --decision map, create, hold or "
                            "leave")
        etype = self.args.type
        if not etype or not kb_rulings.TYPE_RE.match(etype):
            raise PlanError(f"--decision {decision} needs --type <lower_snake type>")
        lib = it["library"]
        contract = kb_rulings.Contract(self.c)
        vocab = contract.vocabulary_names(lib)
        proposed, provisional = contract.prefixes(lib)
        if decision == "map" and vocab and etype not in vocab and \
                etype not in kb_rulings.created_types(
                    kb_rulings.load_rulings(kb_rulings.Paths(self.args.kb,
                                                             self.args.ontology_dir)), lib):
            raise PlanError(f"{etype!r} is not a type of {lib} (nor one a ruling created): "
                            "map to a declared type, or --decision create")
        if decision == "create" and vocab and etype in vocab:
            raise PlanError(f"{etype!r} is already a type of {lib}: --decision map")
        if decision == "map" and vocab and etype not in vocab:
            self.warnings.append(f"{etype} is a created type not yet in the contract: the "
                                 "edges are tagged provisional, not retyped")
            decision = "create"
        flip = bool(getattr(self.args, "flip", False))
        rows = self.c.edges_by_rule(proposed + kb_rulings.norm_verb(it["verb"]),
                                    libraries=[lib])
        ops = []
        for e in rows:
            if (e.get("from_category"), e.get("to_category")) != \
                    (it["from_category"], it["to_category"]):
                continue
            if lib not in (e.get("from_libraries") or []):
                continue
            frm, to = e["from"], e["to"]
            props = {k: v for k, v in (e.get("props") or {}).items()
                     if k in EDGE_KEEP_PROPS and v is not None}
            new_type = etype
            if decision == "create":
                new_type = str(e.get("type") or "").lower()
                props["rule"] = provisional + etype
            if flip and decision == "map":
                dst = self.atom(to)
                if dst is None or lib not in (dst.get("libraries") or []):
                    self.warnings.append(f"edge {e['id']}: flipped it would start at {to}, "
                                         f"not an atom of {lib} (down-only); left out")
                    continue
                frm, to = to, frm
            self.atom(frm)
            ops.append({"op": "remove_edge", "id": e["id"], "reason": self.reason})
            add = {"op": "add_edge", "from": frm, "type": new_type, "to": to,
                   "reason": self.reason}
            if props:
                add["props"] = props
            ops.append(add)
        self.needs_review.append({
            "what": "ruling", "ruling": {"library": lib, "verb": it["verb"],
                                         "from_category": it["from_category"],
                                         "to_category": it["to_category"],
                                         "ruling": self.args.decision, "type": etype,
                                         "flip": flip},
            "why": "record it with `mark` after the batch promotes (the same --decision, "
                   "--type, --flip, --details); close the ontology-review flag with "
                   "kb-resolve"})
        if not ops:
            self.warnings.append("no edge is waiting on this key: only the ruling is recorded "
                                 "(mark)")
            return []
        return [(lib, lib, ops)]

    def plan_cross_edge(self):
        """remove (or apply) / retarget one P8 edge (module docstring)."""
        it, decision = self.item, self.args.decision
        if decision not in ("apply", "remove", "retarget"):
            raise PlanError(f"a {CROSS_EDGE_KIND} item takes --decision keep, remove or "
                            "retarget")
        src = self.need_atom(it["from_uid"], "edge source")
        lib = self.library(it["from_uid"])
        out = self.c.outlinks(it["from_uid"])
        live = [n for n in out if (n.get("edge") or {}).get("id") == it["edge_id"]]
        if not live:
            self.stale.append(f"edge {it['edge_id']} from {it['from_uid']} is gone")
            raise PlanError(f"edge {it['edge_id']} is no longer in the graph; rebuild the "
                            "worklists")
        dst = self.atom(it["to_uid"])
        if dst is not None and set(dst.get("libraries") or []) <= {lib}:
            raise NothingToPlan(f"{it['to_uid']} is now in {lib} only: the edge no longer "
                                "crosses; mark the item keep")
        remove = next((self.op(a) for a in op_actions(it) if a["op"] == "remove_edge"),
                      {"op": "remove_edge", "id": it["edge_id"], "reason": self.reason})
        ops = [remove]
        if decision == "retarget":
            target = self.args.target
            if not target:
                raise PlanError("--decision retarget needs --target <uid>")
            t = self.need_atom(target, "retarget target")
            if t.get("retired"):
                raise PlanError(f"{target!r} is retired")
            if not set(t.get("libraries") or []) <= {lib}:
                raise PlanError(f"{target!r} belongs to {t.get('libraries')}: a {lib}-only "
                                f"atom may point only at {lib}-only atoms (P8)")
            etype = str(it["type"]).lower()
            if any((n.get("atom") or {}).get("uid") == target
                   and str((n.get("edge") or {}).get("type", "")).lower() == etype for n in out):
                self.warnings.append(f"{it['from_uid']} -> {target} is already {it['type']}: "
                                     "only the crossing edge is removed")
            else:
                ops.append({"op": "add_edge", "from": it["from_uid"], "type": etype,
                            "to": target, "reason": self.reason})
            self.needs_review.append({"what": "retarget", "edge_id": it["edge_id"],
                                      "why": f"check that {target} carries what "
                                             f"{it['to_uid']} did for this {it['type']} edge"})
        elif len(out) == 1:
            self.warnings.append(f"{it['from_uid']} has no other outgoing edge: the write "
                                 "layer refuses removing an org atom's last relationship; "
                                 "retarget instead")
        if src.get("retired"):
            raise PlanError(f"{it['from_uid']!r} is retired")
        return [(lib, lib, ops)]

    def retype_document(self, i, frm, to, rel_id):
        """``(doc_id or None, basis, candidates)``: the Document a typed edge cites.

        The worklist's draft cites the generic edge's id; the edge's evidence is the
        Document whose text supports the relation instead (pilot follow-up). Candidates
        are the Documents the ``from`` atom cites; preferred, in order: those the item's
        example for this edge names (``evidence_raw_paths``) and the ``to`` atom cites
        too, those the example names, those both atoms cite, any. Several left: the
        first by doc_id, and ``needs_review`` asks for the one with the supporting line."""
        docs = [d for d in self.documents(frm) if d.get("doc_id")]
        to_ids = {d.get("doc_id") for d in self.documents(to)}
        # the example of this edge: same ends, and its generic edge id among its values
        ex = next((e for e in self.item.get("examples") or []
                   if isinstance(e, dict) and e.get("from_uid") == frm and e.get("to_uid") == to
                   and (rel_id is None or rel_id in e.values())), None)
        paths = set((ex or {}).get("evidence_raw_paths") or [])
        named = [d for d in docs if paths & set(d.get("raw_paths") or [])]
        shared = [d for d in docs if d["doc_id"] in to_ids]
        tiers = (("example+shared", [d for d in named if d["doc_id"] in to_ids]),
                 ("example", named), ("shared", shared), ("from-atom", docs))
        basis, pick = next(((b, t) for b, t in tiers if t), ("none", []))
        pick = sorted(pick, key=lambda d: d["doc_id"])
        cands = [{"doc_id": d["doc_id"], "raw_paths": list(d.get("raw_paths") or [])
                  [:RAW_PATHS_PER_DOC]} for d in pick[:EVIDENCE_DOCS_PER_ATOM]]
        if not pick:
            self.needs_review.append({
                "action": i, "what": "evidence",
                "why": f"{frm} cites no readable Document: the typed edge carries no "
                       "evidence; find the supporting Document or leave the edge out"})
            return None, basis, cands
        if len(pick) > 1:
            self.needs_review.append({
                "action": i, "what": "evidence", "candidates": cands,
                "why": f"{len(pick)} Documents ({basis}) could support {frm} -> {to}: the "
                       f"plan cites {pick[0]['doc_id']}; keep the one whose line supports "
                       "the relation"})
        return pick[0]["doc_id"], basis, cands

    def plan_retype(self):
        types = dict(self.args.edge_type or [])
        groups = {}
        for i, action in self.selected():
            if action["op"] != "add_edge":
                raise ShapeError(f"retype action {i}: op {action['op']!r}, expected add_edge")
            op = self.op(action)
            # the draft's evidence is the generic source edge's id: provenance, not evidence
            rel_id = (op.get("props") or {}).get("evidence")
            t = op.get("type")
            if t == PLACEHOLDER_TYPE:
                t = types.get(rel_id) or self.args.type
                if not t:
                    raise PlanError(f"action {i}: the edge type is a placeholder; pass --type "
                                    f"or --edge-type {rel_id}=<type>, or leave it out with "
                                    "--select")
                op["type"] = t
            lib = self.library(op["from"])
            self.need_atom(op["to"], "add_edge target")
            out = self.c.neighbours(op["from"], "out")
            rel = [n for n in out if (n.get("edge") or {}).get("id") == rel_id]
            if rel_id and not rel:
                self.stale.append(f"action {i}: source edge {rel_id} from {op['from']} is "
                                  "gone; left out")
                continue
            have = [n for n in out if (n.get("atom") or {}).get("uid") == op["to"]
                    and str((n.get("edge") or {}).get("type", "")).lower() == str(t).lower()]
            if have:
                self.warnings.append(f"action {i}: {op['from']} -> {op['to']} is already "
                                     f"{t}; left out")
                continue
            props = dict(op.get("props") or {})
            props.pop("evidence", None)
            doc_id, basis, _ = self.retype_document(i, op["from"], op["to"], rel_id)
            if doc_id:
                props["evidence"] = doc_id
            if props:
                op["props"] = props
            else:
                op.pop("props", None)
            self.retype.append({"action": i, "from": op["from"], "type": t, "to": op["to"],
                                "from_edge": rel_id, "replaces": bool(self.args.replace
                                                                      and rel_id),
                                "evidence": doc_id, "evidence_basis": basis})
            ops = groups.setdefault(lib, [])
            ops.append(op)
            if self.args.replace and rel_id:
                ops.append({"op": "remove_edge", "id": rel_id, "reason": self.reason})
        if not groups:
            raise NothingToPlan("no retype action left to plan")
        return [(lib, lib, ops) for lib, ops in sorted(groups.items())]

    def _entity_library(self, uids):
        for u in uids:
            a = self.atom(u)
            if a is not None and len(a.get("libraries") or []) == 1:
                return a["libraries"][0]
        raise PlanError("no facet with a single library to file the entity op under")

    def plan_entity(self):
        acts = self.selected()
        if self.args.decision == "split":
            acts = [(i, a) for i, a in acts if a["op"] == "split_entity"]
        if not acts:
            raise NothingToPlan("the item has no draft action: review by hand "
                                f"({suggested_action(self.item)})")
        ops, lib = [], None
        for i, action in acts:
            op = self.live_rev(self.op(action), i)
            name = op["op"]
            if name == "split_entity":
                groups = self.args.facet_groups
                if groups is None:
                    groups = op["facet_groups"]
                    self.needs_review.append({
                        "action": i, "what": "facet_groups",
                        "why": "the worklist's first guess: refine the groups by hand"})
                op["facet_groups"] = groups
                try:
                    ent = self.c.get_entity(op["eid"])
                except kbapi.NotFound:
                    raise PlanError(f"entity {op['eid']!r} is gone; rebuild the worklists")
                live = sorted(f["uid"] for f in ent.get("facets") or [])
                flat = sorted(u for g in groups for u in g)
                if live != flat:
                    raise PlanError(f"split of {op['eid']}: groups {flat} do not partition its "
                                    f"live facets {live}")
                uids = [u for g in groups for u in g]
                self.uids.extend(u for u in uids if u not in self.uids)
                lib = lib or self._entity_library(uids)
            elif name == "merge_entities":
                uids = []
                for e in op["eids"]:
                    try:
                        ent = self.c.get_entity(e)
                    except kbapi.NotFound:
                        raise PlanError(f"entity {e!r} is gone; rebuild the worklists")
                    uids += [f["uid"] for f in ent.get("facets") or []]
                for u in uids:
                    self.atom(u)
                lib = lib or self._entity_library(uids)
            elif name == "update_atom":
                if self.args.counterpart:
                    op["patch"] = {"fields": {COUNTERPART: self.args.counterpart}}
                plib = self.patch_library(op)
                lib = plib if lib is None else lib
            else:
                if isinstance(op.get("uid"), str):
                    lib = lib or self.library(op["uid"])
            ops.append(op)
        for a in self.item.get("atoms") or self.item.get("facets") or []:
            if isinstance(a, dict) and a.get("uid"):
                self.atom(a["uid"])
        return [(lib, lib, ops)]

    def plan_split_atom(self):
        uid = self.item["uid"]
        orig = self.need_atom(uid, "atom")
        if orig.get("retired"):
            raise PlanError(f"{uid!r} is already retired")
        cat = orig.get("category") or self.item["category"]
        title = (orig.get("fields") or {}).get("title") or self.item["title"]
        parts = [p for p in self.item["parts"] if p.get("documents")]
        if len(parts) < 2:
            raise NothingToPlan(f"{uid}: fewer than two library parts with documents")
        fields = {k: v for k, v in (orig.get("fields") or {}).items()
                  if k not in PART_DROP_FIELDS and not k.startswith("provenance_")}
        fields["title"] = title
        sections = [list(s) for s in orig.get("sections") or []]
        refs = {}
        files = []
        for k, p in enumerate(parts, 1):
            lib = p["library"]
            ref = f"kb:{_slug(cat)}/{_slug(title, 60)}-{_slug(lib)}"
            refs[lib] = ref
            create = {"op": "create_atom", "ref": ref, "library": lib, "category": cat,
                      "fields": dict(fields), "sections": [list(s) for s in sections],
                      "documents": [d["doc_id"] for d in p["documents"]],
                      "reason": self.reason}
            self.needs_review.append({
                "ref": ref, "what": "reauthor",
                "why": f"copied from {uid}: rewrite fields and sections from this part's "
                       f"documents only ({lib}) with an atom author"})
            files.append([f"p{k}-{lib}", lib, [create]])
        first_part = parts[0]["library"]
        # outgoing edges: every part keeps them (an org-library atom needs one)
        outs = self.c.neighbours(uid, "out")
        for f in files:
            for n in outs:
                e, other = n.get("edge") or {}, (n.get("atom") or {}).get("uid")
                if other is None:
                    continue
                f[2].append({"op": "add_edge", "from": refs[f[1]],
                             "type": str(e.get("type", "")).lower(), "to": other,
                             "reason": self.reason})
            if not outs:
                self.warnings.append(f"{f[1]} part has no outgoing edge to copy: add one "
                                     "relationship before validating")
        # inbound edges: re-point to the part of the source's library
        extra = {}
        for n in self.c.backlinks(uid):
            e, src = n.get("edge") or {}, n.get("atom") or {}
            src_uid = src.get("uid")
            src_libs = list(src.get("libraries") or [])
            src_lib = src_libs[0] if len(src_libs) == 1 else None
            target = refs.get(src_lib) or refs[first_part]
            row = {"edge_id": e.get("id"), "type": str(e.get("type", "")).lower(),
                   "from_uid": src_uid, "from_libraries": src_libs,
                   "inferred": bool(e.get("inferred")), "repoint_to": target}
            self.backlinks.append(row)
            if src_lib is None:
                row["repoint_to"] = None
                self.warnings.append(f"inbound edge {e.get('id')} from {src_uid} "
                                     f"({src_libs}): not re-pointed (no single library)")
                continue
            if src_lib not in refs:
                self.needs_review.append({"edge_id": e.get("id"), "what": "repoint",
                                          "why": f"source library {src_lib} has no part; "
                                                 f"pointed at the {first_part} part"})
            ops = [{"op": "remove_edge", "id": e.get("id"), "reason": self.reason},
                   {"op": "add_edge", "from": src_uid, "type": row["type"], "to": target,
                    "reason": self.reason}]
            for f in files:
                if f[1] == src_lib:
                    f[2].extend(ops)
                    break
            else:
                extra.setdefault(src_lib, []).extend(ops)
        for lib, ops in sorted(extra.items()):
            files.append([f"r-{lib}", lib, ops])
        own = orig.get("libraries") or [first_part]
        files.append([f"z-retire-{own[0]}", own[0],
                      [{"op": "retire_atom", "uid": uid, "expected_rev": orig["rev"],
                        "reason": self.reason}]])
        self.warnings.append(
            f"retire_atom {uid}: {len(self.backlinks)} inbound edge(s) "
            f"({sum(1 for b in self.backlinks if b['repoint_to'])} re-pointed); any other "
            "reference to it (text, other graphs) dangles once it is retired")
        return [tuple(f) for f in files]

    def plan_rewrite(self):
        uid = self.item["uid"]
        a = self.need_atom(uid, "atom")
        lib = self.library(uid)
        prefixes = [m["path"] for m in self.item["mentions"]]
        hit = {h: t for h, t in a.get("sections") or []
               if any(p and p in (t or "") for p in prefixes)}
        fields = sorted(k for k, v in (a.get("fields") or {}).items()
                        if any(p and p in json.dumps(v, ensure_ascii=False) for p in prefixes))
        if not hit and not fields:
            raise NothingToPlan(f"{uid}: no section or field names {prefixes} any more")
        self.needs_review.append({
            "uid": uid, "what": "rewrite",
            "why": "the patch holds the current text: rewrite each passage without the "
                   f"out-of-library path {prefixes}" + (f"; fields too: {fields}" if fields
                                                         else "")})
        op = {"op": "update_atom", "uid": uid, "expected_rev": a["rev"],
              "patch": {"sections": dict(hit)}, "reason": self.reason}
        if fields:
            op["patch"]["fields"] = {k: a["fields"][k] for k in fields}
        return [(lib, lib, [op])]


def most_restrictive(libs):
    """The most restrictive of ``libs`` (the graph's ``restrictiveness``, then the
    configured library order), as kb-graph files a multi-library atom's transitions."""
    order = list(kblib.graph_settings().get("restrictiveness") or [])
    order += [x for x in kblib.libraries() if x not in order]
    return min(libs, key=lambda x: (order.index(x) if x in order else len(order), x))


def _ops_file(library, ops, reason):
    return {"raw_path": None, "doc_id": None, "library": library, "reason": reason,
            "status": V.EDITED, "ops": ops, "drops": [], "unbanked": [],
            "injection_reports": [], "open_questions_logged": False}


def _work_of(out):
    out = Path(out)
    return out.parent.parent if out.parent.name == "staging" else out.parent


def _parse_select(s):
    try:
        return [int(x) for x in s.split(",") if x.strip()]
    except ValueError:
        raise argparse.ArgumentTypeError(f"--select takes comma-separated indices, not {s!r}")


def _parse_edge_type(s):
    if "=" not in s:
        raise argparse.ArgumentTypeError("--edge-type takes <edge id>=<type>")
    k, v = s.split("=", 1)
    return k.strip(), v.strip()


def _parse_groups(s):
    p = Path(s)
    text = p.read_text(encoding="utf-8") if p.is_file() else s
    try:
        g = json.loads(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(f"--facet-groups is not JSON: {e}")
    if not (isinstance(g, list) and len(g) >= 2 and all(
            isinstance(x, list) and x and all(isinstance(u, str) for u in x) for x in g)):
        raise argparse.ArgumentTypeError("--facet-groups is a list of two or more uid lists")
    return g


# -------------------------------------------------------------------- workdir

def allocate_work_dir(date=None, kb=None):
    """Create and return ``<kb>/_state/work/rem-<date>-<x>/`` (with ``staging/`` and
    ``plans/``), ``<x>`` the letter after the highest used by a ``rem-<date>-*`` work
    dir or close record; never an existing name. PlanError when ``z`` is taken."""
    date = date or kblib.today()
    if not DATE_RE.match(date):
        raise PlanError(f"--date {date!r} is not YYYY-MM-DD")
    state = (Path(kb) if kb else kblib.kb_dir()) / kblib.STATE_DIRNAME
    work = state / kblib.WORK_DIRNAME
    closes = state / "batches"
    stem = f"{REM_PREFIX}-{date}-"
    used = {p.name for p in work.glob(stem + "*") if p.is_dir()} if work.is_dir() else set()
    used |= {p.stem for p in closes.glob(stem + "*.json")} if closes.is_dir() else set()
    taken = [REM_LETTERS.index(n[len(stem)]) for n in used
             if len(n) == len(stem) + 1 and n[len(stem)] in REM_LETTERS]
    work.mkdir(parents=True, exist_ok=True)
    for k in range(max(taken, default=-1) + 1, len(REM_LETTERS)):
        d = work / f"{stem}{REM_LETTERS[k]}"
        try:
            d.mkdir()          # exist_ok=False: a dir made since the scan is not reused
        except FileExistsError:
            continue
        (d / "staging").mkdir()
        (d / "plans").mkdir()
        return d
    raise PlanError(f"every {stem}<a..z> name is taken; use another date or clean up")


# -------------------------------------------------------------------- refresh

def run_cli(cmd):
    """Run one kb-graph CLI command; ``(returncode, stdout, stderr)``. Tests patch it."""
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    return proc.returncode, proc.stdout, proc.stderr


def _profile(arg):
    if arg:
        return arg
    if os.environ.get(kbapi.ENV_PROFILE):
        return os.environ[kbapi.ENV_PROFILE]
    try:
        return kblib.load_config().get("profile") or "main"
    except kblib.KblibError:
        return "main"


# ----------------------------------------------------------------------- main

def _parser():
    ap = argparse.ArgumentParser(description="Session 1 remediation worklists → ops files.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--kb", help="Knowledge Base kb dir (default kblib.kb_dir())")
        p.add_argument("--backend", choices=kbapi.BACKENDS)

    def ontology(p):
        p.add_argument("--ontology-dir", help="governed-emergence state dir (default config "
                                              "ontology_dir, else <kb>/_state/ontology)")
        p.add_argument("--ontology-only", action="store_true",
                       help="only the ontology-review items (no worklist directory)")

    p = sub.add_parser("list")
    ontology(p)
    p.add_argument("--dir", help="worklist directory (default <kbgraph_root>/worklists)")
    p.add_argument("--kind", action="append", help="list name or item kind (repeatable)")
    p.add_argument("--status", choices=("open", "done"))
    p.add_argument("--out")
    common(p)

    p = sub.add_parser("plan")
    p.add_argument("--item", required=True)
    p.add_argument("--reason", required=True,
                   help="replaces every \"<reason>\" placeholder; the file's reason")
    p.add_argument("--out", required=True, help="<work>/staging/<id>.ops.json")
    p.add_argument("--dir")
    p.add_argument("--decision", choices=DECISIONS, default="apply")
    p.add_argument("--select", type=_parse_select, help="action indices to plan (default all)")
    p.add_argument("--type", help="fills a retype action's \"<type>\" placeholder")
    p.add_argument("--edge-type", action="append", type=_parse_edge_type,
                   help="<source edge id>=<type> for one retype action (repeatable)")
    p.add_argument("--replace", action="store_true",
                   help="retype: also remove the source edge (default: typed edge beside it)")
    p.add_argument("--facet-groups", type=_parse_groups,
                   help="split_entity: the refined groups (JSON, or a file holding it)")
    p.add_argument("--counterpart", help="entity review: set this counterpart instead of null")
    p.add_argument("--facet-library",
                   help="counterpart patch on an atom of several libraries: the one to file "
                        "it under (default the most restrictive)")
    p.add_argument("--target", help="cross-library-target: the atom to retarget the edge to")
    p.add_argument("--flip", action="store_true",
                   help="ontology-review map: the type reads from the other end")
    ontology(p)
    p.add_argument("--plan-out", help="plan sidecar (default <work>/plans/<id>.plan.json)")
    common(p)

    p = sub.add_parser("refresh")
    p.add_argument("--out", help="default <kb>/_state/work/worklists-<date>/")
    p.add_argument("--profile")
    common(p)

    p = sub.add_parser("mark")
    p.add_argument("--item", required=True)
    p.add_argument("--decision", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--batch", help="the write-layer batch id that carried the change")
    p.add_argument("--dir")
    p.add_argument("--type", help="ontology-review: the mapped or created type")
    p.add_argument("--flip", action="store_true", help="ontology-review map: flipped")
    p.add_argument("--details", help="ontology-review create: JSON (or a file) with "
                                     "definition, direction, reads_as, inverse_reads_as, "
                                     "pairs, role, nearest, why_not_nearest")
    ontology(p)
    common(p)

    p = sub.add_parser("workdir")
    p.add_argument("--date", help="YYYY-MM-DD (default today)")
    common(p)
    return ap


def _emit(summary, code):
    summary["exit"] = code
    kblib.emit_summary(summary)
    return code


def _find(items, item_id):
    for it in items:
        if it["id"] == item_id:
            return it
    return None


def cmd_list(args):
    wdir = "(rulings only)" if args.ontology_only else \
        (Path(args.dir) if args.dir else default_dir())
    items, files = gather_items(args)
    done = done_ids(args.kb)
    want = _kinds_for(args.kind)
    rows, counts = [], {}
    for it in items:
        status = "done" if it["id"] in done else it["status"]
        c = counts.setdefault(it["kind"], {"open": 0, "done": 0, "total": 0})
        c[status if status in c else "open"] += 1
        c["total"] += 1
        if want and it["kind"] not in want:
            continue
        if args.status and status != args.status:
            continue
        rows.append({"id": it["id"], "kind": it["kind"], "status": status,
                     "label": _label(it), "suggested_action": suggested_action(it),
                     "actions": len(op_actions(it))})
    summary = {"cmd": "list", "dir": str(wdir), "files": files, "counts": counts,
               "items": len(rows)}
    report = dict(summary, rows=rows)
    if args.out:
        kblib.write_json(args.out, report)
        summary["out"] = args.out
    else:
        summary["rows"] = rows
    return _emit(summary, kblib.EXIT_OK if rows else kblib.EXIT_VACUOUS)


def cmd_plan(args, client):
    wdir = "(rulings only)" if args.ontology_only else \
        (Path(args.dir) if args.dir else default_dir())
    items, _ = gather_items(args)
    item = _find(items, args.item)
    summary = {"cmd": "plan", "item": args.item, "dir": str(wdir), "decision": args.decision}
    if item is None:
        summary["error"] = f"no item {args.item!r} in {wdir}"
        return _emit(summary, kblib.EXIT_FAIL)
    summary["kind"] = item["kind"]
    out = Path(args.out)
    work = _work_of(out)
    plan_out = Path(args.plan_out) if args.plan_out else work / "plans" / f"{item['id']}.plan.json"
    reason = f"remediate {kblib.today()}-{item['id']}: {args.reason}"
    if client is None:
        client = kbapi.connect(backend=args.backend)
    pl = Planner(client, item, args)
    pl.reason = reason
    try:
        groups = pl.plan()
    except NothingToPlan as e:
        summary["error"] = str(e)
        return _emit(summary, kblib.EXIT_VACUOUS)
    except PlanError as e:
        summary["error"] = str(e)
        return _emit(summary, kblib.EXIT_FAIL)
    written = []
    if groups:
        stem = out.name[:-len(OPS_SUFFIX)] if out.name.endswith(OPS_SUFFIX) else out.stem
        for suffix, lib, ops in groups:
            path = out if len(groups) == 1 else out.with_name(f"{stem}.{suffix}{OPS_SUFFIX}")
            kblib.write_json(path, _ops_file(lib, ops, reason))
            written.append({"path": str(path), "library": lib, "ops": len(ops)})
    plan = {"item": item["id"], "kind": item["kind"], "label": _label(item),
            "decision": args.decision, "suggested_action": suggested_action(item),
            "reason": reason, "files": written, "needs_review": pl.needs_review,
            "backlinks": pl.backlinks, "warnings": pl.warnings, "stale": pl.stale,
            "evidence": pl.evidence(),
            "examples": item.get("examples") if item["kind"] == "retype" else None,
            "retype": pl.retype if item["kind"] == "retype" else None,
            "no_change": args.decision in NO_CHANGE_DECISIONS}
    if args.decision == "confirm" and item["kind"] == "inferred-merge":
        plan["warnings"].append("API v1 has no op that confirms an inferred facet (request "
                                "R16): record the decision with `mark`; the item stays on "
                                "rebuilt lists until R16 lands")
    kblib.write_json(plan_out, plan)
    summary.update(files=[w["path"] for w in written], ops=sum(w["ops"] for w in written),
                   needs_review=len(pl.needs_review), backlinks=len(pl.backlinks),
                   warnings=len(pl.warnings), stale=len(pl.stale), plan=str(plan_out))
    # Stale targets are left out of the files written; exit 1 so the caller re-reads
    # (rebuild the list) before approving a plan that silently shrank.
    return _emit(summary, kblib.EXIT_FAIL if pl.stale else kblib.EXIT_OK)


def cmd_refresh(args, client=None):
    root = kblib.kbgraph_root().resolve()
    out = Path(args.out) if args.out else kblib.work_dir(f"worklists-{kblib.today()}")
    out = out.expanduser().resolve()
    summary = {"cmd": "refresh", "out": str(out)}
    if out == root or root in out.parents:
        summary["error"] = "refresh never writes inside the kb-graph checkout"
        return _emit(summary, kblib.EXIT_STOP)
    exe = root / ".venv" / "bin" / "kbgraph"
    profile = _profile(args.profile)
    summary["profile"] = profile
    out.mkdir(parents=True, exist_ok=True)
    runs = []
    for cmd in (["worklists", "build"], ["retype", "worklist"]):
        rc, so, se = run_cli([str(exe), *cmd, "--profile", profile, "--out", str(out)])
        runs.append({"cmd": " ".join(cmd), "exit": rc})
        if rc != 0:
            summary.update(runs=runs, error=f"kbgraph {' '.join(cmd)} failed: "
                                            f"{(se or so).strip()[-400:]}")
            return _emit(summary, kblib.EXIT_FAIL)
    src = root / "worklists" / CROSS_LIBRARY_MD
    if src.is_file():
        shutil.copyfile(src, out / CROSS_LIBRARY_MD)
    warnings = []
    try:
        if client is None:
            kw = {"profile": profile} if kbapi.resolve_backend(args.backend) == "kbgraph" \
                else {}
            client = kbapi.connect(backend=args.backend, **kw)
        cross = cross_edge_items(client)
        (out / f"{CROSS_EDGES}.jsonl").write_text(
            "".join(json.dumps(i, ensure_ascii=False) + "\n" for i in cross), encoding="utf-8")
        runs.append({"cmd": "recheck (kbapi)", "exit": 0, "items": len(cross)})
    except (kbapi.KbapiError, NotImplementedError) as e:
        warnings.append(f"{CROSS_EDGES}.jsonl not rebuilt: {type(e).__name__}: {e}")
    try:
        snap = ontology_items(kb_rulings.Paths(args.kb))
        (out / f"{ONTOLOGY_KIND}.jsonl").write_text(
            "".join(json.dumps(i, ensure_ascii=False) + "\n" for i in snap), encoding="utf-8")
        runs.append({"cmd": "rulings (ontology-review)", "exit": 0, "items": len(snap)})
    except (OSError, kblib.KblibError) as e:
        warnings.append(f"{ONTOLOGY_KIND}.jsonl not written: {type(e).__name__}: {e}")
    items, files = load_items(out)
    counts = {}
    for it in items:
        counts[it["kind"]] = counts.get(it["kind"], 0) + 1
    summary.update(runs=runs, files=files, counts=counts)
    if warnings:
        summary["warnings"] = warnings
    return _emit(summary, kblib.EXIT_OK)


def cmd_workdir(args):
    summary = {"cmd": "workdir"}
    try:
        d = allocate_work_dir(args.date, args.kb)
    except PlanError as e:
        summary["error"] = str(e)
        return _emit(summary, kblib.EXIT_FAIL)
    state = d.parent.parent
    summary.update(work=str(d), batch=d.name, staging=str(d / "staging"),
                   plans=str(d / "plans"),
                   close_record=str(state / "batches" / f"{d.name}.json"))
    return _emit(summary, kblib.EXIT_OK)


def mark_ontology(args, item, summary):
    """Record the operator's ruling for an ontology-review item (kb_rulings store)."""
    if args.decision not in ONTOLOGY_DECISIONS:
        raise PlanError(f"an {ONTOLOGY_KIND} item is closed by a ruling: --decision "
                        f"{' | '.join(ONTOLOGY_DECISIONS)}")
    if args.decision in ("map", "create") and not args.type:
        raise PlanError(f"--decision {args.decision} needs --type")
    paths = kb_rulings.Paths(args.kb, args.ontology_dir)
    row = {"key": kb_rulings.key_of(item["library"], item["verb"], item["from_category"],
                                    item["to_category"]),
           "library": item["library"], "verb": item["verb"],
           "from_category": item["from_category"], "to_category": item["to_category"],
           "ruling": args.decision, "reasoning": args.reason, "source": "operator",
           "replaces_ruling": item["ruling"], "batch": args.batch}
    if args.type:
        row["type"] = args.type
    if args.flip:
        row["flip"] = True
    if args.details:
        extra = kblib.read_json(args.details) if Path(args.details).is_file() \
            else json.loads(args.details)
        for k in kb_rulings.RULING_KEYS:
            if k in extra and k not in ("ruling", "type", "flip"):
                row[k] = extra[k]
    if args.decision == "create":
        missing = [k for k in ("definition", "direction", "reads_as") if not row.get(k)]
        if missing:
            raise PlanError(f"--decision create needs --details with {missing}")
    rec = kb_rulings.record_ruling(paths, row)
    kb_rulings.append_operator_resolution(paths, item["ruling"], rec)
    summary.update(ruling_id=rec["id"], rulings=str(paths.rulings),
                   note="close the ontology-review flag with kb-resolve")


def cmd_mark(args):
    items, _ = gather_items(args)
    item = _find(items, args.item)
    summary = {"cmd": "mark", "item": args.item}
    if item is None:
        summary["error"] = f"no item {args.item!r}"
        return _emit(summary, kblib.EXIT_FAIL)
    if item["kind"] == ONTOLOGY_KIND:
        try:
            mark_ontology(args, item, summary)
        except (PlanError, ValueError) as e:
            summary["error"] = str(e)
            return _emit(summary, kblib.EXIT_FAIL)
    row = {"item": item["id"], "kind": item["kind"], "label": _label(item),
           "decision": args.decision, "reason": args.reason, "batch": args.batch,
           "at": kblib.now_iso()}
    path = state_path(args.kb)
    kblib.append_jsonl(path, row)
    summary.update(state=str(path), decision=args.decision)
    return _emit(summary, kblib.EXIT_OK)


@kblib.stops_on_config_error
def main(argv=None, client=None):
    args = _parser().parse_args(argv)
    try:
        if args.cmd == "list":
            return cmd_list(args)
        if args.cmd == "mark":
            return cmd_mark(args)
        if args.cmd == "workdir":
            return cmd_workdir(args)
        if client is None and argv is None:
            kbapi.reexec_if_needed(args.backend)
        if args.cmd == "refresh":
            return cmd_refresh(args, client)
        return cmd_plan(args, client)
    except ShapeError as e:
        return _emit({"cmd": args.cmd, "error": f"unknown worklist shape (A13): {e}"},
                     kblib.EXIT_STOP)
    except NotImplementedError as e:
        return _emit({"cmd": args.cmd, "error": f"live backend not available: {e}"},
                     kblib.EXIT_STOP)
    except kbapi.KbapiError as e:
        return _emit({"cmd": args.cmd, "error": f"{type(e).__name__}: {e}"}, kblib.EXIT_FAIL)


if __name__ == "__main__":
    sys.exit(main())
