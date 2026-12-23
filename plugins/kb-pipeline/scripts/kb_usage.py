#!/usr/bin/env python3
"""
kb_usage.py — the usage report every kb-ingest run ends with (kb-pipeline 2.3.0).

    kb_usage.py save   --run <run dir> --which start|end [--from <file>|-] [--unavailable "<why>"]
    kb_usage.py report --run <run dir> [--cost <cost.json>] [--work <dir>]… [--work-glob <glob>]…
                       [--markdown <md>] [--out <json>]

The operator is on a subscription: usage limits matter more than tokens or USD. The
orchestrator calls the app's ``mcp__ccd_session_mgmt__get_usage`` tool at preflight and at
close and hands its JSON to ``save`` (``--from`` a file, or ``-`` for stdin; the whole
result, its ``plan`` object or ``plan.windows`` all load). ``save`` writes
``<run>/usage-<which>.json``::

    {"which", "saved_at", "status": "ok"|"unavailable", "plan", "note",
     "windows": [{"label", "percentUsed", "resetsAt"}]}

A missing tool (``--unavailable "<why>"``), a status other than ``ok``, or input that does
not parse is saved as ``status: unavailable`` with the reason. It never blocks a run.

``report`` writes the markdown the final summary shows (``--markdown``, default
``<run>/usage.md``):

1. **Usage limits**: one row per window either snapshot returned: percent at start, at
   end, the change, and the reset time (in ``kb-pipeline.json`` ``usage.tz``, default IST).
   A window whose reset time moved, or whose percent fell, between start and end is flagged
   "reset during run". The figures are account-wide (other running sessions count) and in
   whole percent. With neither snapshot usable: "usage limit unavailable" and the reason.
2. **Agents by stage**: from ``kb_ingest_cost.py``'s ``--out`` JSON (default
   ``<run>/cost.json``) and the work dirs: per stage (triage, revise, identity, author,
   gate, then any other that ran) agents launched, model(s) with a count per model, notes
   or groups handled, tokens, and the re-runs (fix-pass re-authors, scoped re-gates,
   ``fix:`` agents). Missing or unreadable: "cost could not be computed" and the reason.
3. **Grouping**, one line from the work dirs' ``groups.json`` and ``batch.json``: author
   groups, how many held more than one note, the largest, and every item carried to a
   later sub-batch with its reason.

Work dirs: ``--work`` (repeatable), ``--work-glob`` (repeatable), else every
``<run>.<n>`` and ``<run>-L*.<n>`` beside the run dir (attach and seed dirs hold no
groups and are skipped).

Exit 0 always for a report or a save (an unavailable part is said in the output, never a
failure) · 2 bad arguments. stdout: one JSON summary line.
"""
import argparse
import glob
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402

STAGE_ORDER = ("triage", "revise", "identity", "person", "author", "gate")
RERUN_KINDS = ("reauthor", "scoped_gate", "fix")
RESET_TOLERANCE_S = 60
UNAVAILABLE = "usage limit unavailable"


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _ts(s):
    if not isinstance(s, str) or not s:
        return None
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8")), None
    except FileNotFoundError:
        return None, f"{path} not found"
    except (OSError, ValueError) as e:
        return None, f"{path} unreadable ({e})"


# ----- save --------------------------------------------------------------------

def parse_usage(raw):
    """The get_usage result (or its ``plan`` object, or ``plan.windows``) -> the saved
    record's ``status``, ``plan``, ``windows``, ``note``."""
    if isinstance(raw, list):
        plan = {"status": "ok", "windows": raw}
    elif isinstance(raw, dict):
        plan = raw.get("plan") if isinstance(raw.get("plan"), dict) else raw
    else:
        return {"status": "unavailable", "plan": None, "windows": [],
                "note": "the usage result is not a JSON object"}
    status = plan.get("status", "ok" if "windows" in plan else None)
    wins = plan.get("windows")
    if status != "ok" or not isinstance(wins, list):
        note = plan.get("note") or plan.get("message") or f"status {status!r}"
        return {"status": "unavailable", "plan": plan.get("plan"), "windows": [],
                "note": str(note)}
    out = []
    for w in wins:
        if not isinstance(w, dict) or not isinstance(w.get("label"), str):
            continue
        pct = w.get("percentUsed")
        out.append({"label": w["label"],
                     "percentUsed": int(round(pct)) if isinstance(pct, (int, float)) else None,
                     "resetsAt": w.get("resetsAt")})
    return {"status": "ok", "plan": plan.get("plan"), "windows": out, "note": None}


