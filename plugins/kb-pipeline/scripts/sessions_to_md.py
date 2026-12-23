#!/usr/bin/env python3
"""
sessions_to_md.py

Producer: renders a Claude Code session transcript into ONE raw markdown note
under the kb raw tree's session root, for the kb-capture skill.

This is the SESSION producer, sibling to tika_to_md.py (documents). It is
deliberately single-session and on-demand: the operator runs kb-capture at
the end of a session, before archiving it. There is no sweep and no extraction
watermark — pressing the button IS the "this session held a real decision"
signal, and kb-ingest's ledger handles reruns and resumes.

Mechanical only. It never judges what is atom-worthy; it renders, and triage
belongs to ingest.

Exit codes: 0 wrote or unchanged | 1 error | 3 nothing to capture.
"""

import argparse
import datetime
import json
import os
import re
import sys
from pathlib import Path

PROJECTS_ROOT = Path.home() / ".claude" / "projects"
DEFAULT_OUT_ROOT = "_raw/my/Cowork Sessions"

# Claude Desktop's local-agent-mode-sessions tree embeds a full second
# ~/.claude tree per session: .../<orgId>/<userId>/local_<localSessionId>/
# .claude/projects/<slug>/<cliSessionId>.jsonl. Each `.../local_*/.claude/
# projects` directory is a projects-root exactly like PROJECTS_ROOT (it
# contains slug-named project dirs, which contain the *.jsonl files) — so
# auto-discovery just finds those and treats them the same way.
DESKTOP_SESSIONS_ROOT = (
    Path.home() / "Library" / "Application Support" / "Claude" / "local-agent-mode-sessions"
)

# Per-message character caps. User turns are the signal; assistant prose is
# mostly restatement, so it is capped harder. Decision blocks are never capped.
USER_CAP = 4000
ASSISTANT_CAP = 800

SYSTEM_REMINDER_RE = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
COMMAND_NAME_RE = re.compile(r"<command-name>([^<\n]{1,120})")
LOCAL_STDOUT_RE = re.compile(r"<local-command-stdout>.*?</local-command-stdout>", re.S)

# A whole SKILL.md gets injected as a `user` turn when a skill loads — that is
# the harness talking to the model, not the operator, and at 50k+ chars it
# drowns the real signal. Every such injection observed so far opens with
# this exact preamble; matched at the start of the (already-stripped) text.
SKILL_BODY_RE = re.compile(r"^Base directory for this skill:")

# Skills that gate in prose rather than via AskUserQuestion mark the block
# with this phrase (seen verbatim, bolded, with a pause emoji in front, as
# "**⏸ Waiting on your input:**"). Matched loosely since the exact glyph/
# markdown wrapping is a skill-authoring convention, not a contract.
PROSE_GATE_RE = re.compile(r"waiting on your input", re.IGNORECASE)


# ------------------------------------------------------------------ discovery

def slugify_cwd(path):
    """Claude Code's project-dir slug: '/' and '.' both become '-'."""
    return str(path).replace("/", "-").replace(".", "-")


def discover_desktop_projects_roots():
    """Auto-discover Claude Desktop's local-agent-mode-sessions transcripts.

    Each match is a `.claude/projects` dir with the same shape as
    PROJECTS_ROOT (slug-named subdirs holding `*.jsonl` files), so it slots
    into `projects_roots()` unchanged — no separate code path needed to walk
    it. Returns [] quietly if the tree does not exist (non-macOS, or Desktop
    never used).
    """
    if not DESKTOP_SESSIONS_ROOT.is_dir():
        return []
    try:
        return sorted(
            p for p in DESKTOP_SESSIONS_ROOT.glob("*/*/local_*/.claude/projects")
            if p.is_dir()
        )
    except OSError:
        return []


