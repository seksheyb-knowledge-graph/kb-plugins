#!/usr/bin/env python3
"""
kb_coverage.py — blind competency questions, and coverage reported as kept / prose-only /
missing (proposal E2). Read-only toward the graph: no graph call, no model call; writes
only ``--out`` (and ``--markdown``).

    kb_coverage.py blind  --questions <file> --out <file> [--allow id,question,...]
    kb_coverage.py check  --questions <file> [--allow ...]
    kb_coverage.py report --grades <file> [<file> ...] [--by library,category]
                          [--out <file.json>] [--markdown <file.md>]

blind. Competency answerers never see expected answers. ``blind`` reads a questions file
(JSON: a list of rows, or an object holding the list under ``questions``, ``items`` or
``rows``; or JSONL, one row per line) and writes a questions-only file
``{"questions": [{id, question, ...}]}``: each row keeps only the keys in the allow-list
(default ``id, question, library, libraries, category, audience``; ``text`` / ``q`` are
read as ``question``) and only string or list-of-string values. Everything else (expected
answers, keys, baselines, grader notes, primary/supporting uids, answerable verdicts) is
dropped and its key names are reported in the summary (``dropped_keys``). A row with no id
or no question text stops the run (exit 2). ``--out`` must differ from ``--questions``.
Give answerers only this file; the grader alone gets the original.

check. Exit 1 when a questions file carries any key outside the allow-list (or a
non-string value): run it on the file an answerer brief names, before launching answerers.

report. Coverage of a gate check for losses, graded per checked fact (or per question):
rows ``{id, verdict, library?, category?, judge?, ...}`` with verdict ``kept`` (in the
graph as structure: an atom, edge, field or event), ``prose-only`` (only in an atom's prose
or a hub line) or ``missing`` (not in the graph). ``prose_only`` and ``prose`` are read as
``prose-only``. Rows from several files (or several judges) are merged by id: when a row
names a ``judge`` and an id has verdicts from more than one judge, the id takes the worst
verdict (missing < prose-only < kept) and the judges' agreement is reported. Counts and
shares are printed overall and per value of each ``--by`` key (default
``library,category``; a row without the key counts under ``-``). stdout: the table, then
the one-line JSON summary as the last line.

Exit: 0 written / clean · 1 ``check`` found extra keys, or ``report`` found rows with an
unknown verdict (listed; they are left out of the counts) · 2 a file is missing,
unreadable or malformed, or a bad argument · 3 no rows (vacuous).
"""
import argparse
import json
import os
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402

DEFAULT_ALLOW = ("id", "question", "library", "libraries", "category", "audience")
QUESTION_ALIASES = ("question", "text", "q")
VERDICTS = ("kept", "prose-only", "missing")
VERDICT_ALIASES = {"kept": "kept", "prose-only": "prose-only", "prose_only": "prose-only",
                   "prose": "prose-only", "missing": "missing"}
RANK = {"missing": 0, "prose-only": 1, "kept": 2}


class BadInput(Exception):
    pass


