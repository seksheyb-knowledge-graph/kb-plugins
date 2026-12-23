---
name: kb-capture
description: Captures the current Claude Code session into the knowledge graph's raw tree as one note.
model: haiku
---

# kb-capture — one session into the kb raw tree

This is the SESSION producer, sibling to `kb-extract` (documents). It is
deliberately single-session and on demand: the operator pressing the button IS
the "this session held a real decision" signal. There is no sweep and no
extraction watermark — kb-ingest's change detection handles reruns and resumes.
The script is vendored from wiki-pipeline (`${CLAUDE_PLUGIN_ROOT}/scripts/VENDORED.md`);
its flag is still named `--vault`; here it takes the raw root.

Mechanical only. Never judge what is atom-worthy; that is ingest's job.

**Input**: the kb dir. Default `<KBGRAPH_KB_ROOT>/kb`; ask if it cannot be found,
never guess. Write scope: only the capture folder below and `<kb>/_state`.
The raw tree's location comes from `scripts/kb_paths.py` (env `KB_RAW_ROOT`, else
`<kb>/_raw`, else `raw_root` in the config `KBPIPELINE_CONFIG` names; README, "Raw
root"), never from this skill's text and never a vault.

**Capture target and contract check (before anything is written).** Resolve
where the note goes from configuration — never from this skill's text:

```
python3 ${CLAUDE_PLUGIN_ROOT}/scripts/kb_paths.py capture --kb <kb>
```

It returns `{library, folder, out_root, raw_prefix, family, raw_root, raw_rel, out_dir}`:
`raw_root` is the resolved raw folder, `raw_rel` is `<library>/<folder>` under it,
and `out_dir` is where the note lands. Exit 2 with "raw root not set" means stop
and say so: nothing is written until the operator sets one. The library is the
config's `capture.library`, or else the one library whose manifest declares a
`source_families` key for the folder (`capture.folder`, default `Cowork Sessions`).
An error (no library or several declare it, or the configured library's manifest
lacks the family) means stop: say what it printed, offer to set `capture.library`
in `<kb>/_state/kb-pipeline.json`, and point at
`${CLAUDE_PLUGIN_ROOT}/references/session-source-rules.md` — do not write.
Below, `<raw_root>`, `<raw_rel>` and `<library>` are the values it returned.

## Flow

1. **Find the session.** Run:
   `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/sessions_to_md.py --list --any-cwd`
   The newest row is almost always the live session. Show the operator the
   candidates and confirm which one before writing — a wrong pick is silent
   otherwise. `--session <id-prefix>` selects explicitly. Always pass
   `--any-cwd` unless the operator specifically wants only the current
   directory's sessions — a Claude Desktop transcript's own recorded `cwd` is
   the *outputs* folder deep inside `local-agent-mode-sessions`, not the
   project directory, so an exact-cwd match will not find it.
   `--projects-root <dir>` (repeatable) adds another root containing
   slug-named project dirs, on top of `~/.claude/projects` and Claude
   Desktop's transcripts (both searched automatically).

2. **Show what is there.** From the chosen row report the time range, turn
   count, decision points (and whether they were structured `AskUserQuestion`
   exchanges or mined from prose gates — the list row breaks this down as
   `struct=`/`mined=`), skills invoked, and the row's `title` if one was
   found. If `decision_points` is 0 and the operator expected some, say so
   plainly — the mining pass only recognizes one prose-gate convention (a
   `⏸ Waiting on your input` block), so 0 is a floor on what this capture can
   see, not proof nothing was decided.

3. **Invite the annotation.** Ask, once, in plain language: *what did you decide
   here that the transcript would not show — and why?* This is the only part of
   a session that no amount of mining can recover. Accept a short answer or
   none. If given, write it to `<kb>/_state/tmp/session-notes-<sid8>.md` and
   pass it with `--annotate-file`; delete the temp file afterwards.

4. **Write.** Run:
   `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/sessions_to_md.py --vault "<raw_root>" --out-root "<raw_rel>" [--session <id>] [--any-cwd] [--annotate-file <path>] [--title "<human title>"]`
   `--title` names the note file (e.g.
   `2026-09-06--Fed-Bank-call-plan--5a728cdd.md` instead of a meaningless hash
   suffix); if omitted, a Claude Desktop session's own recorded title is used
   automatically when the script can locate it, otherwise the filename falls
   back to the project-dir slug. Offer the row's `title` from step 1 as the
   default and let the operator override it.

5. **Parse the final `SESSION_CAPTURE_JSON:` line** — keys `status`
   (`written` | `updated` | `unchanged` | `empty` | `none`), `session_id`,
   `title`, `raw_note` (relative to `<raw_root>`), `turns`, `decision_points`,
   `decision_points_structured`, `decision_points_mined`,
   `skill_body_turns_filtered`, `skills_invoked`, `commands_used`, `bytes`,
   `annotated`. Report by those names. `unchanged` means an identical note
   already exists — a successful no-op, not a failure.

6. **Registration step.** If `status` is `written` or `updated`, register the
   note:
   `python3 ${CLAUDE_PLUGIN_ROOT}/scripts/kb_register.py --kb <kb> --manifest <path-list>`
   where the path list holds the absolute path `<raw_root>/<raw_note>`; it is
   registered as `kb/_raw/<raw_note>`.
   Exit codes: `0` registered | `1` violations or errors (relay the `--out` JSON
   details) | `2` stop (missing config or manifest, raw root not set — say
   which, do not retry) | `3` checked nothing (never a pass). Branch on the code.

7. **Hand off**: offer "run kb-ingest on the <library> library?" — and remind the
   operator they can archive the session now.

Script exit codes: `0` wrote or unchanged | `1` error | `3` nothing to capture.

Escape hatches — name them, use them only when asked: `--dry-run`,
`--force` (rewrite an unchanged note), `--user-cap` / `--assistant-cap`
(per-message character caps; user turns are the signal, assistant prose is
capped harder by default), `--limit` (how many candidates `--list` shows).

## Notes that save a support round

- **Run it before archiving, not after.** Transcripts under
  `~/.claude/projects/` and Claude Desktop's
  `~/Library/Application Support/Claude/local-agent-mode-sessions/` are a
  cache; once rotated the session is unrecoverable.
- **Re-running after annotating is normal.** The note is rewritten in place
  (`updated`) at the same path, and ingest's revision handling treats the extra
  material as additive.
- The capture cannot include its own turn — the transcript is still being
  written as the script reads it. Nothing is lost that matters.
- **A whole SKILL.md is not operator signal.** When a skill loads, its full
  body is injected as a `user` turn beginning `Base directory for this
  skill:` — sometimes tens of thousands of characters. The script filters
  these out entirely and reports the count as `skill_body_turns_filtered`; do
  not re-add them via `--annotate-file` or otherwise.
- **Decision mining is a heuristic, not a parser.** Structured decisions
  (`AskUserQuestion`) are exact. Mined decisions (`decision_points_mined`) are
  the paragraph around a `⏸ Waiting on your input` marker plus the operator's
  next reply, verbatim — useful framing, not a clean extraction. The rendered
  note marks each mined entry so a reader does not mistake it for structured.
