#!/usr/bin/env python3
"""
kb_disputes.py - kb-resolve's worklist: open contradiction Flags AND disputed atoms
that no open Flag covers. Read-only.

    kb_disputes.py [--libraries all|<lib>,<lib>…] [--kb <path>] [--backend fake|kbgraph]
                   [--out <path>]

Why: a graph imported from the vaults can hold atoms with ``lifecycle: disputed`` and a
``lifecycle_reason`` but no Flag (the vaults' review log was never turned into Flags).
kb-resolve works Flags; this script lists the rest so each one gets an explicit
decision too (skills/kb-resolve/SKILL.md step 1, references/decisions.md
"Disputed atoms with no open Flag").

Reads, in this order:

1. ``flags("contradiction")``: the open ones (no ``resolved_at``) are ``flags``.
2. ``disputed(libraries)``: every visible disputed atom. One that an open Flag names
   (either side) is ``covered``; the rest are ``uncovered``.
3. For each uncovered atom, the other side:
   - **edge**: its edges (``get_atom(uid).edges``) whose type has role
     ``contradiction`` in ``list_edge_types`` (never a type name), either direction;
   - **reason**: else, uids, ``[[wikilink]]`` paths (joined to the atom's own uid
     namespace) and file names its ``lifecycle_reason`` names, each confirmed to
     exist (``get_atom``; a file name against the atom's own Documents and
     ``document_versions``). A candidate only: the operator confirms it;
   - **dead_counterpart**: else, the dispute stands only under a manifest exception
     whose ``rule`` names an atom field (a cross-library ``counterpart``, for example)
     and that field's value is dead: the uid does not resolve (``get_atom`` NotFound,
     absent or invisible), the atom is retired, or it is in no library. The row
     carries ``dead_counterpart: {uid, state: missing|retired|no_library, field}``;
     live atoms the reason also names stay in ``other`` as retarget candidates. The
     write layer keeps such a dispute alive (clearing the field alone is refused
     ``disputed-edge``, pilot D17), so it gets its own write paths (below);
   - **exception**: else, the dispute matches one of the library manifest's
     ``disputed_rule.exceptions`` (read through ``get_contract(lib, "manifest")``),
     a dispute the contract allows without an edge (decay, for example);
   - **orphan**: no other side found.
   Every uncovered row also carries any exception it matches, the atom's own
   Documents (``own_documents``), mentions that resolved to nothing, and ``decided``:
   the latest resolved Flag naming it (``{flag_id, decision, resolved_at}``), i.e. a
   dispute that already has a recorded decision, or null.

Each uncovered row also carries ``decay_only`` (its exception is a stale one: the
category has decay windows in the manifest, ``category_extras.<cat>.decay_windows_months``,
and the exception keys on the reason alone with no edge) and ``suggested``: the write
paths kb-resolve can take (API v1.1, kb-graph api.md §9.8), as op templates with
``<placeholders>`` and what each leaves behind:

- ``clear-stale`` / ``keep-stale`` for a decay-only dispute: ``clear_stale`` re-verifies
  it from a newer dated source (``lifecycle: verified``); keeping it writes nothing (the
  contract's stale exception allows it). Never ``mark_contradiction``: an open
  contradiction Flag would block ``clear_stale``;
- ``adopt`` for an edge or reason basis: ``mark_contradiction`` (a flag ``ref``; it
  ADOPTS the dispute and an imported edge no Flag recorded) then ``resolve_flag`` by the
  ref. A ``retract`` restores the lifecycle before the dispute and removes the adopted
  edge (R17 done); ``keep_disputed`` / ``supersede`` / ``merge`` as for any Flag;
- ``adopt-own-source`` / ``recheck`` for an orphan: adopt against the atom's own dated
  source document (no edge), or restate ``lifecycle_reason`` when the dispute stays;
- ``retarget`` / ``end-dispute`` for a dead counterpart: one ``update_atom`` setting the
  field to the live atom that now holds the contradicting claim AND restating
  ``lifecycle_reason`` to name it (the exception needs the value quoted verbatim); or
  adopt against the atom's own source, ``resolve_flag`` ``retract``, THEN clear the
  field (null) in the same batch: once the retract has restored the lifecycle the
  atom is no longer disputed and the clear is not refused (``expected_rev`` read + 2).

Exception matching is generic over the manifest's keys: ``category`` (equal),
``reason_starts_with`` (prefix), ``reason_mentions`` (case-insensitive substring),
``rule`` (an atom field whose name the rule text names and whose value the reason
quotes verbatim; that value is offered as a candidate when it is an atom).

Output (``--out``): ``{generated_at, libraries, read_only, edge_types, flags,
covered, uncovered, counts}``. stdout: one JSON summary line with the counts.
Exit 0 listed · 2 stop (no config, cannot connect, manifest unreadable) · 3 no open
Flag and no disputed atom (nothing to resolve).
"""
import argparse
import re
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402
import kbapi  # noqa: E402

