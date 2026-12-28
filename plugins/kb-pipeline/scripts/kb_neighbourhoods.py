#!/usr/bin/env python3
"""
kb_neighbourhoods.py — per-item neighbourhood packs from the knowledge graph, so
authors JOIN existing atoms instead of re-creating them.

Ported from wiki-pipeline's ``build_neighbourhoods.py`` (docs/cli.md,
"Neighbourhoods, identity, contract"); graph search replaces qmd.

    kb_neighbourhoods.py --kb <kb> --manifest <work>/manifest.json --packs-dir <work>/packs

For each ``new`` and ``changed`` item of a kb_detect manifest:

1. ``search`` on filename tokens (stopwords: a built-in list plus the library
   manifest's ``filename_stopwords``) and on the body head, at atom and entity
   level, first within the item's library, then across every library the
   client's audience sees;
2. ``resolve_alias`` on candidate names (alias-table names found in the filename
   or body head, and the joined filename tokens);
3. ``neighbours`` of the top hits.

Writes ``packs/<id>.json`` = ``{id, raw_path, library, family, change_kind,
ledger_atoms, filename_tokens, candidates: [{uid, library, category, title, eid,
snippet, why}], aliases: [...], neighbours: [...]}`` and ``packs/alias-table.json``
= ``[{eid, kind, name, aliases, facets: [{uid, library, category, title}]}]`` for
every Entity whose kind is an identity category of any library manifest (retired
facets left out), and ``packs/alias-guards.json`` = ``{guards: [{eid, kind, name,
aliases, titles}], error}`` for every other Entity: collision guards the identity
prepass uses to keep a shared key from auto-resolving (learning #62; a failed listing
leaves ``guards: []`` and ``error``, summary ``guards_error``, and does not fail the run),
and ``packs/atom-libraries.json`` = ``{atoms: {uid: [library, …]}, rows, error}``: one
read-only listing of every atom the client's audience sees, so the local ``--no-remote``
validator can tell the library of an edge's target without the graph (pre-Phase-4: it
printed "target library unknown (down-only)" once per edge for atoms it could not see; a
failed listing leaves ``atoms: {}`` and ``error``, summary ``atom_index_error``, and does
not fail the run). Writes ``pack_path`` back into each manifest item. Retired atoms
never enter a pack; everything comes through the client, so a pack holds only
what its audience sees.

stdout summary reports ``search_errors``, ``alias_guards``, ``guard_rows``, ``atom_index``
and ``atom_index_rows``.
Exit: 0 clean · 1 every search failed, a note was unreadable, or the alias table
could not be built · 2 no work manifest, config or library manifest · 3 no items.
"""
import argparse
import http.client
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402
import kbapi  # noqa: E402

STOP = {"the", "and", "for", "case", "study", "final", "proposal", "deck", "pptx",
        "pdf", "docx", "xlsx", "presentation", "document", "copy", "v1", "v2",
        "sow", "msa", "draft", "updated", "new", "revised"}
MAX_TOKEN_QUERIES = 5
HEAD_CHARS = 2000
HEAD_QUERY_CHARS = 200
MAX_CANDIDATES = 25
TOP_FOR_NEIGHBOURS = 5
MAX_NEIGHBOURS = 40
MAX_ALIAS_NAMES = 10
PAGE = 200
ENV_WORKERS = "KB_NEIGHBOURHOODS_WORKERS"
ENV_TIMEOUT = "KB_NEIGHBOURHOODS_CALL_TIMEOUT"
DEFAULT_WORKERS = 6        # notes built at the same time (each note's calls stay in order)
DEFAULT_CALL_TIMEOUT = 45  # seconds one graph call may take before it is abandoned and retried
MAX_TIMEOUTS = 3          # a note whose graph calls time out this often in a row stops asking
RETRY_PAUSE = 1.0          # seconds before the one retry


class CallTimeout(kbapi.KbapiError):
    """A graph call did not answer within the call timeout, twice."""


