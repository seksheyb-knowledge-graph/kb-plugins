#!/usr/bin/env python3
"""
kbapi.py — the one adapter between kb-pipeline and kb-graph (docs/design.md §3).

This is the ONLY module in the plugin allowed to import ``kbgraph``. Every other
script calls ``kbapi.connect(...)`` and talks to the client it returns.

Backends
--------
- ``fake``    ``tests/fake_kbapi.FakeClient``: in memory, models the behaviour of
              kb-graph API v1 that the scripts branch on (revisions,
              ``expected_rev``, all-or-nothing batches, library scope, the gates).
- ``kbgraph`` ``KbgraphClient``: kb-graph API v1 (``kb-graph/docs/api.md``, git tag
              ``api-v1``) in process: the Python write facade
              ``kbgraph.write.Session`` and the read functions ``kbgraph.read.*``.
              Scripts re-exec under the config's ``python`` (kb-graph's ``.venv``)
              when ``kbgraph`` is not importable (``reexec_if_needed``). The MCP
              server is for agents and kb-query only; scripts never call it.

Vocabulary
----------
Callers keep ONE op vocabulary (``OP_REQUIRED``; ``skills/kb-ingest/references/
ops-spec.md``): flat op objects ``{"op": name, <args>}``, the Session 1 tool names
plus ``ref`` on ``create_atom``. ``KbgraphClient`` translates them to API v1
(``{"op", "args"}``, registry argument names, ``{"$ref": i}``):

==========================  =================================================
plugin                      API v1
==========================  =================================================
``create_atom.ref``         dropped; later ops naming the ref get ``{"$ref": i}``
``add_edge`` from a ref     folded into that ``create_atom``'s inline ``edges``
                            (API v1 validates a new atom with its relationships)
``add_edge.from`` / ``to``  ``from_uid`` / ``to_uid``
``update_edge.id`` etc.     ``edge_id``
``update_atom.documents``   ``patch.add_documents``
``mark_contradiction``      ``other_uid_or_doc`` → ``other``; ``reason`` = batch reason
``  .other_uid_or_doc``     when the op has none (API v1 never defaults it)
``evidence: "<doc_id>"``    ``evidence: ["<doc_id>"]``
``register_document.doc_id`` checked against the hash the write layer computes
``resolve_flag.note``       defaults to the op's / batch's reason
``mark_contradiction.ref``  dropped; a later ``resolve_flag.flag_id`` naming it gets
                            ``{"$ref": i, "field": "flag_id"}`` (api.md §3.4)
``raise_flag.ref``          dropped; a later ``resolve_flag.flag_id`` gets ``{"$ref": i}``
``raise_flag.atoms[]``      a create's ref becomes ``{"$ref": i}``
``clear_stale.evidence``    a string becomes a one-item list
``add_event.evidence``      a string becomes a one-item list (atlas v2)
``add_outcome``             one outcome record on an atom (atlas v2): ``uid``, ``metric``,
                            ``value``, ``standing``, ``document``, ``quote``; passes through
``link_document``           ``archive_reason`` and ``create_atom.archive_reasons`` pass
                            through (API v1.1 §9.8, D6)
==========================  =================================================

Writes are batches only: ``stage_batch(ops, reason)`` → ``validate_batch`` →
``promote_batch`` (or ``discard_batch``). ``stage_batch`` refuses a malformed op
list (unknown op, unknown or missing argument, non-integer ``expected_rev``) with
``BatchRejected`` carrying a report, as API v1's ``stage_batch`` does. Hard delete
is the two-step ``request_hard_delete`` / ``confirm_hard_delete``.

Validate report (the plugin's shape; references/kbapi-assumptions.md A4)::

    {"batch_id": str,
     "ok": bool,                 # no violation, no failing gate, checked > 0
     "op_results": [{"index": int, "ref_or_uid": str | None,
                     "violations": [{"code", "message", "field"?, "rule_source"?,
                                     "expected_rev"?, "current_rev"?}]}],
     "gates": [{"name": str, "checked": int, "failures": [...],
                "report_only"?: bool, "applicable"?: bool, "reports"?: [...]}],
     "checked": int,
     "warnings": [{"source": <gate> | "op", "index"?: int, "kind", "message",
                   "subject"}]}

``warnings`` never affect ``ok``: the report-only gates' reports (API v1.1 §9.8 P7,
``counterpart_join`` -> kind ``counterpart-join``, ``recycled_outcome`` ->
``recycled-outcome``) and each op's write-layer warnings (e.g. a dispute adopted by
``mark_contradiction``). The edge check between libraries is blocking: an op violation
``cross-library-target`` (contract 2.0: down-only, an edge never points at a more private
atom; a 1.x contract: P8). ``rule_source`` names the contract file KB-relative as the
v2 contract lays it out (``contract_rule_source``).

Violation codes are API v1's (``validation_failed`` violations such as
``required-field``, ``single-library``, ``category``, ``identity``, ``retired``;
error codes ``rev_mismatch``, ``not_found``, ``permission_denied``,
``depends_on_failed_op``) plus the adapter's ``unknown-op``, ``unknown-arg``,
``missing-arg``, ``bad-arg`` (shape, at stage) and ``doc-id-mismatch``.
Gates: the plugin's ``reconciliation`` (every edge's target resolves),
``path_collision`` (each ``ref`` created once and not an existing uid) and
``zero_checked``, then the write layer's (``identity``, ``revisions``,
``libraries``, ``decay_sweep``; its ``reconciliation`` failures merge into ours).

Read shapes (A20): single lookups return a dict; ``list_atoms``,
``list_entities`` and ``search`` return a page ``{"items", "total", "limit",
"offset"}``; other list reads return a list. Invisible = absent (A21): ``get_*``,
``history``, ``timeline``, ``as_of``, ``neighbours`` raise ``NotFound``;
``document_by_*`` return ``None``.
"""
import abc
import copy
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
PLUGIN_DIR = SCRIPTS_DIR.parent
TESTS_DIR = PLUGIN_DIR / "tests"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402

BACKENDS = ("kbgraph", "fake")
ENV_BACKEND = "KBAPI_BACKEND"
ENV_REEXECED = "KBAPI_REEXECED"
ENV_ACTOR = "KBAPI_ACTOR"
ENV_PROFILE = "KBAPI_PROFILE"


def export_instance_env(config=None, for_write=False):
    """Pass the instance root to the kbgraph process: set ``KB_INSTANCE_DIR`` in this
    process's environment from the config's ``instance_dir`` when the environment does not
    already set it (the environment wins). In-process imports of ``kbgraph``, the re-exec
    under kb-graph's interpreter and every ``kbgraph`` subprocess inherit it, so the atlas
    package resolves its config, contract and env file itself, its KB root included: any
    ``KBGRAPH_KB_ROOT`` (kb-pipeline's ``--kb`` pin, or an exported one) is moved out of the
    way first (``kblib.release_kb_root_for_instance``; 3.2.1), because kbgraph refuses one
    that differs from the instance's ``drive_root``. Returns the value or None."""
    val = kblib.instance_dir(config)   # raises InstanceConflict when env and config differ
    if val:
        os.environ[kblib.ENV_INSTANCE_DIR] = val
        kblib.release_kb_root_for_instance()
    elif for_write and resolve_backend() == "kbgraph":
        raise kblib.InstanceConflict(
            "kb-pipeline: no instance configured; set instance_dir in kb-pipeline.json")
    return val


def audiences():
    """``{audience: {"libraries": (...), "can_write": bool}}`` via ``kblib.audiences()``:
    from kb-graph (``kbgraph.scope``) when the kbgraph backend is importable,
    else kb-graph's ``config/audiences.yaml`` or the plugin config's stand-in."""
    return kblib.audiences()


def audience_choices():
    """Sorted audience names for argparse ``choices=``, or None when they cannot be
    read yet (the script then stops with exit 2 when it connects)."""
    try:
        return sorted(audiences())
    except kblib.KblibError:
        return None


# ---------------------------------------------------------------- vocabulary
# Batch ops: API v1's write registry (kb-graph docs/api.md §3.2) in the plugin's
# argument names. Required arguments; `reason` is optional on every op (the batch
# reason applies; for mark_contradiction the adapter passes it explicitly).
OP_REQUIRED = {
    # atoms
    "create_atom": ("library", "category", "fields", "sections", "documents"),
    "update_atom": ("uid", "expected_rev", "patch"),
    "retire_atom": ("uid", "expected_rev"),
    "restore_atom": ("uid",),
    # edges
    "add_edge": ("from", "type", "to"),
    "update_edge": ("id", "expected_rev", "patch"),
    "remove_edge": ("id",),
    # transitions
    "transition_status": ("uid", "expected_rev", "to_status", "event_date", "evidence"),
    "set_stage": ("uid", "expected_rev", "key", "value", "evidence"),
    "set_stale": ("uid", "expected_rev", "stale", "date", "evidence"),
    "set_operator_ignore": ("uid", "expected_rev", "ignored", "date", "evidence"),
    "needs_review_sweep": ("today",),
    # atlas v2 (contract 2.0): dated activity on an atom as an Event with an actor;
    # the atom's facts do not change (kbgraph.write.records.add_event)
    "add_event": ("uid", "date", "text", "done_by", "evidence"),
    # atlas v2 (pre-4a): one outcome record on an atom, by document. Idempotent (the same
    # five values again is a no-op) and it never touches another document's records; the
    # rev of the atom does not change (kbgraph.write.records.add_outcome). An ingest author
    # uses it, one op per record, instead of `update_atom` `fields.outcomes`.
    "add_outcome": ("uid", "metric", "value", "standing", "document", "quote"),
    # documents
    "register_document": ("raw_path", "library"),
    "link_document": ("uid", "doc_id", "expected_rev"),
    "unlink_document": ("uid", "doc_id", "expected_rev"),
    "record_ledger": ("doc_id", "library", "status", "reason"),
    # entities
    "merge_entities": ("eids",),
    "split_entity": ("eid", "facet_groups"),
    "attach_facet": ("uid", "eid"),
    "rename_entity": ("eid", "name"),
    "set_entity_aliases": ("eid", "add", "remove"),
    # flags
    "mark_contradiction": ("uid", "expected_rev", "other_uid_or_doc"),
    "resolve_flag": ("flag_id", "decision"),
    # API v1.1 round 2 (kb-graph docs/api.md §9.8): review flags and decay
    "raise_flag": ("kind", "text"),
    # the type recogniser (atlas): a type-proposal Flag; no type is created
    "propose_type": ("proposed_type", "nearest", "why", "example", "section", "documents"),
    "mark_stale": ("uid", "expected_rev", "reason"),   # reason is the lifecycle_reason:
    "clear_stale": ("uid", "expected_rev", "evidence", "valid_as_of"),  # never a default
    # tags
    "add_tags": ("uid", "expected_rev", "tags"),
    "remove_tags": ("uid", "expected_rev", "tags"),
    "rename_tag": ("old", "new"),
}
OP_OPTIONAL = {
    "create_atom": ("ref", "edges", "archive_reasons"),
    "update_atom": ("documents", "strict"),
    "add_edge": ("props",),
    "set_stage": ("event_date",),
    "needs_review_sweep": ("days", "dry_run"),
    "register_document": ("doc_id", "file_name"),
    "link_document": ("archive_reason",),
    "record_ledger": ("raw_path", "duplicate_of"),
    "merge_entities": ("keep", "force_kind"),
    "attach_facet": ("force_kind",),
    "rename_entity": ("expected_rev",),
    "set_entity_aliases": ("expected_rev",),
    "mark_contradiction": ("evidence", "ref"),
    "resolve_flag": ("note",),
    "raise_flag": ("atoms", "documents", "ref"),
    "propose_type": ("atoms", "ref"),
    "mark_stale": ("as_of",),
    # `kind: "stage_change"` is the stage-change form (a pursuit's stage moved): `stage`
    # (required with it) and `from_stage`; no other kind takes either.
    "add_event": ("event_reason", "kind", "stage", "from_stage"),
}
# add_event's stage-change form (atlas v2, pre-4a): the `kind` that carries `stage`.
STAGE_CHANGE_KIND = "stage_change"
OPS = tuple(OP_REQUIRED)
# Every op is an API v1 op; the plugin adds none (record_ledger is API v1's, §3.2).
SESSION1_OPS = OPS
ADDED_OPS = ()

EXPECTED_REV_OPS = tuple(op for op, req in OP_REQUIRED.items() if "expected_rev" in req)
LEDGER_STATUSES = ("dropped", "duplicate", "quarantined", "superseded")
FED_STATUSES = ("ingested",)
RESOLVE_DECISIONS = ("retract", "keep_disputed", "supersede", "merge")
# raise_flag kinds (API v1.1 §9.8, kbgraph.write.flags.REVIEW_KINDS); `contradiction`
# stays mark_contradiction's.
REVIEW_FLAG_KINDS = ("state-transition", "possible-involvement", "quarantine",
                     "gap-candidate", "unbanked-proof-point", "ontology-review")
# `ontology-review` (atlas v2, governed emergence): a relation the arbiter could not rule
# on; raised by kb-ingest's proposals step (scripts/kb_rulings.py). The server accepts it
# once kbgraph.write.flags.REVIEW_KINDS lists it (Wave 2 server track).
# Ops that open a Flag: a later resolve_flag.flag_id may name the op's `ref`.
FLAG_OPS = ("mark_contradiction", "raise_flag", "propose_type")
# propose_type's one-line text arguments (the server collapses their whitespace).
PROPOSAL_TEXT_ARGS = ("proposed_type", "nearest", "why", "example", "section")
# mark_stale's reason must satisfy the manifest's stale exception; the contract wording.
STALE_PREFIX = "Stale:"
# Report-only server gates (API v1.1 §9.8 P7): never fail; their reports are the
# validate report's `warnings`.
REPORT_ONLY_GATES = ("counterpart_join", "recycled_outcome")
# The blocking edge check (P8, the write layer's): an op violation with this code. The
# rule's library and exempt type are the write layer's (kbgraph.write.validate), not ours.
CROSS_LIBRARY_TARGET = "cross-library-target"

GATES = ("reconciliation", "path_collision", "zero_checked")
# Edge-type semantics in list_edge_types (API v1.1 §9.7, request R1). A null role is
# "not declared": the plugin treats the type as generic.
EDGE_SEMANTIC_FIELDS = ("definition", "direction", "reads_as", "pairs", "role")
EDGE_ROLES = ("evidence", "membership", "assignment", "dependency", "usage", "contradiction",
              "supersession", "generic")
