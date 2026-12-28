#!/usr/bin/env python3
"""
kb_rulings.py — governed emergence of relation types (atlas v2): the rulings store, the
file queue between ingest sessions and the standing relation arbiter, and the kb-ingest
step that rewrites ``proposed:`` edges by ruling.

When no declared edge type fits a stated relation, an author writes the generic type with
``props.rule = "proposed:<verb>"`` and the evidence quote. The relation arbiter
(``agents/relation-arbiter-opus.md``, run as a standing session by the
``relation-arbiter`` skill) rules on each verb and category pair once:

  map      an existing type already says it (``flip`` when the source states it from the
           other end): the edge is rewritten to that type in the same batch
  create   a new type: the edge is tagged ``rule: provisional:<type>``; the type enters the
           contract at the end of the library (``kb_emergent_type.py``)
  hold     plausibly new, seen too few times: the edge stays tagged ``proposed:``; it is
           re-asked when the same verb and pair reach the hold threshold (default 5
           relations in 3 documents)
  unsure   the arbiter cannot decide: the edge stays tagged, one entry goes to the
           operator list (``operator-review.md``) and one ``ontology-review`` flag is
           raised through the ingest batch

The same arbiter rules on proposed ENTRY types (a ``propose_type`` op, ops-spec §4.31),
with the same four words (rows and requests carry ``kind: "type"``): map (an entry type the
library has holds it: the op is removed), create (it should be its own type: the op stays
and the type waits for a contract change), hold (the op stays; re-asked at the threshold),
unsure (the op stays and the question goes to the operator). ``apply`` returns every
``unsure`` case of the work, of both kinds, as ``escalate``.

Every ruling is appended to ``rulings.jsonl`` and remembered: ingest applies a ruling
for a known ``(library, verb, from category, to category)`` without asking again.

State (``<ontology dir>`` = config ``ontology_dir``, default ``<kb>/_state/ontology``)::

    rulings.jsonl          every ruling, append-only (config ``rulings_file``)
    operator-review.md     the operator list (config ``operator_review_file``)
    proposals.jsonl        every proposal seen at ingest, one row per (doc, edge):
                           the tally the hold threshold counts
    arbiter.json           the standing arbiter's run record (run id, state, heartbeat)
    queue/requests/<id>.json   a proposal waiting for the arbiter
    queue/claimed/<id>.json    taken by the arbiter, being ruled on
    queue/responses/<id>.json  answered (the ruling is also in rulings.jsonl)
    queue/packets/<id>.json    what the arbiter agent reads for one request
    reports/<library>-<date>.{md,json}   the end-of-library ruling report

Transport. Sessions on one machine share the Knowledge Base folder, so the queue is
files: an ingest session writes a request and polls for the ruling; the arbiter session
runs ``wait`` in the background, which returns as soon as a request lands, claims it with
an atomic rename, rules, and writes the response. One arbiter claims one request at a
time, so two synonyms cannot be created at once. Nothing depends on cross-session chat
messages (which a session in another permission mode may hold for approval).

Ingest side (kb-ingest step 7.5)
    collect --work <work>                 find the proposals in <work>/staging/*.ops.json,
                                          add them to the tally, queue a request for every
                                          key with no usable ruling; writes
                                          <work>/proposals.json
    apply   --work <work> [--timeout S]   wait (at most S seconds, and only while the
                                          arbiter is alive) for this work's requests, then
                                          rewrite the ops files by ruling (originals kept in
                                          <work>/proposals/pre/), add the ontology-review
                                          flags; unanswered = hold for this run, the request
                                          stays queued for the next run
Arbiter side (the relation-arbiter skill)
    start | wait | next | answer --request <id> --ruling <file> | stop | status
Shared
    rule   --library L --verb V --from C --to C --ruling map|create|hold|unsure …
           (an operator ruling; kb_worklist.py's ontology-review items use it)
    report --library L                    the ruling report (kb_emergent_type.py runs it
                                          first)
    common: [--kb <kb>] [--ontology-dir <dir>] [--backend fake|kbgraph]

The type names are never written here: the generic type is whatever the author wrote with
a ``proposed:`` rule, and every other type comes from the contract or a ruling.

Exit 0 clean · 1 errors (an invalid ruling, a bad ops file) · 2 stop (config) ·
3 nothing to do (no proposal, no request, wait timed out).
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402
import kbapi  # noqa: E402
import kb_validate_ops as V  # noqa: E402
import kb_vocab  # noqa: E402

RULINGS = ("map", "create", "hold", "unsure")
DEFAULT_PROPOSED_PREFIX = "proposed:"
DEFAULT_PROVISIONAL_PREFIX = "provisional:"
DEFAULT_TIMEOUT_S = 300
DEFAULT_MAX_CREATES = 5
DEFAULT_HOLD = {"relations": 5, "documents": 3}
ALIVE_WINDOW_S = 900          # an arbiter with no heartbeat for 15 minutes is not waited on
FLAG_KIND = "ontology-review"
SOURCES = ("arbiter", "operator")
EDGE_ROLES = ("evidence", "membership", "assignment", "dependency", "usage",
              "contradiction", "supersession", "generic")
DIRECTIONS = ("directed", "symmetric")
TYPE_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
EXAMPLES_PER_REQUEST = 5
OPS_SUFFIX = ".ops.json"


class RulingError(Exception):
    """An invalid ruling or request (exit 1)."""


# ------------------------------------------------------------------ paths & config

def soft_config():
    try:
        return kblib.load_config()
    except kblib.KblibError:
        return {}


class Paths:
    """Where governed emergence keeps its state. Config keys ``ontology_dir``,
    ``rulings_file`` and ``operator_review_file`` override the defaults under
    ``<kb>/_state/ontology/``."""

    def __init__(self, kb=None, ontology_dir=None, config=None):
        cfg = soft_config() if config is None else config
        if ontology_dir:
            base = Path(ontology_dir).expanduser()
        elif cfg.get("ontology_dir"):
            base = Path(cfg["ontology_dir"]).expanduser()
        else:
            kb = Path(kb).expanduser() if kb else kblib.kb_dir()
            base = kb / kblib.STATE_DIRNAME / "ontology"
        self.dir = base
        self.rulings = Path(cfg["rulings_file"]).expanduser() if cfg.get("rulings_file") \
            and not ontology_dir else base / "rulings.jsonl"
        self.review = Path(cfg["operator_review_file"]).expanduser() \
            if cfg.get("operator_review_file") and not ontology_dir \
            else base / "operator-review.md"
        self.tally = base / "proposals.jsonl"
        self.arbiter = base / "arbiter.json"
        self.queue = base / "queue"
        self.requests = self.queue / "requests"
        self.claimed = self.queue / "claimed"
        self.responses = self.queue / "responses"
        self.packets = self.queue / "packets"
        self.reports = base / "reports"
        self.timeout_s = int(cfg.get("arbiter_timeout_s") or DEFAULT_TIMEOUT_S)
        self.max_creates = int(cfg.get("arbiter_max_creates") or DEFAULT_MAX_CREATES)
        hold = cfg.get("hold_recheck") or {}
        self.hold = {"relations": int(hold.get("relations") or DEFAULT_HOLD["relations"]),
                     "documents": int(hold.get("documents") or DEFAULT_HOLD["documents"])}

    def ensure(self):
        for d in (self.requests, self.claimed, self.responses, self.packets):
            d.mkdir(parents=True, exist_ok=True)
        return self


def _utc_now():
    return datetime.datetime.now(datetime.timezone.utc)


def _iso(dt=None):
    return (dt or _utc_now()).isoformat(timespec="seconds")


def _parse_iso(s):
    try:
        return datetime.datetime.fromisoformat(str(s))
    except (TypeError, ValueError):
        return None


def _sha(*parts, n=12):
    return hashlib.sha256("\x1f".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:n]


# ------------------------------------------------------------------ keys and rulings

def norm_verb(verb):
    """``"Competes With"`` → ``competes_with``."""
    return re.sub(r"[^a-z0-9]+", "_", str(verb or "").strip().lower()).strip("_")


def key_of(library, verb, from_category, to_category):
    return "|".join([str(library), norm_verb(verb), str(from_category or "?"),
                     str(to_category or "?")])


def load_rulings(paths, kind="edge"):
    """Ruling rows of one kind: ``"edge"`` (relations, the rows with no ``kind``),
    ``"type"`` (entry types), or None for all."""
    return [r for r in kblib.read_jsonl(paths.rulings) if isinstance(r, dict) and r.get("key")
            and (kind is None or r.get("kind", "edge") == kind)]


def type_key(library, proposed_type):
    return "|".join([str(library), "type", V.type_slug(proposed_type)])


def effective(rows):
    """``{key: latest ruling}`` (arbiter and operator rulings alike; the newest wins)."""
    out = {}
    for r in rows:
        if r.get("source", "arbiter") in SOURCES and r.get("ruling") in RULINGS:
            out[r["key"]] = r
    return out


def created_types(rows, library):
    """Types a ``create`` ruling made for ``library``, in ruling order."""
    seen = []
    for r in rows:
        if r.get("ruling") == "create" and r.get("library") == library and r.get("type") \
                and r["type"] not in seen:
            seen.append(r["type"])
    return seen


def ruling_id(key, at, request=None):
    return "r-" + _sha(key, at, request or "")


def record_ruling(paths, row):
    """Append one ruling row (completing ``id`` and ``at``); returns the row."""
    row = dict(row)
    row.setdefault("at", _iso())
    row.setdefault("id", ruling_id(row["key"], row["at"], row.get("request")))
    kblib.append_jsonl(paths.rulings, row)
    if row.get("ruling") == "unsure":
        append_operator_review(paths, row)
    return row


def append_operator_review(paths, row):
    p = paths.review
    p.parent.mkdir(parents=True, exist_ok=True)
    head = ""
    if not p.exists():
        head = ("# Ontology review: relations and entry types the arbiter could not rule on\n\n"
                "One entry per `unsure` ruling (and its `ontology-review` flag). Resolve an "
                "entry with kb-remediate: `kb_worklist.py` kind `ontology-review` drafts the "
                "retype of the waiting edges and records the operator's ruling. An entry type has no "
                "worklist: rule it with `kb_rulings.py rule --kind type`.\n")
    ex = (row.get("examples") or [{}])[0]
    cands = row.get("candidates") or []
    title = (f"new entry type `{row.get('verb')}` (nearest {row.get('from_category')})"
             if row.get("kind") == "type" else
             f"`{row.get('verb')}` ({row.get('from_category')} → {row.get('to_category')})")
    lines = [
        "", f"## {row['id']} · {row.get('library')} · {title}", "",
        f"- Date: {row.get('at')}",
        f"- Quote: \"{_one_line(ex.get('quote') or row.get('quote') or '(no quote)')}\""
        + (f" (doc {str(ex.get('doc_id'))[:12]}, {ex.get('raw_path')})"
           if ex.get("doc_id") else ""),
        f"- Candidates considered: {', '.join(map(str, cands)) if cands else 'none named'}",
        f"- Arbiter's reasoning: {_one_line(row.get('reasoning') or '')}",
        f"- Seen: {(row.get('seen') or {}).get('relations', 0)} relation(s) in "
        f"{(row.get('seen') or {}).get('documents', 0)} document(s)",
        "- Status: open", ""]
    with open(p, "a", encoding="utf-8") as f:
        f.write(head + "\n".join(lines))


def append_operator_resolution(paths, unsure_id, row):
    """Note on the operator list that ``unsure_id`` was settled by ``row`` (the list is
    append-only: the entry above stays, this line closes it)."""
    p = paths.review
    p.parent.mkdir(parents=True, exist_ok=True)
    what = row.get("ruling") + (f" `{row['type']}`" if row.get("type") else "") + \
        (" (flipped)" if row.get("flip") else "")
    with open(p, "a", encoding="utf-8") as f:
        f.write(f"\n- {row.get('at')}: {unsure_id} resolved by {row.get('source')} ruling "
                f"{row['id']}: {what}. {_one_line(row.get('reasoning') or '', 300)}\n")


def _one_line(s, limit=400):
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s if len(s) <= limit else s[:limit - 1] + "…"


# ------------------------------------------------------------------ tally

def tally_rows(paths):
    return kblib.read_jsonl(paths.tally)


def tally_add(paths, proposals):
    """Add proposals to the tally, one row per (key, doc, from, to); returns how many
    were new."""
    have = {(r.get("key"), r.get("doc_id"), r.get("from"), r.get("to"))
            for r in tally_rows(paths)}
    n = 0
    for p in proposals:
        k = (p["key"], p.get("doc_id"), p.get("from"), p.get("to"))
        if k in have:
            continue
        have.add(k)
        kblib.append_jsonl(paths.tally, {"key": p["key"], "doc_id": p.get("doc_id"),
                                         "from": p.get("from"), "to": p.get("to"),
                                         "item": p.get("item"), "work": p.get("work"),
                                         "at": _iso()})
        n += 1
    return n


def tally_counts(rows):
    """``{key: {"relations", "documents"}}``."""
    out = {}
    docs = {}
    for r in rows:
        c = out.setdefault(r["key"], {"relations": 0, "documents": 0})
        c["relations"] += 1
        docs.setdefault(r["key"], set()).add(r.get("doc_id"))
    for k, d in docs.items():
        out[k]["documents"] = len(d)
    return out


def threshold_reached(counts, hold):
    return counts.get("relations", 0) >= hold["relations"] and \
        counts.get("documents", 0) >= hold["documents"]


def needs_asking(ruling, counts, hold, arbiter_run=None):
    """Why a key goes to the arbiter, or None when its ruling is applied as it stands."""
    if ruling is None:
        return "no ruling"
    if ruling.get("ruling") != "hold":
        return None
    if ruling.get("capped") and arbiter_run and ruling.get("arbiter_run") != arbiter_run:
        return "held at the create cap of an earlier arbiter run"
    if threshold_reached(counts or {}, hold) and not threshold_reached(ruling.get("seen") or {},
                                                                     hold):
        return "hold threshold reached"
    return None


# ------------------------------------------------------------------ contract reads

class Contract:
    """Per-library vocabulary, categories and rule prefixes, read through kbapi's
    ``get_contract`` (or a ``--vocab`` file for offline runs and tests). Everything
    degrades: an unreadable manifest gives the default prefixes and no vocabulary."""

    def __init__(self, client=None, vocab_file=None):
        self.client = client
        self.offline = kblib.read_json(vocab_file) if vocab_file else None
        self._m, self._e = {}, {}

    def manifest(self, library):
        if library not in self._m:
            m = None
            if self.offline is not None:
                m = (self.offline.get(library) or {}).get("manifest")
            else:
                try:
                    reader = self.client if self.client is not None else kbapi.contract_reader()
                    m = reader.get_contract(library, "manifest")
                except (kbapi.KbapiError, kblib.KblibError, NotImplementedError):
                    m = None
            self._m[library] = m if isinstance(m, dict) else None
        return self._m[library]

    def edges(self, library):
        if library not in self._e:
            e = None
            if self.offline is not None:
                e = (self.offline.get(library) or {}).get("edges")
            else:
                try:
                    reader = self.client if self.client is not None else kbapi.contract_reader()
                    e = reader.get_contract(library, "edges")
                except (kbapi.KbapiError, kblib.KblibError, NotImplementedError):
                    e = None
            if isinstance(e, dict) and isinstance(e.get("edges"), dict):
                e = e["edges"]
            self._e[library] = e if isinstance(e, dict) else None
        return self._e[library]

    def prefixes(self, library):
        rules = (self.manifest(library) or {}).get("edge_rules") or {}
        return (rules.get("related_to_rule_prefix") or DEFAULT_PROPOSED_PREFIX,
                rules.get("provisional_rule_prefix") or DEFAULT_PROVISIONAL_PREFIX)

    def vocabulary_names(self, library):
        """The library's declared edge types, or None when the contract is unreadable."""
        m = self.manifest(library)
        names = list((m or {}).get("edge_types") or [])
        for t in (self.edges(library) or {}):
            if t not in names:
                names.append(t)
        return names or None

    def vocabulary(self, library):
        """``[{name, ...the edges-file entry}]`` for the arbiter's packet."""
        entries = self.edges(library) or {}
        out = []
        for name in self.vocabulary_names(library) or []:
            e = entries.get(name) if isinstance(entries.get(name), dict) else {}
            out.append(dict({"name": name}, **{k: v for k, v in e.items()
                                                if k not in ("source", "review")}))
        return out

    def categories(self, library):
        m = self.manifest(library) or {}
        cats = m.get("categories")
        cats = sorted(cats) if isinstance(cats, (dict, list)) else []
        return {"categories": cats, "subtypes": m.get("subtypes") or {}}