BASES = ("edge", "reason", "dead_counterpart", "exception", "orphan")
UID_TOKEN = re.compile(r"(?<![\w/\[])([a-z][a-z0-9-]*:[^\s\[\]()<>'\"`,;|]+)")
WIKILINK = re.compile(r"\[\[([^\]|#]+)(?:[#|][^\]]*)?\]\]")
BACKTICKED = re.compile(r"`([^`]+\.[A-Za-z0-9]{2,5})`")
BARE_FILE = re.compile(r"(?<![\w/.-])([\w][\w.-]*\.(?:pptx?|docx?|xlsx?|pdf|csv|md|txt|key|pages))\b",
                       re.I)
TRAILING = ".,:;)!?'\""


def _parse_libraries(text, known):
    if not text or text.strip().lower() == "all":
        return list(known)
    want = [x.strip() for x in text.split(",") if x.strip()]
    bad = [x for x in want if x not in known]
    if bad:
        raise kblib.ConfigInvalid(f"unknown libraries {bad}; the graph has {list(known)}")
    return [x for x in known if x in want]


def contradiction_types(client, libraries):
    """Edge types whose declared role is ``contradiction`` (API v1.1 §9.7)."""
    rows = client.list_edge_types(libraries)
    return sorted(t for t, r in rows.items() if (r or {}).get("role") == "contradiction")


def _norm_file(name):
    return re.sub(r"\s+", " ", str(name or "")).strip().lower()


def reason_mentions(reason):
    """``(uids, paths, files)`` the reason text names, in order, de-duplicated."""
    text = str(reason or "")
    uids, paths, files = [], [], []
    for m in WIKILINK.finditer(text):
        p = m.group(1).strip()
        if p and p not in paths:
            paths.append(p)
    bare = WIKILINK.sub(" ", text)
    for m in UID_TOKEN.finditer(bare):
        u = m.group(1).rstrip(TRAILING)
        if "/" in u and u not in uids and not u.lower().startswith(("http:", "https:")):
            uids.append(u)
    for m in BACKTICKED.finditer(text):
        f = m.group(1).strip()
        if f not in files:
            files.append(f)
    for m in BARE_FILE.finditer(BACKTICKED.sub(" ", text)):
        f = m.group(1).strip()
        if f not in files:
            files.append(f)
    return uids, paths, files


def _exception_matches(name, spec, atom, reason):
    """``(matched, candidate_values)`` for one manifest ``disputed_rule`` exception."""
    if not isinstance(spec, dict):
        return False, []
    tested = False
    if "category" in spec:
        tested = True
        if spec["category"] != atom.get("category"):
            return False, []
    low = reason.lower()
    if spec.get("reason_starts_with") is not None:
        tested = True
        if not reason.startswith(str(spec["reason_starts_with"])):
            return False, []
    if spec.get("reason_mentions") is not None:
        tested = True
        if str(spec["reason_mentions"]).lower() not in low:
            return False, []
    values = []
    if spec.get("rule"):
        tested = True
        words = set(re.findall(r"[a-z_][a-z0-9_]*", str(spec["rule"]).lower()))
        fields = atom.get("fields") or {}
        for k, v in fields.items():
            if k.lower().startswith("lifecycle"):
                continue        # the reason itself and its date say nothing about the rule
            if k.lower() in words and isinstance(v, str) and v and v in reason:
                values.append(v)
        if not values:
            return False, []
    return tested, values