EDGE_DIRECTIONS = ("directed", "symmetric")
CONTRACT_PARTS = ("manifest", "rules", "queries", "edges")
# Args that name an atom: where a create's `ref` is replaced by `{"$ref": i}`.
_REF_ARGS = ("uid", "from", "to", "other_uid_or_doc")
_REF_LIST_ARGS = ("atoms",)     # raise_flag, propose_type


# ---------------------------------------------------------------------- errors

class KbapiError(Exception):
    """Base for adapter errors. Scripts map it to EXIT_FAIL unless noted."""


class NotFound(KbapiError):
    """No such item, or the audience cannot see it (A21: the two are not told apart)."""


class ScopeError(KbapiError):
    """The audience may not do this: a write or admin call from a non-writing audience
    (API v1 ``permission_denied``)."""


class BatchStateError(KbapiError):
    """The batch is in the wrong status for that step (API v1 ``batch_state``)."""


class Unsupported(KbapiError):
    """API v1 has no call for this; ``.request`` names the api-requests.md entry."""

    def __init__(self, message, request=None):
        super().__init__(message)
        self.request = request


class BatchRejected(KbapiError):
    """A batch was refused and nothing changed: ``stage_batch`` found a malformed op,
    or ``promote_batch`` a failing op or gate. ``.report`` holds the report."""

    def __init__(self, message, report=None):
        super().__init__(message)
        self.report = report


class RevConflict(BatchRejected):
    """An op's ``expected_rev`` no longer matches the current rev; nothing was changed.

    ``.conflicts`` lists ``{"index", "uid", "expected_rev", "current_rev"}``
    (API v1 ``rev_mismatch`` names the live rev ``current_rev``).
    """

    def __init__(self, message, report=None, conflicts=None):
        super().__init__(message, report)
        self.conflicts = conflicts or []


# ------------------------------------------------------------- shape checks

def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


# Contract 2.0 keeps the pre-cutover source texts under <kb>/contract/origin/ (sources
# `base: origin`), but kb-graph's rule_source still names a seed or override file as the
# vault-relative path it had in 1.x (`team/_state/contract.json#floors`). These are the
# 1.x roots (wiki-my, wiki-org, wiki-team before the vault rename).
_V1_SOURCE_RE = re.compile(r"^(?:wiki-)?(my|org|team)/")


def contract_rule_source(src):
    """A violation's ``rule_source`` as a KB-relative path of the v2 contract: a 1.x
    vault path (``team/_state/contract.json#floors``, ``wiki-my/...``) becomes
    ``contract/origin/team/_state/contract.json#floors``; a bare ``CHANGES.md#…``
    becomes ``contract/CHANGES.md#…``. Anything else (already ``contract/…``, a module
    name such as ``kbgraph.write.validate``) is returned unchanged."""
    if not isinstance(src, str) or not src:
        return src
    m = _V1_SOURCE_RE.match(src)
    if m:
        return f"contract/origin/{m.group(1)}/{src[m.end():]}"
    if src.startswith("CHANGES.md"):
        return "contract/" + src
    return src


def contract_rule_sources(rows):
    """``contract_rule_source`` on every ``violations[].rule_source`` of ``rows`` (the
    items of conformance / recheck / client_soft_checks), in place; returns ``rows``."""
    for row in rows or []:
        for v in (row.get("violations") or []) if isinstance(row, dict) else []:
            if isinstance(v, dict) and "rule_source" in v:
                v["rule_source"] = contract_rule_source(v["rule_source"])
    return rows


def _v(code, message, **extra):
    out = {"code": code, "message": message}
    out.update({k: v for k, v in extra.items() if v is not None})
    if "rule_source" in out:
        out["rule_source"] = contract_rule_source(out["rule_source"])
    return out


def dispute_of(op, result):
    """Which atom a promoted ``mark_contradiction`` disputed, from its write result:
    ``{"uid", "disputed_uid", "moved_to_private_side", "flag_id", "edge_id"}``. Contract
    2.0 stores a contradiction between libraries on the MORE PRIVATE atom: when ``op``'s
    ``other_uid_or_doc`` is more private than ``op.uid``, kb-graph marks the other atom
    disputed, anchors the Flag and the edge's source on it, leaves ``uid`` unchanged and
    returns ``disputed_uid`` (that atom) with ``moved_to_private_side: true``. Never assume
    ``uid``; a kb-graph before that change returns no ``disputed_uid`` and the dispute is
    on ``subject_id`` (= ``uid``)."""
    result = result or {}
    uid = op.get("uid") if isinstance(op, dict) else None
    disputed = result.get("disputed_uid") or result.get("subject_id") or uid
    moved = result.get("moved_to_private_side")
    if moved is None:
        moved = bool(uid and disputed and disputed != uid)
    return {"uid": uid, "disputed_uid": disputed, "moved_to_private_side": bool(moved),
            "flag_id": result.get("flag_id"), "edge_id": result.get("edge_id")}


def ref_or_uid(op):
    """The id an op result row names: ``ref``, ``uid``, ``id``, ``doc_id``,
    ``raw_path``, ``eid``, ``flag_id``, or ``"<from>-><to>"`` for an edge."""
    if not isinstance(op, dict):
        return None
    for k in ("ref", "uid", "id", "doc_id", "raw_path", "eid", "flag_id"):
        if k == "ref" and op.get("op") != "create_atom":
            continue        # a flag ref (FLAG_OPS) names no atom
        if isinstance(op.get(k), str):
            return op[k]
    if "from" in op:
        return f"{op.get('from')}->{op.get('to')}"
    if op.get("op") in ("raise_flag", "propose_type"):
        for k in ("atoms", "documents"):
            if isinstance(op.get(k), list) and op[k] and isinstance(op[k][0], str):
                return op[k][0]
    return None


def shape_violations(op):
    """Violations of one op's shape (name, argument names, ``expected_rev`` type)."""
    if not isinstance(op, dict):
        return [_v("bad-op", "op is not an object")]
    name = op.get("op")
    if name not in OP_REQUIRED:
        return [_v("unknown-op", f"unknown op {name!r}; expected one of {sorted(OPS)}")]
    allowed = set(OP_REQUIRED[name]) | set(OP_OPTIONAL.get(name, ())) | {"op", "reason"}
    out = [_v("unknown-arg", f"{name} takes no argument {k!r}", field=k)
           for k in op if k not in allowed]
    for a in OP_REQUIRED[name]:
        if a not in op:
            out.append(_v("missing-arg", f"{name} needs {a!r}", field=a))
    if "expected_rev" in op and not (_is_int(op["expected_rev"])
                                     or (op["expected_rev"] is None
                                         and "expected_rev" not in OP_REQUIRED[name])):
        out.append(_v("bad-arg", "expected_rev must be an integer", field="expected_rev"))
    if name in ("create_atom",) + FLAG_OPS and "ref" in op \
            and not isinstance(op["ref"], str):
        out.append(_v("bad-arg", "ref must be a string", field="ref"))
    for k in ("atoms", "documents"):
        if name in ("raise_flag", "propose_type") and k in op and not (
                isinstance(op[k], list) and all(isinstance(x, str) for x in op[k])):
            out.append(_v("bad-arg", f"{k} must be a list of ids", field=k))
    if name == "link_document" and op.get("archive_reason") is not None \
            and not isinstance(op["archive_reason"], str):
        out.append(_v("bad-arg", "archive_reason must be a string", field="archive_reason"))
    if name == "create_atom" and op.get("archive_reasons") is not None and not (
            isinstance(op["archive_reasons"], dict)
            and all(isinstance(v, str) for v in op["archive_reasons"].values())):
        out.append(_v("bad-arg", "archive_reasons must be {doc_id: reason}",
                      field="archive_reasons"))
    return out


def check_shapes(ops, batch_id=None):
    """Raise BatchRejected (with a report) when any op is malformed; else return."""
    if not isinstance(ops, list):
        raise KbapiError("ops must be a list")
    rows = [{"index": i, "ref_or_uid": ref_or_uid(o), "violations": shape_violations(o)}
            for i, o in enumerate(ops)]
    if any(r["violations"] for r in rows):
        report = {"batch_id": batch_id, "ok": False, "op_results": rows,
                  "gates": [{"name": g, "checked": 0, "failures": []} for g in GATES],
                  "checked": len(ops)}
        raise BatchRejected("stage_batch refused malformed ops; nothing was staged", report)


FLAG_ORDERS = ("subject", "unknown")


def flag_row(f):
    """Map one API ``flags`` row to kbapi's: adds ``uid``, ``other`` and ``order``.

    API v1 returns ``atoms`` sorted by uid and no subject, so the first atom is the
    disputed one only by accident: ``uid`` / ``other`` are then the first and second
    atom (``other`` None when the other side is a document) and ``order`` is
    ``"unknown"``. Once kb-graph returns request R12's ``subject_uid`` / ``other_uid``
    / ``other_doc_id`` (feature-detected on the row), ``uid`` is the disputed atom,
    ``other`` the other atom or the document's doc_id, and ``order`` is ``"subject"``.
    Every other key (R12's ``note`` included) passes through unchanged."""
    row = dict(f)
    if "subject_uid" in f:
        row["uid"] = f.get("subject_uid")
        row["other"] = f.get("other_uid") or f.get("other_doc_id")
        row["order"] = "subject"
    else:
        atoms = [a.get("uid") if isinstance(a, dict) else a for a in f.get("atoms") or []]
        row["uid"] = atoms[0] if atoms else None
        row["other"] = atoms[1] if len(atoms) > 1 else None
        row["order"] = "unknown"
    return row


def empty_gates():
    return {g: {"name": g, "checked": 0, "failures": []} for g in GATES}


def gate_warnings(gates):
    """The validate report's ``warnings`` from its report-only gates (API v1.1 §9.8 P7:
    ``counterpart_join``, ``recycled_outcome``; any gate marked ``report_only``): one
    ``{"source": <gate>, "kind", "message", "subject"}`` per report. They never fail a
    batch; a writer reads them before promote."""
    out = []
    for g in gates or []:
        if not g.get("report_only"):
            continue
        for r in g.get("reports") or []:
            out.append({"source": g.get("name"), "kind": r.get("kind"),
                        "message": r.get("message"), "subject": r.get("subject")})
    return out



# ------------------------------------------------------------ client interface

