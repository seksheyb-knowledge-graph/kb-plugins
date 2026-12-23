#!/usr/bin/env python3
"""
kb_answer_check.py — mechanical shape check of a kb-query detail answer against
its findings (skills/kb-query/references/formats.md §3.6). Read-only: no graph
call, no model call; writes only ``--out``.

    kb_answer_check.py --findings <output_dir>/findings.md --answer <output_dir>/answer.md
                       [--out <output_dir>/answer-check.json]

Checks only the briefs whose findings heading names kind ``proof``, ``status`` or
``who`` and no ``view`` (work views keep their contract layout, §3.2–3.4):

``claim_missing``      every row of the brief's ``### Claims`` table has its ``key``
                       in the answer, or its id under **Left out** with a reason.
``figure_basis``       a claim whose basis is measured / projected / unclear appears
                       in the **Measured vs projected** table, in a row whose second
                       column starts with that basis.
``disagreement``       every ``### Disagreements`` row is in **Where the sources
                       disagree**, each of its uids cited there.
``timeline``           a ``who`` brief with dated claims has a **Timeline** of
                       ``- YYYY-MM-DD`` bullets in date order holding every claim date.
``headline_count``     a count in the first paragraph ("four people") equals the
                       bullets of the section that names the counted thing; a ``who``
                       brief must state its **People** count as a number.

Findings tables (formats.md §3.6, retrieval protocol §6):

    ### Claims
    | id | uid | section | claim | key | basis | date |
    ### Disagreements
    | id | uids | what |

Exit: 0 clean · 1 violations (listed in ``--out`` and the summary) · 2 a file is
missing or unreadable · 3 no detail brief to check (vacuous, never a pass).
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

DETAIL_KINDS = ("proof", "status", "who")
FIGURE_BASES = ("measured", "projected", "unclear")
BRIEF_RE = re.compile(r"^##\s+Brief\s+(?P<id>\S+)\s*\((?P<inner>[^)]*)\)", re.M)
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
NUMBER_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen "
    "fourteen fifteen sixteen seventeen eighteen nineteen twenty".split())}
COUNT_RE = re.compile(r"\b(?P<n>\d{1,3}|" + "|".join(NUMBER_WORDS) + r")\s+"
                      r"(?:(?:[A-Za-z][\w-]*)\s+){0,2}?(?P<noun>people|[A-Za-z][\w-]*s)\b", re.I)
HEADING_RE = re.compile(r"^(?:\*\*(?P<b>[^*]+)\*\*\s*$|#{2,4}\s+(?P<h>.+?)\s*$)")


def _norm(s):
    return " ".join(str(s).casefold().split())


def _rows(block, title):
    """Rows of the markdown table under ``### <title>`` in ``block``: list of cell lists."""
    m = re.search(r"^###\s+" + re.escape(title) + r"\s*$", block, re.M | re.I)
    if not m:
        return []
    rows = []
    for line in block[m.end():].splitlines()[1:]:
        s = line.strip()
        if not s:
            if rows:
                break
            continue
        if not s.startswith("|"):
            break
        cells = [c.strip() for c in s.strip("|").split("|")]
        if all(set(c) <= set("-: ") for c in cells):
            continue
        rows.append(cells)
    return rows[1:] if rows else []          # drop the header row


def parse_findings(text):
    briefs = []
    ms = list(BRIEF_RE.finditer(text))
    for i, m in enumerate(ms):
        end = ms[i + 1].start() if i + 1 < len(ms) else len(text)
        nxt = re.search(r"^##\s+(?!#)(?!Brief\b)", text[m.end():end], re.M)
        block = text[m.end():m.end() + nxt.start()] if nxt else text[m.end():end]
        inner = m.group("inner").casefold()
        kind = next((k for k in DETAIL_KINDS + ("inventory", "default")
                     if re.search(r"\b" + k + r"\b", inner)), "default")
        claims = []
        for c in _rows(block, "Claims"):
            c = (c + [""] * 7)[:7]
            claims.append({"id": c[0], "uid": c[1], "section": c[2], "claim": c[3],
                           "key": c[4], "basis": c[5].casefold(), "date": c[6]})
        dis = []
        for d in _rows(block, "Disagreements"):
            d = (d + [""] * 3)[:3]
            uids = [u.strip(" `") for u in re.split(r"[,;]| vs ", d[1]) if u.strip(" `")]
            dis.append({"id": d[0], "uids": uids, "what": d[2]})
        briefs.append({"id": m.group("id"), "kind": kind, "view": "view" in inner,
                       "claims": claims, "disagreements": dis})
    return briefs


def sections(answer):
    """{normalised heading: body text} for bold-line and ##-### headings."""
    out, cur, buf = {}, None, []
    for line in answer.splitlines():
        m = HEADING_RE.match(line.strip())
        if m:
            if cur is not None:
                out[cur] = "\n".join(buf)
            cur, buf = _norm(m.group("b") or m.group("h")), []
        elif cur is not None:
            buf.append(line)
    if cur is not None:
        out[cur] = "\n".join(buf)
    return out


def find_section(secs, *names):
    for name in names:
        for h, body in secs.items():
            if h.startswith(_norm(name)):
                return body
    return None


def first_paragraph(answer):
    para = []
    for line in answer.splitlines():
        s = line.strip()
        if HEADING_RE.match(s) or s.startswith("#"):
            if para:
                break
            continue
        if not s:
            if para:
                break
            continue
        para.append(s)
    return " ".join(para)


def top_bullets(body):
    return [ln for ln in (body or "").splitlines() if re.match(r"^[-*]\s+\S", ln)]


def _v(code, brief, message, **kw):
    return dict({"code": code, "brief": brief, "message": message}, **kw)