def is_decay_exception(spec, manifest, category):
    """True for a stale exception: no edge needed, keyed on the reason alone (``category``
    plus ``reason_starts_with`` / ``reason_mentions``, no ``rule``), on a category with
    decay windows in the manifest. ``clear_stale`` is its way out."""
    if not isinstance(spec, dict) or spec.get("edge_required", False) or spec.get("rule"):
        return False
    if spec.get("category") != category or not (
            "reason_starts_with" in spec or "reason_mentions" in spec):
        return False
    extras = ((manifest or {}).get("category_extras") or {}).get(category) or {}
    return bool(extras.get("decay_windows_months"))


def _flag_ops(uid, rev, other, reason):
    ref = "flag:" + re.sub(r"[^a-z0-9]+", "-", uid.rsplit("/", 1)[-1].lower()).strip("-")[:40]
    return [{"op": "mark_contradiction", "ref": ref, "uid": uid, "expected_rev": rev,
             "other_uid_or_doc": other, "reason": reason or "<one sentence>"},
            {"op": "resolve_flag", "flag_id": ref, "decision": "<decision>",
             "note": "<decision>: <why>"}]


def suggest(item):
    """kb-resolve's write paths for one uncovered row (module docstring)."""
    uid, rev, reason = item["uid"], item.get("rev"), item.get("lifecycle_reason")
    restore = ("retract restores the lifecycle before the dispute (the last one in its "
               "revisions other than disputed, else draft) and drops lifecycle_reason")
    if item.get("decay_only"):
        return [
            {"path": "clear-stale", "when": "a newer dated source re-verifies it",
             "ops": [{"op": "clear_stale", "uid": uid, "expected_rev": rev,
                      "evidence": ["<newer doc_id, dated on or after valid_as_of>"],
                      "valid_as_of": "<YYYY-MM-DD>", "reason": "resolve: re-verified — <why>"}],
             "result": "lifecycle verified, lifecycle_reason removed, valid_as_of and "
                       "expires_on refreshed, the evidence cited"},
            {"path": "keep-stale", "when": "no newer source; it is still out of date",
             "ops": [], "result": "nothing to write: the manifest's stale exception allows "
                                  "the dispute without an edge or a Flag"}]
    if item["basis"] in ("edge", "reason"):
        other = item["other"][0] if item["other"] else {}
        target = other.get("uid") or other.get("doc_id") or "<other side>"
        edge = item["basis"] == "edge"
        return [{"path": "adopt", "when": "always (the reason basis after the operator "
                                          "confirms the candidate)",
                 "ops": _flag_ops(uid, rev, target, reason),
                 "result": "the Flag adopts the dispute"
                           + (" and the imported edge" if edge else "")
                           + f"; {restore}"
                           + ("; retract also removes the adopted edge" if edge else "")
                           + "; keep_disputed, supersede and merge record the decision and "
                             "leave it disputed (R14)"}]
    own = [d.get("doc_id") for d in item.get("own_documents") or [] if d.get("doc_id")]
    if item["basis"] == "dead_counterpart":
        return _dead_counterpart_paths(item, own)
    return [
        {"path": "adopt-own-source", "when": "the operator decides with no other atom known",
         "ops": _flag_ops(uid, rev, own[0] if own else "<own source doc_id>", reason),
         "result": f"no edge (a document is the other side); {restore}"},
        {"path": "recheck", "when": "the dispute stays and nothing names the other side",
         "ops": [{"op": "update_atom", "uid": uid, "expected_rev": rev,
                  "patch": {"fields": {"lifecycle_reason": "<old reason> Re-checked <date>: "
                                                           "…"}},
                  "reason": "resolve: keep_disputed — <why>"}],
         "result": "lifecycle unchanged; the decision restated in lifecycle_reason"}]