class KbClient(abc.ABC):
    """The client interface every backend implements (design §3 table).

    ``libraries`` arguments take ``"all"`` (default), one library name, or a list;
    the effective set is the audience's libraries ∩ the request (an unknown
    library name raises KbapiError; a known one outside the audience is dropped).
    """

    def __init__(self, audience=None, audiences=None, libraries=None):
        """``audiences`` / ``libraries`` default to the graph's configuration
        (``kblib.audiences()`` / ``kblib.libraries()``); the fake passes its own.
        ``audience`` None means the writing audience (``kblib.writer_audience``)."""
        auds = audiences if audiences is not None else kblib.audiences()
        if audience is None:
            audience = kblib.writer_audience(auds)
        if audience not in auds:
            raise KbapiError(f"unknown audience {audience!r}; expected one of {sorted(auds)}")
        self.audience = audience
        self.audiences_map = {k: dict(v) for k, v in auds.items()}
        self.known_libraries = tuple(libraries) if libraries is not None else \
            tuple(kblib.libraries())
        self.audience_libraries = frozenset(auds[audience]["libraries"])
        self.can_write = bool(auds[audience]["can_write"])

    # -- scope helpers (concrete) -------------------------------------------

    def effective_libraries(self, libraries="all"):
        if libraries is None or libraries == "all":
            return frozenset(self.audience_libraries)
        if isinstance(libraries, str):
            libraries = [libraries]
        req = list(libraries)
        bad = [x for x in req if x not in self.known_libraries]
        if bad:
            raise KbapiError(f"unknown libraries {bad!r}; expected 'all' or a list of "
                             f"{list(self.known_libraries)}")
        return frozenset(self.audience_libraries) & frozenset(req)

    def require_write(self):
        if not self.can_write:
            raise ScopeError(f"audience {self.audience!r} cannot write")

    # -- contract (graph configuration) -------------------------------------

    def libraries(self):
        """The graph's library names, in configured order."""
        return tuple(self.known_libraries)

    def audiences(self):
        """``{audience: {"libraries": (...), "can_write": bool}}``."""
        return {k: dict(v) for k, v in self.audiences_map.items()}

    @abc.abstractmethod
    def get_contract(self, library, part=None):
        """A library's compiled contract manifest (``part`` None or ``"manifest"``),
        the server parts ``"rules"`` / ``"queries"`` (``{file: markdown}``) and
        ``"edges"``, or one dotted key of the manifest (``"enums.status"``)."""

    @abc.abstractmethod
    def contract_version(self):
        """The contract the write layer applies: ``{semver, fingerprint, version}``
        (kb-graph API v1.1 ``contract_version``; every Batch and Revision is stamped
        with ``version``)."""

    # -- discovery (A2) -------------------------------------------------------

    @abc.abstractmethod
    def graph_stats(self, libraries="all"):
        """Counts of atoms, edges, documents, entities, events per library."""

    @abc.abstractmethod
    def list_libraries(self):
        """``[{"name", "atoms"}]`` for the audience's libraries."""

    @abc.abstractmethod
    def list_categories(self, libraries="all"):
        """``{category: count}`` over visible, non-retired atoms."""

    @abc.abstractmethod
    def list_tags(self, libraries="all"):
        """``{tag: count}`` over visible, non-retired atoms."""

    @abc.abstractmethod
    def list_edge_types(self, libraries="all"):
        """The edge vocabulary of the libraries in scope, ``{TYPE: row}`` (A22, A53). A row
        (API v1.1 §9.7, request R1)::

            {"type", "contract_type", "libraries", "count", "inferred_count",
             "definition", "direction", "reads_as", "pairs", "role"}  (+ "by_library")

        ``count`` / ``inferred_count`` count visible atom edges (0 for a type no edge
        uses). ``definition``, ``direction`` (``directed`` | ``symmetric``), ``reads_as``,
        ``pairs`` and ``role`` are null when the contract does not declare them; a null
        ``role`` means ``generic``. ``by_library`` ``{library: {definition, direction,
        reads_as, pairs, role}}`` is present only when the libraries in scope define the
        type differently; the top-level field is then set only when they all agree."""

    @abc.abstractmethod
    def list_atoms(self, libraries="all", category=None, status=None, tag=None,
                   lifecycle=None, updated_after=None, include_retired=False,
                   limit=100, offset=0):
        """Page of atom summaries ``{"uid","title","category","libraries","status","rev","retired"}``."""

    @abc.abstractmethod
    def list_entities(self, libraries="all", kind=None, multi_facet_only=False,
                      limit=100, offset=0):
        """Page of ``{"eid","name","kind","aliases","facet_count"}``."""

    # -- search and lookup (A2) ----------------------------------------------

    @abc.abstractmethod
    def search(self, query, libraries="all", categories=None, level="atom", limit=20):
        """Page of hits. level ``atom``: atom summaries (+ ``score``); ``entity``:
        entity views with ``facets`` (uids)."""

    @abc.abstractmethod
    def resolve_alias(self, name, libraries="all"):
        """``[{"eid","uid","title","category","match"}]`` for exact normalised name/alias hits."""

    @abc.abstractmethod
    def search_by_property(self, field, op, value, libraries="all"):
        """Atom summaries where ``field <op> value``; op in eq ne lt lte gt gte contains
        starts_with in exists (API v1 §4.2)."""

    @abc.abstractmethod
    def search_by_tag(self, tags, mode="any", libraries="all"):
        """Atom summaries carrying any/all of ``tags``."""

    # -- atoms and entities (A2) ---------------------------------------------

    @abc.abstractmethod
    def get_entity(self, eid, libraries="all"):
        """``{"eid","name","kind","aliases","facets":[atom summary]}``; NotFound if no facet is visible."""

    @abc.abstractmethod
    def get_atom(self, uid, sections=None, include_events=False, as_of=None):
        """Full atom: ``uid, category, libraries, fields, sections [[heading, text]], rev,
        retired, documents [doc_id], entity, stages {key: date|"n/a"}, created_at,
        updated_at`` (+ ``events``). A retired atom is returned (``retired: true``).
        NotFound if absent or invisible. ``as_of`` replays revisions up to that time."""

    @abc.abstractmethod
    def get_section(self, uid, heading):
        """``{"uid","heading","text"}`` of one section (heading with or without ``## ``)."""

    @abc.abstractmethod
    def get_documents(self, uid):
        """Cited documents ``[{"doc_id","file_name","raw_paths","libraries"}]`` visible to the audience."""

    @abc.abstractmethod
    def history(self, uid, limit=50):
        """Revisions of an atom, newest first: ``{rev, at, actor, op, reason, batch_id,
        diff}`` (API v1 §4.3; op names are the write layer's, e.g. ``create``), plus
        ``contract_version`` when the read returns it (every Revision is stamped since
        v1.1, but ``history`` does not return the stamp yet: request R10)."""

    # -- graph (A2) ------------------------------------------------------------

    @abc.abstractmethod
    def neighbours(self, id, direction="both", edge_types=None, libraries="all",
                   include_inferred=True, level="atom"):
        """``[{"edge": {"id","type","inferred"}, "direction": "out"|"in", "atom": summary}]``."""

    @abc.abstractmethod
    def backlinks(self, id, edge_types=None, libraries="all"):
        """``neighbours(direction="in")``."""

    @abc.abstractmethod
    def outlinks(self, id, edge_types=None, libraries="all"):
        """``neighbours(direction="out")``."""

    @abc.abstractmethod
    def find_paths(self, from_id, to_id, max_hops=4, edge_types=None, libraries="all",
                   include_inferred=True, limit=10):
        """Shortest undirected atom paths of 1..``max_hops`` (<= 4) edges between two
        visible atoms, through visible atoms and edges only, shortest first (API v1 §4.4)::

            [{"length", "nodes": [summary, ...], "edges": [{"from","to","type","inferred","id"}]}]

        At most ``limit`` (<= 10) paths; ``[]`` when there is none or ``from_id`` ==
        ``to_id``. NotFound when an end is not visible; ``edge_types`` takes contract
        names or labels (an unknown one is a KbapiError) (A32, A54)."""

    @abc.abstractmethod
    def subgraph(self, id, depth=2, edge_types=None, libraries="all", include_inferred=True,
                 max_nodes=200):
        """The visible neighbourhood of an atom up to ``depth`` (1..2) hops, breadth first,
        capped at ``max_nodes`` (<= 200), with every visible edge among the returned nodes::

            {"id", "depth", "nodes": [summary + "distance"], "edges": [{"from","to","type",
             "inferred","id"}], "truncated", "max_nodes"}
        """

    @abc.abstractmethod
    def common_neighbours(self, a, b, libraries="all", edge_types=None, include_inferred=True):
        """Visible atoms adjacent (either direction) to both ``a`` and ``b``, excluding the
        two themselves: ``[summary + "via_a": [{type, direction}], "via_b": [...]]``."""

    @abc.abstractmethod
    def evidence_for(self, eid, libraries="all", limit=100, offset=0):
        """The evidence chain of an Entity, one item per visible facet x Document (API v1
        §4.6): ``{"eid", "name", "kind", "facets", "items": [{"atom_uid", "atom_title",
        "atom_libraries", "atom_sources", "doc_id", "file_name", "missing", "cited",
        "fed": [{batch, status, reason, raw_path}], "locations": [{library, raw_path}],
        "ledger": [...], "raw_paths", "chain"}], "total", "limit", "offset"}``. NotFound
        for an Entity with no visible facet."""

    @abc.abstractmethod
    def facets(self, eid):
        """Visible facet atoms of an entity (summaries)."""

    # -- temporal and views (A2) ----------------------------------------------

    @abc.abstractmethod
    def timeline(self, id, from_=None, to=None, libraries="all"):
        """Dated items of an atom (or of an entity's facets), oldest first."""

    @abc.abstractmethod
    def as_of(self, uid, date):
        """Atom state at ``date`` (ISO date or timestamp), in ``get_atom``'s shape."""

    @abc.abstractmethod
    def changed_since(self, date, libraries="all", categories=None):
        """Atom summaries changed at or after ``date``."""

    @abc.abstractmethod
    def expiring_references(self, before_date, libraries="all"):
        """Atoms whose ``expires_on`` is before ``before_date``."""

    @abc.abstractmethod
    def open_items(self):
        """The open-items view: ``{"total", "buckets": [...], ...}`` (empty without a
        library that carries status)."""

    @abc.abstractmethod
    def tasks(self, owner=None, status=None, parent=None, due_before=None):
        """The task view (API v1 §4.6): ``{"scope", "total", "buckets": [{key, title,
        total, show_due, groups: [{parent, tasks}]}], "excluded_by_scope", ...}``.
        ``owner`` None = the operator's tasks plus others' open tasks gating them;
        ``"*"`` or ``"all"`` = every task; a name = that person's tasks."""

    @abc.abstractmethod
    def entity_brief(self, eid, libraries="all"):
        """The write layer's entity brief (API v1 §4.6)."""

    # -- health (A2) -----------------------------------------------------------

    @abc.abstractmethod
    def find_orphans(self, libraries="all"):
        """Visible atoms with no visible edges."""

    @abc.abstractmethod
    def find_dangling(self, libraries="all"):
        """``[{"target","from_uid","libraries"}]``."""

    @abc.abstractmethod
    def disputed(self, libraries="all"):
        """Atoms with ``lifecycle: disputed``."""

    @abc.abstractmethod
    def flags(self, kind=None):
        """Every flag (open and resolved) ``{"id","kind","uid","other","order","atoms",
        "text","created_at","resolved_at","decision","libraries"}`` (+ ``note`` when the
        API returns it), oldest first. ``order`` says whether ``uid`` is the disputed
        atom: ``"subject"`` once kb-graph returns R12's ``subject_uid``, else
        ``"unknown"`` (``uid`` / ``other`` are then the first two atoms by uid).
        See ``flag_row``."""

    def edges_by_rule(self, prefix, libraries="all"):
        """Visible atom edges whose ``rule`` property starts with ``prefix``, oldest
        first: ``[{"id", "type", "from", "to", "from_category", "to_category",
        "from_libraries", "props"}]`` (``type`` as stored, UPPER_SNAKE; ``props`` every
        edge property). Read-only. Governed emergence reads the ``proposed:`` and
        ``provisional:`` edges with it (scripts/kb_rulings.py, kb_emergent_type.py).
        ``libraries``: only edges whose source atom is in one of them."""
        raise Unsupported("edges_by_rule is not available on this backend")

    @abc.abstractmethod
    def mixed_atoms(self):
        """Atoms whose libraries are more than one."""

    @abc.abstractmethod
    def unlinked_duplicates(self):
        """Groups of visible atoms with equal normalised names in different entities."""

    @abc.abstractmethod
    def document_versions(self, file_name=None):
        """VERSION_OF groups ``[{"file_name_norm", "doc_ids": [...]}]``."""

    # -- ledger (A5) -----------------------------------------------------------

    @abc.abstractmethod
    def document_by_raw_path(self, raw_path):
        """The Document registered at a KB-relative raw path, or None.
        ``{"doc_id","file_name","file_name_norm","raw_paths","libraries","missing"}``.
        When several Documents share the path (a changed body is a new Document), the
        NEWEST one: latest ``registered_at``, ties by smallest ``doc_id`` (kb-graph R2
        ``find_documents``, which also matches the path's other raw layout; backlog
        #75b). Raises Unsupported only on a kb-graph before R2, which cannot say which
        is newest."""

    @abc.abstractmethod
    def document_by_id(self, doc_id):
        """The Document with that body hash, or None."""

    @abc.abstractmethod
    def document_with_ledger(self, doc_id):
        """``(document_by_id(doc_id), ledger(doc_id))`` in one graph lookup (learning
        #63b): ``(None, [])`` when no visible Document has that body hash."""

    @abc.abstractmethod
    def documents(self, library):
        """All Documents stored in ``library`` (empty if the audience cannot see it),
        oldest registration first, each in ``document_by_id``'s shape (all in-scope
        locations, not only the library's). kbgraph backend: R2 ``list_documents``
        (backlog #75a); Unsupported on a kb-graph before R2."""

    @abc.abstractmethod
    def documents_with_ledger(self, library):
        """``{doc_id: (document, ledger_rows)}`` for every visible Document with a raw
        path under ``kb/_raw/<library>/``, in a few paged reads (backlog #75, kb-graph
        R2 ``list_documents(with_ledger=True)``). Each pair is exactly what
        ``document_with_ledger(doc_id)`` returns (all in-scope locations, FED then LEDGER
        rows), so a caller can look Documents up in memory. A Document absent from the
        map has no raw path under that folder. Empty if the audience cannot see
        ``library``. Raises Unsupported when the backend cannot list Documents (a
        kb-graph before R2): callers fall back to ``document_with_ledger`` per note."""

    @abc.abstractmethod
    def ledger(self, doc_id):
        """Ledger rows of a document: FED rows, then LEDGER rows (oldest first)::

            {"kind": "FED", "doc_id", "uid", "batch", "status"}
            {"kind": "LEDGER", "doc_id", "library", "batch", "status", "reason", "duplicate_of"}
        """

    # -- audit and re-check (A55) ---------------------------------------------

    @abc.abstractmethod
    def ledger_coverage(self, libraries="all", sample=20):
        """``{"scope", "libraries": {lib: {atoms, no_document, cites_without_fed,
        no_document_sample, documents, unaccounted, unaccounted_sample}}}`` (API v1 §4.8a);
        ``unaccounted`` = Documents stored in the library, never fed into an atom, with no
        ledger outcome."""

    @abc.abstractmethod
    def conformance(self, libraries="all", category=None, limit=None):
        """Visible non-retired atoms that break their library's contract today:
        ``{"items": [{uid, title, category, libraries, rev, violations: [{code, field,
        message, rule_source}]}], "total", "checked"}`` (``checked`` = atoms examined)."""

    @abc.abstractmethod
    def client_soft_checks(self, libraries="all", uid=None):
        """Report-only client-stage checks ``{"items": [{uid, check, message,
        rule_source}], "total"}``; empty for an audience without ``my``; NotFound for an
        invisible ``uid``."""

    @abc.abstractmethod
    def recheck(self, libraries=None):
        """Operator only (``ScopeError`` for any other audience). A READ-ONLY report of what
        breaks the loaded contract today (API v1.1 §9.3): ``{"contract_version",
        "libraries", "checked_atoms", "failing_atoms", "checked_edges", "failing_edges",
        "by_code": {code: count}, "items": [{"kind": "atom", uid, title, category,
        libraries, rev, violations} | {"kind": "edge", id, type, from_uid, to_uid,
        libraries, violations}]}``. ``libraries`` None = every library, else a name or a
        list (an unknown one is a KbapiError). Changes nothing."""

    # -- writes (A3, A4) -------------------------------------------------------

    @abc.abstractmethod
    def stage_batch(self, ops, reason, kind=None):
        """Stage an op list (vocabulary ``OPS``); returns the write layer's batch id.
        Malformed ops raise BatchRejected (report attached) and stage nothing."""

    @abc.abstractmethod
    def validate_batch(self, batch_id):
        """Return the validate report (module docstring). Changes nothing."""

    @abc.abstractmethod
    def promote_batch(self, batch_id):
        """Re-validate and apply every op in one transaction.

        Returns ``{"batch_id","status":"promoted","created": {ref: uid},
        "edges": {index: edge_id}, "documents": {index: doc_id},
        "revisions": [{"uid","rev","op","subject_kind"}], "unblocked",
        "entities_created": {index: [eid]}, "flags": {ref: flag_id},
        "disputes": {ref: dispute}, "counts"}``.
        ``entities_created`` is the write layer's ``created`` list of each op that makes
        Entities (``split_entity``); ``flags`` maps each ``mark_contradiction``'s flag
        ``ref`` (else its index, as a string) to the Flag it opened; ``disputes`` maps the
        same key to ``dispute_of`` (``disputed_uid``: the atom actually disputed, which on
        contract 2.0 is the more private side, not always the op's ``uid``).
        Raises RevConflict or BatchRejected (with the report) and changes nothing;
        BatchStateError when the batch was discarded, promoted or failed.
        """

    @abc.abstractmethod
    def dry_run(self, op, reason):
        """Run ONE op (plugin vocabulary; no refs to other ops) and roll it back (API v1.1
        ``Session.apply(..., dry_run=True)``, the MCP tools' ``dry_run``). Returns::

            {"ok": bool, "op": name, "violations": [{"code", "message", "field"?, ...}],
             "result": {...} | None, "warnings": [str], "diff": [{subject_kind, uid, rev,
             op, before, after, changes}]}

        Nothing is written and no batch is left staged. A malformed op raises
        BatchRejected as ``stage_batch`` does; a refused op (validation, rev mismatch,
        not found) comes back ``ok: false`` with its violations."""

    @abc.abstractmethod
    def discard_batch(self, batch_id):
        """Drop a batch. Returns ``{"batch_id","status":"discarded","previous"}``."""

    @abc.abstractmethod
    def get_batch(self, batch_id):
        """``{"batch_id","status","kind","actor","reason","counts","finished",
        "contract_version","result"}`` (``contract_version``: the version the last
        validate / promote checked against, API v1.1 stamps); NotFound if absent.
        Status: staged, validated, invalid, promoted, failed, discarded, applied.
        ``result``: for a promoted batch, ``promote_batch``'s return (``created``,
        ``edges``, ``documents``, ``revisions``, ``unblocked``, ``entities_created``,
        ``flags``, ``counts``) rebuilt from the per-op results the write layer keeps;
        None otherwise or when they are not there (learning #28a)."""

    @abc.abstractmethod
    def request_hard_delete(self, uid, reason):
        """Operator only. Returns a one-time confirmation token (15 minutes)."""

    @abc.abstractmethod
    def confirm_hard_delete(self, uid, token):
        """Operator only. Deletes the atom and its edges; leaves tombstone Revisions.
        Returns ``{"uid","deleted": True,"batch_id","tombstone_rev","edges","warnings"}``."""

    # -- admin (A7, A15) -------------------------------------------------------

    @abc.abstractmethod
    def build_status(self):
        """``{"last_batch_by_kind", "last_backup", "cutover", "staged_batches"}``;
        ``last_batch_by_kind`` = ``{kind: {id, status, started, finished, counts,
        contract_version}}``, the newest-started batch of each kind whatever its
        status (API v1.1 ``build_status``); ``staged_batches`` = ids of batches not
        yet promoted or discarded."""

    @abc.abstractmethod
    def manifest_drift(self, library=None):
        """``{library: {"drifted": bool, "detail": [...]}}`` for one or all libraries."""

    @abc.abstractmethod
    def backup(self):
        """Run an on-demand backup; ``{"path", "at"}``."""

    # -- coordinator reads (concrete; the promote loop and the prechecks) ------
    # Built on the read methods above, so every backend has them; KbgraphClient
    # overrides the first two with one read each.

    def atom_heads(self, uids):
        """``{uid: {"rev", "libraries", "title", "sources", "section_headings",
        "retired"}}`` for the visible atoms among ``uids`` (live rev, live
        ``sources`` field, section headings without ``#``). An unknown or invisible
        uid is left out."""
        out = {}
        for u in dict.fromkeys(x for x in (uids or []) if isinstance(x, str)):
            try:
                a = self.get_atom(u)
            except NotFound:
                continue
            fields = a.get("fields") or {}
            out[u] = {"rev": a.get("rev"), "libraries": list(a.get("libraries") or []),
                      "title": fields.get("title"),
                      "sources": list(fields.get("sources") or []),
                      "section_headings": [bare_heading(h) for h, _ in a.get("sections") or []],
                      "retired": bool(a.get("retired"))}
        return out

    def revision_sections(self, uid, rev):
        """``{heading without '#': text}`` of atom ``uid`` as its revision ``rev``
        left it, or None when that revision or its state is not readable. Raises
        NotFound when the atom is not visible."""
        for r in self.history(uid, limit=None):
            if r.get("rev") == rev:
                return state_sections(r.get("state_json"))
        return None

    def live_facets(self, eids, library=None):
        """``{eid: [facet summary]}``: the visible, not retired facets of each Entity,
        only those in ``library`` when given. An unknown or invisible eid maps to []."""
        out = {}
        for e in dict.fromkeys(x for x in (eids or []) if isinstance(x, str)):
            try:
                facets = self.facets(e)
            except NotFound:
                facets = []
            out[e] = [f for f in facets if not f.get("retired")
                      and (library is None or library in (f.get("libraries") or []))]
        return out


