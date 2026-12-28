#!/usr/bin/env python3
"""
kb_validate_ops.py — a thin local pre-check of one ops file before it is assembled.

    kb_validate_ops.py --ops <file> --library <lib> [--writer author|edit|remediate|resolve]
                       [--out <path>] [--no-remote] [--backend <name>]

Local only: no graph, no contract read (skills/kb-ingest/references/ops-spec.md §6).
It checks what the write layer cannot see because it lives in the ops file, not in
the ops:

- file shape: a JSON object; the ten top-level keys, all present, nothing unknown,
  their types; ``library`` is a configured library equal to ``--library``, and every
  ``create_atom`` / ``record_ledger`` / ``register_document`` names it (one library
  per file); ``edit``/``remediate``/``resolve`` files have ``raw_path`` null and
  ``status: "edited"``; the file ``status`` agrees with its ops (§2);
- every op: a known name, its required arguments (``kbapi.OP_REQUIRED``), no
  unknown argument, allowed for ``--writer`` (``OP_WRITERS``, ops-spec §4), and the
  per-writer rules (an author cites only the file's doc_id, gives a ``ref`` on every
  create, writes no inline edges, and sets operator-ignore only from a Board Edits
  note's ``ignore=true`` line for that uid, dated by the line, the note as evidence:
  the one rule that reads the raw note; kb-resolve's ``resolve_flag`` carries a ``note``);
- ``expected_rev`` present, a non-negative integer, where kbapi requires it;
- refs (§5): an atom ref or a flag ref is created once and never used before the
  op that creates it in this file;
- the forbidden fields: write-layer fields, ``relationships``, ``counterpart`` and
  ``category`` never sent; ``tags`` and the own-op fields (status, stages, stale)
  never in ``patch.fields``; ``lifecycle: disputed`` and the dispute edge only
  through the dispute ops (the write layer would stage a bare ``add_edge`` of it);
  no ``title`` patch from an author (``--writer remediate`` and ``--writer resolve``
  may patch ``counterpart``: null to clear a dead one, or the right uid, so the
  clear shares one batch with the resolve that ends the dispute, pilot D17);
- the ``## State`` section (pilot D13, ops-spec §4.2a): an author never patches it
  on an existing atom (``state_write``) except as a State supersession proposal, an
  ``update_atom`` whose ``reason`` is the marker
  ``state-supersede: doc=<doc_id> line="<superseded line>" — <what changed>``,
  patching ``## State`` alone, keeping the superseded line and ending with one new
  dated line, after the item's ``link_document`` on that atom and as the last op on
  it, at most one per atom (``bad_state_supersede``). A marked op is checked the same
  way for every writer. The proposals found are listed in the report
  (``state_proposals``) and counted in the summary: kb-ingest's Checkpoint 2 shows
  each one to the operator and never auto-promotes a batch that carries one.

Everything else the contract decides (categories, dates, which categories carry a status or stages, revs) is the write layer's:
``kb_batch.py validate`` stages the whole batch and its report is authoritative.
``--no-remote`` and ``--backend`` are accepted and ignored, so existing command lines
keep working.

**Ontology v2 checks** (``v2_checks``; only when the library's contract carries the v2
keys, read through ``kb_vocab.py``: ``--contract-dir``, env ``KBGRAPH_CONTRACT_DIR``,
config ``contract_dir``, else ``get_contract``; nothing is hard-coded). Blocking:

- an edge type outside the library's vocabulary (``unknown_edge_type``); ends that are
  not an allowed pair, subtypes included, a cross-library end compared through the
  manifest's ``aligned_categories`` and kb-graph's ``kinds.yaml`` (``edge_pair``; with
  neither, such an edge is listed in ``unchecked``);
- the last-resort type without ``rule: <prefix><verb>`` (``generic_edge_rule``), with a
  verb that names a declared type or reading (``generic_edge_declared``: use that type,
  flipped when it is the inverse reading); an author writing the arbiter's
  ``provisional:`` rule (``provisional_rule``);
- no ``evidence`` on an edge (``missing_evidence``; ontology v2 atom rule 9: every edge,
  unless the contract's ``edge_rules.evidence_exempt`` names its type); an author's
  evidence that is neither a quote nor a ``§<section>`` reference
  (``missing_evidence_quote``: a raw path or doc id alone is not evidence any more);
- the same type both ways between two atoms, or the same edge twice, in the file or
  against the pack's known edges (``two_way_edge``, ``duplicate_edge``);
- an edge to a more private library (``up_edge``, down-only), or from an atom of another
  library (``edge_from_other_library``); a contradiction across libraries between two
  Entities (``contradicts_cross_entity``);
- an edge property the type does not take or a value outside its list (``bad_edge_prop``);
- ``assertion`` on a category that does not carry it or with a value it does not allow
  (``bad_assertion``); an outcome record that lacks a required key, has a standing
  outside the list, sits on a category that takes none, or (author) names another
  document (``bad_outcome_record``); ``subtype`` outside the category's list when the
  contract's ``subtype_check`` blocks (``bad_subtype``).

Validator parity (kb-pipeline 2.2.0, D5/D6), also v2 only: a field value outside the
manifest's ``enums`` or a per-category enum field on a category it is not defined for
(``bad_enum``; ``decay``/``teachable`` there warn), and a ``sources`` entry the manifest's
``sources_rule`` refuses (``bad_source``), and a ``create_atom`` missing or leaving empty a field
the manifest's ``required_fields`` / ``category_extras.<cat>.required_fields`` names
(``missing_required_field``; write-layer-owned fields and ``category`` are skipped;
``aliases_required_categories`` counts too), a ``create_atom`` under a section floor or
without a ``required_sections`` heading (``missing_required_section``), and a field the
manifest's ``forbidden_fields`` lists (``forbidden_field``). Local, every contract: an edit / remediate /
resolve file may leave out every envelope key but ``library``, ``reason`` and ``ops``
(``with_envelope_defaults``); ``remove_edge`` / ``update_edge`` take the edge ``id``
(``edge_id`` accepted) and never ``from``/``to`` (``edge_by_id``); retire last: an edge op
after a ``retire_atom`` (``retire_order``), an op naming the atom after its retire
(``after_retire``) and an ``add_edge`` to or from an atom the file retires
(``edge_to_retired``). ``--out /dev/null`` (any non-regular file) is written in place.

Report-only (``warnings``; never change the exit code): a quote not found in the raw
note (``evidence_not_in_source``, ``outcome_quote_not_in_source``), an unknown subtype
under a report-only ``subtype_check``, the contract's ``cardinality`` rules and
``organisation_guard`` counted over this file's edges (and the pack's known edges for
maxima), a new case study with no ``assertion`` (``missing_assertion``), an outcome
metric that reads as our commercials (``commercial_outcome``). Edges whose ends could not
be placed (an existing atom the pack, alias table, identities and owners do not know, and
whose uid names no category) are listed in ``unchecked``. Those files are found beside
the ops file (``<work>/staging/<id>.ops.json`` → ``<work>/packs/<id>.json``,
``<work>/packs/alias-table.json``, ``<work>/identities.json``, ``<work>/owners.json``) or
passed with ``--pack``, ``--alias-table``, ``--identities``, ``--owners``. The raw note is
read from ``<kb>/_state/bodies/<doc_id>.md`` (the registered body), else the raw root.
When the contract cannot be read the v2 checks are skipped and the summary says
``vocab: "unavailable"`` with the reason.

Exit 0 clean · 1 violations · 2 stop (plugin config missing) · 3 checked nothing
(empty or unparseable file, or an empty op list).

``local_checks`` is reused by ``kb_batch.py assemble``.
"""
import argparse
import json
import os
import re
import sys
import unicodedata
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402
import kbapi  # noqa: E402
import kb_vocab  # noqa: E402

WRITERS = ("author", "edit", "remediate", "resolve")
NON_INGEST_WRITERS = ("edit", "remediate", "resolve")
# "edited": a kb-edit / kb-remediate / kb-resolve file with no raw note behind it
# (ops-spec §2). It is a file status only, never a ledger status.
EDITED = "edited"
FILE_STATUSES = ("ingested",) + tuple(kbapi.LEDGER_STATUSES) + (EDITED,)

TOP_REQUIRED = ("raw_path", "doc_id", "library", "reason", "status", "ops", "drops",
                "unbanked", "injection_reports", "open_questions_logged")
TOP_KEYS = frozenset(TOP_REQUIRED)

# ops-spec §4 "Who emits it". register_document is kb_register.py's alone;
# kb-edit emits every op in skills/kb-edit/references/op-catalogue.md.
OP_WRITERS = {
    "create_atom": ("author", "edit", "remediate"),
    "update_atom": ("author", "edit", "remediate", "resolve"),
    "retire_atom": ("edit", "remediate", "resolve"),
    "restore_atom": ("edit", "resolve"),
    "add_edge": ("author", "edit", "remediate"),
    "update_edge": ("edit", "remediate"),
    "remove_edge": ("author", "edit", "remediate"),
    "transition_status": ("author", "edit", "resolve"),
    "set_stage": ("author", "edit"),
    "merge_entities": ("edit", "remediate", "resolve"),
    "split_entity": ("edit", "remediate"),
    "attach_facet": ("author", "edit", "remediate", "resolve"),
    "register_document": (),
    "link_document": ("author", "edit", "remediate", "resolve"),
    "mark_contradiction": ("author", "edit", "resolve"),
    "resolve_flag": ("resolve",),
    "record_ledger": ("author",),
    # API v1 ops added in W3 (kb-graph docs/api.md §3.2)
    "set_stale": ("author", "edit"),
    "set_operator_ignore": ("author", "edit"),
    "needs_review_sweep": ("edit",),
    "add_tags": ("author", "edit", "remediate"),
    "remove_tags": ("author", "edit", "remediate"),
    "unlink_document": ("edit", "remediate"),
    "rename_entity": ("edit", "remediate"),
    "set_entity_aliases": ("edit", "remediate"),
    "rename_tag": ("edit", "remediate"),
    # API v1.1 round 2 (kb-graph docs/api.md §9.8). The contract (rules/<lib>/operational.md
    # "Flags and the review log", decision D2) has the ingest raise review entries as
    # Flags; kb-edit and kb-resolve raise them by hand. The decay ops (D3, R17):
    # kb-resolve (decayed references) and kb-edit; no author marks an atom stale.
    "raise_flag": ("author", "edit", "resolve"),
    # the type recogniser (ops-spec §4.31); closed by kb-resolve's resolve_flag
    "propose_type": ("author", "edit"),
    "mark_stale": ("edit", "resolve"),
    "clear_stale": ("edit", "resolve"),
    # atlas v2: dated activity as an Event (kb-graph add_event). An ingest author writes one
    # when the source states dated activity (a library with event_rules) or a pursuit's
    # stage change (a library whose enums carry the stage): ops-spec §4.29, v2_checks.
    "add_event": ("author", "edit"),
    # atlas v2 (pre-Phase-4): one outcome record on an atom, by document; idempotent. The
    # author's way to add a record to an atom another document already holds (ops-spec
    # §4.30), instead of update_atom fields.outcomes.
    "add_outcome": ("author", "edit", "remediate"),
}

# Optional arguments per op: kbapi's (references/kbapi-assumptions.md "Ops vocabulary").
OP_OPTIONAL = kbapi.OP_OPTIONAL

# Ops whose `uid` names an atom the op revises, and the edge ops whose `id` names an
# edge (kb_batch.py maps a file's subjects with them).
UID_TOUCH_OPS = ("update_atom", "retire_atom", "restore_atom", "transition_status",
                 "set_stage", "set_stale", "set_operator_ignore", "link_document",
                 "unlink_document", "mark_contradiction", "add_tags", "remove_tags",
                 "mark_stale", "clear_stale")
UID_READ_OPS = UID_TOUCH_OPS + ("attach_facet", "add_event", "add_outcome")
EDGE_TOUCH_OPS = ("update_edge", "remove_edge")

# The forbidden-field list.
WRITE_LAYER_FIELDS = ("uid", "origin", "rev", "libraries", "cited_libraries", "mixed",
                      "retired", "created_at", "updated_at", "expires_on")
NEVER_FIELDS = WRITE_LAYER_FIELDS + ("relationships", "counterpart", "category")
# Fields a writer may patch although NEVER_FIELDS lists them: kb-remediate's
# entity-review drafts clear a dangling ``counterpart`` (null) or set the right uid;
# kb-resolve does the same in the batch that ends a dispute the dead counterpart
# kept alive (pilot D17: a batch has one kind, so the clear cannot go separately).
WRITER_PATCHABLE = {"remediate": ("counterpart",), "resolve": ("counterpart",)}
UID_LIKE = re.compile(r"^[a-z][a-z0-9-]*:\S+$")
OWN_OP_FIELDS = ("status", "status_updated", "stages", "stages_inferred", "stale",
                 "stale_since")
AUTHOR_ONLY_FORBIDDEN = ("title",)

HEX64 = re.compile(r"^[0-9a-f]{64}$")
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Plugin-local ops (ops-spec §4.28): never sent to the write layer. ``kb_batch.py
# assemble`` moves them, with the item's ``link_document`` on the same atom, out of
# the write batch into ``<work>/attach-ops.json``; ``kb_attach.py`` applies them after
# promote against the atom's live text and rev (learning #39: hub updates as a
# sequential post-promote pass, as wiki-ingest's attacher did).
LOCAL_OPS = {"append_lines": ("uid", "sections", "event_date")}
LOCAL_OPTIONAL = {"append_lines": ("sources",)}
LOCAL_WRITERS = {"append_lines": ("author",)}
# ops an item may write on an atom it appends to; everything goes to the attach pass
ATTACH_COMPANIONS = ("link_document",)

# Field types the write layer enforces (learning #36): checked locally so a wrong
# type costs a self-check, not a discard and re-stage.
LIST_OF_STR_FIELDS = ("sources", "aliases")

# State supersession (pilot D13, ops-spec §4.2a). The contract has agents write no
# ``## State`` section (rules/my/operational.md "Events instead of the State
# section"); an author may only PROPOSE one supersession of a dated State line that
# the item's newer document positively contradicts or completes. The marker lives in
# the op's ``reason`` (the only free argument the write layer accepts on update_atom,
# kept on the Revision), so the proposal is auditable after promote.
STATE_HEADING = "## State"
STATE_MARK = "state-supersede:"
STATE_MARK_RE = re.compile(
    r'^state-supersede:\s*doc=(?P<doc>[0-9a-f]{64})\s+line="(?P<line>.+?)"'
    r'\s+(?:—|--)\s+(?P<what>\S.*)$', re.S)
