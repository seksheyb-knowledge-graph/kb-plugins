#!/usr/bin/env python3
"""
kb_detect.py — diff ``<kb>/_raw/<library>/`` against the graph's Documents.

Ported from wiki-pipeline's ``detect_changes.py`` (docs/cli.md, "Detect and
register"). The ledger is the graph: per library, one bulk read
``documents_with_ledger`` (every Document under the library's folder with its ledger
rows, kb-graph request R2, backlog #75), then every note is classified in memory.
When the backend cannot list Documents it falls back to ``document_with_ledger`` (the
Document and its ledger rows in one lookup) per note; the output is the same. Earlier
Documents at a raw path come from the graph when it can list them (kb-graph
request R2), else from ``<kb>/_state/registrations.jsonl`` (kb_register.py's log)
plus the one Document API v1 ``find_document`` names by path.

    kb_detect.py --kb <kb> --out <work>/manifest.json [--backend <backend>]
                 [--library <lib> [--folder <path> ...]] [--cache <path> | --no-cache]

Every note under ``<kb>/_raw/<library>/**/*.md`` (``<library>`` one of the
graph's configured libraries, ``kblib.libraries()``) becomes an item ``{id,
raw_path, abs_path, library, family, doc_id, mtime, size, empty, source_path}``
classified as:

- **new**       no Document at this raw path; or the Document at this raw path
                has this ``doc_id`` but no FED and no LEDGER rows (registered by
                kb_register.py, never ingested: a crash between register and
                promote never hides a note) — then ``registered: true``;
- **changed**   a Document at this raw path with a different ``doc_id``; the item
                also carries ``prev_doc_id``, ``ledger_status``, ``ledger_atoms``
                (uids the previous Document FED) and ``prev_body_path`` (the
                previous body snapshot ``<kb>/_state/bodies/<prev_doc_id>.md``
                kb_register.py wrote, or null). A registered-never-ingested
                Document whose raw path also belongs to an earlier Document with
                ledger rows is ``changed`` against that earlier one, with
                ``registered: true``;
- **unchanged** counted only (a Document with this ``doc_id`` and ledger rows);
- **vanished**  a Document with a ``kb/_raw/`` raw path whose file is gone
                (report only; nothing is written).

A ``.md`` file under ``<kb>/_raw/`` but outside the three library folders is
listed in ``outside`` and never classified (kb_register refuses it). Items
(new + changed) get ids ``i001``, ``i002`` … in mtime order and carry
``registered`` (true when the note's current body is already a Document). Every
note is hashed (A40: API v1 Documents carry no size or mtime), unless the detect
cache (``<kb>/_state/detect-cache.json``, ``--cache`` to move it) holds its raw path
with the same ``mtime_ns`` and size: then its ``doc_id`` is reused unread (a cached
note that turns out new or changed is read for its frontmatter). The cache
(``{version, entries: {raw_path: [mtime_ns, size, doc_id]}}``) is rewritten
atomically after each run; ``--no-cache`` neither reads nor writes it. The output is
the same with or without it; ``counts.hashed`` and ``counts.cache_hits`` say which
notes were read. ``--library`` (repeatable) limits the walk, the hashing and the
vanished check to those libraries' folders; ``outside`` is then empty and the
output carries ``libraries`` (learning #63). ``--folder`` (repeatable; only with
exactly one ``--library``) narrows that further to folders of the library, each
relative to ``_raw/<library>/`` (e.g. ``Case Studies``): the walk, the hashing and the
vanished check skip every other path of the library (a Document outside the folders is
never reported vanished), and the output carries ``folders``. A folder that does not
exist under the library stops the run (exit 2). A note the graph
cannot classify (several Documents at its path and no log row naming them) is
listed in ``errors``, never guessed.

Output (``--out``): ``{kb, generated_at, new, changed, vanished, unchanged,
outside, errors, split, counts, earlier_documents_from}``. stdout: one JSON summary line.
Exit: 0 clean · 1 errors (unreadable notes, graph errors) · 2 stop (no kb dir,
no config, no manifest) · 3 nothing to classify.
"""
import argparse
import datetime
import json
import os
import re
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402
import kbapi  # noqa: E402
import kb_paths  # noqa: E402

EMPTY_KEYS = ("extraction_status", "media_status")
_FM_LINE = re.compile(r"^([A-Za-z0-9_-]+)[ \t]*:[ \t]*(.*?)[ \t]*$")


# ------------------------------------------------------------------ helpers