def cmd_save(a):
    rec = {"which": a.which, "saved_at": _now()}
    if a.unavailable is not None:
        rec.update(status="unavailable", plan=None, windows=[],
                   note=a.unavailable.strip() or "the usage tool is not available")
    else:
        try:
            text = sys.stdin.read() if a.from_ in (None, "-") else \
                Path(a.from_).read_text(encoding="utf-8")
            rec.update(parse_usage(json.loads(text)))
        except (OSError, ValueError) as e:
            rec.update(status="unavailable", plan=None, windows=[],
                       note=f"the usage result could not be read ({e})")
    out = Path(a.run) / f"usage-{a.which}.json"
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        kblib.write_json(out, rec)
        written = str(out)
    except OSError as e:
        written, rec["note"] = None, f"{rec.get('note') or ''} (not written: {e})".strip()
    print(json.dumps({"which": a.which, "status": rec["status"], "windows": len(rec["windows"]),
                      "out": written, "note": rec.get("note")}))
    return kblib.EXIT_OK


# ----- report: usage limits ------------------------------------------------------

def _tz():
    try:
        import kb_tuning
        u = kb_tuning.merged().get("usage") or {}
    except Exception:
        u = {}
    m = re.match(r"^([+-])(\d{2}):?(\d{2})$", str(u.get("tz") or "+05:30"))
    sign, hh, mm = (m.group(1), int(m.group(2)), int(m.group(3))) if m else ("+", 5, 30)
    off = timedelta(hours=hh, minutes=mm) * (1 if sign == "+" else -1)
    return timezone(off), str(u.get("tz_label") or "IST")


def _when(s, tz, label):
    d = _ts(s)
    return d.astimezone(tz).strftime("%a %d %b %H:%M ") + label if d else "not given"


def usage_rows(start, end):
    """``[{label, start, end, change, resets_at, reset_during_run}]`` over every window
    either snapshot returned, start's order first."""
    s_w = {w["label"]: w for w in (start or {}).get("windows") or []}
    e_w = {w["label"]: w for w in (end or {}).get("windows") or []}
    labels = list(s_w) + [x for x in e_w if x not in s_w]
    rows = []
    for lb in labels:
        s, e = s_w.get(lb), e_w.get(lb)
        sp = s.get("percentUsed") if s else None
        ep = e.get("percentUsed") if e else None
        reset = False
        if s and e:
            rs, re_ = _ts(s.get("resetsAt")), _ts(e.get("resetsAt"))
            if rs and re_ and abs((re_ - rs).total_seconds()) > RESET_TOLERANCE_S:
                reset = True
            if sp is not None and ep is not None and ep < sp:
                reset = True
        change = None if (sp is None or ep is None or reset) else ep - sp
        rows.append({"label": lb, "start": sp, "end": ep, "change": change,
                     "resets_at": (e or s).get("resetsAt"), "reset_during_run": reset})
    return rows


def _pct(v):
    return "n/a" if v is None else f"{v}%"


def usage_markdown(start, end, start_err, end_err):
    tz, tzl = _tz()
    ok_s = bool(start) and start.get("status") == "ok"
    ok_e = bool(end) and end.get("status") == "ok"
    L = ["### Usage limits", ""]
    if not ok_s and not ok_e:
        why = "; ".join(x for x in (
            start_err or (start or {}).get("note") and f"start: {start.get('note')}",
            end_err or (end or {}).get("note") and f"end: {end.get('note')}") if x)
        L.append(f"{UNAVAILABLE.capitalize()}" + (f" ({why})." if why else "."))
        return L, []
    rows = usage_rows(start if ok_s else None, end if ok_e else None)
    L.append("Account-wide: other running sessions are included. Whole percent, as the app "
             "reports them.")
    if not ok_s:
        L.append(f"Start: {UNAVAILABLE} ({start_err or (start or {}).get('note')}).")
    if not ok_e:
        L.append(f"End: {UNAVAILABLE} ({end_err or (end or {}).get('note')}).")
    L += ["", f"| Window | Start | End | Change | Resets ({tzl}) |", "|---|---:|---:|---:|---|"]
    for r in rows:
        if r["reset_during_run"]:
            ch = "reset during run"
        elif r["change"] is None:
            ch = "n/a"
        else:
            ch = f"{r['change']:+d}"
        L.append(f"| {r['label']} | {_pct(r['start'])} | {_pct(r['end'])} | {ch} | "
                 f"{_when(r['resets_at'], tz, tzl)} |")
    resets = [r["label"] for r in rows if r["reset_during_run"]]
    if resets:
        L.append("")
        L.append("Reset during the run: " + ", ".join(resets) + " (the change across a reset "
                 "is not the run's use).")
    return L, rows


