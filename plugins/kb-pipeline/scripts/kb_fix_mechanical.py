#!/usr/bin/env python3
"""
kb_fix_mechanical.py — coordinator-only mechanical repairs of a sub-batch's staged
ops files, no content change (proposal D4; a field the library forbids is dropped).

    kb_fix_mechanical.py fix         --work <W>
    kb_fix_mechanical.py fill-titles --work <W> --from <author task output> [...]

``fix`` (every ``<W>/staging/<item>.ops.json``):

1. ``sources`` entries anywhere in an op (``fields``, ``patch.fields``,
   ``append_lines.sources``) are put in the library's contract form: leading ``/``
   and a ``kb/_raw/<lib>/``, ``_raw/<lib>/`` or ``<lib>/`` prefix (any configured
   library, ``kblib.libraries()``) and a trailing ``.md`` are stripped; when the
   library's manifest ``sources_rule.forms`` has ``basename`` and no ``raw_path``,
   only the last path part is kept. The op's library is ``create_atom.library``,
   else the file's ``library``, else the one its ``raw_path`` names.
2. A ``create_atom`` with no ``fields.sources`` gets the file's ``raw_path`` in that form.
3. An ``update_atom`` ``patch.sections`` given as ``[[heading, text]]`` becomes a map.
4. A section text that holds a ``## Heading`` line is split there: the tail becomes
   (or is appended to) that heading's own section.
5. A field the library manifest's ``forbidden_fields`` lists is removed from a create's
   ``fields`` or an update's ``patch.fields`` (the write layer would refuse it).

``fill-titles``: a ``create_atom`` with no ``fields.title`` gets the title the SAME
author reported for that ref in its return (``manifests[].atoms[]`` with ``op:
create_atom``, ``ref_or_uid``, ``title``; the task output's ``result`` or the top
level; a file that is not one JSON document is read from its last JSON line). A title
is never invented: refs with none are listed as ``missing``.

Writers keep a one-time ``<file>.bak``. Output: one JSON summary line with each change.

Exit codes: 0 done (changes or none) · 1 an input file is unreadable · 2 stop (work
dir missing, config) · 3 vacuous (no staging files).
"""
import argparse
import json
import re
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402
import kb_promote_tools as T  # noqa: E402

_HEADING_LINE = re.compile(r"(?m)^## +(.+?)\s*$")


class Stop(Exception):
    pass


# --------------------------------------------------------------------- sources

def _basename_only(library, cache):
    """True when ``library``'s manifest names the ``basename`` source form and not
    ``raw_path`` (unknown or unreadable manifest: False)."""
    if library not in cache:
        try:
            forms = ((kblib.load_manifest(library).get("sources_rule") or {}).get("forms")
                     or {})
        except Exception:          # no manifest served: keep the path form
            forms = {}
        cache[library] = "basename" in forms and "raw_path" not in forms
    return cache[library]


def norm_source(s, library=None, libraries=(), basename=False):
    """One ``sources`` entry in contract form (module doc, step 1)."""
    if not isinstance(s, str):
        return s
    t = s.strip().replace("\\", "/").lstrip("/")
    for lib in sorted(libraries, key=len, reverse=True):
        for pre in (f"kb/_raw/{lib}/", f"_raw/{lib}/", f"{lib}/"):
            if t.startswith(pre):
                t = t[len(pre):]
                break
        else:
            continue
        break
    if t.endswith(".md"):
        t = t[:-3]
    if basename:
        t = t.rstrip("/").rsplit("/", 1)[-1]
    return t


def _walk_sources(node, fn):
    hit = False
    if isinstance(node, dict):
        for k, v in node.items():
            if k == "sources" and isinstance(v, list):
                nv = [fn(x) for x in v]
                if nv != v:
                    node[k] = nv
                    hit = True
            else:
                hit = _walk_sources(v, fn) or hit
    elif isinstance(node, list):
        for v in node:
            hit = _walk_sources(v, fn) or hit
    return hit


# ------------------------------------------------------------- forbidden fields