def fm_scalars(text):
    """Top-level ``key: value`` scalars of a note's frontmatter (no YAML needed).

    Only unindented lines count; quotes around a value are stripped; a value
    that opens a block (``key:`` with nothing after it) maps to ``""``.
    """
    fm, _ = kblib.split_frontmatter(text)
    out = {}
    if fm is None:
        return out
    for line in fm.splitlines():
        m = _FM_LINE.match(line)
        if not m or m.group(1) in out:
            continue
        v = m.group(2)
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        out[m.group(1)] = v
    return out


def is_empty(fm):
    """True when ``extraction_status`` or ``media_status`` is set to anything but
    ``transcribed`` (tika/media placeholders for empty or failed extractions)."""
    for k in EMPTY_KEYS:
        v = fm.get(k)
        if v is not None and v.strip().strip("'\"").lower() != "transcribed":
            return True
    return False


def iso_mtime(ts):
    return datetime.datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def raw_path_of(kb, p):
    """KB-relative raw path: ``kb/_raw/…`` (POSIX), for a file under the raw root
    (``kb_paths.raw_root``: ``KB_RAW_ROOT``, else ``<kb>/_raw``)."""
    raw = kb_paths.raw_root(kb)
    return kb_paths.RAW_PREFIX + p.relative_to(raw).as_posix()


def ledger_summary(client, doc_id, rows=None):
    """(status of the latest ledger row, uids the Document FED, in order)."""
    rows = (client.ledger(doc_id) or []) if rows is None else rows
    status = rows[-1].get("status") if rows else None
    atoms = []
    for r in rows:
        if r.get("kind") == "FED" and r.get("uid") and r["uid"] not in atoms:
            atoms.append(r["uid"])
    return status, atoms


def is_split(path):
    """True when the note at ``path`` was cut into parts that together hold all of it."""
    if not (path.parent / f"{path.stem}-parts").is_dir():
        return False
    import kb_split_doc                       # it imports this module
    return kb_split_doc.already_split(path)


class FolderError(kblib.KblibError):
    """A ``--folder`` that cannot be used: stops the run (exit 2), never an empty run."""

    exit_code = kblib.EXIT_STOP


def check_folders(kb, libraries, folders):
    """Normalised ``--folder`` values (POSIX, relative to ``_raw/<library>/``, no
    duplicates, in the order given). ``FolderError`` unless exactly one library is
    given and every folder is a relative path that exists under it."""
    if not folders:
        return None
    if not libraries or len(libraries) != 1:
        raise FolderError("--folder needs exactly one --library")
    lib_dir = kb_paths.raw_root(kb) / libraries[0]
    out = []
    for f in folders:
        rel = Path(str(f).replace("\\", "/").strip().strip("/")).as_posix()
        parts = rel.split("/")
        if rel in ("", ".") or Path(f).is_absolute() or ".." in parts:
            raise FolderError(f"--folder must be a folder inside _raw/{libraries[0]}/, "
                              f"relative to it: {f!r}")
        if not (lib_dir / rel).is_dir():
            raise FolderError(f"--folder not found under _raw/{libraries[0]}/: {rel}")
        if rel not in out:
            out.append(rel)
    return out


def in_folders(rp, lib, folders):
    """True when raw path ``rp`` lies under one of ``folders`` of ``lib`` (all of it
    when ``folders`` is None)."""
    if folders is None:
        return True
    return any(rp.startswith(f"{kb_paths.RAW_PREFIX}{lib}/{f}/") for f in folders)


def scan(kb, libraries=None, folders=None):
    """Every visible ``*.md`` under the raw root (hidden parts skipped), sorted. With
    ``libraries``, only under ``<raw root>/<library>/`` for those (learning #63): the
    walk, and so the hashing, never enters the other folders. With ``folders`` (one
    library), only under ``<raw root>/<library>/<folder>/`` for those."""
    raw = kb_paths.raw_root(kb)
    if not raw.is_dir():
        return []
    roots = [raw] if libraries is None else [raw / lib for lib in libraries]
    if folders:
        roots = [roots[0] / f for f in folders]
    out = []
    for root in roots:
        if not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            for f in sorted(filenames):
                if f.startswith(".") or not f.lower().endswith(".md"):
                    continue
                out.append(Path(dirpath) / f)
    return sorted(set(out)) if libraries is not None else out


# ------------------------------------------------------------------ the cache

CACHE_NAME = "detect-cache.json"
CACHE_VERSION = 1


def cache_path(kb):
    return Path(kb) / kblib.STATE_DIRNAME / CACHE_NAME


