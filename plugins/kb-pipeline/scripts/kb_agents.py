#!/usr/bin/env python3
"""
kb_agents.py — count the sub-agents running in this Claude Code session, against the
concurrency cap (proposal A7). Read-only: it opens transcripts and journals, changes
nothing, has no graph access and makes no model call.

    kb_agents.py count [--session-dir <dir>] [--project-dir <dir>] [--projects-root <dir>]
                       [--live-hours 6] [--stale-minutes 30] [--config <kb-pipeline.json>]
                       [--out <file.json>]

Run it before every Workflow launch (and before a plain Agent fan-out). Count running
agents, not workflows: a gate workflow self-throttles, an author workflow runs one agent
per unit.

What counts as running:

- Workflow agents. Each workflow of the session keeps
  ``<session dir>/subagents/workflows/<wf>/journal.jsonl``: a ``started`` event per
  agent (``agentId``, ``label``) and a ``result`` (or ``error`` / ``failed`` /
  ``skipped`` / ``cancelled`` / ``killed``) event when it ends. Running = started with no
  end event, in a journal written within ``--live-hours`` (default 6). A running agent
  whose own transcript (``agent-<id>.jsonl`` in that dir) exists and was last written more
  than ``--stale-minutes`` ago (default 30) is reported as stale and not counted (a
  workflow that was killed leaves started agents with no result).
- Plain sub-agents (Agent tool). ``<session dir>/subagents/agent-<id>.jsonl``: finished
  when its last assistant message ended the turn (``stop_reason`` end_turn, stop_sequence,
  max_tokens or refusal, with no tool call) or called ``SubagentHandback``; otherwise
  running when written within ``--stale-minutes``, else stale.

The session dir. ``--session-dir`` wins. Else the newest session dir under
``--project-dir``. Else the session named by the environment variable
``CLAUDE_CODE_SESSION_ID`` (``<projects root>/*/<id>``), when it exists. Else the newest
session dir under ``<projects root>/<cwd slug>/``, where the projects root is
``~/.claude/projects`` (``--projects-root``) and the slug is the working directory with every
character other than a letter or digit replaced by ``-`` (``/Users/me/x`` ->
``-Users-me-x``). "Newest" is by the last write of the session's ``<id>.jsonl`` transcript
(else of the dir). A session dir is a dir under the project dir that holds ``subagents/``
or has a sibling ``<name>.jsonl``.

The cap comes from ``kb_tuning.concurrency()``: ``agent_cap`` (default 55, the
``concurrency`` block of kb-pipeline.json) and ``hard_ceiling`` (64, Claude Code's own
per-session sub-agent limit).

stdout: a table (one row per live workflow with running agents, one for plain sub-agents,
then ``TOTAL <n>``) and, as the last line, the one-line JSON summary
``{total, workflows, plain, stale, agent_cap, hard_ceiling, headroom, at_cap, session_dir}``.
``--out`` writes the full result (rows with the running labels).

Exit: 0 under the cap · 1 at or over ``agent_cap`` (do not launch; wait for agents to
finish) · 2 no session dir found, or a bad argument or config.
"""
import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402
import kb_tuning  # noqa: E402

END_EVENTS = ("result", "error", "failed", "skipped", "cancelled", "canceled", "killed")
END_STOPS = ("end_turn", "stop_sequence", "max_tokens", "refusal")
HANDBACK = "SubagentHandback"


