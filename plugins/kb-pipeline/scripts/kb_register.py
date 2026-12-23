#!/usr/bin/env python3
"""
kb_register.py — register new or changed raw notes under ``kb/_raw/<library>/``
as Documents, in ONE write-layer batch of ``register_document`` ops.

    kb_register.py --kb <kb> --manifest <path> [--library <lib>] [--dry-run] [--out <path>]
                   [--backend <name>]

``--manifest`` may be:
- a kb-extract summary (``tika_to_md.py``'s ``TIKA_SUMMARY_JSON`` object, as it
  writes it to ``<kb>/_state/logs/last-extract-summary.json``, or a log or text
  file holding a ``TIKA_SUMMARY_JSON: {…}`` line: the last such line counts);
  its ``new_notes`` and ``changed_notes`` are registered;
- a ``kb_detect.py`` manifest (``{new: [...], changed: [...]}``; both lists are
  registered, by each item's ``raw_path``, else ``abs_path``);
- a producer summary naming one note (``{raw_note, abs_path}`` as
  sessions_to_md.py prints it, or ``{raw_path}``);
- a JSON list of paths (or of objects with ``raw_path`` / ``abs_path``);
- a text file with one path per line (blank lines and ``#`` comments skipped).
Paths may be Knowledge-Base-relative (``kb/_raw/…``), relative to ``<kb>``
(``_raw/…``, as the producers print them) or absolute under the KB root.

``--library <lib>`` registers only the notes of that library; the others are
skipped (``skipped_other_library``), not refused, so one extract summary can be
registered library by library.

Every note must lie under ``kb/_raw/<library>/`` (one of the three libraries),
be a ``.md`` file that exists, and agree with any ``library`` its manifest entry
names; anything else is refused and listed (exit 1), and is never registered.
The body hash (``doc_id``) is computed from the file on disk now (the write
layer hashes the same file and the adapter refuses a mismatch). A note whose
Document (``document_by_id``) already lists this raw path is unchanged and
skipped. The rest go into one batch: stage → validate → promote (``--dry-run``:
stage → validate → discard). A batch that does not validate or promote is
discarded, so nothing is left staged. The write-layer batch kind is ``register``
(``build_status`` lists the last batch per kind).

Every registered note's body (the text after frontmatter, the part ``doc_id``
hashes) is snapshot to ``<kb>/_state/bodies/<doc_id>.md`` after promote, once:
an existing snapshot is never rewritten. Notes found already registered with
the same body get one too when it is missing. kb_detect.py points a changed
item's ``prev_body_path`` at the previous Document's snapshot, for the revision
analyst. ``--dry-run`` writes none.

Every registered note is also appended to ``<kb>/_state/registrations.jsonl``
(``{raw_path, doc_id, library, previous_doc_id, write_batch_id, at}``): kb-graph
API v1 cannot list the Documents at one raw path or in one library (request R2),
and kb_detect.py reads this log for changed and vanished notes.

Output ``{registered: [{raw_path, doc_id}], refused: [{path, reason}],
refused_paths: [path], unchanged: [...], batch_id, …}`` to ``--out``; without
``--out`` the lists ride in the summary line. In the one-line summary on stdout
``refused`` is the COUNT; ``refused_paths`` (always present, also with ``--out``)
lists the refused paths, and the ``--out`` JSON's ``refused`` list has each
reason (learning #48). Exit 0 registered (or would register) and nothing refused ·
1 any refusal, violation or write failure · 2 stop (no manifest file, config
missing, live backend not bound) · 3 nothing to register.
"""
import argparse
import json
import posixpath
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402
import kbapi  # noqa: E402
import kb_paths  # noqa: E402

BATCH_KIND = "register"      # the write-layer batch kind build_status reports per kind


def _entries_from_json(data):
    """Manifest JSON → list of ``{path, library?, doc_id?}``."""
    out = []

    def add(x):
        if isinstance(x, str):
            out.append({"path": x})
        elif isinstance(x, dict):
            p = x.get("raw_path") or x.get("raw_note") or x.get("abs_path")
            out.append({"path": p, "library": x.get("library"), "doc_id": x.get("doc_id")})
        else:
            out.append({"path": x})

    if isinstance(data, list):
        for x in data:
            add(x)
    elif isinstance(data, dict):
        if "new_notes" in data or "changed_notes" in data:     # kb-extract summary
            for key in ("new_notes", "changed_notes"):
                for x in data.get(key) or []:
                    add(x)
        elif ("new" in data or "changed" in data) and not isinstance(
                data.get("new", data.get("changed")), int):     # kb_detect manifest
            for key in ("new", "changed"):
                for x in data.get(key) or []:
                    add(x)
        elif any(k in data for k in ("raw_path", "raw_note", "abs_path")):
            add(data)
    return out