def load_cache(path):
    """``{raw_path: [mtime_ns, size, doc_id]}``; an absent or unreadable cache is
    empty (it only saves work: every miss re-reads and re-hashes)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    ent = data.get("entries") if isinstance(data, dict) else None
    if not isinstance(ent, dict):
        return {}
    return {k: v for k, v in ent.items()
            if isinstance(v, list) and len(v) == 3 and isinstance(v[0], int)
            and isinstance(v[1], int) and isinstance(v[2], str)}


def _connect(args, client):
    if client is not None:
        return client
    kbapi.reexec_if_needed(args.backend)
    return kbapi.connect(backend=args.backend)


# --------------------------------------------------------------------- main

def body_snapshot(kb, doc_id):
    """``<kb>/_state/bodies/<doc_id>.md`` as a string when kb_register.py wrote it."""
    if not doc_id:
        return None
    p = Path(kb) / kblib.STATE_DIRNAME / "bodies" / f"{doc_id}.md"
    return str(p) if p.is_file() else None


def detect(kb, client, manifests=None, libraries=None, cache=None, folders=None):
    """Classify every raw note (of ``libraries``, and of ``folders`` of that one library,
    when given). Returns the manifest dict
    (no I/O besides reads). ``cache``: ``{raw_path: [mtime_ns, size, doc_id]}`` from an
    earlier run; a note whose mtime_ns and size match reuses its doc_id unread unless
    it turns out new or changed. The fresh entries are in ``result["_cache"]``."""
    manifests = {} if manifests is None else manifests
    libs = list(kblib.libraries()) if libraries is None else list(libraries)
    cache = cache or {}
    fresh = {}
    new, changed, outside, errors, split = [], [], [], [], []
    unchanged = hashed = cache_hits = 0
    seen = set()
    graph_index = {}          # lib -> {raw_path: [doc_id, ...]} or None (R2 missing)
    bulk = {}                 # lib -> {doc_id: (doc, ledger rows)} or None (per note)
    log = None
    sources = set()

    def registrations():
        nonlocal log
        if log is None:
            log = {}
            for r in kblib.read_registrations(kb):
                log.setdefault(r["raw_path"], [])
                if r["doc_id"] not in log[r["raw_path"]]:
                    log[r["raw_path"]].append(r["doc_id"])
        return log

    def index(lib):
        """{raw_path: [doc_id, ...]} from the graph when it can list Documents."""
        if lib not in graph_index:
            try:
                idx = {}
                for d in client.documents(lib) or []:
                    for p in d.get("raw_paths") or []:
                        idx.setdefault(p, []).append(d.get("doc_id"))
                graph_index[lib] = idx
            except kbapi.Unsupported:
                graph_index[lib] = None
        return graph_index[lib]

    def bulk_docs(lib):
        """The library's Documents with their ledger rows in one paged read (#75), or
        None when the backend cannot list them (then every lookup is per note)."""
        if lib not in bulk:
            try:
                bulk[lib] = client.documents_with_ledger(lib)
            except kbapi.Unsupported:
                bulk[lib] = None
        return bulk[lib]

    def with_ledger(lib, doc_id, exact=False):
        """``client.document_with_ledger(doc_id)``, answered from the bulk read. A miss
        there means no Document with this body has a raw path under the library's
        folder, which is all the note loop asks; ``exact`` (the vanished check) asks
        the graph on a miss instead."""
        m = bulk_docs(lib)
        if m is not None:
            hit = m.get(doc_id)
            if hit is not None:
                return hit
            if not exact:
                return None, []
        return client.document_with_ledger(doc_id)

    def ledger_of(lib, doc_id):
        """``client.ledger(doc_id)``, from the bulk read when it holds the Document."""
        m = bulk_docs(lib)
        hit = m.get(doc_id) if m is not None else None
        return hit[1] if hit is not None else (client.ledger(doc_id) or [])

    def docs_at(lib, rp):
        """doc_ids registered at ``rp``, oldest first: from the graph (R2), else
        the registration log plus the one Document API v1 can name by path."""
        idx = index(lib)
        if idx is not None:
            sources.add("graph")
            return list(idx.get(rp, []))
        sources.add("registration log")
        ids = list(registrations().get(rp, []))
        try:
            d = client.document_by_raw_path(rp)
        except kbapi.Unsupported:
            if not ids:           # several Documents, none named by the log: never guess
                raise
            d = None
        if d is not None and d.get("doc_id") not in ids:
            ids.append(d.get("doc_id"))
        return ids

    def earlier_ingested(lib, rp, doc_id):
        """The latest other Document at ``rp`` that has ledger rows, or None."""
        for other in reversed(docs_at(lib, rp)):
            if other and other != doc_id:
                rows = ledger_of(lib, other)
                if rows:
                    return other, rows
        return None, None

    def mark_changed(item, prev, rows):
        item["prev_doc_id"] = prev
        item["ledger_status"], item["ledger_atoms"] = ledger_summary(client, prev, rows)
        item["prev_body_path"] = body_snapshot(kb, prev)
        changed.append(item)

    def manifest(lib):
        if lib not in manifests:
            manifests[lib] = kblib.load_manifest(lib, client=client)  # ManifestMissing -> 2
        return manifests[lib]

    for p in scan(kb, None if libraries is None else libs, folders):
        rp = raw_path_of(kb, p)
        lib = kblib.library_of(rp)
        if lib is None:
            outside.append({"raw_path": rp, "abs_path": str(p),
                            "reason": "not under kb/_raw/<library>/ for a known library"})
            continue
        if lib not in libs or not in_folders(rp, lib, folders):
            continue
        seen.add(rp)
        try:
            st = p.stat()
            hit = cache.get(rp)
            if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
                text, doc_id = None, hit[2]
                cache_hits += 1
            else:
                text = kblib.read_text(p)
                hashed += 1               # A40: API v1 Documents carry no size or mtime
                doc_id = kblib.body_sha256(text)
        except OSError as e:
            errors.append({"raw_path": rp, "error": f"unreadable: {e}"})
            continue
        fresh[rp] = [st.st_mtime_ns, st.st_size, doc_id]
        registered = False
        try:
            doc, rows = with_ledger(lib, doc_id)   # in memory (#75), else one lookup (#63b)
            if doc is not None and rp in (doc.get("raw_paths") or []):
                rows = rows or []
                if rows:
                    unchanged += 1
                    continue
                # registered, never ingested (no FED, no LEDGER): never hide it
                registered = True
                prev, prev_rows = earlier_ingested(lib, rp, doc_id)
            else:
                prev = None
                for other in reversed(docs_at(lib, rp)):
                    if other and other != doc_id:
                        prev = other
                        break
                prev_rows = ledger_of(lib, prev) if prev else None
        except kbapi.Unsupported as e:
            errors.append({"raw_path": rp, "error": f"graph cannot answer: {e}"})
            continue
        if text is None:                  # a cache hit that needs an item: read it now
            try:
                text = kblib.read_text(p)
            except OSError as e:
                errors.append({"raw_path": rp, "error": f"unreadable: {e}"})
                continue
            if kblib.body_sha256(text) != doc_id:   # changed under the same mtime/size
                fresh.pop(rp, None)
                errors.append({"raw_path": rp, "error": "body changed during detect; re-run"})
                continue
        if is_split(p):                   # its parts are ingested instead (kb_split_doc.py)
            split.append(rp)
            continue
        fm = fm_scalars(text)
        item = {"raw_path": rp, "abs_path": str(p), "library": lib,
                "family": kblib.source_family(manifest(lib), rp),
                "doc_id": doc_id, "mtime": iso_mtime(st.st_mtime), "size": st.st_size,
                "empty": is_empty(fm), "source_path": fm.get("source_path") or None,
                "registered": registered, "_ts": st.st_mtime}
        if prev is None:
            new.append(item)
        else:
            mark_changed(item, prev, prev_rows)

    vanished, listed = [], set()
    for lib in libs:
        idx = index(lib)
        if idx is None:
            candidates = {rp: ids for rp, ids in registrations().items()
                          if kblib.library_of(rp) == lib}
        else:
            candidates = idx
        for rp in sorted(candidates):
            if (rp in listed or rp in seen or kblib.library_of(rp) != lib
                    or not in_folders(rp, lib, folders)):
                continue
            if kb_paths.disk_path(rp, kb).exists():
                continue
            ids = [d for d in candidates[rp] if d]
            cur = cur_rows = None
            for d in reversed(ids):
                cur, cur_rows = with_ledger(lib, d, exact=True)
                if cur is not None:
                    break
            if cur is None:
                continue
            listed.add(rp)
            status, atoms = ledger_summary(client, cur["doc_id"], cur_rows or [])
            vanished.append({"raw_path": rp, "library": lib, "doc_id": cur["doc_id"],
                             "ledger_status": status, "ledger_atoms": atoms})
    vanished.sort(key=lambda v: v["raw_path"])

    items = sorted(new + changed, key=lambda i: (i["_ts"], i["raw_path"]))
    for n, it in enumerate(items, 1):
        it["id"] = f"i{n:03d}"
        del it["_ts"]
    order = {it["raw_path"]: k for k, it in enumerate(items)}
    new.sort(key=lambda i: order[i["raw_path"]])
    changed.sort(key=lambda i: order[i["raw_path"]])

    counts = {"new": len(new), "changed": len(changed), "vanished": len(vanished),
              "unchanged": unchanged, "outside": len(outside), "errors": len(errors),
              "empty": sum(1 for i in items if i["empty"]), "split": len(split), "hashed": hashed,
              "cache_hits": cache_hits}
    out = {"kb": str(kb), "generated_at": kblib.now_iso(), "new": new, "changed": changed,
           "vanished": vanished, "unchanged": unchanged, "outside": outside, "split": split,
           "errors": errors, "counts": counts,
           "earlier_documents_from": sorted(sources) or ["graph"], "_cache": fresh}
    if libraries is not None:
        out["libraries"] = libs
    if folders:
        out["folders"] = list(folders)
    return out


def save_cache(path, old, fresh, libraries, folders=None):
    """Atomically write the cache: ``fresh`` for the libraries (and folders) scanned,
    ``old``'s rows kept for the others (a ``--library`` run never forgets another
    library, a ``--folder`` run never forgets the library's other folders)."""
    keep = {rp: v for rp, v in old.items()
            if libraries is not None and (kblib.library_of(rp) not in libraries
                                          or not in_folders(rp, kblib.library_of(rp), folders))}
    keep.update(fresh)
    kblib.write_json(path, {"version": CACHE_VERSION,
                            "entries": dict(sorted(keep.items()))})


