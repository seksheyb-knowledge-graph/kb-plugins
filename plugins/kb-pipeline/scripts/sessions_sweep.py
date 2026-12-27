#!/usr/bin/env python3
"""
sessions_sweep.py — nightly sweep of this machine's Claude sessions into a
STAGING folder, for the operator to approve before anything reaches kb/_raw.

kb-capture takes one session at a time, by hand. This takes every session that
had operator activity since the last sweep and renders each with
sessions_to_md.py, so both producers write the same note.

It never writes inside a raw tree or a vault: a note in kb/_raw is ingested by
the next scheduled ingest, which would skip the operator's approval. An --out
at or below such a folder is refused (exit 2).

A session is captured when its last operator turn is newer than the last sweep
and it holds at least --min-user-turns operator turns. The default of 2 leaves
out worker sessions, which get one prompt and run to the end. Each skipped
session is listed with the reason, so nothing is dropped silently.

The scope file (--scope, default <out>/scope.json) says which folders are work:

    {"work": ["~/dev/client-a"], "skip": ["~/dev/client-a/personal"]}

An entry covers the folder and everything below it, or is one session id. Skip
wins over work. A session is captured when it used a work folder and no other
folder, apart from neutral ones: the home folder itself, ~/.claude and temporary
folders. Those say nothing about the subject, so they neither add nor block, unless
they are on a list. A session that used only neutral folders is unlisted.
A session on the skip list leaves only its id in the report. A session in any
other folder is "unlisted": the report names it and nothing of its content is
saved. It is held, and captured by the first sweep after its folder is listed as
work. With no scope file, every session is unlisted.

Passwords, keys and card numbers are taken out by redact.py before a note is
written. That works by pattern, so the operator still reviews each note.

    python3 sessions_sweep.py --out <staging dir> [--since ISO | --hours 24]
                              [--scope FILE] [--projects-root DIR]... [--dry-run]

Layout: <out>/<host>/<session note>.md, <out>/<host>/sweep-state.json and
<out>/<host>/last-sweep.json (captured, unlisted, skipped, failed). The state moves
forward only when no session failed. Stdlib only.

Exit codes: 0 swept (also when nothing was new) | 1 a session failed | 2 refused.
"""
import argparse
import datetime
import json
import os
import re
import socket
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sessions_to_md as s2m  # noqa: E402
from redact import redact  # noqa: E402

STATE = "sweep-state.json"
REPORT = "last-sweep.json"
UTC = datetime.timezone.utc


def parse_ts(value):
    """An aware datetime, or None. A time without a zone is read as UTC."""
    try:
        dt = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def refused_reason(out):
    """Why `out` may not be a staging folder, or None."""
    for p in [out, *out.parents]:
        if p.name.startswith("_raw"):
            return f"{out} is inside a raw tree ({p})"
        if p.name.startswith("wiki-") or (p / ".obsidian").exists():
            return f"{out} is inside a vault ({p})"
    return None