def _dead_counterpart_paths(item, own):
    """``retarget`` / ``end-dispute`` for a dispute held by a dead counterpart (D17)."""
    uid, rev, reason = item["uid"], item.get("rev"), item.get("lifecycle_reason") or ""
    dead = item["dead_counterpart"]
    field, gone = dead.get("field") or "<field>", dead["uid"]
    live = [o["uid"] for o in item.get("other") or []
            if o.get("kind") == "atom" and not o.get("retired")]
    target = live[0] if len(live) == 1 else "<live uid>"
    ops = _flag_ops(uid, rev, own[0] if own else "<own source doc_id>", reason)
    ops[1].update(decision="retract", note=f"retract: <why> ({gone} is {dead['state']})")
    ops.append({"op": "update_atom", "uid": uid,
                "expected_rev": rev + 2 if isinstance(rev, int) else "<rev + 2>",
                "patch": {"fields": {field: None}},
                "reason": f"resolve: {field} cleared — {gone} is {dead['state']}"})
    return [
        {"path": "retarget", "when": "a live atom now holds the contradicting claim "
                                     "(search / resolve_alias); the dispute stays",
         "ops": [{"op": "update_atom", "uid": uid, "expected_rev": rev,
                  "patch": {"fields": {field: target,
                                       "lifecycle_reason": reason.replace(gone, target)}},
                  "reason": f"resolve: {field} retargeted — {gone} is {dead['state']}; "
                            f"{target} holds the claim"}],
         "result": f"lifecycle unchanged; the exception now rests on a live {field}. The "
                   f"reason must name the new value verbatim, or the write layer refuses "
                   f"the patch (disputed-edge)"},
        {"path": "end-dispute", "when": "no live atom holds the claim: the dispute ends",
         "ops": ops,
         "result": f"the Flag adopts the dispute against the atom's own source (no edge); "
                   f"the retract restores the lifecycle before the dispute (rev +1); the "
                   f"atom is then not disputed, so clearing {field} is accepted. Order "
                   f"matters: the clear before the retract is refused (disputed-edge)"}]