DATED_LINE = re.compile(r"^-\s+(?P<date>\d{4}-\d{2}-\d{2})\b")
QUOTE_DATE = re.compile(r"^(?P<date>\d{4}-\d{2}-\d{2})\b")
IN_PLACE_RAW = re.compile(r"^wiki-[A-Za-z0-9_-]+/_raw/.+")


def _v(code, message, index=None, source="local"):
    return {"source": source, "index": index, "code": code, "message": message}


def _is_int(x):
    return isinstance(x, int) and not isinstance(x, bool)


def _is_str(x):
    return isinstance(x, str) and x.strip() != ""


def load_ops_file(path):
    """Return ``(data, error)``. ``error`` is set when the file is missing, empty or
    not a JSON object (the caller exits 3)."""
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as e:
        return None, f"cannot read {p}: {e}"
    if not text.strip():
        return None, f"{p} is empty"
    try:
        data = json.loads(text)
    except ValueError as e:
        return None, f"{p} is not valid JSON: {e}"
    if not isinstance(data, dict):
        return None, f"{p} is not a JSON object"
    if not data:
        return None, f"{p} is an empty object"
    return data, None


def raw_path_problem(raw_path, library):
    """None when ``raw_path`` is a KB-relative raw path of ``library``; else
    ``(code, message)``."""
    if not isinstance(raw_path, str) or not raw_path:
        return "bad_raw_path", "raw_path must be a non-empty string"
    if raw_path.startswith("/") or "\\" in raw_path or ".." in raw_path.split("/"):
        return "bad_raw_path", "raw_path must be a Knowledge-Base-relative POSIX path"
    if raw_path.startswith(kblib.RAW_PREFIX):
        if kblib.library_of(raw_path) != library:
            return "single_library", f"raw_path {raw_path!r} is not under kb/_raw/{library}/"
        return None
    if IN_PLACE_RAW.match(raw_path):
        return None
    return ("bad_raw_path",
            "raw_path must be kb/_raw/<library>/… or a wiki-*/_raw/… path registered in place")


# ---------------------------------------------------------------- file shape

# D5 (5a-2): an edit / remediate / resolve file has no raw note, so the write layer never sees
# its envelope; these keys may be left out and take these values (library, reason and ops are
# still required).
ENVELOPE_DEFAULTS = {"raw_path": None, "doc_id": None, "status": EDITED, "drops": [],
                     "unbanked": [], "injection_reports": [], "open_questions_logged": False}


def with_envelope_defaults(data, writer=None):
    """``data`` with the missing envelope keys filled (``ENVELOPE_DEFAULTS``) when it is a
    non-ingest file: ``--writer`` edit, remediate or resolve, or (writer-neutral, assemble)
    a file with no ``raw_path`` whose ``status`` is absent or ``edited``. An ingest file
    (``--writer author``, or one citing a raw note) keeps the full envelope rule."""
    if not isinstance(data, dict) or writer == "author":
        return data
    if writer is None and not (data.get("raw_path") is None
                               and data.get("status", EDITED) == EDITED):
        return data
    missing = [k for k in ENVELOPE_DEFAULTS if k not in data]
    if not missing:
        return data
    out = dict(data)
    for k in missing:
        out[k] = json.loads(json.dumps(ENVELOPE_DEFAULTS[k]))
    return out


def _check_top(data, library, writer, out):
    for k in sorted(set(data) - TOP_KEYS):
        out.append(_v("unknown_key", f"unknown top-level key {k!r}"))
    for k in TOP_REQUIRED:
        if k not in data:
            out.append(_v("missing_key", f"top-level key {k!r} is required"))
    # edit/remediate/resolve files (and the writer-neutral assemble check) need
    # not come from a raw note: raw_path and doc_id may be null there (§2).
    nullable = writer != "author"
    non_ingest = writer in NON_INGEST_WRITERS
    lib = data.get("library")
    if "library" in data:
        if lib not in kblib.libraries():
            out.append(_v("bad_library", f"library {lib!r} is not one of {list(kblib.libraries())}"))
        elif library is not None and lib != library:
            out.append(_v("single_library",
                          f"file library {lib!r} differs from --library {library!r}"))
    if non_ingest and data.get("raw_path") is not None:
        out.append(_v("bad_raw_path", f"--writer {writer}: raw_path must be null (no raw note); a file citing a raw note "
                          "is an ingest file (--writer author)"))
    elif "raw_path" in data and not (data["raw_path"] is None and nullable):
        prob = raw_path_problem(data["raw_path"], lib if lib in kblib.libraries() else library)
        if prob:
            out.append(_v(*prob))
    if "doc_id" in data and not (data["doc_id"] is None and nullable):
        d = data["doc_id"]
        if not (isinstance(d, str) and HEX64.match(d)):
            out.append(_v("bad_doc_id", "doc_id must be the 64-hex body sha256"))
    if "reason" in data and not _is_str(data["reason"]):
        out.append(_v("bad_reason", "reason must be a non-empty string"))
    if "status" in data:
        st = data["status"]
        if non_ingest and st != EDITED:
            out.append(_v("bad_status", f"--writer {writer}: status must be {EDITED!r}"))
        elif writer == "author" and st == EDITED:
            out.append(_v("bad_status", f"status {EDITED!r} is for edit, remediate and "
                                        f"resolve files, not an ingest item"))
        elif st not in FILE_STATUSES:
            out.append(_v("bad_status", f"status must be one of {list(FILE_STATUSES)}"))
    if "drops" in data:
        dr = data["drops"]
        if not (isinstance(dr, list) and all(isinstance(x, dict) and _is_str(x.get("reason"))
                                             and set(x) <= {"reason"} for x in dr)):
            out.append(_v("bad_drops", "drops must be a list of {reason} objects"))
    for k in ("unbanked", "injection_reports"):
        if k in data and not (isinstance(data[k], list)
                              and all(isinstance(x, str) for x in data[k])):
            out.append(_v("bad_" + k, f"{k} must be a list of strings"))
    if "open_questions_logged" in data and not isinstance(data["open_questions_logged"], bool):
        out.append(_v("bad_open_questions_logged", "open_questions_logged must be a boolean"))


def _check_status(data, ops, writer, out):
    """The file's ``status`` against its ops (ops-spec §2)."""
    status, doc = data.get("status"), data.get("doc_id")
    if status not in FILE_STATUSES:
        return
    names = [op.get("op") for op in ops if isinstance(op, dict)]
    if status == EDITED:
        if "record_ledger" in names:
            out.append(_v("status_mismatch", "status edited: record_ledger belongs only to an "
                                             "ingest item"))
        return
    if status == "ingested":
        if "record_ledger" in names:
            out.append(_v("status_mismatch",
                          "status ingested: record_ledger belongs only to a file that produced "
                          "no atom"))
        if writer in NON_INGEST_WRITERS or (doc is None and writer is None):
            return  # the link rule is an ingest rule: edits need not cite a raw note
        # Only create_atom documents and link_document write the FED ledger edge;
        # update_atom add_documents and a transition's evidence add CITES without FED
        # (R11), so the Document would look never ingested to kb_detect.
        linked = any(isinstance(op, dict) and (
            (op.get("op") == "create_atom" and isinstance(op.get("documents"), list)
             and doc in op["documents"])
            or (op.get("op") == "link_document" and op.get("doc_id") == doc)) for op in ops)
        if not linked:
            out.append(_v("status_mismatch",
                          "status ingested needs an op that links doc_id (create_atom documents "
                          "or link_document; update_atom add_documents and transition evidence "
                          "write no FED ledger row, R11)"))
        if writer == "author":
            for i, op in enumerate(ops):
                if not isinstance(op, dict) or op.get("op") != "update_atom":
                    continue
                patch = op.get("patch") if isinstance(op.get("patch"), dict) else {}
                if op.get("documents") or patch.get("add_documents"):
                    out.append(_v("use_link_document",
                                  "update_atom: an author links a document with link_document, "
                                  "not documents / patch.add_documents (no FED ledger row, R11)",
                                  i))
    else:
        if len(ops) != 1 or names != ["record_ledger"]:
            out.append(_v("status_mismatch",
                          f"status {status}: the file holds exactly one record_ledger op and "
                          f"nothing else"))
            return
        op = ops[0]
        if op.get("status") != status:
            out.append(_v("status_mismatch",
                          f"record_ledger status {op.get('status')!r} differs from file status "
                          f"{status!r}", 0))
        if op.get("doc_id") != doc:
            out.append(_v("status_mismatch", "record_ledger doc_id differs from the file's", 0))


# -------------------------------------------------------- per-op local rules

def type_slug(name):
    """The write layer's form of a proposed type's name (kbgraph.entities.slugify)."""
    s = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-") or "unnamed"


def _check_proposal_repeats(ops, out):
    """One ``propose_type`` per proposed type and section in a file."""
    seen = {}
    for i, op in enumerate(ops):
        if not (isinstance(op, dict) and op.get("op") == "propose_type"
                and _is_str(op.get("proposed_type")) and _is_str(op.get("section"))):
            continue
        key = (type_slug(op["proposed_type"]), " ".join(op["section"].split()).casefold())
        if key in seen:
            out.append(_v("duplicate_proposal",
                          f"propose_type: op {seen[key]} already proposes {key[0]!r} for this "
                          f"section; one per type and section", i))
        seen.setdefault(key, i)


def _check_proposals(ops, vocab, lib, viol):
    """``propose_type`` against the contract: only in a library with a ``type_recogniser``
    rule, a proposed type the library lacks, and a ``nearest`` it has."""
    for i, op in enumerate(ops):
        if not (isinstance(op, dict) and op.get("op") == "propose_type"):
            continue
        if not vocab.manifest.get("type_recogniser"):
            viol.append(_w("no_type_recogniser",
                           f"propose_type: the {lib} contract has no type_recogniser rule; "
                           f"remove the op", i))
            continue
        name, near = op.get("proposed_type"), op.get("nearest")
        if _is_str(name) and type_slug(name) in vocab.categories:
            viol.append(_w("bad_proposal", f"propose_type: {lib} already has the type "
                                           f"{type_slug(name)!r}; write the atom instead", i))
        if _is_str(near) and " ".join(near.split()) not in vocab.categories:
            viol.append(_w("bad_proposal", f"propose_type: nearest {near!r} is not an entry type "
                                           f"of {lib} ({', '.join(vocab.categories)})", i))


def _patch_field_violations(fields, writer, i, out):
    # writer None is the writer-neutral subset (kb_batch.py assemble): a field some
    # writer may patch passes here; the per-writer rule runs with --writer.
    patchable = (set().union(*WRITER_PATCHABLE.values()) if writer is None
                 else WRITER_PATCHABLE.get(writer, ()))
    for k, val in fields.items():
        if k in LIST_OF_STR_FIELDS and val is not None and not (
                isinstance(val, list) and all(isinstance(x, str) for x in val)):
            out.append(_v("bad_field_type", f"patch.fields.{k} must be a list of strings", i))
        if k == "outcomes" and writer == "author" and val:
            out.append(_v("outcomes_on_update",
                          "patch.fields.outcomes: an ingest author never sends outcome records "
                          "through update_atom (another document's records live on that atom). "
                          "Write one add_outcome op per record (document = this file's doc_id); "
                          "create_atom may still carry fields.outcomes", i))
            continue
        if k in patchable:
            if not (val is None or (isinstance(val, str) and UID_LIKE.match(val))):
                out.append(_v("bad_patch", f"patch.fields.{k} is null or an atom uid", i))
            continue
        if k == "tags":
            out.append(_v("forbidden_patch_field",
                          "patch.fields.tags is refused by the write layer: use patch.add_tags "
                          "/ patch.remove_tags or the add_tags / remove_tags ops", i))
        elif k in NEVER_FIELDS:
            out.append(_v("forbidden_patch_field",
                          f"patch.fields.{k} is never sent (write-layer field or argument)", i))
        elif k in OWN_OP_FIELDS:
            out.append(_v("forbidden_patch_field",
                          f"patch.fields.{k} changes only through transition_status / set_stage "
                          "/ set_stale", i))
        elif k == "lifecycle" and val == "disputed":
            out.append(_v("forbidden_patch_field",
                          "lifecycle 'disputed' is set only by mark_contradiction or "
                          "mark_stale", i))
        elif writer == "author" and k in AUTHOR_ONLY_FORBIDDEN:
            out.append(_v("forbidden_patch_field", f"authors may not patch {k!r}", i))


def _foreign(docs, file_doc):
    if isinstance(docs, str):
        docs = [docs]
    return isinstance(docs, list) and any(d != file_doc for d in docs)