SUMMARY_TAG = "TIKA_SUMMARY_JSON:"


def extract_summary_line(text):
    """The last ``TIKA_SUMMARY_JSON: {…}`` line of a captured kb-extract run, parsed,
    or None when the text holds none."""
    found = None
    for line in text.splitlines():
        i = line.find(SUMMARY_TAG)
        if i < 0:
            continue
        try:
            found = json.loads(line[i + len(SUMMARY_TAG):].strip())
        except ValueError:
            continue
    return found if isinstance(found, dict) else None


def read_manifest(path):
    p = Path(path).expanduser()
    if not p.is_file():
        raise kblib.ManifestMissing(f"manifest {p} not found")
    text = kblib.read_text(p)
    if not text.strip():
        return []
    summary = extract_summary_line(text)
    if summary is not None:
        return _entries_from_json(summary)
    try:
        data = json.loads(text)
    except ValueError:
        return [{"path": line.strip()} for line in text.splitlines()
                if line.strip() and not line.strip().startswith("#")]
    return _entries_from_json(data)


def kb_relative(path, kb):
    """``(kb_relative_path, None)`` or ``(None, reason)``."""
    if not isinstance(path, str) or not path.strip():
        return None, "not a path"
    path = path.strip()
    root = kb.parent
    if path.startswith("/") or path.startswith("~"):
        rp = kb_paths.raw_path_of(path, kb)     # under the raw root, wherever it is
        if rp is not None:
            return rp, None
        try:
            rel = Path(path).expanduser().resolve().relative_to(root.resolve())
        except (ValueError, OSError):
            return None, "outside the Knowledge Base root"
        return rel.as_posix(), None
    p = path.replace("\\", "/")
    norm = posixpath.normpath(p)
    if norm != p.rstrip("/") or norm.startswith("..") or "/../" in f"/{norm}/":
        return None, "not a normalised relative path"
    if norm.startswith("_raw/"):
        norm = f"{kblib.KB_DIRNAME}/{norm}"
    return norm, None


def plan(entries, kb, only_library=None, skipped=None):
    """Split manifest entries into (candidates, refused). With ``only_library``,
    notes of another library go to ``skipped`` (a list) and are neither."""
    candidates, refused, seen = [], [], set()
    for e in entries:
        raw, why = kb_relative(e.get("path"), kb)
        shown = e.get("path")
        if raw is None:
            refused.append({"path": shown, "reason": why})
            continue
        lib = kblib.library_of(raw)
        if lib is None:
            refused.append({"path": shown, "raw_path": raw,
                            "reason": "not under kb/_raw/<library>/ for a configured "
                                      f"library ({', '.join(kblib.libraries())})"})
            continue
        if only_library and lib != only_library:
            if skipped is not None and raw not in skipped:
                skipped.append(raw)
            continue
        if e.get("library") and e["library"] != lib:
            refused.append({"path": shown, "raw_path": raw,
                            "reason": f"manifest says library {e['library']!r}, path says {lib!r}"})
            continue
        if not raw.endswith(".md"):
            refused.append({"path": shown, "raw_path": raw, "reason": "not a .md raw note"})
            continue
        if raw in seen:
            continue
        seen.add(raw)
        abs_path = kb_paths.disk_path(raw, kb)
        if not abs_path.is_file():
            refused.append({"path": shown, "raw_path": raw, "reason": "file not found"})
            continue
        doc_id = kblib.file_body_sha256(abs_path)
        c = {"raw_path": raw, "library": lib, "doc_id": doc_id,
             "file_name": posixpath.basename(raw)}
        if e.get("doc_id") and e["doc_id"] != doc_id:
            c["manifest_doc_id"] = e["doc_id"]
        candidates.append(c)
    return candidates, refused