# ------------------------------------------------------------------ reading ops files

def edge_quote(props):
    """The evidence quote of a proposed edge: ``props.quote``, else ``props.evidence``
    when it is prose (not a doc id or a raw path)."""
    props = props or {}
    for k in ("quote", "evidence_quote"):
        if isinstance(props.get(k), str) and props[k].strip():
            return props[k].strip()
    ev = props.get("evidence")
    if isinstance(ev, list):
        ev = " ".join(str(x) for x in ev if isinstance(x, str))
    if isinstance(ev, str):
        s = ev.strip()
        if s and " " in s and not HEX64.match(s) and not s.endswith(".md"):
            return s
    return None


def staging_files(work):
    d = Path(work) / "staging"
    return sorted(p for p in d.glob("*" + OPS_SUFFIX)) if d.is_dir() else []


def item_of(path):
    name = Path(path).name
    return name[:-len(OPS_SUFFIX)] if name.endswith(OPS_SUFFIX) else Path(path).stem


class Ends:
    """Category and library of an edge end: a ``create_atom`` in this work, else a
    ``kb:<category>/`` uid, else a live read (``get_atom``)."""

    def __init__(self, files, client=None):
        self.client = client
        self.created = {}
        for data in files.values():
            for op in data.get("ops") or []:
                if op.get("op") == "create_atom" and op.get("ref"):
                    self.created[op["ref"]] = (op.get("category"), op.get("library")
                                               or data.get("library"))
        self._live = {}

    def info(self, ref_or_uid):
        if ref_or_uid in self.created:
            return self.created[ref_or_uid]
        if ref_or_uid not in self._live:
            cat, lib = None, None
            if self.client is not None and isinstance(ref_or_uid, str):
                try:
                    a = self.client.get_atom(ref_or_uid)
                    cat = a.get("category")
                    libs = list(a.get("libraries") or [])
                    lib = libs[0] if len(libs) == 1 else None
                except (kbapi.KbapiError, NotImplementedError):
                    pass
            if cat is None:
                m = re.match(r"^kb:([a-z0-9][a-z0-9-]*)/", str(ref_or_uid or ""))
                cat = m.group(1) if m else None
            self._live[ref_or_uid] = (cat, lib)
        return self._live[ref_or_uid]