def _check_op(op, i, file_lib, file_doc, writer, out, append_uids=()):
    """The local rules of one known op with its required arguments present."""
    name = op["op"]
    author = writer == "author"
    attach_link = name in ATTACH_COMPANIONS and op.get("uid") in append_uids
    if name in kbapi.EXPECTED_REV_OPS and not (attach_link and "expected_rev" not in op):
        er = op.get("expected_rev")
        if not (_is_int(er) and er >= 0):
            out.append(_v("missing_expected_rev",
                          f"{name}: expected_rev must be a non-negative integer", i))
    if name == "mark_contradiction" and "evidence" in op:
        # a dispute's evidence is document ids, never prose: the write layer resolves each
        # as a Document and refuses text (pilot D6). Other ops' evidence shape stays the
        # write layer's (test_contract_rules_are_left_to_the_write_layer).
        ev = op["evidence"]
        evs = [ev] if isinstance(ev, str) else ev
        if not (isinstance(evs, list) and all(isinstance(d, str) and HEX64.match(d) for d in evs)):
            out.append(_v("bad_evidence", f"{name}: evidence is a doc_id (64-hex) or a list "
                                          "of them, never text; the explanation goes in reason", i))
        elif author and _foreign(evs, file_doc):
            out.append(_v("foreign_document",
                          "mark_contradiction: an author's evidence is the file's doc_id", i))
    if name in ("create_atom", "record_ledger", "register_document") \
            and op["library"] != file_lib:
        out.append(_v("single_library", f"{name} library {op['library']!r} differs from file "
                                        f"library {file_lib!r}", i))
    if name == "create_atom":
        fields = op["fields"]
        if isinstance(fields, dict):
            for k in fields:
                if k in NEVER_FIELDS:
                    out.append(_v("forbidden_field", f"create_atom: fields.{k} is never sent", i))
                elif k in LIST_OF_STR_FIELDS and not (
                        isinstance(fields[k], list) and all(isinstance(x, str) for x in fields[k])):
                    out.append(_v("bad_field_type",
                                  f"create_atom: fields.{k} must be a list of strings", i))
            if fields.get("lifecycle") == "disputed":
                out.append(_v("forbidden_field",
                              "lifecycle 'disputed' is set only by mark_contradiction or "
                              "mark_stale", i))
        if author:
            if _foreign(op["documents"], file_doc):
                out.append(_v("foreign_document",
                              "create_atom: an author cites only the file's doc_id", i))
            if "ref" not in op:
                out.append(_v("missing_ref",
                              "create_atom: authors give the proposed uid as ref", i))
            if op.get("edges"):
                out.append(_v("inline_edges",
                              "create_atom: authors write add_edge ops, not inline edges", i))
    elif name == "update_atom":
        patch = op["patch"]
        if isinstance(patch, dict) and isinstance(patch.get("fields"), dict):
            _patch_field_violations(patch["fields"], writer, i, out)
    elif name == "add_event":
        _check_add_event(op, i, file_doc, author, out)
    elif name == "add_outcome":
        _check_add_outcome(op, i, file_doc, author, out)
    elif name == "add_edge" and isinstance(op["type"], str) \
            and op["type"].lower() == "contradicts":
        # the write layer stages a bare one (no Flag, no disputed): only the dispute op
        out.append(_v("bad_edge_type",
                      "add_edge: contradicts comes only from mark_contradiction", i))
    elif author and name == "link_document" and op["doc_id"] != file_doc:
        out.append(_v("foreign_document",
                      "link_document: an author links only the file's doc_id", i))
    elif author and name == "raise_flag" and _foreign(op.get("documents"), file_doc):
        out.append(_v("foreign_document",
                      "raise_flag: an author names only the file's doc_id", i))
    elif name == "propose_type":
        for k in kbapi.PROPOSAL_TEXT_ARGS:
            if not _is_str(op[k]):
                out.append(_v("bad_proposal", f"propose_type: {k} is a non-empty string", i))
        docs = op["documents"]
        if not (isinstance(docs, list) and docs
                and all(isinstance(d, str) and HEX64.match(d) for d in docs)):
            out.append(_v("bad_proposal", "propose_type: documents is a non-empty list of "
                                          "doc_ids (the sources)", i))
        elif author and _foreign(docs, file_doc):
            out.append(_v("foreign_document",
                          "propose_type: an author names only the file's doc_id", i))
    elif name == "resolve_flag" and writer == "resolve" and not _is_str(op.get("note")):
        out.append(_v("missing_note", "resolve_flag: kb-resolve records the decision's "
                                      "reason as a non-empty note", i))


# add_event (atlas v2, ops-spec §4.29). `activity` is the default kind; `stage_change` is the
# stage-change form (kbapi.STAGE_CHANGE_KIND). The transitions write their own Events
# (`status`, `stage`, `stale`, `ignore`), so an author's add_event is one of these two.
EVENT_KIND_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
AUTHOR_EVENT_KINDS = ("activity", kbapi.STAGE_CHANGE_KIND)


def _one_line(x):
    return isinstance(x, str) and x.strip() != "" and "\n" not in x


def _check_add_event(op, i, file_doc, author, out):
    """The shape of one ``add_event`` (everything the write layer checks without the
    graph, plus an author's document and kind). The library gate (which libraries allow
    Events, the stage values) is ``_check_events`` in the v2 checks."""
    d = op["date"]
    if not (isinstance(d, str) and ISO_DATE.match(d)):
        out.append(_v("bad_event", "add_event: date is YYYY-MM-DD, the date the source gives", i))
    elif d > kblib.today():
        out.append(_v("bad_event", f"add_event: date {d} is in the future", i))
    for k in ("text", "done_by"):
        if not _one_line(op[k]):
            out.append(_v("bad_event", f"add_event: {k} is a non-empty one-line string", i))
    ev = op["evidence"]
    evs = [ev] if isinstance(ev, str) else ev
    if not (isinstance(evs, list) and evs and all(isinstance(x, str) and HEX64.match(x)
                                                   for x in evs)):
        out.append(_v("bad_event", "add_event: evidence is a doc_id (64-hex) or a list of them "
                                   "(the source document), never text", i))
    elif author and _foreign(evs, file_doc):
        out.append(_v("foreign_document", "add_event: an author's evidence is the file's doc_id", i))
    if "event_reason" in op and not _one_line(op["event_reason"]):
        out.append(_v("bad_event", "add_event: event_reason, when given, is a one-line string "
                                   "(only when the source says why)", i))
    kind = op.get("kind", "activity")
    if not (isinstance(kind, str) and EVENT_KIND_RE.match(kind)):
        out.append(_v("bad_event", "add_event: kind is a short lowercase word", i))
        return
    if author and kind not in AUTHOR_EVENT_KINDS:
        out.append(_v("bad_event", f"add_event: an author writes kind {AUTHOR_EVENT_KINDS[0]!r} "
                                   f"or {AUTHOR_EVENT_KINDS[1]!r}; a status, stage, stale or "
                                   f"ignore Event is written by its transition op", i))
    is_stage = kind == kbapi.STAGE_CHANGE_KIND
    for k in ("stage", "from_stage"):
        if k in op and not is_stage:
            out.append(_v("bad_event", f"add_event: {k} belongs only to kind "
                                       f"{kbapi.STAGE_CHANGE_KIND!r}", i))
        elif k in op and not _one_line(op[k]):
            out.append(_v("bad_event", f"add_event: {k} is a stage value", i))
    if is_stage and "stage" not in op:
        out.append(_v("bad_event", f"add_event: kind {kbapi.STAGE_CHANGE_KIND!r} names the "
                                   f"stage the atom moved to (stage)", i))
    elif is_stage and op.get("stage") is not None and op.get("stage") == op.get("from_stage"):
        out.append(_v("bad_event", "add_event: from_stage and stage are the same: no change", i))


def revises_atom(op):
    """True when an op revises the atom its ``uid`` names (rev +1): the ``UID_TOUCH_OPS``
    ops, and an ``add_event`` of the stage-change form (atlas v2: the Event sets the atom's
    stage, one atom Revision, unless a later-dated stage change of the atom exists). Plain
    activity Events and ``add_outcome`` change no rev."""
    if not isinstance(op, dict):
        return False
    return op.get("op") in UID_TOUCH_OPS or (
        op.get("op") == "add_event" and op.get("kind") == kbapi.STAGE_CHANGE_KIND)


def _check_stage_events(ops, writer, out):
    """An author's stage-change Event revises the atom and sets its ``stage`` itself: it is
    the last revising op on that atom in the file (a later op's ``expected_rev`` would be
    one behind), one per atom, and the author does not also patch ``fields.stage`` (an older
    change that arrives later is history only: a patched stage would put the old value back)."""
    if writer != "author":
        return
    first = {}
    for i, op in enumerate(ops):
        if not (isinstance(op, dict) and op.get("op") == "add_event"
                and op.get("kind") == kbapi.STAGE_CHANGE_KIND and isinstance(op.get("uid"), str)):
            continue
        uid = op["uid"]
        if uid in first:
            out.append(_v("bad_event_order",
                          f"add_event: one stage change per atom in a file; op {first[uid]} "
                          f"already moves {uid!r}: the later of two is the one to write", i))
            continue
        first[uid] = i
        later = [k for k in range(i + 1, len(ops)) if isinstance(ops[k], dict)
                 and ops[k].get("uid") == uid and revises_atom(ops[k])]
        if later:
            out.append(_v("bad_event_order",
                          f"add_event: the stage change revises {uid!r} (rev +1, and sets its "
                          f"stage), so it is the last revising op on that atom (op {later[0]} "
                          f"follows it with a now stale expected_rev)", i))
    for i, op in enumerate(ops):
        if isinstance(op, dict) and op.get("op") == "update_atom" and op.get("uid") in first:
            f = (op.get("patch") or {}).get("fields") if isinstance(op.get("patch"), dict) else None
            if isinstance(f, dict) and "stage" in f:
                out.append(_v("stage_double_write",
                              "update_atom: fields.stage on an atom this file moves with a "
                              "stage-change Event; the Event sets the stage (an older change "
                              "that arrives later is history only), so do not patch it", i))


def _check_add_outcome(op, i, file_doc, author, out):
    """The shape of one ``add_outcome`` (the contract's record keys, per library, are the
    v2 checks'): every key a non-empty string; an author's ``document`` is the file's."""
    for k in ("metric", "value", "standing", "quote"):
        if not _is_str(op[k]):
            out.append(_v("bad_outcome_record", f"add_outcome: {k} is a non-empty string", i))
    d = op["document"]
    if not (isinstance(d, str) and HEX64.match(d)):
        out.append(_v("bad_outcome_record", "add_outcome: document is a doc_id (64-hex)", i))
    elif author and file_doc and d != file_doc:
        out.append(_v("foreign_document", "add_outcome: an author's record names the file's "
                                          "doc_id", i))


def append_targets(ops):
    """uids an ``append_lines`` op of this file names."""
    return {op["uid"] for op in ops if isinstance(op, dict) and op.get("op") in LOCAL_OPS
            and isinstance(op.get("uid"), str)}


def _check_local_op(op, i, writer, out):
    name = op["op"]
    if writer is not None and writer not in LOCAL_WRITERS[name]:
        out.append(_v("op_not_allowed", f"{name} may not be written by {writer!r} "
                                        f"(emitted by: {', '.join(LOCAL_WRITERS[name])})", i))
    allowed = set(LOCAL_OPS[name]) | set(LOCAL_OPTIONAL.get(name, ())) | {"op", "reason"}
    for k in sorted(set(op) - allowed):
        out.append(_v("unknown_arg", f"{name}: unknown argument {k!r}", i))
    missing = [a for a in LOCAL_OPS[name] if a not in op]
    for a in missing:
        out.append(_v("missing_arg", f"{name} needs {a!r}", i))
    if missing:
        return
    if not _is_str(op["uid"]):
        out.append(_v("bad_arg", "append_lines: uid is an atom uid or a ref", i))
    secs = op["sections"]
    if not (isinstance(secs, dict) and secs):
        out.append(_v("bad_arg", "append_lines: sections maps a heading to a list of lines", i))
    else:
        for h, lines in secs.items():
            if not (isinstance(h, str) and h.startswith("## ")):
                out.append(_v("bad_arg", f"append_lines: heading {h!r} is '## <Heading>'", i))
            elif h.strip() == STATE_HEADING:
                out.append(_v("state_write", "append_lines: ## State is never appended to "
                                             "(a State supersession proposal, ops-spec §4.2a)", i))
            if not (isinstance(lines, list) and lines
                    and all(_is_str(x) and "\n" not in x for x in lines)):
                out.append(_v("bad_arg", f"append_lines: {h!r} needs a list of one-line, "
                                         f"non-empty strings", i))
    if not (isinstance(op["event_date"], str) and ISO_DATE.match(op["event_date"])):
        out.append(_v("bad_arg", "append_lines: event_date is the date the source gives "
                                 "(YYYY-MM-DD)", i))
    if "sources" in op and not (isinstance(op["sources"], list)
                                and all(_is_str(x) for x in op["sources"])):
        out.append(_v("bad_field_type", "append_lines: sources must be a list of strings", i))


def _check_appends(ops, file_doc, writer, created, out):
    """An appended-to atom (ops-spec §4.28): an existing atom or another item's ref,
    one append_lines per atom, nothing on it but the item's link_document."""
    seen = {}
    for i, op in enumerate(ops):
        if not (isinstance(op, dict) and op.get("op") in LOCAL_OPS):
            continue
        uid = op.get("uid")
        if uid in created:
            out.append(_v("append_own_create", f"append_lines: {uid!r} is created in this file; "
                                               f"write its sections in the create_atom", i))
        if uid in seen:
            out.append(_v("append_twice", f"append_lines: one per atom; op {seen[uid]} already "
                                          f"appends to {uid!r}", i))
        seen.setdefault(uid, i)
    for i, op in enumerate(ops):
        if not isinstance(op, dict) or op.get("uid") not in seen \
                or op.get("op") in LOCAL_OPS:
            continue
        if op.get("op") not in ATTACH_COMPANIONS:
            out.append(_v("append_mixed",
                          f"{op.get('op')}: an atom this file appends to takes only "
                          f"append_lines and link_document; for any other change write "
                          f"update_atom (with get_section text) instead of append_lines", i))
    if writer == "author" and file_doc is not None:
        for uid, i in seen.items():
            if not any(isinstance(o, dict) and o.get("op") == "link_document"
                       and o.get("uid") == uid and o.get("doc_id") == file_doc for o in ops):
                out.append(_v("append_needs_link",
                              f"append_lines: the item cites itself on {uid!r} with a "
                              f"link_document for the file's doc_id", i))


def _touches_state(op):
    """True when an update_atom's patch names the ``## State`` section."""
    patch = op.get("patch")
    secs = patch.get("sections") if isinstance(patch, dict) else None
    return isinstance(secs, dict) and any(
        isinstance(k, str) and k.strip() in (STATE_HEADING, STATE_HEADING[3:]) for k in secs)


def is_state_proposal(op):
    return (isinstance(op, dict) and op.get("op") == "update_atom"
            and isinstance(op.get("reason"), str)
            and op["reason"].lstrip().startswith(STATE_MARK))