def _transient(e):
    """A transport failure worth one retry (network, HTTP, or a neo4j driver error). Everything
    else (kbapi/kblib errors, bugs) is raised as it is: retrying cannot change the answer."""
    return isinstance(e, (OSError, http.client.HTTPException)) or \
        type(e).__module__.split(".")[0] == "neo4j"


def guarded_call(fn, *args, timeout=DEFAULT_CALL_TIMEOUT, pause=None, **kw):
    """Run one read-only graph call with a time limit and one retry. A call that hangs is
    left behind on a daemon thread (its own socket timeout ends it later) and tried again;
    a second timeout or transport failure raises KbapiError, which every caller already
    counts as a search error. Reads only: never use it for a write."""
    pause = RETRY_PAUSE if pause is None else pause
    last = None
    for attempt in (1, 2):
        box, done = {}, threading.Event()

        def work():
            try:
                box["value"] = fn(*args, **kw)
            except BaseException as e:  # noqa: BLE001 - handed back to the caller's thread
                box["error"] = e
            finally:
                done.set()

        threading.Thread(target=work, daemon=True).start()
        if not done.wait(timeout):
            last = CallTimeout(f"no answer within {timeout:g}s")
        elif "error" in box:
            e = box["error"]
            if not isinstance(e, Exception) or not _transient(e):
                raise e
            last = kbapi.KbapiError(f"{type(e).__name__}: {e}"[:200])
        else:
            return box["value"]
        if attempt == 1:
            time.sleep(pause)
    raise last


class GuardedClient:
    """``client`` with every method call run through guarded_call."""

    def __init__(self, client, timeout=DEFAULT_CALL_TIMEOUT, pause=None):
        self._client, self._timeout, self._pause = client, timeout, pause

    def __getattr__(self, name):
        attr = getattr(self._client, name)
        if not callable(attr):
            return attr
        return lambda *a, **kw: guarded_call(attr, *a, timeout=self._timeout,
                                             pause=self._pause, **kw)


# ------------------------------------------------------------------ helpers

def stopwords(manifest):
    out = set(STOP)
    for s in (manifest or {}).get("filename_stopwords") or []:
        out |= {w for w in re.split(r"[^a-z0-9]+", str(s).lower()) if w}
    return out


def filename_tokens(raw_path, stop):
    stem = str(raw_path).replace("\\", "/").rsplit("/", 1)[-1]
    stem = re.sub(r"\.(md|pdf|docx?|pptx?|xlsx?|txt)", " ", stem, flags=re.I)
    return [t for t in re.split(r"[^A-Za-z0-9]+", stem)
            if len(t) > 2 and t.lower() not in stop and not t.isdigit()]


def body_head(abs_path, chars=HEAD_CHARS):
    _, body = kblib.split_frontmatter(kblib.read_text(abs_path))
    return re.sub(r"\s+", " ", body.strip()[:chars])


def identity_kinds(manifests):
    kinds = set()
    for m in manifests.values():
        kinds |= set(m.get("identity_categories") or [])
        kinds |= set((m.get("identity_gate") or {}).get("categories") or [])
    return sorted(kinds)


def _items(page):
    return page.get("items", []) if isinstance(page, dict) else list(page or [])


def _library(summary):
    libs = summary.get("libraries") or []
    return libs[0] if len(libs) == 1 else (",".join(libs) or None)