def snapshot_bodies(kb, notes):
    """Write ``<kb>/_state/bodies/<doc_id>.md`` for each ``{raw_path, doc_id}``
    whose snapshot is missing. Returns the doc_ids written."""
    written = []
    bodies = Path(kb) / kblib.STATE_DIRNAME / "bodies"
    for n in notes:
        doc_id = n.get("doc_id")
        if not doc_id:
            continue
        dest = bodies / f"{doc_id}.md"
        if dest.exists():
            continue
        src = kb_paths.disk_path(n["raw_path"], Path(kb))
        try:
            text = kblib.read_text(src)
        except OSError:
            continue
        if kblib.body_sha256(text) != doc_id:
            continue          # the file changed since it was hashed: no wrong snapshot
        _, body = kblib.split_frontmatter(text)
        bodies.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".tmp")
        tmp.write_text(body, encoding="utf-8")
        tmp.replace(dest)
        written.append(doc_id)
    return written


def run_batch(client, ops, reason, dry_run):
    """stage → validate → promote (or discard). Returns a result dict; never
    leaves the batch staged unless discard itself fails."""
    res = {"batch_id": None, "validate": None, "promoted": False, "discarded": False,
           "violations": [], "error": None}
    bid = client.stage_batch(ops, reason, kind=BATCH_KIND)
    res["batch_id"] = bid
    keep = False
    try:
        report = client.validate_batch(bid)
        res["validate"] = {"ok": bool(report.get("ok")), "checked": report.get("checked", 0)}
        for r in report.get("op_results") or []:
            for v in r.get("violations") or []:
                res["violations"].append({"index": r.get("index"),
                                          "raw_path": ops[r["index"]]["raw_path"]
                                          if isinstance(r.get("index"), int)
                                          and r["index"] < len(ops) else None,
                                          "code": v.get("code"), "message": v.get("message")})
        for g in report.get("gates") or []:
            for f in g.get("failures") or []:
                res["violations"].append({"index": f.get("index"), "code": f"gate:{g.get('name')}",
                                          "message": f.get("message")})
        if not res["validate"]["ok"] or dry_run:
            return res
        result = client.promote_batch(bid)
        res["promoted"] = True
        res["promote"] = {"status": result.get("status"),
                          "documents": result.get("documents", {}),
                          "revisions": len(result.get("revisions") or [])}
        keep = True
        return res
    except kbapi.BatchRejected as e:
        res["error"] = f"promote rejected: {e}"
        return res
    finally:
        if not keep:
            try:
                client.discard_batch(bid)
                res["discarded"] = True
            except kbapi.KbapiError as e:
                res["error"] = (res["error"] or "") + f" discard of {bid} failed: {e}"


