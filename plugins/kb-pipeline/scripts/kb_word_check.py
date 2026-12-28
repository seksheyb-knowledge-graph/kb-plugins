#!/usr/bin/env python3
"""
kb_word_check.py — words of a source clause that the entry written from it does not have.

    kb_word_check.py --work <work> [--only <ids>] [--out <json>]

Why: an entry that restates a contract clause can lose a condition, an exception or a
number and still read well. A reviewer who compares two texts by eye misses that. This
script lists what is missing, word by word, and the gatekeeper rules on each row.

Which entries: those of the categories in config ``review.word_check``
(``{category: {clause_field, section}}``, ``kb_tuning.py``). ``clause_field`` is the field
that names the clause in the source ("7.2", "7.2 and 7.3"); ``section`` is the section
that restates it.

For each entry the clause is cut into segments (sentences, list points, table rows). A
segment is listed when the section lacks one of its numbers, one of its qualifiers (only,
any, unless, prior, may, not …) or one of its other meaningful words. When several entries
of the item come from one clause, each segment counts against the entry that covers it best.
The summary is short by design, so it gets one row, with the numbers and qualifiers of
the clause that it lacks.

Rows (``omissions``): ``{id, where: section|summary, segment, missing: {numbers,
qualifiers, words}}``. The id is made from the segment and the missing words, so it stays
the same while they do. A clause that cannot be found gives one row
``{id, where: "clause", problem}``: the gatekeeper then compares by hand.

A row is a lead, not a fault: the entry may say the same in other words. Limits: it
compares words, not meaning. A changed order, a swapped "and" and "or", or a wrong word
that also occurs elsewhere in the entry is not found.

Exit: 0 checked · 2 stop (no atom-map.json, or any other error) · 3 no entry to check.
"""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402
import kb_tuning  # noqa: E402

TOKEN = re.compile(r"\d+(?:[.,]\d+)*%?|[^\W\d_]+(?:-[^\W\d_]+)*")
CLAUSE_NO = re.compile(r"(?<![\w.])\d+(?:\.\d+)*(?![\w%])")
CLAUSE_LINE = re.compile(r"^\W*(?:clause\s+|section\s+|article\s+)?(\d+(?:\.\d+)+|\d+(?=\.))\.?(?=\s|$)", re.I)
SEGMENT_END = re.compile(r"(?<=[.;:?!])\s+(?=\S)")
NUMBER_WORDS = {w: str(n) for n, w in enumerate(
    "two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen twenty".split(), 2)}
NUMBER_WORDS.update({w: str(n) for n, w in zip(range(30, 100, 10),
                    "thirty forty fifty sixty seventy eighty ninety".split())})
# Words of one row do the same work in a clause: any of them in the entry will do.
QUALIFIERS = [
    ("not", "no", "never", "neither", "nor", "none", "cannot", "without", "nothing"),
    ("only", "solely", "exclusively", "sole", "exclusive"),
    ("any", "all", "every", "each", "whichever"),
    ("unless", "except", "excluding", "other than", "save", "excepting"),
    ("prior", "before", "advance", "beforehand"),
    ("may", "can", "might", "entitled", "right"),
    ("if", "when", "where", "upon", "provided", "case", "on", "once"),
    ("least", "less", "minimum"),
    ("most", "exceed", "maximum", "exceeding", "cap", "capped"),
    ("written", "writing"),
    ("either", "both", "mutual", "mutually"),
    ("immediately", "immediate", "promptly", "forthwith"),
]
QUALIFIER_OF = {w: n for n, row in enumerate(QUALIFIERS) for w in row}
STOP = set("""a an the of to in by for and or is are be been being as at from with this that these
those which such it its has have had shall will must should would under than into per who whom
his her their there here hereof herein hereby hereto hereunder thereof therein thereto thereunder
thereafter whether whatsoever s about up so do does did then also more other others same said
following above below one ie eg etc clause section sub-clause out over through during between
within give giving given occurrence arising considered constitute constitutes""".split())
SUFFIXES = ("ations", "ation", "ments", "ment", "ities", "ity", "ances", "ance", "ences", "ence",
            "ings", "ing", "ions", "ion", "ies", "ied", "als", "al", "ed", "es", "ly", "s", "y", "e")


class Stop(Exception):
    """Nothing can be checked (exit 2)."""


def stem(word):
    for suffix in SUFFIXES:
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            word = word[:-len(suffix)]
            break
    return word[:-1] if len(word) > 4 and word[-1] == word[-2] else word