@kblib.stops_on_config_error
def main(argv=None, client=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--kb", help="the kb directory (default: kblib.kb_dir())")
    ap.add_argument("--out", required=True, help="manifest JSON path")
    ap.add_argument("--backend", choices=kbapi.BACKENDS)
    ap.add_argument("--library", action="append", choices=kblib.library_choices(),
                    help="only this library's notes (repeatable); the walk, the hashing "
                         "and the vanished check skip the others, and ``outside`` is not "
                         "listed")
    ap.add_argument("--folder", action="append",
                    help="only this folder of the one --library, relative to "
                         "_raw/<library>/ (repeatable; error without exactly one --library "
                         "or when the folder does not exist); the walk, the hashing and "
                         "the vanished check skip the library's other paths")
    ap.add_argument("--cache", help=f"the detect cache (default: <kb>/_state/{CACHE_NAME})")
    ap.add_argument("--no-cache", action="store_true",
                    help="neither read nor write the cache: read and hash every note")
    args = ap.parse_args(argv)
    kb = Path(args.kb).expanduser() if args.kb else kblib.kb_dir()
    summary = {"out": args.out}
    try:
        if not kb.is_dir():
            summary["error"] = f"kb directory not found: {kb}"
            kblib.emit_summary(summary)
            return kblib.EXIT_STOP
        libs = None
        if args.library:
            known = list(kblib.libraries())
            bad = [x for x in args.library if x not in known]
            if bad:
                raise kblib.KblibError(f"unknown library: {', '.join(bad)}")
            libs = [x for x in known if x in args.library]
        folders = check_folders(kb, libs, args.folder)
        cpath = Path(args.cache).expanduser() if args.cache else cache_path(kb)
        old = {} if args.no_cache else load_cache(cpath)
        client = _connect(args, client)
        result = detect(kb.resolve(), client, libraries=libs, cache=old, folders=folders)
        fresh = result.pop("_cache")
        if not args.no_cache:
            save_cache(cpath, old, fresh, libs, folders)
            summary["cache"] = str(cpath)
    except kblib.KblibError as e:
        summary["error"] = str(e)
        kblib.emit_summary(summary)
        return e.exit_code
    except (kbapi.KbapiError, NotImplementedError) as e:
        summary["error"] = f"{type(e).__name__}: {e}"
        kblib.emit_summary(summary)
        return kblib.EXIT_FAIL
    kblib.write_json(args.out, result)
    c = result["counts"]
    summary.update(counts=c)
    kblib.emit_summary(summary)
    if c["errors"]:
        return kblib.EXIT_FAIL
    if not (c["new"] or c["changed"] or c["unchanged"] or c["vanished"] or c["split"]):
        return kblib.EXIT_VACUOUS
    return kblib.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