@kblib.stops_on_config_error
def main(argv=None, client=None):
    ap = argparse.ArgumentParser(description="Register raw notes under kb/_raw/<library>/ "
                                             "as Documents (one batch).")
    ap.add_argument("--kb", help="the kb dir (default: <KB root>/kb)")
    ap.add_argument("--manifest", required=True,
                    help="kb_detect manifest, producer summary, JSON list or path-per-line file")
    ap.add_argument("--library", help="register only this library's notes; skip the rest")
    ap.add_argument("--dry-run", action="store_true", help="validate, then discard")
    ap.add_argument("--out", help="full JSON result")
    ap.add_argument("--backend", choices=kbapi.BACKENDS)
    args = ap.parse_args(argv)
    kb = Path(args.kb).expanduser() if args.kb else kblib.kb_dir()
    result = {"kb": str(kb), "manifest": args.manifest, "dry_run": args.dry_run,
              "library": args.library,
              "registered": [], "refused": [], "refused_paths": [], "unchanged": [],
              "skipped_other_library": [], "batch_id": None}

    def finish(code, **extra):
        result.update(extra)
        result["refused_paths"] = [r.get("raw_path") or r.get("path") for r in result["refused"]]
        summary = {"registered": len(result["registered"]), "refused": len(result["refused"]),
                   "refused_paths": result["refused_paths"],
                   "unchanged": len(result["unchanged"]),
                   # learning #8: "unchanged" = already a Document (detect's registered: true)
                   "already_registered": len(result["unchanged"]), "batch_id": result["batch_id"],
                   "dry_run": args.dry_run, "exit": code}
        if result.get("would_register") is not None:
            summary["would_register"] = len(result["would_register"])
        if args.library:
            summary["library"] = args.library
            summary["skipped_other_library"] = len(result["skipped_other_library"])
        if result.get("error"):
            summary["error"] = result["error"]
        if args.out:
            kblib.write_json(args.out, result)
            summary["out"] = args.out
        else:
            for k in ("registered", "refused", "violations"):
                if result.get(k):
                    summary[k + "_list"] = result[k]
        kblib.emit_summary(summary)
        return code

    if args.library and args.library not in kblib.libraries():
        return finish(kblib.EXIT_STOP, error=f"unknown library {args.library!r} "
                                             f"(one of {', '.join(kblib.libraries())})")
    try:
        entries = read_manifest(args.manifest)
    except kblib.KblibError as e:
        return finish(e.exit_code, error=str(e))
    candidates, refused = plan(entries, kb, args.library, result["skipped_other_library"])
    result["refused"] = refused
    if not candidates:
        return finish(kblib.EXIT_FAIL if refused else kblib.EXIT_VACUOUS,
                      error=None if refused else "nothing to register")
    try:
        if client is None:
            if argv is None:
                kbapi.reexec_if_needed(args.backend)
            client = kbapi.connect(backend=args.backend)
        todo = []
        logged = {}
        for r in kblib.read_registrations(kb):
            logged.setdefault(r["raw_path"], []).append(r["doc_id"])
        for c in candidates:
            same = client.document_by_id(c["doc_id"])
            if same is not None and c["raw_path"] in (same.get("raw_paths") or []):
                result["unchanged"].append({"raw_path": c["raw_path"], "doc_id": c["doc_id"]})
                continue
            try:
                cur = client.document_by_raw_path(c["raw_path"])
                prev = cur.get("doc_id") if cur is not None else None
            except kbapi.Unsupported:      # several Documents at the path (R2): the log
                prev = next((d for d in reversed(logged.get(c["raw_path"], []))
                             if d != c["doc_id"]), None)
            if prev and prev != c["doc_id"]:
                c["previous_doc_id"] = prev
            todo.append(c)
        if not todo:
            if not args.dry_run:
                result["bodies_written"] = len(snapshot_bodies(kb, result["unchanged"]))
            return finish(kblib.EXIT_FAIL if refused else kblib.EXIT_VACUOUS,
                          error=None if refused else "nothing to register: every note is "
                                                     "already registered with this body")
        ops = [{"op": "register_document", "raw_path": c["raw_path"], "library": c["library"],
                "doc_id": c["doc_id"], "file_name": c["file_name"]} for c in todo]
        libs = sorted({c["library"] for c in todo})
        reason = (f"register {len(ops)} raw note(s) in {', '.join(libs)}"
                  + (" (dry run)" if args.dry_run else ""))
        res = run_batch(client, ops, reason, args.dry_run)
    except kblib.KblibError as e:
        return finish(e.exit_code, error=str(e))
    except NotImplementedError as e:
        return finish(kblib.EXIT_STOP, error=f"live backend not available: {e}")
    except kbapi.KbapiError as e:
        return finish(kblib.EXIT_FAIL, error=f"{type(e).__name__}: {e}")
    result["batch_id"] = res["batch_id"]
    result["validate"] = res["validate"]
    result["violations"] = res["violations"]
    result["discarded"] = res["discarded"]
    listed = [{k: c[k] for k in ("raw_path", "doc_id", "library", "previous_doc_id",
                                 "manifest_doc_id") if k in c} for c in todo]
    if res["promoted"]:
        result["registered"] = listed
        for c in listed:
            kblib.append_registration(kb, {"raw_path": c["raw_path"], "doc_id": c["doc_id"],
                                           "library": c.get("library"),
                                           "previous_doc_id": c.get("previous_doc_id"),
                                           "write_batch_id": res["batch_id"],
                                           "at": kblib.now_iso()})
        result["promote"] = res.get("promote")
        result["bodies_written"] = len(snapshot_bodies(kb, listed + result["unchanged"]))
    elif args.dry_run and res["validate"] and res["validate"]["ok"]:
        result["would_register"] = listed
    if res["error"]:
        result["error"] = res["error"]
    validate = res["validate"] or {}
    if validate and validate.get("checked") == 0:
        return finish(kblib.EXIT_VACUOUS, error="the write layer checked nothing")
    ok = bool(validate.get("ok")) and (res["promoted"] or args.dry_run) and not res["error"]
    return finish(kblib.EXIT_OK if ok and not refused else kblib.EXIT_FAIL)


if __name__ == "__main__":
    sys.exit(main())
