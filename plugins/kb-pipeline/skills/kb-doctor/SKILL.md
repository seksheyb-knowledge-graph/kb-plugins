---
name: kb-doctor
description: "One-table health probe of the knowledge graph — config, Neo4j, raw root and counts; --full adds stale tasks, orphans, recheck, worklists, flags."
model: haiku
---

# kb-doctor — fast probe

**Input**: the kb directory (`<Knowledge Base>/kb`). There is no default Knowledge Base root: it is env `KBGRAPH_KB_ROOT`, else `kb_root` in the file env `KBPIPELINE_CONFIG` names. Resolve it with `python3 -c "import sys; sys.path.insert(0,'${CLAUDE_PLUGIN_ROOT}/scripts'); import kblib; print(kblib.kb_dir())"`. If that exits with "Knowledge Base root not set", **detect, then ask**: list existing candidates (for example `ls -d ~/Library/CloudStorage/CloudDrive*/"Knowledge Base"` on a Mac with a synced folder), show them, and ask the operator which one (or for the path). Never assume one. Tell the operator to export `KBGRAPH_KB_ROOT=<path>` for later sessions, and pass `--kb "<path>/kb"` below.

Read-only, except for creating the config once and seeding the operator's person atom once, each on approval.

1. **First run: config.** If `<kb>/_state/kb-pipeline.json` does not exist, detect the kb-graph checkout (env `KBGRAPH_ROOT`, else ask for the path; check that `<root>/.venv/bin/python` exists) and get the proposal:
   ```
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/kb_doctor.py" --kb "<kb>" --propose-config --kbgraph-root "<root>" --mcp-server "<name>" ["<name>" …] \
     --operator-name "<full name>" [--operator-alias "<first name>" --operator-alias "<email>" …] [--operator-library "<library>"]
   ```
   Ask the operator for the MCP server name (the name Claude registers the graph under; required, no default: `--propose-config` stops without `--mcp-server`). When the knowledge base is reached under different names in different places (a local server on the laptop, a claude.ai connector in a cloud session), pass every name, in the order to try them: the config then holds a list, and the preflight uses the first that answers. Ask too for their full name, the other ways sources write it (first name, "Last, First", work email) and the library their tasks live in (needed when the graph has more than one). The last stdout line is JSON; `config` is the proposal:
   ```json
   {"kbgraph_root": "<root>",
    "python": "<root>/.venv/bin/python",
    "profile": "main",
    "test_profile": "test",
    "mcp_server": "<name the operator gave, or the list of names>",
    "libraries": {"<library>": {"family_prefix": "<derived>"}, …},
    "operator": {"name": "<full name>", "aliases": […], "library": "<library>"}}
   ```
   Each library's `family_prefix` is derived from kb-graph's `config/libraries.yaml` (`vaults.*.raw_folders`: the common folder above that library's raw folders; `_raw/` when there is none). It maps `kb/_raw/<library>/<rest>` to the manifest's `source_families` keys. Show the whole proposal, the prefixes called out, and say `mcp_server` is the name (or ordered list of names) the skills probe at run time: nothing is bound and nothing needs a restart (README, Install). Write it ONLY when the operator approves (edits included), by re-running with `--write-config` (never overwrites) or writing the edited JSON to that path. On a decline, carry on; the table will show the missing config.
   **Then seed the operator's person atom** (learning #35a: the library rules make the operator the owner of most tasks, and the write layer refuses an `owner` that matches no person atom). Once Neo4j is up, run `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/kb_seed_operator.py" --kb "<kb>"`: it writes nothing and prints the plan (the raw note `kb/_raw/<library>/Operator/<slug>.md` and one `create_atom` person op). Exit 3 means the atom already exists. Show the plan; ONLY on approval re-run with `--write`, which writes and registers the raw note and runs the op through `kb_batch.py` as an `edit` batch (a failed step discards the batch and names the step). The `operator` row of the probe warns until the atom exists.
1b. **Preflight: MCP server.** Follow `${CLAUDE_PLUGIN_ROOT}/references/mcp-preflight.md` now that the config exists: read the configured names (`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/kb_paths.py" mcp-server`, one per line; one name or an ordered list, required, no default), then probe them in order: load `mcp__<candidate>__graph_stats` and call it once; the first that answers is the server name. Any failure STOPS kb-doctor: say what the reference says. The probe below also reports the agents as the `mcp agents` row.
2. **Probe.** Run:
   ```
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/kb_doctor.py" --kb "<kb>" --out "<kb>/_state/doctor.json"
   ```
   The last stdout line is JSON with `rows`. The script only reads the MCP config files and never prints tokens. It exits 0 either way; branch on the rows.
3. **Output ONE table**: check | status | number | action-if-bad, one line per row from the JSON. Rows include `libraries` and `audiences` (read from kb-graph's `config/*.yaml`), `family prefix <library>` (warns when the config's prefix differs from the one libraries.yaml suggests), `mcp agents` (warns when an agent's frontmatter is stale: a graph agent with a `tools:` line, or any `mcp__` entry, as a 3.0.0 bound copy has; the fix is to update kb-pipeline and restart), `mcp server` (fails when `mcp_server` is not set in the config, is an empty list or has a malformed entry: there is no default; ok when any configured name is registered in this machine's Claude config, warns when none is, which is expected for a name that is only a claude.ai connector), `raw root` (where the raw tree is and which setting chose it: env `KB_RAW_ROOT`, `<kb>/_raw`, or `raw_root` in the config `KBPIPELINE_CONFIG` names; warns when two settings disagree or the folder is missing; a bad setting or a vault path fails and stops `--preflight`) and `cutover` (information only, never a warning: a Knowledge Base built from scratch has none). Actions name the relevant kb-pipeline skill or kb-graph CLI command, for example `kbgraph instance start main` (Neo4j down), `kbgraph backup` (stale backup), kb-ingest (unfinished work dir or empty graph), kb-extract or kb-capture (no raw notes).
4. **Whole-graph health (`--full`).** Run it when the operator asks for an audit, a health report or "what needs attention", not on a plain probe:
   ```
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/kb_doctor.py" --kb "<kb>" --full --out "<kb>/_state/doctor.json"
   ```
   It is the ten-second probe plus the checks the write layer does not enforce, all read-only (no batch is staged; nothing in the graph or the KB changes but the `--out` file): `stale tasks` (a dry run of the needs-review sweep from the manifest's rule; nothing is moved), `orphans`, `recheck` (the loaded contract against the stored graph; one row, counts by code in `action`), `worklist` (open items by kind), `open flags`, `disputed no flag` (disputed atoms no open Flag covers), `expiring references` (reference atoms past `expires_on` or expiring within 30 days; warns on any expired) and `soft checks` (client-stage checks, only for libraries whose manifest declares `soft_checks`; `n/a` otherwise). The per-item detail (uids, would-move tasks, recheck items by code) is in `--out` under `detail`; read it only to name what the operator should hand on. Contract conformance, the ledger, gates, dangling edges and duplicates are not re-checked here: the write layer refuses them at ingest and `recheck` covers the stored graph.
5. **Narrative from the numbers.** After the table, with `--full`, at most one short line per warn row, using only numbers in the JSON, each ending with where it goes: `recheck` and `worklist` to kb-remediate, `open flags` and `disputed no flag` to kb-resolve, `stale tasks` to an explicit operator step (the sweep is never applied from here), `orphans`, `expiring references` and `soft checks` to kb-edit. Name no count the JSON does not hold.
6. A one-line verdict: ready, ready with warnings, or blocked (any `fail`). No other prose without `--full`.