def build_alias_table(client, kinds, workers=1):
    """Every Entity of an identity kind, with its visible, non-retired facets."""
    table = []

    def read(e):
        try:
            return client.get_entity(e["eid"])
        except kbapi.NotFound:
            return None

    for kind in kinds:
        offset = 0
        while True:
            page = client.list_entities(libraries="all", kind=kind, limit=PAGE, offset=offset)
            rows = _items(page)
            if workers > 1 and len(rows) > 1:
                with ThreadPoolExecutor(max_workers=workers) as ex:
                    fulls = list(ex.map(read, rows))
            else:
                fulls = [read(e) for e in rows]
            for full in fulls:
                if full is None:
                    continue
                facets = [{"uid": f["uid"], "library": _library(f),
                           "category": f.get("category"), "title": f.get("title")}
                          for f in full.get("facets") or [] if not f.get("retired")]
                table.append({"eid": full["eid"], "kind": full.get("kind", kind),
                              "name": full.get("name"), "aliases": list(full.get("aliases") or []),
                              "facets": facets})
            offset += len(rows)
            total = page.get("total") if isinstance(page, dict) else None
            if not rows or total is None or offset >= total:
                break
    table.sort(key=lambda r: r["eid"])
    return table


def build_alias_guards(client, kinds):
    """Learning #62: every Entity of a NON-identity kind (case study, product, project…),
    as collision guards: ``[{eid, kind, name, aliases, titles}]``. The identity prepass
    lets them make an alias key ambiguous ("Example Pass" is a case study's alias as well
    as, squashed, a client's) but never resolves a name to one. One ``list_entities``
    page per 200 Entities; no per-Entity reads (titles only when the page carries them)."""
    kinds, guards, offset = set(kinds), [], 0
    while True:
        page = client.list_entities(libraries="all", limit=PAGE, offset=offset)
        rows = _items(page)
        for e in rows:
            if not e.get("eid") or e.get("kind") in kinds:
                continue
            titles = sorted({f.get("title") for f in e.get("facets") or []
                             if isinstance(f, dict) and f.get("title")
                             and not f.get("retired")})
            guards.append({"eid": e["eid"], "kind": e.get("kind"), "name": e.get("name"),
                           "aliases": list(e.get("aliases") or []), "titles": titles})
        offset += len(rows)
        total = page.get("total") if isinstance(page, dict) else None
        if not rows or total is None or offset >= total:
            break
    guards.sort(key=lambda r: r["eid"])
    return guards


def build_atom_index(client):
    """``{uid: [library, …]}`` of every visible, non-retired atom (a read-only paged listing)."""
    index = {}
    offset = 0
    while True:
        page = client.list_atoms(libraries="all", limit=PAGE, offset=offset)
        rows = _items(page)
        for a in rows:
            if a.get("uid") and a.get("libraries"):
                index[a["uid"]] = list(a["libraries"])
        offset += len(rows)
        total = page.get("total") if isinstance(page, dict) else None
        if not rows or total is None or offset >= total:
            break
    return dict(sorted(index.items()))


def alias_names_in(blob, table):
    """Alias-table names (>= 4 chars) that occur as whole words in ``blob``."""
    out = []
    for row in table:
        for name in [row.get("name") or ""] + [str(a) for a in row.get("aliases") or []]:
            n = name.strip()
            if len(n) >= 4 and re.search(r"(?<!\w)" + re.escape(n.lower()) + r"(?!\w)", blob) \
                    and n not in out:
                out.append(n)
    return out


class Shared:
    """Lookups every note's builder shares, so a repeated query, entity, alias or neighbour
    list is asked of the graph once per run. Failures are never stored. Plain dict reads and
    writes are safe across the note threads; two threads may both ask for the same new key."""

    def __init__(self, table):
        self.facet = {f["uid"]: dict(f, eid=r["eid"]) for r in table for f in r["facets"]}
        self.search, self.entity, self.alias, self.neigh = {}, {}, {}, {}
        self.hits = 0