# ----- report: agents by stage -----------------------------------------------------

def _short(model):
    return re.sub(r"^claude-", "", str(model or "unknown"))


def _unit(label):
    """An agent's unit of work: its label without the retry or re-gate suffixes."""
    return re.sub(r"(?::retry\d*|#\d+)$", "", label or "")


def _work_dirs(run, works, globs):
    dirs = [Path(w) for w in works]
    pats = list(globs) or [f"{run}.*", f"{run}-L*.*"]
    for g in pats:
        dirs += [Path(p) for p in sorted(glob.glob(g))]
    seen, out = set(), []
    for d in dirs:
        if d.is_dir() and not d.name.endswith(("-attach", "-seed")) and d.resolve() not in seen:
            seen.add(d.resolve())
            out.append(d)
    return out


def _groups(work_dirs):
    """``[(sub-batch, gid, [items])]`` over the work dirs' groups.json."""
    out = []
    for d in work_dirs:
        data, _ = _read_json(d / "groups.json")
        for g in (data or {}).get("groups") or []:
            if isinstance(g, dict) and isinstance(g.get("items"), list):
                out.append((d.name, g.get("gid"), list(g["items"])))
    return out


def stage_rows(cost, groups):
    agents = cost.get("agents") or []
    by = {}
    for a in agents:
        st = a.get("stage") or "other"
        r = by.setdefault(st, {"stage": st, "agents": 0, "models": {}, "tokens": 0,
                               "reruns": 0, "self_retries": 0, "units": set(),
                               "notes": set(), "pack_notes": 0})
        r["agents"] += 1
        m = a.get("model") or ((a.get("models") or ["unknown"])[0])
        r["models"][_short(m)] = r["models"].get(_short(m), 0) + 1
        r["tokens"] += int(a.get("total") or 0)
        if a.get("rework") in RERUN_KINDS:
            r["reruns"] += 1
        elif a.get("rework") == "author_retry":
            r["self_retries"] += 1
        r["units"].add(_unit(a.get("label")))
        if a.get("kind") == "note":
            r["notes"].add(a.get("owner"))
        else:
            pm = re.search(r"\((\d+) notes\)$", str(a.get("owner") or ""))
            if pm and _unit(a.get("label")) not in r.get("_packs", set()):
                r.setdefault("_packs", set()).add(_unit(a.get("label")))
                r["pack_notes"] += int(pm.group(1))
    group_notes = len({(sb, i) for sb, _, items in groups for i in items})
    rows = []
    order = [s for s in STAGE_ORDER if s in by] + sorted(s for s in by if s not in STAGE_ORDER)
    for st in order:
        r = by[st]
        if st in ("triage", "revise"):
            handled = f"{len(r['notes']) + r['pack_notes']} notes"
        elif st == "identity":
            handled = f"{len(r['units'])} batches"
        elif st == "author":
            handled = f"{len(r['units'])} groups" + (f", {group_notes} notes" if groups else "")
        elif st == "gate":
            handled = f"{len(r['units'])} groups"
        else:
            handled = f"{len(r['units'])} units"
        rows.append({"stage": st, "agents": r["agents"],
                     "models": sorted(r["models"].items(), key=lambda kv: (-kv[1], kv[0])),
                     "handled": handled, "tokens": r["tokens"], "reruns": r["reruns"],
                     "self_retries": r["self_retries"]})
    return rows


def stages_markdown(run_id, cost, cost_err, groups):
    L = ["", f"### Agents by stage: {run_id}", ""]
    if cost is None:
        L.append(f"Cost could not be computed ({cost_err}).")
        return L, []
    rows = stage_rows(cost, groups)
    if not rows:
        L.append("Cost could not be computed (no agents in the cost file).")
        return L, []
    L += ["| Stage | Agents | Models | Handled | Tokens | Re-runs (fix pass, re-gate) |",
          "|---|---:|---|---|---:|---:|"]
    for r in rows:
        models = ", ".join(f"{m} ×{n}" for m, n in r["models"])
        L.append(f"| {r['stage']} | {r['agents']} | {models} | {r['handled']} | "
                 f"{r['tokens']:,} | {r['reruns']} |")
    total = sum(r["tokens"] for r in rows)
    selfr = sum(r["self_retries"] for r in rows)
    L.append(f"| total | {sum(r['agents'] for r in rows)} | | | {total:,} | "
             f"{sum(r['reruns'] for r in rows)} |")
    if selfr:
        L += ["", f"Also {selfr} author self-validation retries inside the workflows "
                  "(counted in the agents above, not as re-runs)."]
    if cost.get("per_note_reliable") is False:
        L += ["", "Some group agents could not be tied to one sub-batch; their notes column "
                  "may be off (cost.json per_note_warnings)."]
    return L, rows