def projects_roots(extra_roots=None):
    """All projects-roots to search: the primary ~/.claude/projects, any
    --projects-root the caller passed (repeatable), and Claude Desktop
    auto-discovery — deduped, primary first."""
    roots, seen = [], set()

    def add(p):
        p = Path(p).expanduser()
        key = str(p.resolve()) if p.exists() else str(p)
        if key in seen:
            return
        seen.add(key)
        if p.is_dir():
            roots.append(p)

    add(PROJECTS_ROOT)
    for r in (extra_roots or []):
        add(r)
    for r in discover_desktop_projects_roots():
        add(r)
    return roots


def candidate_dirs(cwd, any_cwd=False, extra_roots=None):
    roots = projects_roots(extra_roots)
    if any_cwd:
        out = []
        for root in roots:
            out.extend(d for d in root.iterdir() if d.is_dir())
        return sorted(out)
    slug = slugify_cwd(Path(cwd).resolve())
    exact = [root / slug for root in roots if (root / slug).is_dir()]
    if exact:
        return exact
    # cwd casing can differ from the slug on case-insensitive filesystems
    low = slug.lower()
    out = []
    for root in roots:
        out.extend(d for d in root.iterdir() if d.is_dir() and d.name.lower() == low)
    return sorted(out)


def desktop_session_title(jsonl_path):
    """Best-effort human title for a Claude Desktop transcript.

    The sibling config JSON lives one level above the `local_<id>` directory
    that holds `.claude/projects/...`, named `<local_id>.json` — e.g.
    `.../local_431cb4c5-....json` next to `.../local_431cb4c5-.../`. It
    carries a `title` field such as "Fed Bank call plan". This only fires
    when that exact layout is found; otherwise it returns None rather than
    guessing — a plain Claude Code session (no `local_*` ancestor) always
    returns None here.
    """
    anc = None
    for parent in jsonl_path.parents:
        if parent.name.startswith("local_"):
            anc = parent
            break
    if anc is None:
        return None
    config = anc.parent / f"{anc.name}.json"
    if not config.is_file():
        return None
    try:
        data = json.loads(config.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    title = data.get("title") if isinstance(data, dict) else None
    return title.strip() if isinstance(title, str) and title.strip() else None


def find_sessions(cwd, any_cwd=False, session=None, extra_roots=None):
    """Return [(path, mtime)] newest first. `session` matches an id prefix."""
    out = []
    for d in candidate_dirs(cwd, any_cwd, extra_roots):
        for f in d.glob("*.jsonl"):
            if session and not f.stem.startswith(session):
                continue
            try:
                out.append((f, f.stat().st_mtime))
            except OSError:
                continue
    if session and not out:  # allow an id from any project dir
        for d in candidate_dirs(cwd, any_cwd=True, extra_roots=extra_roots):
            for f in d.glob("*.jsonl"):
                if f.stem.startswith(session):
                    out.append((f, f.stat().st_mtime))
    return sorted(out, key=lambda t: t[1], reverse=True)


# -------------------------------------------------------------------- parsing

def load_entries(path):
    entries = []
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return entries


def clean_text(s):
    s = SYSTEM_REMINDER_RE.sub("", s or "")
    s = LOCAL_STDOUT_RE.sub("", s)
    return s.strip()


def text_blocks(content):
    """Prose only — never tool_use, tool_result, thinking or images."""
    if isinstance(content, str):
        return [content]
    if not isinstance(content, list):
        return []
    out = []
    for p in content:
        if not isinstance(p, dict):
            continue
        if p.get("type") == "text" and isinstance(p.get("text"), str):
            out.append(p["text"])
    return out


def answer_text(tur, idx, question):
    """Chosen answer: structured `answers` first, tool_result string as fallback."""
    if isinstance(tur, dict):
        ans = tur.get("answers")
        if isinstance(ans, list) and idx < len(ans):
            a = ans[idx]
            if isinstance(a, str):
                return a
            if isinstance(a, dict):
                for k in ("answer", "label", "value", "choice", "text"):
                    if isinstance(a.get(k), str):
                        return a[k]
                return json.dumps(a, ensure_ascii=False)
        if isinstance(ans, dict):
            v = ans.get(question)
            if isinstance(v, str):
                return v
    return None


def parse_session(path):
    entries = load_entries(path)
    turns, decisions, skills, commands = [], [], [], []
    pending = {}   # tool_use_id -> question payload
    first_ts = last_ts = None
    cwd = None
    skill_body_turns = 0

    for d in entries:
        if d.get("isSidechain"):     # subagent turns are not the operator's
            continue
        ts = d.get("timestamp")
        if ts:
            first_ts = first_ts or ts
            last_ts = ts
        cwd = cwd or d.get("cwd")
        etype = d.get("type")
        msg = d.get("message") or {}
        content = msg.get("content")

        if etype == "assistant" and isinstance(content, list):
            for p in content:
                if not isinstance(p, dict) or p.get("type") != "tool_use":
                    continue
                name, inp = p.get("name"), p.get("input") or {}
                if name == "AskUserQuestion":
                    pending[p.get("id")] = (inp.get("questions") or [], ts)
                elif name == "Skill" and isinstance(inp.get("skill"), str):
                    skills.append(inp["skill"])

        # AskUserQuestion resolution rides on the user entry carrying the result
        tur = d.get("toolUseResult")
        if isinstance(content, list):
            for p in content:
                if not isinstance(p, dict) or p.get("type") != "tool_result":
                    continue
                got = pending.pop(p.get("tool_use_id"), None)
                if not got:
                    continue
                questions, qts = got
                raw = p.get("content")
                raw = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
                for i, q in enumerate(questions):
                    if not isinstance(q, dict):
                        continue
                    qtext = q.get("question", "")
                    chosen = answer_text(tur, i, qtext)
                    if chosen is None:
                        m = re.search(re.escape(qtext) + r'"\s*=\s*"(.*?)"(?:\s|,|$)', raw, re.S)
                        chosen = m.group(1) if m else "(not recorded)"
                    decisions.append({
                        "ts": qts or ts,
                        "header": q.get("header", ""),
                        "question": qtext,
                        "options": [o for o in (q.get("options") or [])
                                    if isinstance(o, dict)],
                        "chosen": chosen,
                        "source": "structured",
                    })

        for blk in text_blocks(content):
            for m in COMMAND_NAME_RE.finditer(blk):
                cmd = m.group(1).strip()
                if cmd.startswith("/"):
                    commands.append(cmd)
            txt = clean_text(blk)
            if not txt or txt.startswith("<"):
                continue
            if etype == "user" and SKILL_BODY_RE.match(txt):
                # Whole SKILL.md injected as operator turn — harness plumbing,
                # not operator signal. See SKILL_BODY_RE for why.
                skill_body_turns += 1
                continue
            if etype in ("user", "assistant"):
                turns.append({"role": etype, "ts": ts, "text": txt})

    def dedupe(seq):
        seen, out = set(), []
        for x in seq:
            if x not in seen:
                seen.add(x); out.append(x)
        return out

    decisions.extend(mine_prose_gates(turns))

    return {
        "session_id": path.stem,
        "project_dir": path.parent.name,
        "cwd": cwd,
        "started": first_ts,
        "ended": last_ts,
        "turns": turns,
        "decisions": decisions,
        "decisions_structured": sum(1 for d in decisions if d["source"] == "structured"),
        "decisions_mined": sum(1 for d in decisions if d["source"] == "mined"),
        "skills": dedupe(skills),
        "commands": dedupe(commands),
        "skill_body_turns_filtered": skill_body_turns,
    }


def mine_prose_gates(turns):
    """Best-effort decision mining for skills that gate in prose instead of
    AskUserQuestion (the deck-building skills in this plugin family do this
    almost exclusively — see PROSE_GATE_RE). This is a heuristic, not a
    parser: it captures the gate paragraph and the operator's next reply
    verbatim rather than extracting individual sub-questions, so treat the
    `question`/`chosen` text as framing, not a structured transcript. A
    session with neither a mined nor a structured decision may still have
    held real judgment calls that this pass cannot see — `decision_points: 0`
    is a floor, not proof nothing was decided.
    """
    mined = []
    n = len(turns)
    for i, t in enumerate(turns):
        if t["role"] != "assistant":
            continue
        m = PROSE_GATE_RE.search(t["text"])
        if not m:
            continue
        # Trim to the paragraph the marker sits in, not the whole assistant
        # turn (which is often a long slide/plan writeup before the ask).
        start = t["text"].rfind("\n\n", 0, m.start())
        gate_text = t["text"][start:].strip() if start != -1 else t["text"].strip()
        reply, reply_ts = None, None
        for j in range(i + 1, n):
            if turns[j]["role"] == "user":
                reply, reply_ts = turns[j]["text"], turns[j]["ts"]
                break
        mined.append({
            "ts": t["ts"],
            "header": "Prose gate (mined)",
            "question": gate_text[:1200],
            "options": [],
            "chosen": reply[:1200] if reply else "(no reply captured before session end)",
            "source": "mined",
        })
    return mined


# ------------------------------------------------------------------ rendering

def yaml_str(s):
    if s is None:
        return "null"
    s = str(s).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{s}"'


def yaml_list(items):
    if not items:
        return " []"
    return "\n" + "\n".join(f"  - {yaml_str(i)}" for i in items)


def short_ts(ts):
    return (ts or "")[:19].replace("T", " ")


def cap(text, limit):
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + f"\n\n_[… {len(text) - limit} chars elided]_"


def slugify_title(title):
    s = re.sub(r"[^A-Za-z0-9]+", "-", title).strip("-")
    return s[:40] or "session"


def out_filename(parsed, title=None):
    date = (parsed["started"] or datetime.datetime.now().isoformat())[:10]
    if title:
        proj = slugify_title(title)
    else:
        proj = parsed["project_dir"].rstrip("-").split("-")[-1] or "session"
        proj = re.sub(r"[^A-Za-z0-9_]+", "", proj)[:32] or "session"
    return f"{date}--{proj}--{parsed['session_id'][:8]}.md"


def render(parsed, rel_path, annotation, user_cap, assistant_cap, title=None):
    fn = Path(rel_path).name
    # House convention (cf. the Fireflies producer): relative_path is relative
    # to _raw, not to the vault. The ledger key stays vault-relative.
    rel_to_raw = re.sub(r"^_raw[^/]*/", "", rel_path)
    fm = [
        "---",
        f"source_path: claude-session://{parsed['session_id']}",
        f"relative_path: {yaml_str(rel_to_raw)}",
        f"file_name: {yaml_str(fn)}",
        f"extracted_at: {yaml_str(datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'))}",
        "mime_type: text/markdown",
        "capture_source: claude-code",
        "capture_mode: session-capture",
        f"session_id: {yaml_str(parsed['session_id'])}",
    ]
    if title:
        fm.append(f"session_title: {yaml_str(title)}")
    fm += [
        f"project_dir: {yaml_str(parsed['project_dir'])}",
        f"cwd: {yaml_str(parsed['cwd'])}",
        f"session_started: {yaml_str(parsed['started'])}",
        f"session_ended: {yaml_str(parsed['ended'])}",
        f"turn_count: {len(parsed['turns'])}",
        f"decision_points: {len(parsed['decisions'])}",
        f"decision_points_structured: {parsed['decisions_structured']}",
        f"decision_points_mined: {parsed['decisions_mined']}",
        f"skills_invoked:{yaml_list(parsed['skills'])}",
        f"commands_used:{yaml_list(parsed['commands'])}",
        "---",
        "",
    ]

    body = [f"# Session {parsed['session_id'][:8]} — {short_ts(parsed['started'])}", ""]

    body.append("## Operator Notes")
    body.append("")
    body.append(annotation.strip() if annotation and annotation.strip()
                else "_None recorded._")
    body.append("")

    body.append("## Decision Points")
    body.append("")
    if not parsed["decisions"]:
        body.append(
            "_No structured or mined decision points found. This is a floor, "
            "not proof nothing was decided — a skill may gate in a form this "
            "capture does not recognize._"
        )
        body.append("")
    for i, d in enumerate(parsed["decisions"], 1):
        head = d["header"] or f"Decision {i}"
        body.append(f"### {i}. {head} — {short_ts(d['ts'])}")
        body.append("")
        if d.get("source") == "mined":
            body.append(
                "_Mined from a prose gate (`⏸ Waiting on your input`), not a "
                "structured AskUserQuestion exchange — approximate framing._"
            )
            body.append("")
        body.append(f"**Question:** {d['question']}")
        body.append("")
        if d["options"]:
            body.append("**Options offered:**")
            body.append("")
            for o in d["options"]:
                label = o.get("label", "")
                desc = (o.get("description", "") or "").replace("\n", " ").strip()
                body.append(f"- **{label}** — {desc}" if desc else f"- **{label}**")
            body.append("")
        body.append(f"**Chosen:** {d['chosen']}")
        body.append("")

    body.append("## Session Transcript")
    body.append("")
    for t in parsed["turns"]:
        who = "You" if t["role"] == "user" else "Claude"
        limit = user_cap if t["role"] == "user" else assistant_cap
        body.append(f"### {who} — {short_ts(t['ts'])}")
        body.append("")
        body.append(cap(t["text"], limit))
        body.append("")

    return "\n".join(fm) + "\n".join(body).rstrip() + "\n"


# ---------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description="Render a Claude Code session into a kb raw note.")
    ap.add_argument("--vault", help="kb dir, <Knowledge Base>/kb (required unless --list)")
    ap.add_argument("--session", help="session id or unique prefix (default: newest in this cwd)")
    ap.add_argument("--cwd", default=os.getcwd(), help="cwd used to locate the project dir")
    ap.add_argument("--any-cwd", action="store_true", help="search every project dir")
    ap.add_argument("--projects-root", action="append", default=[], dest="projects_root",
                     help="repeatable; an additional root containing slug-named project dirs "
                          "(searched alongside ~/.claude/projects and Claude Desktop auto-discovery)")
    ap.add_argument("--out-root", default=DEFAULT_OUT_ROOT, help=f"kb-relative (default: {DEFAULT_OUT_ROOT})")
    ap.add_argument("--annotate-file", help="markdown file whose content becomes Operator Notes")
    ap.add_argument("--title", help="human title for the note filename (e.g. \"Fed Bank call plan\"); "
                                     "defaults to the Claude Desktop session's own title when found, "
                                     "otherwise the project-dir slug")
    ap.add_argument("--list", action="store_true", help="list candidate sessions, write nothing")
    ap.add_argument("--limit", type=int, default=8, help="how many to list (default 8)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="rewrite even if content is unchanged")
    ap.add_argument("--user-cap", type=int, default=USER_CAP)
    ap.add_argument("--assistant-cap", type=int, default=ASSISTANT_CAP)
    args = ap.parse_args()

    sessions = find_sessions(args.cwd, args.any_cwd, args.session, args.projects_root)
    if not sessions:
        where = "any project dir" if args.any_cwd else f"project dir for {args.cwd}"
        print(f"No session transcripts found in {where}.", file=sys.stderr)
        print("SESSION_CAPTURE_JSON: " + json.dumps({"status": "none"}))
        return 3

    if args.list:
        rows = []
        for p, mt in sessions[: args.limit]:
            parsed = parse_session(p)
            title = desktop_session_title(p)
            rows.append({
                "session_id": parsed["session_id"],
                "title": title,
                "started": parsed["started"],
                "ended": parsed["ended"],
                "turns": len(parsed["turns"]),
                "decision_points": len(parsed["decisions"]),
                "decision_points_structured": parsed["decisions_structured"],
                "decision_points_mined": parsed["decisions_mined"],
                "skills": parsed["skills"],
                "cwd": parsed["cwd"],
                "path": str(p),
            })
            title_suffix = f"  title={title!r}" if title else ""
            print(f"{parsed['session_id'][:8]}  {short_ts(parsed['started'])} → "
                  f"{short_ts(parsed['ended'])}  turns={len(parsed['turns'])}  "
                  f"decisions={len(parsed['decisions'])} "
                  f"(struct={parsed['decisions_structured']},mined={parsed['decisions_mined']})  "
                  f"skills={','.join(parsed['skills']) or '-'}{title_suffix}")
        print("SESSION_CAPTURE_JSON: " + json.dumps({"status": "listed", "sessions": rows}))
        return 0

    if not args.vault:
        print("--vault is required unless --list.", file=sys.stderr)
        return 1
    vault = Path(args.vault).expanduser()
    if not vault.is_dir():
        print(f"Vault not found: {vault}", file=sys.stderr)
        return 1

    src = sessions[0][0]
    parsed = parse_session(src)
    if not parsed["turns"] and not parsed["decisions"]:
        print(f"Session {parsed['session_id'][:8]} has no prose turns to capture.", file=sys.stderr)
        print("SESSION_CAPTURE_JSON: " + json.dumps({"status": "empty", "session_id": parsed["session_id"]}))
        return 3

    annotation = ""
    if args.annotate_file:
        ap_path = Path(args.annotate_file).expanduser()
        if not ap_path.is_file():
            print(f"Annotation file not found: {ap_path}", file=sys.stderr)
            return 1
        annotation = ap_path.read_text(encoding="utf-8")

    title = args.title or desktop_session_title(src)

    rel = f"{args.out_root.rstrip('/')}/{out_filename(parsed, title)}"
    dest = vault / rel
    content = render(parsed, rel, annotation, args.user_cap, args.assistant_cap, title)

    status = "written"
    if dest.exists():
        try:
            existing = dest.read_text(encoding="utf-8")
        except OSError:
            existing = None
        # `extracted_at` is regenerated every run, so compare without it —
        # otherwise every re-capture would rewrite the note, the sha would
        # change, and kb-ingest would re-ingest an identical session
        # forever. Same reasoning as tika_to_md.py's mtime guard.
        if existing is not None and not args.force:
            volatile = re.compile(r"^extracted_at:.*$", re.M)
            if volatile.sub("", existing) == volatile.sub("", content):
                status = "unchanged"
        if status != "unchanged":
            status = "updated"

    if args.dry_run:
        status = "dry-run:" + status
    elif status != "unchanged":
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".tmp")
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, dest)

    summary = {
        "status": status,
        "session_id": parsed["session_id"],
        "title": title,
        "source": str(src),
        "raw_note": rel,
        "abs_path": str(dest),
        "turns": len(parsed["turns"]),
        "decision_points": len(parsed["decisions"]),
        "decision_points_structured": parsed["decisions_structured"],
        "decision_points_mined": parsed["decisions_mined"],
        "skill_body_turns_filtered": parsed["skill_body_turns_filtered"],
        "skills_invoked": parsed["skills"],
        "commands_used": parsed["commands"],
        "started": parsed["started"],
        "ended": parsed["ended"],
        "bytes": len(content.encode("utf-8")),
        "annotated": bool(annotation.strip()),
    }
    print(f"{status}: {rel}  ({len(parsed['turns'])} turns, "
          f"{len(parsed['decisions'])} decision points, {len(content)} chars)")
    print("SESSION_CAPTURE_JSON: " + json.dumps(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