def bare_heading(h):
    """A section heading without its ``#`` marks and outer spaces."""
    return str(h).lstrip().lstrip("#").strip()


def state_sections(state):
    """``{bare heading: text}`` from a Revision's state (a JSON string or a dict), in
    any of the shapes the backends keep: ``sections`` as ``[[heading, text]]`` or a
    map, or ``section_headings`` + ``section_texts`` (a list, or a JSON string of one).
    None when ``state`` is empty or unreadable."""
    if state is None:
        return None
    if isinstance(state, str):
        try:
            state = json.loads(state)
        except ValueError:
            return None
    if not isinstance(state, dict):
        return None
    secs = state.get("sections")
    if isinstance(secs, dict):
        return {bare_heading(h): t for h, t in secs.items()}
    if isinstance(secs, list):
        return {bare_heading(s[0]): s[1] for s in secs
                if isinstance(s, (list, tuple)) and len(s) == 2}
    texts = state.get("section_texts")
    if isinstance(texts, str):
        try:
            texts = json.loads(texts)
        except ValueError:
            texts = None
    heads = state.get("section_headings") or []
    if isinstance(texts, dict):
        return {bare_heading(h): t for h, t in texts.items()}
    if isinstance(texts, list):
        return {bare_heading(h): t for h, t in zip(heads, texts)}
    return {}


# ------------------------------------------------------- kbgraph contract source

_CONTRACT_SOURCES = {}


def _kbgraph_spec_in(root):
    """The ``kbgraph`` package's spec when it resolves inside ``root``, else None."""
    root = Path(root).expanduser().resolve()
    if not (root / "kbgraph" / "__init__.py").is_file():
        return None
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    try:
        spec = importlib.util.find_spec("kbgraph")
    except (ImportError, ValueError):
        return None
    if spec is None or not spec.origin:
        return None
    try:
        Path(spec.origin).resolve().relative_to(root)
    except ValueError:
        return None
    return spec


class KbgraphContract:
    """Graph configuration and contract rules read through kb-graph's package
    (API v1 §5: ``kbgraph.libraries``, ``kbgraph.scope``, ``kbgraph.contract``).
    The single place to switch to the server's ``get_contract`` (Session 1 waves
    8–9) when it lands."""

    def __init__(self, root):
        self.root = Path(root)
        from kbgraph import contract, libraries, scope  # the only kbgraph imports, with KbgraphClient's
        self._contract, self._libraries, self._scope = contract, libraries, scope
        self._manifests = {}

    def settings(self):
        cfg = self._libraries.load_library_config()
        info = {name: {"label": lib.label, "title": lib.title, "source": lib.source}
                for name, lib in cfg.libraries.items()}
        vaults = {}
        for key, v in (cfg.vaults or {}).items():
            vaults[key] = {"path": getattr(v, "path", None),
                           "raw_folders": dict(getattr(v, "raw_folders", {}) or {}),
                           "missing_raw_folders": dict(getattr(v, "missing_raw_folders", {}) or {})}
        auds = {name: {"libraries": tuple(sorted(a.libraries, key=list(cfg.libraries).index)),
                       "can_write": bool(a.can_write)}
                for name, a in self._scope.load_audiences().items()}
        return {"libraries": tuple(cfg.libraries), "library_info": info,
                "restrictiveness": list(cfg.restrictiveness or []), "vaults": vaults,
                "audiences": auds}

    # Parts kb-graph's v1.1 get_contract serves besides the manifest.
    SERVER_PARTS = ("manifest", "rules", "queries", "edges")

    def _server_part(self, library, part):
        """``kbgraph.contract.get_contract(library, part)["content"]`` (API v1.1, §9),
        else the v1 ``load_manifest`` for the manifest."""
        fn = getattr(self._contract, "get_contract", None)
        try:
            if fn is not None:
                return fn(library, part)["content"]
            if part != "manifest":
                raise Unsupported(f"kb-graph has no get_contract for part {part!r} (API v1)")
            return self._contract.load_manifest(library).data
        except Unsupported:
            raise
        except Exception as e:      # ContractLoadError, ValueError, OSError: exit 2
            raise kblib.ManifestMissing(f"no {part} contract for library {library!r}: "
                                        f"{e}") from e

    def get_contract(self, library, part=None):
        """The compiled manifest (``part`` None or ``"manifest"``), a server part
        (``rules``, ``queries``, ``edges``), or one dotted key of the manifest."""
        if part in self.SERVER_PARTS[1:]:
            return copy.deepcopy(self._server_part(library, part))
        if library not in self._manifests:
            self._manifests[library] = self._server_part(library, "manifest")
        return _manifest_part(self._manifests[library], part)

    def contract_version(self):
        """API v1.1: ``{semver, fingerprint, version}`` of the loaded contract; on v1,
        each manifest's fingerprint by library."""
        fn = getattr(self._contract, "contract_version", None)
        if fn is not None:
            try:
                return dict(fn())
            except Exception as e:
                raise kblib.ManifestMissing(f"kb-graph contract not loadable: {e}") from e
        prints = {lib: self.get_contract(lib).get("fingerprint")
                  for lib in self._libraries.load_library_config().libraries}
        joined = ",".join(f"{k}:{v}" for k, v in sorted(prints.items()))
        return {"semver": None, "fingerprint": joined, "version": joined, "by_library": prints}


def _manifest_part(manifest, part):
    """``part`` None / ``"manifest"``: a copy of the manifest; else one dotted key."""
    if part is None or part == "manifest":
        return copy.deepcopy(manifest)
    cur = manifest
    for k in str(part).split("."):
        cur = cur.get(k) if isinstance(cur, dict) else None
    return copy.deepcopy(cur)


_CONTRACT_CODE = (
    "import json, sys\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "from kbgraph import contract\n"
    "print(json.dumps(contract.get_contract(sys.argv[2], sys.argv[3])['content']))\n"
)


class KbgraphContractProcess:
    """kb-graph's ``get_contract`` (the function atlas serves) run under kb-graph's
    own interpreter (config ``python``), for a process where the ``kbgraph`` package
    is not importable: a ``python3 -c`` one-liner such as kb-capture's
    ``kblib.capture_target()``. No Neo4j, nothing written (``-B``)."""

    def __init__(self, root, python, timeout=60):
        self.root, self.python, self.timeout = Path(root), str(python), timeout
        self._parts = {}

    def _part(self, library, part):
        if (library, part) not in self._parts:
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
            env.pop("PYTHONPATH", None)
            try:
                proc = subprocess.run(
                    [self.python, "-B", "-c", _CONTRACT_CODE, str(self.root), library, part],
                    capture_output=True, text=True, encoding="utf-8", timeout=self.timeout,
                    cwd=str(self.root), env=env)
            except (OSError, subprocess.SubprocessError) as e:
                raise kblib.ManifestMissing(f"cannot run kb-graph's get_contract under "
                                            f"{self.python}: {e}") from e
            if proc.returncode != 0:
                raise kblib.ManifestMissing(f"no {part} contract for library {library!r}: "
                                            f"{proc.stderr.strip()[-400:]}")
            try:
                self._parts[(library, part)] = json.loads(proc.stdout)
            except ValueError as e:
                raise kblib.ManifestMissing(f"unexpected get_contract output for {library!r}: "
                                            f"{proc.stdout[:200]!r}") from e
        return self._parts[(library, part)]

    def get_contract(self, library, part=None):
        if part in KbgraphContract.SERVER_PARTS[1:]:
            return copy.deepcopy(self._part(library, part))
        return _manifest_part(self._part(library, "manifest"), part)


def contract_reader(config=None):
    """What a library's contract is read through when the caller holds no client:
    on the fake backend a ``FakeClient`` (it serves its fixtures); on kbgraph,
    kb-graph's ``get_contract`` in process (``contract_source``), else under
    kb-graph's interpreter (``KbgraphContractProcess``). Every one answers
    ``get_contract(library, part)``. ManifestMissing (exit 2) when none can."""
    cfg = config if config is not None else kblib._soft_config()
    export_instance_env(cfg)
    root = kblib._soft_kbgraph_root(cfg)
    try:
        backend = resolve_backend()
    except KbapiError as e:
        raise kblib.ManifestMissing(str(e)) from e
    if backend == "fake":
        return connect(backend="fake", kbgraph_root=root, libraries=kblib.libraries(config),
                       audiences=kblib.audiences(config))
    src = contract_source(cfg)
    if src is not None:
        return src
    python = kblib.render_atlas_dir((cfg or {}).get("python"))
    if root is None or not python or not os.path.isfile(python):
        raise kblib.ManifestMissing(
            "kb-graph's get_contract is not reachable: the kbgraph package is not importable "
            f"by {sys.executable}, and the config's kbgraph_root / python ({root}, {python}) "
            "do not name a usable kb-graph checkout and interpreter")
    return KbgraphContractProcess(root, python)


def contract_source(config=None):
    """A ``KbgraphContract`` when the backend is ``kbgraph`` and the ``kbgraph``
    package of the configured checkout is importable here; else None (the caller
    goes through ``contract_reader``; libraries and audiences fall back to
    kb-graph's config files or the plugin config)."""
    try:
        if resolve_backend() != "kbgraph":
            return None
    except (KbapiError, kblib.KblibError):
        return None
    cfg = config if config is not None else kblib._soft_config()
    export_instance_env(cfg)
    root = kblib._soft_kbgraph_root(cfg)
    if root is None:
        return None
    key = str(Path(root).expanduser().resolve())
    if key in _CONTRACT_SOURCES:
        return _CONTRACT_SOURCES[key]
    src = None
    if _kbgraph_spec_in(root) is not None:
        try:
            src = KbgraphContract(root)
            src.settings()
        except Exception:      # an unusable checkout: contract_reader decides (exit 2 there)
            src = None
    _CONTRACT_SOURCES[key] = src
    return src


# ------------------------------------------------------------ kbgraph backend

_REV_KIND = (("ent:", "entity"),)
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_HEX32 = re.compile(r"^[0-9a-f]{32}$")
# Atom properties that are record-time or structural, not frontmatter fields.
_ATOM_TOP = ("uid", "origin", "category", "libraries", "cited_libraries", "mixed", "rev",
             "retired", "retired_at", "retired_reason", "created_at", "updated_at",
             "batch_id", "entity", "expires_on")
_ATOM_DROP = ("section_headings", "sections", "edges", "documents", "dangling", "stages",
              "events", "as_of", "as_of_bound", "revision")
_MAX_PAGE = 500


def _subject_kind(uid):
    if not isinstance(uid, str):
        return None
    if uid.startswith("ent:"):
        return "entity"
    if _HEX64.match(uid):
        return "document"
    if _HEX32.match(uid):
        return "edge"
    return "atom"