class Discovery:
    def __init__(self, client, libraries):
        self.c = client
        self.libs = libraries
        self.manifests = {}
        self.atoms = {}
        self.versions = None

    def manifest(self, lib):
        if lib not in self.manifests:
            m = self.c.get_contract(lib, "manifest")
            if not isinstance(m, dict):
                raise kblib.ManifestMissing(f"no manifest for {lib!r}")
            self.manifests[lib] = m
        return self.manifests[lib]

    def atom(self, uid):
        if uid not in self.atoms:
            try:
                self.atoms[uid] = self.c.get_atom(uid)
            except kbapi.NotFound:
                self.atoms[uid] = None
        return self.atoms[uid]

    def version_groups(self):
        if self.versions is None:
            try:
                self.versions = self.c.document_versions() or []
            except kbapi.KbapiError:
                self.versions = []
        return self.versions

    def own_documents(self, uid):
        try:
            return [{"doc_id": d.get("doc_id"), "file_name": d.get("file_name"),
                     "raw_paths": list(d.get("raw_paths") or []),
                     "missing": bool(d.get("missing"))} for d in self.c.get_documents(uid)]
        except kbapi.KbapiError:
            return []

    def resolve_file(self, name, own):
        """Documents a named file could be: the atom's own first, then VERSION_OF groups."""
        want = _norm_file(name)
        hits = [dict(d, own=True) for d in own if _norm_file(d.get("file_name")) == want]
        if hits:
            return hits
        out = []
        for g in self.version_groups():
            for d in g.get("documents") or []:
                if _norm_file(d.get("file_name")) == want:
                    out.append({"doc_id": d.get("doc_id"), "file_name": d.get("file_name"),
                                "own": False})
        return out

    def dead_state(self, uid):
        """``missing`` / ``retired`` / ``no_library`` for a dead uid, else None."""
        a = self.atom(uid)
        if a is None:
            return "missing"
        if a.get("retired"):
            return "retired"
        if not a.get("libraries"):
            return "no_library"
        return None

    def side(self, uid, via, extra=None):
        a = self.atom(uid)
        row = {"kind": "atom", "uid": uid, "via": via,
               "title": (a.get("fields") or {}).get("title") if a else None,
               "category": a.get("category") if a else None,
               "libraries": list(a.get("libraries") or []) if a else [],
               "retired": bool(a.get("retired")) if a else None}
        row.update(extra or {})
        return row

    def uncovered(self, row, ctypes):
        uid = row["uid"]
        atom = self.atom(uid) or {}
        reason = str(row.get("lifecycle_reason") or (atom.get("fields") or {})
                     .get("lifecycle_reason") or "")
        own = self.own_documents(uid)
        item = {"uid": uid, "title": row.get("title"), "category": row.get("category"),
                "libraries": list(row.get("libraries") or atom.get("libraries") or []),
                "rev": atom.get("rev", row.get("rev")),
                "lifecycle_reason": reason or None,
                "lifecycle_changed": row.get("lifecycle_changed")
                or (atom.get("fields") or {}).get("lifecycle_changed"),
                "own_documents": own, "other": [], "unresolved_mentions": [],
                "exception": None, "basis": None, "confirmed": False, "decay_only": False}

        # 1. the other side by a contradiction-role edge (never a type name)
        for e in atom.get("edges") or []:
            if e.get("type") in ctypes and e.get("uid") and e.get("uid") != uid:
                item["other"].append(self.side(e["uid"], "edge", {
                    "edge_id": e.get("id"), "edge_type": e.get("type"),
                    "direction": e.get("direction")}))
        if item["other"]:
            item["basis"], item["confirmed"] = "edge", True

        # exceptions the dispute matches (recorded whatever the basis)
        exc_values = []
        for lib in item["libraries"]:
            rule = self.manifest(lib).get("disputed_rule") or {}
            for name, spec in sorted((rule.get("exceptions") or {}).items()):
                ok, values = _exception_matches(name, spec, atom or row, reason)
                if ok and item["exception"] is None:
                    item["exception"] = {"name": name, "library": lib, "spec": spec}
                    exc_values = values
                    item["decay_only"] = not item["other"] and is_decay_exception(
                        spec, self.manifest(lib), item.get("category") or atom.get("category"))

        # a dispute held only by an exception's field value that is dead (D17)
        dead = None
        if item["basis"] is None:
            for u in exc_values:
                state = self.dead_state(u)
                if state:
                    fields = (atom or {}).get("fields") or {}
                    dead = {"uid": u, "state": state,
                            "field": next((k for k, v in fields.items() if v == u
                                           and not k.lower().startswith("lifecycle")), None)}
                    break
        item["dead_counterpart"] = dead

        # 2. candidates the reason names (confirmed by the operator, never by this script)
        if item["basis"] is None:
            uids, paths, files = reason_mentions(reason)
            ns = uid.split(":", 1)[0] if ":" in uid else None
            seen = {uid} | ({dead["uid"]} if dead else set())
            for u in uids + exc_values:
                if u in seen:
                    continue
                seen.add(u)
                if self.atom(u) is not None:
                    item["other"].append(self.side(u, "reason-uid"))
                else:
                    item["unresolved_mentions"].append({"kind": "uid", "text": u})
            for p in paths:
                tries = [p] + ([f"{ns}:{p}"] if ns and not p.startswith(ns + ":") else [])
                hit = next((t for t in tries if t not in seen and self.atom(t) is not None),
                           None)
                if hit:
                    seen.add(hit)
                    item["other"].append(self.side(hit, "reason-path", {"path": p}))
                elif not any(t in seen for t in tries):
                    item["unresolved_mentions"].append({"kind": "path", "text": p})
            for f in files:
                docs = self.resolve_file(f, own)
                if docs:
                    for d in docs:
                        item["other"].append({"kind": "document", "doc_id": d["doc_id"],
                                              "file_name": d.get("file_name"),
                                              "own_source": bool(d.get("own")),
                                              "via": "reason-file"})
                else:
                    item["unresolved_mentions"].append({"kind": "file", "text": f})
            if dead:
                item["basis"] = "dead_counterpart"
            elif item["other"]:
                item["basis"] = "reason"
        if item["basis"] is None:
            item["basis"] = "exception" if item["exception"] else "orphan"
        if item["basis"] != "exception":
            item["decay_only"] = False
        item["suggested"] = suggest(item)
        return item

    def run(self):
        ctypes = contradiction_types(self.c, self.libs)
        every = [f for f in self.c.flags("contradiction")
                 if not f.get("libraries") or set(f["libraries"]) & set(self.libs)]
        flags = [f for f in every if not f.get("resolved_at")]
        by_atom, decided = {}, {}
        for f in every:
            names = [a.get("uid") if isinstance(a, dict) else a for a in f.get("atoms") or []]
            for u in names + [f.get("uid"), f.get("other")]:
                if not isinstance(u, str):
                    continue
                if not f.get("resolved_at"):
                    by_atom.setdefault(u, set()).add(f["id"])
                elif (decided.get(u) or {}).get("resolved_at", "") <= f["resolved_at"]:
                    decided[u] = {"flag_id": f["id"], "decision": f.get("decision"),
                                  "resolved_at": f["resolved_at"]}
        covered, uncovered = [], []
        for row in self.c.disputed(self.libs):
            uid = row["uid"]
            ids = set(by_atom.get(uid, set()))
            ids |= {x.get("id") for x in row.get("flags") or [] if isinstance(x, dict)
                    and x.get("id") and not x.get("resolved_at")}
            if ids:
                covered.append({"uid": uid, "title": row.get("title"),
                                "flag_ids": sorted(ids)})
            else:
                item = self.uncovered(row, ctypes)
                item["decided"] = decided.get(uid)
                uncovered.append(item)
        counts = {"open_flags": len(flags), "disputed": len(covered) + len(uncovered),
                  "covered_by_flag": len(covered), "uncovered": len(uncovered)}
        counts.update({b: sum(1 for x in uncovered if x["basis"] == b) for b in BASES})
        counts["with_exception"] = sum(1 for x in uncovered if x["exception"])
        counts["decay_only"] = sum(1 for x in uncovered if x["decay_only"])
        counts["decided"] = sum(1 for x in uncovered if x["decided"])
        return {"edge_types": ctypes, "flags": flags, "covered": covered,
                "uncovered": uncovered, "counts": counts}