def parse_state_proposal(op):
    """``(proposal, problems)`` for a marked update_atom (ops-spec §4.2a).

    ``proposal``: ``{uid, expected_rev, doc_id, superseded_line, new_line, what}`` (None
    when the marker does not parse); ``problems``: messages for what is wrong with
    the op's shape, independent of the rest of the file."""
    problems = []
    m = STATE_MARK_RE.match(op["reason"].strip())
    if not m:
        return None, ['reason must read state-supersede: doc=<64-hex doc_id> '
                      'line="<the superseded State line, verbatim from its date>" '
                      '— <what the newer document shows>']
    quoted = m.group("line").strip()
    patch = op.get("patch") if isinstance(op.get("patch"), dict) else {}
    secs = patch.get("sections") if isinstance(patch.get("sections"), dict) else {}
    if set(patch) != {"sections"} or list(secs) != [STATE_HEADING] or op.get("documents"):
        problems.append("a State supersession patches the ## State section alone "
                        "(patch.sections with only '## State', no fields, no documents), "
                        "in its own update_atom, so the operator can drop it by itself")
    text = secs.get(STATE_HEADING)
    new_line = None
    qd = QUOTE_DATE.match(quoted)
    if not qd:
        problems.append("line= quotes the superseded State line from its date "
                        "(YYYY-MM-DD …)")
    if not isinstance(text, str) or not text.strip():
        problems.append("the new ## State text is the current text plus one new dated "
                        "line; it is never null or empty")
    else:
        lines = [ln for ln in text.strip().splitlines() if ln.strip()]
        new_line = lines[-1].strip()
        if quoted not in text:
            problems.append("the superseded line stays in the new ## State text verbatim "
                            "(the section is append-only): line= must quote it as it "
                            "stands")
        dm = DATED_LINE.match(new_line)
        if not dm or quoted in new_line:
            problems.append("the new ## State text ends with one new dated line "
                            "('- YYYY-MM-DD …') saying what the newer document shows")
        elif qd and dm.group("date") < qd.group("date"):
            problems.append(f"the new line's date {dm.group('date')} is before the "
                            f"superseded line's {qd.group('date')}")
    return ({"uid": op.get("uid"), "expected_rev": op.get("expected_rev"),
             "doc_id": m.group("doc"), "superseded_line": quoted, "new_line": new_line,
             "what": m.group("what").strip()}, problems)


def _check_state(ops, file_doc, writer, out):
    """The ``## State`` rules of one file (pilot D13, ops-spec §4.2a). Returns the
    proposals found, each with its op ``index``."""
    proposals, seen = [], {}
    for i, op in enumerate(ops):
        if not (isinstance(op, dict) and op.get("op") == "update_atom"
                and isinstance(op.get("patch"), dict)):
            continue
        if not is_state_proposal(op):
            if writer == "author" and _touches_state(op):
                out.append(_v("state_write",
                              "update_atom: an author never writes the ## State section of an "
                              "existing atom (contract: Events instead of the State section). A "
                              "newer document that positively contradicts or completes a State "
                              "line is a State supersession proposal (ops-spec §4.2a); anything "
                              "else goes in another section or is a transition op", i))
            continue
        prop, problems = parse_state_proposal(op)
        for msg in problems:
            out.append(_v("bad_state_supersede", f"update_atom: {msg}", i))
        if prop is None:
            continue
        uid = op.get("uid")
        if file_doc is not None and prop["doc_id"] != file_doc:
            out.append(_v("bad_state_supersede",
                          "update_atom: the marker's doc= is the file's doc_id (the newer "
                          "document)", i))
        if uid in seen:
            out.append(_v("bad_state_supersede",
                          f"update_atom: one State supersession per atom; op {seen[uid]} "
                          f"already proposes one for {uid!r}", i))
        seen.setdefault(uid, i)
        later = [k for k in range(i + 1, len(ops)) if isinstance(ops[k], dict)
                 and uid in (ops[k].get("uid"), ops[k].get("from"))]
        if later:
            out.append(_v("bad_state_supersede",
                          f"update_atom: the State supersession is the last op on its atom "
                          f"(op {later[0]} follows it), so dropping it at Checkpoint 2 leaves "
                          f"every other op's expected_rev valid", i))
        if writer == "author" and not any(
                isinstance(o, dict) and o.get("op") == "link_document" and o.get("uid") == uid
                and o.get("doc_id") == file_doc for o in ops[:i]):
            out.append(_v("bad_state_supersede",
                          "update_atom: the atom cites the newer document first (its "
                          "link_document for the file's doc_id comes before the proposal)", i))
        proposals.append(dict(prop, index=i))
    return proposals


def state_proposals(data):
    """The State supersession proposals of one ops file (``data`` a parsed file, or a
    bare op list): ``[{index, uid, expected_rev, doc_id, superseded_line, new_line,
    what}]``, the marker parsed; ops whose marker does not parse are left out."""
    ops = data.get("ops") if isinstance(data, dict) else data
    out = []
    for i, op in enumerate(ops if isinstance(ops, list) else []):
        if is_state_proposal(op):
            prop, _ = parse_state_proposal(op)
            if prop is not None:
                out.append(dict(prop, index=i))
    return out


EDGE_OPS = ("add_edge", "update_edge", "remove_edge")


def _check_retire_order(ops, out):
    """D6 (5a-2 R30, reconciliation gate order): re-point the incoming edges (``add_edge``
    to the keeper), ``remove_edge`` the old ones by id, and retire LAST. An edge op after a
    ``retire_atom`` in the file (``retire_order``), any op but ``restore_atom`` naming the
    atom after its retire (``after_retire``), and an ``add_edge`` to or from an atom the file
    retires (``edge_to_retired``) are violations."""
    retired, first = {}, None
    for i, op in enumerate(ops):
        if isinstance(op, dict) and op.get("op") == "retire_atom" and isinstance(op.get("uid"), str):
            retired.setdefault(op["uid"], i)
            first = i if first is None else first
    if first is None:
        return
    for i, op in enumerate(ops):
        if not isinstance(op, dict):
            continue
        name = op.get("op")
        if name == "add_edge":
            for end in ("from", "to"):
                if op.get(end) in retired:
                    out.append(_v("edge_to_retired",
                                  f"add_edge.{end} is {op[end]!r}, which this file retires: "
                                  f"point the edge at the keeper", i))
        if name in EDGE_OPS and i > first:
            out.append(_v("retire_order",
                          f"{name} after retire_atom (op {first}): re-point edges (add_edge), "
                          f"remove_edge the old ones by id, then retire last", i))
        if name in ("retire_atom", "restore_atom"):
            continue
        for k in ("uid", "from", "to"):
            u = op.get(k)
            if isinstance(u, str) and u in retired and i > retired[u] \
                    and not (name == "add_edge"):
                out.append(_v("after_retire", f"{name} names {u!r} after its retire_atom "
                                              f"(op {retired[u]}): a retired atom takes no "
                                              f"write but restore_atom", i))


# Operator-ignore from the board (kb-pipeline 2.3.0; the my contract, sources.md "Board
# Edits", edit `ignore=true`). An ingest author sets the tag only when its raw note is a
# Board Edits note written by the Open Items Board sync and that note has an
# `ignore=true` line for the same uid; `date` is the line's `edited` date (its first ten
# characters, as written) and `evidence` the note's doc_id. Every other source is refused.
# Lifting is unchanged: a Board Edits note never lifts (the write layer refuses it).
# The folder and the capture source are kb_tuning's ``board`` block (config-overridable);
# the folder sits under the file's own library, and the write layer refuses the op in a
# library whose contract has no operator-ignore rule.
BOARD_IGNORE_EDIT = "ignore=true"
_FM_CAPTURE = re.compile(r"^capture_source:\s*(.*?)\s*$", re.M)
_PIPE_SPLIT = re.compile(r"(?<!\\)\|")


def _md_cells(line):
    """The cells of one markdown table line (escaped pipes kept, backticks stripped)."""
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    return [c.strip().strip("`").strip() for c in _PIPE_SPLIT.split(s)]


def board_ignore_lines(body):
    """``{uid: {date, ...}}`` for every ``ignore=true`` line of a Board Edits note's
    edits table whose role is ``primary`` (a ``row`` line edits nothing; a table with no
    role column counts every line). The header names the columns: ``atom`` (or ``atom
    path``), ``role``, ``edit``, ``edited``."""
    found = {}
    cols = None
    for line in body.splitlines():
        if not line.lstrip().startswith("|"):
            cols = None
            continue
        cells = _md_cells(line)
        low = [c.lower() for c in cells]
        if cols is None:
            atom = next((j for j, c in enumerate(low) if c.startswith("atom")), None)
            if atom is not None and "edit" in low and "edited" in low:
                cols = {"atom": atom, "edit": low.index("edit"), "edited": low.index("edited"),
                        "role": low.index("role") if "role" in low else None}
            continue
        if all(set(c) <= set("-: ") for c in cells):
            continue                                    # the separator row
        def cell(k):
            j = cols[k]
            return cells[j] if j is not None and j < len(cells) else ""
        if cell("edit").lower() != BOARD_IGNORE_EDIT:
            continue
        if cols["role"] is not None and cell("role").lower() != "primary":
            continue
        uid, edited = cell("atom"), cell("edited")[:10]
        if uid and ISO_DATE.match(edited):
            found.setdefault(uid, set()).add(edited)
    return found


def read_board_note(data, kb=None):
    """``(lines, None)`` when the file's raw note is a Board Edits note of the board sync,
    ``lines`` as :func:`board_ignore_lines` gives them; else ``(None, why)``. The
    frontmatter is read from the raw note on disk; the table from it too, or from the
    registered body snapshot when the note on disk no longer hashes to ``doc_id``."""
    rp, doc = data.get("raw_path"), data.get("doc_id")
    prefix, want = board_settings(data.get("library"))
    if not (isinstance(rp, str) and rp.startswith(prefix)):
        return None, f"its raw note {rp!r} is not under {prefix}"
    try:
        import kb_paths
        kbd = Path(kb).expanduser() if kb else kblib.kb_dir()
        text = kblib.read_text(kb_paths.disk_path(rp, kbd))
    except Exception as e:      # no raw root, no file: the line cannot be verified
        return None, f"the Board Edits note could not be read ({e})"
    fm, body = kblib.split_frontmatter(text)
    m = _FM_CAPTURE.search(fm or "")
    src = m.group(1).strip("'\"") if m else None
    if src != want:
        return None, f"the note's capture_source is {src!r}, not {want!r}"
    if isinstance(doc, str) and HEX64.match(doc) and kblib.body_sha256(text) != doc:
        snap = kbd / kblib.STATE_DIRNAME / "bodies" / f"{doc}.md"
        try:
            body = kblib.read_text(snap)
        except OSError:
            return None, ("the note on disk no longer matches doc_id and its registered "
                          "body snapshot is missing")
    return board_ignore_lines(body), None


def board_settings(library):
    """``(raw path prefix, capture_source)`` of the Board Edits notes of ``library``."""
    import kb_tuning
    b = kb_tuning.merged().get("board") or {}
    folder = str(b.get("folder") or "Board Edits").strip("/")
    return (f"{kblib.RAW_PREFIX}{library}/{folder}/",
            str(b.get("capture_source") or "open-items-board"))


def _check_board_ignore(op, i, file_doc, board, out):
    """An author's ``set_operator_ignore`` with ``ignored: true``: allowed only as the
    Board Edits rule above says (codes ``operator_only``, ``board_ignore``)."""
    lines, why = board
    if lines is None:
        out.append(_v("operator_only",
                      "set_operator_ignore: an author sets operator-ignore only from a Board "
                      "Edits note's ignore=true line for that uid (raw path under "
                      "kb/_raw/<library>/<board folder>/, capture_source as configured); "
                      f"{why}. Mail, chat, meetings and every other source never set it", i))
        return
    uid = op.get("uid")
    if uid not in lines:
        out.append(_v("board_ignore",
                      f"set_operator_ignore: the Board Edits note has no primary "
                      f"{BOARD_IGNORE_EDIT} line for {uid!r}", i))
        return
    if op.get("date") not in lines[uid]:
        out.append(_v("board_ignore",
                      f"set_operator_ignore: date must be the line's edited date "
                      f"({', '.join(sorted(lines[uid]))}), got {op.get('date')!r}", i))
    ev = op.get("evidence")
    evs = [ev] if isinstance(ev, str) else ev
    if evs != [file_doc]:
        out.append(_v("board_ignore",
                      "set_operator_ignore: evidence is the Board Edits note's doc_id "
                      "(the file's doc_id) and nothing else", i))


