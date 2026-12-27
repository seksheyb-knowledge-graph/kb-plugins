# kb-pipeline design (P0, Checkpoint 1)

kb-pipeline does for the kb-graph what wiki-pipeline does for the Obsidian vaults. It extracts and captures sources into raw notes, ingests raw notes into atoms, runs full create/read/update/delete, answers queries with citations, and keeps the graph healthy. Every write goes through kb-graph's write layer as **stage → validate → promote**. The plugin never sends Cypher.

This document fixes the interfaces the build waves code against. It was written on 2 Dec 2026, when Session 1 had finished its Checkpoint 1 and its wave 1 (contract manifests). `kbgraph.write`, the MCP server and `docs/api.md` did not exist yet. Every call into kb-graph is therefore marked with the assumption it rests on (§9). **W3 (3 Dec 2026) bound the adapter to kb-graph API v1** (`kb-graph/docs/api.md`, tag `api-v1`, plus the v1.1 contract parts) and marked every assumption confirmed, changed or requested; §9 summarises, `references/kbapi-assumptions.md` has the detail.

Sources read: the Session 1 and Session 2 specs; `kb-graph/docs/model.md`, `docs/neo4j-capabilities.md`, `docs/manifests.md`, `config/*.yaml`, `contract/manifests/*.json` and the `kbgraph` package as it stood; every file of `plugins/wiki-pipeline` 4.0.0; this repo's README, RELEASE-NOTES.md and SKILL-LINKAGE-MAP.md.

## 1. Fixed facts taken from Session 1

| Fact | Source | What this plugin does with it |
|---|---|---|
| Knowledge Base root = `KBGRAPH_KB_ROOT` | `kbgraph/config.py` | `kblib.kb_root()` reads the same variable, then `kb_root` in the file named by `KBPIPELINE_CONFIG`. No built-in default: without either, every script exits 2 and kb-doctor detects candidates and asks (A18) |
| Raw paths are **Knowledge-Base-relative** (`wiki-org/_raw/…md`, new raw `kb/_raw/<library>/…md`) | model §2 | Every raw path the plugin writes, reads or cites is KB-relative |
| `doc_id` = sha256 of the body after frontmatter, stripped, UTF-8 | model §2 | `kblib.body_sha256` uses the same algorithm, tested against `kbgraph.parse.body_sha256` in W3 |
| Existing raw notes stay in the vaults (option a); new raw lands in `kb/_raw/<library>/` | model §1 | Change detection scans the raw root only (`kb_paths.raw_root()`: `<kb>/_raw` unless `KB_RAW_ROOT` says otherwise, §3). Raw paths in the graph stay `kb/_raw/<library>/…` wherever the raw root is. Vault raw trees are never scanned or written |
| Libraries and labels (this graph: `sales`, `sd-artefacts`, `my`; `LibSales`, `LibArtefacts`, `LibMy`) | `config/libraries.yaml` | `kblib.libraries()` reads the names from that file (§3, "What is configurable"); the plugin never uses labels and names no library in code |
| Audiences (this graph: `operator` all, can write; `org` sales + sd-artefacts; `sd-artefacts`) | `config/audiences.yaml` | `kblib.audiences()` reads that file; kb-query takes `--audience`; every write runs as the writing audience (`kblib.writer_audience()`) |
| New atom uid = `kb:<category>/<slug>` | model §3 | Authors propose the uid (§5). The write layer decides collisions |
| Events, status, stages and operator-ignore exist only where a library manifest defines them (this graph: task, client, project in `my`) | model §7, manifests `enums.status`, `stages_rule` | Transition ops are offered only on categories whose library manifest defines a status enum / stages rule (`kblib.status_categories`, `kblib.stage_categories`) |
| Dropped, duplicate and quarantined raw notes are recorded as `(:Document)-[:LEDGER {batch, status, reason}]->(:Library)` | model §8 | The plugin's ledger reads FED and LEDGER edges. Assumption A5 is answered |
| Contradictions are `(:Flag {kind:'contradiction'})` plus `disputed` and a CONTRADICTS edge, one write | model §8 | kb-resolve works Flags |
| One manifest per library, `contract/manifests/<library>.json`, with `excerpt_sections`, `source_families`, `contract_files` (KB-relative vault contract files), `batch_gates`, `identity_gate`, `operator_ignore` | `docs/manifests.md` | Read only through `get_contract` (manifest, rules, queries, edges); excerpts are sliced from the served rules (§6) |
| Test instance `test` on bolt 127.0.0.1:7689; `main` on 7688; port 7687 is refused by `safe_bolt_uri` | `docs/neo4j-capabilities.md` | E2E tests use `test`. Assumption A8 is answered; how to reset it is still open (§9) |
| Python 3.14 in kb-graph's `.venv` | `pyproject.toml`, capability check | Plugin scripts run on the system `python3` (stdlib only); the live backend runs under kb-graph's interpreter (§3) |

## 2. Plugin layout

```
plugins/kb-pipeline/
  .claude-plugin/plugin.json        name kb-pipeline, version 1.2.0
  README.md
  commands/<skill>-<model>-<effort>.md   one wrapper per skill
  skills/<skill>/SKILL.md (+ references/)
  agents/*.md                        nine agents (§7)
  scripts/*.py                       stdlib only, except kbapi's live backend
  references/                        retrieval-protocol.md, kbapi-assumptions.md, session-source-rules.md, identity-nonentities.default.json
  tests/                             unittest; tests/e2e and tests/live need kb-graph
  docs/design.md, docs/cli.md, docs/pilot-runbook.md
```