def read_staging(work):
    files = {}
    bad = []
    for p in staging_files(work):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            bad.append({"file": str(p), "error": str(e)})
            continue
        if isinstance(data, dict):
            files[p] = data
    return files, bad


def scan_proposals(work, contract, client=None, files=None):
    """Every ``add_edge`` with a ``proposed:`` rule in an ingested ops file of ``work``:
    ``(proposals, files, problems)``."""
    if files is None:
        files, problems = read_staging(work)
    else:
        problems = []
    ends = Ends(files, client)
    out = []
    for path, data in files.items():
        if data.get("status") != "ingested":
            continue
        lib = data.get("library")
        prefix = contract.prefixes(lib)[0]
        for i, op in enumerate(data.get("ops") or []):
            if op.get("op") == "create_atom":
                for e in op.get("edges") or []:
                    rule = ((e or {}).get("props") or {}).get("rule")
                    if isinstance(rule, str) and rule.startswith(prefix):
                        problems.append({"item": item_of(path), "index": i,
                                         "problem": "inline edge with a proposed rule: write it "
                                                    "as add_edge (ops-spec §4.1)"})
                continue
            if op.get("op") != "add_edge":
                continue
            props = op.get("props") or {}
            rule = props.get("rule")
            if not (isinstance(rule, str) and rule.startswith(prefix)):
                continue
            verb = norm_verb(rule[len(prefix):])
            if not verb:
                problems.append({"item": item_of(path), "index": i,
                                 "problem": f"rule {rule!r} names no verb"})
                continue
            fcat, flib = ends.info(op.get("from"))
            tcat, tlib = ends.info(op.get("to"))
            out.append({"item": item_of(path), "file": str(path), "index": i,
                        "library": lib, "doc_id": data.get("doc_id"),
                        "raw_path": data.get("raw_path"), "work": str(work),
                        "verb": verb, "rule": rule, "type": op.get("type"),
                        "from": op.get("from"), "to": op.get("to"),
                        "from_category": fcat, "to_category": tcat,
                        "from_library": flib or (lib if op.get("from") in ends.created else None),
                        "to_library": tlib or (lib if op.get("to") in ends.created else None),
                        "quote": edge_quote(props),
                        "key": key_of(lib, verb, fcat, tcat)})
    return out, files, problems


def scan_type_proposals(work, files):
    """Every ``propose_type`` in an ingested ops file of ``work``, shaped like a proposal
    (``verb`` the proposed type, ``from_category`` the nearest type)."""
    out = []
    for path, data in files.items():
        if data.get("status") != "ingested":
            continue
        lib = data.get("library")
        for i, op in enumerate(data.get("ops") or []):
            if not (isinstance(op, dict) and op.get("op") == "propose_type"
                    and op.get("proposed_type")):
                continue
            name = V.type_slug(op["proposed_type"])
            out.append({"kind": "type", "item": item_of(path), "file": str(path), "index": i,
                        "library": lib, "doc_id": data.get("doc_id"),
                        "raw_path": data.get("raw_path"), "work": str(work), "verb": name,
                        "from_category": op.get("nearest"), "to_category": None,
                        "from": op.get("section"), "to": None, "section": op.get("section"),
                        "quote": op.get("example"), "why": op.get("why"),
                        "key": type_key(lib, name)})
    return out


# ------------------------------------------------------------------ queue