def local_checks(data, library=None, writer=None, kb=None):
    """The plugin-side checks of one ops file.

    ``library``: the expected library (``--library``); None uses the file's own.
    ``writer``: one of WRITERS, or None for the writer-neutral subset (op
    permissions and per-writer rules skipped) that ``kb_batch.py assemble`` runs.
    ``kb``: the kb directory, for the one author rule that reads the raw note (an
    operator-ignore tag from a Board Edits note); None uses ``kblib.kb_dir()``.
    Returns ``(violations, created_refs)``; ``created_refs`` maps ref → op index.
    """
    out = []
    board = []          # the Board Edits note, read once and only when an op needs it
    data = with_envelope_defaults(data, writer)
    _check_top(data, library, writer, out)
    file_lib = data.get("library") if data.get("library") in kblib.libraries() else library
    file_doc = data.get("doc_id")
    ops = data.get("ops")
    created = {}
    if "ops" in data and not isinstance(ops, list):
        out.append(_v("bad_ops", "ops must be a list"))
        return out, created
    ops = ops or []
    usage_fields = {"uid": UID_READ_OPS, "from": ("add_edge",),
                    "to": ("add_edge",), "other_uid_or_doc": ("mark_contradiction",)}
    later_creates = {}
    later_flags = {}        # flag op ref -> op index (a flag ref, §5)
    for i, op in enumerate(ops):
        if isinstance(op, dict) and op.get("op") == "create_atom" and isinstance(op.get("ref"), str):
            later_creates.setdefault(op["ref"], i)
        if isinstance(op, dict) and op.get("op") in kbapi.FLAG_OPS \
                and isinstance(op.get("ref"), str):
            later_flags.setdefault(op["ref"], i)
    flag_refs = {}
    append_uids = append_targets(ops)
    for i, op in enumerate(ops):
        if not isinstance(op, dict):
            out.append(_v("bad_op", "op is not an object", i))
            continue
        name = op.get("op")
        if name in LOCAL_OPS:
            _check_local_op(op, i, writer, out)
            val = op.get("uid")
            if isinstance(val, str) and later_creates.get(val, -1) > i:
                out.append(_v("ref_before_create",
                              f"{name}.uid uses ref {val!r} before the op that creates it "
                              f"(op {later_creates[val]})", i))
            continue
        if name not in kbapi.OP_REQUIRED:
            out.append(_v("unknown_op", f"unknown op {name!r}", i))
            continue
        if name in EDGE_TOUCH_OPS and "edge_id" in op and "id" not in op:
            op = dict(op)                       # the write layer's own name for the edge id
            op["id"] = op.pop("edge_id")
        if name in EDGE_TOUCH_OPS and "id" not in op and ({"from", "to"} & set(op)):
            out.append(_v("edge_by_id", f"{name} names the edge by its id (get_atom(uid).edges"
                                        f"[].id or neighbours), never by from/type/to", i))
            continue
        if writer is not None and writer not in OP_WRITERS[name]:
            who = ", ".join(OP_WRITERS[name]) or "kb_register.py only"
            out.append(_v("op_not_allowed", f"{name} may not be written by {writer!r} "
                                            f"(emitted by: {who})", i))
        allowed = set(kbapi.OP_REQUIRED[name]) | set(OP_OPTIONAL.get(name, ())) | {"op", "reason"}
        for k in sorted(set(op) - allowed):
            out.append(_v("unknown_arg", f"{name}: unknown argument {k!r}", i))
        missing = [a for a in kbapi.OP_REQUIRED[name] if a not in op
                   and not (a == "expected_rev" and name in ATTACH_COMPANIONS
                            and op.get("uid") in append_uids)]
        for a in missing:
            code = "missing_expected_rev" if a == "expected_rev" else "missing_arg"
            out.append(_v(code, f"{name} needs {a!r}", i))
        if missing:
            continue
        _check_op(op, i, file_lib, file_doc, writer, out, append_uids)
        if writer == "author" and name == "set_operator_ignore" and op["ignored"] is True:
            if not board:
                board.append(read_board_note(data, kb))
            _check_board_ignore(op, i, file_doc, board[0], out)
        # refs: never used before their create, created once
        for field, names in usage_fields.items():
            val = op.get(field)
            if name in names and isinstance(val, str) and later_creates.get(val, -1) > i:
                out.append(_v("ref_before_create",
                              f"{name}.{field} uses ref {val!r} before the op that creates it "
                              f"(op {later_creates[val]})", i))
        if name in ("raise_flag", "propose_type") and isinstance(op.get("atoms"), list):
            for val in op["atoms"]:
                if isinstance(val, str) and later_creates.get(val, -1) > i:
                    out.append(_v("ref_before_create",
                                  f"{name}.atoms uses ref {val!r} before the op that "
                                  f"creates it (op {later_creates[val]})", i))
        # flag refs: a FLAG_OPS op's ref names the Flag it opens; a
        # later resolve_flag in this file may resolve it by that ref (api.md §3.4 $ref)
        if name in kbapi.FLAG_OPS and "ref" in op:
            if not _is_str(op["ref"]):
                out.append(_v("bad_ref", f"{name}: ref must be a non-empty string", i))
            elif op["ref"] in flag_refs:
                out.append(_v("ref_created_twice", f"flag ref {op['ref']!r} is already opened "
                                                   f"by op {flag_refs[op['ref']]}", i))
            else:
                flag_refs[op["ref"]] = i
        if name == "resolve_flag" and isinstance(op.get("flag_id"), str) \
                and later_flags.get(op["flag_id"], -1) > i:
            out.append(_v("ref_before_create",
                          f"resolve_flag.flag_id uses flag ref {op['flag_id']!r} before the "
                          f"op that opens it (op {later_flags[op['flag_id']]})", i))
        if name == "create_atom" and isinstance(op.get("ref"), str):
            if op["ref"] in created:
                out.append(_v("ref_created_twice",
                              f"ref {op['ref']!r} is already created by op {created[op['ref']]}",
                              i))
            else:
                created[op["ref"]] = i
    _check_status(data, ops, writer, out)
    _check_proposal_repeats(ops, out)
    _check_retire_order(ops, out)
    _check_state(ops, file_doc, writer, out)
    _check_stage_events(ops, writer, out)
    _check_appends(ops, file_doc, writer, created, out)
    return out, created


# ---------------------------------------------- ontology v2 contract checks

EVIDENCE_MIN_QUOTE = 8          # characters inside the quotes
VERB_RE = re.compile(r"^[a-z][a-z0-9_]{2,}$")
UID_CATEGORY = re.compile(r"^kb:(?P<cat>[a-z0-9][a-z0-9-]*)/")
COMMERCIAL_RE = re.compile(r"\b(price|pricing|rate card|day rate|hourly rate|blended rate|"
                           r"billing rate|fees?|invoice|payment|billing|contract value|"
                           r"deal value|cost of (the )?engagement|budget)\b", re.I)
SMART_QUOTES = {"\u201c": '"', "\u201d": '"', "\u201e": '"', "\u2033": '"',
                "\u2018": "'", "\u2019": "'", "\u00a0": " "}


def _w(code, message, index=None):
    return _v(code, message, index, source="v2")


def norm_text(s):
    """Whitespace-, case- and markdown-insensitive form for quote look-ups."""
    s = unicodedata.normalize("NFKC", str(s))
    for a, b in SMART_QUOTES.items():
        s = s.replace(a, b)
    s = re.sub(r"[*_`#>|\\]+", " ", s)
    return re.sub(r"\s+", " ", s).strip().casefold()


def evidence_quote(ev):
    """The quoted text of an evidence string (between its first and last double quote,
    after an optional ``§<section>:`` prefix), or None when it holds no quote."""
    if not isinstance(ev, str):
        return None
    t = ev
    for a, b in SMART_QUOTES.items():
        t = t.replace(a, b)
    i, j = t.find('"'), t.rfind('"')
    if i < 0 or j <= i:
        return None
    q = t[i + 1:j].strip()
    return q if len(q) >= EVIDENCE_MIN_QUOTE else None


SECTION_REF = re.compile(r"^\s*§\s*[^\s\"].{1,}$")


def evidence_form(ev):
    """``"quote"`` (a quote of at least EVIDENCE_MIN_QUOTE characters, optionally after
    ``§<section>:``), ``"section"`` (``§<section>`` alone: the document-and-section form
    of atom rule 9, for a structural edge such as an attendee list), else None."""
    if not isinstance(ev, str) or not ev.strip():
        return None
    if evidence_quote(ev) is not None:
        return "quote"
    t = ev
    for a, b in SMART_QUOTES.items():
        t = t.replace(a, b)
    if '"' not in t and SECTION_REF.match(t):
        return "section"
    return None


def quote_in(quote, source_norm):
    """True when every fragment of ``quote`` (split on ellipses) is in the source."""
    if source_norm is None:
        return None
    frags = [f for f in re.split(r"\.\.\.|\u2026|\[\.\.\.\]", quote) if f.strip()]
    return all(norm_text(f) in source_norm for f in frags) if frags else False


class Context:
    """What the file's ops say about atoms, plus what the work dir knows about atoms
    outside it: ``atoms[uid] = {category, subtype, libraries, eid, fields}`` (subtype
    None = unknown, "" = none) and the known edges ``(from, type, to)``."""

    def __init__(self, library, vocab):
        self.library, self.vocab = library, vocab
        self.atoms, self.edges, self.created = {}, set(), set()
        self.loaded = []
        self.index = {}             # uid -> libraries, from packs/atom-libraries.json (pack time)
        self.siblings = 0           # creates of the batch's other ops files

    def _put(self, uid, **kw):
        if not isinstance(uid, str) or not uid:
            return
        row = self.atoms.setdefault(uid, {"category": None, "subtype": None,
                                          "libraries": None, "eid": None, "fields": None})
        for k, v in kw.items():
            if v not in (None, [], "") and row.get(k) in (None, []):
                row[k] = v
            elif k == "subtype" and v == "" and row.get(k) is None:
                row[k] = ""

    @staticmethod
    def _libs(x):
        if isinstance(x, dict):
            if x.get("library"):
                return [x["library"]]
            return list(x.get("libraries") or []) or None
        return None

    def load_pack(self, path):
        d = kblib.read_json(path, None)
        if not isinstance(d, dict):
            return
        self.loaded.append(str(path))
        for c in d.get("candidates") or []:
            if isinstance(c, dict):
                self._put(c.get("uid"), category=c.get("category"), libraries=self._libs(c),
                          eid=c.get("eid"))
        for n in d.get("neighbours") or []:
            if not isinstance(n, dict):
                continue
            self._put(n.get("uid"), category=n.get("category"), libraries=self._libs(n))
            t = str(n.get("edge_type") or "").lower()
            if t and n.get("of") and n.get("uid"):
                e = (n["of"], t, n["uid"]) if n.get("direction") in ("out", "outgoing") \
                    else (n["uid"], t, n["of"])
                self.edges.add(e)

    def load_alias_table(self, path):
        d = kblib.read_json(path, None)
        if not isinstance(d, list):
            return
        self.loaded.append(str(path))
        for r in d:
            if not isinstance(r, dict):
                continue
            for f in r.get("facets") or []:
                if isinstance(f, dict):
                    self._put(f.get("uid"), category=f.get("category"),
                              libraries=self._libs(f), eid=r.get("eid"))

    def load_identities(self, path):
        d = kblib.read_json(path, None)
        rows = d.get("identities") if isinstance(d, dict) else d
        if not isinstance(rows, list):
            return
        self.loaded.append(str(path))
        for r in rows:
            if isinstance(r, dict) and r.get("resolution") == "existing" and r.get("uid"):
                self._put(r["uid"], libraries=[r["library"]] if r.get("library") else None,
                          eid=r.get("eid"))

    def load_owners(self, path):
        d = kblib.read_json(path, None)
        if not isinstance(d, dict):
            return
        self.loaded.append(str(path))
        for o in d.get("owners") or []:
            if isinstance(o, dict) and o.get("proposed_uid"):
                self._put(o["proposed_uid"], libraries=[o["library"]] if o.get("library")
                          else None, eid=o.get("eid"))

    def load_atom_index(self, path):
        """``packs/atom-libraries.json``: ``{"atoms": {uid: [library, …]}}``, written by
        ``kb_neighbourhoods.py`` at pack time (one read-only listing of the graph). It places
        a target atom the pack's candidates and neighbours do not hold, so a ``--no-remote``
        run can tell its library (down-only) without a graph."""
        try:
            d = kblib.read_json(path, None)
        except (OSError, ValueError):
            return              # a broken index is no index: the targets stay unknown
        rows = d.get("atoms") if isinstance(d, dict) else None
        if not isinstance(rows, dict):
            return
        self.loaded.append(str(path))
        for uid, libs in rows.items():
            if isinstance(uid, str) and isinstance(libs, list) and libs:
                self.index[uid] = [str(x) for x in libs]

    def load_siblings(self, staging, own):
        """The ``create_atom`` ops of the batch's other ops files (``<work>/staging/*.ops.json``):
        a ref another item creates is that item's library and category, whatever the graph says
        (it is not in the graph yet)."""
        for f in sorted(Path(staging).glob("*.ops.json")):
            if f.resolve() == Path(own).resolve():
                continue
            d = kblib.read_json(f, None)
            for op in (d.get("ops") if isinstance(d, dict) and isinstance(d.get("ops"), list)
                       else []):
                if isinstance(op, dict) and op.get("op") == "create_atom" \
                        and isinstance(op.get("ref"), str):
                    f_ = op.get("fields") if isinstance(op.get("fields"), dict) else {}
                    self._put(op["ref"], category=op.get("category"),
                              subtype=f_.get("subtype") or "",
                              libraries=[op["library"]] if op.get("library") else None)
                    self.siblings += 1

    def add_file(self, ops):
        for op in ops:
            if not isinstance(op, dict):
                continue
            if op.get("op") == "create_atom" and isinstance(op.get("ref"), str):
                f = op.get("fields") if isinstance(op.get("fields"), dict) else {}
                self.created.add(op["ref"])
                self._put(op["ref"], category=op.get("category"),
                          subtype=f.get("subtype") or "", libraries=[op.get("library")],
                          fields=f)
            elif op.get("op") == "update_atom" and isinstance(op.get("uid"), str):
                f = (op.get("patch") or {}).get("fields") if isinstance(op.get("patch"), dict) \
                    else None
                if isinstance(f, dict) and f.get("subtype"):
                    row = self.atoms.setdefault(op["uid"], {"category": None, "subtype": None,
                                                            "libraries": None, "eid": None,
                                                            "fields": None})
                    row["subtype"] = f["subtype"]
            elif op.get("op") == "attach_facet" and isinstance(op.get("uid"), str):
                self._put(op["uid"], eid=op.get("eid"))

    def info(self, uid):
        """``(category, subtype, libraries, eid)``; a ``kb:<category>/…`` uid names its
        category when nothing else does."""
        row = self.atoms.get(uid) or {}
        cat = row.get("category")
        if cat is None and isinstance(uid, str):
            m = UID_CATEGORY.match(uid)
            if m and (not self.vocab.categories or m.group("cat") in self.vocab.categories):
                cat = m.group("cat")
        return (cat, row.get("subtype"), row.get("libraries") or self.index.get(uid),
                row.get("eid"))


def discover_context(ops_path, library, vocab, pack=None, alias_table=None,
                     identities=None, owners=None, atom_index=None):
    """A Context with the work-dir files beside ``ops_path`` (or the given ones): the
    pack, the alias table, the identities, the owners, the pack-time atom→libraries index
    and the creates of the batch's other ops files."""
    ctx = Context(library, vocab)
    p = Path(ops_path).resolve()
    work = p.parent.parent if p.parent.name == "staging" else None
    item = p.name[: -len(".ops.json")] if p.name.endswith(".ops.json") else None

    def pick(given, *auto):
        if given:
            return Path(given)
        cand = Path(*auto) if work is not None and all(auto) else None
        return cand if cand is not None and cand.is_file() else None

    for loader, path in ((ctx.load_pack, pick(pack, work, "packs", f"{item}.json")),
                         (ctx.load_alias_table, pick(alias_table, work, "packs",
                                                     "alias-table.json")),
                         (ctx.load_identities, pick(identities, work, "identities.json")),
                         (ctx.load_owners, pick(owners, work, "owners.json")),
                         (ctx.load_atom_index, pick(atom_index, work, "packs",
                                                    "atom-libraries.json"))):
        if path is not None and path.is_file():
            loader(path)
    if work is not None and p.parent.is_dir():
        ctx.load_siblings(p.parent, p)
    return ctx