@kblib.stops_on_config_error
def main(argv=None, client=None):
    ap = argparse.ArgumentParser(description="kb-resolve worklist: open contradiction Flags "
                                             "and disputed atoms no open Flag covers "
                                             "(read-only)")
    ap.add_argument("--kb", default=None)
    ap.add_argument("--backend", choices=kbapi.BACKENDS, default=None)
    ap.add_argument("--libraries", default="all",
                    help="comma-separated library names, or 'all' (default)")
    ap.add_argument("--out", default=None, help="write the full worklist JSON here")
    args = ap.parse_args(argv)

    if client is None:
        kbapi.reexec_if_needed(args.backend)
        try:
            client = kbapi.connect(backend=args.backend)
        except kbapi.KbapiError as e:
            kblib.emit_summary({"error": f"cannot connect to the graph: {e}",
                                "exit": kblib.EXIT_STOP})
            return kblib.EXIT_STOP
    libs = _parse_libraries(args.libraries, list(client.libraries()))
    result = Discovery(client, libs).run()
    report = {"generated_at": kblib.now_iso(), "libraries": libs, "read_only": True,
              "audience": client.audience, **result}
    if args.out:
        kblib.write_json(args.out, report)
    c = result["counts"]
    kblib.emit_summary({"out": args.out, "libraries": libs, "counts": c, "read_only": True})
    if not c["open_flags"] and not c["disputed"]:
        return kblib.EXIT_VACUOUS
    return kblib.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
