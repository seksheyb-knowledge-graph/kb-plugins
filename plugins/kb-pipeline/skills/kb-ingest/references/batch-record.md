# Batch record: `batch.json`, the close record, crash safety

Two files record a batch. `<kb>/_state/work/<batch-id>/batch.json` is the working record, written from the batch's first step to its close. `<kb>/_state/batches/<batch-id>.json` is the close record, written once by `kb_batch.py promote`. The graph keeps its own record too: a `(:Batch)` node per write-layer batch, its Revisions, and the FED and LEDGER edges (model §8). This file replaces wiki-pipeline's ledger spec: the ledger is in the graph, not in a file.

## Batch ids

- Run: `b-<YYYY-MM-DD>-<letter>`. One run = one detect manifest. Work dir `<kb>/_state/work/<run-id>/`.
- Sub-batch: `b-<YYYY-MM-DD>-<letter>.<n>`, at most 40 items, in mtime order. Work dir `<kb>/_state/work/<run-id>.<n>/`. Each sub-batch is one write-layer batch when it promotes; its write-layer id is `write_batch_id`.
- The batch `reason` sent to the write layer is `ingest <sub-batch-id>`.

## `batch.json`

One JSON object. Two writers, never at the same time: the orchestrator (kb-ingest) and `kb_batch.py`. Each writer re-reads the file before writing and changes only its own keys; both append to `history`. This file is the one reference for the shape: `kb_batch.py`'s docstring points here. When `kb_batch.py assemble` finds no `batch.json` (kb-edit, kb-remediate, kb-resolve work dirs), it creates one with `batch`, `started_at` and its own keys.

```json
{"batch": "b-2026-12-03-a.1",
 "kind": "sub-batch",
 "run": "b-2026-12-03-a",
 "started_at": "2026-12-03T09:12:40+05:30",
 "stage": "checkpoint-2",
 "reason": "ingest b-2026-12-03-a.1",
 "write_batch_id": "wb-7f3c…",
 "write_kind": "ingest",
 "items": [
   {"id": "i001", "raw_path": "kb/_raw/my/Fireflies Data/2026-12-01 ACME call.md", "library": "my",
    "family": "fireflies", "doc_id": "41ab…07cd", "change": "new", "prev_doc_id": null,
    "route": "author", "complexity": "simple", "ops_file": "staging/i001.ops.json",
    "status": "ingested", "attempts": 1, "note": null},
   {"id": "i002", "raw_path": "kb/_raw/sales/Capability Decks/Generic company overview 2024.pptx.md",
    "library": "sales", "family": "decks", "doc_id": "c07e…99b2", "change": "new", "prev_doc_id": null,
    "route": "drop", "complexity": null, "ops_file": "staging/i002.ops.json",
    "status": "dropped", "attempts": 0, "note": "cover pages only"}],
 "workflow_run_ids": {"triage": "wf_…", "identity": ["wf_…"], "author": ["wf_…", "wf_…"], "gate": "wf_…"},
 "ref_errors": [],
 "rev_chain": [{"uid": "wiki-my:wiki/clients/acme", "items": ["i001", "i007"], "reauthor": "i007"}],
 "validate": {"ok": true, "report": "gate-report.json", "attempts": 1, "checked": 41,
              "failing_items": []},
 "promote": null,
 "history": [
   {"at": "2026-12-03T09:12:40+05:30", "by": "kb-ingest", "stage": "packs", "note": "40 items"},
   {"at": "2026-12-03T09:31:02+05:30", "by": "kb_batch.py", "stage": "staged", "note": "wb-7f3c…"}]}
```