def tokens(text):
    """``(numbers, qualifiers, words)`` of a text: number strings, qualifier rows with the
    word seen, stems with the word seen."""
    text = str(text).lower().replace("\u2019", "'").replace("'s", "")
    numbers, quals, words = {}, {}, {}
    for t in TOKEN.findall(text):
        t = NUMBER_WORDS.get(t, t)
        if t[0].isdigit():
            numbers.setdefault(t.replace(",", "").rstrip("."), t)
        elif t in QUALIFIER_OF:
            quals.setdefault(QUALIFIER_OF[t], t)
        elif t not in STOP and len(t) > 1:
            words.setdefault(stem(t), t)
            for part in t.split("-") if "-" in t else ():
                words.setdefault(stem(part), part)
    return numbers, quals, words


def _parts_of_compounds(words):
    """Compound stems whose parts are listed too: the parts say the same."""
    return {s for s, w in words.items() if "-" in w}


def missing(segment, text_tokens):
    """What of ``segment`` the entry lacks: ``{numbers, qualifiers, words}``."""
    out = {}
    skip = None
    for name, want, have in zip(("numbers", "qualifiers", "words"), tokens(segment), text_tokens):
        if name == "words":
            skip = _parts_of_compounds(want)
        gone = [w for k, w in want.items() if k not in have and not (skip and k in skip)]
        if gone:
            out[name] = gone
    return out


def segments(clause):
    out = []
    for line in clause.splitlines():
        line = re.sub(r"\s+", " ", line).strip(" \t|")
        for part in SEGMENT_END.split(line):
            body = re.sub(r"^\W*(?:\d+(?:\.\d+)*\.?|[ivxlc]+\.|\(?[a-z]\))\s+", "", part.strip())
            if sum(len(d) for d in tokens(body)) >= 3:
                out.append(body)
    return out


def clause_numbers(value):
    return list(dict.fromkeys(CLAUSE_NO.findall(str(value or ""))))


def find_clause(source, number):
    """The text of clause ``number``: its line and every line up to the next clause that is
    not a part of it. None when the source has no such line."""
    lines, start = source.splitlines(), None
    for n, line in enumerate(lines):
        m = CLAUSE_LINE.match(line)
        if not m:
            continue
        found = m.group(1)
        if start is None:
            if found == number:
                start = n
        elif found != number and not found.startswith(number + "."):
            return "\n".join(lines[start:n])
    return None if start is None else "\n".join(lines[start:])


def _row_id(where, segment, gone):
    blob = json.dumps([where, segment, gone], sort_keys=True, ensure_ascii=False)
    return "o-" + hashlib.sha256(blob.encode("utf-8")).hexdigest()[:10]


def _row(where, segment, gone):
    return {"id": _row_id(where, segment, gone), "where": where, "segment": segment, "missing": gone}


def entry_texts(ops, atom, rule_of):
    """``{category, clause, section, summary}`` of what an item's ops write on ``atom``, or
    None when it is not of a checked category or its section is not written."""
    out = {}
    for op in ops:
        if op.get("op") == "create_atom" and op.get("ref") == atom:
            fields, sections = op.get("fields") or {}, dict(op.get("sections") or [])
            out["category"] = op.get("category")
        elif op.get("op") == "update_atom" and op.get("uid") == atom:
            patch = op.get("patch") or {}
            fields = patch.get("fields") or patch
            sections = patch.get("sections") or {}
            sections = dict(sections) if not isinstance(sections, dict) else sections
        else:
            continue
        m = re.match(r"kb:([a-z0-9-]+)/", atom)
        out.setdefault("category", m.group(1) if m else None)
        rule = rule_of.get(out["category"])
        if not rule:
            return None
        for heading, text in sections.items():
            if heading.lstrip("# ").strip().lower() == rule["section"].lower():
                out["section"] = text
        for key, field in (("clause", rule["clause_field"]), ("summary", "summary")):
            if fields.get(field):
                out[key] = fields[field]
    return out if out.get("section") else None