Work files live in `<kb>/_state/work/<batch-id>/` (`<kb>` = `Knowledge Base/kb`). Never in `/tmp`, never in a vault.

## 3. Configuration and the adapter

`<kb>/_state/kb-pipeline.json`, created by kb-doctor on first run with the operator's approval:

```json
{"kbgraph_root": "/Users/…/dev-projects/kb-graph",
 "python": "/Users/…/dev-projects/kb-graph/.venv/bin/python",
 "profile": "main",
 "test_profile": "test",
 "mcp_server": "atlas",
 "backend": "kbgraph",
 "libraries": {"sales": {"family_prefix": "_raw/org/successive-sales/"},
               "sd-artefacts": {"family_prefix": "_raw/"},
               "my": {"family_prefix": "_raw/"}}}
```

`backend` is optional (`kbgraph` or `fake`). `libraries.<name>.family_prefix` maps `kb/_raw/<name>/<rest>` into the manifest's vault-style `source_families` keys (§6); a library without one uses `_raw/`. kb-doctor's proposal derives each prefix from kb-graph's `config/libraries.yaml` (the common folder above that library's `vaults.*.raw_folders`) and writes it only on approval. The config sits inside the KB root, so it cannot name the root itself: `kb_root()` reads `KBGRAPH_KB_ROOT`, then `kb_root` in the file `KBPIPELINE_CONFIG` names; there is no default, and without either every script exits 2 (A18).

### What is configurable

Nothing graph-specific lives in the plugin, as in wiki-pipeline ("nothing vault-specific lives in the plugin"). Each graph-specific value has one source, read at run time:

| Value | Source (first that exists) | Read by |
|---|---|---|
| Library names and order | kb-graph `config/libraries.yaml` (`libraries:` keys); else the plugin config's `libraries` keys | `kblib.libraries()` |
| Audiences (`libraries`, `can_write`) | kb-graph `config/audiences.yaml`; else the plugin config's `audiences` | `kblib.audiences()`, `kbapi.audiences()`; the writing audience is `kblib.writer_audience()` (can write, sees the most libraries) |
| Family prefix per library | plugin config `libraries.<name>.family_prefix`; else `_raw/` | `kblib.family_path()` |
| Knowledge Base root | env `KBGRAPH_KB_ROOT`; else `kb_root` in the file `KBPIPELINE_CONFIG` names; else exit 2 | `kblib.kb_root()` |
| Raw root (the raw tree on disk) | env `KB_RAW_ROOT`; else `<kb>/_raw` (`--kb`, or `<KBGRAPH_KB_ROOT>/kb/_raw`); else `raw_root` in the file `KBPIPELINE_CONFIG` names; else `kb/_raw` under that file's `kb_root`; else exit 2 ("raw root not set"). A root in a vault is refused; disagreeing sources are reported. Same order as daily-ops | `kb_paths.raw_root()`; kb_detect, kb_register, kb_doctor, kb-extract, kb-capture. `kb_paths.raw_path_of()` / `disk_path()` map files to and from the graph's `kb/_raw/…` raw paths |
| State root | `<raw root>/../_state` (as daily-ops) | `kb_paths.state_root()` (for other plugins' sync state; the plugin's own config and work dirs stay `kblib.state_dir()`, `<kb>/_state`) |
| kb-graph checkout | env `KBGRAPH_ROOT`; else the plugin config's `kbgraph_root` | `kblib.kbgraph_root()`, and the two YAML files above |
| Categories with a status, stages, `stale` | the library manifest's `enums.status`, `stages_rule` (else `enums.track`), `stale_rule` | `kblib.status_categories()`, `stage_categories()`, `stale_categories()`; `kb_validate_ops.py` |
| Fields a library refuses | the manifest's `forbidden_fields` | `kblib.forbidden_fields()`; `kb_validate_ops.py` |
| MCP server name | the plugin config's `mcp_server`: required, no default | skills (MCP preflight), kb-doctor, every agent brief; see below |
| Where kb-capture writes | plugin config `capture.library` and `capture.folder` (default `Cowork Sessions`); without a library, the one library whose manifest declares that source family; else exit 2 | `kblib.capture_target()`; kb-capture |

kb-graph's YAML files are read read-only with PyYAML, imported lazily (kb-graph's `.venv` has it; on the system interpreter a missing PyYAML is exit 2 with a message, and the plugin config's `libraries`/`audiences` keys can stand in). Results are cached per process. A YAML file or audience that names an unknown library is exit 2, never a guess. `tests/test_no_graph_constants.py` fails if a library name, the operator's OneDrive path or a vault family path is put back into `scripts/`; `tests/test_generic_graph.py` runs the ingest chain on a graph with other library and audience names.

**The one required setting: the MCP server name (3.0.0).** `mcp_server` in the plugin config has no default. Every skill that reads the graph starts with the MCP preflight (`references/mcp-preflight.md`): `kb_paths.py mcp-server` prints the configured names (exit 2 without one), and the first whose `mcp__<name>__graph_stats` answers is the name for the run. Since 3.2.0 `mcp_server` is one name or an ordered list: one knowledge base can be reached under different names (the work graph as the local `atlas` server on the laptop, as a claude.ai connector in a cloud session, whose tools carry a client-specific prefix), and a single value cannot cover both. The list is per knowledge base and a name outside it is never tried. Scripts that embed the name in workflow inputs take the resolved one (`kb_wf_script.py --mcp-server`, which must be configured and is required with several), so briefs and agents still see one name. A plugin agent cannot read the config, and an explicit `tools:` list in its frontmatter hides every MCP tool not named in it, ToolSearch included (tested 13 Dec 2026: an agent with `tools: Read, ToolSearch, mcp__<mcp_server>__…` got no match for `select:mcp__atlas__graph_stats`). So since 3.1.0 the seven agents that call the graph have no `tools:` line: they inherit the session's tools, `disallowedTools` removes the built-ins each one does not use, and each loads exactly the graph tools its body's **Graph tools** line lists, `mcp__<name>__<tool>` from the brief's `mcp_server`, with one ToolSearch call. Nothing is bound per machine, so a copy synced from claude.ai works as downloaded. The cost: the MCP allowlist (the scout's no-atom-body rule, no other server's tools) is held by the agent's instructions and security guard, not by Claude Code; the sub-agents docs offer no server-agnostic wildcard (`mcp__<server>__*` names the server) and no way to put a variable in frontmatter. kb-doctor's `mcp agents` row warns on stale frontmatter (a 3.0.0 bound copy).

