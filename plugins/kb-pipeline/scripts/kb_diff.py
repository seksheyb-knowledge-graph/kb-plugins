#!/usr/bin/env python3
"""
kb_diff.py — a human-readable before/after of an op list, for kb-edit's
approval step and the ingest checkpoints. Reads the graph; writes only ``--out``.

    kb_diff.py --ops <file> --out <path.md> [--atom <uid>]… [--backend <name>]

``--ops`` is an ops file (``{…, "ops": [...]}``), a ``batch-ops.json`` from
``kb_batch.py assemble`` (same key), or a bare JSON list of ops.

For each op, in order, the target's current state (``get_atom``; an edge from
the ``neighbours`` of the atoms the op list names and of each ``--atom``: an
``update_edge`` / ``remove_edge`` names only the edge id) and the proposed change:
fields before → after, sections changed (unified diff per section), edges added,
retyped or removed, status and stage moves, entity changes, document links,
contradictions, ledger rows. Ops are replayed on a local copy, so a second op on
the same atom diffs against the first one's result, and refs created earlier in
the list are known. ``expected_rev`` is compared with the current rev (plus one
per earlier op on the same subject, assumption A4; a ``resolve_flag`` ``retract``
counts as one on the disputed atom when it restores its lifecycle); a mismatch
is flagged as stale. A ``resolve_flag`` whose ``flag_id`` is the ``ref`` of an
earlier ``mark_contradiction`` in the list resolves the Flag that op opens. Nothing
is staged.

Exit 0 every target found and current · 1 a target is missing or an
``expected_rev`` is stale (listed under "Problems") · 2 stop (config missing,
live backend not bound) · 3 nothing to diff (empty or unparseable file).
"""
import argparse
import copy
import difflib
import json
import re
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402
import kbapi  # noqa: E402


def _fmt(v, limit=300):
    s = json.dumps(v, ensure_ascii=False, sort_keys=True) if not isinstance(v, str) else repr(v)
    return s if len(s) <= limit else s[:limit] + "…"


def _alias_key(name):
    """resolve_alias's normalisation: case, punctuation and spacing ignored."""
    return re.sub(r"[^a-z0-9]+", " ", str(name or "").lower()).strip()


def _norm_heading(h):
    return str(h).lstrip("#").strip().casefold()


def _section_text(atom, heading):
    for h, t in atom.get("sections") or []:
        if _norm_heading(h) == _norm_heading(heading):
            return t
    return None


def _unified(before, after, label):
    lines = list(difflib.unified_diff((before or "").splitlines(), (after or "").splitlines(),
                                      fromfile=f"{label} (current)", tofile=f"{label} (proposed)",
                                      lineterm=""))
    if not lines:
        return ["_(text unchanged)_"]
    return ["```diff"] + lines + ["```"]


def _edge_id(op):
    """An edge op's edge id: ``id``, else ``edge_id`` (the write layer's name, which
    kb_validate_ops and kb_batch accept too; kb-pipeline 2.2.0)."""
    return op.get("id") or op.get("edge_id")