def read_source(data, kb=None):
    """The raw note's body as normalised text, or None when it cannot be read."""
    doc, rp = data.get("doc_id"), data.get("raw_path")
    cands = []
    try:
        kbd = Path(kb).expanduser() if kb else kblib.kb_dir()
        if isinstance(doc, str) and HEX64.match(doc):
            cands.append(kbd / kblib.STATE_DIRNAME / "bodies" / f"{doc}.md")
    except kblib.KblibError:
        kbd = None
    if isinstance(rp, str) and rp:
        try:
            import kb_paths
            cands.append(kb_paths.disk_path(rp, kbd))
        except Exception:      # raw root not set: no quote check
            pass
    for c in cands:
        try:
            if c.is_file():
                _, body = kblib.split_frontmatter(kblib.read_text(c))
                return norm_text(body)
        except OSError:
            continue
    return None


def read_source_dated(data, kb=None):
    """The raw note as normalised text WITH its frontmatter (a note's own ``date:`` is the
    date of a meeting or message), or None when it cannot be read. For an Event's date."""
    doc, rp = data.get("doc_id"), data.get("raw_path")
    cands = []
    try:
        kbd = Path(kb).expanduser() if kb else kblib.kb_dir()
        if isinstance(doc, str) and HEX64.match(doc):
            cands.append(kbd / kblib.STATE_DIRNAME / "bodies" / f"{doc}.md")
    except kblib.KblibError:
        kbd = None
    if isinstance(rp, str) and rp:
        try:
            import kb_paths
            cands.append(kb_paths.disk_path(rp, kbd))
        except Exception:
            pass
    for c in cands:
        try:
            if c.is_file():
                return norm_text(kblib.read_text(c))
        except OSError:
            continue
    return None


def _rank(libs, order):
    idx = [order.index(x) for x in (libs or []) if x in order]
    return min(idx) if idx else None


def _file_edges(ops):
    """``[(index, from, type, to, props, op_name)]`` for add_edge ops and create_atom
    inline edges."""
    out = []
    for i, op in enumerate(ops):
        if not isinstance(op, dict):
            continue
        if op.get("op") == "add_edge":
            out.append((i, op.get("from"), op.get("type"), op.get("to"),
                        op.get("props") if isinstance(op.get("props"), dict) else
                        ({} if op.get("props") is None else op.get("props")), "add_edge"))
        elif op.get("op") == "create_atom" and isinstance(op.get("edges"), list):
            for e in op["edges"]:
                if isinstance(e, dict):
                    out.append((i, op.get("ref"), e.get("type"), e.get("to"),
                                e.get("props") if isinstance(e.get("props"), dict) else {},
                                "create_atom.edges"))
    return out


def _check_edge_props(vocab, t, props, i, out):
    if not isinstance(props, dict):
        out.append(_w("bad_edge_prop", f"add_edge {t}: props must be an object", i))
        return
    spec = vocab.edge_properties.get(t) or {}
    base = ("since", "evidence", "inferred", "rule")
    for k, val in props.items():
        if k in base:
            continue
        if k not in spec:
            out.append(_w("bad_edge_prop",
                          f"add_edge {t}: property {k!r} is not taken by this type "
                          f"(allowed: {', '.join(list(base) + list(spec))})", i))
            continue
        want = spec[k]
        if isinstance(want, list):
            if val not in want:
                out.append(_w("bad_edge_prop", f"add_edge {t}: {k} must be one of {want}", i))
        elif val is not None and not isinstance(val, str):
            out.append(_w("bad_edge_prop", f"add_edge {t}: {k} is text as the source gives it",
                          i))
    if "inferred" in props and not isinstance(props["inferred"], bool):
        out.append(_w("bad_edge_prop", f"add_edge {t}: inferred is true or false", i))


def v2_checks(data, vocab, ctx, writer="author", source=None, restrictiveness=None,
              source_dated=None):
    """The ontology-v2 checks of one ops file: ``(violations, warnings, unchecked)``.
    ``vocab`` a ``kb_vocab.Vocab`` with ``v2`` true; ``ctx`` a ``Context``; ``source``
    the raw note's normalised text (None: quote checks skipped); ``source_dated`` the
    note's text with its frontmatter, where an Event's date is looked for (None: that
    check is skipped)."""
    viol, warn, unchecked = [], [], []
    unknown_down = []           # (op index, target) of an edge whose target library is unknown
    ops = data.get("ops") if isinstance(data.get("ops"), list) else []
    lib = data.get("library") or ctx.library
    file_doc = data.get("doc_id")
    author = writer == "author"
    order = list(restrictiveness or [])
    ctx.add_file(ops)
    _check_proposals(ops, vocab, lib, viol)
    edges = _file_edges(ops)
    seen = {}
    readings = vocab.snake_readings()
    for i, frm, t, to, props, how in edges:
        if not isinstance(t, str) or not isinstance(frm, str) or not isinstance(to, str):
            continue
        if how == "add_edge" and t.lower() == "contradicts":
            continue            # refused already (bad_edge_type)
        td = vocab.types.get(t)
        if td is None:
            viol.append(_w("unknown_edge_type",
                           f"{how}: {t!r} is not in the {lib} vocabulary "
                           f"({', '.join(vocab.types)}); if none fits, propose one with "
                           f"the last-resort type", i))
            continue
        _check_edge_props(vocab, t, props, i, viol)
        props = props if isinstance(props, dict) else {}
        rule = props.get("rule")
        prov = vocab.provisional_prefix
        if author and prov and isinstance(rule, str) and rule.startswith(prov):
            viol.append(_w("provisional_rule", f"{how} {t}: rule {prov!r}… is the "
                                               "arbiter's; authors never write it", i))
        if t in vocab.fallback:
            prefix = vocab.fallback[t]
            verb = rule[len(prefix):] if isinstance(rule, str) and rule.startswith(prefix) \
                else None
            if verb is None or not VERB_RE.match(verb):
                viol.append(_w("generic_edge_rule",
                               f"{how} {t}: the last-resort type needs props.rule "
                               f"'{prefix}<verb>' (snake_case, the verb the source states) and "
                               f"an evidence quote; use a declared type when one fits", i))
            elif verb in readings and readings[verb][0] != t:
                tt, side = readings[verb]
                viol.append(_w("generic_edge_declared",
                               f"{how} {t}: the proposed verb {verb!r} is the "
                               f"{'inverse reading' if side == 'inverse' else 'type or reading'}"
                               f" of {tt!r}: write {tt!r}"
                               + (" from the other end (flip from and to)"
                                  if side == "inverse" else ""), i))
        elif isinstance(rule, str) and any(rule.startswith(p) for p in vocab.fallback.values()):
            viol.append(_w("generic_edge_rule", f"{how} {t}: a proposed: rule belongs only on "
                                                f"the last-resort type", i))
        # evidence
        ev = props.get("evidence")
        if vocab.evidence_required and not vocab.evidence_exempt(t):
            if not (isinstance(ev, str) and ev.strip()):
                viol.append(_w("missing_evidence",
                               f"{how} {t}: props.evidence is required: a verbatim quote "
                               f"from this note in double quotes", i))
            elif evidence_form(ev) is None:
                (viol if author else warn).append(_w(
                    "missing_evidence_quote",
                    f"{how} {t}: evidence must quote the note (\"…\", at least "
                    f"{EVIDENCE_MIN_QUOTE} characters) or name its section (§<heading>, "
                    f"for a structural edge such as an attendee list); a raw path, doc id "
                    f"or file name is not evidence", i))
        q = evidence_quote(ev) if isinstance(ev, str) else None
        if q is not None and source is not None and quote_in(q, source) is False:
            warn.append(_w("evidence_not_in_source",
                           f"{how} {t}: the evidence quote is not in the raw note verbatim: "
                           f"{q[:80]!r}", i))
        # duplicates and two-way
        key = (frozenset((frm, to)), t) if td.symmetric else (frm, t, to)
        if key in seen:
            viol.append(_w("duplicate_edge", f"{how} {t}: the same edge as op {seen[key]}", i))
        seen.setdefault(key, i)
        if vocab.no_two_way and not td.symmetric and (to, t, frm) in seen:
            viol.append(_w("two_way_edge",
                           f"{how} {t}: op {seen[(to, t, frm)]} already has {t} the other "
                           f"way; a one-way type is written once and read from either end", i))
        if (frm, t, to) in ctx.edges or (td.symmetric and (to, t, frm) in ctx.edges):
            viol.append(_w("duplicate_edge", f"{how} {t}: the graph already has this edge "
                                             f"(pack neighbours)", i))
        elif vocab.no_two_way and not td.symmetric and (to, t, frm) in ctx.edges:
            viol.append(_w("two_way_edge", f"{how} {t}: the graph already has {t} from "
                                           f"{to!r} to {frm!r} (pack neighbours)", i))
        # pairs and libraries
        fcat, fsub, flibs, _ = ctx.info(frm)
        tcat, tsub, tlibs, _ = ctx.info(to)
        st = vocab.pair_status(t, (fcat, fsub), (tcat, tsub))
        if st == "no" and tlibs and lib not in tlibs and tcat and not vocab.can_align:
            unchecked.append({"index": i, "type": t, "from": frm, "to": to,
                              "why": "cross-library target and no kinds mapping to compare "
                                     "its category"})
        elif st == "no":
            viol.append(_w("edge_pair",
                           f"{how} {t}: {fcat or '?'}{':' + fsub if fsub else ''} → "
                           f"{tcat or '?'}{':' + tsub if tsub else ''} is not an allowed pair "
                           f"({kb_vocab.pairs_text(td.pairs)}). Check the direction (the "
                           f"inverse reading) and the subtype", i))
        elif st == "unknown":
            unchecked.append({"index": i, "type": t, "from": frm, "to": to,
                              "why": "category or subtype of an end unknown"})
        if flibs and lib and flibs != [lib]:
            viol.append(_w("edge_from_other_library",
                           f"{how} {t}: {frm!r} is in {flibs}; an edge starts at an atom of "
                           f"this file's library ({lib})", i))
        if vocab.down_only and order:
            fr_, tr_ = _rank(flibs or [lib], order), _rank(tlibs, order)
            if tr_ is None:
                if tlibs is None:
                    unknown_down.append((i, to))
            elif fr_ is not None and fr_ > tr_:
                viol.append(_w("up_edge",
                               f"{how} {t}: {to!r} is in {tlibs}, more private than {lib}; "
                               f"edges between libraries point down only (most private "
                               f"first: {' → '.join(order)})", i))
    if unknown_down:
        # one line for the file, never one per edge: a target the pack, the atom index and
        # the batch's creates do not place is the server's down-only gate to judge
        targets = list(dict.fromkeys(t for _, t in unknown_down))
        unchecked.append({"kind": "summary", "type": "down_only_unknown",
                          "count": len(unknown_down), "targets": targets[:5],
                          "why": f"target library unknown (down-only): {len(unknown_down)} "
                                 f"edge(s) to {len(targets)} atom(s) the pack, the atom-library "
                                 f"index and this batch's creates do not place; down-only is "
                                 f"checked by the server at validate"})
    # contradictions across libraries
    for i, op in enumerate(ops):
        if not (isinstance(op, dict) and op.get("op") == "mark_contradiction"):
            continue
        other = op.get("other_uid_or_doc")
        if not isinstance(other, str) or HEX64.match(other):
            continue
        _, _, flibs, feid = ctx.info(op.get("uid"))
        _, _, tlibs, teid = ctx.info(other)
        flibs = flibs or [lib]
        if tlibs and set(tlibs) != set(flibs):
            if vocab.contradicts_same_entity and feid and teid and feid != teid:
                viol.append(_w("contradicts_cross_entity",
                               f"mark_contradiction: {other!r} is another library's atom of "
                               f"another Entity ({teid} vs {feid}); across libraries only two "
                               f"atoms of one Entity may contradict", i))
            fr_, tr_ = _rank(flibs, order), _rank(tlibs, order)
            if vocab.down_only and fr_ is not None and tr_ is not None and fr_ > tr_:
                viol.append(_w("up_edge", "mark_contradiction: stored on the private side, "
                                          "layer → base", i))
    _check_v2_fields(ops, vocab, ctx, writer, file_doc, source, viol, warn)
    check_field_values(ops, getattr(vocab, "manifest", None), ctx, viol, warn)
    check_required_fields(ops, getattr(vocab, "manifest", None), viol)
    check_required_sections(ops, getattr(vocab, "manifest", None), viol)
    check_forbidden_fields(ops, getattr(vocab, "manifest", None), viol)
    check_isolated_refs(ops, getattr(vocab, "manifest", None), ctx, viol)
    check_brief_fields(ops, writer, viol)
    _check_events(ops, vocab, ctx, writer, source_dated, viol, warn)
    _check_counts(vocab, ctx, edges, warn)
    return viol, warn, unchecked


MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august",
          "september", "october", "november", "december")


def date_forms(iso):
    """The ways a source writes one date, as normalised search strings (``norm_text``):
    ``2026-03-05``, ``5 March 2026``, ``March 5, 2026``, ``5 Mar 2026``, ``05/03/2026``,
    ``5.3.2026``, ``2026/03/05``, ``20260305``."""
    try:
        y, m, d = (int(x) for x in iso.split("-"))
        month = MONTHS[m - 1]
    except (ValueError, IndexError, AttributeError):
        return []
    forms = {iso, f"{y}/{m:02d}/{d:02d}", f"{y}{m:02d}{d:02d}", f"{d:02d}/{m:02d}/{y}",
             f"{d}/{m}/{y}", f"{d:02d}-{m:02d}-{y}", f"{d}.{m}.{y}", f"{d:02d}.{m:02d}.{y}",
             f"{m:02d}/{d:02d}/{y}"}
    for mn in (month, month[:3]):
        forms |= {f"{d} {mn} {y}", f"{d:02d} {mn} {y}", f"{mn} {d} {y}", f"{mn} {d:02d} {y}",
                  f"{mn} {d}, {y}", f"{d}th {mn} {y}", f"{d}st {mn} {y}", f"{d}nd {mn} {y}",
                  f"{d}rd {mn} {y}", f"{mn} {d}th {y}", f"{mn} {d}st {y}", f"{mn} {d}nd {y}",
                  f"{mn} {d}rd {y}"}
    return sorted({norm_text(f) for f in forms})