def _heading(h):
    h = str(h)
    return h if h.lstrip().startswith("#") else "## " + h


class _Translation:
    """Plugin ops → API v1 ops, with the index map back."""

    def __init__(self, ops, reason):
        self.plugin_ops = copy.deepcopy(ops)
        self.reason = reason
        self.api_ops = []          # [{"op", "args"}]
        self.api_of = []           # plugin index -> api index
        self.inline = {}           # plugin index -> (api index, position in edges)
        self.ref_api = {}          # ref -> api index of its create
        self.flag_ref_api = {}     # flag op ref -> (its api index, result field or None)
        self.doc_ids = {}          # api index -> doc_id the caller expects
        self._translate()

    def _sub(self, v):
        if isinstance(v, str) and v in self.ref_api:
            return {"$ref": self.ref_api[v]}
        return v

    def _translate(self):
        for i, op in enumerate(self.plugin_ops):
            name = op["op"]
            a = {k: v for k, v in op.items() if k not in ("op", "ref")}
            for k in _REF_ARGS:
                if k in a:
                    a[k] = self._sub(a[k])
            for k in _REF_LIST_ARGS:
                if isinstance(a.get(k), list):
                    a[k] = [self._sub(x) for x in a[k]]
            if name == "create_atom":
                edges = []
                for e in a.get("edges") or []:
                    e = dict(e)
                    e["to"] = self._sub(e.get("to"))
                    edges.append(e)
                if edges:
                    a["edges"] = edges
                else:
                    a.pop("edges", None)
            elif name == "add_edge":
                src = op.get("from")
                if isinstance(src, str) and src in self.ref_api and self._foldable(op):
                    j = self.ref_api[src]
                    target = self.api_ops[j]["args"].setdefault("edges", [])
                    spec = {"type": op["type"], "to": self._sub(op["to"])}
                    if op.get("props") is not None:
                        spec["props"] = op["props"]
                    target.append(spec)
                    self.api_of.append(j)
                    self.inline[i] = (j, len(target) - 1)
                    continue
                a["from_uid"] = a.pop("from")
                a["to_uid"] = a.pop("to")
            elif name in ("update_edge", "remove_edge"):
                a["edge_id"] = a.pop("id")
            elif name == "update_atom":
                docs = a.pop("documents", None)
                if docs:
                    patch = dict(a.get("patch") or {})
                    patch["add_documents"] = list(patch.get("add_documents") or []) + list(docs)
                    a["patch"] = patch
            elif name in ("transition_status", "set_stage", "set_stale", "set_operator_ignore",
                          "mark_contradiction", "clear_stale", "add_event"):
                ev = a.get("evidence")
                if isinstance(ev, str):
                    a["evidence"] = [ev]
                elif ev is None and name != "mark_contradiction":
                    a["evidence"] = []
                if name == "mark_contradiction":
                    a["other"] = a.pop("other_uid_or_doc")
                    if not a.get("reason"):
                        a["reason"] = self.reason
            elif name == "register_document":
                if a.get("doc_id"):
                    self.doc_ids[len(self.api_ops)] = a["doc_id"]
                a.pop("doc_id", None)
                a.pop("file_name", None)
            elif name == "resolve_flag":
                if not a.get("note"):
                    a["note"] = op.get("reason") or self.reason
                fid = a.get("flag_id")
                if isinstance(fid, str) and fid in self.flag_ref_api:
                    j, field = self.flag_ref_api[fid]
                    a["flag_id"] = {"$ref": j, "field": field} if field else {"$ref": j}
            elif name == "split_entity" and isinstance(a.get("facet_groups"), list):
                a["facet_groups"] = [[self._sub(u) for u in g] if isinstance(g, list) else g
                                     for g in a["facet_groups"]]
            j = len(self.api_ops)
            self.api_ops.append({"op": name, "args": a})
            self.api_of.append(j)
            if name == "create_atom" and isinstance(op.get("ref"), str) \
                    and op["ref"] not in self.ref_api:
                self.ref_api[op["ref"]] = j
            if name in FLAG_OPS and isinstance(op.get("ref"), str) \
                    and op["ref"] not in self.flag_ref_api:
                # mark_contradiction's flag is result.flag_id; the others' is subject_id
                self.flag_ref_api[op["ref"]] = (j, "flag_id" if name == "mark_contradiction"
                                                else None)

    def _foldable(self, op):
        """An edge from a batch-created atom goes inline unless its target is a ref
        created after the source (an inline edge's target must exist at create)."""
        to = op.get("to")
        src_j = self.ref_api[op["from"]]
        if isinstance(to, str) and to in self.ref_api:
            return self.ref_api[to] < src_j
        return True

    def to_json(self):
        return {"plugin_ops": self.plugin_ops, "reason": self.reason}

    @classmethod
    def from_json(cls, data):
        return cls(data.get("plugin_ops") or [], data.get("reason"))


def _ops_from_api(api_ops):
    """Best-effort plugin ops when a batch's sidecar is gone (another process lost
    it): API args back to plugin names, one plugin op per API op."""
    out = []
    for o in api_ops or []:
        a = dict(o.get("args") or {})
        name = o.get("op")
        if name == "add_edge":
            a["from"], a["to"] = a.pop("from_uid", None), a.pop("to_uid", None)
        elif name in ("update_edge", "remove_edge"):
            a["id"] = a.pop("edge_id", None)
        elif name == "mark_contradiction":
            a["other_uid_or_doc"] = a.pop("other", None)
        a = {k: v for k, v in a.items() if not (isinstance(v, dict) and "$ref" in v)}
        out.append(dict(a, op=name))
    return out


