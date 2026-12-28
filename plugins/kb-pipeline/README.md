# kb-pipeline

Knowledge-graph ingestion pipeline for Claude Code, the successor of `wiki-pipeline`. The knowledge lives in a Neo4j graph managed by `kb-graph`; this plugin feeds it, edits it, queries it and audits it.

See `docs/design.md` for the design and `docs/cli.md` for every script.

```
sources ──kb-extract / kb-capture──▶ kb/_raw/<library>/*.md
                                          │
                                 kb-ingest ▼   (triage, identity, authoring, gates)
                                 staged batch (ops file)
                                          │
                              kb-graph write layer (stage → validate → promote)
                                          │
                                          ▼
                                       Neo4j
```

## Invariants

1. **Writes go only through kb-graph's write layer**, as stage, then validate, then promote. No agent or script writes to Neo4j any other way.
2. **Libraries are the only scope.** Every raw note, atom and query is scoped by library (and audience for queries).
3. **Raw content is untrusted.** Every agent prompt carries the injection guard.
4. **No embeddings and no external indexing.** Nothing is sent to an outside indexing service.

## Skills

| Skill | Does |
|---|---|
| kb-doctor | One-table health probe |
| kb-extract | Tika and local transcription into the raw tree |
| kb-capture | Captures the current session as one raw note |
| kb-inbox | Adds links, files or notes pasted in chat to the one Notion Knowledge Inbox, labelled Work or Personal, where they wait to be read and ingested |
| kb-ingest | Incremental ingest of raw notes into the graph |
| kb-query | Read-only provenance-cited Q&A |
| kb-edit | Create, update, retire, delete atoms, edges, stages, entities |
| kb-remediate | Splits, retypes, merge confirmations |
| kb-resolve | Works open contradiction flags |
| relation-arbiter | Standing session that rules on new relation types and new entry types that ingest proposed; asks you about the ones it cannot decide |

The one-time migration of this laptop's Obsidian vaults into the graph is not a plugin skill: it is planned and run from kb-graph (docs/migration.md in `knowledge-connectors/atlas`). A Knowledge Base built from scratch never needs it.

## Wrapper commands

Skill names carry no model or effort; each skill has a wrapper command that sets them.

| You type | Runs the skill | Model / effort |
|---|---|---|
| `/kb-doctor-haiku-low` | kb-doctor | Haiku / low |
| `/kb-extract-haiku-low` | kb-extract | Haiku / low |
| `/kb-capture-haiku-low` | kb-capture | Haiku / low |
| `/kb-inbox-haiku-low` | kb-inbox | Haiku / low |
| `/kb-query-sonnet-low` | kb-query | Sonnet / low |
| `/kb-edit-sonnet-medium` | kb-edit | Sonnet / medium |
| `/kb-ingest-opus-medium` | kb-ingest | Opus / medium |
| `/kb-remediate-opus-medium` | kb-remediate | Opus / medium |
| `/kb-resolve-opus-medium` | kb-resolve | Opus / medium |
| `/relation-arbiter-opus-medium` | relation-arbiter | Opus / medium |

## Agents

Agents are dispatched by skills (or by other plugins), never typed. Call them plugin-qualified (`kb-pipeline:<agent>`): five names are shared with wiki-pipeline. No agent has a graph write tool.

| Agent | Model / effort | Dispatched by | Does |
|---|---|---|---|
| `raw-triage-haiku` | Haiku / low | kb-ingest | Classifies one raw note: library, atom-worthiness, kind, entities, complexity |
| `entity-identity-haiku` | Haiku / low | kb-ingest | Resolves a batch of names to Entities under the library's identity test |
| `revision-analyst-sonnet` | Sonnet / medium | kb-ingest | Classifies one changed raw note against the atoms its previous Document fed |
| `atom-author-sonnet` | Sonnet / medium | kb-ingest, kb-remediate | Writes the ops files for one author group of 1–3 items |
| `atom-author-dense-opus` | Opus / medium | kb-ingest | Writes the ops file for one dense item |
| `atom-gatekeeper-sonnet` | Sonnet / medium | kb-ingest | Audits the atoms of one item's ops file, a verdict per atom |
| `kb-scout-haiku` | Haiku / low | other plugins (strategy-and-sales) | Finds candidate atoms for one brief within the given libraries; never reads atom bodies; writes `{candidates, searched, gaps}` JSON |
| `kb-reader-sonnet` | Sonnet / medium | other plugins (strategy-and-sales) | Reads the scout's candidates by section and writes a findings.md where every claim cites atom uid → Document raw path |
| `relation-arbiter-opus` | Opus / high | relation-arbiter (one request at a time) | Rules on one proposed relation or entry type: map to an existing type, create a type, hold or unsure; returns one JSON ruling |