def _jsonl(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except ValueError:
                    continue
    except OSError:
        return


def _mtime(p):
    try:
        return os.path.getmtime(p)
    except OSError:
        return None


# ----- finding the session dir ------------------------------------------------

def cwd_slug(cwd=None):
    return re.sub(r"[^A-Za-z0-9]", "-", str(cwd or os.getcwd()))


def _is_session(d):
    return d.is_dir() and ((d / "subagents").is_dir() or d.with_name(d.name + ".jsonl").is_file())


def newest_session(project_dir):
    """The newest session dir under a project dir, or None."""
    pd = Path(project_dir).expanduser()
    if not pd.is_dir():
        return None
    best, best_t = None, None
    for d in pd.iterdir():
        if not _is_session(d):
            continue
        t = _mtime(d.with_name(d.name + ".jsonl")) or _mtime(d)
        if best_t is None or (t or 0) > best_t:
            best, best_t = d, t or 0
    return best


def find_session(session_dir=None, project_dir=None, projects_root=None, env=None, cwd=None):
    """-> (session dir Path or None, how it was found)."""
    if session_dir:
        p = Path(session_dir).expanduser()
        return (p, "--session-dir") if p.is_dir() else (None, "--session-dir is not a directory")
    if project_dir:
        return newest_session(project_dir), "newest under --project-dir"
    root = Path(projects_root or "~/.claude/projects").expanduser()
    sid = (env if env is not None else os.environ).get("CLAUDE_CODE_SESSION_ID")
    if sid and root.is_dir():
        for pd in sorted(root.iterdir()):
            cand = pd / sid
            if cand.is_dir():
                return cand, "CLAUDE_CODE_SESSION_ID"
    return newest_session(root / cwd_slug(cwd)), "newest under the cwd's project dir"


# ----- counting ---------------------------------------------------------------

def _kind(label):
    return (label or "?").split(":", 1)[0] or "?"


def workflow_rows(session, now, live_hours, stale_minutes):
    rows, stale = [], []
    base = Path(session) / "subagents" / "workflows"
    if not base.is_dir():
        return rows, stale
    for wf in sorted(p for p in base.iterdir() if p.is_dir()):
        j = wf / "journal.jsonl"
        t = _mtime(j)
        if t is None or now - t > live_hours * 3600:
            continue
        started, done = {}, set()
        for e in _jsonl(j):
            aid = e.get("agentId")
            if not aid:
                continue
            if e.get("type") == "started":
                started[aid] = e.get("label") or ""
            elif e.get("type") in END_EVENTS:
                done.add(aid)
        running = []
        for aid, label in started.items():
            if aid in done:
                continue
            at = _mtime(wf / ("agent-%s.jsonl" % aid))
            if at is not None and now - at > stale_minutes * 60:
                stale.append({"workflow": wf.name, "agent_id": aid, "label": label,
                              "idle_minutes": int((now - at) // 60)})
                continue
            running.append(label)
        if running:
            kinds = {}
            for lb in running:
                kinds[_kind(lb)] = kinds.get(_kind(lb), 0) + 1
            rows.append({"workflow": wf.name, "running": len(running),
                         "done": len(done & set(started)), "kinds": kinds,
                         "labels": sorted(running)})
    return rows, stale


def plain_state(path, now, stale_minutes):
    """'finished' | 'running' | 'stale' for a plain sub-agent transcript."""
    last = None
    for e in _jsonl(path):
        if e.get("type") == "assistant":
            last = (e.get("message") or {})
    if last is not None:
        content = last.get("content") if isinstance(last.get("content"), list) else []
        tools = [b.get("name") for b in content if isinstance(b, dict) and b.get("type") == "tool_use"]
        if HANDBACK in tools or (last.get("stop_reason") in END_STOPS and not tools):
            return "finished"
    t = _mtime(path)
    if t is not None and now - t > stale_minutes * 60:
        return "stale"
    return "running"


def plain_rows(session, now, stale_minutes):
    running, stale = [], []
    base = Path(session) / "subagents"
    if not base.is_dir():
        return running, stale
    for p in sorted(base.glob("agent-*.jsonl")):
        st = plain_state(p, now, stale_minutes)
        if st == "finished":
            continue
        aid = p.name[len("agent-"):-len(".jsonl")]
        meta = {}
        try:
            meta = json.loads(p.with_name("agent-%s.meta.json" % aid).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        row = {"agent_id": aid, "description": meta.get("description") or "",
               "agent_type": meta.get("agentType")}
        if st == "stale":
            row["idle_minutes"] = int((now - (_mtime(p) or now)) // 60)
            stale.append(row)
        else:
            running.append(row)
    return running, stale


def count(session, config=None, live_hours=6.0, stale_minutes=30.0, now=None):
    now = time.time() if now is None else now
    conc = kb_tuning.concurrency(config)            # None: the plugin config, else the defaults
    wf, wf_stale = workflow_rows(session, now, live_hours, stale_minutes)
    plain, plain_stale = plain_rows(session, now, stale_minutes)
    total = sum(r["running"] for r in wf) + len(plain)
    cap, ceiling = int(conc["agent_cap"]), int(conc["hard_ceiling"])
    return {"session_dir": str(session), "workflows": wf, "plain": plain,
            "stale": wf_stale + plain_stale, "total": total, "agent_cap": cap,
            "hard_ceiling": ceiling, "headroom": max(0, cap - total), "at_cap": total >= cap}


def table(res):
    L = ["%-28s %7s %6s  %s" % ("workflow", "running", "done", "kinds")]
    for r in res["workflows"]:
        L.append("%-28s %7d %6d  %s" % (r["workflow"], r["running"], r["done"],
                                         ", ".join("%s %d" % kv for kv in sorted(r["kinds"].items()))))
    if res["plain"]:
        L.append("%-28s %7d %6s  %s" % ("plain sub-agents", len(res["plain"]), "-",
                                         "; ".join(p["description"][:40] for p in res["plain"][:4])))
    if res["stale"]:
        L.append("(stale, not counted: %d)" % len(res["stale"]))
    L.append("TOTAL %d  (agent_cap %d, hard_ceiling %d, headroom %d)%s" % (
        res["total"], res["agent_cap"], res["hard_ceiling"], res["headroom"],
        "  AT CAP: do not launch" if res["at_cap"] else ""))
    return "\n".join(L)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("count", help="running agents of this session against the cap")
    c.add_argument("--session-dir", help="the session dir (holds subagents/)")
    c.add_argument("--project-dir", help="a project dir under ~/.claude/projects; its newest session is used")
    c.add_argument("--projects-root", default="~/.claude/projects")
    c.add_argument("--live-hours", type=float, default=6.0,
                   help="a workflow journal older than this is not live (default 6)")
    c.add_argument("--stale-minutes", type=float, default=30.0,
                   help="a running agent whose transcript is idle this long is stale (default 30)")
    c.add_argument("--config", help="a kb-pipeline.json (default: the plugin config, else the defaults)")
    c.add_argument("--out", help="full result JSON")
    a = ap.parse_args(argv)

    cfg = None
    if a.config:
        try:
            cfg = json.loads(Path(a.config).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            kblib.emit_summary({"error": "config: %s" % e, "exit": kblib.EXIT_STOP})
            return kblib.EXIT_STOP
    session, how = find_session(a.session_dir, a.project_dir, a.projects_root)
    if session is None:
        kblib.emit_summary({"error": "no session dir found (%s)" % how, "exit": kblib.EXIT_STOP})
        return kblib.EXIT_STOP
    res = count(session, cfg, a.live_hours, a.stale_minutes)
    res["found_by"] = how
    if a.out:
        kblib.write_json(a.out, res)
    print(table(res))
    kblib.emit_summary({"total": res["total"], "workflows": len(res["workflows"]),
                        "plain": len(res["plain"]), "stale": len(res["stale"]),
                        "agent_cap": res["agent_cap"], "hard_ceiling": res["hard_ceiling"],
                        "headroom": res["headroom"], "at_cap": res["at_cap"],
                        "session_dir": res["session_dir"], "found_by": how, "out": a.out})
    return kblib.EXIT_FAIL if res["at_cap"] else kblib.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