class KbgraphClient(KbClient):
    """Live backend: kb-graph API v1 in process (docs/api.md §3–§5).

    Nothing connects until the first call. ``profile`` is the kb-graph instance
    profile (config ``profile``, default ``main``; env ``KBAPI_PROFILE`` wins);
    kbgraph refuses ports 7687/7474 itself. Writes and admin reads check the
    audience first, so a non-writing audience gets ScopeError on either backend.
    """

    def __init__(self, audience=None, config=None, kbgraph_root=None, python=None,
                 profile=None, actor=None, kb_root=None):
        if kbgraph_root is None or python is None:
            config = config if config is not None else kblib.load_config()
        export_instance_env(config, for_write=True)
        settings_cfg = dict(config or {})
        if kbgraph_root:
            settings_cfg["kbgraph_root"] = str(kbgraph_root)
        settings_cfg = settings_cfg or None
        super().__init__(audience, audiences=kblib.audiences(settings_cfg),
                         libraries=kblib.libraries(settings_cfg))
        self.config = config or {}
        self.kbgraph_root = Path(kbgraph_root) if kbgraph_root else kblib.kbgraph_root(config)
        self.python = kblib.render_atlas_dir(python or self.config.get("python"))
        self.profile = profile or os.environ.get(ENV_PROFILE) or self.config.get("profile", "main")
        self.actor = actor or os.environ.get(ENV_ACTOR) or \
            "kb-pipeline:" + (Path(sys.argv[0]).stem if sys.argv and sys.argv[0] else "kbapi")
        self._kb_root = Path(kb_root) if kb_root else None
        self._kbgraph = None
        self._session = None
        self._sidecars = {}

    # -- plumbing -------------------------------------------------------------

    def _import_kbgraph(self):
        """Import ``kbgraph`` from ``kbgraph_root`` (A1)."""
        if self._kbgraph is None:
            root = str(self.kbgraph_root)
            # Only the configured checkout's package: a checkout without one (a test
            # fixture) never falls through to another installed kbgraph and its database.
            if _kbgraph_spec_in(root) is None:
                raise KbapiError(f"no kbgraph package under kbgraph_root {root}")
            if root not in sys.path:
                sys.path.insert(0, root)
            import kbgraph  # the only kbgraph import in the plugin (with KbgraphContract)
            import kbgraph.write
            import kbgraph.db
            import kbgraph.scope
            import kbgraph.contract
            import kbgraph.read.atoms
            import kbgraph.read.audit
            import kbgraph.read.discovery
            import kbgraph.read.graph
            import kbgraph.read.health
            import kbgraph.read.search
            import kbgraph.read.status
            import kbgraph.read.temporal
            import kbgraph.read.views
            import kbgraph.read._base
            self._kbgraph = kbgraph
        return self._kbgraph

    def kb_root(self):
        if self._kb_root is None:
            try:
                self._kb_root = kblib.kb_root()
            except kblib.KblibError:
                self._kb_root = None
        return self._kb_root

    def session(self):
        if self._session is None:
            kg = self._import_kbgraph()
            driver = kg.db.get_driver(self.profile)
            self._session = kg.write.Session(driver, kb_root=self.kb_root())
        return self._session

    @property
    def driver(self):
        return self.session().driver

    def close(self):
        if self._session is not None:
            self._session.driver.close()
            self._session = None

    def _aud(self):
        kg = self._import_kbgraph()
        return kg.scope.load_audiences()[self.audience]

    def _call(self, fn, **kw):
        """Run a read function with this audience; map its errors."""
        kg = self._import_kbgraph()
        try:
            return fn(self.driver, audience=self._aud(), **kw)
        except kg.read._base.NotFound as e:
            raise NotFound(str(e)) from e
        except PermissionError as e:
            raise ScopeError(str(e)) from e
        except ValueError as e:
            raise KbapiError(f"bad request: {e}") from e

    def _page(self, fn, limit, offset=0, **kw):
        """All items up to ``limit`` (API v1 caps a page at 500)."""
        limit = 10 ** 9 if limit is None else int(limit)
        items, total, off = [], None, int(offset or 0)
        while len(items) < limit:
            n = min(_MAX_PAGE, limit - len(items))
            page = self._call(fn, limit=n, offset=off, **kw)
            got = page.get("items") or []
            total = page.get("total", total)
            items.extend(got)
            off += len(got)
            if not got or not page.get("has_more"):
                break
        return items, (total if total is not None else len(items)), page

    def _write_error(self, e):
        kg = self._import_kbgraph()
        w = kg.write
        if isinstance(e, w.BatchStateError):
            return BatchStateError(str(e))
        if isinstance(e, (w.PermissionDenied, PermissionError)):
            return ScopeError(str(e))
        if isinstance(e, w.NotFound):
            return NotFound(str(e))
        if isinstance(e, w.RevMismatch):
            d = w.to_error_dict(e)
            return RevConflict(str(e), None, [{"index": None, "uid": d.get("subject_id"),
                                                "expected_rev": d.get("expected_rev"),
                                                "current_rev": d.get("current_rev")}])
        return KbapiError(f"{w.to_error_dict(e).get('code')}: {e}")

    # -- shapes ---------------------------------------------------------------

    @staticmethod
    def _summary(b):
        return {"uid": b.get("uid"), "title": b.get("title"), "category": b.get("category"),
                "libraries": list(b.get("libraries") or []), "status": b.get("status"),
                "lifecycle": b.get("lifecycle"), "rev": b.get("rev"),
                "retired": bool(b.get("retired")), "summary": b.get("summary"),
                "tags": list(b.get("tags") or []),
                "updated_at": b.get("updated_at") or b.get("updated")}

    def _atom(self, a, docs=None):
        fields = {k: v for k, v in a.items() if k not in _ATOM_TOP and k not in _ATOM_DROP}
        heads = a.get("section_headings")
        secs = a.get("sections") or {}
        if isinstance(secs, dict):
            order = heads if isinstance(heads, list) else list(secs)
            sections = [[_heading(h), secs[h]] for h in order if h in secs]
        else:
            sections = [[_heading(h), t] for h, t in secs]
        stages = {}
        for s in a.get("stages") or []:
            stages[s.get("key")] = "n/a" if s.get("na") else s.get("date")
        out = {k: copy.deepcopy(a.get(k)) for k in _ATOM_TOP if k in a}
        out.update({"fields": fields, "sections": sections, "stages": stages,
                    "documents": docs if docs is not None else [],
                    "retired": bool(a.get("retired")), "edges": a.get("edges") or []})
        if "events" in a:
            out["events"] = a["events"]
        if "revision" in a:
            out["revision"] = a["revision"]
        return out

    @staticmethod
    def _doc(d):
        locs = d.get("locations") or []
        libs = []
        for loc in locs:
            if loc.get("library") not in libs:
                libs.append(loc.get("library"))
        raw = [loc.get("raw_path") for loc in locs if loc.get("raw_path")]
        return {"doc_id": d.get("doc_id"), "file_name": d.get("file_name"),
                "file_name_norm": d.get("file_name_norm"),
                "raw_paths": list(dict.fromkeys(raw or d.get("raw_paths") or [])),
                "libraries": libs or list(d.get("libraries") or []),
                "missing": bool(d.get("missing"))}

    # -- contract -------------------------------------------------------------

    def _contract(self):
        self._import_kbgraph()
        return KbgraphContract(self.kbgraph_root)

    def get_contract(self, library, part=None):
        if library not in self.known_libraries:
            raise kblib.ManifestMissing(f"unknown library {library!r}")
        return self._contract().get_contract(library, part)

    def contract_version(self):
        return self._contract().contract_version()

    # -- discovery -------------------------------------------------------------

    def graph_stats(self, libraries="all"):
        kg = self._import_kbgraph()
        out = self._call(kg.read.discovery.graph_stats, libraries=libraries)
        by_lib = {lib: (v.get("atoms") if isinstance(v, dict) else v)
                  for lib, v in (out.get("atoms_by_library") or {}).items()}
        return dict(out, atoms_by_library=by_lib,
                    atoms_by_library_detail=out.get("atoms_by_library"))

    def list_libraries(self):
        kg = self._import_kbgraph()
        # API v1 list_libraries takes only `libraries` (no limit/offset): one page
        items = self._call(kg.read.discovery.list_libraries).get("items") or []
        return [{"name": x.get("name"), "atoms": x.get("atoms"), "title": x.get("title"),
                 "source": x.get("source")} for x in items]

    def list_categories(self, libraries="all"):
        kg = self._import_kbgraph()
        items, _, _ = self._page(kg.read.discovery.list_categories, None, libraries=libraries)
        return dict(sorted((x["category"], x["count"]) for x in items))

    def list_tags(self, libraries="all"):
        kg = self._import_kbgraph()
        items, _, _ = self._page(kg.read.discovery.list_tags, None, libraries=libraries)
        return dict(sorted((x["tag"], x["count"]) for x in items))

    def list_edge_types(self, libraries="all"):
        kg = self._import_kbgraph()
        out = self._call(kg.read.discovery.list_edge_types, libraries=libraries)
        rows = {}
        for x in out.get("items") or []:
            row = {"type": x.get("type"), "contract_type": x.get("contract_type"),
                   "libraries": list(x.get("libraries") or []), "count": x.get("count") or 0,
                   "inferred_count": x.get("inferred_count") or 0}
            for k in EDGE_SEMANTIC_FIELDS:
                row[k] = copy.deepcopy(x.get(k))
            if x.get("by_library"):
                row["by_library"] = copy.deepcopy(x["by_library"])
            rows[row["type"]] = row
        return dict(sorted(rows.items()))

    def list_atoms(self, libraries="all", category=None, status=None, tag=None,
                   lifecycle=None, updated_after=None, include_retired=False,
                   limit=100, offset=0):
        kg = self._import_kbgraph()
        items, total, _ = self._page(kg.read.discovery.list_atoms, limit, offset,
                                     libraries=libraries, category=category, status=status,
                                     tag=tag, lifecycle=lifecycle, updated_after=updated_after,
                                     include_retired=include_retired)
        return {"items": [self._summary(x) for x in items], "total": total, "limit": limit,
                "offset": offset}

    def list_entities(self, libraries="all", kind=None, multi_facet_only=False,
                      limit=100, offset=0):
        kg = self._import_kbgraph()
        items, total, _ = self._page(kg.read.discovery.list_entities, limit, offset,
                                     libraries=libraries, kind=kind,
                                     multi_facet_only=multi_facet_only)
        rows = []
        for x in items:
            facets = x.get("facets")
            rows.append({"eid": x.get("eid"), "name": x.get("name"), "kind": x.get("kind"),
                         "aliases": list(x.get("aliases") or []),
                         "libraries": list(x.get("libraries") or []),
                         "facet_count": x.get("facet_count"),
                         "categories": x.get("categories"),
                         "facets": [f.get("uid") if isinstance(f, dict) else f
                                    for f in facets] if isinstance(facets, list) else None})
        return {"items": rows, "total": total, "limit": limit, "offset": offset}

    # -- search ---------------------------------------------------------------

    def search(self, query, libraries="all", categories=None, level="atom", limit=20):
        kg = self._import_kbgraph()
        out = self._call(kg.read.search.search, query=query, libraries=libraries,
                         categories=categories, level=level, limit=min(int(limit), _MAX_PAGE))
        rows = []
        for x in out.get("items") or []:
            if level == "entity":
                rows.append({"eid": x.get("eid"), "name": x.get("name"), "kind": x.get("kind"),
                             "aliases": list(x.get("aliases") or []),
                             "libraries": list(x.get("libraries") or []),
                             "score": x.get("score"),
                             "facets": [f.get("uid") if isinstance(f, dict) else f
                                        for f in x.get("facets") or []]})
            else:
                rows.append(dict(self._summary(x), score=x.get("score"),
                                 entity=x.get("eid") or x.get("entity")))
        return {"items": rows, "total": out.get("total", len(rows)), "limit": limit,
                "offset": 0}

    def resolve_alias(self, name, libraries="all"):
        kg = self._import_kbgraph()
        items, _, _ = self._page(kg.read.search.resolve_alias, None, name=name,
                                 libraries=libraries)
        out, seen = [], set()
        for x in items:
            if x.get("type") == "atom" and x.get("uid") not in seen:
                seen.add(x["uid"])
                out.append({"eid": x.get("eid"), "uid": x["uid"], "title": x.get("title"),
                            "category": x.get("category"), "match": x.get("matched_on")})
        for x in items:
            if x.get("type") == "entity":
                for u in x.get("matched_facets") or []:
                    if u not in seen:
                        seen.add(u)
                        out.append({"eid": x.get("eid"), "uid": u, "title": None,
                                    "category": None, "match": "entity"})
        return sorted(out, key=lambda r: r["uid"])

    def search_by_property(self, field, op, value, libraries="all"):
        kg = self._import_kbgraph()
        op = {"le": "lte", "ge": "gte"}.get(op, op)
        items, _, _ = self._page(kg.read.search.search_by_property, None, field=field, op=op,
                                 value=value, libraries=libraries)
        return [dict(self._summary(x), value=x.get("value")) for x in items]

    def search_by_tag(self, tags, mode="any", libraries="all"):
        kg = self._import_kbgraph()
        items, _, _ = self._page(kg.read.search.search_by_tag, None, tags=tags, mode=mode,
                                 libraries=libraries)
        return [self._summary(x) for x in items]

    # -- atoms ----------------------------------------------------------------

    def get_entity(self, eid, libraries="all"):
        kg = self._import_kbgraph()
        out = self._call(kg.read.atoms.get_entity, eid=eid, libraries=libraries)
        return dict(out, aliases=list(out.get("aliases") or []),
                    facets=[self._summary(f) for f in out.get("facets") or []])

    def get_atom(self, uid, sections=None, include_events=False, as_of=None):
        kg = self._import_kbgraph()
        want = True if sections is None else [str(h).lstrip("#").strip() for h in sections]
        a = self._call(kg.read.atoms.get_atom, uid=uid, sections=want,
                       include_events=include_events, as_of=as_of, include_retired=True)
        docs = [d["doc_id"] for d in self.get_documents(uid)] if as_of is None else []
        return self._atom(a, docs)

    def get_section(self, uid, heading):
        kg = self._import_kbgraph()
        out = self._call(kg.read.atoms.get_section, uid=uid,
                         heading=str(heading).lstrip("#").strip(), include_retired=True)
        return {"uid": out.get("uid", uid), "heading": _heading(out.get("heading", heading)),
                "text": out.get("text")}

    def get_documents(self, uid):
        kg = self._import_kbgraph()
        items, _, _ = self._page(kg.read.atoms.get_documents, None, uid=uid,
                                 include_retired=True)
        return [self._doc(d) for d in items]

    def history(self, uid, limit=50):
        kg = self._import_kbgraph()
        items, _, _ = self._page(kg.read.atoms.history, limit, uid=uid, include_retired=True)
        return [dict(x, uid=uid) for x in items]

    # -- graph ----------------------------------------------------------------

    def neighbours(self, id, direction="both", edge_types=None, libraries="all",
                   include_inferred=True, level="atom"):
        kg = self._import_kbgraph()
        items, _, _ = self._page(kg.read.graph.neighbours, None, id=id, direction=direction,
                                 edge_types=edge_types, libraries=libraries,
                                 include_inferred=include_inferred, level=level)
        out = []
        for x in items:
            e = x.get("edge") or {}
            row = {"edge": {"id": e.get("id"), "type": e.get("type"),
                            "inferred": e.get("inferred")},
                   "direction": e.get("direction")}
            if level == "entity":
                row["entity"] = x.get("eid")
                row["atom"] = None
                row["view"] = {k: v for k, v in x.items() if k != "edge"}
            else:
                row["atom"] = self._summary(x)
            out.append(row)
        return out

    def backlinks(self, id, edge_types=None, libraries="all"):
        return self.neighbours(id, "in", edge_types, libraries)

    def outlinks(self, id, edge_types=None, libraries="all"):
        return self.neighbours(id, "out", edge_types, libraries)

    @staticmethod
    def _edge_row(e):
        return {"from": e.get("from"), "to": e.get("to"), "type": e.get("type"),
                "inferred": bool(e.get("inferred")), "id": e.get("id")}

    def find_paths(self, from_id, to_id, max_hops=4, edge_types=None, libraries="all",
                   include_inferred=True, limit=10):
        kg = self._import_kbgraph()
        out = self._call(kg.read.graph.find_paths, from_uid=from_id, to_uid=to_id,
                         libraries=libraries, max_hops=max_hops, edge_types=edge_types,
                         include_inferred=include_inferred, limit=limit)
        return [{"length": p.get("length"),
                 "nodes": [self._summary(n) for n in p.get("nodes") or []],
                 "edges": [self._edge_row(e) for e in p.get("edges") or []]}
                for p in out.get("items") or []]

    def subgraph(self, id, depth=2, edge_types=None, libraries="all", include_inferred=True,
                 max_nodes=200):
        kg = self._import_kbgraph()
        out = self._call(kg.read.graph.subgraph, id=id, libraries=libraries, depth=depth,
                         edge_types=edge_types, include_inferred=include_inferred,
                         max_nodes=max_nodes)
        return {"id": out.get("id"), "depth": out.get("depth"),
                "nodes": [dict(self._summary(n), distance=n.get("distance"))
                          for n in out.get("nodes") or []],
                "edges": [self._edge_row(e) for e in out.get("edges") or []],
                "truncated": bool(out.get("truncated")), "max_nodes": out.get("max_nodes")}

    def common_neighbours(self, a, b, libraries="all", edge_types=None, include_inferred=True):
        kg = self._import_kbgraph()
        items, _, _ = self._page(kg.read.graph.common_neighbours, None, a=a, b=b,
                                 libraries=libraries, edge_types=edge_types,
                                 include_inferred=include_inferred)
        return [dict(self._summary(x), via_a=list(x.get("via_a") or []),
                     via_b=list(x.get("via_b") or [])) for x in items]

    def evidence_for(self, eid, libraries="all", limit=100, offset=0):
        kg = self._import_kbgraph()
        items, total, page = self._page(kg.read.views.evidence_for, limit, offset,
                                        eid=eid, libraries=libraries)
        return {"eid": page.get("eid", eid), "name": page.get("name"), "kind": page.get("kind"),
                "facets": page.get("facets"), "items": items, "total": total,
                "limit": limit, "offset": offset}

    def facets(self, eid):
        kg = self._import_kbgraph()
        items, _, _ = self._page(kg.read.atoms.facets, None, eid=eid)
        return [self._summary(x) for x in items]

    # -- temporal and views ---------------------------------------------------

    def timeline(self, id, from_=None, to=None, libraries="all"):
        kg = self._import_kbgraph()
        items, _, _ = self._page(kg.read.temporal.timeline, None, id=id, from_date=from_,
                                 to_date=to, libraries=libraries)
        return items

    def as_of(self, uid, date):
        return self.get_atom(uid, as_of=date)

    def changed_since(self, date, libraries="all", categories=None):
        kg = self._import_kbgraph()
        items, _, _ = self._page(kg.read.temporal.changed_since, None, date=date,
                                 libraries=libraries, categories=categories)
        return [dict(self._summary(x), changed_at=x.get("changed_at")) for x in items]

    def expiring_references(self, before_date, libraries="all"):
        kg = self._import_kbgraph()
        items, _, _ = self._page(kg.read.temporal.expiring_references, None,
                                 before_date=before_date, libraries=libraries)
        return items

    def open_items(self):
        kg = self._import_kbgraph()
        return self._call(kg.read.views.open_items)

    def tasks(self, owner=None, status=None, parent=None, due_before=None):
        kg = self._import_kbgraph()
        return self._call(kg.read.views.tasks, owner=owner, status=status, parent=parent,
                          due_before=due_before)

    def entity_brief(self, eid, libraries="all"):
        kg = self._import_kbgraph()
        return self._call(kg.read.views.entity_brief, eid=eid, libraries=libraries)

    # -- health ---------------------------------------------------------------

    def find_orphans(self, libraries="all"):
        kg = self._import_kbgraph()
        items, _, _ = self._page(kg.read.health.find_orphans, None, libraries=libraries)
        return [self._summary(x) for x in items]

    def find_dangling(self, libraries="all"):
        kg = self._import_kbgraph()
        items, _, _ = self._page(kg.read.health.find_dangling, None, libraries=libraries)
        return items

    def disputed(self, libraries="all"):
        kg = self._import_kbgraph()
        items, _, _ = self._page(kg.read.health.disputed, None, libraries=libraries)
        return [dict(self._summary(x), lifecycle_reason=x.get("lifecycle_reason"),
                     contradicts=x.get("contradicts"), flags=x.get("flags")) for x in items]

    def flags(self, kind=None):
        kg = self._import_kbgraph()
        items, _, _ = self._page(kg.read.health.flags, None, kind=kind, status="all")
        return sorted((flag_row(f) for f in items), key=lambda f: f.get("created_at") or "")

    def edges_by_rule(self, prefix, libraries="all"):
        if not isinstance(prefix, str) or not prefix:
            raise KbapiError("edges_by_rule needs a non-empty rule prefix")
        kg = self._import_kbgraph()
        libs = list(self.effective_libraries(libraries))
        seen = list(self.audience_libraries)
        rows = kg.db.run_read(self.driver, """
            MATCH (a:Atom)-[r]->(b:Atom)
            WHERE r.rule STARTS WITH $prefix
              AND coalesce(a.retired, false) = false AND coalesce(b.retired, false) = false
              AND any(l IN a.libraries WHERE l IN $libs)
              AND all(l IN a.libraries WHERE l IN $seen)
              AND all(l IN b.libraries WHERE l IN $seen)
            RETURN r.id AS id, type(r) AS type, a.uid AS `from`, b.uid AS `to`,
                   a.category AS from_category, b.category AS to_category,
                   a.libraries AS from_libraries, properties(r) AS props
            ORDER BY coalesce(r.created_at, ''), r.id""", {"prefix": prefix, "libs": libs,
                                                            "seen": seen},
            timeout_s=120)
        return [dict(r, props=dict(r.get("props") or {})) for r in rows]

    def atom_heads(self, uids):
        uids = list(dict.fromkeys(x for x in (uids or []) if isinstance(x, str)))
        if not uids:
            return {}
        kg = self._import_kbgraph()
        rows = kg.db.run_read(self.driver, """
            MATCH (a:Atom) WHERE a.uid IN $uids
              AND all(l IN a.libraries WHERE l IN $seen)
            RETURN a.uid AS uid, a.rev AS rev, a.libraries AS libraries, a.title AS title,
                   a.sources AS sources, a.section_headings AS section_headings,
                   coalesce(a.retired, false) AS retired""",
            {"uids": uids, "seen": list(self.audience_libraries)}, timeout_s=120)
        out = {}
        for r in rows:
            out[r["uid"]] = {"rev": r.get("rev"), "libraries": list(r.get("libraries") or []),
                             "title": r.get("title"), "sources": list(r.get("sources") or []),
                             "section_headings": [bare_heading(h) for h in
                                                  r.get("section_headings") or []],
                             "retired": bool(r.get("retired"))}
        return out

    def revision_sections(self, uid, rev):
        if uid not in self.atom_heads([uid]):
            raise NotFound(f"no atom {uid!r}")
        kg = self._import_kbgraph()
        rows = kg.db.run_read(self.driver, """
            MATCH (r:Revision {uid: $uid, rev: $rev}) WHERE r.subject_kind = 'atom'
            RETURN r.state_json AS state""", {"uid": uid, "rev": int(rev)}, timeout_s=60)
        return state_sections(rows[0].get("state")) if rows else None

    def mixed_atoms(self):
        kg = self._import_kbgraph()
        items, _, _ = self._page(kg.read.health.mixed_atoms, None)
        return items

    def unlinked_duplicates(self):
        kg = self._import_kbgraph()
        items, _, _ = self._page(kg.read.health.unlinked_duplicates, None)
        return items

    def document_versions(self, file_name=None):
        kg = self._import_kbgraph()
        items, _, _ = self._page(kg.read.health.document_versions, None, file_name=file_name)
        return [dict(g, doc_ids=[d.get("doc_id") for d in g.get("documents") or []])
                for g in items]

    # -- ledger ---------------------------------------------------------------

    def _find_document(self, **kw):
        kg = self._import_kbgraph()
        try:
            return kg.read.audit.find_document(self.driver, audience=self._aud(), **kw)
        except kg.read._base.NotFound:
            return None
        except ValueError as e:
            if "several" in str(e):
                raise Unsupported(
                    f"several Documents are registered at {kw.get('raw_path')!r}; API v1 "
                    "find_document cannot list them (request R2)", "R2") from e
            raise KbapiError(f"bad request: {e}") from e

    def document_by_raw_path(self, raw_path):
        kg = self._import_kbgraph()
        fn = getattr(kg.read.audit, "find_documents", None)
        if fn is None:                       # before R2: one Document or Unsupported
            d = self._find_document(raw_path=raw_path)
            return self._doc(d) if d else None
        # R2 (#75b): every Document at the path, newest first; the newest is the answer
        page = self._call(fn, raw_path=raw_path, limit=1, offset=0)
        items = page.get("items") or []
        return self._doc(items[0]) if items else None

    def document_by_id(self, doc_id):
        d = self._find_document(doc_id=doc_id)
        return self._doc(d) if d else None

    def document_with_ledger(self, doc_id):
        d = self._find_document(doc_id=doc_id)       # ONE find_document for both
        if not d:
            return None, []
        return self._doc(d), self._ledger_rows(doc_id, d)

    def documents(self, library):
        if library not in self.effective_libraries(library):
            return []
        kg = self._import_kbgraph()
        fn = getattr(kg.read.audit, "list_documents", None)
        if fn is None:
            raise Unsupported("this kb-graph has no list_documents (request R2); "
                              "it cannot list a library's Documents", "R2")
        # #75a: the library's Documents (STORED_IN, any raw layout), oldest first ...
        mine, _, _ = self._page(fn, None, libraries=[library])
        # ... shaped as document_by_id answers them: locations of the whole scope. The
        # folder read covers nearly all of them; a Document stored only under another
        # raw layout (e.g. a vault's _raw/) is looked up by id.
        full, _, _ = self._page(fn, None, libraries="all",
                                raw_prefix=f"{kblib.RAW_PREFIX}{library}/")
        by_id = {d["doc_id"]: d for d in full}
        out = []
        for d in mine:
            got = by_id.get(d["doc_id"]) or self._find_document(doc_id=d["doc_id"])
            if got:
                out.append(self._doc(got))
        return out

    def documents_with_ledger(self, library):
        if library not in self.effective_libraries(library):
            return {}
        kg = self._import_kbgraph()
        fn = getattr(kg.read.audit, "list_documents", None)
        if fn is None:
            raise Unsupported("this kb-graph has no list_documents (request R2); "
                              "look Documents up one by one", "R2")
        # libraries="all": a Document's locations and ledger rows in EVERY library the
        # audience sees, as find_document(doc_id) returns them; the prefix picks the folder.
        items, _, _ = self._page(fn, None, libraries="all", with_ledger=True,
                                 raw_prefix=f"{kblib.RAW_PREFIX}{library}/")
        out = {}
        for d in items:
            out[d["doc_id"]] = (self._doc(d), self._ledger_rows(d["doc_id"], d))
        return out

    def ledger(self, doc_id):
        d = self._find_document(doc_id=doc_id)
        return self._ledger_rows(doc_id, d) if d else []

    @staticmethod
    def _ledger_rows(doc_id, d):
        """``ledger`` rows from one ``find_document`` answer: FED (cited_by), then LEDGER."""
        rows = [{"kind": "FED", "doc_id": doc_id, "uid": c.get("uid"),
                 "batch": c.get("fed_batch"), "status": c.get("fed_status") or "ingested"}
                for c in d.get("cited_by") or []]
        rows += [{"kind": "LEDGER", "doc_id": doc_id, "library": r.get("library"),
                  "batch": r.get("batch"), "status": r.get("status"),
                  "reason": r.get("reason"), "raw_path": r.get("raw_path"),
                  "duplicate_of": r.get("duplicate_of")}
                 for r in d.get("ledger") or []]
        return rows

    # -- audit and re-check ---------------------------------------------------

    def ledger_coverage(self, libraries="all", sample=20):
        kg = self._import_kbgraph()
        return self._call(kg.read.audit.ledger_coverage, libraries=libraries, sample=sample)

    def conformance(self, libraries="all", category=None, limit=None):
        kg = self._import_kbgraph()
        items, total, page = self._page(kg.read.audit.conformance, limit,
                                        libraries=libraries, category=category)
        return {"items": contract_rule_sources(items), "total": total,
                "checked": page.get("checked", 0)}

    def client_soft_checks(self, libraries="all", uid=None):
        kg = self._import_kbgraph()
        out = self._call(kg.read.audit.client_soft_checks, libraries=libraries, uid=uid)
        items = contract_rule_sources(list(out.get("items") or []))
        return {"items": items, "total": out.get("total", len(items))}

    def recheck(self, libraries=None):
        """Operator only, read-only (API v1.1 §9.3): the loaded contract against the stored
        graph. ``kbgraph.recheck.recheck`` takes no audience, so the check is ours, as the
        MCP tool's is."""
        if self.audience != kblib.writer_audience(self.audiences_map):
            raise ScopeError(f"recheck is operator-only; audience {self.audience!r} may not run it")
        self._import_kbgraph()
        from kbgraph import recheck as _recheck
        try:
            out = _recheck.recheck(self.driver, libraries=libraries)
        except ValueError as e:
            raise KbapiError(f"bad request: {e}") from e
        out = copy.deepcopy(out)
        contract_rule_sources(out.get("items"))
        return out

    # -- writes ---------------------------------------------------------------

    def _sidecar_path(self, batch_id):
        """``<KB root>/kb/_state/kbapi/batches/<batch_id>.json``: the plugin ops a
        staged batch was translated from (index map for later processes)."""
        root = self.kb_root()
        if root is None or not re.match(r"^[0-9a-f]{32}$", str(batch_id)):
            return None
        return Path(root) / kblib.KB_DIRNAME / kblib.STATE_DIRNAME / "kbapi" / "batches" / \
            f"{batch_id}.json"

    def _save_sidecar(self, batch_id, tr):
        self._sidecars[batch_id] = tr
        p = self._sidecar_path(batch_id)
        if p is not None:
            try:
                kblib.write_json(p, tr.to_json())
            except OSError:
                pass

    def _load_sidecar(self, batch_id, api_ops=None):
        if batch_id in self._sidecars:
            return self._sidecars[batch_id]
        p = self._sidecar_path(batch_id)
        data = kblib.read_json(p) if p is not None and p.is_file() else None
        if isinstance(data, dict):
            tr = _Translation.from_json(data)
        else:
            if api_ops is None:
                api_ops = self.session().get_batch(batch_id).get("ops") or []
            tr = _Translation(_ops_from_api(api_ops), None)
            tr.api_ops = copy.deepcopy(api_ops)
            tr.api_of = list(range(len(api_ops)))
        self._sidecars[batch_id] = tr
        return tr

    def stage_batch(self, ops, reason, kind=None):
        self.require_write()
        if not str(reason or "").strip():
            raise KbapiError("stage_batch needs a reason")
        check_shapes(ops)
        tr = _Translation(ops, reason)
        kg = self._import_kbgraph()
        try:
            bid = self.session().stage_batch(tr.api_ops, actor=self.actor,
                                             audience=self.audience, reason=reason,
                                             kind=kind or "staged")
        except kg.write.ValidationError as e:
            d = kg.write.to_error_dict(e)
            rows = [{"index": i, "ref_or_uid": ref_or_uid(o), "violations": []}
                    for i, o in enumerate(ops)]
            for v in d.get("violations") or []:
                m = re.match(r"ops\[(\d+)\]", str(v.get("field") or ""))
                j = int(m.group(1)) if m else None
                idx = tr.api_of.index(j) if j is not None and j in tr.api_of else 0
                if rows:
                    rows[idx]["violations"].append(_v(v.get("code"), v.get("message"),
                                                      field=v.get("field")))
            raise BatchRejected("stage_batch refused the ops; nothing was staged",
                                {"batch_id": None, "ok": False, "op_results": rows,
                                 "gates": list(empty_gates().values()),
                                 "checked": len(ops)}) from e
        except Exception as e:
            raise self._write_error(e) from e
        self._save_sidecar(bid, tr)
        return bid

    def _client_gates(self, tr):
        """The plugin's gates, from the plugin ops and the graph as it is now."""
        gates = empty_gates()
        ops = tr.plugin_ops
        gates["zero_checked"]["checked"] = len(ops)
        if not ops:
            gates["zero_checked"]["failures"].append({"message": "the batch examined zero ops"})
        exists = {}

        def atom_exists(uid):
            if uid not in exists:
                try:
                    self.get_atom(uid, sections=[])
                    exists[uid] = True
                except NotFound:
                    exists[uid] = False
            return exists[uid]

        created = set()
        pc, rec = gates["path_collision"], gates["reconciliation"]
        for i, op in enumerate(ops):
            name = op.get("op")
            if name == "create_atom" and isinstance(op.get("ref"), str):
                ref = op["ref"]
                pc["checked"] += 1
                if ref in created or atom_exists(ref):
                    pc["failures"].append({"index": i, "uid": ref, "message":
                                           "uid already exists in the graph or the batch"})
                created.add(ref)
                edges = [(e.get("to"), e.get("type")) for e in op.get("edges") or []]
                src = ref
            elif name == "add_edge":
                edges, src = [(op.get("to"), op.get("type"))], op.get("from")
            else:
                continue
            for to, etype in edges:
                rec["checked"] += 1
                if not (isinstance(to, str) and (to in created or atom_exists(to))):
                    rec["failures"].append({"index": i, "from": src, "type": etype, "to": to,
                                            "message": "edge target resolves to no atom in "
                                                       "the graph or the batch"})
        return gates

    def _map_report(self, api_rep, tr, gates):
        """API v1 batch report → the plugin's report (module docstring)."""
        ops = tr.plugin_ops
        api_ops = api_rep.get("ops") or []
        by_api = {o.get("index"): o for o in api_ops}
        rows, conflicts, warnings = [], [], []
        first_of = {}
        for i, j in enumerate(tr.api_of):
            first_of.setdefault(j, i)
        for i, op in enumerate(ops):
            j = tr.api_of[i] if i < len(tr.api_of) else i
            viol = []
            e = by_api.get(j) or {}
            if first_of.get(j) == i:
                err = e.get("error") or {}
                if e.get("status") == "failed":
                    if err.get("code") == "validation_failed" and err.get("violations"):
                        viol = [_v(v.get("code"), v.get("message"), field=v.get("field"),
                                   rule_source=v.get("rule_source"))
                                for v in err["violations"]]
                    else:
                        viol = [_v(err.get("code") or "write_error", err.get("message") or "",
                                   expected_rev=err.get("expected_rev"),
                                   current_rev=err.get("current_rev"))]
                    if err.get("code") == "rev_mismatch":
                        conflicts.append({"index": i, "uid": err.get("subject_id"),
                                          "expected_rev": err.get("expected_rev"),
                                          "current_rev": err.get("current_rev")})
                elif e.get("status") in ("skipped", "not_run"):
                    viol = [_v(err.get("code") or e["status"],
                               err.get("message") or f"op not run ({e['status']})")]
                elif e.get("status") == "ok" and j in tr.doc_ids:
                    got = (e.get("result") or {}).get("subject_id")
                    if got != tr.doc_ids[j]:
                        viol = [_v("doc-id-mismatch",
                                   f"the write layer hashed {op.get('raw_path')!r} to {got}, "
                                   f"not {tr.doc_ids[j]}")]
            rows.append({"index": i, "ref_or_uid": ref_or_uid(op), "violations": viol})
            if first_of.get(j) == i and e.get("status") == "ok":
                for w in (e.get("result") or {}).get("warnings") or []:
                    warnings.append({"source": "op", "index": i, "kind": "op-warning",
                                     "message": str(w), "subject": ref_or_uid(op)})
        out_gates = [gates[g] for g in GATES]
        for g in api_rep.get("gates") or []:
            name = g.get("gate")
            if name == "batch":
                out_gates[2]["failures"].extend(
                    f for f in g.get("failures") or [] if out_gates[2]["checked"] == 0)
                continue
            fails = list(g.get("failures") or []) if not g.get("passed", True) else []
            if name == "reconciliation":
                gates["reconciliation"]["failures"].extend(fails)
                gates["reconciliation"]["server"] = {"checked": g.get("checked"),
                                                     "reports": g.get("reports") or []}
                continue
            out_gates.append({"name": name, "checked": g.get("checked", 0),
                              "failures": [] if g.get("report_only") else fails,
                              "report_only": bool(g.get("report_only")),
                              "applicable": g.get("applicable", True),
                              "reports": g.get("reports") or []})
        checked = len(ops)
        ok = (checked > 0 and all(not r["violations"] for r in rows)
              and all(not g["failures"] for g in out_gates))
        rep = {"batch_id": api_rep.get("batch_id"), "ok": ok, "op_results": rows,
               "gates": out_gates, "checked": checked,
               "warnings": gate_warnings(out_gates) + warnings}
        return rep, conflicts

    def validate_batch(self, batch_id):
        self.require_write()
        try:
            api_rep = self.session().validate_batch(batch_id)
        except Exception as e:
            raise self._write_error(e) from e
        tr = self._load_sidecar(batch_id)
        rep, _ = self._map_report(api_rep, tr, self._client_gates(tr))
        rep["batch_id"] = batch_id
        return rep

    def promote_batch(self, batch_id):
        self.require_write()
        tr = self._load_sidecar(batch_id)
        gates = self._client_gates(tr)
        if any(g["failures"] for g in gates.values()):
            rep, _ = self._map_report({"batch_id": batch_id, "ops": []}, tr, gates)
            raise BatchRejected(f"batch {batch_id} failed the plugin's gates; nothing changed",
                                rep)
        try:
            api_rep = self.session().promote_batch(batch_id)
        except Exception as e:
            raise self._write_error(e) from e
        rep, conflicts = self._map_report(api_rep, tr, gates)
        rep["batch_id"] = batch_id
        if api_rep.get("status") != "promoted":
            if conflicts:
                raise RevConflict(f"batch {batch_id}: expected_rev mismatch; nothing changed",
                                  rep, conflicts)
            raise BatchRejected(f"batch {batch_id} failed validation; nothing changed", rep)
        return self._promote_result(batch_id, api_rep, tr)

    @staticmethod
    def _promote_result(batch_id, api_rep, tr):
        """``promote_batch``'s return from the write layer's promote report (its
        ``ops[].result`` per API op) and the batch's translation."""
        by_api = {o.get("index"): o for o in api_rep.get("ops") or []}
        created, edges, docs, revs, unblocked, ents = {}, {}, {}, [], [], {}
        flags, disputes = {}, {}
        for i, op in enumerate(tr.plugin_ops):
            j = tr.api_of[i]
            res = (by_api.get(j) or {}).get("result") or {}
            name = op.get("op")
            if i in tr.inline:
                pos = tr.inline[i][1]
                ids = res.get("edge_ids") or []
                if pos < len(ids):
                    edges[i] = ids[pos]
                continue
            if name == "create_atom":
                created[op.get("ref") or res.get("subject_id")] = res.get("subject_id")
            elif name in ("add_edge", "mark_contradiction"):
                eid = res.get("subject_id") if name == "add_edge" else res.get("edge_id")
                if eid:
                    edges[i] = eid
                if name == "mark_contradiction" and res.get("flag_id"):
                    flags[op.get("ref") or str(i)] = res["flag_id"]
                if name == "mark_contradiction" and res:
                    disputes[op.get("ref") or str(i)] = dispute_of(op, res)
            elif name in ("raise_flag", "propose_type") and res.get("subject_id"):
                flags[op.get("ref") or str(i)] = res["subject_id"]
            elif name == "register_document":
                docs[i] = res.get("subject_id")
            if name == "transition_status":
                unblocked.extend(res.get("unblocked") or [])
            if isinstance(res.get("created"), list):
                ents[i] = list(res["created"])
        for o in api_rep.get("ops") or []:
            for r in o.get("revisions") or []:
                revs.append({"uid": r[0], "rev": r[1], "op": r[2],
                             "subject_kind": _subject_kind(r[0])})
        counts = dict(api_rep.get("counts") or {})
        counts.setdefault("created", len(created))
        return {"batch_id": batch_id, "status": "promoted", "created": created,
                "edges": edges, "documents": docs, "revisions": revs,
                "unblocked": unblocked, "entities_created": ents, "flags": flags,
                "disputes": disputes, "counts": counts}

    def dry_run(self, op, reason):
        self.require_write()
        if not str(reason or "").strip():
            raise KbapiError("dry_run needs a reason")
        check_shapes([op])
        tr = _Translation([op], reason)
        if len(tr.api_ops) != 1:
            raise KbapiError("dry_run takes one op")
        api = tr.api_ops[0]
        kg = self._import_kbgraph()
        out = {"ok": False, "op": op["op"], "violations": [], "result": None,
               "warnings": [], "diff": []}
        try:
            res = self.session().apply(api["op"], api["args"], actor=self.actor,
                                       audience=self.audience, reason=reason, dry_run=True)
        except (kg.write.ValidationError, kg.write.RevMismatch, kg.write.NotFound) as e:
            d = kg.write.to_error_dict(e)
            if d.get("violations"):
                out["violations"] = [_v(v.get("code"), v.get("message"), field=v.get("field"),
                                        rule_source=v.get("rule_source"))
                                     for v in d["violations"]]
            else:
                out["violations"] = [_v(d.get("code"), d.get("message"),
                                        expected_rev=d.get("expected_rev"),
                                        current_rev=d.get("current_rev"))]
            return out
        except Exception as e:
            raise self._write_error(e) from e
        res = dict(res)
        out.update(ok=True, result=res, warnings=list(res.get("warnings") or []),
                   diff=list(res.get("diff") or []))
        return out

    def discard_batch(self, batch_id):
        self.require_write()
        try:
            out = self.session().discard_batch(batch_id)
        except Exception as e:
            raise self._write_error(e) from e
        self._sidecars.pop(batch_id, None)
        return out

    def get_batch(self, batch_id):
        self.require_write()
        try:
            b = self.session().get_batch(batch_id)
        except Exception as e:
            raise self._write_error(e) from e
        out = {"batch_id": b.get("batch_id") or batch_id, "status": b.get("status"),
               "kind": b.get("kind"), "actor": b.get("actor"), "reason": b.get("reason"),
               "counts": b.get("counts"), "finished": b.get("finished"),
               "contract_version": b.get("contract_version"), "result": None}
        rep = b.get("report")
        # The write layer stores the promote report (report_json) on the Batch, with each
        # op's result: rebuild promote_batch's answer from it (learning #28a).
        if out["status"] == "promoted" and isinstance(rep, dict) \
                and rep.get("mode", "promote") == "promote" \
                and isinstance(rep.get("ops"), list):
            try:
                tr = self._load_sidecar(batch_id, api_ops=b.get("ops") or [])
                out["result"] = self._promote_result(out["batch_id"], rep, tr)
            except (KeyError, IndexError, TypeError, ValueError, AttributeError):
                out["result"] = None
        return out

    def request_hard_delete(self, uid, reason):
        self.require_write()
        if not str(reason or "").strip():
            raise KbapiError("request_hard_delete needs a reason")
        try:
            out = self.session().request_hard_delete(uid, actor=self.actor,
                                                     audience=self.audience, reason=reason)
        except Exception as e:
            raise self._write_error(e) from e
        return out["token"]

    def confirm_hard_delete(self, uid, token):
        self.require_write()
        if not token:
            raise KbapiError(f"hard delete of {uid!r} refused: no confirmation token")
        try:
            out = self.session().confirm_hard_delete(uid, token, actor=self.actor,
                                                     audience=self.audience)
        except Exception as e:
            raise self._write_error(e) from e
        return {"uid": out.get("subject_id", uid), "deleted": True,
                "batch_id": out.get("batch_id"), "tombstone_rev": out.get("rev"),
                "edges": out.get("edges") or [], "entity": out.get("entity"),
                "warnings": out.get("warnings") or []}

    # -- admin ----------------------------------------------------------------

    def build_status(self):
        self.require_write()
        kg = self._import_kbgraph()
        try:
            st = kg.read.status.build_status(self.driver, audience=self._aud(),
                                             kb_root=self.kb_root())
        except PermissionError as e:
            raise ScopeError(str(e)) from e
        last = {}
        for b in st.get("batches") or []:
            last[b.get("kind")] = {"id": b.get("id"), "status": b.get("status"),
                                   "finished": b.get("finished"), "started": b.get("started"),
                                   "counts": b.get("counts") or {},
                                   "contract_version": b.get("contract_version")}
        staged = []
        for status in ("staged", "validated", "invalid", "failed"):
            staged += [b.get("batch_id") or b.get("id")
                       for b in self.session().list_batches(status=status, limit=1000)]
        return {"last_batch_by_kind": last, "last_backup": st.get("backup"),
                "cutover": st.get("cutover"), "staged_batches": sorted(staged)}

    def manifest_drift(self, library=None):
        kg = self._import_kbgraph()
        libs = [library] if library else list(self.known_libraries)
        out = {}
        for lib in libs:
            if lib not in self.known_libraries:
                raise KbapiError(f"unknown library {lib!r}")
            # kb-graph resolves its own contract and vault locations: the plugin's
            # KB root may differ from the one kb-graph was configured with.
            detail = kg.contract.drift(lib)
            out[lib] = {"drifted": bool(detail), "detail": list(detail)}
        return out

    def backup(self):
        self.require_write()
        exe = self.kbgraph_root / ".venv" / "bin" / "kbgraph"
        if not exe.exists():
            raise KbapiError(f"kbgraph CLI not found at {exe}")
        proc = subprocess.run([str(exe), "backup", "--profile", self.profile],
                              capture_output=True, text=True, timeout=600)
        if proc.returncode != 0:
            raise KbapiError(f"kbgraph backup failed: {proc.stderr.strip()[-400:]}")
        kg = self._import_kbgraph()
        last = kg.read.status.last_backup(self.kb_root())
        return {"path": (last or {}).get("path"), "at": (last or {}).get("created_at")}