def read_rows(path, keys=("questions", "items", "rows", "grades")):
    """Rows of a JSON list / object-with-list / JSONL file."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as e:
        raise BadInput("cannot read %s: %s" % (path, e))
    try:
        data = json.loads(text)
    except ValueError:
        data = []
        for n, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                data.append(json.loads(line))
            except ValueError:
                raise BadInput("%s line %d is not JSON" % (path, n))
    if isinstance(data, dict):
        for k in keys:
            if isinstance(data.get(k), list):
                data = data[k]
                break
        else:
            raise BadInput("%s holds no list under %s" % (path, "/".join(keys)))
    if not isinstance(data, list) or not all(isinstance(r, dict) for r in data):
        raise BadInput("%s is not a list of objects" % path)
    return data


def _allow(arg):
    if not arg:
        return DEFAULT_ALLOW
    keys = tuple(k.strip() for k in arg.split(",") if k.strip())
    return tuple(dict.fromkeys(("id", "question") + keys))     # id and question always kept


def _clean_value(v):
    if isinstance(v, str):
        return v
    if isinstance(v, list) and all(isinstance(x, str) for x in v):
        return list(v)
    return None


def blind_rows(rows, allow):
    """-> (questions-only rows, sorted dropped key names)."""
    out, dropped = [], set()
    for n, r in enumerate(rows, 1):
        q = next((r[k] for k in QUESTION_ALIASES if isinstance(r.get(k), str) and r[k].strip()), None)
        rid = r.get("id")
        if not isinstance(rid, (str, int)) or str(rid).strip() == "" or q is None:
            raise BadInput("row %d has no id or no question text" % n)
        row = {"id": str(rid), "question": q}       # an alias (text, q) is folded into question
        for k, v in r.items():
            if k == "id" or k in QUESTION_ALIASES:
                continue
            cv = _clean_value(v)
            if k in allow and cv is not None:
                row[k] = cv
            else:
                dropped.add(k)
        out.append(row)
    return out, sorted(dropped)


def check_rows(rows, allow):
    """Keys (and non-string values) a blind file must not carry: [{id, key}]."""
    bad = []
    for r in rows:
        for k, v in r.items():
            if k not in allow or _clean_value(v) is None:
                bad.append({"id": str(r.get("id")), "key": k})
    return bad


# ----- report ---------------------------------------------------------------------

def merge(rows):
    """-> (per-id rows with one verdict, unknown-verdict rows, agreement dict)."""
    by_id, unknown, judged = {}, [], {}
    for r in rows:
        v = VERDICT_ALIASES.get(str(r.get("verdict", "")).strip().lower())
        rid = str(r.get("id", ""))
        if v is None or not rid:
            unknown.append({"id": rid, "verdict": r.get("verdict")})
            continue
        if r.get("judge") is not None:
            judged.setdefault(rid, {})[str(r["judge"])] = v
        cur = by_id.get(rid)
        if cur is None:
            by_id[rid] = dict(r, verdict=v)
        elif RANK[v] < RANK[cur["verdict"]]:      # the worse verdict wins
            by_id[rid] = dict(cur, **{k: x for k, x in r.items() if k not in cur}, verdict=v)
        else:
            for k, x in r.items():
                cur.setdefault(k, x)
    multi = {i: js for i, js in judged.items() if len(js) > 1}
    agree = sum(1 for js in multi.values() if len(set(js.values())) == 1)
    agreement = {"ids_with_several_judges": len(multi), "agree": agree,
                 "share": round(agree / len(multi), 4) if multi else None,
                 "disagreements": sorted(i for i, js in multi.items() if len(set(js.values())) > 1)}
    return list(by_id.values()), unknown, agreement


def tally(rows):
    c = {v: 0 for v in VERDICTS}
    for r in rows:
        c[r["verdict"]] += 1
    n = len(rows)
    return {"n": n, **c, **{"%s_share" % v: (round(c[v] / n, 4) if n else None) for v in VERDICTS}}


def report(rows, by):
    merged, unknown, agreement = merge(rows)
    groups = {}
    for key in by:
        vals = {}
        for r in merged:
            val = r.get(key)
            val = ", ".join(val) if isinstance(val, list) else (str(val) if val not in (None, "") else "-")
            vals.setdefault(val, []).append(r)
        groups[key] = {val: tally(rs) for val, rs in sorted(vals.items())}
    return {"overall": tally(merged), "by": groups, "unknown_verdicts": unknown,
            "agreement": agreement, "rows": len(rows), "ids": len(merged)}


def _pct(x):
    return "" if x is None else "{:.0%}".format(x)


def table(res, by):
    L = ["| Group | n | kept | prose-only | missing | kept % | prose-only % | missing % |",
         "|---|---:|---:|---:|---:|---:|---:|---:|"]

    def line(name, t):
        L.append("| %s | %d | %d | %d | %d | %s | %s | %s |" % (
            name, t["n"], t["kept"], t["prose-only"], t["missing"], _pct(t["kept_share"]),
            _pct(t["prose-only_share"]), _pct(t["missing_share"])))

    line("**all**", res["overall"])
    for key in by:
        for val, t in res["by"][key].items():
            line("%s: %s" % (key, val), t)
    ag = res["agreement"]
    if ag["ids_with_several_judges"]:
        L += ["", "Judges agree on %d of %d ids with several judges (%s); the worse verdict was kept."
              % (ag["agree"], ag["ids_with_several_judges"], _pct(ag["share"]))]
    if res["unknown_verdicts"]:
        L += ["", "Rows with an unknown verdict (not counted): %d." % len(res["unknown_verdicts"])]
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("blind", help="write a questions-only file for blind answerers")
    b.add_argument("--questions", required=True)
    b.add_argument("--out", required=True)
    b.add_argument("--allow", help="comma-separated keys to keep (default: %s)" % ",".join(DEFAULT_ALLOW))
    c = sub.add_parser("check", help="exit 1 when a questions file is not blind")
    c.add_argument("--questions", required=True)
    c.add_argument("--allow")
    r = sub.add_parser("report", help="kept / prose-only / missing counts and shares")
    r.add_argument("--grades", nargs="+", required=True)
    r.add_argument("--by", default="library,category")
    r.add_argument("--out")
    r.add_argument("--markdown")
    a = ap.parse_args(argv)

    try:
        if a.cmd == "blind":
            if os.path.realpath(a.out) == os.path.realpath(a.questions):
                raise BadInput("--out must not overwrite --questions")
            rows = read_rows(a.questions)
            if not rows:
                kblib.emit_summary({"error": "no questions", "exit": kblib.EXIT_VACUOUS})
                return kblib.EXIT_VACUOUS
            allow = _allow(a.allow)
            out, dropped = blind_rows(rows, allow)
            kblib.write_json(a.out, {"questions": out})
            kblib.emit_summary({"questions": len(out), "kept_keys": list(allow),
                                "dropped_keys": dropped, "out": a.out})
            return kblib.EXIT_OK
        if a.cmd == "check":
            rows = read_rows(a.questions)
            if not rows:
                kblib.emit_summary({"error": "no questions", "exit": kblib.EXIT_VACUOUS})
                return kblib.EXIT_VACUOUS
            bad = check_rows(rows, _allow(a.allow))
            kblib.emit_summary({"questions": len(rows), "blind": not bad,
                                "extra_keys": sorted({x["key"] for x in bad}),
                                "rows_with_extra_keys": len({x["id"] for x in bad})})
            return kblib.EXIT_FAIL if bad else kblib.EXIT_OK
        # report
        rows = []
        for g in a.grades:
            rows += read_rows(g)
        if not rows:
            kblib.emit_summary({"error": "no graded rows", "exit": kblib.EXIT_VACUOUS})
            return kblib.EXIT_VACUOUS
        by = [k.strip() for k in (a.by or "").split(",") if k.strip()]
        res = report(rows, by)
        if a.out:
            kblib.write_json(a.out, res)
        md = table(res, by)
        if a.markdown:
            Path(a.markdown).write_text("# Coverage (kept / prose-only / missing)\n\n" + md + "\n",
                                        encoding="utf-8")
        print(md)
        o = res["overall"]
        kblib.emit_summary({"ids": res["ids"], "kept": o["kept"], "prose_only": o["prose-only"],
                            "missing": o["missing"], "kept_share": o["kept_share"],
                            "prose_only_share": o["prose-only_share"], "missing_share": o["missing_share"],
                            "unknown_verdicts": len(res["unknown_verdicts"]),
                            "judge_agreement": res["agreement"]["share"], "out": a.out,
                            "markdown": a.markdown})
        return kblib.EXIT_FAIL if res["unknown_verdicts"] else kblib.EXIT_OK
    except BadInput as e:
        kblib.emit_summary({"error": str(e), "exit": kblib.EXIT_STOP})
        return kblib.EXIT_STOP


if __name__ == "__main__":
    sys.exit(main())