def _forbidden(library, cache):
    """The library manifest's ``forbidden_fields`` (empty when no manifest is served)."""
    if library not in cache:
        try:
            cache[library] = list(kblib.load_manifest(library).get("forbidden_fields") or [])
        except Exception:          # no manifest served: drop nothing
            cache[library] = []
    return cache[library]


def _drop_forbidden(op, banned):
    """Remove the fields ``banned`` names from a create's ``fields`` or an update's
    ``patch.fields`` (``provenance`` also covers ``provenance_*``). Returns their names."""
    if op.get("op") == "create_atom":
        f = op.get("fields")
    elif op.get("op") == "update_atom" and isinstance(op.get("patch"), dict):
        f = op["patch"].get("fields")
    else:
        return []
    if not isinstance(f, dict):
        return []
    gone = [k for k in f
            if ("provenance" if k.startswith("provenance_") else k) in banned]
    for k in gone:
        del f[k]
    return gone


# -------------------------------------------------------------------- sections

def _split_map(secs):
    """Split heading lines out of a ``{heading: text}`` map; returns [(from, to)]."""
    done = []
    for name in list(secs):
        txt = secs[name]
        if not isinstance(txt, str):
            continue
        m = _HEADING_LINE.search(txt)
        if not m:
            continue
        head, tail = txt[:m.start()].rstrip(), txt[m.end():].strip()
        secs[name] = head
        h = "## " + m.group(1).strip() if name.lstrip().startswith("#") else m.group(1).strip()
        key = next((k for k in secs if k != name and
                    k.lstrip("#").strip() == m.group(1).strip()), h)
        prev = secs.get(key)
        secs[key] = (prev.rstrip() + "\n" + tail) if isinstance(prev, str) and prev.strip() \
            else tail
        done.append((name, key))
    return done


def _split_list(secs):
    """The same for ``[[heading, text]]``."""
    done = []
    k = 0
    while k < len(secs):
        s = secs[k]
        if isinstance(s, list) and len(s) == 2 and isinstance(s[1], str):
            m = _HEADING_LINE.search(s[1])
            if m:
                head, tail = s[1][:m.start()].rstrip(), s[1][m.end():].strip()
                s[1] = head
                bare = m.group(1).strip()
                ex = [x for x in secs if isinstance(x, list) and len(x) == 2 and x is not s
                      and str(x[0]).lstrip("#").strip() == bare]
                if ex:
                    ex[0][1] = (ex[0][1].rstrip() + "\n" + tail) if ex[0][1].strip() else tail
                    done.append((s[0], ex[0][0]))
                else:
                    secs.insert(k + 1, ["## " + bare, tail])
                    done.append((s[0], "## " + bare))
        k += 1
    return done


# ------------------------------------------------------------------------- fix

def fix(work):
    work = Path(work).expanduser()
    if not work.is_dir():
        raise Stop(f"no work dir {work}")
    files = T.staging_files(work)
    if not files:
        return kblib.EXIT_VACUOUS, {"error": "no staging files", "changes": []}
    libs = list(kblib.libraries())
    cache, banned_cache, changes = {}, {}, []
    for it, path in files.items():
        d = T.read_ops_file(path)
        file_lib = d.get("library") or kblib.library_of(d.get("raw_path") or "", libs)
        ch = False
        for k, o in enumerate(d.get("ops") or []):
            lib = o.get("library") if o.get("op") == "create_atom" else None
            lib = lib or file_lib
            base = _basename_only(lib, cache) if lib else False

            def fn(x, lib=lib, base=base):
                return norm_source(x, lib, libs, base)

            gone = _drop_forbidden(o, _forbidden(lib, banned_cache)) if lib else []
            if gone:
                ch = True
                changes.append([it, k, f"dropped forbidden fields {', '.join(sorted(gone))}"])
            if _walk_sources(o, fn):
                ch = True
                changes.append([it, k, "sources"])
            if o.get("op") == "create_atom" and d.get("raw_path"):
                fl = o.setdefault("fields", {})
                if not fl.get("sources"):
                    fl["sources"] = [fn(d["raw_path"])]
                    ch = True
                    changes.append([it, k, "sources filled from raw_path"])
            pt = o.get("patch") if o.get("op") == "update_atom" else None
            if isinstance(pt, dict) and isinstance(pt.get("sections"), list) and \
                    pt["sections"] and all(isinstance(x, (list, tuple)) and len(x) == 2
                                           for x in pt["sections"]):
                pt["sections"] = {x[0]: x[1] for x in pt["sections"]}
                ch = True
                changes.append([it, k, "patch.sections list->map"])
            if "sections" in o:
                secs = o.get("sections")
            else:
                secs = (o.get("patch") or {}).get("sections") if isinstance(o.get("patch"), dict) \
                    else None
            done = _split_map(secs) if isinstance(secs, dict) else (
                _split_list(secs) if isinstance(secs, list) else [])
            for a, b in done:
                ch = True
                changes.append([it, k, f"split {a} -> {b}"])
        if ch:
            T.write_ops_file(path, d)
    return kblib.EXIT_OK, {"changes": changes, "files": len(files)}