def date_in(iso, text_norm):
    """True/False: ``iso`` written in any common form is / is not in ``text_norm``; None
    when there is no text."""
    if text_norm is None:
        return None
    return any(f in text_norm for f in date_forms(iso))


def _check_events(ops, vocab, ctx, writer, source_dated, viol, warn):
    """The library gate of an ingest author's ``add_event`` (ops-spec §4.29): dated
    activity is an Event only where the contract has ``event_rules`` (my); a stage change
    is an Event only on a category whose stage the contract lists (``enums.stage``) and
    with one of its values; the Event's date is one the source states (report-only)."""
    if writer != "author":
        return
    for i, op in enumerate(ops):
        if not (isinstance(op, dict) and op.get("op") == "add_event"):
            continue
        kind = op.get("kind", "activity")
        cat = ctx.info(op.get("uid"))[0]
        if kind == kbapi.STAGE_CHANGE_KIND:
            if not vocab.stage_enums:
                viol.append(_w("event_not_allowed",
                               f"add_event: the {vocab.library} contract has no stage to change "
                               f"as an Event (a client's stage is set_stage where the stages "
                               f"rule covers it)", i))
                continue
            if cat and cat not in vocab.stage_enums:
                viol.append(_w("event_not_allowed",
                               f"add_event: {cat} has no stage Event; only "
                               f"{', '.join(vocab.stage_enums)} {'does' if len(vocab.stage_enums) == 1 else 'do'}", i))
                continue
            allowed = vocab.stage_values(cat)
            for k in ("stage", "from_stage"):
                if isinstance(op.get(k), str) and op[k] not in allowed:
                    viol.append(_w("bad_event_stage",
                                   f"add_event: {k} {op[k]!r} is not one of "
                                   f"{', '.join(allowed)}", i))
        elif kind == "activity" and not vocab.activity_events:
            viol.append(_w("event_not_allowed",
                           f"add_event: the {vocab.library} contract records no dated activity "
                           f"as an Event" + (f"; a change of {', '.join(vocab.stage_enums)} stage "
                                             f"is one (kind {kbapi.STAGE_CHANGE_KIND!r})"
                                             if vocab.stage_enums else ""), i))
        d = op.get("date")
        if isinstance(d, str) and date_in(d, source_dated) is False:
            warn.append(_w("event_date_not_in_source",
                           f"add_event: the date {d} is not in the raw note in any common form; "
                           f"an Event takes the date the source states, never the ingest date "
                           f"or an inferred one. No date in the source, no Event", i))


def _fields_of(op):
    if op.get("op") == "create_atom":
        f = op.get("fields")
    elif op.get("op") == "update_atom" and isinstance(op.get("patch"), dict):
        f = op["patch"].get("fields")
    else:
        return None
    return f if isinstance(f, dict) else None


def _present(x):
    return x is not None and x != "" and x != [] and x != {}


# 1.x enum fields the write layer checks with a plain list (``tier``, ``lifecycle``); for
# these two a field not defined for the category is only a warning there.
SOFT_UNDEFINED_ENUMS = ("decay", "teachable")


def _enum_allowed(enums, f, cat):
    """``(allowed list | None, defined_for_category)`` mirroring kb-graph's
    ``Manifest.enum``: a list applies to every category; a per-category map to its keys."""
    spec = enums.get(f)
    if isinstance(spec, list):
        return list(spec), True
    if isinstance(spec, dict):
        if cat is None:
            return None, True               # category unknown: nothing to say
        vals = spec.get(cat)
        return (list(vals), True) if isinstance(vals, list) else (None, False)
    return None, True


def check_field_values(ops, manifest, ctx, viol, warn):
    """D5 validator parity: the field values the write layer refuses at validate, caught
    per file. ``enums`` (``tier``, ``region``, ``assertion``, ``decay`` …: a value outside the
    list, or a per-category field on a category it is not defined for, e.g. ``region`` on a
    product) and ``sources_rule`` (forbidden forms, ``.md`` where the rule forbids the suffix,
    a directory part where the form is a basename, a ``kb/_raw/`` prefix where the form is a
    raw path relative to its raw root) on ``create_atom`` fields, ``update_atom``
    ``patch.fields`` and ``append_lines`` ``sources``."""
    m = manifest if isinstance(manifest, dict) else {}
    enums = m.get("enums") if isinstance(m.get("enums"), dict) else {}
    rule = m.get("sources_rule") if isinstance(m.get("sources_rule"), dict) else {}
    for i, op in enumerate(ops):
        if not isinstance(op, dict):
            continue
        name = op.get("op")
        if name == "append_lines":
            f, cat = {"sources": op.get("sources")}, None
        else:
            f = _fields_of(op)
            if f is None:
                continue
            uid = op.get("ref") if name == "create_atom" else op.get("uid")
            cat = op.get("category") if name == "create_atom" else ctx.info(uid)[0]
        for fld in sorted(enums):
            if fld in ("stage", "status", "track") and name != "create_atom":
                continue                     # own ops (transition_status, set_stage)
            val = f.get(fld)
            if not _present(val):
                continue
            allowed, defined = _enum_allowed(enums, fld, cat)
            if not defined:
                spec = enums[fld]
                msg = (f"{name}: {fld} is not defined for {cat} in {m.get('library') or 'this'} "
                       f"library (defined on {', '.join(sorted(spec))}): leave it out")
                (warn if fld in SOFT_UNDEFINED_ENUMS else viol).append(_w("bad_enum", msg, i))
                continue
            if allowed is None:
                continue
            vals = val if isinstance(val, list) else [val]
            bad = [x for x in vals if x not in allowed]
            if bad:
                viol.append(_w("bad_enum", f"{name}: {fld} {bad[0]!r} is not one of {allowed}"
                                           + (f" for {cat}" if cat else ""), i))
        srcs = f.get("sources")
        if rule and isinstance(srcs, list):
            for src in srcs:
                msg = source_problem(src, rule)
                if msg:
                    viol.append(_w("bad_source", f"{name}: source {src!r} {msg}", i))


# Contract ``required_fields`` that are never looked for in an author's ``create_atom``
# ``fields``: what the write layer fills or owns, and ``category``, which is the op's own
# argument (``NEVER_FIELDS`` refuses it inside ``fields``).
NOT_REQUIRED_IN_FIELDS = WRITE_LAYER_FIELDS + ("category",)


def check_required_fields(ops, manifest, viol):
    """Required-field parity: a ``create_atom`` whose ``fields`` lack a field the manifest's
    ``required_fields`` (plus ``category_extras.<category>.required_fields``) names is refused
    by the write layer at validate (``required-field: <name>``); caught here per file. A field
    counts as present when it is not None, "", [] or {} (``0`` and ``False`` are values);
    ``NOT_REQUIRED_IN_FIELDS`` are skipped. Only
    ``create_atom`` is checked, and nothing when the served manifest carries no
    ``required_fields``."""
    m = manifest if isinstance(manifest, dict) else {}
    base = m.get("required_fields")
    if not isinstance(base, list):
        return
    extras = m.get("category_extras") if isinstance(m.get("category_extras"), dict) else {}
    aliased = m.get("aliases_required_categories") or []
    for i, op in enumerate(ops):
        if not isinstance(op, dict) or op.get("op") != "create_atom":
            continue
        f = _fields_of(op) or {}
        cat = op.get("category")
        extra = extras.get(cat) if isinstance(extras.get(cat), dict) else {}
        need = list(dict.fromkeys(list(base) + list(extra.get("required_fields") or [])
                                  + (["aliases"] if cat in aliased else [])))
        for fld in need:
            if fld in NOT_REQUIRED_IN_FIELDS:
                continue
            val = f.get(fld)
            if val is None or val == "" or val == [] or val == {}:
                viol.append(_w("missing_required_field",
                               f"create_atom: fields.{fld} is required by the "
                               f"{m.get('library') or 'library'} contract"
                               + (f" for {cat}" if cat else "") + " and is missing or empty", i))


def _heading_key(h):
    return kbapi.bare_heading(h).casefold()


def _heading_matches(heading, wanted):
    """As the write layer matches: bare heading, any case; a trailing parenthetical is a
    qualifier (``Solution (inferred)`` also satisfies ``Solution``)."""
    w, have = _heading_key(wanted), _heading_key(heading)
    return have == w or re.sub(r"\s*\(.*\)\s*$", "", have).strip() == w


def _section_pairs(secs):
    if isinstance(secs, dict):
        return list(secs.items())
    return [tuple(p) for p in secs or [] if isinstance(p, (list, tuple)) and len(p) == 2]


def check_required_sections(ops, manifest, viol):
    """Section parity: a ``create_atom`` must meet the category's section floors (one heading
    of each ``floors.<category>`` group) and hold every
    ``category_extras.<category>.required_sections`` heading with text in it
    (``missing_required_section``). The write layer refuses either at validate. Only
    ``create_atom`` is checked: an update is judged on the merged atom."""
    m = manifest if isinstance(manifest, dict) else {}
    floors = m.get("floors") if isinstance(m.get("floors"), dict) else {}
    extras = m.get("category_extras") if isinstance(m.get("category_extras"), dict) else {}
    lib = m.get("library") or "library"
    for i, op in enumerate(ops):
        if not isinstance(op, dict) or op.get("op") != "create_atom":
            continue
        cat = op.get("category")
        if not isinstance(cat, str):
            continue
        secs = _section_pairs(op.get("sections"))
        for group in floors.get(cat) or []:
            if not any(_heading_matches(h, g) for g in group for h, _ in secs):
                viol.append(_w("missing_required_section",
                               f"create_atom: the {lib} contract needs one of the sections "
                               f"{', '.join(map(repr, group))} on a {cat}", i))
        extra = extras.get(cat) if isinstance(extras.get(cat), dict) else {}
        for want in extra.get("required_sections") or []:
            hit = next((t for h, t in secs if _heading_matches(h, want)), None)
            if not str(hit or "").strip():
                viol.append(_w("missing_required_section",
                               f"create_atom: the section {want!r} is required on a {cat} "
                               f"({lib} contract) and is missing or empty", i))


def check_isolated_refs(ops, manifest, ctx, viol):
    """In an isolated library a ``create_atom`` ref that is already an atom's uid (from the
    pack's atom index; the same name may live in another library) fails ``path_collision``
    at validate (``ref_taken``): the ref ends ``-<library>`` instead."""
    m = manifest if isinstance(manifest, dict) else {}
    rules = m.get("edge_rules")
    if not (isinstance(rules, dict) and rules.get("isolated") is True):
        return
    for i, op in enumerate(ops):
        if isinstance(op, dict) and op.get("op") == "create_atom" \
                and op.get("ref") in ctx.index:
            viol.append(_w("ref_taken",
                           f"create_atom: ref {op['ref']!r} is already an atom's uid; end it "
                           f"-{m.get('library') or 'library'} (and use that ref in every op "
                           "that points at it)", i))


def check_forbidden_fields(ops, manifest, viol):
    """A field the manifest's ``forbidden_fields`` lists (lattice: ``tier``, ``provenance``,
    ``base_confidence``) on a ``create_atom`` or an ``update_atom`` patch
    (``forbidden_field``; ``provenance`` also covers its flattened ``provenance_*``)."""
    m = manifest if isinstance(manifest, dict) else {}
    banned = m.get("forbidden_fields")
    if not isinstance(banned, list) or not banned:
        return
    for i, op in enumerate(ops):
        if not isinstance(op, dict):
            continue
        for fld, val in (_fields_of(op) or {}).items():
            name = "provenance" if fld.startswith("provenance_") else fld
            if name in banned and val is not None:
                viol.append(_w("forbidden_field",
                               f"{op.get('op')}: fields.{fld} is forbidden in "
                               f"{m.get('library') or 'this library'}: leave it out", i))


BRIEF_PREFIXES = ("suggested_move_", "task_prompt_")
BRIEF_WRITERS = ("author", "remediate")


def check_brief_fields(ops, writer, viol):
    """kb-pipeline 2.5.0, my contract 2.7.0 ``conditional_fields.task_briefs``: task briefs
    (``suggested_move_*``, ``task_prompt_*``) are written only by board sync's ``brief`` step,
    never at ingest. An author or remediate op that sets or clears one is ``brief_field``."""
    if writer not in BRIEF_WRITERS:
        return
    for i, op in enumerate(ops):
        if not isinstance(op, dict):
            continue
        f = _fields_of(op)
        if not f:
            continue
        hit = sorted(k for k in f if isinstance(k, str) and k.startswith(BRIEF_PREFIXES))
        if hit:
            viol.append(_w("brief_field", f"{op.get('op')}: {', '.join(hit)} is a task brief, "
                                          f"written only by board sync's brief step; leave it out", i))


def source_problem(src, rule):
    """Why a ``sources`` entry breaks the contract's ``sources_rule`` (None when it does
    not); the write layer's ``_sources`` check, plus the raw-root prefix."""
    if not isinstance(src, str):
        return "is not a string"
    forb = rule.get("forbidden") if isinstance(rule.get("forbidden"), dict) else {}
    forms = rule.get("forms") if isinstance(rule.get("forms"), dict) else {}
    for nm, pat in forb.items():
        pat = str(pat)
        if nm == "absolute_path":
            bad = re.match(pat, src) is not None
        elif nm.endswith("_suffix"):
            bad = src.endswith(pat)
        else:
            bad = pat in src
        if bad:
            return f"is forbidden ({nm}): " + (
                f"drop the {pat!r} ending" if nm.endswith("_suffix") else "use the contract's form")
    if "conversation" in forms and src.startswith("conversation:"):
        if not re.match(str(forms["conversation"]), src):
            return "must be conversation:YYYY-MM-DD"
    elif "basename" in forms and ("/" in src or "\\" in src):
        return "must be the raw note's basename, no directory part"
    elif "raw_path" in forms and re.match(r"^(kb/)?_raw/", src):
        return "must be the raw path relative to its raw root (no kb/_raw/<library>/ prefix)"
    return None


