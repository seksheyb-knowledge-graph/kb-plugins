#!/usr/bin/env python3
"""
kb_cite_check.py - check every citation in a kb-query answer (docs/cli.md).

    kb_cite_check.py --answer <file.md> --audience <name> --out <path>
                     [--libraries <lib> ...] [--kb <path>] [--backend fake|kbgraph]

Citation format (fixed in skills/kb-query/references/formats.md):

  inline    [<uid>](kb://<uid>)
  footnote  - <uid> → <doc_id[:12]> → <raw path>      (or: - <uid> → no cited document)

For each cited uid the check requires: the atom exists, is not retired, and is
visible to the audience (get_atom under a client connected with that audience);
(with ``--libraries``, which kb-query passes when a run was narrowed: every library of the
atom lies inside that set; the server does not enforce a narrower set on get_atom); its
documents resolve (get_documents); every footnote line for it names a doc_id
prefix of one of those documents AND a raw path that belongs to that document;
and at least one footnote line exists (an inline citation with no raw-path line
fails). A "no cited document" line fails when the atom does cite documents.

Audience: ``main(argv, client)``. When ``client`` is given it IS the audience
(the caller connected it with that audience; the tests do this) and
``--audience`` is only a label. When ``client`` is None the script connects one
with ``kbapi.connect(backend, audience=args.audience)``.

stdout: one JSON summary line. Exit 0 clean, 1 a citation failed, 2 cannot
connect or read the answer, 3 the answer has no citations.
"""
import argparse
import json
import re
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kbapi  # noqa: E402
import kblib  # noqa: E402

# A uid is "kb:<category>/<slug>" or an imported "<vault>:<path without .md>", whose path
# may hold punctuation such as & ' , + @ %; it never holds whitespace, brackets,
# parentheses or angle brackets (they would end the markdown link or the footnote line).
UID = r"[A-Za-z0-9][^\s\[\]()<>]*"
# Inline citation: link text and kb:// target are the same uid.
INLINE_RE = re.compile(r"\[(?P<uid>" + UID + r")\]\(kb://(?P=uid)\)")
# Footnote line: "- <uid> → <doc_id[:12]> → <raw path>" or "- <uid> → no cited document".
FOOTNOTE_RE = re.compile(
    r"^[ \t]*[-*][ \t]+(?P<uid>" + UID + r")[ \t]+→[ \t]+"
    r"(?:(?P<doc>[0-9a-f]{12,64})[ \t]+→[ \t]+(?P<raw>\S.*?)|(?P<none>no cited document))"
    r"[ \t]*$", re.MULTILINE)


def find_citations(text):
    """``(inline_uids_in_order, footnotes)``; footnotes = [{uid, doc, raw, none}]."""
    inline = []
    for m in INLINE_RE.finditer(text):
        if m.group("uid") not in inline:
            inline.append(m.group("uid"))
    notes = [{"uid": m.group("uid"), "doc": m.group("doc"), "raw": m.group("raw"),
              "none": bool(m.group("none"))} for m in FOOTNOTE_RE.finditer(text)]
    return inline, notes


def check(text, client, libraries=None):
    allowed = client.effective_libraries(libraries) if libraries else None
    inline, notes = find_citations(text)
    uids = list(inline)
    for n in notes:
        if n["uid"] not in uids:
            uids.append(n["uid"])
    results = []
    for uid in uids:
        problems = []
        if uid not in inline:
            problems.append("footnote without an inline citation")
        try:
            atom = client.get_atom(uid)
        except kbapi.NotFound:
            results.append({"uid": uid, "ok": False, "problems": problems + [
                "atom not found or not visible to this audience"]})
            continue
        if atom.get("retired"):
            problems.append("atom is retired")
        if allowed is not None and not set(atom.get("libraries") or ()) <= allowed:
            problems.append("atom is outside the requested libraries")
        try:
            docs = client.get_documents(uid)
        except kbapi.NotFound:
            docs = []
        mine = [n for n in notes if n["uid"] == uid]
        if not mine:
            problems.append("no footnote line (uid -> doc_id -> raw path)")
        for n in mine:
            if n["none"]:
                if docs:
                    problems.append("says 'no cited document' but the atom cites documents")
                continue
            match = [d for d in docs if d["doc_id"].startswith(n["doc"])]
            if not match:
                problems.append(f"doc_id {n['doc']} is not a document of this atom")
            elif not any(n["raw"] in d.get("raw_paths", []) for d in match):
                problems.append(f"raw path {n['raw']!r} does not belong to document {n['doc']}")
        results.append({"uid": uid, "ok": not problems, "problems": problems})
    return results


@kblib.stops_on_config_error
def main(argv=None, client=None):
    ap = argparse.ArgumentParser(description="Check the citations in a kb-query answer.")
    ap.add_argument("--answer", required=True)
    ap.add_argument("--audience", default=None, choices=kbapi.audience_choices(),
                    help="an audience from kb-graph config/audiences.yaml (default: the "
                         "writing audience)")
    ap.add_argument("--libraries", nargs="+", default=None, metavar="LIB",
                    help="the run's narrower library set (kb-query --libraries); default: "
                         "everything the audience sees")
    ap.add_argument("--out")
    ap.add_argument("--kb", default=None)
    ap.add_argument("--backend", default=None, choices=list(kbapi.BACKENDS))
    args = ap.parse_args(argv)

    try:
        text = Path(args.answer).read_text(encoding="utf-8")
    except OSError as e:
        print(json.dumps({"error": f"cannot read answer: {e}"}))
        return 2
    if client is None:
        try:
            if argv is None:
                kbapi.reexec_if_needed(args.backend)
            client = kbapi.connect(backend=args.backend, audience=args.audience)
        except (kbapi.KbapiError, kblib.KblibError, NotImplementedError) as e:
            print(json.dumps({"error": f"cannot connect: {e}"}))
            return 2
    try:
        results = check(text, client, args.libraries)
    except kbapi.KbapiError as e:
        print(json.dumps({"error": f"bad --libraries: {e}"}))
        return 2
    failed = [r for r in results if not r["ok"]]
    summary = {"audience": client.audience, "citations": len(results),
               "failed": len(failed), "failures": failed}
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps({**summary, "results": results}, indent=2,
                                             ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    if not results:
        return 3
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