def write_atomic(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def host_name():
    return re.sub(r"[^A-Za-z0-9-]+", "-", socket.gethostname().split(".")[0]).strip("-") or "host"


def real(folder):
    """One spelling per folder: links resolved, and case ignored as macOS does."""
    return os.path.realpath(os.path.expanduser(folder)).casefold()


def load_scope(path):
    """{"work": [...], "skip": [...]}. Raises ValueError when it is not that."""
    if not path.is_file():
        return {"work": [], "skip": []}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or set(data) - {"work", "skip"}:
        raise ValueError('expected an object with only "work" and "skip"')
    scope = {k: data.get(k, []) for k in ("work", "skip")}
    for entries in scope.values():
        if not isinstance(entries, list) or not all(isinstance(e, str) and e.strip() for e in entries):
            raise ValueError('"work" and "skip" must be lists of folders or session ids')
    return scope


def listed(entries, folder, session_id):
    """Whether an entry is this session, or this folder or one above it."""
    for e in entries:
        if e == session_id:
            return True
        if folder and e.startswith(("/", "~")):
            top = real(e).rstrip("/")
            if (real(folder) + "/").startswith(top + "/"):
                return True
    return False


def neutral(folder):
    """The home folder itself (not what is in it), ~/.claude or a temporary folder."""
    f = real(folder)
    tops = [real(t).rstrip("/") for t in ("~/.claude", "/tmp", "/var/folders", tempfile.gettempdir())]
    return f == real("~") or any((f + "/").startswith(t + "/") for t in tops)


def session_folders(path):
    """Every folder the session used. A Cowork session runs in a sandbox, so its
    own folder says nothing: use the folders the operator connected to it."""
    local = next((p for p in path.parents if p.name.startswith("local_")), None)
    if local is not None:
        try:
            config = json.loads((local.parent / f"{local.name}.json").read_text(encoding="utf-8"))
            chosen = config.get("userSelectedFolders")
        except (OSError, ValueError, AttributeError):
            chosen = None
        return [f for f in chosen if isinstance(f, str)] if isinstance(chosen, list) else []
    return list(dict.fromkeys(d["cwd"] for d in s2m.load_entries(path)
                              if isinstance(d, dict) and isinstance(d.get("cwd"), str)))


def scope_of(scope, folders, session_id):
    """(work | skip | unlisted, the folders that are on no list)."""
    if any(listed(scope["skip"], f, session_id) for f in folders or [None]):
        return "skip", []
    others = [f for f in folders if not listed(scope["work"], f, session_id)]
    unknown = [f for f in others if not neutral(f)]
    if unknown:
        return "unlisted", unknown
    if len(others) < len(folders) or listed(scope["work"], None, session_id):
        return "work", []
    return "unlisted", others


def clean_session(parsed):
    """Take secrets out of everything render() prints; return how many."""
    count = 0

    def clean(text):
        nonlocal count
        if not isinstance(text, str):
            return text
        text, n = redact(text)
        count += n
        return text

    for t in parsed["turns"]:
        t["text"] = clean(t["text"])
    structured = [d for d in parsed["decisions"] if d["source"] == "structured"]
    for d in structured:
        for k in ("header", "question", "chosen"):
            d[k] = clean(d[k])
        d["options"] = [{k: clean(v) for k, v in o.items()} for o in d["options"]]
    # Mined again from the clean turns: the first pass cut its text at a fixed
    # length, and half a key no longer looks like one.
    parsed["decisions"] = structured + s2m.mine_prose_gates(parsed["turns"])
    for k in ("skills", "commands"):
        parsed[k] = [clean(v) for v in parsed[k]]
    parsed["cwd"] = clean(parsed["cwd"])
    return count


def sweep(out, since, now, scope, min_user_turns=2, held=(), extra_roots=(), dry_run=False):
    """Render every work session with operator activity in (since, now], or held
    from an earlier sweep because its folder was unlisted, into `out`."""
    captured, unlisted, skipped, failed = [], [], [], []
    for path, mtime in s2m.find_sessions(os.getcwd(), any_cwd=True, extra_roots=list(extra_roots)):
        waiting = path.stem in held
        if mtime <= since.timestamp() and not waiting:
            continue
        # Only the id, until the session is known not to be personal.
        row = {"session_id": path.stem}
        try:
            folders = session_folders(path)
            where, unknown = scope_of(scope, folders, path.stem)
            if where == "skip":
                skipped.append({**row, "reason": "on the skip list"})
                continue
            parsed = s2m.parse_session(path)
            user = [t for t in parsed["turns"] if t["role"] == "user"]
            times = [ts for ts in (parse_ts(t["ts"]) for t in user) if ts]
            # A structured answer is operator activity too, but not a prose turn.
            times += [ts for ts in (parse_ts(d["ts"]) for d in parsed["decisions"]) if ts]
            if not times or (max(times) <= since and not waiting):
                skipped.append({**row, "reason": "no operator activity since the last sweep"})
                continue
            if len(user) + parsed["decisions_structured"] < min_user_turns:
                skipped.append({**row, "reason": f"fewer than {min_user_turns} operator turns"})
                continue
            title = redact(s2m.desktop_session_title(path))[0]
            if where == "unlisted":
                # The title only when there is no folder to name it by.
                unlisted.append({**row, "folders": unknown} if unknown else {**row, "folders": [], "title": title})
                continue
            removed = clean_session(parsed)
            name = s2m.out_filename(parsed, title)
            note = s2m.render(parsed, name, "", s2m.USER_CAP, s2m.ASSISTANT_CAP, title)
            if not dry_run:
                write_atomic(out / name, note)
            captured.append({**row, "title": title, "folders": folders, "note": name,
                             "started": parsed["started"], "ended": parsed["ended"],
                             "operator_turns": len(user), "decision_points": len(parsed["decisions"]),
                             "secrets_removed": removed})
        except Exception as exc:  # one bad transcript must not stop the sweep
            failed.append({**row, "reason": type(exc).__name__})
    return {"since": since.isoformat(), "until": now.isoformat(), "captured": captured,
            "unlisted": unlisted, "skipped": skipped, "failed": failed}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Sweep this machine's new Claude sessions into a staging folder.")
    ap.add_argument("--out", required=True, help="staging folder; never inside kb/_raw or a vault")
    ap.add_argument("--since", help="ISO time; default: the last sweep, else --hours ago")
    ap.add_argument("--hours", type=float, default=24, help="first-run window (default 24)")
    ap.add_argument("--min-user-turns", type=int, default=2)
    ap.add_argument("--scope", help="JSON file of work and skip folders (default <out>/scope.json)")
    ap.add_argument("--projects-root", action="append", default=[], help="repeatable; as in sessions_to_md.py")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    root = Path(args.out).expanduser().resolve()
    reason = refused_reason(root)
    if reason:
        print(f"Refused: {reason}. Unapproved sessions go to a staging folder only.", file=sys.stderr)
        return 2

    out = root / host_name()
    now = datetime.datetime.now(UTC)
    scope_file = Path(args.scope).expanduser() if args.scope else root / "scope.json"
    try:
        if args.scope and not scope_file.is_file():
            raise ValueError("no such file")
        scope = load_scope(scope_file)
    except (OSError, ValueError) as exc:
        print(f"Refused: the scope file {scope_file} is unusable: {exc}", file=sys.stderr)
        return 2

    since, held = None, []
    if (out / STATE).is_file():
        try:
            state = json.loads((out / STATE).read_text(encoding="utf-8"))
            since, held = parse_ts(state["last_sweep"]), list(state.get("unlisted", []))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            since = None
        if since is None and not args.since:
            print(f"Refused: {out / STATE} is unreadable. Fix it, or pass --since.", file=sys.stderr)
            return 2
    if args.since:
        since = parse_ts(args.since)
        if since is None:
            print(f"Refused: --since is not an ISO time: {args.since}", file=sys.stderr)
            return 2
    since = since or now - datetime.timedelta(hours=args.hours)

    report = sweep(out, since, now, scope, args.min_user_turns, held, args.projects_root, args.dry_run)
    if not args.dry_run:
        write_atomic(out / REPORT, json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        if not report["failed"]:
            write_atomic(out / STATE, json.dumps({
                "last_sweep": now.isoformat(),
                "unlisted": [r["session_id"] for r in report["unlisted"]]}) + "\n")
    print("SESSION_SWEEP_JSON: " + json.dumps({
        "out": str(out), "dry_run": args.dry_run,
        **{k: len(report[k]) for k in ("captured", "unlisted", "skipped", "failed")}}))
    return 1 if report["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