# ----- report: grouping --------------------------------------------------------------

def carried(work_dirs):
    out = []
    for d in work_dirs:
        rec, _ = _read_json(d / "batch.json")
        for row in (rec or {}).get("items") or []:
            if isinstance(row, dict) and row.get("carried_to"):
                note = str(row.get("note") or "")
                why = note.split(": ", 1)[1] if ": " in note else "no reason recorded"
                out.append({"item": row.get("id"), "from": d.name, "to": row["carried_to"],
                            "why": why})
    return out


def grouping_line(groups, carries):
    if not groups:
        g = "Grouping: no groups.json in the work dirs."
    else:
        multi = [x for x in groups if len(x[2]) > 1]
        big = max(groups, key=lambda x: len(x[2]))
        g = (f"Grouping: {len(groups)} author groups, {len(multi)} held more than one note; "
             f"largest {big[0]}:{big[1]} with {len(big[2])} notes.")
    if carries:
        g += " Carried to a later sub-batch: " + "; ".join(
            f"{c['item']} {c['from']} → {c['to']} ({c['why']})" for c in carries) + "."
    else:
        g += " No item carried to a later sub-batch."
    return g


# ----- report ----------------------------------------------------------------------------

def cmd_report(a):
    run = Path(a.run)
    start, s_err = _read_json(run / "usage-start.json")
    end, e_err = _read_json(run / "usage-end.json")
    lines, urows = usage_markdown(start, end, s_err, e_err)
    cost_path = Path(a.cost) if a.cost else run / "cost.json"
    cost, c_err = _read_json(cost_path)
    if cost is not None and not isinstance(cost, dict):
        cost, c_err = None, f"{cost_path} is not a cost report"
    works = _work_dirs(str(run), a.work, a.work_glob)
    groups = _groups(works)
    s_lines, srows = stages_markdown(run.name, cost, c_err, groups)
    lines += s_lines
    carries = carried(works)
    lines += ["", grouping_line(groups, carries)]
    md = "\n".join(lines) + "\n"
    out_md = Path(a.markdown) if a.markdown else run / "usage.md"
    try:
        out_md.write_text(md, encoding="utf-8")
        written = str(out_md)
    except OSError:
        written = None
        sys.stderr.write(md)
    res = {"usage": urows, "usage_available": bool(urows), "stages": srows,
           "cost_available": cost is not None, "cost_error": c_err if cost is None else None,
           "groups": len(groups), "carried": carries, "work_dirs": [str(w) for w in works]}
    if a.out:
        try:
            kblib.write_json(Path(a.out), res)
        except OSError:
            pass
    print(json.dumps({"markdown": written, "usage_available": res["usage_available"],
                      "windows": len(urows),
                      "reset_during_run": [r["label"] for r in urows if r["reset_during_run"]],
                      "cost_available": res["cost_available"], "stages": len(srows),
                      "groups": len(groups), "carried": len(carries)}))
    return kblib.EXIT_OK


def _parser():
    ap = argparse.ArgumentParser(description="kb-ingest usage report (limits, agents by stage).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("save", help="save a get_usage result as usage-start/end.json")
    s.add_argument("--run", required=True, help="the run dir")
    s.add_argument("--which", required=True, choices=("start", "end"))
    s.add_argument("--from", dest="from_", help="the get_usage JSON (a file, or - for stdin)")
    s.add_argument("--unavailable", help="the tool is missing or failed: the reason")
    r = sub.add_parser("report", help="write the usage report markdown")
    r.add_argument("--run", required=True, help="the run dir")
    r.add_argument("--cost", help="kb_ingest_cost.py --out JSON (default <run>/cost.json)")
    r.add_argument("--work", action="append", default=[], help="a sub-batch work dir")
    r.add_argument("--work-glob", action="append", default=[], help="a glob of work dirs")
    r.add_argument("--markdown", help="where to write it (default <run>/usage.md)")
    r.add_argument("--out", help="the report as JSON")
    return ap


def main(argv=None):
    a = _parser().parse_args(argv)
    return cmd_save(a) if a.cmd == "save" else cmd_report(a)


if __name__ == "__main__":
    sys.exit(main())