def _read(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def queued(paths):
    """``{key: request}`` of requests waiting or being ruled on."""
    out = {}
    for d in (paths.requests, paths.claimed):
        if d.is_dir():
            for p in sorted(d.glob("*.json")):
                r = _read(p)
                if isinstance(r, dict) and r.get("key"):
                    out.setdefault(r["key"], r)
    return out


def arbiter_state(paths):
    return kblib.read_json(paths.arbiter, default=None) or {}


def arbiter_alive(paths, now=None):
    st = arbiter_state(paths)
    if not st or st.get("state") == "stopped":
        return False
    hb = _parse_iso(st.get("heartbeat_at"))
    if hb is None:
        return False
    now = now or _utc_now()
    if hb.tzinfo is None:
        hb = hb.replace(tzinfo=datetime.timezone.utc)
    return (now - hb).total_seconds() <= ALIVE_WINDOW_S


def heartbeat(paths, **changes):
    st = arbiter_state(paths)
    if not st:
        return st
    st.update(changes)
    st["heartbeat_at"] = _iso()
    kblib.write_json(paths.arbiter, st)
    return st


def make_request(paths, key, props, counts, why, previous=None, work=None):
    """Queue one request for ``key`` (``props``: this work's proposals of the key)."""
    paths.ensure()
    at = _iso()
    rid = "q-" + _sha(key, at, work or "")
    first = props[0]
    req = {"id": rid, "kind": first.get("kind", "edge"), "key": key, "library": first["library"], "verb": first["verb"],
           "from_category": first["from_category"], "to_category": first["to_category"],
           "examples": [{k: p.get(k) for k in ("quote", "doc_id", "raw_path", "item", "from",
                                                 "to", "section", "why") if k in p}
                        for p in props[:EXAMPLES_PER_REQUEST]],
           "seen": counts or {"relations": 0, "documents": 0},
           "why": why, "previous_ruling": (previous or {}).get("id"),
           "previous": {k: (previous or {}).get(k) for k in ("ruling", "type", "reasoning")}
           if previous else None,
           "requested_at": at, "requested_by": str(work) if work else None}
    kblib.write_json(paths.requests / f"{rid}.json", req)
    return req


def answered(paths, rid):
    return (paths.responses / f"{rid}.json").is_file()


# ------------------------------------------------------------------ ingest: collect

def cmd_collect(args, client):
    work = Path(args.work)
    paths = Paths(args.kb, args.ontology_dir)
    contract = Contract(client, args.vocab)
    props, files, problems = scan_proposals(work, contract, client)
    props += scan_type_proposals(work, files)
    summary = {"cmd": "collect", "work": str(work), "proposals": len(props),
               "problems": problems}
    if not props:
        kblib.write_json(work / "proposals.json", {"work": str(work), "proposals": [],
                                                   "requests": [], "problems": problems})
        return _emit(summary, kblib.EXIT_VACUOUS)
    paths.ensure()
    summary["tally_new"] = tally_add(paths, props)
    counts = tally_counts(tally_rows(paths))
    rows = load_rulings(paths, None)
    eff = effective(rows)
    run = arbiter_state(paths).get("run")
    waiting = queued(paths)
    by_key = {}
    for p in props:
        by_key.setdefault(p["key"], []).append(p)
    requests, reused, known = [], [], 0
    for key, ps in sorted(by_key.items()):
        why = needs_asking(eff.get(key), counts.get(key), paths.hold, run)
        for p in ps:
            p["ruling_id"] = (eff.get(key) or {}).get("id")
            p["ask"] = why
        if why is None:
            known += len(ps)
            continue
        if key in waiting:
            reused.append(waiting[key]["id"])
            for p in ps:
                p["request"] = waiting[key]["id"]
            continue
        req = make_request(paths, key, ps, counts.get(key), why, eff.get(key), work)
        requests.append(req["id"])
        for p in ps:
            p["request"] = req["id"]
    report = {"work": str(work), "at": _iso(), "proposals": props,
              "requests": requests + reused, "new_requests": requests,
              "problems": problems}
    kblib.write_json(work / "proposals.json", report)
    summary.update(keys=len(by_key), remembered=known, new_requests=len(requests),
                   waiting_on_existing=len(reused), arbiter_alive=arbiter_alive(paths),
                   out=str(work / "proposals.json"))
    return _emit(summary, kblib.EXIT_OK)


# ------------------------------------------------------------------ ingest: apply

def decide(prop, ruling, vocab, provisional):
    """``(action, type, flip)`` for one proposal under its ruling. ``vocab``: the library's
    declared types (None = unknown); ``provisional``: types created by ruling."""
    if ruling is None:
        return ("pending", None, False)
    kind = ruling.get("ruling")
    t = ruling.get("type")
    flip = bool(ruling.get("flip"))
    if kind == "map" and t:
        in_contract = vocab is None and t not in provisional or (vocab is not None and t in vocab)
        return ("map" if in_contract else "provisional", t, flip)
    if kind == "create" and t:
        if vocab is not None and t in vocab:       # the type entered the contract since
            return ("map", t, flip)
        return ("provisional", t, flip)
    return (kind if kind in ("hold", "unsure") else "pending", None, False)


def map_pair_status(contract, rows, library, etype, from_cat, to_cat, flip=False):
    """D7 (3a b.9, 5a-2): does ``etype`` allow the edge ``from_cat -> to_cat`` (the ends
    swapped when ``flip``) in ``library``'s contract? kb_vocab's ``pair_status``: ``"ok"``,
    ``"unconstrained"``, ``"unknown"`` (only under a subtype) or ``"no"``; None when it cannot
    be told (contract unreadable, or an end that is not a category of this library: a
    cross-library end is the validator's, through aligned categories). A type created by
    ruling and not yet in the contract is checked against the pairs of its ruling."""
    m, e = contract.manifest(library), contract.edges(library)
    if m is None and e is None:
        return None
    edges = dict(e or {})
    for r in rows or []:
        t = r.get("type")
        if r.get("ruling") == "create" and r.get("library") == library and t \
                and t not in edges and r.get("pairs"):
            edges[t] = {"pairs": r["pairs"], "direction": r.get("direction") or "directed"}
    v = kb_vocab.Vocab(library, m or {}, edges)
    a, b = (to_cat, from_cat) if flip else (from_cat, to_cat)
    if not a or not b or (v.categories and (a not in v.categories or b not in v.categories)):
        return None
    if etype not in v.types:
        return None
    return v.pair_status(etype, (a, None), (b, None))


def wait_for(paths, rids, timeout, poll=2.0, sleep=time.sleep, clock=time.monotonic):
    """Wait until every request in ``rids`` has a response, at most ``timeout`` seconds,
    and only while the arbiter is alive. Returns the ids still unanswered."""
    left = [r for r in rids if not answered(paths, r)]
    if not left or timeout <= 0:
        return left
    end = clock() + timeout
    while left and clock() < end and arbiter_alive(paths):
        sleep(poll)
        left = [r for r in left if not answered(paths, r)]
    return left


def _flag_text(r):
    ex = (r.get("examples") or [{}])[0]
    cands = ", ".join(map(str, r.get("candidates") or [])) or "none named"
    return _one_line(
        f"[{r['id']}] Relation '{r.get('verb')}' ({r.get('from_category')} → "
        f"{r.get('to_category')}) needs an operator ruling. Quote: "
        f"\"{_one_line(ex.get('quote') or '', 240)}\". Candidates: {cands}. Arbiter: "
        f"{_one_line(r.get('reasoning') or '', 300)}", 900)


def _flags_open(client, rid):
    if client is None:
        return False
    try:
        rows = client.flags(FLAG_KIND)
    except (kbapi.KbapiError, NotImplementedError):
        return False
    return any(f"[{rid}]" in (f.get("text") or "") and not f.get("resolved_at") for f in rows)


def cmd_apply(args, client):
    work = Path(args.work)
    paths = Paths(args.kb, args.ontology_dir)
    contract = Contract(client, args.vocab)
    before = kblib.read_json(work / "proposals.json", default={}) or {}
    rids = list(before.get("requests") or [])
    timeout = paths.timeout_s if args.timeout is None else args.timeout
    alive = arbiter_alive(paths)
    unanswered = wait_for(paths, rids, timeout if alive else 0)
    props, files, problems = scan_proposals(work, contract, client)
    types = scan_type_proposals(work, files)
    summary = {"cmd": "apply", "work": str(work), "proposals": len(props),
               "arbiter_alive": alive, "unanswered": unanswered}
    if not props and not types:
        summary["changed_items"] = []
        return _emit(summary, kblib.EXIT_VACUOUS)
    rows = load_rulings(paths)
    eff = effective(rows)
    results, changed, flags = [], set(), []
    stats = {"map": 0, "provisional": 0, "hold": 0, "unsure": 0, "pending": 0,
             "flip_blocked": 0, "pair_blocked": 0}
    by_path = {}
    for p in props:
        ruling = eff.get(p["key"])           # a hold being re-asked stays a hold meanwhile
        vocab = contract.vocabulary_names(p["library"])
        kind, etype, flip = decide(p, ruling, set(vocab) if vocab else None,
                                   set(created_types(rows, p["library"])))
        res = {k: p[k] for k in ("item", "index", "verb", "key", "from", "to",
                                 "from_category", "to_category")}
        res.update(action=kind, ruling_id=(ruling or {}).get("id"), type=etype, flip=flip)
        if kind in ("map", "provisional") and flip:
            new_from_lib = p.get("to_library")
            if new_from_lib != p["library"]:
                res["action"] = "flip_blocked"
                res["why"] = (f"the flipped edge would start at {p['to']!r}, which is not an "
                              f"atom of {p['library']} (down-only edges; ops-spec §4.5b)")
                stats["flip_blocked"] += 1
                results.append(res)
                continue
        if kind in ("map", "provisional") and map_pair_status(
                contract, rows, p["library"], etype, p.get("from_category"),
                p.get("to_category"), flip) == "no":
            res["action"] = "pair_blocked"
            res["why"] = (f"{etype} does not allow {p.get('from_category')} -> "
                          f"{p.get('to_category')}" + (" (flipped)" if flip else "")
                          + " in the contract's pairs: the edge keeps its proposed: rule")
            stats["pair_blocked"] += 1
            results.append(res)
            continue
        if kind in ("map", "provisional"):
            by_path.setdefault(Path(p["file"]), []).append((p, kind, etype, flip))
        stats[kind if kind in stats else "pending"] += 1
        results.append(res)
        if kind == "unsure" and not args.no_flags and ruling is not None:
            flags.append((p, ruling))
    # entry types: a map drops the op (an existing type holds it); the rest keep their flag
    type_eff = effective(load_rulings(paths, "type"))
    type_stats = {"map": 0, "create": 0, "hold": 0, "unsure": 0, "pending": 0}
    drops, type_results = {}, []
    for p in types:
        ruling = type_eff.get(p["key"])
        kind = (ruling or {}).get("ruling") or "pending"
        cats = contract.categories(p["library"])["categories"]
        if kind == "create" and (ruling or {}).get("type") in cats:
            kind = "map"                        # the type entered the contract since
        type_stats[kind] += 1
        type_results.append({"item": p["item"], "key": p["key"], "proposed_type": p["verb"],
                             "nearest": p["from_category"], "section": p["section"],
                             "action": kind, "type": (ruling or {}).get("type"),
                             "ruling_id": (ruling or {}).get("id")})
        if kind == "map":
            drops.setdefault(Path(p["file"]), []).append(p["index"])
    # what the arbiter could not decide, of both kinds, for the operator
    escalate, asked = [], set()
    both = effective(load_rulings(paths, None))
    for p in props + types:
        ruling = both.get(p["key"])
        if (ruling or {}).get("ruling") != "unsure" or ruling["id"] in asked:
            continue
        asked.add(ruling["id"])
        escalate.append({"ruling_id": ruling["id"], "kind": p.get("kind", "edge"),
                         "library": p["library"], "name": p["verb"],
                         "from": p.get("from_category"), "to": p.get("to_category"),
                         "quote": p.get("quote"), "candidates": ruling.get("candidates") or [],
                         "reasoning": ruling.get("reasoning"), "item": p["item"]})
    # rewrite
    for path, edits in by_path.items():
        data = files[path]
        ops = data["ops"]
        for p, kind, etype, flip in edits:
            op = ops[p["index"]]
            props_ = dict(op.get("props") or {})
            if flip:
                op["from"], op["to"] = op["to"], op["from"]
            if kind == "map":
                op["type"] = etype
                props_.pop("rule", None)
            else:
                prov = contract.prefixes(p["library"])[1]
                props_["rule"] = f"{prov}{etype}"
            op["props"] = props_
        changed.add(path)
    # ontology-review flags: one per unsure ruling, on the first item that carries it
    raised = []
    seen_rids = set()
    for path, data in files.items():
        for op in data.get("ops") or []:
            if op.get("op") == "raise_flag" and op.get("kind") == FLAG_KIND:
                m = re.match(r"^\[(r-[0-9a-f]+)\]", op.get("text") or "")
                if m:
                    seen_rids.add(m.group(1))
    for p, ruling in sorted(flags, key=lambda x: (x[0]["item"], x[0]["index"])):
        rid = ruling["id"]
        if rid in seen_rids or _flags_open(client, rid):
            seen_rids.add(rid)
            continue
        seen_rids.add(rid)
        path = Path(p["file"])
        data = files[path]
        atoms = [p["from"]] if p.get("from_library") == p["library"] else []
        op = {"op": "raise_flag", "kind": FLAG_KIND, "text": _flag_text(ruling),
              "documents": [data["doc_id"]]}
        if atoms:
            op["atoms"] = atoms
        data["ops"].append(op)
        changed.add(path)
        raised.append({"ruling": rid, "item": p["item"]})
    for path, indexes in drops.items():     # last, so the indexes above stay true
        ops = files[path]["ops"]
        for i in sorted(indexes, reverse=True):
            del ops[i]
        changed.add(path)
    written = []
    if not args.dry_run:
        pre = work / "proposals" / "pre"
        for path in sorted(changed):
            backup = pre / path.name
            if not backup.exists():
                backup.parent.mkdir(parents=True, exist_ok=True)
                backup.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
            kblib.write_json(path, files[path])
            written.append(item_of(path))
    report = dict(before, applied_at=_iso(), results=results, stats=stats, flags=raised,
                  type_results=type_results, type_stats=type_stats, escalate=escalate,
                  unanswered=unanswered, changed_items=sorted(item_of(p) for p in changed),
                  dry_run=bool(args.dry_run), problems=problems)
    if not args.dry_run:
        kblib.write_json(work / "proposals.json", report)
    summary.update(type_stats=type_stats, escalate=escalate)
    summary.update(stats=stats, flags=len(raised), changed_items=report["changed_items"],
                   restage=bool(changed) and not args.dry_run, dry_run=bool(args.dry_run))
    return _emit(summary, kblib.EXIT_OK)


# ------------------------------------------------------------------ arbiter side

def cmd_start(args, client):
    paths = Paths(args.kb, args.ontology_dir).ensure()
    requeued = []
    for p in sorted(paths.claimed.glob("*.json")):
        os.replace(p, paths.requests / p.name)
        requeued.append(p.stem)
    run = "arb-" + _utc_now().strftime("%Y%m%dT%H%M%S.%fZ")
    st = {"run": run, "started_at": _iso(), "heartbeat_at": _iso(), "state": "idle",
          "max_creates": args.max_creates or paths.max_creates, "pid": os.getppid()}
    kblib.write_json(paths.arbiter, st)
    rows = load_rulings(paths)
    by = {}
    for r in rows:
        by[r.get("ruling")] = by.get(r.get("ruling"), 0) + 1
    return _emit({"cmd": "start", "run": run, "rulings": len(rows), "by_ruling": by,
                  "pending": len(list(paths.requests.glob("*.json"))), "requeued": requeued,
                  "max_creates": st["max_creates"], "state_dir": str(paths.dir)},
                 kblib.EXIT_OK)


def _pending(paths):
    reqs = []
    for p in paths.requests.glob("*.json"):
        r = _read(p)
        if isinstance(r, dict):
            reqs.append((r.get("requested_at") or "", p.name, p))
    return [p for _, _, p in sorted(reqs)]


def cmd_wait(args, client, sleep=time.sleep, clock=time.monotonic):
    paths = Paths(args.kb, args.ontology_dir).ensure()
    end = clock() + args.timeout
    while True:
        st = heartbeat(paths) if arbiter_state(paths) else {}
        if st.get("state") == "stopped":
            return _emit({"cmd": "wait", "stopped": True}, kblib.EXIT_STOP)
        pend = _pending(paths)
        if pend:
            return _emit({"cmd": "wait", "pending": len(pend)}, kblib.EXIT_OK)
        if clock() >= end:
            return _emit({"cmd": "wait", "pending": 0, "timed_out": True}, kblib.EXIT_VACUOUS)
        sleep(args.poll)


def creates_used(rows, run):
    return sum(1 for r in rows if r.get("ruling") == "create" and run
               and r.get("arbiter_run") == run)


def build_type_packet(paths, req, contract):
    lib = req["library"]
    st = arbiter_state(paths)
    limit = int(st.get("max_creates") or paths.max_creates)
    used = creates_used(load_rulings(paths, None), st.get("run"))
    cats = contract.categories(lib)
    rows = load_rulings(paths, "type")
    provisional = [r for r in rows if r.get("ruling") == "create" and r.get("library") == lib
                   and r.get("type") not in cats["categories"]]
    return {
        "request": req, "library": lib, "categories": cats,
        "vocabulary_readable": bool(cats["categories"]),
        "type_recogniser": (contract.manifest(lib) or {}).get("type_recogniser"),
        "provisional_types": [{k: r.get(k) for k in ("type", "definition", "nearest", "id")}
                              for r in provisional],
        "rulings": [{k: r.get(k) for k in ("id", "at", "library", "verb", "ruling", "type",
                                           "reasoning", "nearest", "source")} for r in rows],
        "creates": {"used": used, "limit": limit, "left": max(0, limit - used)},
        "hold_threshold": paths.hold,
    }


def build_packet(paths, req, contract):
    if req.get("kind") == "type":
        return build_type_packet(paths, req, contract)
    lib = req["library"]
    rows = load_rulings(paths)
    st = arbiter_state(paths)
    run = st.get("run")
    limit = int(st.get("max_creates") or paths.max_creates)
    used = creates_used(load_rulings(paths, None), run)
    vocab_names = contract.vocabulary_names(lib) or []
    provisional = [r for r in rows if r.get("ruling") == "create" and r.get("library") == lib
                   and r.get("type") not in vocab_names]
    return {
        "request": req, "library": lib,
        "vocabulary": contract.vocabulary(lib),
        "vocabulary_readable": bool(vocab_names),
        "provisional_types": [{k: r.get(k) for k in (
            "type", "definition", "direction", "reads_as", "inverse_reads_as", "pairs",
            "role", "id")} for r in provisional],
        "categories": contract.categories(lib),
        "rulings": [{k: r.get(k) for k in (
            "id", "at", "library", "verb", "from_category", "to_category", "ruling", "type",
            "flip", "reasoning", "nearest", "source")} for r in rows],
        "creates": {"used": used, "limit": limit, "left": max(0, limit - used)},
        "hold_threshold": paths.hold,
    }


def cmd_next(args, client):
    paths = Paths(args.kb, args.ontology_dir).ensure()
    for p in _pending(paths):
        dest = paths.claimed / p.name
        try:
            os.replace(p, dest)
        except FileNotFoundError:
            continue                       # another arbiter took it (there should be none)
        req = _read(dest)
        packet = build_packet(paths, req, Contract(client, args.vocab))
        pk = paths.packets / p.name
        kblib.write_json(pk, packet)
        heartbeat(paths, state="busy", request=req["id"])
        return _emit({"cmd": "next", "request": req["id"], "packet": str(pk),
                      "library": req["library"], "verb": req["verb"],
                      "pair": f"{req['from_category']} -> {req['to_category']}",
                      "creates_left": packet["creates"]["left"]}, kblib.EXIT_OK)
    return _emit({"cmd": "next", "request": None}, kblib.EXIT_VACUOUS)


def validate_type_ruling(r, packet):
    """``validate_ruling`` for an entry-type request."""
    errs = []
    kind = r.get("ruling")
    if not isinstance(r.get("reasoning"), str) or not r["reasoning"].strip():
        errs.append("reasoning is required")
    cats = packet.get("categories", {}).get("categories") or []
    prov = [v["type"] for v in packet.get("provisional_types") or []]
    t = r.get("type")
    if kind == "map" and t not in cats + prov:
        errs.append(f"map: type {t!r} is not an entry type of {packet['library']}")
    if kind == "create":
        if not isinstance(t, str) or V.type_slug(t) != t:
            errs.append("create: type must be a lower-case hyphenated name")
        elif t in cats or t in prov:
            errs.append(f"create: {t!r} already exists; rule map")
        if r.get("nearest") not in cats:
            errs.append("create: nearest must name an existing entry type")
        for f in ("why_not_nearest", "definition"):
            if not isinstance(r.get(f), str) or not r[f].strip():
                errs.append(f"create: {f} is required")
    if kind == "unsure" and r.get("candidates") is not None and not isinstance(
            r.get("candidates"), list):
        errs.append("unsure: candidates must be a list")
    return errs


def _cat(name):
    return str(name).split(":", 1)[0]


def validate_ruling(r, packet):
    """Errors in an arbiter ruling against its packet (empty = valid)."""
    errs = []
    if not isinstance(r, dict):
        return ["the ruling is not a JSON object"]
    kind = r.get("ruling")
    if kind not in RULINGS:
        return [f"ruling must be one of {list(RULINGS)}"]
    if packet["request"].get("kind") == "type":
        return validate_type_ruling(r, packet)
    if not isinstance(r.get("reasoning"), str) or not r["reasoning"].strip():
        errs.append("reasoning is required")
    req = packet["request"]
    vocab = [v["name"] for v in packet.get("vocabulary") or []]
    prov = [v["type"] for v in packet.get("provisional_types") or []]
    cats = set(packet.get("categories", {}).get("categories") or [])
    if "flip" in r and not isinstance(r["flip"], bool):
        errs.append("flip must be true or false")
    if kind == "map":
        if r.get("type") not in vocab + prov:
            errs.append(f"map: type {r.get('type')!r} is not a declared or provisional type of "
                        f"{packet['library']}")
    if kind == "create":
        t = r.get("type")
        if not isinstance(t, str) or not TYPE_RE.match(t):
            errs.append("create: type must be lower_snake, 2-41 characters")
        elif t in vocab:
            errs.append(f"create: {t!r} already exists; rule map")
        elif t in prov:
            errs.append(f"create: {t!r} was created earlier; rule map to it")
        if r.get("nearest") not in vocab:
            errs.append("create: nearest must name an existing type")
        for f in ("why_not_nearest", "definition", "reads_as"):
            if not isinstance(r.get(f), str) or not r[f].strip():
                errs.append(f"create: {f} is required")
        if r.get("direction") not in DIRECTIONS:
            errs.append(f"create: direction must be one of {list(DIRECTIONS)}")
        if r.get("direction") == "directed" and not (
                isinstance(r.get("inverse_reads_as"), str) and r["inverse_reads_as"].strip()):
            errs.append("create: inverse_reads_as is required for a directed type")
        if r.get("role") is not None and r.get("role") not in EDGE_ROLES:
            errs.append(f"create: role must be one of {list(EDGE_ROLES)}")
        pairs = r.get("pairs")
        if not isinstance(pairs, list) or not pairs:
            errs.append("create: pairs must list the allowed category pairs")
        else:
            covered = False
            want = (req.get("to_category"), req.get("from_category")) if r.get("flip") \
                else (req.get("from_category"), req.get("to_category"))
            for pr in pairs:
                if not (isinstance(pr, dict) and isinstance(pr.get("from"), str)
                        and isinstance(pr.get("to"), list) and pr["to"]
                        and all(isinstance(x, str) for x in pr["to"])):
                    errs.append(f"create: bad pair {pr!r}; expected {{from: cat, to: [cats]}}")
                    continue
                for c in [pr["from"]] + pr["to"]:
                    if cats and _cat(c) not in cats:
                        errs.append(f"create: {c!r} is not a category of {packet['library']}: "
                                    "a new category is never created; rule unsure")
                if _cat(pr["from"]) == want[0] and want[1] in [_cat(x) for x in pr["to"]]:
                    covered = True
            if not covered and not any(e.startswith("create: bad pair") for e in errs):
                errs.append(f"create: pairs do not cover the proposal's own pair {want}")
    if kind == "unsure" and r.get("candidates") is not None and not isinstance(
            r.get("candidates"), list):
        errs.append("unsure: candidates must be a list")
    return errs


RULING_KEYS = ("type", "flip", "nearest", "why_not_nearest", "definition", "direction",
               "reads_as", "inverse_reads_as", "pairs", "role", "candidates", "test")


def cmd_answer(args, client):
    paths = Paths(args.kb, args.ontology_dir).ensure()
    claimed = paths.claimed / f"{args.request}.json"
    req = _read(claimed)
    summary = {"cmd": "answer", "request": args.request}
    if not isinstance(req, dict):
        summary["error"] = f"request {args.request!r} is not claimed (run next first)"
        return _emit(summary, kblib.EXIT_FAIL)
    packet = _read(paths.packets / f"{args.request}.json") or \
        build_packet(paths, req, Contract(client, args.vocab))
    if args.fallback_unsure:
        ruling = {"ruling": "unsure", "reasoning": f"no valid ruling: {args.fallback_unsure}",
                  "candidates": []}
    else:
        src = Path(args.ruling)
        try:
            text = sys.stdin.read() if args.ruling == "-" else src.read_text(encoding="utf-8")
            ruling = json.loads(_strip_fence(text))
        except (OSError, ValueError) as e:
            summary["error"] = f"cannot read the ruling: {e}"
            return _emit(summary, kblib.EXIT_FAIL)
    errs = validate_ruling(ruling, packet)
    rows = load_rulings(paths, None)
    is_type = req.get("kind") == "type"
    if not errs and not is_type and ruling.get("ruling") == "map":
        st_pair = map_pair_status(Contract(client, args.vocab), rows, req["library"],
                                  ruling.get("type"), req.get("from_category"),
                                  req.get("to_category"), bool(ruling.get("flip")))
        if st_pair == "no":
            a, b = req.get("from_category"), req.get("to_category")
            if ruling.get("flip"):
                a, b = b, a
            errs.append(f"map: {ruling.get('type')!r} does not allow {a} -> {b} (its contract "
                        f"pairs); map to a type whose pairs cover it, flip, create or hold")
    if errs:
        summary["errors"] = errs
        return _emit(summary, kblib.EXIT_FAIL)
    st = arbiter_state(paths)
    run = st.get("run")
    limit = int(st.get("max_creates") or paths.max_creates)
    capped = False
    if ruling["ruling"] == "create" and creates_used(rows, run) >= limit:
        proposed = {k: ruling.get(k) for k in RULING_KEYS if k in ruling}
        ruling = {"ruling": "hold", "capped": True, "proposed_create": proposed,
                  "reasoning": f"create cap of {limit} per arbiter run reached; "
                               f"held: {ruling['reasoning']}"}
        capped = True
    row = {"key": req["key"], "library": req["library"], "verb": req["verb"],
           "from_category": req["from_category"], "to_category": req["to_category"],
           "ruling": ruling["ruling"], "reasoning": ruling["reasoning"].strip(),
           "source": "arbiter", "arbiter_run": run, "request": req["id"],
           "seen": req.get("seen"), "examples": req.get("examples"),
           "quote": ((req.get("examples") or [{}])[0]).get("quote")}
    if is_type:
        row["kind"] = "type"
    for k in RULING_KEYS + ("capped", "proposed_create"):
        if k in ruling:
            row[k] = ruling[k]
    if row["ruling"] == "create" and not is_type:
        row.setdefault("role", "generic")
        row.setdefault("flip", False)
    row = record_ruling(paths, row)
    kblib.write_json(paths.responses / f"{req['id']}.json",
                     {"request": req["id"], "ruling_id": row["id"], "ruling": row["ruling"],
                      "type": row.get("type"), "at": row["at"]})
    claimed.unlink()
    heartbeat(paths, state="idle", request=None)
    summary.update(ruling_id=row["id"], ruling=row["ruling"], type=row.get("type"),
                   capped=capped, operator_review=row["ruling"] == "unsure")
    return _emit(summary, kblib.EXIT_OK)


def _strip_fence(text):
    t = text.strip()
    m = re.match(r"^```(?:json)?\s*(.*?)\s*```$", t, re.S)
    return m.group(1) if m else t


def cmd_stop(args, client):
    paths = Paths(args.kb, args.ontology_dir)
    st = heartbeat(paths, state="stopped") if arbiter_state(paths) else {}
    return _emit({"cmd": "stop", "run": st.get("run")}, kblib.EXIT_OK)


def cmd_status(args, client):
    paths = Paths(args.kb, args.ontology_dir)
    rows = load_rulings(paths)
    st = arbiter_state(paths)
    by = {}
    for r in rows:
        by[r.get("ruling")] = by.get(r.get("ruling"), 0) + 1
    n = lambda d: len(list(d.glob("*.json"))) if d.is_dir() else 0  # noqa: E731
    return _emit({"cmd": "status", "state_dir": str(paths.dir), "rulings": len(rows),
                  "by_ruling": by, "arbiter": {k: st.get(k) for k in (
                      "run", "state", "heartbeat_at", "max_creates")},
                  "arbiter_alive": arbiter_alive(paths), "requests": n(paths.requests),
                  "claimed": n(paths.claimed),
                  "creates_used_this_run": creates_used(rows, st.get("run"))}, kblib.EXIT_OK)


# ------------------------------------------------------------------ operator rulings

def cmd_rule(args, client):
    paths = Paths(args.kb, args.ontology_dir)
    is_type = args.kind == "type"
    if not is_type and not (args.from_category and args.to_category):
        return _emit({"cmd": "rule", "error": "a relation ruling needs --from and --to"},
                     kblib.EXIT_FAIL)
    key = type_key(args.library, args.verb) if is_type else \
        key_of(args.library, args.verb, args.from_category, args.to_category)
    row = {"key": key, "library": args.library,
           "verb": V.type_slug(args.verb) if is_type else norm_verb(args.verb),
           "from_category": args.from_category, "to_category": args.to_category,
           "ruling": args.ruling, "reasoning": args.reason, "source": "operator"}
    if is_type:
        row["kind"] = "type"
    if args.type:
        row["type"] = args.type
    if args.flip:
        row["flip"] = True
    if args.details:
        extra = kblib.read_json(args.details) if Path(args.details).is_file() \
            else json.loads(args.details)
        for k in RULING_KEYS:
            if k in extra:
                row[k] = extra[k]
    if args.ruling in ("map", "create") and not row.get("type"):
        return _emit({"cmd": "rule", "error": f"{args.ruling} needs --type"}, kblib.EXIT_FAIL)
    row = record_ruling(paths, row)
    return _emit({"cmd": "rule", "ruling_id": row["id"], "key": key, "ruling": row["ruling"]},
                 kblib.EXIT_OK)


# ------------------------------------------------------------------ report

def ruling_report(paths, library, since=None):
    rows = [r for r in load_rulings(paths) if r.get("library") == library
            and (since is None or str(r.get("at") or "") >= since)]
    eff = {k: r for k, r in effective(rows).items()}
    counts = tally_counts([t for t in tally_rows(paths)
                           if str(t.get("key", "")).startswith(f"{library}|")])
    by = {k: [] for k in RULINGS}
    for r in eff.values():
        by[r["ruling"]].append(r)
    pending = [q for q in queued(paths).values()
               if q.get("library") == library and q.get("kind", "edge") == "edge"]
    types = [r for r in effective(load_rulings(paths, "type")).values()
             if r.get("library") == library
             and (since is None or str(r.get("at") or "") >= since)]
    return {"entry_types": [{k: r.get(k) for k in ("id", "verb", "ruling", "type",
                                                  "definition", "reasoning")} for r in types],
            "library": library, "at": _iso(), "since": since, "rulings": len(rows),
            "keys": len(eff),
            "counts": {k: len(v) for k, v in by.items()},
            "created": [{k: r.get(k) for k in ("id", "type", "definition", "direction",
                                               "reads_as", "inverse_reads_as", "pairs",
                                               "role", "nearest", "why_not_nearest", "verb",
                                               "from_category", "to_category", "source")}
                        for r in by["create"]],
            "mapped": [{k: r.get(k) for k in ("id", "verb", "from_category", "to_category",
                                              "type", "flip", "source")} for r in by["map"]],
            "held": [dict({k: r.get(k) for k in ("id", "verb", "from_category", "to_category",
                                                 "capped", "reasoning")},
                          seen=counts.get(r["key"], {})) for r in by["hold"]],
            "unsure": [{k: r.get(k) for k in ("id", "verb", "from_category", "to_category",
                                              "candidates", "reasoning")}
                       for r in by["unsure"]],
            "pending_requests": [{k: q.get(k) for k in ("id", "verb", "from_category",
                                                        "to_category", "requested_at")}
                                 for q in pending],
            "proposals_seen": {"relations": sum(c["relations"] for c in counts.values()),
                               "keys": len(counts)}}


def report_md(rep):
    c = rep["counts"]
    out = [f"# Ruling report: {rep['library']}", "",
           f"Written {rep['at']}. {rep['keys']} verb-and-pair keys ruled on "
           f"({rep['rulings']} rulings); {rep['proposals_seen']['relations']} proposals seen.",
           "", "| Ruling | Keys |", "|---|---|"]
    out += [f"| {k} | {c.get(k, 0)} |" for k in RULINGS]
    out += ["", "## Types created", ""]
    out += [f"- `{r['type']}` ({r['direction']}): {r['definition']} Reads \"{r['reads_as']}\" / "
            f"\"{r.get('inverse_reads_as') or '—'}\". From `{r['verb']}` ({r['from_category']} "
            f"→ {r['to_category']}). Nearest `{r['nearest']}`: {r['why_not_nearest']} "
            f"[{r['id']}, {r['source']}]" for r in rep["created"]] or ["None."]
    out += ["", "## Mapped", ""]
    out += [f"- `{r['verb']}` ({r['from_category']} → {r['to_category']}) → `{r['type']}`"
            f"{' flipped' if r.get('flip') else ''} [{r['id']}]" for r in rep["mapped"]] \
        or ["None."]
    out += ["", "## Held", ""]
    out += [f"- `{r['verb']}` ({r['from_category']} → {r['to_category']}): seen "
            f"{r['seen'].get('relations', 0)} in {r['seen'].get('documents', 0)} documents"
            f"{' (create cap)' if r.get('capped') else ''} [{r['id']}]" for r in rep["held"]] \
        or ["None."]
    out += ["", "## Sent to the operator list", ""]
    out += [f"- `{r['verb']}` ({r['from_category']} → {r['to_category']}): "
            f"{_one_line(r.get('reasoning'), 200)} [{r['id']}]" for r in rep["unsure"]] \
        or ["None."]
    out += ["", "## Requests not yet answered", ""]
    out += [f"- `{q['verb']}` ({q['from_category']} → {q['to_category']}) since "
            f"{q['requested_at']} [{q['id']}]" for q in rep["pending_requests"]] or ["None."]
    out += ["", "## Entry types", ""]
    out += [f"- `{r['verb']}`: {r['ruling']}" + (f" `{r['type']}`" if r.get("type") else "")
            + f". {_one_line(r.get('reasoning'), 200)} [{r['id']}]"
            for r in rep.get("entry_types") or []] or ["None."]
    return "\n".join(out) + "\n"


def write_report(paths, library, out=None, since=None):
    rep = ruling_report(paths, library, since)
    stem = Path(out) if out else paths.reports / f"{library}-{kblib.today()}"
    stem = stem.with_suffix("") if stem.suffix in (".md", ".json") else stem
    stem.parent.mkdir(parents=True, exist_ok=True)
    md, js = stem.with_suffix(".md"), stem.with_suffix(".json")
    md.write_text(report_md(rep), encoding="utf-8")
    kblib.write_json(js, rep)
    return rep, md, js


def cmd_report(args, client):
    paths = Paths(args.kb, args.ontology_dir)
    rep, md, js = write_report(paths, args.library, args.out, args.since)
    return _emit({"cmd": "report", "library": args.library, "counts": rep["counts"],
                  "created": [r["type"] for r in rep["created"]], "md": str(md),
                  "json": str(js)}, kblib.EXIT_OK)


# ------------------------------------------------------------------ main

def _emit(summary, code):
    summary["exit"] = code
    kblib.emit_summary(summary)
    return code


def _parser():
    ap = argparse.ArgumentParser(description="Relation rulings: store, queue, ingest step.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--kb", help="Knowledge Base kb dir (default kblib.kb_dir())")
        p.add_argument("--ontology-dir", help="state dir (default config ontology_dir, else "
                                              "<kb>/_state/ontology)")
        p.add_argument("--backend", choices=kbapi.BACKENDS)
        p.add_argument("--vocab", help="offline contract parts {library: {manifest, edges}} "
                                       "(tests, dry runs)")

    p = sub.add_parser("collect")
    p.add_argument("--work", required=True)
    common(p)
    p = sub.add_parser("apply")
    p.add_argument("--work", required=True)
    p.add_argument("--timeout", type=int, help="seconds to wait for the arbiter "
                                              "(default config arbiter_timeout_s, else 300)")
    p.add_argument("--no-flags", action="store_true",
                   help="do not add ontology-review flags (a server that refuses the kind)")
    p.add_argument("--dry-run", action="store_true")
    common(p)
    p = sub.add_parser("start")
    p.add_argument("--max-creates", type=int)
    common(p)
    p = sub.add_parser("wait")
    p.add_argument("--timeout", type=float, default=7000)
    p.add_argument("--poll", type=float, default=5)
    common(p)
    p = sub.add_parser("next")
    common(p)
    p = sub.add_parser("answer")
    p.add_argument("--request", required=True)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--ruling", help="the agent's ruling JSON (a file, or - for stdin)")
    g.add_argument("--fallback-unsure", metavar="WHY",
                   help="record unsure (the agent gave no valid ruling twice)")
    common(p)
    p = sub.add_parser("stop")
    common(p)
    p = sub.add_parser("status")
    common(p)
    p = sub.add_parser("rule")
    p.add_argument("--library", required=True)
    p.add_argument("--verb", required=True)
    p.add_argument("--kind", choices=("edge", "type"), default="edge",
                   help="type: a ruling on a proposed entry type (--verb names it)")
    p.add_argument("--from", dest="from_category")
    p.add_argument("--to", dest="to_category")
    p.add_argument("--ruling", choices=RULINGS, required=True)
    p.add_argument("--type")
    p.add_argument("--flip", action="store_true")
    p.add_argument("--details", help="JSON (or a file) with create fields: definition, "
                                     "direction, reads_as, inverse_reads_as, pairs, role, "
                                     "nearest, why_not_nearest")
    p.add_argument("--reason", required=True)
    common(p)
    p = sub.add_parser("report")
    p.add_argument("--library", required=True)
    p.add_argument("--since", help="only rulings at or after this ISO time")
    p.add_argument("--out", help="report path stem (default <ontology dir>/reports/"
                                 "<library>-<date>)")
    common(p)
    return ap


COMMANDS = {"collect": cmd_collect, "apply": cmd_apply, "start": cmd_start,
            "wait": cmd_wait, "next": cmd_next, "answer": cmd_answer, "stop": cmd_stop,
            "status": cmd_status, "rule": cmd_rule, "report": cmd_report}
NEEDS_CLIENT = ("collect", "apply")


@kblib.stops_on_config_error
def main(argv=None, client=None):
    args = _parser().parse_args(argv)
    if args.cmd in NEEDS_CLIENT and args.work:
        kblib.pin_kb_from_work(args.work)
    if client is None and args.cmd in NEEDS_CLIENT and not args.vocab:
        try:
            if argv is None:
                kbapi.reexec_if_needed(args.backend)
            client = kbapi.connect(backend=args.backend)
        except (kbapi.KbapiError, kblib.KblibError, NotImplementedError) as e:
            client = None
            sys.stderr.write(f"kb_rulings: no graph client ({e}); categories come from refs "
                             "only and no flag is checked live\n")
    try:
        return COMMANDS[args.cmd](args, client)
    except RulingError as e:
        return _emit({"cmd": args.cmd, "error": str(e)}, kblib.EXIT_FAIL)


if __name__ == "__main__":
    sys.exit(main())