### `scripts/kbapi.py` — the only module that touches kb-graph

Every other script imports `kbapi`, never `kbgraph`. `kbapi.connect(backend, audience)` returns a client. Two backends:

- `fake`: `tests/fake_kbapi.py`, in memory. It implements revisions, `expected_rev` rejection, all-or-nothing batches, library scope and the gates, and follows API v1 wherever a script could branch on a difference, so every script runs with no kb-graph present.
- Writes never go over MCP: the MCP server is read-only. `KB_INSTANCE_DIR` (env, or the config's `instance_dir`) is exported by `kbapi.export_instance_env` before kbgraph is imported, re-executed or spawned, so the atlas package resolves its config, contract and env file; `${ATLAS_DIR}` in `kbgraph_root` / `python` is rendered by `kblib.load_config` (env `ATLAS_DIR`, default `~/IdeaProjects/kb/atlas`).
- `kbgraph`: kb-graph API v1 in process: the write facade `kbgraph.write.Session` (staged batches with `$ref`, hard delete, the write lock) and the read functions `kbgraph.read.*`, on the config's `profile` (env `KBAPI_PROFILE` wins; kbgraph itself refuses 7687). Nothing connects until the first call. Scripts re-exec under `python` from the config (`kbapi.reexec_if_needed()`), so the system interpreter never needs the neo4j driver; scripts never use the MCP server. **[A1, A2]**

kbapi translates the plugin's op vocabulary to API v1 (module docstring of `kbapi.py`: `from`/`to` → `from_uid`/`to_uid`, `id` → `edge_id`, refs → `{"$ref": i}`, an `add_edge` from a batch-created atom folded into its create, `other_uid_or_doc` → `other`, evidence strings → lists) and maps API v1's report and read shapes back, so callers keep one vocabulary. A staged batch's plugin ops are kept beside it (`<KB root>/kb/_state/kbapi/batches/<id>.json`, A43) so a later process maps the report back.

**Contract access.** Libraries, audiences and the contract manifests come through kbapi: `kbapi.KbgraphContract` reads them from kb-graph's package (`kbgraph.libraries`, `kbgraph.scope`, `kbgraph.contract.get_contract` from API v1.1, else `load_manifest`) whenever the kbgraph backend is importable, and `kblib.libraries()`, `audiences()`, `load_manifest()`, `status_categories()` and the rest use it. kb-graph's files on disk (or the plugin config's stand-ins) remain the fallback, for the fake and the tests. `KbgraphContract` is the one place to switch to a server-side `get_contract`.

Client methods use the MCP tool names, so a skill, a script and an agent all speak one vocabulary:

| Group | Methods | Assumption |
|---|---|---|
| Discovery | `graph_stats`, `list_libraries`, `list_categories`, `list_tags`, `list_atoms`, `list_entities`; `list_edge_types` → `{TYPE: {type, contract_type, libraries, count, inferred_count, definition, direction, reads_as, pairs, role[, by_library]}}` | A2, A53 |
| Search | `search`, `resolve_alias`, `search_by_property`, `search_by_tag` | A2 |
| Atoms | `get_entity`, `get_atom`, `get_section`, `get_documents`, `history` | A2 |
| Graph | `neighbours`, `backlinks`, `outlinks`, `facets`; `find_paths(from_id, to_id, max_hops=4, edge_types=None, libraries="all")`, `subgraph(id, depth=2, edge_types=None, libraries="all")`, `common_neighbours(a, b, libraries="all")`, `evidence_for(eid, libraries="all", limit=100, offset=0)` | A2, A54 |
| Temporal and views | `timeline`, `as_of`, `changed_since`, `expiring_references`, `open_items`, `tasks`, `entity_brief` | A2 |
| Health | `find_orphans`, `find_dangling`, `disputed`, `flags`, `mixed_atoms`, `unlinked_duplicates`, `document_versions` | A2 |
| Ledger | `document_by_raw_path(raw_path)`, `document_by_id(doc_id)`, `documents(library)`, `ledger(doc_id)` → FED and LEDGER rows | A5, A6. Since R2 (backlog #75a/#75b): `documents` lists over kb-graph's `list_documents`, oldest registration first; several Documents at one path answer with the newest (`find_documents`, latest `registered_at`). A kb-graph before R2 raises `Unsupported` for both |
| Writes | `stage_batch(ops, reason, kind=None)` → batch_id (malformed ops raise `BatchRejected`); `validate_batch(batch_id)` → report; `promote_batch(batch_id)`; `discard_batch(batch_id)`; `get_batch(batch_id)` → status | A3, A4, A27, A39 |
| Two-step delete | `request_hard_delete(uid, reason)` → token; `confirm_hard_delete(uid, token)` | A30 |
| Admin | `build_status()`, `manifest_drift()`, `backup()` | A7, A15 |
| Audit and re-check | `ledger_coverage(libraries="all", sample=20)`, `conformance(libraries="all", category=None, limit=None)`, `client_soft_checks(libraries="all", uid=None)`; `recheck(libraries=None)` (operator only, read-only) | A55 |
| Contract | `libraries()`, `audiences()`, `get_contract(library, part=None)` (`part` = `manifest` \| `rules` \| `queries` \| `edges`, or a dotted manifest key), `contract_version()` | A31, A44, A56 |

Deliberately not exposed (A32): `clients_by_stage`, `cypher_read`. Agents that need them call the MCP tools directly.

Single writes (`create_atom`, `update_atom`, …) are **not** exposed by `kbapi`. Every write, including a single kb-edit change, is a one-op batch, so every change passes the batch gates and leaves a Batch record.

`grep kbgraph scripts/` must hit only `kbapi.py`; that is part of every wave gate.

## 4. Exit codes and script conventions

Kept from wiki-pipeline: **0** clean · **1** violations, gate failures or errors (details in the `--out` JSON) · **2** stop (missing config, missing manifest, raw root not set) · **3** checked nothing (vacuous, never a pass). Each script prints one JSON summary line on stdout; details go to `--out`. Skills branch on exit codes, never on wording.

## 5. The ops file

Agents never call the write layer. An author writes one ops file per raw item to `<work>/staging/<item-id>.ops.json`; kb-edit, kb-remediate and kb-resolve write the same format. `kb_batch.py` joins them into one `stage_batch`.

**The authoritative spec is `skills/kb-ingest/references/ops-spec.md`** (every op, its arguments, refs, worked examples). `kbapi.OP_REQUIRED` is the machine copy; `tests/test_ops_spec_examples.py` fails if the two disagree. In short:

```json
{"raw_path": "kb/_raw/my/Fireflies Data/2026-12-01 ACME call.md",
 "doc_id": "<body sha256>", "library": "my", "reason": "ingest b-2026-12-03-a.1",
 "ops": [
  {"op": "create_atom", "ref": "kb:client/acme", "library": "my", "category": "client",
   "fields": {"title": "Acme", "summary": "…", "status": "active-lead", "track": "sales"},
   "sections": [["## Summary", "… ^[extracted]"]], "documents": ["<doc_id>"]},
  {"op": "attach_facet", "uid": "kb:client/acme", "eid": "ent:client/acme"},
  {"op": "update_atom", "uid": "wiki-my:wiki/projects/acme-pilot", "expected_rev": 4,
   "patch": {"sections": {"## Engagements": "…"}}},
  {"op": "link_document", "uid": "wiki-my:wiki/projects/acme-pilot", "doc_id": "<doc_id>"},
  {"op": "add_edge", "from": "kb:client/acme", "type": "engaged_with", "to": "wiki-my:wiki/people/jane-doe"},
  {"op": "set_stage", "uid": "kb:client/acme", "expected_rev": 0, "key": "meeting_held", "value": "2026-12-01", "evidence": "<doc_id>"},
  {"op": "mark_contradiction", "uid": "…", "other_uid_or_doc": "<uid or doc_id>", "reason": "…"}
 ],
 "status": "ingested", "drops": [], "unbanked": [], "injection_reports": [], "open_questions_logged": false}
```

A raw note that produced no atom gets `{"op": "record_ledger", "doc_id", "library", "status": "dropped|duplicate|quarantined|superseded", "reason"}`, which becomes a LEDGER edge (API v1's op, A5).

Rules:
- Op names are API v1's write registry, in the plugin's argument names; `kb_batch.py` passes `ops` through unchanged and kbapi translates. **[A3]**
- `ref` on a create is the proposed uid. Later ops in the same batch point at it by that string; kbapi turns that into `{"$ref": i}`, and the write layer makes the uid from the title. **[A3, A24]**
- A new sales or sd-artefacts atom is validated with at least one relationship: an `add_edge` from its ref to an existing atom (or one created earlier in the batch) goes inline with the create. **[A24]**
- Entity membership and citations are their own ops (`attach_facet`, `link_document`), as in the Session 1 tool list. **[A34]**
- `patch.sections` replaces only the named sections. **[A12]**
- Every op carries the item's library. An op that would make an atom cite documents from two libraries is refused by `kb_validate_ops.py` before the write layer sees it.
- `expected_rev` is required on every op in `kbapi.EXPECTED_REV_OPS` (updates, transitions, stages, stale, operator-ignore, retire, document links, tags, contradictions). It is read at planning time, which is wiki-pipeline's sha guard; `add_edge` and `attach_facet` do not bump the atom's rev. Two items of one sub-batch touching the same uid are a `rev_chain` conflict that `kb_batch.py assemble` reports; the later item is re-authored. Since 1.1.0 the exception is two items of one author group (`kb_author_groups.py`, `<work>/groups.json`): one author wrote both in item order and chained the revs, so assemble accepts the chain (`group_chains`) and the write layer checks it; items sharing a revision target that cannot share a group are deferred before authoring.

## 6. Contract excerpts

`kb_slice_contract.py --library <lib> [--family <key>] --out <path>` reads the library's manifest and rules through `get_contract` and slices `excerpt_sections` (plus the family's) from the served rules; missing sections without R6 entries fall back to the library's whole served rules (`fallback: full_rules`). No contract file is read from disk.

A new raw note's family is found by mapping its path into the manifest's vault-style prefixes with the library's configured `family_prefix` (§3): `kb/_raw/<library>/<rest>` → `<family_prefix><rest>`, then the longest matching `source_families` key. In this graph `my` and `sd-artefacts` use `_raw/` (`kb/_raw/my/Fireflies Data/x.md` → `_raw/Fireflies Data/x.md`) and sales uses `_raw/org/successive-sales/`.

The slicer reports a drift check result by calling `kbapi.manifest_drift()`; a drifted manifest stops ingest (exit 2), as in wiki-pipeline. **[A7]**

## 7. Skills, agents and scripts

### Skills and wrapper commands

| Skill | Wrapper | Does | Writes? |
|---|---|---|---|
| kb-doctor | `kb-doctor-haiku-low` | One table: config, Neo4j, MCP reachable per audience, cutover state (information only), last batch per kind, last backup, manifest drift per library, raw root and raw counts per library, unfinished work dirs | No (creates the config only on approval) |
| kb-extract | `kb-extract-haiku-low` | `tika_to_md.py --vault <kb>` with pairs whose output dirs are `_raw/<library>/…`, then `kb_register.py` for new and changed notes | Raw files; Documents via one batch |
| kb-capture | `kb-capture-haiku-low` | `sessions_to_md.py --vault <kb> --out-root "_raw/my/Cowork Sessions"`, then `kb_register.py` | Raw file; Document |
| kb-inbox | `kb-inbox-haiku-low` | Adds one row per link, file or note to the Notion Knowledge Inbox, labelled Work or Personal, found by title or by the operator's link; no script, no kb dir | Notion rows only |
| kb-ingest | `kb-ingest-opus-medium` | §8 | Via batches only |
| kb-query | `kb-query-sonnet-low` | Reads atlas directly (search → read by section → role-ordered hops → cite; retrieval protocol), `--audience`, `--libraries`; formats open-items, task-report, brief | No |
| kb-edit | `kb-edit-sonnet-medium` | Plan an op list from the request, show `kb_diff.py` output, get approval and a reason, run one batch, report the new revisions | Via batches only |
| kb-remediate | `kb-remediate-opus-medium` | Session 1 worklists: split mixed atoms, retype RELATED_TO, confirm or undo inferred merges; both checkpoints always human | Via batches only |
| kb-resolve | `kb-resolve-opus-medium` | `kb_disputes.py`: open contradiction Flags and disputed atoms no open Flag covers → evidence → one decision per item → `resolve_flag` (after `mark_contradiction` for a flagless dispute) plus the change set | Via batches only |

Skill descriptions start with "Knowledge graph" or name the graph, so none matches a wiki-pipeline trigger. W1's gate compares the two sets by script.

### Agents

| Agent | Model / effort | Reads | Writes | Returns |
|---|---|---|---|---|
| `raw-triage-haiku` | haiku / low | raw note, pack, excerpt | nothing | TriageSchema (wiki-pipeline's, plus `library`) |
| `entity-identity-haiku` | haiku / low | alias table file, excerpts, MCP `search`/`resolve_alias` | nothing | IdentityBatchSchema; `canonical_path` becomes `eid` + `uid` |
| `revision-analyst-sonnet` | sonnet / medium | changed raw note, previous Document's text (from its raw path), atoms it fed | nothing | RevisionSchema with `uid` in place of `notional_path` |
| `atom-author-sonnet` | sonnet / medium | an author group of 1–3 items (`kb_author_groups.py`): per item the raw note, pack, excerpt, identities; neighbour atoms via MCP `get_atom` | one ops file per item under staging | AuthorGroupSchema (one OpsManifestSchema per item; the bare manifest in remediation mode) |
| `atom-author-dense-opus` | opus / medium | same, always a group of one | same | same |
| `atom-gatekeeper-sonnet` | sonnet / medium | one item: ops file, raw note, pack, ≤8 listed atoms; MCP `get_atom`/`history` | nothing | GateItemSchema: one GatekeeperSchema per atom, keyed by op `ref`/`uid` |
| `kb-scout-haiku` | haiku / low | one brief: MCP `search`, `resolve_alias`, `search_by_tag`, `list_atoms`, `get_entity`, `neighbours`, scoped to the `libraries` passed; never an atom body | one JSON file at `output_path` | one line naming the file; the file is `{candidates: [{uid, title, category, library, score, why}], searched, gaps}` |
| `kb-reader-sonnet` | sonnet / medium | the scout's file (or a uid list): MCP `get_atom`, `get_section`, `evidence_for`, `get_documents`, `neighbours`, `history`, within the `libraries` passed | findings.md at `output_path` | one line naming the file; every claim cites atom uid → Document raw path(s); disputed, inferred and ambiguous claims marked; gaps listed |
| `relation-arbiter-opus` | opus / high | one request packet (`kb_rulings.py next`): the proposal with its quotes, the library's full vocabulary, provisional types, categories, every earlier ruling | nothing | one JSON ruling (map, create, hold, unsure) that `kb_rulings.py answer` checks and records |

The scout and reader are the retrieval pair other plugins dispatch (strategy-and-sales's graph back end), as wiki-pipeline's `vault-scout-haiku` and `vault-reader-sonnet` are for the vaults. Their interface is fixed by `references/retrieval-protocol.md` §9; kb-query itself still reads the graph directly.

Agent MCP tools are listed in each agent's **Graph tools** line and loaded at run time as `mcp__<mcp_server>__<tool>` from the brief (§3, "What is configurable"; README, Install). **[A9]** Agents get read tools only; no agent has a write tool. Workflow calls name agents plugin-qualified (`kb-pipeline:atom-author-sonnet`) because five names are shared with wiki-pipeline while both plugins are installed.

### Scripts

| Script | Origin | Purpose |
|---|---|---|
| `kblib.py` | new (from `wikilib.py`) | kb root, config, work dirs, body hash, JSON I/O, exit codes, path → library and family |
| `kbapi.py`, `tests/fake_kbapi.py` | new | §3 |
| `tika_to_md.py`, `media_extract.py`, `sessions_to_md.py` | copied from wiki-pipeline at `5d24a39`; `VENDORED.md` lists every change | Producers |
| `kb_register.py` | new | Register new or changed raw notes under `kb/_raw/` as Documents (one batch of `register_document` ops) |
| `kb_detect.py` | from `detect_changes.py` | `kb/_raw/<lib>/` vs Documents: new, changed (raw path known, body hash differs), vanished, unchanged. Each item carries library and family |
| `kb_dedupe.py` | from `mech_dedupe.py` | docx/pdf twins and copy suffixes within one folder; identical bodies are already one Document |
| `kb_identity_prepass.py` | from `identity_prepass.py` | Alias table from Entities; prepass / merge / commit; cache at `<kb>/_state/identity-cache.json` |
| `kb_neighbourhoods.py` | from `build_neighbourhoods.py` | Per item: `search` on filename tokens and body head, `resolve_alias`, `neighbours` of the hits; alias table file |
| `kb_slice_contract.py` | from `slice_contract.py` | §6 |
| `kb_validate_ops.py` | replaces `validate_atom.py` | Thin local pre-check: file shape, required keys, known ops, writer permissions, in-file refs, forbidden patch fields, `expected_rev` present. The write layer's `validate_batch` (at `kb_batch.py validate`) is authoritative |
| `kb_batch.py` | replaces `gates.py` + `promote_batch.py` | `assemble` (ops files → one op list + atom map), `stage`, `validate`, `promote`, `discard`; writes `batch.json` and the close record |
| `kb_diff.py` | new | Human-readable before/after for an op list (for kb-edit and checkpoints) |
| `kb_doctor.py` | new | §7 kb-doctor table |
| `kb_cite_check.py` | new | Every citation in an answer resolves uid → documents → raw path and is visible to the audience |
| `kb_worklist.py` | new | Read Session 1 worklists into remediation items **[A13]** |
| `kb_disputes.py` | new | kb-resolve worklist: open Flags, and disputed atoms with no open Flag with their other side (contradiction-role edge, reason, manifest exception, or none); read-only |
| `kb_paths.py` | new (1.2.0) | The raw root and state root (§3, "What is configurable"); `raw_path_of` / `disk_path` between files and `kb/_raw/…` raw paths; CLI `roots`, `resolve`, `capture` |

Dropped from wiki-pipeline: `backlink_candidates.py` and the attacher agent (graph edges read from both ends; `hub_completeness` is a batch gate on the write layer), `ledger_backfill.py`, the source-matcher agent and wiki-backfill (the import builds the ledger), `qmd_refresh.sh` (no external index), `vault-retriever-sonnet` (not in the spec's list; the scout and reader pair returned in 1.2.0 as `kb-scout-haiku` and `kb-reader-sonnet`, for other plugins).

## 8. kb-ingest, stage by stage

| # | wiki-ingest step | kb-ingest step | Change |
|---|---|---|---|
| 0 | Preflight: contract manifest, drift, qmd, excerpts, ledger | `kb_doctor.py --preflight`: config, Neo4j, raw root, drift per library (exit 2 stops); excerpts per library and family | No manifest compile here (Session 1 owns manifests); no qmd |
| 1 | Resume check | Same, on `<kb>/_state/work/*/batch.json`; a staged but unpromoted batch on the write layer is offered for promote or discard | — |
| 2 | Detect + dedupe | `kb_detect.py` → `kb_register.py` (new + changed) → `kb_dedupe.py` → collapse items sharing a `doc_id` → sub-batches | Ledger from the graph |
| 3 | Neighbourhood packs | `kb_neighbourhoods.py` | Graph search in place of qmd |
| 4 | Triage, pre-pass, identity | Same three steps; identity resolves to Entities | — |
| 5 | Checkpoint 1 (always human) | Same content; new Entities listed with evidence | — |
| 6 | Authoring into staging | Ops files; `kb_validate_ops.py --writer author --no-remote` inside the author (local only: sibling refs are not staged yet); whole-batch re-check after; edit, remediate and resolve files use `status: edited` | — |
| 7 | Gates | `kb_batch.py stage` + `validate` (write layer's per-write and batch gates); gatekeeper sample (every 4th above 60) | Mechanical gates belong to the write layer |
| 8 | Checkpoint 2: auto-promote when clean | Same policy | — |
| 9 | Promote, attach, qmd | `kb_batch.py promote` (one transaction); no attach, no index | — |
| 10 | Summary | Same, plus the Batch id and revision count | — |

Sub-batches of at most 40 items, each run to full close before the next. Batch ids `b-<date>-<letter>.<n>`; the write layer's Batch id is recorded beside it in `batch.json`. State transitions, client stages, contradictions and operator-ignore are written as their own ops (§5), following the my manifest's `transitions`, `stages_rule`, `contradiction_procedure` and `operator_ignore` keys. A changed raw note goes to the revision analyst: same source updating itself → `update_atom` ops (supersession); a different source contradicting → `mark_contradiction`.

## 9. API assumptions and gaps

`references/kbapi-assumptions.md` is the register. W3 (3 Dec 2026) checked every row against kb-graph API v1: **16 confirmed, 22 changed, 3 requested**.

| # | Assumption | W3 |
|---|---|---|
| A1 | `kbgraph` importable from `kbgraph_root/.venv` | Confirmed |
| A2 | A Python read API with the MCP tools' names | Confirmed (`kbgraph.read.*`, §4); shapes mapped by kbapi (A20) |
| A3 | `stage_batch(ops[])` resolves refs to atoms created earlier in the batch | Changed: API v1 uses `{"$ref": i}`; kbapi translates the plugin's refs |
| A4 | `validate_batch` returns per-op violations and per-gate counts; a batch can be discarded | Changed: API v1 report mapped to the plugin's; API v1 codes; malformed ops refused at stage |
| A5 | Ledger rows readable, including notes that produced no atom | Confirmed: `record_ledger` is API v1's op; `find_document` reads FED and LEDGER |
| A6 | A changed body at a known raw path → new Document + VERSION_OF | Requested (R2): no read lists the Documents at one path or in one library; VERSION_OF for sales / sd-artefacts only; the plugin's registrations log stands in (A42) |
| A7 | Manifest drift exposed | Confirmed (`contract.drift`) |
| A8 | Throwaway test database | Requested (R3): a reset callable from outside kb-graph; live tests use kb-graph's `clean_db` fixture meanwhile |
| A9 | MCP server name | Changed: required config `mcp_server` (no default; 3.0.0); agents load it at run time, no bind (3.1.0); an ordered list of names, the first that answers wins (3.2.0) |
| A10 | `resolve_flag` decisions | Changed: `retract`, `keep_disputed`, `supersede`, `merge` + `note` |
| A11 | Operator-ignore writes | Changed: op `set_operator_ignore`; tags only through `add_tags` / `remove_tags` |
| A12 | Section-level patch | Confirmed |
| A13 | Worklist format | Changed: `kbgraph worklists build` (`.jsonl` + `.md`) |
| A14 | Contract prose | Requested (R6): the contract is served by `get_contract` (v1.1); the manifests' `excerpt_sections` still name vault headings |
| A15 | `build_status`, on-demand backup | Changed: shapes mapped; backup through the CLI |
| A16 | Writes carry an actor; only the writing audience writes | Confirmed |
| A17 | Existing raw registered in place; new raw in `kb/_raw/` | Confirmed |
| A18–A44 | Adapter (A18–A33), ops spec (A34–A36), wave 2 (A37–A41), W3 (A42–A44) | See the register; R4 (a `set_stage` defect, A33) and R5 (edge rev, A28) were filed too |

Requests filed in `kb-graph/docs/api-requests.md`: R2 (list Documents by library and raw path), R3 (test-database reset), R4 (`set_stage` on a stage key with no Stage node), R5 (read an edge's rev and props), R6 (excerpt sections for the kb/contract rules).

## 10. Decisions taken by default when execution started

The operator started execution without answering the plan's open questions, so these defaults were taken. Each can be changed at this checkpoint.

| Question | Default |
|---|---|
| Run W0–W2 before Session 1's Checkpoint 3 | Yes |
| Agent names | Keep wiki-pipeline's five shared names; always call plugin-qualified |
| Copy or share producer scripts | Copy (the two plugins evolve separately; wiki-pipeline stays for other vaults) |
| Contract prose before D13 | Vault contract files via the manifests (§6) |
| Audiences in kb-query | `--audience` argument; one MCP registration per audience when Session 1 provides tokens for them. Until then only the configured `mcp_server` (operator) exists; a non-operator server is reported unreachable, never replaced by a wider one. Narrowing `libraries` under the operator token is allowed only as the caller's explicit choice. kb-query reads through the registration named for the audience; the agents are bound to one name (`mcp_server`) |
| Live writes before cutover | Checkpoint 2's registrations go to the `test` instance; the pilot waits for the import to be declared final and a fresh backup |
| Single-brief retriever | Not built in W1; reconsidered in W5 |
| Wrapper tiers | As in §7 |
| Gap requests | Written to the shared notes folder now; filed in `api-requests.md` only if still open after the freeze |
| Repo scripts | W7 adds kb-pipeline to `context_budget.py`'s `SCOPED` and to the marketplace (category `knowledge`) |

## 11. Handed from wave 1 to wave 2

Requirements the wave-1 tracks found for files wave 2 owns:

- **`kb_validate_ops.py`** (ops-spec §6): takes `--ops`, `--library` and `--writer`; rejects unknown top-level keys and the patch fields authors may not set (`status`, `status_updated`, `stages`, `stages_inferred`, `title`, `category`, write-layer fields); exit 3 for an empty or unparseable file.
- **`kb_batch.py assemble`**: checks every ref is created exactly once and never used before its create (files in item order); reports `rev_chain` when two items of different author groups touch one uid (`group_chains` for a chain inside one group).
- **`kb_register.py`**: kb-extract and kb-capture call it as `--kb <kb> --manifest <summary-or-path-list>`; confirm or change both skills together.
- **kb-ingest SKILL.md** workflow prompts must pass: authors `doc_id`, `library`, ops path; the revision analyst the previous Document's body as a file path; the identity agent names batched per `library` (identity tests differ per library). Agents are called plugin-qualified (`kb-pipeline:<agent>`).
- **kb-query**: passes the retrieval protocol's caller inputs `server`, `kb_root` (only with `include_raw`) and brief fields `categories`, `inventory`; cache file names include the audience.
- **Pair loader**: `tika_to_md.py` ignores the per-pair `library` key and does not check output dirs; kb-extract enforces `_raw/<library>/` in its instructions. A check in `kb_register.py` (refuse a note outside `_raw/<library>/`) makes it mechanical.

Status at the wave-2 merge: every item above was built or reconciled (`docs/cli.md`, "What wave 2 built beyond this page").

## 12. Handed from wave 2 to later waves

- **W3 (bind):** A37–A40 in the register; the batch crash-recovery path (A39); search hit shape (A38); the two-pass fallback if A3 fails (create pass, then dependent pass) is not built and is only needed if Session 1 rejects in-batch refs.
- **W4:** live full-text search quality for neighbourhood packs (the fake's search is a substring match).
- **W5 (kb-query formats): done.** kb-query reads `open_items`, `tasks`, `entity_brief`; formats.md §3.2–3.4 build from their API v1 shapes, proven live by `tests/live/test_query_formats.py` and on the fake by `tests/test_work_views.py` (shared shape checks).
- **Open decision (operator): who applies the needs-review sweep.** kb-doctor `--full` only reports stale tasks (a dry run of the manifest's `transitions_needs_review` rule; it never writes). The sweep itself (`needs_review_sweep`, ops-spec §4.24) is a graph write; until the operator names its owner (a kb-edit request, a kb-doctor follow-up step, or a scheduled run), it is applied only by an explicit operator step. kb-edit's wording says so.
- **Session 1:** no API names merge/split results (surviving eid, new eids); raise at W3.

- **Migration from the vaults (4 Dec 2026):** this laptop's one-time cutover is planned and run from kb-graph (docs/migration.md in `knowledge-connectors/atlas`), not from this plugin: a Knowledge Base built from scratch has no vaults. The plugin's move-based cutover plan, the kb-cutover skill and the cutover stop condition were removed in 1.2.0; kb-doctor shows the cutover state as information only. The plugin's part is the raw-root setting (§3) and the scout and reader agents (§7). Follow-up F1 (catch-up of vault changes) is superseded: the raw folders are copied into the raw root, so the catch-up is an ordinary kb-ingest run.

## 13. Edge-aware retrieval (agreed with the coordinator, 3 Dec 2026)

| Layer | Owner | What |
|---|---|---|
| Contract and manifests | Session 1 (D13, informed by D11; roles reviewed at its Checkpoint 4) | Per edge type and library: definition, direction, allowed category pairs, role |
| API / MCP | Session 1, request R1 in `kb-graph/docs/api-requests.md` | `list_edge_types` adds `definition`, `direction`, `reads_as`, `pairs`, `role`, `inferred_count` |
| Plugin | Session 2, wave 5 with kb-query's formats | Role-based hop policy in `references/retrieval-protocol.md`; no edge type names in plugin code; `find_paths` and `evidence_for` for the reader; inferred typed edges (`rule: pair:*`) carry their type's role; a test on a graph with invented edge names and roles; a kb-query vs wiki-query measurement |

Role vocabulary (fixed by the plugin; each graph assigns roles to its own types): `evidence`, `membership`, `assignment`, `dependency`, `usage`, `contradiction`, `supersession`, `generic`. A type with no declared role is `generic`, so retrieval is never worse than plain neighbour hops.

## State supersession (pilot D13)

**Defect.** Imported `my` atoms keep their vault `## State` lines, but the contract records history as Events written only by the transition ops, never rewritten, and has agents write no `State` section (the my contract's operational rules, "Events instead of the State section"). So no role could update a dated State line a newer source answers: Acme's 2 Dec line ("neither was opened in the capture") stayed after the 3 Dec capture opened the final Q&A, and the gatekeeper could only warn.

**Design.** An author never writes `## State` on an existing atom. It may *propose* one supersession per atom, only when the item's document positively contradicts or completes a dated State line (ops-spec §4.2a). The proposal is an `update_atom` that patches `## State` alone, keeps every current line and appends one dated line (the section stays append-only; the stale line is answered, not rewritten). The marker lives in the op's `reason`, the only free argument the write layer takes and keeps on the Revision: `state-supersede: doc=<doc_id> line="<superseded line>" — <what changed>`. It is the last op on its atom (in an author group's rev chain, the last op on that atom across the chain: `kb_batch.py assemble` refuses it elsewhere), so dropping it leaves the other ops' revs valid.

| Layer | What it does |
|---|---|
| `kb_validate_ops.py` | `state_write`: any other author write of `## State` on an existing atom. `bad_state_supersede`: marker, doc_id = the file's, State-only patch, superseded line kept, one new dated line not before it, after the atom's `link_document`, last op on the atom, one per atom (marked ops checked for every writer). Lists `state_proposals` in its report. Creates keep their initial State line |
| author agents | When to propose and how; never silently (manifest `notes`) |
| gatekeeper | Always gated (never sampled out). Check `state-supersession`: the quote is current, lines kept, the document positively answers the line, the new line states only what it says, not a transition or a cross-source contradiction in disguise. A failure is `block` |
| kb-ingest Checkpoint 2 | A batch with a proposal never auto-promotes. Each proposal is shown; the operator accepts, drops, or defers it to kb-edit (`<work>/kb-edit-followups.json`). Decisions go in batch.json `state_proposals` |

**Contract.** The contract forbids agents writing State, so an accepted proposal stands on the operator's decision until the contract amendment is granted: request R20 (the my contract's operational rules: allow an operator-accepted State supersession) and R21 (an additive op that appends a `note` Event naming the Event it answers, so `timeline` and `entity_brief`, which read Events, stop showing the stale entry). Without R21 only the section text is answered.

**Rejected alternatives.** Rewriting the stale line in place (breaks append-only history); auto-promoting a passed proposal (the operator asked for every State change to reach a human); kb-edit follow-ups only (the pilot's manual workaround, kept as the "defer" choice: it loses the gatekeeper's check against the newer document).
