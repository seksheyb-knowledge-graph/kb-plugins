---
name: kb-edit
description: "Create, update, retire or delete knowledge-graph atoms, edges, stages and entities in one approved batch."
model: sonnet
---

# kb-edit — manual changes to the knowledge graph

The operator asks for a change in plain words. kb-edit finds what the change touches, plans an op list, shows a dry-run diff, takes the operator's approval and reason, writes everything in **one** staged batch and reports the new revisions. It is the only skill that changes the graph on request rather than from a source. It has no wiki-pipeline equivalent.

Op names and arguments are those of `skills/kb-ingest/references/ops-spec.md` (machine copy `kbapi.OP_REQUIRED`). Every op this skill can emit, with request examples, the diff it produces and what the write layer adds, is in `references/op-catalogue.md`. Read it before planning.

`<kb>` is `Knowledge Base/kb` (`kblib.kb_dir()`). `<scripts>` is `${CLAUDE_PLUGIN_ROOT}/scripts`. MCP tools are the read tools of the server named by the config's required `mcp_server` (`mcp__<name>__*`, `<name>` from the preflight below).

## Preflight: MCP server (first, before anything else)

Follow `${CLAUDE_PLUGIN_ROOT}/references/mcp-preflight.md` before any other step: read the configured server names (`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/kb_paths.py" mcp-server`, one per line; `mcp_server` is one name or an ordered list, required, there is no default), then probe them in order: load `mcp__<candidate>__graph_stats` and call it once; the first that answers is the server name for the whole run. Any failure STOPS this skill: say what the reference says and do nothing else. `<name>` below is that server name; never write a server name yourself.

## Inputs

- The operator's request, in plain words ("mark the Acme SOW task done, Priya sent it on 1 Dec, it's in the call transcript"; "retire the old route-optimisation capability"; "link the Acme MSA to the Acme client").
- Optional `--dry-run`: plan, validate and show the diff, then stop. Nothing is staged for promotion.

## Hard rules

1. **Writes only through `kb_batch.py`.** MCP is read-only: kb-edit never calls an MCP write tool, never sends Cypher, never edits a vault file. The one other write is hard delete, which is not an op and goes through `kb_hard_delete.py` (see "Hard delete").
2. **One batch per request.** A request may hold several ops (a transition and a stage, an update and two edges). They go in one batch, all or nothing. Two unrelated requests in one message are two runs, each with its own diff and approval.
3. **`expected_rev` from planning.** Every `update_atom`, `retire_atom`, `transition_status`, `set_stage`, `mark_contradiction`, tag, citation and stale/ignore op carries the `rev` read with `get_atom` when the plan was made. Several ops on one uid chain it: first op the rev read, each later op the previous value + 1 (ops-spec §3.2). Never guess a rev. `update_edge` carries the **edge's** rev, which API v1 does not return (`neighbours` and `get_atom` give the edge `id` only; request R5): take it from the batch that wrote the edge (the `revisions` row `{uid: <edge id>, op: add_edge, rev: 1}` in its promote record, plus one per `update_edge` since), or, for an older or imported edge (rev 1 unless changed), validate with `expected_rev` 1 and, if step 3 answers `rev_mismatch`, read the live rev from its message (`… current rev N`) and re-plan. `add_edge`, `remove_edge`, `restore_atom`, `attach_facet` and the entity ops carry no `expected_rev`.
4. **A reason is required.** The operator gives the reason with the approval. If none was given, ask for one. Do not write one for them. It becomes the batch reason and, where an op has no reason of its own, the op's reason.
5. **Never write to the vaults.** Imported atoms (`wiki-org:…`, `wiki-my:…` uids) are changed in the graph only. Raw notes are never edited.
6. **Never bulk-delete.** Retire and restore act on atoms the operator names (or confirms one by one from a short list you show). A request to retire by filter ("all dropped tasks older than a year") is refused and pointed to kb-remediate.
7. **Hard delete never rides with anything else.** It runs only on the operator's explicit instruction naming the atom, in its own flow, after retire has been offered.
8. **Library rules hold.** One library per ops file (ops-spec §3.1); vocabulary from that library's manifest. An `update_atom` on an existing atom of several libraries (a shared-document atom, `libraries` of two) is accepted by the write layer, which checks the patch against every library's manifest: file it under one of the atom's libraries, name all of them in the reason, and patch only the field asked for (a dangling `counterpart` on such an atom is kb-remediate's, `kb_worklist.py plan --facet-library`); status, stages and `## State` exist only on categories whose library manifest defines a status enum / stages rule (today: task, client, project in `my`; A33).
9. **No invented values.** An event date, stage date, owner, due date or figure the operator or the evidence does not state is not filled in. Ask.