# ----------------------------------------------------------------- connecting

def resolve_backend(backend=None):
    """Argument, else env ``KBAPI_BACKEND``, else config ``backend`` (A18), else kbgraph."""
    if not backend:
        backend = os.environ.get(ENV_BACKEND)
    if not backend:
        try:
            backend = kblib.load_config().get("backend")
        except kblib.ConfigMissing:
            backend = None
    backend = backend or "kbgraph"
    if backend not in BACKENDS:
        raise KbapiError(f"unknown backend {backend!r}; expected one of {BACKENDS}")
    return backend


def _load_fake_module():
    if str(TESTS_DIR) not in sys.path:
        sys.path.insert(0, str(TESTS_DIR))
    import fake_kbapi
    return fake_kbapi


def connect(backend=None, audience=None, **kw):
    """Return a client for ``audience`` (None: the writing audience) on the chosen backend.

    Fake keyword arguments: ``store`` (share one in-memory graph between clients),
    ``categories``, ``manifests``, ``actor``, ``kb_root``, ``kbgraph_root`` (the
    checkout whose fixture contract it serves). kbgraph keyword
    arguments: ``config``, ``kbgraph_root``, ``python``, ``profile``, ``actor``,
    ``kb_root``.
    """
    backend = resolve_backend(backend)
    if backend == "fake":
        return _load_fake_module().FakeClient(audience=audience, **kw)
    return KbgraphClient(audience=audience, **kw)