class PackBuilder:
    """One note's pack; ``shared`` carries the caches between notes. Its counters are its own."""

    def __init__(self, client, table, shared=None, isolated=()):
        self.isolated = set(isolated)
        self.scope = "all"                  # set per note by candidates()
        self.client = client
        self.table = table
        self.shared = shared or Shared(table)
        self.facet = self.shared.facet
        self.entity_cache = self.shared.entity
        self.searches = 0
        self.search_errors = 0
        self.errors = []
        self.timeouts = 0  # calls in a row that timed out twice

    def _note(self, e):
        """Track consecutive timeouts; any other outcome resets the run."""
        self.timeouts = self.timeouts + 1 if isinstance(e, CallTimeout) else 0

    def _dead(self):
        return self.timeouts >= MAX_TIMEOUTS

    def _search(self, query, scope, level):
        key = (query, scope if isinstance(scope, str) else tuple(scope), level)
        if key in self.shared.search:
            self.shared.hits += 1
            return self.shared.search[key]
        self.searches += 1
        if self._dead():
            self.search_errors += 1
            self.errors.append({"call": "search", "query": query[:80],
                                "error": "skipped: the graph stopped answering for this note"})
            return []
        try:
            rows = _items(self.client.search(query, libraries=scope, level=level))
        except (kbapi.KbapiError, NotImplementedError) as e:
            self._note(e)
            self.search_errors += 1
            self.errors.append({"call": "search", "query": query[:80], "error": str(e)[:200]})
            return []
        self.timeouts = 0
        self.shared.search[key] = rows
        return rows

    def _entity_facets(self, eid):
        if eid not in self.entity_cache:
            try:
                ent = self.client.get_entity(eid)
                self.entity_cache[eid] = [f for f in ent.get("facets") or []
                                          if not f.get("retired")]
            except (kbapi.KbapiError, NotImplementedError) as e:
                self._note(e)
                return []  # not stored: a failed read is asked again next time
        return self.entity_cache[eid]

    def candidates(self, library, queries):
        found = {}
        if library in self.isolated:        # an isolated library matches only itself
            self.scope = [library]
        elif self.isolated:
            self.scope = [l for l in kblib.libraries() if l not in self.isolated]
        scopes = [([library], library)]
        if library not in self.isolated:
            scopes.append((self.scope, "all"))

        def add(summary, eid, why, snippet=None):
            if summary.get("retired"):
                return
            uid = summary["uid"]
            c = found.get(uid)
            if c is None:
                c = found[uid] = {"uid": uid, "library": _library(summary),
                                  "category": summary.get("category"),
                                  "title": summary.get("title"),
                                  "eid": eid or self.facet.get(uid, {}).get("eid"),
                                  "snippet": snippet, "why": []}
            if why not in c["why"]:
                c["why"].append(why)

        for scope, label in scopes:
            for q in queries:
                for hit in self._search(q, scope, "atom"):
                    # API v1 atom hits carry the summary (no snippet) and no eid (A38)
                    add(hit, hit.get("entity"), f"atom search {q[:40]!r} in {label}",
                        hit.get("snippet") or hit.get("summary"))
                for ent in self._search(q, scope, "entity"):
                    for f in self._entity_facets(ent["eid"]):
                        libs = f.get("libraries") or []
                        if label != "all" and library not in libs:
                            continue
                        if label == "all" and set(libs) & self.isolated:
                            continue
                        add(f, ent["eid"], f"entity search {q[:40]!r} in {label}")
        return list(found.values())[:MAX_CANDIDATES]

    def aliases(self, names):
        out = []
        for n in names[:MAX_ALIAS_NAMES]:
            key = (n, str(self.scope))
            if key in self.shared.alias:
                self.shared.hits += 1
                rows = self.shared.alias[key]
            else:
                if self._dead():
                    break
                try:
                    rows = self.client.resolve_alias(n, libraries=self.scope)
                except (kbapi.KbapiError, NotImplementedError) as e:
                    self._note(e)
                    self.errors.append({"call": "resolve_alias", "name": n,
                                        "error": str(e)[:200]})
                    continue
                self.shared.alias[key] = rows
            for r in rows or []:
                out.append(dict(r, name=n))
        return out

    def neighbours(self, uids):
        out, seen = [], set()
        for uid in uids[:TOP_FOR_NEIGHBOURS]:
            key = (uid, str(self.scope))
            if key in self.shared.neigh:
                self.shared.hits += 1
                rows = self.shared.neigh[key]
            else:
                if self._dead():
                    break
                try:
                    rows = self.client.neighbours(uid, direction="both", libraries=self.scope)
                except kbapi.NotFound:
                    continue
                except (kbapi.KbapiError, NotImplementedError) as e:
                    self._note(e)
                    self.errors.append({"call": "neighbours", "uid": uid,
                                        "error": str(e)[:200]})
                    continue
                self.shared.neigh[key] = rows
            for r in rows or []:
                a = r.get("atom") or {}
                if not a.get("uid") or a.get("retired"):
                    continue
                key = (uid, a["uid"], (r.get("edge") or {}).get("type"), r.get("direction"))
                if key in seen:
                    continue
                seen.add(key)
                out.append({"of": uid, "uid": a["uid"], "title": a.get("title"),
                            "category": a.get("category"), "library": _library(a),
                            "edge_type": (r.get("edge") or {}).get("type"),
                            "direction": r.get("direction")})
        return out[:MAX_NEIGHBOURS]