# ----------------------------------------------------------------- fill-titles

def _load_output(path):
    text = Path(path).read_text(encoding="utf-8")
    try:
        return json.loads(text)
    except ValueError:
        for line in reversed(text.strip().splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    return json.loads(line)
                except ValueError:
                    continue
    raise ValueError(f"no JSON in {path}")


def author_titles(outputs):
    """``{(item, ref): title}`` from author returns."""
    titles = {}
    for p in outputs:
        d = _load_output(p)
        r = d.get("result", d) if isinstance(d, dict) else {}
        if isinstance(r, str):
            try:
                r = json.loads(r)
            except ValueError:
                r = {}
        for m in (r or {}).get("manifests") or []:
            for a in m.get("atoms") or []:
                if a.get("op") == "create_atom" and a.get("title") and m.get("id"):
                    titles[(m["id"], a.get("ref_or_uid") or a.get("ref"))] = a["title"]
    return titles


def fill_titles(work, outputs):
    work = Path(work).expanduser()
    if not work.is_dir():
        raise Stop(f"no work dir {work}")
    files = T.staging_files(work)
    if not files:
        return kblib.EXIT_VACUOUS, {"error": "no staging files"}
    try:
        titles = author_titles(outputs)
    except (OSError, ValueError) as e:
        return kblib.EXIT_FAIL, {"error": f"unreadable author output: {e}"}
    filled, missing = [], []
    for it, path in files.items():
        d = T.read_ops_file(path)
        ch = False
        for o in d.get("ops") or []:
            if o.get("op") == "create_atom" and not (o.get("fields") or {}).get("title"):
                t = titles.get((it, o.get("ref")))
                if t:
                    o.setdefault("fields", {})["title"] = t
                    ch = True
                    filled.append([it, o.get("ref"), t])
                else:
                    missing.append([it, o.get("ref")])
        if ch:
            T.write_ops_file(path, d)
    return kblib.EXIT_OK, {"filled": filled, "missing": missing}


def _parser():
    ap = argparse.ArgumentParser(description="Mechanical repairs of staged ops files.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("fix", "fill-titles"):
        p = sub.add_parser(name)
        p.add_argument("--work", required=True, help="<kb>/_state/work/<sub-batch>/")
        p.add_argument("--kb", help="the kb dir (default: derived from --work)")
        if name == "fill-titles":
            p.add_argument("--from", dest="outputs", nargs="+", required=True,
                           help="author task output file(s)")
    return ap


@kblib.stops_on_config_error
def main(argv=None):
    args = _parser().parse_args(argv)
    kblib.pin_kb_from_work(args.work)
    summary = {"subcommand": args.cmd, "batch": Path(args.work).name}
    try:
        if args.cmd == "fix":
            code, extra = fix(args.work)
        else:
            code, extra = fill_titles(args.work, args.outputs)
        summary.update(extra)
    except Stop as e:
        code, summary["error"] = kblib.EXIT_STOP, str(e)
    summary["exit"] = code
    kblib.emit_summary(summary)
    return code


if __name__ == "__main__":
    sys.exit(main())