def check(findings_text, answer_text):
    briefs = [b for b in parse_findings(findings_text) if b["kind"] in DETAIL_KINDS
              and not b["view"]]
    if not briefs:
        return None, []
    secs = sections(answer_text)
    low = _norm(answer_text)
    left_out = find_section(secs, "left out") or ""
    left_ids = set(re.findall(r"^[-*]\s+`?(\w+)`?\s*[:—-]\s*\S", left_out, re.M))
    viol = []
    table = find_section(secs, "measured vs projected")
    table_rows = []
    for ln in (table or "").splitlines():
        cells = [c.strip() for c in ln.strip().strip("|").split("|")] if ln.strip().startswith("|") else []
        if len(cells) >= 2 and not all(set(c) <= set("-: ") for c in cells):
            table_rows.append(cells)
    disagree = find_section(secs, "where the sources disagree", "where the libraries differ")
    timeline = find_section(secs, "timeline")
    for b in briefs:
        for c in b["claims"]:
            key = _norm(c["key"])
            if not key:
                viol.append(_v("claim_missing", b["id"], f"claim {c['id']} has no key in the findings",
                               claim=c["id"]))
                continue
            if key not in low and c["id"] not in left_ids:
                viol.append(_v("claim_missing", b["id"],
                               f"claim {c['id']} ({c['key']!r}, {c['uid']}) is neither in the "
                               f"answer nor under Left out", claim=c["id"]))
            basis = c["basis"].split()[0] if c["basis"] else ""
            if basis in FIGURE_BASES and c["id"] not in left_ids:
                ok = any(key in _norm(" ".join(r))
                         for r in table_rows if _norm(r[1]).startswith(basis))
                if not ok:
                    viol.append(_v("figure_basis", b["id"],
                                   f"claim {c['id']} ({c['key']!r}) is {basis}: it needs a row "
                                   f"in the Measured vs projected table marked {basis}",
                                   claim=c["id"]))
        for d in b["disagreements"]:
            missing = [u for u in d["uids"] if f"kb://{u})" not in (disagree or "")]
            if disagree is None or missing:
                viol.append(_v("disagreement", b["id"],
                               f"disagreement {d['id']} ({d['what']}) needs its own entry under "
                               f"Where the sources disagree citing {', '.join(missing or d['uids'])}",
                               disagreement=d["id"]))
        if b["kind"] == "who":
            dated = [c for c in b["claims"] if DATE_RE.fullmatch(c["date"] or "")
                     and c["id"] not in left_ids]
            if dated:
                bullets = top_bullets(timeline)
                dates = [DATE_RE.match(ln.lstrip("-* ").strip()) for ln in bullets]
                if timeline is None or not bullets or not all(dates):
                    viol.append(_v("timeline", b["id"], "a who answer with dated claims needs a "
                                   "Timeline of '- YYYY-MM-DD …' bullets"))
                else:
                    ds = [m.group(0) for m in dates]
                    if ds != sorted(ds):
                        viol.append(_v("timeline", b["id"], "Timeline bullets are not in date order"))
                    lost = sorted({c["date"] for c in dated} - set(ds))
                    if lost:
                        viol.append(_v("timeline", b["id"],
                                       f"Timeline lacks the claim dates {', '.join(lost)}"))
    # headline counts
    head = first_paragraph(answer_text)
    counted = False
    for m in COUNT_RE.finditer(head):
        n_raw, noun = m.group("n").casefold(), m.group("noun").casefold()
        n = int(n_raw) if n_raw.isdigit() else NUMBER_WORDS[n_raw]
        stem = "people" if noun == "people" else noun[:-1]
        body = next((bd for h, bd in secs.items() if stem in h), None)
        if body is None and noun in ("people", "persons", "contacts"):
            body = find_section(secs, "people")
        if body is None:
            continue
        counted = True
        got = len(top_bullets(body))
        if got != n:
            viol.append(_v("headline_count", None,
                           f"the headline says {m.group(0)!r} but its section lists {got}",
                           said=n, listed=got))
    if any(b["kind"] == "who" for b in briefs):
        people = find_section(secs, "people")
        if people is None:
            viol.append(_v("headline_count", None, "a who answer lists its people under People"))
        elif not counted:
            viol.append(_v("headline_count", None, "a who answer's first paragraph states how "
                           "many people the People list holds, as a number"))
    return briefs, viol


def _parser():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--findings", required=True)
    ap.add_argument("--answer", required=True)
    ap.add_argument("--out")
    ap.add_argument("--kb", help="accepted for uniformity; unused")
    ap.add_argument("--backend", help="accepted for uniformity; unused (no graph calls)")
    return ap


def main(argv=None, client=None):   # client unused: no graph calls
    a = _parser().parse_args(argv)
    try:
        findings = Path(a.findings).read_text(encoding="utf-8")
        answer = Path(a.answer).read_text(encoding="utf-8")
    except OSError as e:
        kblib.emit_summary({"error": str(e)})
        return kblib.EXIT_STOP
    briefs, viol = check(findings, answer)
    if briefs is None:
        kblib.emit_summary({"briefs": 0, "violations": 0})
        return kblib.EXIT_VACUOUS
    res = {"briefs": [{"id": b["id"], "kind": b["kind"], "claims": len(b["claims"]),
                       "disagreements": len(b["disagreements"])} for b in briefs],
           "violations": viol}
    if a.out:
        kblib.write_json(a.out, res)
    kblib.emit_summary({"briefs": len(briefs), "violations": len(viol),
                        "codes": sorted({v["code"] for v in viol})})
    return kblib.EXIT_FAIL if viol else kblib.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
