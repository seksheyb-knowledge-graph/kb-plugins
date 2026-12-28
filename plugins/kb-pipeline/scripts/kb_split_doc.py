#!/usr/bin/env python3
"""
kb_split_doc.py — cut a very long document note into parts, and show that no part is lost.

    kb_split_doc.py split    --kb <kb> --manifest <run>/manifest.json [--only <raw_path> …]
    kb_split_doc.py coverage --kb <kb> --manifest <manifest.json> [--out <json>]

Why: one author can't hold a tender of hundreds of pages, so parts of it went missing with
no sign of it. Splitting by hand works but nothing checked the result.

``split`` runs after ``kb_detect.py`` and before ``kb_register.py``. A note is long when its
body has more than ``split.over_chars`` characters and its source file is a document
(``split.exts``). It is cut only when its library is in ``split.libraries`` (none by
default) or when ``--only`` names it; any other long note stays whole and is listed as
``long``. Cutting pays where each clause becomes an entry; where a whole tender gives one or
two entries, its parts would all write to the same ones. No other script refuses a long
note. It is cut only at a heading, at a
numbered clause after a finished sentence, or at an empty line, into parts of about
``split.part_chars``. The parts go to ``<folder>/<name>-parts/``; the note itself is not
changed. Every line of the body is in exactly one part: the parts are joined again and
compared with the note before anything is kept.

Each part has the note's frontmatter and ``split_of``, ``original_lines`` (lines of the
note's body), ``original_sha256`` (of that body), ``split_part`` and ``split_parts``, and
starts with one line that says what it is.

When parts were written the exit is 1: run ``kb_detect.py`` again. It finds the parts, and
from then on it leaves out the note itself (listed under ``split`` in its output) for as
long as the parts hold all of its text, so a note is never loaded beside its parts.

``coverage`` runs after the last promote. For every split document with a part in the
manifest it reads all parts, also those cut by hand with the same keys, and lists each
part that is ``missing`` (its lines are in no part) or ``not_loaded`` (no entries and no
stated reason), with the headings in it.

Exit: 0 nothing to do or all parts accounted for · 1 parts written, or parts lost · 2 stop
(no manifest, the parts do not join to the note, or any other error) · 3 coverage: no split document.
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
import kb_detect  # noqa: E402
import kb_tuning  # noqa: E402

HEADING = re.compile(r"^#{1,6}\s+\S")
CLAUSE = re.compile(r"^\s*(?:\*\*)?(\d+(?:\.\d+){0,3})\.?[\s\t]+(?=[A-Z])")
UNIT = re.compile(r"^\s*\d[\d.]*\s+(?:days?|weeks?|months?|years?|hours?|minutes?|nos?|numbers?|units?|lakhs?|crores?|"
                  r"users?|percent|marks?|points?|pages?|sets?|inr|rs|usd|gb|tb|mb|mbps|gbps)\b", re.I)
ANNEXURE = re.compile(r"^\s*(?:\*\*)?(?:annexure|appendix|schedule|chapter|section|part)\b[\s\-:]*(?:\d+|[ivxlc]+|[a-z])\b"
                      r"\s*(?:\*\*)?\s*(?:$|[:.\-\u2013\u2014(]|(?-i:[A-Z]))", re.I)
FINISHED = re.compile(r"[.:;!?][\"')\]*]*\s*$")
RANGE = re.compile(r"^\s*(\d+)\s*-\s*(\d+)\s*$")
KEYS = ("split_of", "original_lines", "original_sha256", "split_part", "split_parts")


class Stop(Exception):
    """Nothing may continue (exit 2)."""


def level(line):
    """How strong a place to cut before a line is, by the line alone: 1 (best) to 6, or None."""
    if HEADING.match(line):
        return len(line) - len(line.lstrip("#"))
    if ANNEXURE.match(line) and len(line) < 120 and not re.search(r"[,;]\s*$", line):
        return 1
    m = CLAUSE.match(line)
    return min(m.group(1).count("."), 1) * -1 + 4 if m and len(line) < 400 and not UNIT.match(line) else None


def place(lines, n):
    """How good a place to cut before line ``n`` is, with the lines around it: a heading
    first; then a clause or an annexure that starts a paragraph or follows a finished
    sentence; then the end of a paragraph; last any empty line. PDF text has no table
    marks: a row that starts with a number, or a cross-reference that was wrapped, looks like
    a clause, and the finished sentence before it is what tells them apart."""
    if HEADING.match(lines[n]):
        return level(lines[n])
    before = next((x for x in reversed(lines[max(0, n - 6):n]) if x.strip()), "")
    done, lv = bool(FINISHED.search(before)) or not before, level(lines[n])
    if lv is not None and done:
        return lv + 2
    if not lines[n].strip():
        after = next((x.strip() for x in lines[n + 1:n + 7] if x.strip()), "")
        return 7 if done and not after[:1].islower() else 9
    return None


def cut(lines, part_chars):
    """``[(first, last)]`` line ranges (1-based, inclusive) that cover every line."""
    out, start, size = [], 0, 0
    best = None                      # (level, line) of the best cut since start
    n = 0
    while n < len(lines):
        lv = place(lines, n) if n > start else None
        if lv is not None and size >= part_chars * 0.4 and (best is None or lv <= best[0]):
            best = (lv, n)
        size += len(lines[n]) + 1
        if size > part_chars and best is not None:
            out.append((start + 1, best[1]))
            start = n = best[1]
            size, best = 0, None
            continue
        n += 1
    if start < len(lines):
        out.append((start + 1, len(lines)))
    return out


def headings(lines, limit=8):
    return [re.sub(r"\s+", " ", x).strip()[:90] for x in lines if level(x) is not None][:limit]


def _preface(name, a, b):
    return f'Part of "{name}", lines {a}-{b}.'


def _part_text(fm, name, sha, a, b, k, n, lines):
    kept = [x for x in fm.splitlines() if x.split(":")[0].strip() not in KEYS]
    kept += [f'split_of: "{name}"', f'original_lines: "{a}-{b}"', f"original_sha256: {sha}",
             f"split_part: {k}", f"split_parts: {n}"]
    return "---\n" + "\n".join(kept) + "\n---\n\n" + _preface(name, a, b) + "\n\n" + "\n".join(lines) + "\n"


def _part_lines(text):
    """The source lines a part of ours holds."""
    body = kblib.split_frontmatter(text)[1]
    return body.split("\n\n", 1)[1][:-1].split("\n") if "\n\n" in body.strip("\n") else []


def _parts_in(folder):
    """``[(first, last, path, frontmatter)]`` by original sha, of the notes in ``folder``."""
    out = {}
    for p in sorted(Path(folder).glob("*.md")) if Path(folder).is_dir() else []:
        fm = kb_detect.fm_scalars(kblib.read_text(p))
        m = RANGE.match(fm.get("original_lines") or "")
        if m and fm.get("original_sha256"):
            out.setdefault(fm["original_sha256"], []).append((int(m.group(1)), int(m.group(2)), p, fm))
    return {sha: sorted(rows, key=lambda r: r[:2]) for sha, rows in out.items()}


def gaps(rows, last=None):
    """Line ranges that no part holds, between the first part and the last one."""
    out, at = [], 1 if last else (rows[0][0] if rows else 1)
    for a, b, *_ in rows:
        if a > at:
            out.append((at, a - 1))
        at = max(at, b + 1)
    if last and at <= last:
        out.append((at, last))
    return out


def split_note(path, part_chars):
    """Write the parts of the note at ``path``. Returns their paths ([] when it cannot be
    cut or is already cut)."""
    text = kblib.read_text(path)
    fm, body = kblib.split_frontmatter(text)
    lines, sha = body.split("\n"), kblib.body_sha256(text)
    folder = path.parent / f"{path.stem}-parts"
    ranges = cut(lines, part_chars)
    if len(ranges) < 2:
        return []
    texts = [_part_text(fm or "", path.name, sha, a, b, k, len(ranges), lines[a - 1:b])
             for k, (a, b) in enumerate(ranges, 1)]
    if [x for t in texts for x in _part_lines(t)] != lines:
        raise Stop(f"the parts of {path.name} do not join to the note again; nothing written")
    folder.mkdir(exist_ok=True)
    out = []
    for k, t in enumerate(texts, 1):
        p = folder / f"{path.stem}-part-{k:02d}.md"
        if p.exists() and kblib.read_text(p) != t:
            raise Stop(f"{p} exists with other text: an earlier version of the note was split there; "
                       f"move that folder away, then run again")
        p.write_text(t, encoding="utf-8")
        out.append(p)
    return out


def already_split(path):
    """True when the parts beside the note hold every line of it."""
    text = kblib.read_text(path)
    rows = _parts_in(path.parent / f"{path.stem}-parts").get(kblib.body_sha256(text)) or []
    lines = kblib.split_frontmatter(text)[1].split("\n")
    return bool(rows) and not gaps(rows, len(lines)) \
        and [x for r in rows for x in _part_lines(kblib.read_text(r[2]))] == lines


def _is_document(row, fm, exts):
    names = (fm.get("file_name"), fm.get("source_path"), Path(row["raw_path"]).stem)
    return any(str(n or "").lower().rstrip('"').endswith("." + e) for n in names for e in exts)


def cmd_split(a, kb, man):
    cfg = kb_tuning.split()
    only, over = set(a.only or []), int(cfg["over_chars"])
    written, left_out, uncut, long = {}, [], [], []
    seen = set()
    for key in ("new", "changed"):
        keep = []
        for row in man.get(key) or []:
            path = Path(row.get("abs_path") or kb.parent / row["raw_path"])
            seen.add(row["raw_path"])
            text = kblib.read_text(path)
            fm = kb_detect.fm_scalars(text)
            if fm.get("original_sha256"):               # a part itself
                keep.append(row)
                continue
            if already_split(path):
                left_out.append(row["raw_path"])
                continue
            keep.append(row)
            big = over and len(kblib.split_frontmatter(text)[1]) > over and _is_document(row, fm, cfg["exts"])
            if big and row["raw_path"] not in only and row.get("library") not in (cfg["libraries"] or []):
                long.append(row["raw_path"])
            elif row["raw_path"] in only or (big and not only):
                parts = split_note(path, int(cfg["part_chars"]))
                if parts:
                    written[row["raw_path"]] = len(parts)
                else:
                    uncut.append(row["raw_path"])
        man[key] = keep
    if only - seen:
        raise Stop(f"not in the manifest: {', '.join(sorted(only - seen))}")
    if left_out:
        man["split"] = sorted(set(man.get("split") or []) | set(left_out))
        kblib.write_json(Path(a.manifest), man)
    out = {"written": written, "left_out": left_out, "not_cut": uncut, "long": long}
    if written:
        out["next"] = "run kb_detect.py again"
    return (kblib.EXIT_FAIL if written else kblib.EXIT_OK), out


def cmd_coverage(a, kb, man, client):
    folders = {}
    for row in (man.get("new") or []) + (man.get("changed") or []) + (man.get("items") or []):
        path = Path(row.get("abs_path") or kb.parent / row["raw_path"])
        if path.is_file():
            fm = kb_detect.fm_scalars(kblib.read_text(path))
            if fm.get("original_sha256"):
                folders.setdefault(path.parent, set()).add(fm["original_sha256"])
    if not folders:
        return kblib.EXIT_VACUOUS, {"documents": 0}
    if client is None:
        kbapi.reexec_if_needed(a.backend)
        client = kbapi.connect(backend=a.backend)
    docs, lost = 0, []
    for folder, shas in sorted(folders.items()):
        parts = _parts_in(folder)
        for sha in sorted(shas):
            rows = parts.get(sha) or []
            docs += 1
            name = rows[0][3].get("split_of") if rows else sha[:12]
            note = folder.parent / str(name)
            whole = None
            if note.is_file() and kblib.body_sha256(kblib.read_text(note)) == sha:
                whole = kblib.split_frontmatter(kblib.read_text(note))[1].split("\n")
            known = {str(r[3].get("split_part")) for r in rows}
            total = rows[0][3].get("split_parts") if rows else None
            for x, y in gaps(rows, len(whole) if whole else None):
                lost.append({"document": name, "problem": "missing", "lines": f"{x}-{y}",
                             "headings": headings(whole[x - 1:y]) if whole else []})
            if not whole and total and str(total).isdigit():
                for k in sorted(set(map(str, range(1, int(total) + 1))) - known, key=int):
                    if k == total:           # a gap at the end shows only here
                        lost.append({"document": name, "problem": "missing", "lines": f"part {k}",
                                     "headings": []})
            for x, y, p, _ in rows:
                text = kblib.read_text(p)
                doc, led = client.document_with_ledger(kblib.body_sha256(text))
                status, atoms = kb_detect.ledger_summary(client, doc["doc_id"], led or []) if doc else (None, [])
                reasoned = status in ("dropped", "duplicate", "quarantined", "deferred")
                if not atoms and not reasoned:
                    lost.append({"document": name, "problem": "not_loaded", "part": p.name, "lines": f"{x}-{y}",
                                 "headings": headings(kblib.split_frontmatter(text)[1].splitlines())})
    out = {"documents": docs, "lost": lost}
    if a.out:
        kblib.write_json(Path(a.out), out)
    return (kblib.EXIT_FAIL if lost else kblib.EXIT_OK), out


@kblib.stops_on_any_error
def main(argv=None, client=None):
    ap = argparse.ArgumentParser(description="Cut a very long document note into parts and check them.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("split", "coverage"):
        p = sub.add_parser(name)
        p.add_argument("--kb", help="the kb dir (default: <KB root>/kb)")
        p.add_argument("--manifest", required=True, help="the manifest kb_detect.py wrote")
        if name == "split":
            p.add_argument("--only", nargs="+", help="cut these raw_paths, whatever their size or type")
        else:
            p.add_argument("--out", help="the result as JSON")
            p.add_argument("--backend", choices=kbapi.BACKENDS)
    a = ap.parse_args(argv)
    if a.kb:
        kblib.pin_kb_dir(Path(a.kb).expanduser())
    kb = kblib.kb_dir()
    try:
        man = kblib.read_json(Path(a.manifest))
        if not isinstance(man, dict):
            raise Stop(f"no manifest at {a.manifest}")
        code, out = cmd_split(a, kb, man) if a.cmd == "split" else cmd_coverage(a, kb, man, client)
    except (Stop, OSError, kbapi.KbapiError) as e:
        code, out = kblib.EXIT_STOP, {"error": str(e)}
    kblib.emit_summary(dict({"subcommand": a.cmd}, **out, exit=code))
    return code


if __name__ == "__main__":
    sys.exit(main())