| Key | Writer | Meaning |
|---|---|---|
| `batch` | orchestrator | This record's batch id (run or sub-batch) |
| `kind` | orchestrator | `run` or `sub-batch`. A run record also has `sub_batches: [ids]` and `manifest: "manifest.json"`, and no write-layer keys |
| `run` | orchestrator | The run a sub-batch belongs to |
| `started_at` | orchestrator | ISO time, set once |
| `stage` | both (below) | Where the batch is. One of the values in the next table |
| `reason` | orchestrator; `kb_batch.py stage` | The batch reason passed to `kb_batch.py stage` (stage records the value it was given) |
| `write_batch_id` | `kb_batch.py stage`, `discard`, `assemble` | The write layer's batch id; `null` until staged. `discard` sets it back to `null` and names the old id in its `history` row; the next `stage` writes the new one |
| `write_kind` | `kb_batch.py stage` | The write-layer batch kind it staged with (`--kind`: `ingest` by default; `edit`, `remediate`, `resolve`, `register`). `build_status` reports the last batch per kind; the close record repeats it |
| `staged_at` | `kb_batch.py stage` | ISO time of the last stage |
| `ops_count`, `ops_sha256` | `kb_batch.py assemble` | Op count and sha256 of `batch-ops.json`'s op list. `stage` and `promote` refuse (exit 2) when the file no longer matches: re-assemble |
| `file_errors` | `kb_batch.py assemble` | Per-file local check failures `[{ops_file, item, code, message, index, source}]`; empty when clean |
| `reauthor` | `kb_batch.py assemble` | Every item id to re-author for a `rev_chain` entry, in order: the items outside the first item's author group; for `why: state-supersede-not-last`, every item of the chain |
| `items` | orchestrator (`ops_file` and `status` also by `assemble`, matched on `id`; a file with no row gets a minimal `{id, raw_path, doc_id, library, ops_file, status}` row; the dedupe file never gets one) | One row per item: `id` (kb_detect's), `raw_path` (KB-relative), `library`, `family`, `doc_id`, `change` (`new`, `changed`, `duplicate`), `prev_doc_id`, `route` (`author`, `drop`, `noise`, `vanished`, `duplicate`, `quarantine`, `deferred`), `complexity`, `ops_file` (relative to the work dir), `status` (the ops file's: `ingested`, `dropped`, `duplicate`, `quarantined`; `deferred` while it waits for the next sub-batch), `attempts` (author runs), `note`, `same_body: [{id, raw_path}]` when other raw paths with the identical body were collapsed into this item, and the carry keys (`kb_route.py move --to next`): `carried_to` (on the source row: the sub-batch dir name the item was carried into; its `route` and `status` are `deferred`) and `carried_from` (on the target row: the source dir name; `route: author`, `status: pending`). A carried item arrives with its triage and identity rows, so only the target's non-carried items are triaged |
| `workflow_run_ids` | orchestrator | `triage`, `gate`: one runId; `identity`, `author`: a list (first run, then each retry or follow-up run). Author runs are per author group segment (`<work>/groups.json`, `kb_author_groups.py`); a gate run holds one gatekeeper per gate unit (an author group, small groups packed; 2.2.0, proposal G). A stage cut into chunk scripts (`<stage>-kofN.js`) records one runId per chunk |
| `split` | `kb_batch.py assemble` | `{ops, max_ops, parts}` when the batch is over the write limit (stage `assemble-failed`), else absent or `null` (SKILL.md 7.1) |
| `ref_errors` | `kb_batch.py assemble` | `[{ref, kind: missing|before_create|collision|alias_collision|edge_to_retired|incoming_not_removed, items: [ids]}]`; empty when clean. 2.2.0 (D6) retire order: `edge_to_retired` (another item adds an edge to or from an atom this batch retires; `why`), `incoming_not_removed` (an incoming edge of the retired atom, read with `get_atom`, whose source the batch touches and does not `remove_edge`; `edges: [{id, from, type}]`, `why`); when the graph cannot be reached the retire check is incomplete and the summary says so. `collision`: every item that creates the ref, in order (keep the first). `before_create`: the items that use it before its create, plus `created_by`. `missing`: a `kb:<category>/<slug>` value used but created nowhere in the batch and absent from the graph (when the graph cannot be reached the check is skipped and the summary says `missing_check`) |
| `rev_chain` | `kb_batch.py assemble` | `[{uid, items: [ids in item order], reauthor: <later id>}]`; empty when clean. Items of one author group (`<work>/groups.json`) touching one uid are not a conflict (see `group_chains`). `reauthor` is the first item outside the first item's group; the top-level `reauthor` lists them all. An entry with `why: "points-at-deferred-create"` (`uid` = the ref, `items` = [creator, user]) defers an item whose ops use a ref a re-authored item creates (learning #24). A group chain whose `state-supersede:` op is not the last op on the uid is an entry with `group` and `why: "state-supersede-not-last"`, `reauthor` = the chain's first item |
| `link_only_to_attach` | orchestrator; `kb_lanes.py` | `true` makes `kb_batch.py assemble` route every `link_document` on an atom the file does nothing else to and does not create (a twin or one-pager citing a shared atom) to `attach-ops.json` (same as `--link-only-to-attach`). Absent or `false` (2.2.0, D2): such a link goes to `attach-ops.json` only when items of two or more author groups touch that uid and no other item of its own group changes it; otherwise it stays in the write batch. Lane sub-batches set it |
| `link_only_routed` | `kb_batch.py assemble` | `[{item, uid, doc_id, why: cross-group|flag}]`: the `link_document` ops moved to `attach-ops.json` (`flag`: by `link_only_to_attach`; `cross-group`: the 2.2.0 default rule); `[]` when none |
| `promote_rank` | `kb_route.py partition --apply` | On a lane's run record: its place in `lanes.json` `promote_order` (lanes holding hub-changing items first; 2.2.0, A5). The promoter promotes lanes in that order |
| `lane`, `parent_run` | `kb_lanes.py` (`kb_route.py partition --apply`) | `lane`: the lane id (`L01`) on a lane's run record and its sub-batch records; `parent_run`: on a lane's run record, the run it was cut from. A lane run's sub-batches are `<run>-L01.<n>`; one promoter promotes them all |
| `possible_duplicates` | `kb_batch.py assemble` | `[{refs: [two meeting refs], items, date, shared: [edge targets both link]}]`: new meetings of two items with one library and date that share an edge target (learning #38). Never fails the assemble |
| `near_duplicates` | `kb_batch.py assemble` | 2.2.0 (D1): `[{refs, items, categories, why: same-name|contained|token-overlap, names, against: batch|graph}]`: two `create_atom`s of one library from different items (`against: batch`), or a create and a live atom found by `search` or `--live-titles` (`against: graph`; the second item is `null`), whose title or an alias read as one subject. A pair with exactly one party category (client, person, organisation, competitor) is not reported. Report only, never fails the assemble; shown at Checkpoint 2. When the graph cannot be read the summary says `near_duplicate_check: "…skipped…"` |
| `type_proposals` | `kb_batch.py assemble` | `[{item, proposed_type, nearest, section, example, why}]`, the batch's `propose_type` ops; `[]` when none |
| `group_chains` | `kb_batch.py assemble` | `[{uid, items: [ids in item order], group: <gid>}]`: planned rev chains inside one author group (one author wrote them in item order); the write layer checks the chained revs at validate. Quarantining or re-authoring an earlier item of a chain re-authors the later ones |
| `validate` | `kb_batch.py validate` | `null` until a validate ran. `{ok, report, attempts, checked, failing_items: [ids]}` (`report` relative to the work dir; `failing_items` mapped through `atom-map.json`: an op index to the row whose `ops` range holds it, else a uid to the row whose `refs_or_uids` holds it), plus `at`, `op_violations`, `gate_failures`, `warnings` (count of the report's `warnings`: API v1.1 report-only gates and op warnings, never failing) and `warning_items`. `attempts` counts validate runs and survives discard and re-assemble; assemble clears the rest Ingest batches also have `context: {contracts, targets}`: hashes of each library's contract and of each edge target, which the review compares |
| `promote` | `kb_batch.py promote` | `null` until a promote ran. Success: `{status: "promoted", at, created: {ref: uid}, revisions: [{uid, rev, op}], revision_count, unblocked, flags: {flag ref: flag id}, disputes: {flag ref: {uid, disputed_uid, moved_to_private_side, flag_id, edge_id}}, counts}` (the write layer's result, A27; `flags` maps each `mark_contradiction` `ref` to the Flag it opened; `disputes` says which atom it actually disputed: on contract 2.0 a contradiction between libraries goes on the more private atom, so `disputed_uid` may differ from the op's `uid`, with `moved_to_private_side: true`). Success also carries `close_record` (its path). Rejection: `{status: "rejected", at, error: "RevConflict"|"BatchRejected", message, rev_conflicts: [{index, uid, expected_rev, current_rev, item}], report}` (`report` = `promote-report.json`). While the call runs: `{status: "promoting", at}`. A promote recovered after a crash: `{status: "promoted", recovered: true, created: {ref: uid}, revisions: [], revision_count: null, …}`; `created` is **rebuilt** from the graph (each `create_atom` ref mapped to its uid), not empty. Refs that could not be mapped set `created_unknown: true` and `created_missing: [refs]` (also on the close record), with a warning on stderr and in the summary: map those refs by hand (`kb_attach.py remap --from-work` reports them as `created_unknown`) before using them. Assemble resets it to `null` |
| `state_proposals` | orchestrator | Checkpoint 2's decision on each State supersession proposal (pilot D13, ops-spec §4.2a): `[{item, uid, index, superseded_line, new_line, doc_id, gate: pass|block, decision: accepted|dropped|deferred, at}]`; absent or `[]` when the batch carries none. A batch with any entry never auto-promoted |
| `history` | both | Append-only list of `{at, by, stage, note}`, one per stage change, retry, discard or operator decision (`assemble --discard-staged` writes a discard row before its own). A carry writes one `{at, by: "kb_route.py", stage, event: "carry", item, from, to: "next", into, superseded, note}` row per carried item on the source, and one plain row on the target and on the run record. `kb_batch.py` writes one row per subcommand run (refusals included), `by: "kb_batch.py"`, `stage` = the stage after it, plus `subcommand`, `from` (stage before) and `exit` |

### `stage` values

| Value | Set by | Meaning |
|---|---|---|
| `detect` | orchestrator | Run: preflight passed, `kb_detect.py` running or done |
| `register` | orchestrator | Run: notes registered as Documents, sub-batches cut. The run manifest is now the only record of what this run ingests: never re-detect an open run |
| `packs` | orchestrator | Sub-batch: manifest written, `kb_neighbourhoods.py` running or done |
| `triage` | orchestrator | Workflows #1a, #1b and the pre-pass and merge |
| `checkpoint-1` | orchestrator | Waiting for, or holding, the operator's approval of the plan |
| `authoring` | orchestrator | Approved; Workflow #2, the orchestrator's own ledger files and the whole-batch re-check |
| `assembled` | `kb_batch.py assemble` | `batch-ops.json` and `atom-map.json` written with no `ref_errors` and no `rev_chain` |
| `assemble-failed` | `kb_batch.py assemble` | Written, but with `file_errors`, `ref_errors` or `rev_chain`; `stage` refuses it. Fix the named items and re-assemble |
| `staging` | `kb_batch.py stage` | Crash state: set just before `stage_batch`. Found on resume, the write layer may hold an orphan staged batch (check `build_status`); `stage` again or `discard` |
| `staged` | `kb_batch.py stage` | Staged on the write layer as `write_batch_id`; nothing visible in the graph |
| `validated` | `kb_batch.py validate` | The write layer's per-write and batch gates passed |
| `validated-failed` | `kb_batch.py validate` | The gates failed; `validate.failing_items` go back to their authors, then discard and re-assemble |
| `reviewing` | `kb_batch.py release` | Off the write layer during its review (7.4–7.5): nothing is staged and other batches can load. The reviewed ops are in `review-ledger.json`. Load it with assemble, stage, validate and promote |
| `checkpoint-2` | orchestrator | Gatekeeper verdicts in; auto-promote or the operator's decision |
| `promoting` | `kb_batch.py promote` | Crash state: set just before `promote_batch`. A re-run of promote asks the write layer: still staged → promote again; revisions or ledger rows carry `write_batch_id` → recorded as promoted (`promote.recovered`); neither → `promote-unknown` |
| `promoted` | `kb_batch.py promote` | The one transaction committed; the close record is written |
| `promote-unknown` | `kb_batch.py promote` | The write layer shows the batch neither staged nor promoted. STOP: assemble, stage and discard refuse; check `build_status` and history by hand |
| `closed` | orchestrator | Summary written (into the close record's `summary`). Sub-batch done; a run is `closed` when all its sub-batches are |

A discard (`kb_batch.py discard`) sets `write_batch_id` to `null`, appends a `history` row naming the discarded id, and returns `stage` to `authoring` (`kb_batch.py` writes `authoring` only here) so the next step is a re-assemble. It refuses a promoted, `promoting` or `promote-unknown` batch; from an orchestrator stage before `authoring` it changes no stage.

Transitions `kb_batch.py` allows (anything else exits 2 and changes nothing but `history`): `assemble` from any stage except `promoted`/`closed` and a batch held on the write layer (`staging`, `promoting`, `promote-unknown`, or `staged`/`validated`/`validated-failed`/`checkpoint-2` with a `write_batch_id`; with `--discard-staged` it discards those four first and reports `discarded: {write_batch_id, stage}`, the crash stages still refuse); `stage` from `assembled` or `staging` (a no-op when already staged); `validate` from `staged`, `validated`, `validated-failed` or `checkpoint-2`; `release` from `validated` or `checkpoint-2` with `validate.ok` (to `reviewing`; a no-op when already there); `promote` from `validated` or `checkpoint-2` with `validate.ok` and, for an ingest batch, a review of every atom as it now is, or from `promoting`/`promote-unknown` (recovery), and a no-op once promoted. A rejected promote leaves the batch staged at `validated-failed`.

## Other files in a work dir

| File | Written by |
|---|---|
| `manifest.json` | `kb_detect.py` (run); the orchestrator (a sub-batch's chunk, same shape); `kb_dedupe.py` rewrites the run manifest; `kb_neighbourhoods.py` adds `pack_path`; `kb_route.py move --to next` appends a carried item's row to the target's manifest with `carried_from: <source dir name>` and `pack_path` re-pointed |
| `register.json`, `preflight.json`, `excerpts/` | run dir: `kb_register.py`, `kb_doctor.py`, `kb_slice_contract.py` |
| `lanes.json`, `cost.json`, `cost.md` | run dir: `kb_route.py partition` (parallel mode; 2.2.0 adds `hubs`, `promote_order`, `moved`, `hub_min_families` and per lane `hub_items`, `hub`, `moved_in`); `kb_ingest_cost.py --out/--markdown` at the end of the run |
| `packs/<id>.json`, `packs/alias-table.json` | `kb_neighbourhoods.py` |
| `triaged.json`, `identity-prepass.json`, `identity-results.json`, `identity-retry-ask.json`, `identities.json` | `kb_wf_script.py save` (the workflow returns: `triaged.json` `{triaged, lost}`, `identity-results.json` `{identities}`), `kb_identity_prepass.py`. An identity row carries `carried {from, ref, server_uid, new_proposal}` when `kb_route.py move --to next` carried its item and the Entity its source creates; `commit --override` adds `override {source: human, from, from_eid, from_uid}` to a row it rewrites. 2.2.0: prepass rows may carry `via: carried-new | carried` with `carried_from` (a carried item's settled row, never asked again) and, after `commit`, `via: override` (an override that settled a name merge left unresolved); `identity-prepass.json` lists `cache_reask: [{library, name, cached}]` |
| `author-overrides.json` | `kb_identity_prepass.py overrides` (2.2.0, B3): `{author_overrides: [{item, op, library, category, ref, title, eid, verdict_was, verdict_name}]}`, author creates of an identity category and `attach_facet`s no approved identities row covers |
| `persons/persons.json`, `persons/wf/persons-<k>.js`, `persons/person-subtypes.json`, `persons/persons-edit-<lib>.ops.json` | run dir: `kb_person_prep.py prep`, `script`, `save`, `edit` (2.2.0, B6, the person pre-pass) |
| `<file>.bak` | `kb_promote_tools.py`, `kb_fix_mechanical.py`, `kb_precheck.py --write` (2.2.0): a one-time copy of an ops file or `groups.json` before its first rewrite; never overwritten |
| `staging/<id>.ops.json` | authors; the orchestrator for drops, noise, vanished-only and quarantines |
| `staging/dedupe.ops.json` | `kb_dedupe.py` (first sub-batch only; written after registration, assembled last) |
| `validate/<id>.json` | `kb_validate_ops.py` |
| `rejected/<id>.ops.json`, `deferred/<id>.ops.json`, `superseded/<id>.ops.json` | `rejected/`: a quarantined item's last failing file. `superseded/`: the file `kb_route.py` moves aside on a re-route **and on a carry** (`move --to next` puts a carried item's old ops here, not in `deferred/`). `deferred/`: a rev-chain item's file moved aside by hand before the carry existed |
| `batch-ops.json`, `atom-map.json`, `attach-ops.json` | `kb_batch.py assemble` (`attach-ops.json`: `{batch, assembled_at, entries: [append_lines / link_document op + item, doc_id, library, raw_path]}`, ops-spec §4.28) |
| `gate-report.json` | `kb_batch.py validate` |
| `gatekeeper.json`, `diff/<id>.md` | `kb_wf_script.py save gate` (Workflow #3 return: `{verdicts, sampled, skipped, unreturned}`; a verdict may have `omissions: [{id, ruling, note}]`); `kb_diff.py` |
| `review-snapshot.json`, `review-ledger.json`, `review-report.json` | `kb_wf_script.py gate` (what the gatekeeper is about to read); `kb_wf_script.py save gate` (each atom's reviewed ops with its verdict; `kb_route.py move --keep-ops` takes them along); `kb_review.py` and a refused promote (what still needs a review) |
| `word-check.json` | `kb_word_check.py` run by hand; the gate rows carry the same omissions |
| `fix/<id>.json`, `fix/retry.json`, `kb-edit-followups.json` | `kb_fixpass.py build`; `kb_precheck.py --write` merges its `coordinator` block notes into `fix/retry.json` (kept, never duplicated) (`kb-edit-followups.json`: `defer` findings and, since the 2026-12-05 wave, `{kind: "warn", uid, item, check, what, evidence, suggestion}` rows for pass verdicts' warns) |

`atom-map.json`: `[{item, raw_path, doc_id, library, status, refs_or_uids: [...], attach_uids: [...], ops_file, ops: [start, end]}]`, one row per ops file in assembled order (the dedupe file is one row per `record_ledger` op, `item: "dedupe"`). `item` is the ops file's stem; `ops` is the half-open range of its ops in `batch-ops.json`; `refs_or_uids` the refs, uids and edge ids its ops change, hubs it appends to included (the gatekeeper audits them); `attach_uids` the hubs whose ops went to `attach-ops.json`.

**The attach work dir** `<kb>/_state/work/<batch>-attach/` is written by `kb_attach.py build` and then carried by `kb_batch.py stage|validate|promote` like any batch: `batch.json` (with `parent_batch`, `kind: "attach"`, `unresolved: [{uid, items, why}]`), `batch-ops.json`, `atom-map.json` (one row per hub: `item` = its first item, `items`, `ops_file: "attach-ops.json"`). Its close record is `<kb>/_state/batches/<batch>-attach.json`. The orchestrator sets its `stage: closed` with the sub-batch's.

## Close record: `<kb>/_state/batches/<batch-id>.json`

Written by `kb_batch.py promote` on success, from `batch.json`, `atom-map.json` (`items`, with each ref mapped through `created`) and the write layer's result. `counts` is computed from `batch-ops.json`. A promote recovered after a crash also has `recovered: true`, empty `revisions`, `created` rebuilt from the graph, and `created_unknown: true` with `created_missing` when some refs could not be mapped. Never rewritten, except that the orchestrator adds `summary` once at step 10.

```json
{"batch": "b-2026-12-03-a.1",
 "run": "b-2026-12-03-a",
 "write_batch_id": "wb-7f3c…",
 "write_kind": "ingest",
 "reason": "ingest b-2026-12-03-a.1",
 "promoted_at": "2026-12-03T09:48:11+05:30",
 "counts": {"ops": 212, "atoms_created": 23, "atoms_updated": 31, "edges_added": 58,
            "documents_linked": 40, "transitions": 6, "stages": 4, "contradictions": 1,
            "ledger_rows": {"dropped": 3, "duplicate": 2, "quarantined": 1}},
 "created": {"kb:task/acme-pricing-options-for-phase-2": "kb:task/acme-pricing-options-for-phase-2"},
 "revisions": [{"uid": "wiki-my:wiki/clients/acme", "rev": 8, "op": "update_atom"}],
 "revision_count": 96,
 "unblocked": [],
 "items": [{"id": "i001", "raw_path": "…", "doc_id": "…", "library": "my", "status": "ingested",
            "uids": ["kb:task/acme-pricing-options-for-phase-2", "wiki-my:wiki/clients/acme"]}],
 "summary": {"quarantined": [{"id": "i019", "reason": "…"}], "deferred": ["i007"],
             "new_entities": [{"eid": "ent:client/…", "uid": "kb:client/…"}],
             "superseded": ["…"], "undermined": ["…"], "disputes_open": ["…"],
             "gatekeeper": {"sampled": 54, "total": 54, "skipped": [], "warn": 2},
             "vanished": [], "empty": []}}
```

`revision_count` is the length of the write layer's `revisions` list: every applied op bumps a rev, so it is the number of Revisions the batch wrote.

## Crash-safety protocol

1. **Nothing reaches the graph before promote.** Authors write ops files under `<work>/staging/`; `kb_validate_ops.py` checks them locally; `kb_batch.py stage` and `validate` hold the batch on the write layer, invisible to every read. The one earlier write of a run is `kb_register.py`'s Document registration, which is its own small batch and creates no atom.
2. **Promote is one transaction.** Every op of the sub-batch commits, or none does. There is no partly promoted batch to repair, so there is no per-item resume at promote.
3. **A re-run of promote after success is a no-op.** `kb_batch.py promote` reads `batch.json` first: when `promote.status` is `promoted` (or the write layer reports `write_batch_id` already promoted), it changes nothing and exits 0. After a crash at any stage it is always safe to run again.
4. **A stale `expected_rev` rejects the whole batch.** If another batch promoted after this one was validated, the write layer re-validates at promote and refuses the whole batch (`RevConflict`); nothing changes and the batch stays staged. The orchestrator re-plans the affected items: their authors re-read the revs and rewrite their ops files, then `discard` → `assemble` → `stage` → `validate` → gatekeeper on the re-authored items → Checkpoint 2 → `promote`.
5. **A staged batch is never left behind.** On resume, a `batch.json` with a `write_batch_id` and a `stage` before `promoted` is offered for promote or discard (SKILL.md step 1). `kb_doctor.py` reports unfinished work dirs.
6. **The run manifest is authoritative once notes are registered.** Registration makes new and changed notes look unchanged to `kb_detect.py`, so an open run is resumed from its recorded manifest and sub-batch manifests, never re-detected.
7. **Workflow resume is separate from graph resume.** Agent work resumes from the recorded runIds (`resumeFromRunId`); graph state needs no resume beyond rules 3–5.
