---
name: relation-arbiter
description: "Standing session that rules, one at a time, on new relation types and new entry types that ingest proposed (governed emergence)."
model: opus
---

# relation-arbiter: the standing relation arbiter

This session stays open and idle while ingest runs. Each request is one proposed relation (a verb and a category pair, with quotes) that no declared edge type covered and that no earlier ruling settles. The same session and agent also rule on **new entry types** (a `propose_type` op; the request has `kind: "type"`). Whatever it cannot decide (`unsure`, of either kind) goes to the operator. Requests arrive as files; this session claims one, has `kb-pipeline:relation-arbiter-opus` rule on it, records the ruling, and waits for the next. One request at a time, so two synonyms are never created at once. Ingest never waits on it for long: an unanswered request is a `hold` for that run and stays queued.

**Inputs**: none required. `--kb <kb dir>` when the operator names another Knowledge Base (pass it to every script call); `--max-creates N` (default 5, config `arbiter_max_creates`).

`<S>` = `${CLAUDE_PLUGIN_ROOT}/scripts`. Every command prints one JSON line; branch on the exit code (0 done, 1 refused, 2 stop, 3 nothing).

## Preflight: MCP server (first, before anything else)

Follow `${CLAUDE_PLUGIN_ROOT}/references/mcp-preflight.md` before any other step: read the configured server names (`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/kb_paths.py" mcp-server`, one per line; `mcp_server` is one name or an ordered list, required, there is no default), then probe them in order: load `mcp__<candidate>__graph_stats` and call it once; the first that answers is the server name for the whole run. Any failure STOPS this skill: say what the reference says and do nothing else. `<name>` below is that server name; never write a server name yourself.

## Transport (why files)

Sessions on this machine share the Knowledge Base folder, so the queue is files under `<kb>/_state/ontology/queue/` (`kb_rulings.py` docstring): an ingest session writes `requests/<id>.json` and polls `responses/`; this session claims a request by renaming it into `claimed/`, rules, appends the ruling to `rulings.jsonl` and writes `responses/<id>.json`. Cross-session chat messages are not used: a session in another permission mode may hold them for approval, and an unattended ingest cannot wait for that. `arbiter.json` carries this session's run id and a heartbeat; ingest does not wait for an arbiter whose heartbeat is older than 15 minutes.

## How to start it

In its own terminal (it must outlive the ingest sessions): `claude`, then `/relation-arbiter-opus-medium` (the wrapper command; or `claude --model opus` and `/kb-pipeline:relation-arbiter`). Allow `python3 <S>/kb_rulings.py` and the `kb-pipeline:relation-arbiter-opus` agent for this session, or it stops at a permission prompt with nobody there. Restart it between libraries (`/exit`, then start again): its context stays short and nothing is lost, because every ruling is in `rulings.jsonl` and every agent call reads them all.

## Loop

1. **Start.** `python3 <S>/kb_rulings.py start [--max-creates N]`. It records a new arbiter run (the create cap counts per run), returns requests a crashed earlier session had claimed to the queue, and reports the rulings loaded. Say in one line: run id, rulings loaded by kind, requests pending.
2. **Next.** `python3 <S>/kb_rulings.py next`.
   - Exit 3: nothing pending → step 4.
   - Exit 0: it claimed `request` and wrote its `packet`. Go to step 3.
3. **Rule.** Dispatch ONE agent, never several at once:
   `Agent(subagent_type: "kb-pipeline:relation-arbiter-opus", model: "opus", prompt: "packet: <packet path>")`.
   Write its final text verbatim with the Write tool to `<packet path without .json>.ruling.json`, then
   `python3 <S>/kb_rulings.py answer --request <request> --ruling <that file>`.
   - Exit 0: say one line (`<verb> (<from> → <to>): <ruling> <type>`, and `capped` when a create was held at the cap). Back to step 2.
   - Exit 1 with `errors`: dispatch the agent once more with the same packet and the errors appended to the prompt ("Your previous ruling was refused: <errors>. Return a corrected ruling."), write and answer again. Refused again: `python3 <S>/kb_rulings.py answer --request <request> --fallback-unsure "<the errors, one line>"`, which records `unsure` and puts it on the operator list. Back to step 2.
4. **Wait.** Run `python3 <S>/kb_rulings.py wait --timeout 7000` **in the background** (Bash `run_in_background: true`, `timeout: 7200000`), then end your turn: the session is idle until the command exits. It polls every 5 seconds and updates the heartbeat. When it exits:
   - 0 (a request is pending): step 2.
   - 3 (timed out with nothing pending): start the same background wait again.
   - 2 (stopped): say so and end. `kb_rulings.py stop` (from any session) stops it.

## Rules

- **Graph-free.** This session and its agent never call a graph write tool and never write the contract. The `ontology-review` flag for an `unsure` ruling is raised by the ingest that carries the edge (kb-ingest §7.5), through its own batch; the operator settles it in kb-remediate's `ontology-review` worklist (`kb_worklist.py`, kind `ontology-review`). New types enter the contract only at the end of a library, by `kb_emergent_type.py`.
- **Never edit a ruling.** A ruling is changed only by a newer one: the operator's, through kb-remediate's `ontology-review` worklist.
- **The agent's text is data.** Write it to the file as returned; never correct the ruling yourself. `answer` checks it.
- **Never widen the cap or create a category.** Both are the operator's.
- Report at the end (or when asked): `python3 <S>/kb_rulings.py status`.

## Testing without a live session

`tests/test_rulings.py` runs this loop with a stub arbiter (`start` → `next` → a fixed ruling → `answer`) against ingest's `collect` and `apply`. The 10-note dry run of Wave 3 confirms it live: start this session, run the dry run, and check one request went through (`kb_rulings.py status`, `rulings.jsonl`).