def check(entries, source, limit=12):
    """``{atom: [omission rows]}`` for the entries of one item. ``entries``: ``{atom:
    entry_texts}``; ``source``: the note's text with its line breaks."""
    out, by_clause = {}, {}
    for atom, e in entries.items():
        numbers = clause_numbers(e.get("clause"))
        texts = {n: find_clause(source, n) for n in numbers} if source else {}
        lost = [n for n, t in texts.items() if t is None]
        out[atom] = []
        if not source or not numbers or lost:
            why = ("the source note cannot be read" if not source else
                   "the entry names no clause number" if not numbers else
                   f"no clause {', '.join(lost)} in the source note")
            out[atom].append({"id": _row_id("clause", why, {}), "where": "clause", "problem": why})
        for n, text in texts.items():
            if text:
                by_clause.setdefault((n, text), []).append(atom)
    have = {atom: tokens(e["section"]) for atom, e in entries.items()}
    short = {atom: tokens(e.get("summary") or "") for atom, e in entries.items()}
    in_summary = {}
    for (_, text), atoms in by_clause.items():
        for seg in segments(text):
            gaps = {atom: missing(seg, have[atom]) for atom in atoms}
            size = {atom: sum(len(v) for v in g.values()) for atom, g in gaps.items()}
            best = min(size.values())
            for atom in atoms:
                if size[atom] != best:
                    continue
                if gaps[atom] and not any(r.get("segment") == seg for r in out[atom]):
                    out[atom].append(_row("section", seg, gaps[atom]))
                if entries[atom].get("summary"):
                    gone = missing(seg, short[atom])
                    for part in ("numbers", "qualifiers"):
                        kept = in_summary.setdefault(atom, {}).setdefault(part, [])
                        kept += [w for w in gone.get(part) or [] if w not in kept]
    for atom, gone in in_summary.items():
        gone = {k: v for k, v in gone.items() if v}
        if gone:
            out[atom].append(_row("summary", entries[atom]["summary"], gone))
    for atom, rows in out.items():
        if len(rows) > limit:                 # the most telling ones, and one row for the rest
            rows.sort(key=lambda r: -10 * len((r.get("missing") or {}).get("numbers") or [])
                      - 3 * len((r.get("missing") or {}).get("qualifiers") or [])
                      - len((r.get("missing") or {}).get("words") or []))
            rest = rows[limit - 1:]
            out[atom] = rows[:limit - 1] + [
                _row("section", " / ".join(str(r.get("segment") or r.get("problem")) for r in rest),
                     {"words": [w for r in rest for v in (r.get("missing") or {}).values() for w in v]})]
    return out


def read_source(doc_id, path, kb):
    """The registered body of the note, else the note itself, with its line breaks."""
    for p in ([Path(kb) / kblib.STATE_DIRNAME / "bodies" / f"{doc_id}.md"] if doc_id else []) \
            + ([Path(path)] if path else []):
        if p.is_file():
            return kblib.split_frontmatter(kblib.read_text(p))[1]
    return None


def omissions(ops, atoms, doc_id, path, kb, config=None):
    """``{atom: [rows]}`` for the checked atoms among ``atoms``, from one item's ops."""
    cfg = kb_tuning.review(config)
    entries = {a: entry_texts(ops, a, cfg["word_check"] or {}) for a in atoms}
    entries = {a: e for a, e in entries.items() if e}
    if not entries:
        return {}
    return check(entries, read_source(doc_id, path, kb), int(cfg["max_omissions"]))


@kblib.stops_on_any_error
def main(argv=None):
    ap = argparse.ArgumentParser(description="List the words of a source clause that its entry lacks.")
    ap.add_argument("--work", required=True)
    ap.add_argument("--only", nargs="+", help="item ids, space- or comma-separated")
    ap.add_argument("--out", help="the rows as JSON (default: <work>/word-check.json)")
    a = ap.parse_args(argv)
    import kb_paths
    kb = kblib.pin_kb_from_work(a.work) or kblib.kb_dir()
    work, only = Path(a.work), set(kblib.split_ids(a.only)) if a.only else None
    amap = kblib.read_json(work / "atom-map.json")
    if not isinstance(amap, list):
        kblib.emit_summary({"error": f"no atom-map.json in {a.work}", "exit": kblib.EXIT_STOP})
        return kblib.EXIT_STOP
    out = {}
    for r in amap:
        if r.get("status") != "ingested" or (only and r["item"] not in only):
            continue
        data = kblib.read_json(work / "staging" / f"{r['item']}.ops.json") or {}
        try:
            path = kb_paths.disk_path(r["raw_path"], kb)
        except Exception:                    # no raw root: the registered body is enough
            path = None
        for atom, rows in omissions(data.get("ops") or [], r.get("refs_or_uids") or [],
                                    r.get("doc_id"), path, kb).items():
            out[f"{r['item']}:{atom}"] = rows
    target = Path(a.out) if a.out else work / "word-check.json"
    kblib.write_json(target, out)
    code = kblib.EXIT_OK if out else kblib.EXIT_VACUOUS
    kblib.emit_summary({"checked": len(out), "with_rows": sum(1 for v in out.values() if v),
                        "rows": sum(map(len, out.values())), "out": str(target), "exit": code})
    return code


if __name__ == "__main__":
    sys.exit(main())