def _connect(args, client):
    if client is not None:
        return client
    kbapi.reexec_if_needed(args.backend)
    return kbapi.connect(backend=args.backend)


# --------------------------------------------------------------------- main

def run(args, client):
    mpath = Path(args.manifest)
    if not mpath.is_file():
        raise kblib.ManifestMissing(f"work manifest not found: {mpath}")
    try:
        work = json.loads(mpath.read_text(encoding="utf-8"))
    except ValueError as e:
        raise kblib.KblibError(f"cannot read work manifest {mpath}: {e}") from e
    workers = max(1, int(args.workers if args.workers is not None
                         else os.environ.get(ENV_WORKERS) or DEFAULT_WORKERS))
    timeout = float(args.call_timeout if args.call_timeout is not None
                    else os.environ.get(ENV_TIMEOUT) or DEFAULT_CALL_TIMEOUT)
    client = GuardedClient(_connect(args, client), timeout=timeout)
    manifests = {lib: kblib.load_manifest(lib, client=client) for lib in kblib.libraries()}
    packs_dir = Path(args.packs_dir)
    packs_dir.mkdir(parents=True, exist_ok=True)

    kinds = identity_kinds(manifests)
    table = build_alias_table(client, kinds, workers)
    alias_path = packs_dir / "alias-table.json"
    kblib.write_json(alias_path, table)
    guards_path, guards_error = packs_dir / "alias-guards.json", None
    try:
        guards = build_alias_guards(client, kinds)
    except (kbapi.KbapiError, NotImplementedError) as e:
        guards, guards_error = [], f"{type(e).__name__}: {e}"[:200]
    kblib.write_json(guards_path, {"guards": guards, "error": guards_error})

    index_path, index_error = packs_dir / "atom-libraries.json", None
    try:
        atom_index = build_atom_index(client)
    except (kbapi.KbapiError, NotImplementedError) as e:
        atom_index, index_error = {}, f"{type(e).__name__}: {e}"[:200]
    kblib.write_json(index_path, {"atoms": atom_index, "rows": len(atom_index),
                                  "error": index_error})

    isolated = kblib.isolated_libraries(manifests=manifests)
    shared = Shared(table)
    items = list(work.get("new") or []) + list(work.get("changed") or [])
    used = {it.get("id") for it in items if it.get("id")}
    n = 0
    for item in items:  # ids first, in manifest order, so they never depend on thread timing
        if not item.get("id"):
            while f"i{n + 1:03d}" in used:
                n += 1
            n += 1
            item["id"] = f"i{n:03d}"
            used.add(item["id"])
    known = kblib.libraries()

    def build(item):
        pb = PackBuilder(client, table, shared, isolated)
        read_errors = []
        lib = item.get("library") or kblib.library_of(item["raw_path"])
        toks = filename_tokens(item["raw_path"], stopwords(manifests.get(lib)))
        try:
            head = body_head(item["abs_path"])
        except (OSError, KeyError, TypeError) as e:
            head = ""
            read_errors.append({"id": item["id"], "raw_path": item["raw_path"], "error": str(e)})
        queries = list(dict.fromkeys(toks[:MAX_TOKEN_QUERIES]))
        if len(toks) > 1:
            queries.append(" ".join(toks[:8]))
        if head:
            queries.append(head[:HEAD_QUERY_CHARS])
        cands = pb.candidates(lib, queries) if lib in known else []
        blob = (" ".join(toks) + " " + head).lower()
        names = alias_names_in(blob, kblib.scope_alias_rows(table, lib, isolated))
        if len(toks) > 1:
            names.append(" ".join(toks))
        pack = {"id": item["id"], "raw_path": item["raw_path"], "library": lib,
                "family": item.get("family"),
                "change_kind": "changed" if item.get("prev_doc_id") else "new",
                "ledger_atoms": item.get("ledger_atoms") or [],
                "filename_tokens": toks, "candidates": cands,
                "aliases": pb.aliases(names),
                "neighbours": pb.neighbours([c["uid"] for c in cands]),
                "search_errors": pb.search_errors}
        p = packs_dir / f"{item['id']}.json"
        kblib.write_json(p, pack)
        item["pack_path"] = str(p)
        return pb, read_errors

    if workers > 1 and len(items) > 1:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            built = list(ex.map(build, items))
    else:
        built = [build(it) for it in items]
    written = len(built)
    read_errors = [e for _, errs in built for e in errs]
    pb_errors = [e for pb, _ in built for e in pb.errors]
    searches = sum(pb.searches for pb, _ in built)
    search_errors = sum(pb.search_errors for pb, _ in built)
    kblib.write_json(mpath, work)
    summary = {"packs_written": written, "items": len(items), "searches": searches,
               "search_errors": search_errors, "cache_hits": shared.hits,
               "workers": workers, "read_errors": len(read_errors),
               "alias_table": str(alias_path), "alias_rows": len(table),
               "alias_guards": str(guards_path), "guard_rows": len(guards)}
    summary.update(atom_index=str(index_path), atom_index_rows=len(atom_index))
    if guards_error:
        summary["guards_error"] = guards_error
    if index_error:
        summary["atom_index_error"] = index_error
    if args.out:
        kblib.write_json(args.out, {"summary": summary, "errors": pb_errors,
                                    "read_errors": read_errors})
    if not items:
        return summary, kblib.EXIT_VACUOUS
    if read_errors or (searches and search_errors == searches):
        return summary, kblib.EXIT_FAIL
    return summary, kblib.EXIT_OK


@kblib.stops_on_config_error
def main(argv=None, client=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--kb", help="the kb directory (default: kblib.kb_dir()); unused beyond paths")
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--packs-dir", required=True)
    ap.add_argument("--backend", choices=kbapi.BACKENDS)
    ap.add_argument("--out", help="full result JSON (errors per call)")
    ap.add_argument("--workers", type=int,
                    help=f"notes built at the same time (default {DEFAULT_WORKERS}, env {ENV_WORKERS}; 1 = one by one)")
    ap.add_argument("--call-timeout", type=float, dest="call_timeout",
                    help=f"seconds before one graph call is retried once, then counted as failed "
                         f"(default {DEFAULT_CALL_TIMEOUT}, env {ENV_TIMEOUT})")
    args = ap.parse_args(argv)
    try:
        summary, rc = run(args, client)
    except kblib.KblibError as e:
        kblib.emit_summary({"error": str(e)})
        return e.exit_code
    except (kbapi.KbapiError, NotImplementedError) as e:
        kblib.emit_summary({"error": f"{type(e).__name__}: {e}"})
        return kblib.EXIT_FAIL
    kblib.emit_summary(summary)
    return rc


if __name__ == "__main__":
    sys.exit(main())