## Flow

### 1. Identify the targets

Use the MCP read tools to find every item the request touches, and show them to the operator before planning:

- `search(query, libraries, categories?, level)` and `resolve_alias(name, libraries)` to find atoms and entities by name.
- `get_atom(uid)` for fields, sections, `rev`, `retired`, `libraries`, `entity` and `edges` (each with `id`, `type`, `direction` and the other end's `uid`; `include_events: true` for an atom whose status or stages change). `get_section(uid, heading)` for the current text of a section you will replace.
- `neighbours(uid, direction, edge_types?)` for edges and their `id` (no `rev` and no props: R5); `backlinks` / `outlinks` as shortcuts. A retired atom is `not_found` for these: read its edges from `get_atom(uid).edges`.
- `get_entity(eid)` / `facets(eid)` for entity work.
- `get_documents(uid)` for the Documents an atom cites (evidence candidates and their `doc_id`).
- `flags(kind="contradiction")` and `history(uid, limit)` when the request depends on past changes.

Show a short table: uid, title, category, library, rev, retired, and the field or edge in question. If a name matches more than one atom, ask which. If the target is retired, say so: only `restore_atom` applies to it (A29).

### 2. Plan the op list

Work dir: `<kb>/_state/work/edit-<YYYY-MM-DD>-<slug>/`, `<slug>` a short kebab-case name of the request. Write the ops file to `<work>/staging/edit.ops.json` in the ops-spec format:

```json
{"raw_path": null, "doc_id": "<the evidence doc_id, or null>", "library": "<library>",
 "reason": "edit 2026-12-02-acme-sow-done: <operator's reason>", "status": "edited",
 "ops": [ … ], "drops": [], "unbanked": [], "injection_reports": [], "open_questions_logged": false}
```

- Top level per ops-spec §2.1: only `library`, `reason` and `ops` are required; left out, `raw_path` / `doc_id` read as null, `status` as `"edited"`, the lists as `[]`, `open_questions_logged` as false (writing them all is still fine). `raw_path` is always null (an edit has no raw item). `doc_id` is the evidence Document the edit cites, or null. `reason` is required. `status` is always `"edited"` (no raw note; not a ledger status), whether or not an op links `doc_id`.
- A request that touches two libraries gets one file per library, `edit.<library>.ops.json`, in the same staging dir. `kb_batch.py assemble` joins them into the one batch.
- Op order: creates, updates, edges, document links, transitions and stages, contradictions (ops-spec §3.6). A `retire_atom` goes **last**, after the edge work that re-points the atom's incoming edges (see "Retire" below).
- Use the rows of `references/op-catalogue.md`. Do not invent ops or arguments.

### 3. Validate

```
python3 <scripts>/kb_validate_ops.py --kb <kb> --ops <work>/staging/edit.ops.json --library <lib> --writer edit --out <work>/validate.json
```

Run once per ops file (`--out /dev/null` works when you only need the summary line). Exit 0: go on. Exit 1: read `validate.json`, fix the plan (a `rev_mismatch` here means the item changed since you read it: re-read, re-plan; its message ends `expected_rev E, current rev N`) and re-run. Exit 3: the file is empty or unparseable; fix it. Never show a diff of a plan that does not validate.

### 4. Diff and approval

```
python3 <scripts>/kb_diff.py --ops <work>/staging/edit.ops.json --out <work>/diff.md [--atom <uid> …]
```

`update_edge` and `remove_edge` name only the edge `id`, so pass both ends of each such edge as `--atom <uid>` (the diff finds the edge among their neighbours; without them it reports the edge as not found, exit 1). The diff cannot show an edge's current props or rev (R5); it says so.

Show `diff.md` to the operator in full, plus what the write layer will add that the diff cannot show (Events, cascades; the "write layer adds" column of the catalogue). Then ask: approve, change or cancel, and the reason if they have not given one.

- Changes requested: re-plan from step 2, re-validate, show the new diff.
- Cancel: delete nothing in the graph (nothing was staged); leave the work dir for the record.
- `--dry-run`: stop here and say that nothing was written.

### 5. Write

```
python3 <scripts>/kb_batch.py assemble --work <work>
python3 <scripts>/kb_batch.py stage --work <work> --kind edit --reason "<batch reason>"   # exit 1 "another unfinished batch": see below
python3 <scripts>/kb_batch.py validate --work <work> --out <work>/gate-report.json
python3 <scripts>/kb_batch.py promote --work <work>
```

Stop at the first non-zero exit:

- `assemble` exit 1 (`ref_errors`, `rev_chain`): fix the ops files and start again from step 3.
- `stage` exit 1 "another unfinished batch touches the same atoms": refused because another work dir (any session or skill, active in the last 3 days) holds a batch with assembled ops (assembled, staging, staged, validated, promoting) that touches the same atoms, `kb:` uids included (learnings #37, #85; a dir back at authoring after a discard never counts): say which, and wait for it to promote or close; `--allow-overlap` only when the operator confirms that dir is abandoned.
- `validate` exit 1: show the failing ops and gates from `gate-report.json`, then `kb_batch.py discard --work <work>`. Re-plan; the new plan needs a new diff and approval.
- `validate` exit 3: the batch checked nothing. Discard; it is never a pass.
- `promote` exit 1: nothing changed. If the record shows a `RevConflict` (or `rev_mismatch` violations), someone changed an item after you read it: `discard`, re-read the targets with `get_atom` / `neighbours`, re-plan, re-validate and show the **new** diff for approval. Never bump `expected_rev` and retry blindly. Any other rejection: discard and report the report's violations.

### 6. Report

From `kb_batch.py status --work <work>` (the promote result in `batch.json`): the write layer's batch id, the ref → uid map for creates, and each changed item's new rev (`revisions`: `{uid, op, rev}` per revision). A new edge's id is the `uid` of its `add_edge` row; a split's new Entity is the `uid` of its `split_from` row (`get_atom(<moved facet>).entity` says the same). Then call `history(uid, 1)` for each changed atom and show the newest revision's op, actor, reason and diff summary. History is atoms-only (R8): an edge or an Entity change appears only as its `revisions` row, and an atom whose only change was an edge or entity op (`add_edge`, `attach_facet`, `merge_entities`) keeps its rev and history. End with anything the write layer reported but did not change (dependants unblocked by a closed task, parents reported).

## Operation families

### Atoms

- **Create** (`create_atom`): one library, one category from that library's manifest, fields per the contract excerpt (`kb_slice_contract.py --library <lib> --out <work>/excerpt.md` when you need the required fields). `documents` must name at least one existing Document (A24). If the operator's fact has no Document yet (it is only their word), stop: capture it first with kb-capture (or kb-extract for a file), then come back. `ref` is the proposed uid `kb:<category>/<slug>`. A `my` client, project or task may set its initial `status` (and a client its `track`) as fields; later moves are transitions.
- **Update** (`update_atom`): `patch.fields` replaces whole values (lists sent complete); `patch.sections` replaces only the named sections (A12), so read the current text with `get_section` and send old text plus the change. `status`, `status_updated`, `stages`, `stages_inferred`, `category` and `lifecycle: disputed` are never patched; they have their own ops. A category change is a recategorisation: kb-remediate.
- **Retire** (`retire_atom`): the normal delete. The reason says why. The atom keeps its revisions, edges and citations and drops out of default reads (A29). Offer it whenever the operator says "delete".
  - **Re-point first, retire last** (reconciliation gate order; 5a-2 R30). Read the atom's incoming edges from `get_atom(uid).edges` (`direction: in`). For each edge that should survive (a merge into a keeper), `add_edge` the same type from the same source to the keeper; then `remove_edge` the old edge by its `id`; then, as the last op on the atom, `retire_atom`. An edge left pointing into the retired atom from an atom the batch touches fails the write layer's reconciliation gate at validate. Plain retires (nothing to keep) still remove the incoming edges whose source the batch touches.
  - Checked before staging: `kb_validate_ops.py` refuses an edge op after the `retire_atom` (`retire_order`), any op but `restore_atom` on the atom after it (`after_retire`) and an `add_edge` to or from it (`edge_to_retired`); `kb_batch.py assemble` reads the atom's incoming edges and refuses (`ref_errors` kind `incoming_not_removed`, with the edge ids) an incoming edge whose source the batch touches and does not `remove_edge`.
- **Restore** (`restore_atom`): brings a retired atom back. No `expected_rev`.

### Edges

- `add_edge`: `type` from the contract edge vocabulary of the **`from` atom's library** (sales and sd-artefacts: `related_to, derived_from, uses, extends, implements`; my adds `part_of, engaged_with, assigned_to, blocked_by, supersedes`; check `list_edge_types` and the manifest). `props` only `evidence` (the supporting Document's KB-relative raw path or `doc_id`), `since` (a stated date), or `inferred: true` with `rule`.
- `update_edge` (change `since`, `evidence`, `inferred`, `rule`; never the type: a retype is `remove_edge` + `add_edge` in one file) and `remove_edge` take the edge `id` from `get_atom(uid).edges` or `neighbours` (`edge_id`, the write layer's name, is accepted and sent as `id`); never `from`/`type`/`to`, which `kb_validate_ops.py` refuses as `edge_by_id`; `update_edge` also its `rev` (rule 3: not readable, R5). Removing an org atom's last relationship is refused.
- `contradicts` is never added, retyped or removed by hand. A contradiction is `mark_contradiction`.
- my `hub_completeness`: a project `part_of` a client also needs the client's `## Engagements` updated in the same batch.

### Transitions and stages (categories whose library manifest defines them)

- `transition_status` on an atom whose category has a status enum in its library manifest (`enums.status`; today: task, client, project in `my`); `to_status` within that category's enum. `set_stage` on an atom whose category the manifest's `stages_rule` covers (today: client in `my`), key within the atom's `track`. Check with `python3 -c "import sys; sys.path.insert(0,'${CLAUDE_PLUGIN_ROOT}/scripts'); import kblib; print(sorted(kblib.status_categories('<lib>')), sorted(kblib.stage_categories('<lib>')))"`. On any other atom, refuse and say why (A33).
- **Evidence is required**: the `doc_id` of a registered Document in the atom's library that shows the move. Find it with `get_documents` on the atom or the operator's pointer. If the evidence is only the operator's statement, capture it first (kb-capture) so it becomes a Document.
- **Event date comes from the evidence**: the meeting's date, the message's date. Never today's date by default. If the operator does not give it and the evidence does not show it, ask.
- Forward moves need positive evidence; reopening needs later evidence. kb-edit never sets `needs-review`: stale tasks are reported by kb-doctor `--full`; the needs-review sweep is applied only by an explicit operator step, owner to be decided (docs/design.md §12).
- Stage values: a date, `n/a` (the operator says the stage does not apply, or evidence shows it was skipped; the reason says which), or `clear` (later evidence shows it did not happen; the reason says why). A stage never moves status and a status move never sets a stage: closing the call-plan deck task is two ops, the transition and `deck_ready`.
- The write layer sets `status_updated` (a transition), appends the Event (the Event is the record: no `## State` line is written and `updated` is not bumped, A35) and links the evidence. Do not also patch these fields. A status outside the category's enum is refused (`enum`), a key off the client's track is `off-track`, and a sales or sd-artefacts atom is `no-status`.

### Entities

- **Attach a facet** (`attach_facet`): makes an atom a facet of an existing Entity. A facet never changes library: to give an Entity a presence in another library, create a new atom in that library and attach it. Never join another library's atom.
- **Merge** (`merge_entities`): two or more Entities the operator says are one. Show every facet of each (`get_entity`) first. The kept Entity is `keep`, else the one with most facets (a tie: the smallest eid); the others are deleted and their names become aliases.
- **Split** (`split_entity`): `facet_groups` lists the uids for each resulting Entity; every facet goes in exactly one group. Group 0 stays on `eid`; each other group becomes a new Entity named after its most-cited facet's title. **Known defect (request R9):** the new eid is built from that title, and when it equals the eid of an Entity that was merged away or emptied (always so for a facet that once was a singleton Entity, such as one split back out of a merge), validate fails with `gate:revisions` ("entity rev is 1, its latest revision is N"). Nothing is written. Tell the operator it is blocked by R9; the only way around it is to give the leaving facet a different title first (an `update_atom` in a separate batch), which changes the atom's title and needs the operator's say-so.
- Bulk identity cleanup from Session 1's worklists belongs to kb-remediate.

### Contradictions

- **Mark** (`mark_contradiction`): when the operator says two sources disagree. `other_uid_or_doc` is the other atom's uid or the `doc_id` of the document with the other account; `reason` states both accounts. One write sets `lifecycle: disputed` on `uid` only (the other atom is flagged, not disputed; its rev does not move), the CONTRADICTS edge and the Flag. A second mark on a pair with an open contradiction is refused (`duplicate-flag`).
- **Review flags** (`raise_flag`): when the operator wants something on the review list without disputing it (a proof point with no basis, a gap candidate, a doubtful transition). It names atoms and/or documents and changes no atom.
- **Decay** (`mark_stale` / `clear_stale`): a `reference` (sales, sd-artefacts) or `competitor` (my) past its decay window is disputed with `mark_stale` (reason required, `Stale: …`), never with a fake contradiction; one re-verified from a newer dated source leaves `disputed` with `clear_stale`. Both are API v1.1 ops (op catalogue §5).
- **Resolving** a Flag is kb-resolve's job. kb-edit does not emit `resolve_flag`, does not clear a contradiction's `disputed`, and does not delete either account.

### Documents

- **Link** (`link_document`): adds CITES from an atom to an existing, registered Document in the atom's library. Find the `doc_id` with `get_documents` on another atom that cites it, or from the raw file's body hash: `python3 -c "import sys; sys.path.insert(0,'<scripts>'); import kblib; print(kblib.file_body_sha256('<abs path>'))"`. `kb_batch.py validate` fails with `not_found` if it is not registered.
- **Registering** a raw note is kb-extract's or kb-capture's job (`kb_register.py`). kb-edit never emits `register_document` or `record_ledger`.

### Operator-ignore (my: clients, projects, tasks)

Tag or lift per ops-spec §7 (A11): one `set_operator_ignore` op (`ignored`, `date`, `evidence`, `reason`); the write layer writes the tag and the `ignore` Event and cascades a lift to the client's projects and the operator's tasks under them. Tag on the operator's instruction (kb-edit writes as the operator audience; `evidence` may be `[]` with the operator's reason). A tick in the board's ignore column reaches the graph through kb-ingest of the Board Edits note, not kb-edit. Lift needs the evidence the rule lists; if the operator asks to lift without it, say what the rule requires and proceed only on their explicit confirmation, with "operator instruction: …" as the reason. Never patch `tags` for this.

## Hard delete

Hard delete removes an atom and its edges for good, leaving only a tombstone revision (A30). It is not an op and never goes in an ops file or a batch with other changes.

1. Run only when the operator explicitly asks to hard-delete (purge, erase) an atom **they name**. "Delete" alone means retire.
2. Offer retire first, always: say what retire keeps (revisions, citations, restore) and what hard delete loses. Continue only if the operator still wants hard delete.
3. Confirm the exact target: `get_atom(uid)` (title, category, library, rev, retired, entity) and its edges, both directions, from `get_atom(uid).edges` (the atom will usually be retired by step 2, and `backlinks` / `neighbours` raise `not_found` for a retired atom). Show them: every one of these edges goes with the atom, and so does the Entity if this is its last facet.
4. Take the reason, then run `python3 "<scripts>/kb_hard_delete.py" request --uid <uid> --reason "<reason>"` (kbapi → `kbgraph.write.Session` in process; the MCP server has no write tools) and read the token from its summary. Show the token's scope: the one uid it is bound to, single use, 15 minutes, bound to the atom's rev now, the reason it carries. If the atom changes before the confirmation (even a restore), the confirmation is refused and nothing is deleted: re-read, show the target again and request a new token.
5. Ask for the explicit confirmation, worded exactly: **"yes, hard delete <uid>"**. Anything else (a plain "yes", a different uid) is not a confirmation; ask again or stop.
6. Run `python3 "<scripts>/kb_hard_delete.py" confirm --uid <uid> --token <token>`. Report the tombstone revision and the batch id it returns (`tombstone_rev`, `batch_id`; the Batch is kind `hard_delete`, status `applied`), the edges removed and the Entity outcome. `history(uid)` and `get_atom(uid)` now raise `not_found`: the atom is gone and its uid is never reused (a new atom with the same title gets `-2`). The token cannot be used again.
7. One atom per run. A request to hard-delete several atoms is refused (rule 6); do them one at a time, each with its own confirmation.

## What kb-edit does not do

| Request | Use instead |
|---|---|
| Turn raw notes (new or changed) into atoms | kb-ingest |
| Register a raw note, extract a file, capture a session or the operator's statement as evidence | kb-extract, kb-capture |
| Work Session 1's remediation worklists: mixed atoms, retyping RELATED_TO in bulk, confirming inferred merges, recategorising | kb-remediate |
| Resolve a contradiction Flag (`resolve_flag`), clear `disputed` | kb-resolve |
| Answer a question about the graph | kb-query |
| Health report, stale tasks, `needs-review` | kb-doctor `--full` (reports them; the sweep is applied only by an explicit operator step, owner to be decided) |
| Bulk retire or delete by filter | refused; kb-doctor `--full` counts the worklists, kb-remediate works them |