The scout and reader's inputs and outputs are fixed in `references/retrieval-protocol.md` §9.

## Requirements

- `kb-graph` installed, with its `.venv`.
- Java and Apache Tika, for extraction.
- Optional: `ffmpeg`, `whisper-cpp`, `tesseract` for media transcription and OCR.
- Python 3 standard library for the scripts, plus PyYAML to read kb-graph's `config/*.yaml` (kb-graph's `.venv` has it; without it on the system interpreter, scripts stop with exit 2 unless the plugin config lists `libraries` and `audiences`).

## Install

Nothing about a particular graph is built into the plugin. Libraries and audiences come from the kb-graph checkout's `config/libraries.yaml` and `config/audiences.yaml`; status and stage rules from its library manifests; the rest from the environment and the plugin config. See `docs/design.md` §3, "What is configurable".

1. **Name the MCP server; nothing to bind.** `mcp_server` in `<kb>/_state/kb-pipeline.json` is **required**: it is the name Claude registers the graph under (for example `"atlas"`), or an ordered list of names (3.2.0) when one knowledge base is reached under different names in different places, for example `["atlas", "<the claude.ai connector's name>"]`: a local server on the laptop first, the connector in a cloud session second. There is no default, and every skill that reads the graph stops at its first step when the value is missing, is an empty list or has a malformed entry, or when no configured `mcp__<name>__graph_stats` answers (`references/mcp-preflight.md`; `python3 scripts/kb_paths.py mcp-server` prints the names one per line or exits 2). The preflight probes the names in order and the first that answers is the one name for the run; a name that is not configured is never tried, so a personal knowledge base never falls back to a work server unless someone lists it. The skills put `mcp_server: <name>` (that one resolved name) in every agent brief and pass it to `kb_wf_script.py` as `--mcp-server <name>`, and the seven agents that read the graph find their tools at run time from it: each loads exactly the tools its **Graph tools** line lists (`mcp__<name>__search`, …) with one ToolSearch call. No agent file names a server, so a fresh install, a plugin update and a copy synced from claude.ai all work as they are, with no per-machine step (3.1.0; 3.0.0's `bind_mcp.py` and `kb-doctor --bind` are gone).

   *Why no `tools:` line.* An explicit `tools:` list in an agent's frontmatter hides every MCP tool not named in it, from ToolSearch too (tested 13 Dec 2026), and the sub-agents docs (code.claude.com/docs/en/sub-agents) offer no server-agnostic wildcard and no variable in frontmatter. So the graph agents inherit the session's tools and `disallowedTools` removes the built-ins each one does not use (`Agent`, `Edit`, `WebFetch`, `WebSearch` and the rest). The trade-off: which MCP tools an agent calls (the scout never reads an atom body; no agent calls another server's tools) is held by its instructions and security guard, not enforced by Claude Code. `/kb-doctor-haiku-low`'s `mcp agents` row warns when an agent's frontmatter is stale (a `tools:` line or an `mcp__` entry, as a 3.0.0 bound copy has).
2. **Writes are direct, MCP is read-only (3.0.0).** The graph is read through the MCP server named by `mcp_server` (read tools only) and written only through `scripts/kbapi.py`, which uses `kbgraph.write.Session` in process (`stage_batch` → `validate_batch` → `promote_batch`; `kb_hard_delete.py` for hard delete). No skill, agent or script calls an MCP write tool or posts to an MCP URL, and there is no `--mcp` write mode. For an instance repo, set `instance_dir` in `kb-pipeline.json` (or env `KB_INSTANCE_DIR`): kbapi passes it to the kbgraph process, so the atlas package resolves config, contract and env file itself. `kbgraph_root` and `python` may contain `${ATLAS_DIR}`, rendered from env `ATLAS_DIR` (default `~/IdeaProjects/kb/atlas`).
3. **Point the plugin at the Knowledge Base.** `export KBGRAPH_KB_ROOT=<Knowledge Base folder>` (there is no default), or name it as `kb_root` in a config file passed with `KBPIPELINE_CONFIG`.
4. **Set the raw root** (see "Raw root" below), or leave it at `<kb>/_raw`.
5. **Run `/kb-doctor-haiku-low`.** On first run it proposes `<kb>/_state/kb-pipeline.json` and writes it only when you approve.

### Raw root

The raw root is the folder holding the raw notes, one sub-folder per library (`<raw root>/<library>/…`). kb-extract and kb-capture write there (`scripts/sessions_sweep.py`, the nightly sweep of all sessions, does not: it writes to a staging folder for approval), kb-ingest scans it, and other plugins' producers (daily-ops's mail, chat and meeting syncs) write there too. Every component finds it with `scripts/kb_paths.py`, first that is set:

1. env `KB_RAW_ROOT`, an absolute path;
2. the Knowledge Base root's `kb/_raw`: `<KBGRAPH_KB_ROOT>/kb/_raw` (or `<kb>/_raw` for a script given `--kb`), today's layout;
3. `raw_root` in the config file `KBPIPELINE_CONFIG` names, an absolute path (then `kb/_raw` under that file's `kb_root`).

daily-ops resolves it the same way, in the same order. With none of them, every component stops with "raw root not set"; a root inside a vault (a `wiki-*` folder, or below a folder holding `.obsidian`) is refused; none ever falls back to a vault path. When two set sources disagree, the first wins and kb-doctor (`raw root` row) and `kb_paths.py roots` (`notes`) say so. Raw paths in the graph stay `kb/_raw/<library>/…` whatever the raw root is. If the raw root is not `<kb>/_raw`, its last folder must still be named `_raw` (kb-extract puts empty notes in `_raw_empty` beside it). The state root (other plugins' sync pointers and denylists) is `<raw root>/../_state`; kb-pipeline's own config and work dirs stay in `<kb>/_state`.

**At cutover** the operator adds the variable to `~/.claude/settings.json`, so every Claude Code session and every plugin sees the same root:

```json
{
  "env": {
    "KB_RAW_ROOT": "/absolute/path/to/Knowledge Base/kb/_raw"
  }
}
```

Check it with `python3 scripts/kb_paths.py roots` (prints `raw_root` and which setting chose it) or `/kb-doctor-haiku-low` (`raw root` row).

Plugin config keys (`<kb>/_state/kb-pipeline.json`, or the file `KBPIPELINE_CONFIG` names):

| Key | Required | Meaning |
|---|---|---|
| `kbgraph_root` | yes | The kb-graph checkout (env `KBGRAPH_ROOT` overrides) |
| `python` | yes | kb-graph's interpreter, `<kbgraph_root>/.venv/bin/python` |
| `profile`, `test_profile` | no | kb-graph instances, default `main` and `test` |
| `mcp_server` | **yes** | The MCP server name the graph is registered under (for example `atlas`), or an ordered list of names (3.2.0; for example a local server, then a claude.ai connector): the MCP preflight uses the first that answers. No default; an empty list fails like a missing value. Every agent brief carries the one resolved name; the agents load their graph tools from it at run time |
| `backend` | no | `kbgraph` or `fake` (env `KBAPI_BACKEND` overrides) |
| `libraries` | no | `{"<library>": {"family_prefix": "_raw/…/"}}`: how `kb/_raw/<library>/<rest>` maps into the manifest's source families (default `_raw/`; kb-doctor derives it from `libraries.yaml`). Also the library list for a graph with no `libraries.yaml` |
| `audiences` | no | `{"<audience>": {"libraries": [...], "can_write": bool}}`, only for a graph with no `audiences.yaml` |
| `kb_root` | no | Only in a file named by `KBPIPELINE_CONFIG` (the regular config lives inside the KB root) |
| `raw_root` | no | Absolute path of the raw root, read only from the file `KBPIPELINE_CONFIG` names and only when neither `KB_RAW_ROOT` nor `KBGRAPH_KB_ROOT` is set (see "Raw root"); in `<kb>/_state/kb-pipeline.json` it is only compared, and a difference reported |