class Differ:
    def __init__(self, client, atoms=()):
        self.c = client
        self.extra_atoms = [a for a in atoms if isinstance(a, str)]
        self.atoms = {}       # uid -> working state or None (not found)
        self.created = set()
        self.edges = None     # id -> edge, built lazily
        self.edge_seed = set()
        self.problems = []
        self.reads = 0
        self.new_flags = {}   # mark_contradiction ref -> the Flag it opens (replayed)
        self._contra_types = None

    # -- lookups ------------------------------------------------------------

    def atom(self, uid):
        if not isinstance(uid, str):
            return None
        if uid not in self.atoms:
            try:
                self.atoms[uid] = copy.deepcopy(self.c.get_atom(uid))
                self.reads += 1
            except kbapi.NotFound:
                self.atoms[uid] = None
        return self.atoms[uid]

    def label(self, uid):
        a = self.atom(uid) if isinstance(uid, str) else None
        if a is None:
            return f"`{uid}`"
        title = (a.get("fields") or {}).get("title")
        return f"`{uid}` ({title})" if title else f"`{uid}`"

    def edge(self, eid):
        if self.edges is None:
            self.edges = {}
            for uid in sorted(self.edge_seed):
                if uid in self.created or self.atom(uid) is None:
                    continue
                try:
                    rows = self.c.neighbours(uid)
                except kbapi.NotFound:
                    continue
                for r in rows:
                    e = copy.deepcopy(r.get("edge") or {})
                    other = (r.get("atom") or {}).get("uid")
                    if r.get("direction") == "in":
                        e.setdefault("from", other)
                        e.setdefault("to", uid)
                    else:
                        e.setdefault("from", uid)
                        e.setdefault("to", other)
                    if e.get("id"):
                        self.edges[e["id"]] = e
        return self.edges.get(eid)

    def problem(self, i, msg, out):
        self.problems.append({"index": i, "message": msg})
        out.append(f"- **Problem:** {msg}")

    def need_atom(self, i, uid, out):
        a = self.atom(uid)
        if a is None:
            self.problem(i, f"target {uid!r} not found (or not visible)", out)
        return a

    def check_rev(self, i, op, subject, out):
        if "expected_rev" not in op or subject is None:
            return
        cur = subject.get("rev")
        if cur is None:
            # An edge's rev is not readable on kb-graph API v1 (request R5: neighbours
            # and get_atom carry the edge id only), so it cannot be compared here; the
            # write layer checks it at validate (rev_mismatch with current_rev).
            out.append(f"- rev: expected {op['expected_rev']}; the current rev cannot be read "
                       f"(R5), the write layer checks it at validate")
            return
        line = f"- rev: expected {op['expected_rev']}, current {cur}"
        if op["expected_rev"] != cur:
            out.append(line)
            self.problem(i, f"stale expected_rev on {op.get('uid') or op.get('id')!r}: "
                            f"expected {op['expected_rev']}, current {cur}", out)
        else:
            out.append(line + " (current)")

    @staticmethod
    def bump(subject):
        if subject is not None and isinstance(subject.get("rev"), int):
            subject["rev"] += 1

    # -- ops ----------------------------------------------------------------

    def op_create_atom(self, i, op, out):
        uid = op.get("ref") or "(uid assigned by the write layer)"
        out.append(f"- New atom `{uid}` in **{op.get('library')}**, category "
                   f"`{op.get('category')}`")
        if isinstance(op.get("ref"), str) and self.atom(op["ref"]) is not None \
                and op["ref"] not in self.created:
            self.problem(i, f"ref {op['ref']!r} already exists in the graph (path collision)",
                         out)
        fields = op.get("fields") or {}
        if fields:
            out.append("- Fields:")
            out.extend(f"  - `{k}`: {_fmt(v)}" for k, v in fields.items())
        for h, t in op.get("sections") or []:
            out.append(f"- Section `{h}`:")
            out.extend(_unified(None, t, h))
        docs = op.get("documents") or []
        if docs:
            out.append("- Cites: " + ", ".join(self.doc_label(d) for d in docs))
        ent = op.get("entity")
        if isinstance(ent, dict) and ent.get("attach"):
            out.append(f"- Joins entity `{ent['attach']}`")
        for e in op.get("edges") or []:
            out.append(f"- Edge added: `{uid}` -[{str(e.get('type', '')).upper()}]-> "
                       f"{self.label(e.get('to'))}")
        if isinstance(op.get("ref"), str):
            self.created.add(op["ref"])
            self.atoms[op["ref"]] = {"uid": op["ref"], "category": op.get("category"),
                                     "libraries": [op.get("library")],
                                     "fields": copy.deepcopy(fields),
                                     "sections": [list(s) for s in op.get("sections") or []],
                                     "stages": {}, "documents": list(docs), "entity": None,
                                     "rev": 1, "retired": False}

    def op_update_atom(self, i, op, out):
        a = self.need_atom(i, op.get("uid"), out)
        if a is None:
            return
        self.check_rev(i, op, a, out)
        patch = op.get("patch") or {}
        pf = patch.get("fields") or {}
        ps = patch.get("sections") or {}
        fields = a.setdefault("fields", {})
        for k in pf:
            if k == "tags":
                self.problem(i, "patch.fields.tags is refused by the write layer: use "
                                "patch.add_tags / patch.remove_tags", out)
        tags = list(fields.get("tags") or []) if (fields := a.setdefault("fields", {})) else []
        add_t, rem_t = patch.get("add_tags") or [], patch.get("remove_tags") or []
        if add_t or rem_t:
            after_t = [t for t in tags + [t for t in add_t if t not in tags] if t not in rem_t]
            out.append(f"- tags: {_fmt(tags)} → {_fmt(after_t)}")
            fields["tags"] = after_t
        changed = [(k, fields.get(k), v) for k, v in pf.items() if fields.get(k) != v]
        if changed:
            out.append("- Fields:")
            for k, b, v in changed:
                after = "(removed)" if v is None else _fmt(v)
                before = "(absent)" if b is None else _fmt(b)
                out.append(f"  - `{k}`: {before} → {after}")
        elif pf:
            out.append("- Fields: no change")
        for heading, text in ps.items():
            before = _section_text(a, heading)
            if text is None:
                out.append(f"- Section `{heading}` removed")
                out.extend(_unified(before, "", heading))
            else:
                out.append(f"- Section `{heading}`" + (" (new)" if before is None else ""))
                out.extend(_unified(before, text, heading))
        for d in list(op.get("documents") or []) + list(patch.get("add_documents") or []):
            out.append(f"- Cites: {self.doc_label(d)}")
        for d in patch.get("remove_documents") or []:
            out.append(f"- Citation removed: {self.doc_label(d)}")
        for k, v in pf.items():
            if v is None:
                fields.pop(k, None)
            else:
                fields[k] = copy.deepcopy(v)
        secs = a.setdefault("sections", [])
        for heading, text in ps.items():
            idx = next((n for n, (h, _) in enumerate(secs)
                        if _norm_heading(h) == _norm_heading(heading)), None)
            if text is None:
                if idx is not None:
                    secs.pop(idx)
            elif idx is None:
                secs.append([heading, text])
            else:
                secs[idx][1] = text
        self.bump(a)

    def op_retire_atom(self, i, op, out):
        a = self.need_atom(i, op.get("uid"), out)
        if a is None:
            return
        self.check_rev(i, op, a, out)
        if a.get("retired"):
            self.problem(i, f"{op.get('uid')!r} is already retired", out)
        out.append(f"- retired: {_fmt(bool(a.get('retired')))} → true")
        a["retired"] = True
        self.bump(a)

    def op_restore_atom(self, i, op, out):
        a = self.need_atom(i, op.get("uid"), out)
        if a is None:
            return
        if not a.get("retired"):
            self.problem(i, f"{op.get('uid')!r} is not retired", out)
        out.append(f"- retired: {_fmt(bool(a.get('retired')))} → false")
        a["retired"] = False
        self.bump(a)

    def op_add_edge(self, i, op, out):
        src, dst = op.get("from"), op.get("to")
        self.need_atom(i, src, out)
        self.need_atom(i, dst, out)
        out.append(f"- Edge added: {self.label(src)} -[{str(op.get('type', '')).upper()}]-> "
                   f"{self.label(dst)}")
        if op.get("props"):
            out.append(f"- props: {_fmt(op['props'])}")

    def _edge_or_problem(self, i, op, out):
        e = self.edge(_edge_id(op))
        if e is None:
            self.problem(i, f"edge {_edge_id(op)!r} not found among the neighbours of the atoms "
                            f"this op list names; an edge op names only the edge id, so pass "
                            f"each end of the edge as --atom <uid>", out)
        return e

    def op_update_edge(self, i, op, out):
        e = self._edge_or_problem(i, op, out)
        if e is None:
            return
        out.append(f"- Edge {self.label(e.get('from'))} -[{e.get('type')}]-> "
                   f"{self.label(e.get('to'))}")
        self.check_rev(i, op, e, out)
        patch = op.get("patch") or {}
        if "type" in patch:
            self.problem(i, "an edge's type never changes (API v1): remove_edge + add_edge", out)
        readable = "props" in e          # API v1 neighbours return no edge props (R5)
        props = e.setdefault("props", {})
        for k, v in patch.items():
            if k == "type":
                continue
            before = (_fmt(props.get(k)) if k in props else "(absent)") if readable \
                else "(current value not readable, R5)"
            out.append(f"- props.{k}: {before} → {'(removed)' if v is None else _fmt(v)}")
            if v is None:
                props.pop(k, None)
            else:
                props[k] = v
        self.bump(e)

    def op_remove_edge(self, i, op, out):
        e = self._edge_or_problem(i, op, out)
        if e is None:
            return
        out.append(f"- Edge removed: {self.label(e.get('from'))} -[{e.get('type')}]-> "
                   f"{self.label(e.get('to'))}")
        self.edges.pop(_edge_id(op), None)

    def op_transition_status(self, i, op, out):
        a = self.need_atom(i, op.get("uid"), out)
        if a is None:
            return
        self.check_rev(i, op, a, out)
        f = a.setdefault("fields", {})
        out.append(f"- status: {_fmt(f.get('status'))} → {_fmt(op.get('to_status'))} "
                   f"(event {op.get('event_date')}, evidence {self.doc_label(op.get('evidence'))})")
        if op.get("reason"):
            out.append(f"- reason: {op['reason']}")
        f["status"] = op.get("to_status")
        f["status_updated"] = op.get("event_date")
        self.bump(a)

    def op_add_event(self, i, op, out):
        """atlas v2: an Event on the atom (who did what, when); the atom's facts and rev
        do not change, the evidence is cited."""
        a = self.need_atom(i, op.get("uid"), out)
        if a is None:
            return
        ev = op.get("evidence")
        ev = [ev] if isinstance(ev, str) else list(ev or [])
        if op.get("kind") == "stage_change":
            out.append(f"- stage change: {_fmt(op.get('from_stage')) if op.get('from_stage') else '(not said)'}"
                       f" → {_fmt(op.get('stage'))}")
        out.append(f"- Event ({op.get('kind') or 'activity'}) {_fmt(op.get('date'))}: "
                   f"{_fmt(op.get('text'))} — done by {_fmt(op.get('done_by'))}"
                   + (f"; why: {_fmt(op.get('event_reason'))}" if op.get("event_reason")
                      else "")
                   + " (evidence " + ", ".join(self.doc_label(d) for d in ev) + ")")
        if op.get("kind") == "stage_change":
            out.append(f"- the atom's stage becomes {_fmt(op.get('stage'))} (rev +1) unless a "
                       f"later-dated stage change exists; the evidence document is cited")
            if a.get("rev") is not None:
                f = a.setdefault("fields", {})
                f["stage"] = op.get("stage")
                self.bump(a)
        else:
            out.append("- the atom's fields and rev are unchanged; the evidence document is cited")
        if op.get("reason"):
            out.append(f"- reason: {op['reason']}")

    def op_add_outcome(self, i, op, out):
        """atlas v2: one outcome record on the atom; idempotent, never touches another
        document's records, the atom's rev does not change."""
        a = self.need_atom(i, op.get("uid"), out)
        if a is None:
            return
        out.append(f"- outcome record: {_fmt(op.get('metric'))} = {_fmt(op.get('value'))} "
                   f"({_fmt(op.get('standing'))}; document {self.doc_label(op.get('document'))})")
        out.append(f"- quote: {_fmt(op.get('quote'))}")
        out.append("- the atom's fields and rev are unchanged; another document's records stay "
                   "and the same record again is a no-op")
        if op.get("reason"):
            out.append(f"- reason: {op['reason']}")

    def op_set_stage(self, i, op, out):
        a = self.need_atom(i, op.get("uid"), out)
        if a is None:
            return
        self.check_rev(i, op, a, out)
        stages = a.setdefault("stages", {})
        key, val = op.get("key"), op.get("value")
        before = stages.get(key)
        after = "(cleared)" if val == "clear" else _fmt(val)
        out.append(f"- stage `{key}`: {_fmt(before) if before is not None else '(unset)'} → "
                   f"{after}" + (f" (evidence {self.doc_label(op['evidence'])})"
                                 if op.get("evidence") else ""))
        if op.get("reason"):
            out.append(f"- reason: {op['reason']}")
        if val == "clear":
            stages.pop(key, None)
        else:
            stages[key] = val
        self.bump(a)

    def _entity(self, eid):
        try:
            return self.c.get_entity(eid)
        except kbapi.NotFound:
            return None

    def op_merge_entities(self, i, op, out):
        ents = []
        for eid in op.get("eids") or []:
            e = self._entity(eid)
            if e is None:
                self.problem(i, f"entity {eid!r} not found", out)
            else:
                ents.append(e)
                out.append(f"- `{eid}` ({e.get('name')}): facets "
                           + ", ".join(f"`{f['uid']}`" for f in e.get("facets") or []))
        if ents:
            # the write layer's default: most facets, a tie goes to the smallest eid
            keep = op.get("keep") or min(
                ents, key=lambda e: (-len(e.get("facets") or []), str(e.get("eid"))))["eid"]
            out.append(f"- All facets join `{keep}`"
                       + ("" if op.get("keep") else " (the default: most facets, then the "
                          "smallest eid)")
                       + "; the others' names become aliases and those entities are deleted")

    def op_split_entity(self, i, op, out):
        e = self._entity(op.get("eid"))
        if e is None:
            self.problem(i, f"entity {op.get('eid')!r} not found", out)
            return
        out.append(f"- `{e['eid']}` ({e.get('name')}) now has facets "
                   + ", ".join(f"`{f['uid']}`" for f in e.get("facets") or []))
        for n, g in enumerate(op.get("facet_groups") or []):
            out.append(f"- group {n + 1}: " + ", ".join(f"`{u}`" for u in g)
                       + (" (keeps the entity)" if n == 0 else " (new entity)"))

    def op_attach_facet(self, i, op, out):
        a = self.need_atom(i, op.get("uid"), out)
        if a is None:
            return
        e = self._entity(op.get("eid"))
        if e is None:
            self.problem(i, f"entity {op.get('eid')!r} not found", out)
            return
        out.append(f"- entity: {_fmt(a.get('entity'))} → `{e['eid']}` ({e.get('name')})")
        a["entity"] = e["eid"]
        self.bump(a)

    def doc_label(self, doc_id):
        if not isinstance(doc_id, str):
            return _fmt(doc_id)
        try:
            d = self.c.document_by_id(doc_id)
        except kbapi.KbapiError:
            d = None
        short = doc_id[:12] + "…"
        if d is None:
            return f"`{short}` (not registered)"
        return f"`{short}` ({d.get('file_name')})"

    def op_register_document(self, i, op, out):
        raw = op.get("raw_path")
        try:
            cur = self.c.document_by_raw_path(raw)
        except kbapi.KbapiError:
            cur = None
        new = op.get("doc_id")
        if cur is None:
            out.append(f"- New Document for `{raw}` in **{op.get('library')}**"
                       + (f": `{str(new)[:12]}…`" if new else ""))
        elif new and cur.get("doc_id") == new:
            out.append(f"- `{raw}` is already registered as this body (no change)")
        else:
            out.append(f"- `{raw}` changed: `{str(cur.get('doc_id'))[:12]}…` → "
                       f"`{str(new)[:12]}…` (new Document, VERSION_OF)")

    def op_link_document(self, i, op, out):
        a = self.need_atom(i, op.get("uid"), out)
        if a is None:
            return
        self.check_rev(i, op, a, out)
        docs = a.setdefault("documents", [])
        d = op.get("doc_id")
        if d in docs:
            out.append(f"- Already cites {self.doc_label(d)} (adds a FED row for this batch)")
        else:
            out.append(f"- Cites added: {self.doc_label(d)}")
            docs.append(d)
        self.bump(a)

    def contradiction_types(self):
        """Edge types whose declared role is ``contradiction`` (``list_edge_types``)."""
        if self._contra_types is None:
            try:
                rows = self.c.list_edge_types()
            except kbapi.KbapiError:
                rows = {}
            self._contra_types = {t for t, r in rows.items()
                                  if (r or {}).get("role") == "contradiction"}
        return self._contra_types

    def op_mark_contradiction(self, i, op, out):
        a = self.need_atom(i, op.get("uid"), out)
        if a is None:
            return
        self.check_rev(i, op, a, out)
        other = op.get("other_uid_or_doc")
        f = a.setdefault("fields", {})
        was = f.get("lifecycle")
        adopted = was == "disputed" and not self._open_flag_on(op.get("uid"))
        if adopted:
            out.append(f"- lifecycle: already 'disputed' with no open Flag: the write layer "
                       f"ADOPTS the dispute (API v1.1, R17). Its lifecycle_reason is kept "
                       f"({_fmt(f.get('lifecycle_reason'))}) and the new Flag carries this "
                       f"op's reason; a later `retract` restores the lifecycle it had before "
                       f"the dispute (its last other lifecycle in its revisions, else draft)")
        elif was == "disputed":
            out.append(f"- lifecycle: already 'disputed' under another open Flag; its "
                       f"lifecycle_reason is kept ({_fmt(f.get('lifecycle_reason'))}) and the "
                       f"new Flag carries this op's reason. A later `retract` of this Flag "
                       f"leaves it disputed")
        else:
            out.append(f"- lifecycle: {_fmt(was)} → 'disputed'")
        reused = None
        if self.atom(other) is not None:
            types = self.contradiction_types()
            reused = next((e for e in a.get("edges") or []
                           if e.get("direction") == "out" and e.get("uid") == other
                           and e.get("type") in types), None)
            if reused is not None and adopted:
                out.append(f"- Reuses the existing {reused.get('type')} edge "
                           f"`{reused.get('id')}` {self.label(op.get('uid'))} → "
                           f"{self.label(other)}; no Flag recorded it, so this Flag adopts it "
                           f"(a retract removes it)")
            elif reused is not None:
                out.append(f"- Reuses the existing {reused.get('type')} edge "
                           f"`{reused.get('id')}` {self.label(op.get('uid'))} → "
                           f"{self.label(other)} (a retract leaves it: this flag did not "
                           f"create it)")
            else:
                out.append(f"- Edge added: {self.label(op.get('uid'))} -[CONTRADICTS]-> "
                           f"{self.label(other)}")
        else:
            out.append(f"- Disputed by document {self.doc_label(other)}")
        out.append("- Flag added (kind contradiction)"
                   + (f", ref `{op['ref']}`" if isinstance(op.get("ref"), str) else "")
                   + (f": {op['reason']}" if op.get("reason") else ""))
        if isinstance(op.get("ref"), str):
            self.new_flags[op["ref"]] = {
                "id": op["ref"], "uid": op.get("uid"), "other": other, "order": "subject",
                "text": op.get("reason") or "", "resolved_at": None,
                "prior": was, "edge_reused": reused is not None, "adopted": adopted}
        f["lifecycle"] = "disputed"
        self.bump(a)

    def op_resolve_flag(self, i, op, out):
        try:
            flags = {f["id"]: f for f in self.c.flags()}
        except kbapi.KbapiError:
            flags = {}
        new = self.new_flags.get(op.get("flag_id"))
        if new is not None and new.get("review"):
            out.append(f"- Resolves the review Flag opened above (ref `{new['id']}`, kind "
                       f"{new.get('kind')}); decision {_fmt(op.get('decision'))}; no atom "
                       f"changes")
            return
        if new is not None:
            out.append(f"- Resolves the Flag opened above (ref `{new['id']}`) on "
                       f"{self.label(new['uid'])} vs {_fmt(new['other'])}")
            out.append(f"- decision: {_fmt(op.get('decision'))}")
            if op.get("decision") == "retract":
                if new["prior"] == "disputed" and not new.get("adopted"):
                    out.append(f"- Write layer: {self.label(new['uid'])} was disputed under "
                               f"another open Flag, so it stays disputed and keeps its "
                               f"lifecycle_reason (no revision)"
                               + ("; the reused edge stays" if new["edge_reused"] else ""))
                else:
                    flags = dict(flags, **{new["id"]: new})
                    self._retract(i, new, flags, out)
            return
        f = flags.get(op.get("flag_id"))
        if f is None:
            self.problem(i, f"flag {op.get('flag_id')!r} not found", out)
            return
        if f.get("order") == "subject":
            out.append(f"- Flag on {self.label(f.get('uid'))} vs {_fmt(f.get('other'))}: "
                       f"{f.get('text')}")
        else:
            sides = [x for x in (f.get("uid"), f.get("other")) if x]
            out.append(f"- Flag between {' and '.join(self.label(x) for x in sides)}: "
                       f"{f.get('text')}")
        out.append(f"- decision: {_fmt(op.get('decision'))}")
        if op.get("decision") == "retract" and f.get("kind", "contradiction") == "contradiction":
            self._retract(i, f, flags, out)
        elif f.get("kind", "contradiction") != "contradiction":
            out.append(f"- a {f.get('kind')} review Flag: no atom changes")

    def _open_flag_on(self, uid):
        """True when an open contradiction Flag names ``uid`` (in the graph, or opened
        earlier in this file). Without R12 the subject is unknown, so either side counts."""
        if any(not f.get("resolved_at") and f.get("uid") == uid
               for f in self.new_flags.values()):
            return True
        try:
            rows = self.c.flags("contradiction")
        except kbapi.KbapiError:
            return False
        for f in rows:
            if f.get("resolved_at"):
                continue
            names = {a.get("uid") if isinstance(a, dict) else a for a in f.get("atoms") or []}
            if uid in names | {f.get("uid"), f.get("other")}:
                return True
        return False

    def _disputed_side(self, f):
        """The flag's disputed atom: R12's subject when the row carries it; else the one
        side currently disputed in the replay; else the side the Flag text names as
        ``(<uid>) conflicts``. None when it cannot be told."""
        if f.get("order") == "subject":
            return f.get("uid")
        sides = [x for x in (f.get("uid"), f.get("other")) if isinstance(x, str)]
        disputed = [x for x in sides if self.atom(x) is not None
                    and (self.atom(x).get("fields") or {}).get("lifecycle") == "disputed"]
        if len(disputed) == 1:
            return disputed[0]
        named = [x for x in disputed if f"({x}) conflicts" in str(f.get("text") or "")]
        return named[0] if len(named) == 1 else None

    def _retract(self, i, f, flags, out):
        """``retract`` writes a ``resolve_flag`` revision on the disputed atom (rev +1)
        when it restores its prior lifecycle, i.e. unless another open flag still holds
        it (API v1 §3.2). Counted, so a later op on that atom with the next rev is
        current."""
        uid = self._disputed_side(f)
        if uid is None:
            out.append("- Write layer: restores the disputed side's prior lifecycle; which "
                       "side is disputed cannot be read (R12), so a later op on either atom "
                       "is compared without that revision")
            return
        a = self.atom(uid)
        if a is None:
            return
        fields = a.setdefault("fields", {})
        if fields.get("lifecycle") != "disputed":
            return
        others = [g for g in flags.values() if g.get("id") != f.get("id")
                  and not g.get("resolved_at") and uid in (g.get("uid"), g.get("other"))]
        if others:
            out.append(f"- {self.label(uid)} stays disputed: {len(others)} other open "
                       f"flag(s) hold it (no revision)")
            return
        what = ("removes the contradiction edge this flag owns (an adopted imported edge "
                "included) and restores the lifecycle before the dispute"
                if f.get("adopted") else "removes this flag's contradiction edge and restores "
                f"{self.label(uid)}'s prior lifecycle")
        if f.get("adopted"):
            what += f" of {self.label(uid)}"
        out.append(f"- Write layer: {what} (a resolve_flag revision, rev "
                   f"{a.get('rev')} → {a.get('rev') + 1 if isinstance(a.get('rev'), int) else '?'})")
        fields["lifecycle"] = "(prior lifecycle)"
        fields.pop("lifecycle_reason", None)
        self.bump(a)

    def op_record_ledger(self, i, op, out):
        d = op.get("doc_id")
        out.append(f"- LEDGER row: {self.doc_label(d)} in **{op.get('library')}**, "
                   f"status `{op.get('status')}`"
                   + (f", duplicate of {_fmt(op['duplicate_of'])}" if op.get("duplicate_of")
                      else ""))
        out.append(f"- reason: {op.get('reason')}")
        try:
            rows = self.c.ledger(d) if isinstance(d, str) else []
        except kbapi.KbapiError:
            rows = []
        if rows:
            out.append(f"- existing ledger rows: {len(rows)} (latest "
                       f"{rows[-1].get('kind')} {rows[-1].get('status')})")

    def op_unlink_document(self, i, op, out):
        a = self.need_atom(i, op.get("uid"), out)
        if a is None:
            return
        self.check_rev(i, op, a, out)
        docs = a.setdefault("documents", [])
        d = op.get("doc_id")
        if docs and d not in docs:
            self.problem(i, f"{op.get('uid')!r} does not cite {d!r}", out)
        out.append(f"- Citation removed: {self.doc_label(d)}")
        if d in docs:
            docs.remove(d)
        self.bump(a)

    def _tags(self, i, op, out, add):
        a = self.need_atom(i, op.get("uid"), out)
        if a is None:
            return
        self.check_rev(i, op, a, out)
        f = a.setdefault("fields", {})
        before = list(f.get("tags") or [])
        want = list(op.get("tags") or [])
        after = before + [t for t in want if t not in before] if add else \
            [t for t in before if t not in want]
        out.append(f"- tags: {_fmt(before)} → {_fmt(after)}")
        if after != before:
            f["tags"] = after
            self.bump(a)

    def op_add_tags(self, i, op, out):
        self._tags(i, op, out, True)

    def op_remove_tags(self, i, op, out):
        self._tags(i, op, out, False)

    def op_set_stale(self, i, op, out):
        a = self.need_atom(i, op.get("uid"), out)
        if a is None:
            return
        self.check_rev(i, op, a, out)
        f = a.setdefault("fields", {})
        out.append(f"- stale: {_fmt(f.get('stale'))} → {_fmt(bool(op.get('stale')))} "
                   f"(date {op.get('date')})")
        f["stale"] = bool(op.get("stale"))
        self.bump(a)

    def op_set_operator_ignore(self, i, op, out):
        a = self.need_atom(i, op.get("uid"), out)
        if a is None:
            return
        self.check_rev(i, op, a, out)
        f = a.setdefault("fields", {})
        tags = list(f.get("tags") or [])
        on = "operator-ignore" in tags
        out.append(f"- operator-ignore: {_fmt(on)} → {_fmt(bool(op.get('ignored')))} "
                   f"(date {op.get('date')}; lifting a client also lifts its projects and "
                   f"the operator's tasks under them)")
        if op.get("reason"):
            out.append(f"- reason: {op['reason']}")
        self.bump(a)

    def op_rename_entity(self, i, op, out):
        ent = self._entity(op.get("eid"))
        if ent is None:
            self.problem(i, f"entity {op.get('eid')!r} not found", out)
            return
        out.append(f"- name: {_fmt(ent.get('name'))} → {_fmt(op.get('name'))} "
                   f"(the old name becomes an alias)")

    def op_set_entity_aliases(self, i, op, out):
        ent = self._entity(op.get("eid"))
        if ent is None:
            self.problem(i, f"entity {op.get('eid')!r} not found", out)
            return
        out.append(f"- aliases +{_fmt(op.get('add') or [])} -{_fmt(op.get('remove') or [])}")
        removed = {_alias_key(a): a for a in op.get("remove") or [] if _alias_key(a)}
        if not removed:
            return
        for f in ent.get("facets") or []:
            uid = f.get("uid") if isinstance(f, dict) else f
            a = self.atom(uid) if uid else None
            a = a or {}
            mine = a.get("aliases") if "aliases" in a else (a.get("fields") or {}).get("aliases")
            held = [x for x in mine or [] if _alias_key(x) in removed]
            if held:
                out.append(f"- facet {self.label(uid)} also carries {_fmt(held)} in its own "
                           f"`aliases` (learning #77): kb-graph with the facet-alias fix removes "
                           f"it there too (a revision of that atom); an older kb-graph needs an "
                           f"`update_atom` on the facet in the same batch, or the alias still "
                           f"resolves")

    def op_rename_tag(self, i, op, out):
        out.append(f"- tag `{op.get('old')}` → `{op.get('new')}` on every atom carrying it")

    def op_raise_flag(self, i, op, out):
        out.append(f"- Review Flag added (kind {op.get('kind')})"
                   + (f", ref `{op['ref']}`" if isinstance(op.get("ref"), str) else "")
                   + f": {op.get('text')}")
        for u in op.get("atoms") or []:
            if self.atom(u) is None:
                self.problem(i, f"atom {u!r} not found", out)
            else:
                out.append(f"- flags {self.label(u)} (no revision)")
        for d in op.get("documents") or []:
            out.append(f"- evidence {self.doc_label(d)}")
        if isinstance(op.get("ref"), str):
            atoms = list(op.get("atoms") or [])
            self.new_flags[op["ref"]] = {
                "id": op["ref"], "kind": op.get("kind"), "uid": atoms[0] if atoms else None,
                "other": None, "order": "subject", "text": op.get("text") or "",
                "resolved_at": None, "prior": None, "edge_reused": False, "review": True}

    def op_propose_type(self, i, op, out):
        out.append(f"- Type proposal flag added: `{op.get('proposed_type')}` (nearest "
                   f"`{op.get('nearest')}`); no type is created"
                   + (f", ref `{op['ref']}`" if isinstance(op.get("ref"), str) else ""))
        out.append(f"- section: {_fmt(op.get('section'))}")
        out.append(f"- example: {_fmt(op.get('example'))}")
        out.append(f"- why it does not fit: {_fmt(op.get('why'))}")
        for u in op.get("atoms") or []:
            if self.atom(u) is None:
                self.problem(i, f"atom {u!r} not found", out)
            else:
                out.append(f"- flags {self.label(u)} (no revision)")
        for d in op.get("documents") or []:
            out.append(f"- evidence {self.doc_label(d)}")
        if isinstance(op.get("ref"), str):
            atoms = list(op.get("atoms") or [])
            self.new_flags[op["ref"]] = {
                "id": op["ref"], "kind": "type-proposal", "uid": atoms[0] if atoms else None,
                "other": None, "order": "subject", "text": op.get("proposed_type") or "",
                "resolved_at": None, "prior": None, "edge_reused": False, "review": True}

    def op_mark_stale(self, i, op, out):
        a = self.need_atom(i, op.get("uid"), out)
        if a is None:
            return
        self.check_rev(i, op, a, out)
        f = a.setdefault("fields", {})
        reason = str(op.get("reason") or "")
        lr = reason if reason.startswith(kbapi.STALE_PREFIX) else \
            f"{kbapi.STALE_PREFIX} {reason}"
        out.append(f"- lifecycle: {_fmt(f.get('lifecycle'))} → 'disputed' (decay: no edge, "
                   f"no Flag)")
        out.append(f"- lifecycle_reason: {_fmt(f.get('lifecycle_reason'))} → {_fmt(lr)}")
        if f.get("valid_as_of") or f.get("decay"):
            out.append(f"- valid_as_of {_fmt(f.get('valid_as_of'))}, decay "
                       f"{_fmt(f.get('decay'))}, expires_on {_fmt(a.get('expires_on'))}")
        f.update(lifecycle="disputed", lifecycle_reason=lr)
        self.bump(a)

    def op_clear_stale(self, i, op, out):
        a = self.need_atom(i, op.get("uid"), out)
        if a is None:
            return
        self.check_rev(i, op, a, out)
        f = a.setdefault("fields", {})
        out.append(f"- lifecycle: {_fmt(f.get('lifecycle'))} → 'verified' (decay dispute "
                   f"cleared; lifecycle_reason {_fmt(f.get('lifecycle_reason'))} removed)")
        out.append(f"- valid_as_of: {_fmt(f.get('valid_as_of'))} → {_fmt(op.get('valid_as_of'))}"
                   f" (expires_on recomputed by the write layer)")
        ev = op.get("evidence")
        docs = a.setdefault("documents", [])
        for d in ([ev] if isinstance(ev, str) else list(ev or [])):
            out.append(f"- Cites added: {self.doc_label(d)}" if d not in docs else
                       f"- Already cites {self.doc_label(d)}")
            if d not in docs:
                docs.append(d)
        f["lifecycle"] = "verified"
        f.pop("lifecycle_reason", None)
        f["valid_as_of"] = op.get("valid_as_of")
        self.bump(a)

    def op_needs_review_sweep(self, i, op, out):
        out.append(f"- tasks idle {op.get('days', 30)}+ days before {op.get('today')} move to "
                   "needs-review")

    # -- driver ---------------------------------------------------------------

    def run(self, ops):
        self.edge_seed.update(self.extra_atoms)
        for op in ops:
            if isinstance(op, dict):
                for k in ("uid", "from", "to"):
                    if isinstance(op.get(k), str):
                        self.edge_seed.add(op[k])
        sections = []
        for i, op in enumerate(ops):
            out = []
            if not isinstance(op, dict) or op.get("op") not in kbapi.OP_REQUIRED:
                name = op.get("op") if isinstance(op, dict) else None
                sections.append((i, f"`{name}`", [f"- **Problem:** unknown op {name!r}"]))
                self.problems.append({"index": i, "message": f"unknown op {name!r}"})
                continue
            name = op["op"]
            target = (op.get("ref") or op.get("uid") or _edge_id(op) or op.get("eid")
                      or ", ".join(str(e) for e in op.get("eids") or [])
                      or op.get("flag_id") or op.get("proposed_type") or op.get("doc_id") or op.get("raw_path")
                      or (f"{op.get('from')} → {op.get('to')}" if "from" in op else ""))
            getattr(self, "op_" + name)(i, op, out)
            sections.append((i, f"`{name}` — {target}", out))
        return sections