def _check_v2_fields(ops, vocab, ctx, writer, file_doc, source, viol, warn):
    a = vocab.assertion or {}
    afield = a.get("field") or "assertion"
    on_cat = a.get("on_category") if isinstance(a.get("on_category"), dict) else None
    o = vocab.outcome_records or {}
    ofield = o.get("field") or "outcomes"
    ocats = o.get("categories")
    for i, op in enumerate(ops):
        if not isinstance(op, dict):
            continue
        f = _fields_of(op)
        if f is None:
            continue
        uid = op.get("ref") if op.get("op") == "create_atom" else op.get("uid")
        cat = op.get("category") if op.get("op") == "create_atom" else ctx.info(uid)[0]
        name = op.get("op")
        if "subtype" in f and f["subtype"] not in (None, "") and cat:
            ok = vocab.subtype_ok(cat, f["subtype"])
            if ok is not True and (ok is False or vocab.subtypes):
                msg = (f"{name}: subtype {f['subtype']!r} is not one of "
                       f"{vocab.subtypes.get(cat) or 'none'} for {cat}")
                (viol if vocab.subtype_blocking() else warn).append(_w("bad_subtype", msg, i))
        if on_cat is not None and afield in f and f[afield] is not None and cat:
            allowed = on_cat.get(cat)
            if allowed is None:
                viol.append(_w("bad_assertion", f"{name}: {cat} carries no {afield} (only "
                                                f"{', '.join(on_cat)}); edges carry none", i))
            elif f[afield] not in allowed:
                viol.append(_w("bad_assertion", f"{name}: {afield} on {cat} is one of "
                                                f"{allowed}", i))
        if on_cat is not None and name == "create_atom" and cat in on_cat \
                and not f.get(afield):
            warn.append(_w("missing_assertion", f"create_atom: a new {cat} sets {afield} "
                                                f"({' / '.join(on_cat[cat])}) from the source",
                           i))
        if o and ofield in f and f[ofield] is not None:
            recs = f[ofield]
            if ocats is not None and cat and cat not in ocats:
                viol.append(_w("bad_outcome_record", f"{name}: {cat} takes no outcome records "
                                                     f"(only {', '.join(ocats)})", i))
            if not isinstance(recs, list):
                viol.append(_w("bad_outcome_record", f"{name}: fields.{ofield} is a list of "
                                                     f"records", i))
                continue
            for k, r in enumerate(recs):
                _check_record(r, f"{name}: fields.{ofield}[{k}]", i, o, writer, file_doc, source,
                              viol, warn)
    _check_add_outcomes(ops, vocab, ctx, writer, file_doc, source, viol, warn)


def _check_record(r, where, i, o, writer, file_doc, source, viol, warn):
    """One outcome record (a ``fields.outcomes`` item or an ``add_outcome`` op's keys)
    against the contract's ``outcome_records``."""
    ofields = o.get("fields") if isinstance(o.get("fields"), dict) else {}
    standing = ofields.get("standing") if isinstance(ofields.get("standing"), list) else None
    required = o.get("required") or [k for k in ofields]
    if not isinstance(r, dict):
        viol.append(_w("bad_outcome_record", f"{where} is an object", i))
        return
    for key in required:
        if not _is_str(r.get(key)):
            viol.append(_w("bad_outcome_record", f"{where} needs {key!r}", i))
    for key in sorted(set(r) - set(ofields)) if ofields else ():
        viol.append(_w("bad_outcome_record", f"{where}: unknown key {key!r}", i))
    if standing and r.get("standing") is not None and r.get("standing") not in standing:
        viol.append(_w("bad_outcome_record", f"{where}: standing is one of {standing}", i))
    d = r.get("document")
    if isinstance(d, str) and writer == "author" and file_doc and d != file_doc:
        viol.append(_w("bad_outcome_record", f"{where}: an author's record names this file's "
                                             f"doc_id", i))
    q = r.get("quote")
    if _is_str(q) and source is not None and quote_in(q, source) is False:
        warn.append(_w("outcome_quote_not_in_source",
                       f"{where}: the quote is not in the raw note verbatim", i))
    if COMMERCIAL_RE.search(str(r.get("metric") or "")):
        warn.append(_w("commercial_outcome",
                       f"{where}: the metric reads as our commercials (prices, rates and "
                       f"payment terms are excluded)", i))


def _check_add_outcomes(ops, vocab, ctx, writer, file_doc, source, viol, warn):
    """``add_outcome`` ops against the library's ``outcome_records``: the library has them,
    the atom's category takes them (when known), the record keys and standing."""
    o = vocab.outcome_records or {}
    ocats = o.get("categories")
    keys = ("metric", "value", "standing", "document", "quote")
    for i, op in enumerate(ops):
        if not (isinstance(op, dict) and op.get("op") == "add_outcome"):
            continue
        if not o:
            viol.append(_w("bad_outcome_record",
                           f"add_outcome: the {vocab.library} contract has no outcome records "
                           f"(manifest outcome_records)", i))
            continue
        cat = ctx.info(op.get("uid"))[0]
        if ocats is not None and cat and cat not in ocats:
            viol.append(_w("bad_outcome_record", f"add_outcome: {cat} takes no outcome records "
                                                 f"(only {', '.join(ocats)})", i))
        _check_record({k: op.get(k) for k in keys if k in op}, "add_outcome", i, o, writer,
                      file_doc, source, viol, warn)


def _counts(edges, uid, types, direction):
    n = 0
    for (a, t, b) in edges:
        if t in types and ((direction == "out" and a == uid) or (direction == "in" and b == uid)):
            n += 1
    return n


def _check_counts(vocab, ctx, edges, warn):
    """Report-only: the contract's cardinality rules and organisation guard, counted
    over this file's edges (plus the pack's known edges, for maxima)."""
    file_edges = {(f, t, to) for _, f, t, to, _, _ in edges
                  if isinstance(f, str) and isinstance(to, str) and isinstance(t, str)}
    known = file_edges | ctx.edges
    subjects = {f for f, _, _ in file_edges} | {to for _, _, to in file_edges} | ctx.created
    for rule in vocab.cardinality:
        excl = rule.get("exclusive_to_same_target")
        if isinstance(excl, list) and len(excl) > 1:
            pairs = {}
            for a, t, b in known:
                if t in excl:
                    pairs.setdefault(frozenset((a, b)), set()).add(t)
            for k, ts in sorted(pairs.items(), key=lambda x: sorted(x[0])):
                if len(ts) > 1:
                    warn.append(_w("cardinality", f"{rule.get('id', '')}: "
                                                  f"{' and '.join(sorted(ts))} between "
                                                  f"{' and '.join(sorted(k))}; report-only"))
            continue
        types = [rule["edge"]] if rule.get("edge") else list(rule.get("any_of") or [])
        if not types or not rule.get("category"):
            continue
        direction = rule.get("direction") or "out"
        for uid in sorted(subjects):
            cat, sub, _, _ = ctx.info(uid)
            if cat != rule["category"]:
                continue
            if rule.get("subtype") and sub != rule["subtype"]:
                continue
            mn, mx = rule.get("min"), rule.get("max")
            unless = rule.get("unless")
            fields = (ctx.atoms.get(uid) or {}).get("fields") or {}
            if isinstance(unless, dict) and fields.get(unless.get("field")) == unless.get("equals"):
                mn, mx = 0, 0
            n_max = _counts(known, uid, types, direction)
            if mx is not None and n_max > mx:
                warn.append(_w("cardinality", f"{rule.get('id', '')}: {uid} has {n_max} "
                                              f"{direction} {'/'.join(types)} (max {mx}); "
                                              f"report-only"))
            if mn and uid in ctx.created and _counts(file_edges, uid, types, direction) < mn:
                warn.append(_w("cardinality", f"{rule.get('id', '')}: new {uid} has fewer "
                                              f"than {mn} {direction} {'/'.join(types)} in "
                                              f"this file; report-only, never add an "
                                              f"unsupported edge to meet it"))
    g = vocab.organisation_guard
    if g and g.get("category"):
        inc = set(g.get("incoming_any") or [])
        passing = {u for u in ctx.created if ctx.info(u)[0] == g["category"]
                   and any(b == u and t in inc for _, t, b in known)}
        if g.get("or_parent_of_guarded"):
            parent_types = {t for t, td in vocab.types.items() if td.transitive}
            passing |= {b for a, t, b in known if a in passing and t in parent_types}
        for u in sorted(ctx.created):
            if ctx.info(u)[0] == g["category"] and u not in passing:
                warn.append(_w("organisation_guard",
                               f"new {g['category']} {u} is not the target of "
                               f"{', '.join(sorted(inc))} in this file (nor the parent of one "
                               f"that is); an organisation earns an atom only so; "
                               f"report-only"))


def load_vocab(library, client=None, contract_dir=None):
    """``(vocab | None, error | None)``: the library's vocabulary when its contract is
    v2, None (no error) for a 1.x contract."""
    try:
        v = kb_vocab.load(library, client=client, contract_dir=contract_dir)
    except kb_vocab.VocabUnavailable as e:
        return None, str(e)
    except kblib.KblibError as e:
        return None, f"{type(e).__name__}: {e}"
    return (v if v.v2 else None), None


# ------------------------------------------------------------------------ main

def _parser():
    ap = argparse.ArgumentParser(description="Local pre-check of one kb-pipeline ops file.")
    ap.add_argument("--ops", required=True, help="the ops file")
    ap.add_argument("--library", required=True, choices=kblib.library_choices())
    ap.add_argument("--writer", default="author", choices=WRITERS,
                    help="who wrote the file (default author, the strictest)")
    ap.add_argument("--out", help="full JSON report")
    ap.add_argument("--no-remote", action="store_true",
                    help="accepted and ignored: the checks are local only")
    ap.add_argument("--kb", help="the kb directory; pins the KB root, so no exported KBGRAPH_KB_ROOT is needed")
    ap.add_argument("--backend", choices=kbapi.BACKENDS,
                    help="accepted and ignored: the checks are local only")
    ap.add_argument("--contract-dir", help="read the vocabulary from this contract dir "
                    "(default: env KBGRAPH_CONTRACT_DIR, config contract_dir, else "
                    "get_contract)")
    ap.add_argument("--no-vocab", action="store_true",
                    help="skip the ontology-v2 checks (debugging only)")
    ap.add_argument("--pack", help="the item's neighbourhood pack (default: found "
                                   "beside the ops file)")
    ap.add_argument("--alias-table", help="packs/alias-table.json (default: found)")
    ap.add_argument("--identities", help="identities.json (default: found)")
    ap.add_argument("--owners", help="owners.json (default: found)")
    ap.add_argument("--atom-index", help="packs/atom-libraries.json: uid → libraries of the "
                    "graph's atoms, written at pack time (default: found)")
    return ap


def _write_report(out_path, report):
    """``--out``: a regular path goes through ``kblib.write_json`` (atomic: a temp file
    beside it, then a rename); a device or pipe such as ``/dev/null`` cannot take a temp
    file beside it, so it is written in place (carry 11)."""
    p = Path(out_path)
    if str(p) == os.devnull or (p.exists() and not p.is_file()):
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        return
    kblib.write_json(p, report)


def _finish(summary, report, out_path, code):
    if out_path:
        _write_report(out_path, report)
        summary["out"] = str(out_path)
    else:
        summary["violations_list"] = report.get("violations", [])
    summary["exit"] = code
    kblib.emit_summary(summary)
    return code


@kblib.stops_on_config_error
def main(argv=None, client=None):
    """``client``: the contract is read through it (``get_contract``) when no contract
    dir is configured; None uses ``kbapi.contract_reader``."""
    args = _parser().parse_args(argv)
    summary = {"ops": args.ops, "library": args.library, "writer": args.writer}
    report = {"ops_file": args.ops, "library": args.library, "writer": args.writer,
              "ok": False, "checked": 0, "violations": []}
    data, err = load_ops_file(args.ops)
    if err:
        report["error"] = err
        summary.update(ok=False, error=err)
        return _finish(summary, report, args.out, kblib.EXIT_VACUOUS)
    ops = data.get("ops")
    if isinstance(ops, list) and not ops:
        report["error"] = "the file has an empty op list; nothing was checked"
        summary.update(ok=False, error=report["error"])
        return _finish(summary, report, args.out, kblib.EXIT_VACUOUS)
    report["violations"], _ = local_checks(data, args.library, args.writer, kb=args.kb)
    report["checked"] = len(ops) if isinstance(ops, list) else 0
    report["warnings"], report["unchecked"] = [], []
    vocab_state = "skipped"
    if not args.no_vocab:
        vocab, verr = load_vocab(args.library, client=client, contract_dir=args.contract_dir)
        if verr:
            vocab_state = "unavailable"
            report["vocab_error"] = verr
            summary["vocab_error"] = verr
        elif vocab is None:
            vocab_state = "v1"
            report["violations"] += [
                _v("no_type_recogniser", "propose_type: this contract has no type_recogniser "
                                         "rule; remove the op", i)
                for i, op in enumerate(ops if isinstance(ops, list) else [])
                if isinstance(op, dict) and op.get("op") == "propose_type"]
        else:
            vocab_state = "v2"
            ctx = discover_context(args.ops, args.library, vocab, args.pack,
                                   args.alias_table, args.identities, args.owners,
                                   args.atom_index)
            try:
                order = list(kblib.graph_settings().get("restrictiveness") or [])
            except kblib.KblibError:
                order = []
            order = order or vocab.library_order
            v, w, u = v2_checks(data, vocab, ctx, args.writer,
                                source=read_source(data, args.kb), restrictiveness=order,
                                source_dated=read_source_dated(data, args.kb))
            report["violations"] += v
            report["warnings"], report["unchecked"] = w, u
            report["context_files"] = ctx.loaded
            report["atom_index_rows"] = len(ctx.index)
            report["sibling_creates"] = ctx.siblings
    report["vocab"] = vocab_state
    report["ok"] = not report["violations"]
    report["state_proposals"] = state_proposals(data)
    down_unknown = sum(u.get("count", 0) for u in report["unchecked"]
                       if u.get("type") == "down_only_unknown")
    summary.update(ok=report["ok"], checked=report["checked"],
                   local=len(report["violations"]),
                   down_only_unknown=down_unknown,
                   state_proposals=len(report["state_proposals"]),
                   warnings=len(report["warnings"]), unchecked=len(report["unchecked"]),
                   vocab=vocab_state)
    return _finish(summary, report, args.out,
                   kblib.EXIT_OK if report["ok"] else kblib.EXIT_FAIL)


if __name__ == "__main__":
    sys.exit(main())