# ------------------------------------------------------------- interpreter hop

_LIVE_MODULES = ("neo4j", "yaml", "dotenv", "kbgraph")


def live_importable(kbgraph_root):
    """True when the live backend's modules resolve under this interpreter."""
    root = str(kbgraph_root)
    if root not in sys.path:
        sys.path.insert(0, root)
    try:
        return all(importlib.util.find_spec(m) is not None for m in _LIVE_MODULES)
    except (ImportError, ValueError):
        return False


def reexec_if_needed(backend=None, config=None):
    """Re-execute the current script under the config's ``python`` when the live
    backend's modules (neo4j, kbgraph and their deps) are not importable here.

    Returns False when nothing was needed (fake backend, or already importable).
    Never returns after a successful exec. Raises KbapiError when the configured
    interpreter is missing or a re-exec already happened (no loops), and the
    kblib config errors (exit 2) when the config is missing.
    """
    if resolve_backend(backend) != "kbgraph":
        return False
    cfg = config if config is not None else kblib.load_config()
    export_instance_env(cfg)
    if live_importable(kblib.kbgraph_root(cfg)):
        return False
    python = kblib.render_atlas_dir(cfg.get("python"))
    if os.environ.get(ENV_REEXECED) == "1":
        raise KbapiError(f"neo4j/kbgraph still not importable after re-exec under {python}")
    if not python or not os.path.isfile(python) or not os.access(python, os.X_OK):
        raise KbapiError(f"configured python {python!r} is not an executable file")
    # abspath, not realpath: a venv's python is a symlink to its base interpreter, and
    # only the venv path brings the venv's site-packages (the env flag stops loops).
    if os.path.abspath(os.path.expanduser(python)) == os.path.abspath(sys.executable):
        raise KbapiError(f"neo4j/kbgraph not importable under the configured python {python}")
    if not sys.argv or not sys.argv[0]:
        raise KbapiError("cannot re-exec: no script path in sys.argv")
    env = dict(os.environ)
    env[ENV_REEXECED] = "1"
    sys.stdout.flush()
    sys.stderr.flush()
    os.execve(python, [python] + sys.argv, env)
    return True  # pragma: no cover (execve does not return)


# --------------------------------------------------- reference hash comparison

_REF_HASH_CODE = (
    "import json, sys\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "from kbgraph.parse import body_sha256\n"
    "texts = json.load(sys.stdin)\n"
    "print(json.dumps([body_sha256(t) for t in texts]))\n"
)


def kbgraph_reference_body_sha256(texts, kbgraph_root=None, python=None, timeout=60):
    """Hash ``texts`` with ``kbgraph.parse.body_sha256`` under kb-graph's interpreter.

    For tests only: proves ``kblib.body_sha256`` equals kb-graph's. Runs a child
    process (no Neo4j, no network, ``-B`` so nothing is written into kb-graph).
    Raises KbapiError when kb-graph or its venv is not usable.
    """
    texts = list(texts)
    root = Path(kbgraph_root) if kbgraph_root else kblib.kbgraph_root()
    py = Path(python) if python else root / ".venv" / "bin" / "python"
    if not root.is_dir() or not py.exists():
        raise KbapiError(f"kb-graph checkout or interpreter missing ({root}, {py})")
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    env.pop("PYTHONPATH", None)
    with tempfile.TemporaryDirectory() as cwd:
        try:
            proc = subprocess.run([str(py), "-B", "-c", _REF_HASH_CODE, str(root)],
                                  input=json.dumps(texts), capture_output=True,
                                  text=True, encoding="utf-8", timeout=timeout, cwd=cwd,
                                  env=env)
        except (OSError, subprocess.SubprocessError) as e:
            raise KbapiError(f"cannot run {py}: {e}") from e
    if proc.returncode != 0:
        raise KbapiError(f"kbgraph.parse failed: {proc.stderr.strip()[-400:]}")
    try:
        out = json.loads(proc.stdout)
    except ValueError as e:
        raise KbapiError(f"unexpected output from kbgraph.parse: {proc.stdout[:200]!r}") from e
    if not isinstance(out, list) or len(out) != len(texts):
        raise KbapiError("kbgraph.parse returned the wrong number of hashes")
    return out