def load_ops(path):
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
    ops = data.get("ops") if isinstance(data, dict) else data
    if not isinstance(ops, list):
        return None, f"{p} holds no op list"
    return ops, None


def render(src, sections, problems):
    lines = [f"# Proposed changes — {Path(src).name}", "",
             f"Generated {kblib.now_iso()} from `{src}`. {len(sections)} op(s); "
             f"{len(problems)} problem(s). Nothing has been written.", ""]
    if problems:
        lines.append("## Problems")
        lines.extend(f"- op {p['index'] + 1}: {p['message']}" for p in problems)
        lines.append("")
    for i, title, body in sections:
        lines.append(f"## {i + 1}. {title}")
        lines.extend(body or ["- (no detail)"])
        lines.append("")
    return "\n".join(lines)


@kblib.stops_on_config_error
def main(argv=None, client=None):
    ap = argparse.ArgumentParser(description="Before/after of an op list, as Markdown.")
    ap.add_argument("--ops", required=True)
    ap.add_argument("--out", required=True, help="Markdown output path")
    ap.add_argument("--atom", action="append", default=[], metavar="UID",
                    help="an atom whose edges may be named by id (update_edge / remove_edge "
                         "carry only the edge id): pass both ends of each such edge")
    ap.add_argument("--kb", help="the kb dir; pins the Knowledge Base root (else it is derived "
                                 "from --ops under <kb>/_state/work/), so no exported "
                                 "KBGRAPH_KB_ROOT is needed (learning #78)")
    ap.add_argument("--backend", choices=kbapi.BACKENDS)
    args = ap.parse_args(argv)
    if args.kb:
        kblib.pin_kb_dir(args.kb)
    else:
        kblib.pin_kb_from_work(Path(args.ops).expanduser().resolve().parent)
    summary = {"ops_file": args.ops, "out": args.out}
    ops, err = load_ops(args.ops)
    if err or not ops:
        summary.update(error=err or "the op list is empty", ops=0, exit=kblib.EXIT_VACUOUS)
        kblib.emit_summary(summary)
        return kblib.EXIT_VACUOUS
    try:
        if client is None:
            if argv is None:
                kbapi.reexec_if_needed(args.backend)
            client = kbapi.connect(backend=args.backend)
        d = Differ(client, args.atom)
        sections = d.run(ops)
    except kblib.KblibError as e:
        summary.update(error=str(e), exit=e.exit_code)
        kblib.emit_summary(summary)
        return e.exit_code
    except NotImplementedError as e:
        summary.update(error=f"live backend not available: {e}", exit=kblib.EXIT_STOP)
        kblib.emit_summary(summary)
        return kblib.EXIT_STOP
    except kbapi.KbapiError as e:
        summary.update(error=f"{type(e).__name__}: {e}", exit=kblib.EXIT_FAIL)
        kblib.emit_summary(summary)
        return kblib.EXIT_FAIL
    out = Path(args.out).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(render(args.ops, sections, d.problems), encoding="utf-8")
    tmp.replace(out)
    code = kblib.EXIT_FAIL if d.problems else kblib.EXIT_OK
    summary.update(ops=len(ops), problems=len(d.problems), atoms_read=d.reads, exit=code)
    kblib.emit_summary(summary)
    return code


if __name__ == "__main__":
    sys.exit(main())
