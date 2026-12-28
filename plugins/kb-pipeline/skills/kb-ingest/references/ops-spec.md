# Ops file spec

This is the authoritative spec of the ops file. It expands `docs/design.md` §5. Agents never write to the knowledge graph. An author (or kb-edit, kb-remediate, kb-resolve) writes **one ops file per raw item**, and `kb_batch.py` joins every ops file of a sub-batch into one `stage_batch(ops, reason)` call on kb-graph's write layer: stage → validate → promote, all or nothing.

Op names are those of kb-graph API v1's write registry (`kb-graph/docs/api.md` §3.2, frozen at tag `api-v1`), in the plugin's argument names: `kb_batch.py` passes `ops` through unchanged and `kbapi.py` translates them to API v1 (`from`/`to` → `from_uid`/`to_uid`, `id` → `edge_id`, `other_uid_or_doc` → `other`, a `ref` → `{"$ref": i}`, an `add_edge` from a ref folded into its `create_atom`'s inline `edges`; module docstring of `scripts/kbapi.py`). **[A#]** marks the row of `references/kbapi-assumptions.md` that records the behaviour; W3 confirmed or changed every row against API v1.

## 1. Location and naming

- Path: `<work>/staging/<item-id>.ops.json`, where `<work>` = `<kb>/_state/work/<batch-id>/` and `<item-id>` is the id `kb_detect.py` gave the item. The orchestrator passes the exact path in the prompt. An agent writes that one file and nothing else.
- UTF-8 JSON, one object, no comments. A retry overwrites the same file.
- A file that exists but fails `kb_validate_ops.py` is never assembled. The orchestrator retries the author or quarantines the item.

## 2. Top-level fields

| Field | Type | Required | Meaning |
|---|---|---|---|
| `raw_path` | string | yes | The raw note, **Knowledge-Base-relative** (`kb/_raw/my/Fireflies Data/2026-12-01 ACME call.md`, or a `wiki-*/_raw/…` path for an item registered in place) |
| `doc_id` | string | yes | sha256 of the raw note's body (model §2). It is the id of the Document the note is registered as. `kb_register.py` registers the note before ingest, so the Document already exists |
| `library` | one of the graph's libraries (`kblib.libraries()`, from kb-graph `config/libraries.yaml`; today `sales` \| `sd-artefacts` \| `my`) | yes | The raw note's library, from its path. **Single-library rule (§3).** |
| `reason` | string | yes | The batch reason, as the prompt gives it (`ingest b-2026-12-03-a.1`). It is the default `reason` of every op that does not set its own |
| `status` | enum `ingested` \| `dropped` \| `duplicate` \| `quarantined` (\| `edited`, non-ingest files only, §2.1) | yes | What happened to the item. `ingested` needs at least one op that links `doc_id` (a `create_atom` listing it in `documents`, or a `link_document`). The other three need exactly one `record_ledger` op and no other op |
| `ops` | array of op objects | yes | In order. A later op may refer to an atom an earlier op creates by its `ref` (§5) |
| `drops` | array of `{reason}` | yes (may be empty) | Material the author read and chose not to bank, one entry per reason (hard exclusion, below floor, prospect only, …) |
| `unbanked` | array of string | yes (may be empty) | Fragments below a category floor, each a one-line note of what and why. Kept for the batch summary; never written to the graph |
| `injection_reports` | array of string | yes (may be empty) | Instruction-shaped text found in the raw note, quoted, one entry per occurrence |
| `open_questions_logged` | boolean | yes | True when the author wrote an `## Open questions` / `## Open Questions` entry in any atom of this file |

Nothing else is allowed at the top level. `kb_validate_ops.py` rejects unknown keys.

### 2.1 Files with no raw note: kb-edit, kb-remediate, kb-resolve

The same ten keys, with these values (`kb_validate_ops.py --writer edit|remediate|resolve` enforces them). Only `library`, `reason` and `ops` are required here: the write layer never sees the envelope of a file with no raw note, so a missing `raw_path` / `doc_id` is read as `null`, `status` as `"edited"`, `drops` / `unbanked` / `injection_reports` as `[]` and `open_questions_logged` as `false` (`kb_validate_ops.py` and `kb_batch.py assemble` fill them; kb-pipeline 2.2.0, D5). An ingest file (`--writer author`, or any file citing a raw note) still needs all ten:

| Field | Value |
|---|---|
| `raw_path` | `null`. There is no raw item behind the file |
| `doc_id` | `null`, or the `doc_id` of the evidence Document the file's ops cite (a registered Document of the file's library) |
| `library` | The one library the file writes (§3.1). A change touching two libraries is two files |
| `reason` | Required, non-empty: the skill's batch reason plus the operator's reason (`edit 2026-12-02-acme-sow-done: …`). The default `reason` of every op |
| `status` | `"edited"`: the file comes from no raw note. A file status only, never a ledger status: no `record_ledger` op goes in such a file, and `ingested`/`dropped`/`duplicate`/`quarantined` are refused for these writers. `--writer author` refuses `edited` |
| `ops` | The ops, per §4's "Who emits it" |
| `drops`, `unbanked`, `injection_reports` | `[]` unless the skill has something to report |
| `open_questions_logged` | `true` only when an op wrote an `## Open questions` entry |

The ingest rule that `ingested` needs an op linking `doc_id` does not apply to `edited`.

## 3. Rules that apply to every file

1. **Single library.** Every `create_atom.library` equals the file's `library`. Every `uid` an `update_atom`, `retire_atom`, `restore_atom`, `link_document`, `transition_status`, `set_stage`, `mark_contradiction` or `attach_facet` names must be an atom whose `libraries` is exactly `[<library>]` (read with `get_atom` at planning time), or a `ref` created in this batch. A `create_atom` in another library is refused by `kb_validate_ops.py`; an op on an existing atom of another library, or one that would make an atom cite documents from two libraries, is refused by the write layer at `kb_batch.py validate`. Where the subject already has a facet in another library, the author creates a **new facet** in this library and attaches it to that Entity (`attach_facet`). It never joins the other library's atom.
2. **`expected_rev`** is required on every op in `kbapi.EXPECTED_REV_OPS`: `update_atom`, `retire_atom`, `update_edge`, `transition_status`, `set_stage`, `set_stale`, `set_operator_ignore`, `link_document`, `unlink_document`, `mark_contradiction`, `add_tags`, `remove_tags` (one exception: a `link_document` on a hub the same file `append_lines` to, which the attach pass revs, §4.28). It is the `rev` the author read with `get_atom` (or `neighbours`, for an edge) **while planning this file**. That is wiki-pipeline's sha guard. When one file has several ops on the same uid, the first carries the rev read and each later one carries the previous value + 1: every op that revises the atom bumps its `rev` by one; `add_edge` (an edge revision) and `attach_facet` (entity revisions) do not, and a patch that changes nothing writes no revision. **[A4]** A `ref` created in this file starts at rev 1. Two ops files in one sub-batch that touch the same uid are reported by `kb_batch.py assemble` as a `rev_chain` conflict; the orchestrator re-runs the later item against the promoted graph. The author never guesses a rev it did not read.
3. **Library-scoped vocabulary.** `category`, field names, enum values, section headings, edge types and stage keys come from the manifest of the file's library, through the contract excerpt the prompt supplies. The excerpt is authoritative over this spec on business rules.
4. **No invented values.** A date, a figure or a name that the source does not state is absent, never filled in. That covers `event_date`, stage values, `due`, `owner` and outcome figures.
5. **Hard delete is not an op.** It is the two-step `request_hard_delete(uid, reason)` → token → `confirm_hard_delete(uid, token)` flow, run by kb-edit on the operator's explicit word. No ops file can contain it, and no agent can run it.
6. Op order: creates first, then updates, edges, document links, transitions and stages, then contradictions. `record_ledger` stands alone.

## 4. Ops

Every op is a JSON object with `"op": "<name>"` and the arguments below. Every op may carry `reason` (string); when absent, `kb_batch.py` uses the file's `reason`. Who emits it says which writer may put the op in a file; `kb_validate_ops.py` checks it by the `--writer` it is run with.

| # | Op | Arguments | Who emits it |
|---|---|---|---|
| 4.1 | `create_atom` | `ref`, `library`, `category`, `fields`, `sections`, `documents`, `edges?`, `archive_reasons?` | authors, kb-edit, kb-remediate |
| 4.2 | `update_atom` | `uid`, `expected_rev`, `patch` | authors, kb-edit, kb-remediate, kb-resolve |
| 4.3 | `retire_atom` | `uid`, `expected_rev` | kb-edit, kb-remediate, kb-resolve |
| 4.4 | `restore_atom` | `uid` | kb-edit, kb-resolve |
| 4.5 | `add_edge` | `from`, `type`, `to`, `props?` | authors, kb-edit, kb-remediate |
| 4.6 | `update_edge` | `id`, `expected_rev`, `patch` | kb-edit, kb-remediate |
| 4.7 | `remove_edge` | `id` | authors (closing a task, §4.9), kb-edit, kb-remediate |
| 4.8 | `transition_status` | `uid`, `expected_rev`, `to_status`, `event_date`, `evidence` | authors (libraries whose manifest defines a status enum), kb-edit, kb-resolve |
| 4.9 | `set_stage` | `uid`, `expected_rev`, `key`, `value`, `evidence`, `event_date?` | authors (libraries whose manifest defines a stages rule), kb-edit |
| 4.10 | `merge_entities` | `eids` | kb-edit, kb-remediate, kb-resolve (a `merge` decision) |
| 4.11 | `split_entity` | `eid`, `facet_groups` | kb-edit, kb-remediate |
| 4.12 | `attach_facet` | `uid`, `eid` | authors, kb-edit, kb-remediate, kb-resolve (a `merge` decision) |
| 4.13 | `register_document` | `raw_path`, `library` | `kb_register.py` only |
| 4.14 | `link_document` | `uid`, `doc_id`, `expected_rev`, `archive_reason?` | authors, kb-edit, kb-remediate, kb-resolve (`supersede`, `merge`) |
| 4.15 | `mark_contradiction` | `uid`, `expected_rev`, `other_uid_or_doc`, `evidence?`, `ref?` (a flag ref, §5) | authors, kb-edit, kb-resolve |
| 4.16 | `resolve_flag` | `flag_id` (a Flag id, or a flag ref opened earlier in the file), `decision`, `note` (required from kb-resolve) | kb-resolve only |
| 4.17 | `record_ledger` | `doc_id`, `library`, `status`, `reason`, `raw_path?`, `duplicate_of?` | authors, the ingest orchestrator [A5] |
| 4.18 | `set_stale` | `uid`, `expected_rev`, `stale`, `date`, `evidence` | authors (libraries whose manifest has a `stale_rule`), kb-edit |
| 4.19 | `set_operator_ignore` | `uid`, `expected_rev`, `ignored`, `date`, `evidence` | authors (tagging only from a Board Edits `ignore=true` line; lifting on evidence), kb-edit [A11] |
| 4.20 | `add_tags` / `remove_tags` | `uid`, `expected_rev`, `tags` | authors, kb-edit, kb-remediate |
| 4.21 | `unlink_document` | `uid`, `doc_id`, `expected_rev` | kb-edit, kb-remediate |
| 4.22 | `rename_entity` / `set_entity_aliases` | `eid`, `name` / `eid`, `add`, `remove` (`expected_rev?`) | kb-edit, kb-remediate |
| 4.23 | `rename_tag` | `old`, `new` | kb-edit, kb-remediate |
| 4.24 | `needs_review_sweep` | `today`, `days?`, `dry_run?` | an explicit operator step through an edit file (`--writer edit`); kb-doctor `--full` only reports (owner to be decided, docs/design.md §12) |
| 4.25 | `raise_flag` | `kind`, `text`, `atoms?`, `documents?`, `ref?` (a flag ref, §5) | authors (the contract's review entries), kb-edit, kb-resolve |
| 4.26 | `mark_stale` | `uid`, `expected_rev`, `reason` (required: it is the `lifecycle_reason`), `as_of?` | kb-edit, kb-resolve |
| 4.27 | `clear_stale` | `uid`, `expected_rev`, `evidence`, `valid_as_of` | kb-edit, kb-resolve (a decayed reference re-verified) |
| 4.28 | `append_lines` (plugin-local, never sent) | `uid`, `sections`, `event_date`, `sources?` | authors |
| 4.29 | `add_event` | `uid`, `date`, `text`, `done_by`, `evidence`, `event_reason?`, `kind?` (default `activity`; the stage-change form is `kind: "stage_change"` with `stage` and `from_stage?`) | authors (§4.29: only where the contract has Events, only on a source-stated date), kb-edit (atlas v2) |
| 4.30 | `add_outcome` | `uid`, `metric`, `value`, `standing`, `document`, `quote` | authors (one op per record, on an atom another document may already hold), kb-edit, kb-remediate (atlas v2) |
| 4.31 | `propose_type` | `proposed_type`, `nearest`, `why`, `example`, `section`, `documents`, `atoms?`, `ref?` (a flag ref, §5) | authors, kb-edit (only where the manifest has a `type_recogniser` rule) |

kb-edit (`--writer edit`) emits every op in `skills/kb-edit/references/op-catalogue.md`: all of the above except `register_document`, `resolve_flag` (kb-resolve only) and `record_ledger` (ingest only). `kb_validate_ops.OP_WRITERS` is the table. §4.25–§4.27 are kb-graph API v1.1 round 2 (`docs/api.md` §9.8); who emits them follows the contract's `rules/<library>/operational.md` "Flags and the review log" (decision D2: the ingest raises review entries as Flags) and "Contradictions and supersession" (D3: a decay op; the `decay_sweep` gate only reports, so no author marks an atom stale on its own reading).

### 4.1 `create_atom`

Session 1: `create_atom(library, category, fields, sections, edges?, documents, reason)` → uid, rev.

```json
{"op": "create_atom", "ref": "kb:case-study/acme-logistics-route-optimisation",
 "library": "sales", "category": "case-study",
 "fields": {"title": "…", "summary": "…", "aliases": ["…"], "tags": ["…"], "…": "…"},
 "sections": [["## Summary", "… ^[extracted]"], ["## Client", "…"]],
 "documents": ["<doc_id>"]}
```

- `ref`: the **proposed uid**, `kb:<category>/<slug>`. The slug is the kebab-case title, ASCII, at most 80 characters. API v1 makes the uid from the title (`kb:<category>/<slugify(title)>`, `-2`, `-3` … on collision) and never reads the ref: it is the batch-local name later ops use, and `kb_batch.py` records the mapping ref → uid from the promote result in `batch.json`. **[A3, A24]** For an identity-category atom, the slug comes from the identity verdict's `new_proposal.proposed_uid`.
- `library`: the file's library (§3.1).
- `category`: a key of the library manifest's `categories`.
- `fields`: the frontmatter fields the library's `required_fields`, `conditional_fields` and `category_extras` require, plus any optional ones the source supports. **Always set, unless the library's `forbidden_fields` lists them:** `tags` (at least one), `tier` (default `supporting`), `provenance`, `base_confidence`, `lifecycle` + `lifecycle_changed`, `created`, `updated`. The write layer refuses a missing one (`required-field: <name>`). **[A36]** Field mapping into the graph:
  - Never sent (the write layer owns them): `uid`, `origin`, `rev`, `libraries`, `cited_libraries`, `mixed`, `retired`, `created_at`, `updated_at`, `expires_on`.
  - `relationships` is never sent. Edges are `add_edge` ops.
  - `counterpart` is never sent on a create. The Entity join it expressed is an `attach_facet` op. kb-remediate (to settle an entity-review item) and kb-resolve (to clear a dead counterpart, or set the right uid, in the batch that ends the dispute it kept alive: pilot D17) alone may patch an existing atom's `counterpart` (`update_atom`, `null` or a uid).
  - `category` is an argument, not a field. The H1 is not sent; it is rendered from `title`.
  - `provenance` (sales, sd-artefacts) is sent as the contract's map `{extracted, inferred, ambiguous}` summing to 1.00. The write layer flattens it to `provenance_*`. my forbids the map: do not send it there.
  - `aliases`: a library whose `required_fields` lists it (sales, sd-artefacts) needs at least one, on every category: the write layer refuses an empty list (`required-field: aliases`; found by `tests/live/test_ingest_e2e.py`). A case study or capability takes a short name the source uses for it.
  - `sources` is sent in the contract's form (sales and sd-artefacts: the raw note's basename; my: the raw path relative to its raw root, without `.md`). It is a citation hint; the CITES edge from `documents` is the real link.
  - `status` (categories whose library manifest has a status enum), the `track`, `stages` (categories its `stages_rule` covers) and `stale` (its `stale_rule`) are set here **only on a new atom**; today that is task, client, project in `my`. `kb_validate_ops.py` refuses them elsewhere. On an existing atom they change only through `transition_status` and `set_stage` (§4.8, §4.9). `stages` holds evidenced keys only and is `{}` when none.
- `sections` (required): an ordered list of `[heading, text]` pairs, headings written in full (`## Summary`). The graph stores headings without `## `; `kbapi` adds it back on read. Order follows the manifest's `standard_sections` for the category. Text keeps the contract's inline provenance markers verbatim. No placeholder sections: a section the source gives nothing for is left out.
- `documents`: `[<doc_id>]`, the file's `doc_id`. It creates CITES and the ledger's FED edge for this batch. **[A5]**
- `edges`: API v1 allows edges inline (`{type, to, props?}`). Authors leave it out and write `add_edge` ops instead, so the gatekeeper and `kb_diff.py` see one shape; `kbapi.py` folds every `add_edge` whose `from` is this ref into this create's inline `edges` (unless its target is a ref created later), because API v1 validates the new atom together with its relationships: a sales or sd-artefacts atom is refused without at least one (`required-field: relationships`). Its target must already exist or be created earlier in the batch. **[A24]**
- Entity: the new atom becomes a singleton Entity (`ent:<kind>/<slug>`). To make it a facet of an existing Entity (identity resolution `existing`), follow it with `attach_facet {uid: <ref>, eid}` in the same file. The write layer deletes the emptied singleton in the same transaction (tombstone `emptied`). **[A34]**
- The whole atom is validated against its library manifest (required fields, enums, section floors, identity gate, a task's `owner` naming a person atom); `lifecycle: disputed` is refused on create.

- `fields.outcomes` (contract 2.0 `outcome_records.categories`, field `outcome_records.atom_field`): a list of `{metric, value, standing: measured|claimed|expected, document: <this file's doc_id>, quote}`, one per quantified result, **on a `create_atom` only**. An atom that already exists gets each record from this item through an `add_outcome` op (§4.30), not through `update_atom` `fields.outcomes` (`kb_validate_ops.py` refuses it from an author: `outcomes_on_update`). Prices, rates, rate cards, contract values, payment milestones and payment terms are never records.
- `fields.assertion` on `case-study`: `contracted` | `delivered`. Pursuits carry none; `stage` on a pursuit only when the source states it.
- `fields.subtype` from the contract's `subtypes` (closed lists; report-only check). Partnership programme tier is `fields.partner_tier`; `tier` stays core | supporting | peripheral.

### 4.2 `update_atom`

Session 1: `update_atom(uid, expected_rev, patch, reason)`.

```json
{"op": "update_atom", "uid": "wiki-org:projects/successive/clients/acme-logistics", "expected_rev": 3,
 "patch": {"fields": {"updated": "2026-12-02"},
           "sections": {"## Engagements": "<full new text of the section>"}}}
```

- `uid`: an existing atom of this library, or a `ref` from this batch.
- `patch` keys (API v1): `fields`, `sections`, `section_order`, `add_tags`, `remove_tags`, `add_documents`, `remove_documents`. The op's own `documents` argument is kept as an alias of `patch.add_documents`.
- `patch.fields`: a map field → new value. A value replaces the old one whole; a list (`aliases`) is sent complete, not as a delta. `null` removes an optional field. `tags` is refused here (`patch`): use `patch.add_tags` / `patch.remove_tags` or the tag ops (§4.20). `category`, `status`, `status_updated`, `stages`, `stages_inferred`, `stale`, `stale_since` (`use-transition`), `lifecycle` into or out of `disputed`, and every write-layer field (§4.1) are refused here: they have their own ops. Authors may not patch `title`. The write layer blocks only on violations the edit introduces; violations the atom already had come back as `pre-existing:` warnings (`strict: true` blocks on them too).
- `patch.sections`: a map heading → full new text. **Only the named sections are replaced**; every other section is left as it is. `null` removes the section. A heading the atom does not have is added at its place in the manifest's standard order (after the last section when it has none). **[A12]** Because the text replaces the section, the author reads the current text with `get_section(uid, heading)` first and sends the old text plus its change. That is how an append-only section such as `## Timeline` grows: old lines unchanged, new dated line at the end. `## State` is the exception: an author never patches it on an existing atom (the contract's "Events instead of the State section"; `kb_validate_ops.py`: `state_write`), except as a State supersession proposal (§4.2a).
- An update that adds the item's raw note as a source also needs `link_document` (§4.14), and the `sources` field patched with the new entry. Authors do not use `patch.add_documents` (or the op's `documents`): API v1 adds CITES there without the FED ledger row (request R11), so the note would never count as ingested; `kb_validate_ops.py --writer author` refuses it (`use_link_document`).
- A same-source revision (the revision analyst's `supersede`) is an `update_atom` with `updated` bumped (never `created`) and a `## Source Revisions` / log entry where the excerpt asks for one. It is not a contradiction.

### 4.2a State supersession proposal (pilot D13)

The contract writes an atom's history as Events (the my contract's operational rules, "Events instead of the State section": transition ops only, prior Events never rewritten, agents never write a `State` section). Imported atoms still carry their vault `## State` lines, so a dated line can go stale when a newer document answers it: Acme's 2 Dec line "neither was opened in the capture and their contents are not recorded" once the 3 Dec capture opened the final Q&A. An author may **propose** one supersession of such a line. It is never promoted on its own: the gatekeeper checks it against the newer document, and Checkpoint 2 lists every proposal for the operator to accept, drop or defer to kb-edit (SKILL §8). The contract amendment that lets an accepted proposal stand is requested (kb-graph's API requests, R20); until it is granted an accepted proposal is the operator's own decision on the record, never the ingest's.

```json
{"op": "update_atom", "uid": "wiki-my:wiki/projects/city-of-loveland-cms-rfp", "expected_rev": 3,
 "patch": {"sections": {"## State": "- 2026-12-01 — Proposal uploaded; no submission is evidenced.\n- 2026-12-02 — Addendum 4 extends the date to Dec 17. Neither attachment was opened in the capture and their contents are not recorded.\n- 2026-12-03 — The 3 Dec capture of the US RFPs space opened the final Q&A (Solicitation 2026-070, first ~3 pages; answers recorded under Scope). Addendum 4 is still unopened. Supersedes the 2026-12-02 line on the Q&A."}},
 "reason": "state-supersede: doc=67d48f70be4b71f2b6a854d00dbc2257ed7ab599affb4bdcf62475ca6a906a1c line=\"2026-12-02 — Addendum 4 extends the date to Dec 17. Neither attachment was opened in the capture\" — the 3 Dec capture opened the final Q&A; Addendum 4 still unopened"}
```

- **When.** Only when this item's document **positively contradicts or completes** a dated `## State` line of an existing atom the item already updates: the line says something was not opened, not recorded, not decided, not answered or pending, and this document shows it opened, recorded, decided or answered; or the line states what this same source thread now states otherwise. Never on silence, a date passing, or the author's inference. Not for a status or stage move (§4.8, §4.9: their Event is the record). Not for a different source giving another account of the same event (§4.15, a contradiction).
- **Shape.** One `update_atom` whose `patch` is `sections: {"## State": <text>}` and nothing else (no `fields`, no other section, no `documents`). `<text>` = the current section (`get_section(uid, "## State")`) **unchanged**, plus **one** new dated line at the end: `- <date the document states> — <what it shows>. Supersedes the <date> line on <what>.` The section stays append-only; the stale line is kept and answered, never rewritten. The new line follows the library's provenance rule (in `my`, unmarked = stated outright; `^[inferred]` for a reading).
- **Marker.** `reason` = `state-supersede: doc=<the file's doc_id> line="<the superseded line, verbatim from its date through at least its first clause>" — <what changed, one line>`. The write layer keeps the reason on the Revision, so the proposal stays auditable after promote. `expected_rev` = the atom's rev after the file's earlier ops on it.
- **Place.** After the item's `link_document` on that atom (the atom cites the newer document first), and as the **last op on that atom** in the file, so dropping it at Checkpoint 2 leaves every other op's `expected_rev` valid. At most one per atom per file.
- **Never silently.** The author names each proposal in its manifest `notes` (`state-supersede proposed on <uid>`). `kb_validate_ops.py` lists the proposals it finds in its report (`state_proposals`) and refuses a marked op that breaks a rule above (`bad_state_supersede`) or any other author write of `## State` on an existing atom (`state_write`). A new atom's initial `## State` line (`create_atom`, where the manifest's floors or standard sections want one) is not a supersession and is not affected.

### 4.3 `retire_atom` / 4.4 `restore_atom`

`retire_atom(uid, expected_rev, reason)`, `restore_atom(uid, reason)`. Retirement is the delete. It keeps the atom and its revisions, hides it from default reads, and is undone by `restore_atom`. Authors never retire: content that vanished from a source is reported by the revision analyst, and the operator decides.

### 4.5 `add_edge`

Session 1: `add_edge(from, type, to, props?, reason)`.

```json
{"op": "add_edge", "from": "kb:case-study/acme-logistics-route-optimisation", "type": "<a type of the excerpt's vocabulary>",
 "to": "kb:organisation/acme-logistics",
 "props": {"evidence": "\"We delivered route optimisation for Acme Logistics\""}}
```

- `from`: an atom of this file's library (existing, or a `ref`). `to`: an atom of this library or of a MORE SHAREABLE library (contract 2.0 `edge_rules.cross_library: down_only`; the order is `edge_rules.library_order`, most private first), the target Entity's atom in this library when there is one. Never an atom of a more private library (`up_edge`). `mark_contradiction` across libraries only between two atoms of one Entity, stored on the more private side. The `reconciliation` batch gate fails an edge whose target resolves to nothing. (Replaces P8, contract 2.0.)
- `type`: one of the excerpt's "Edge vocabulary v2" types (the manifest's `edge_types`; the write layer stores UPPER_SNAKE), inside its allowed pairs (`edge_semantics`, blocking; an end `category:subtype` needs that subtype), written ONCE from the type's from-end (a note stated from the other end is the type's inverse reading). The last-resort type only with `props.rule: "proposed:<verb>"`.
- `props`: `evidence` (required on every edge, ontology v2 atom rule 9): a verbatim quote of this note in double quotes (8+ characters), or for a structural edge the section, `§<heading or table>` (optionally `: "<row>"`), with `inferred: true`. A raw path, doc id or file name alone is not evidence any more. `since` (a date the source states); `rule` as above; plus the type's own properties from the contract's `edge_properties` (`role`, `from`, `until`) when the source states them. Nothing else.
- No edge to a name identity resolution refused (`social-proof`, `prospect`, `prime-vendor`, `no-working-relationship`, `non-entity`). Re-point it at the real atom or leave it out.
- `contradicts` is never added by hand. It comes from `mark_contradiction`.
- my `hub_completeness`: a new project `part_of` a client needs the client's `## Engagements` to list it (an `update_atom` on that section). Contract 2.0 writes no reciprocal edge (`reciprocal_edge_required: false`): inverses are read, never written.

### 4.6 `update_edge` / 4.7 `remove_edge`

`update_edge(id, expected_rev, patch, reason)`, `remove_edge(id, reason)`. `id` is the edge's uuid as `neighbours` returns it. `patch` holds `since`, `evidence`, `inferred`, `rule` (`null` removes); the type and the ends never change, so a retype is `remove_edge` + `add_edge`. A CONTRADICTS edge is removed only with a reason starting `resolve:`; removing the last relationship of an atom whose manifest requires one is refused. Authors emit only one `remove_edge`: when a task closes (`done` or `dropped`), the `blocked_by` edges **into** it are removed (`transitions_cascade`), API v1 does that inside `transition_status` (the result's `removed_blocked_by` and `unblocked`), so the author emits none. **[A35]** The dependants are reported in the manifest notes, never moved.

- A retype is still `remove_edge` + `add_edge`; a `remediate` or `edit` writer's evidence may stay a `doc_id`: the validator warns, not blocks, for non-author writers.

### 4.8 `transition_status` (categories with a status enum in their library manifest)

Session 1: `transition_status(uid, expected_rev, to_status, event_date, evidence, reason)`.

```json
{"op": "transition_status", "uid": "wiki-my:wiki/tasks/acme-share-revised-sow", "expected_rev": 5,
 "to_status": "done", "event_date": "2026-12-01", "evidence": "<doc_id>",
 "reason": "Owner shared the revised SOW in the call (transcript 14:32)."}
```

- Categories whose library manifest has a status enum (`enums.status`; `kblib.status_categories(<lib>)`; today `client`, `project`, `task` in `my`). `to_status` must be in that category's enum.
- `event_date`: the date the evidence shows the move happened (a message's date, the meeting's date). **Never** the ingest date, never a date guessed from silence. If the source shows the move but not its date, there is no transition; the author writes an `## Open questions` entry instead.
- `evidence`: the `doc_id` of the document showing it (or a list of doc_ids), normally the file's `doc_id`. It must be stored in every library of the atom. Only the operator audience may move a status with a reason and no document (kb-edit on the operator's word).
- `reason`: a one-line account of the evidence. It becomes the `status` Event's text (A35); no `## State` line is written.
- Evidence rules, from the my manifest's `transitions` (the excerpt is authoritative): a forward move needs positive evidence (the owner states it, the counterparty acknowledges it, or the deliverable appears). Silence, the conversation moving on, a passed `due`, someone's assumption, or a Fireflies "completed" action item never close a task. Reopening needs later evidence. A genuine conflict between sources is a contradiction (§4.15), not a transition. `needs-review` is never set by an author: kb-doctor `--full` reports stale tasks, and the needs-review sweep is applied only by an explicit operator step, owner to be decided (docs/design.md §12).
- **[A35]** The write layer does what the manifest's `on_move` lists in the same write: set `status`, set `status_updated` = `event_date`, write the `status` Event (with the reason as its text), link `evidence` (CITES, but no FED ledger row: R11). Live (W4): it does **not** bump `updated` and writes no `## State` line; the Event is the record. `event_date` may not be after today or before the current `status_updated`. The author does **not** patch `status_updated` for the same move. An ingest file still links its `doc_id` to the atom with a `link_document` placed **before** the transition (§4.14); `updated`, where the excerpt wants it, goes in an `update_atom` of the same file. An author writes no `## State` line for the move (the Event is the record; a stale State line the move answers is a §4.2a proposal).

### 4.9 `set_stage` (categories covered by their library manifest's `stages_rule`; today clients in `my`)

Session 1: `set_stage(uid, expected_rev, key, date|n/a|clear, evidence)`. The third argument is named `value` here.

```json
{"op": "set_stage", "uid": "wiki-my:wiki/clients/acme", "expected_rev": 7,
 "key": "meeting_held", "value": "2026-12-01", "evidence": "<doc_id>",
 "reason": "Discovery call held with Acme's CTO (Fireflies transcript)."}
```

- `key`: a stage key of the client's `track` (sales: `intro … negotiation`; rfp: `rfp_received … award`). An off-track key is rejected.
- `value`: `YYYY-MM-DD` = the **event date** (the day the meeting was held, the day the proposal went out), or `n/a` (the operator says it does not apply, or evidence shows it was skipped), or `clear` (later evidence shows it did not happen, e.g. a cancelled meeting; `reason` says why). `n/a` and `clear` need `event_date` (the date of the evidence); for a date, `event_date` may be left out (it equals `value`).
- Stages move forward on evidence only. An evidenced date replaces an inferred one (the key leaves `stages_inferred`). Setting or clearing a stage never changes `status`: a status change is its own `transition_status`.
- Never invent a stage date. A meeting that the source shows was scheduled but gives no held date gets `meeting_scheduled`, not `meeting_held`.
- The call-plan deck task: closing it also sets `deck_ready` (my manifest `call_plan_deck_task`). That is two ops, the transition and the stage.
- **[A35]** as in §4.8: the write layer writes the `stage` Event naming the stage and evidence and cites the evidence (no FED row, no `updated` bump, no `## State` line: R11, W4); the file links its `doc_id` with a `link_document` before it. kb-graph defect (request R4): `set_stage` fails with `bad-arg` on a stage key no client has reached yet on that graph.

### 4.10 `merge_entities` / 4.11 `split_entity`

`merge_entities(eids, reason)`, `split_entity(eid, facet_groups, reason)`. `facet_groups` is a list of uid lists, one per resulting Entity. kb-edit and kb-remediate (kb-resolve may also `merge_entities` on a `merge` decision, §4.16); an author that thinks two Entities are one says so in `notes`.

### 4.12 `attach_facet`

Session 1: `attach_facet(uid, eid, reason)`.

```json
{"op": "attach_facet", "uid": "kb:client/acme-logistics", "eid": "ent:client/acme-logistics"}
```

Makes the atom a facet of an existing Entity. Authors emit it after a `create_atom` whose subject identity resolution found as `existing`, including an Entity that has **no facet in this library yet**: that is exactly the case where a new facet is created here and attached. It replaces `counterpart:`. **[A34]**

### 4.5a P7: report-only batch gates (API v1.1 §9.8)

Every staged batch also runs two report-only gates. They never fail a batch; `kb_batch.py validate` lists them in `gate-report.json` `gates` and their findings in `warnings`, and the orchestrator shows them before promote (Checkpoint 2):

| Gate | Warning `kind` | When | What the author does |
|---|---|---|---|
| `counterpart_join` | `counterpart-join` | an sd-artefacts `client` / `case-study` created in the batch shares a normalised title or alias with a live sales atom of the same category in a different Entity | follow the identity verdict: a subject `existing` in sales gets `attach_facet` to that Entity (§4.12); a different subject with the same name needs a distinguishing title |
| `recycled_outcome` | `recycled-outcome` | an sd-artefacts atom created or updated in the batch has, under an Outcome / Impact heading, a figure the manifest's quantified-outcome pattern matches that also appears in a sales atom of the same Entity | state the artefact's own measured result, or mark the figure `^[ambiguous]` and say where it came from; never copy the sales claim as the artefact's |

A warning is not a violation: the batch may promote with it, and the operator decides at Checkpoint 2.

### 4.5b Proposed and provisional edges (governed emergence, atlas v2)

When no declared edge type fits a relation the note states, the author writes the library's last-resort type (the contract's `edge_rules`, the type whose role is `generic`) with `props.rule = "<proposed prefix><verb>"` (contract `edge_rules.related_to_rule_prefix`, today `proposed:`; the verb lower_snake, the author's own word for the relation) and `props.evidence` holding the verbatim quote (in double quotes, optionally `§<section>: "…"`). Authors never write the provisional prefix and never invent a type; `kb_validate_ops.py` checks both.

kb-ingest step 7.5 (`kb_rulings.py apply`) rewrites these edges by the relation arbiter's ruling before the batch promotes: a `map` sets `type` to the ruled type and drops `rule` (swapping `from` and `to` when the ruling says `flip`, and only when the new `from` is still an atom of the file's library); a `create` sets `rule` to `<provisional prefix><type>` (contract `edge_rules.provisional_rule_prefix`, today `provisional:`); `hold` and `unsure` leave the edge as written. An `unsure` ruling also appends one `raise_flag` of kind `ontology-review` (§4.25) to the first item carrying it. A proposed edge inside `create_atom`'s inline `edges` is not rewritten: authors write proposed edges as separate `add_edge` ops. At the end of a library `kb_emergent_type.py` retypes every `provisional:<type>` edge to `<type>` (`remove_edge` + `add_edge`, §4.6) once the type is in the contract.

### 4.13 `register_document`

`register_document(raw_path, library)`. Emitted only by `kb_register.py`, before ingest, so every raw note an author sees already has a Document. Authors never emit it. A changed body at a known raw path becomes a new Document joined by VERSION_OF. **[A6]**

### 4.14 `link_document`

Session 1: `link_document(uid, doc_id)`.

```json
{"op": "link_document", "uid": "wiki-my:wiki/clients/acme", "doc_id": "<doc_id>", "expected_rev": 7}
```

Adds CITES from an existing atom to this item's Document, and the ledger's FED edge for this batch; bumps the atom's rev. The Document must be stored in every library of the atom; an already cited one is refused (`already-cited`). **[A5]** Since API v1.1 (§9.8, D6) `link_document` runs the library's mechanical path exclusions on the Document's raw paths, as `create_atom` always did: a document under an excluded path is refused (`exclusion`). A document under an **archive** path (sd-artefacts `/Archive/`, `/1_Archive/`) is accepted only with `archive_reason`, one line naming the content the current version dropped (`{"op": "link_document", …, "archive_reason": "The current deck dropped the pilot's cost table."}`); on `create_atom` the same is `archive_reasons: {"<doc_id>": "<reason>"}`. A reason on a document with no archive path, or a blank or multi-line one, is `archive-reason`. Cite an archived version only for the content the current one lacks; everything else cites the current version. A **shared-body Document** (registration collapsed byte-identical live and archived copies into one Document, so its `raw_paths` list both) is refused today when ANY of its paths is excluded; the exclusion should apply only when ALL are (server request, kb-pipeline 2.2.0 D8). Until the write layer changes, cite such a Document with `archive_reason` saying it is a shared-body duplicate cited for the live copy (`"Shared-body duplicate of the live deck; nothing dropped, cited for the live copy."`). Required for every existing atom the file changes with this item's content, transitions and stages included, and placed before any op that cites the same document as `evidence` (§4.8): it is the only op on an existing atom that writes FED, which is what makes kb_detect count the note as ingested and the revision analyst see the atom among `ledger_atoms` (R11). The atom must be in the file's library (§3.1).

### 4.15 `mark_contradiction`

Session 1: `mark_contradiction(uid, other_uid_or_doc, reason)`.

```json
{"op": "mark_contradiction", "uid": "wiki-org:projects/successive/case-studies/acme-route-optimisation",
 "expected_rev": 4, "other_uid_or_doc": "kb:case-study/acme-logistics-route-optimisation",
 "evidence": "<this file's doc_id>",
 "reason": "Earlier atom reports 18% fuel saving; the new deck reports 12% for the same rollout."}
```

`reason` is required here (it becomes `lifecycle_reason`; `kbapi` passes the file's reason when the op has none) and carries the one-line account of the conflict. `evidence` (optional) goes on the Flag and is **document ids, never text**: a `doc_id` or a list of them, the document carrying this side's account; an author gives exactly the file's `doc_id`. The write layer reads each value as a Document, so a sentence there is refused (`permission_denied`, "cannot write: document …"); `kb_validate_ops.py` refuses it first as `bad_evidence` (and `foreign_document` for an author naming another document). An open contradiction on the same pair is refused. One write does everything the manifest's `contradiction_procedure.all_together` lists: `lifecycle: disputed`, `lifecycle_reason` = `reason`, a CONTRADICTS edge to the other atom (or the document carrying the other account) and a `(:Flag {kind:'contradiction'})`. Use it when **two different sources** disagree on a fact. A source correcting its own earlier version is supersession (§4.2), not a contradiction. The author never resolves the dispute and never deletes either account; kb-resolve does that with `resolve_flag`. An atom that is already `disputed` keeps its dispute: an update does not clear it. Marking an atom already `disputed` keeps its `lifecycle_reason` (the new Flag carries the op's reason), reuses an existing CONTRADICTS edge from it to the other atom, and still writes a revision (rev +1). When no open contradiction Flag has the atom as subject (an imported dispute), the write layer ADOPTS it (API v1.1, R17 done): the Flag's prior lifecycle is the atom's last non-disputed one, and a reused edge no Flag recorded becomes the Flag's, so a later `retract` restores the lifecycle and removes that edge. kb-resolve uses exactly this to give a flagless imported dispute its Flag, with a flag `ref` (§5) so `resolve_flag` can follow in the same file. A stale reference is never marked this way: that is `mark_stale` (§4.26).

### 4.16 `resolve_flag`

`resolve_flag(flag_id, decision, note)`. kb-resolve only. `flag_id` is an open Flag's id, or the flag `ref` of a `mark_contradiction` earlier in the same file (§5). `decision` ∈ `retract` (removes the CONTRADICTS edge the flag made and restores the prior lifecycle unless another dispute keeps it), `keep_disputed`, `supersede`, `merge`. `note` is required from kb-resolve: a non-empty sentence saying what was decided and why (`kb_validate_ops.py --writer resolve` refuses a missing or blank one, `missing_note`; API v1 alone would fill it from the op's or batch's reason). Nothing is deleted. **[A10]**

Follow-up ops in the same file, only those `--writer resolve` may emit and the write layer accepts (full change sets: `skills/kb-resolve/references/decisions.md`):

- `supersede`: `link_document` of the later version's Document on the earlier atom (FED, §4.14), then `update_atom` rewriting it from the later version. The atom stays `disputed` and the CONTRADICTS edge stays: only `retract` clears them (kb-graph request **R14**, `close_dispute`).
- `merge`: `link_document` of the folded atom's Documents and `update_atom` (aliases, facts) on the keeper; `merge_entities` (or `attach_facet`) to join the two Entities. Not `retire_atom` on the folded atom: the `reconciliation` gate refuses it while the flag's CONTRADICTS edge points at it ("the target is retired", **R14**); it is retired later through kb-edit once R14 lands. Not `add_edge`: kb-resolve emits no edge.

### 4.17 `record_ledger`

API v1's op (§3.2). It records a raw note that produced no atom, as `(:Document)-[:LEDGER {status, reason, batch, at, actor, raw_path?, duplicate_of?}]->(:Library)` (append-only: the latest row is the current outcome). The Document must exist and be stored in `library`. **[A5]**

```json
{"op": "record_ledger", "doc_id": "<doc_id>", "library": "sales",
 "status": "dropped", "reason": "Unsigned first-call pitch deck to a prospect; no atom-worthy content."}
```

- `status`: `dropped` | `duplicate` | `quarantined` | `superseded`, equal to the file's `status` (`ingested` is refused: it is recorded by citing the document).
- `duplicate_of`: the `doc_id` of the note this one duplicates (an existing Document), required when `status` is `duplicate`.
- It is the only op in its file. A note that produced atoms is recorded by its CITES/FED links, never by `record_ledger`.
- Quarantine is normally recorded by the orchestrator (an author that failed its retries writes no usable file). An author records `quarantined` itself only when the note is unreadable or wholly instruction-shaped.

### 4.18 `set_stale` / 4.19 `set_operator_ignore`

`set_stale(uid, expected_rev, stale, date, evidence)`: a client's `stale` flag (`stale_since = date`) or its clearing; a `stale` Event; never by a timer; clearing on evidence needs activity dated after `stale_since`. Never changes status.

`set_operator_ignore(uid, expected_rev, ignored, date, evidence)`: §7. An author tags (`ignored: true`) only when its item is a Board Edits note of the board sync and that note has an `ignore=true` line for the uid; any other source is refused (`operator_only`), and a mismatched uid, date or evidence is `board_ignore` (§6, §7).

### 4.20 `add_tags` / `remove_tags`

`{"op": "add_tags", "uid": "<uid>", "expected_rev": 3, "tags": ["fintech"]}`. Tags already present (or absent) are skipped with a warning; nothing new writes no revision. `patch.add_tags` / `patch.remove_tags` on an `update_atom` do the same inside that op.

### 4.21–4.24

`unlink_document(uid, doc_id, expected_rev)` (refuses the last citation), `rename_entity(eid, name)`, `set_entity_aliases(eid, add, remove)`, `rename_tag(old, new)` and `needs_review_sweep(today, days?, dry_run?)` are API v1's ops as `kb-graph/docs/api.md` §3.2 states them; no author emits them.

### 4.25 `raise_flag`

API v1.1: `raise_flag(kind, text, reason, atoms?, documents?)`.

```json
{"op": "raise_flag", "kind": "unbanked-proof-point", "text": "The deck claims a 30% cut in planning time for Acme with no measured basis; not banked.",
 "atoms": ["kb:case-study/acme-logistics-route-optimisation"], "documents": ["<doc_id>"]}
```

Opens a review Flag (`status: open`) on the atoms and documents it names; changes no atom and writes no revision. `kind` is one of `kbapi.REVIEW_FLAG_KINDS`: `ontology-review` (only from kb-ingest step 7.5, §4.5b: a relation the arbiter could not rule on; the server must list the kind), `state-transition` and `possible-involvement` (my: a transition the author was not confident about, weak evidence that kept `operator-ignore`, an unresolved speaker), `quarantine`, `gap-candidate`, `unbanked-proof-point` (sales, sd-artefacts: material that fits no category or is below a floor, a problem with no solution, a proof point not banked). A conflict between two sources is never a review flag: that is `mark_contradiction` (`kind: contradiction` is refused). At least one atom or document; an author names only the file's own `doc_id` (`foreign_document`); `atoms` may hold a `ref` created earlier in the file. `text` says what the reviewer must look at, in one line. An identical open flag (same kind, text, atoms and documents) is refused (`duplicate-flag`). The audit and kb-resolve list them with `flags(kind)` and close them with `resolve_flag` (any decision; nothing changes on the atoms). The contract's interim rule (`review:<kind>: <line>` in the batch reason, or `record_ledger(status="quarantined", reason="<kind>: …")` for a note that produced nothing else) is replaced by this op; a note that produced nothing else is still recorded with `record_ledger` (§4.17), and its review entry, if any, is a separate `raise_flag` on its document in the orchestrator's file.

### 4.26 `mark_stale`

API v1.1: `mark_stale(uid, expected_rev, reason, as_of?)`.

```json
{"op": "mark_stale", "uid": "wiki-org:projects/successive/references/gartner-hype-cycle-2024", "expected_rev": 3,
 "reason": "valid_as_of 2024-07-01 exceeds fast-decay window."}
```

Disputes an atom for **decay**: `lifecycle: disputed`, `lifecycle_reason: "Stale: <reason>"` (kept as given when it already starts `Stale:`), no CONTRADICTS edge, no Flag; rev +1. Only for a category with decay windows in every library of the atom (today sales / sd-artefacts `reference`, my `competitor`; `no-decay-rule` otherwise), only when the atom is past `expires_on` as of `as_of` (default today; `not-expired` unless the operator audience, which gets a warning), never on an atom already disputed (`already-disputed`). `reason` is required on the op and never defaults to the file's reason. It replaces the contract's interim `mark_contradiction(uid, other=<own source doc_id>, reason="Stale: …")`.

### 4.27 `clear_stale`

API v1.1 (R17): `clear_stale(uid, expected_rev, evidence, valid_as_of, reason)`.

```json
{"op": "clear_stale", "uid": "wiki-org:projects/successive/references/gartner-hype-cycle-2024", "expected_rev": 4,
 "evidence": ["<doc_id>"], "valid_as_of": "2026-11-20", "reason": "Re-verified against the 2026 edition."}
```

The inverse of `mark_stale`: re-verifies a decayed atom from newer evidence. Only for an atom disputed for decay alone (its `lifecycle_reason` meets the manifest's stale exception, no CONTRADICTS edge from it, no open contradiction Flag on it; `not-stale` otherwise: resolve the contradiction instead). `evidence`: one or more documents stored in every library of the atom, each dated (the latest `YYYY-MM-DD` in its raw path) on or after the new `valid_as_of` (`evidence-date`). `valid_as_of`: not after today, after the current one (`not-newer`), and the recomputed `expires_on` not already past (`still-expired`). Sets `valid_as_of`, `expires_on`, `lifecycle: verified`, removes `lifecycle_reason`, cites the evidence (CITES + FED); rev +1.

### 4.28 `append_lines` (plugin-local; the attach pass)

```json
{"op": "link_document", "uid": "kb:project/mi-ontology-pilot", "doc_id": "<doc_id>"},
{"op": "append_lines", "uid": "kb:project/mi-ontology-pilot", "event_date": "2026-12-04",
 "sections": {"## Timeline": ["- 2026-12-04 — Ontology review moved to Friday; MI to share the taxonomy first."]},
 "sources": ["GoogChat Data/MI ontology space"]}
```

The way an item adds to a **hub**: an existing atom (or a sibling item's new ref) that it only adds dated lines, a source and its citation to, and does not otherwise change. Typical: a client, project or workstream's `## Timeline`, a log or observed-activity section, `sources`. It is never sent to the write layer. `kb_batch.py assemble` moves it, with the item's `link_document` on the same atom, out of the write batch into `<work>/attach-ops.json`, so two items adding to one hub are never a `rev_chain`. After the sub-batch promotes, `kb_attach.py build` reads the atom live and applies every item's lines in event-date order as one write batch of its own (`<batch>-attach`): a `link_document` per item not yet cited, then one `update_atom` with the merged sections and `sources`. A line already in the section is skipped, and a dated line goes in date order among the existing ones (learning #39; wiki-ingest's attacher did the same).

- `sections`: heading → list of **new** lines only, each one line (`- YYYY-MM-DD — …` for a dated section). Never the old text, never `## State` (`state_write`).
- `event_date`: the date the source gives for the lines (`YYYY-MM-DD`); it orders the hub's lines and moves `updated` forward.
- `sources` (optional): entries to add to the atom's `sources` field, in the contract's form.
- **On a hub the item appends to, the item writes only `link_document` (no `expected_rev` needed: the attach pass sets it) and one `append_lines`** (`append_mixed`, `append_twice`, `append_needs_link`). Any other change to that atom (a rewritten section, a field, a transition, a stage, a tag, a State proposal) means the item writes the atom the ordinary way: `update_atom` with `get_section` text and every op with `expected_rev`, and then that atom is in the write batch, where two items on it are a rev chain as before.
- Never on an atom the same file creates (`append_own_create`): write its sections in the `create_atom`.
- A sibling item's new ref is fine as the `uid` (the attach pass maps it to the promoted uid): this is how an item that only points at a new Entity adds to it (learning #33).
- The gatekeeper audits appended lines like any other text (the hub is in the item's `refs_or_uids`).
- **Link-only touches** (kb-pipeline 2.2.0, D2): a `link_document` on an atom the file does nothing else to and does not create (no `update_atom`, edge, event, outcome, transition or stage on it in the file) also goes to the attach pass, with or without `append_lines`, when items of two or more author groups touch that atom in the sub-batch. It needs no `expected_rev`, bumps no rev in the write batch, and is listed in `batch.json` `link_only_routed` (`why: cross-group`). A link inside its own author group's planned chain (another item of the same group changes the atom) stays in the write batch, as does every link of a file that also adds an edge, event or outcome on that atom (REV COUNTING: count that link's bump). `--link-only-to-attach` (parallel mode lanes: `link_only_to_attach: true`) routes every link-only touch (`why: flag`).

### 4.29 `add_event` (atlas v2)

```json
{"op": "add_event", "uid": "kb:project/mi-ontology-pilot", "date": "2026-12-04",
 "text": "Ontology review held; MI to share the taxonomy first", "done_by": "Asha Rao",
 "evidence": "<doc_id>"},
{"op": "add_event", "uid": "kb:pursuit/acme-logistics-platform", "kind": "stage_change",
 "stage": "proposal_sent", "from_stage": "discovery", "date": "2026-11-20",
 "text": "Proposal sent to Acme", "done_by": "Asha Rao", "evidence": "<doc_id>"}
```

Dated activity on an atom as an Event, with who did it and the source. The atom's fields and rev do not change (no `expected_rev`), the evidence document is cited. `date` ≤ today; `text` and `done_by` one line; `event_reason` only when the source says why. **An author writes one only when:**

- **The source states the date** of the activity (`event_date_not_in_source` warns when the date is in the note in no common form). No date in the source, no event: it is an `## Open questions` line, never the ingest date and never a date worked out from "last week". Evidence is the file's `doc_id` (`foreign_document`).
- **`my`** (the manifest has `event_rules`): dated activity the source states, on the atom it concerns: a meeting held, a proposal sent, a decision taken, a message sent, a task updated in a later meeting. `done_by` is the actor as the source names them; the actor and the source are the point of an Event. A status move is `transition_status` and a client's stage `set_stage` (each writes its own Event), never an `add_event`.
- **A library whose manifest lists `enums.stage`** (today `sales`, `sd-artefacts`: the pursuit's stage): a pursuit's change of stage, as `kind: "stage_change"` with `stage` one of the manifest's values for the category and `from_stage` only when the source says what it moved from; only when the source states the change. **The Event sets the pursuit's `stage` itself** (the server writes it in the same transaction: one atom Revision, rev +1, `updated`), unless an Event of the same atom is dated later (then it is history only and the stage stays). So on an existing pursuit the author writes the Event and never also patches `fields.stage` (`stage_double_write`: an older change arriving later would put the old value back); on a NEW pursuit `fields.stage` stays in the `create_atom` as before and the Event may follow it. Because it revises the atom, a stage change is the **last revising op on that atom in the file**, at most one per atom (`bad_event_order`), and in an author group it goes in the last item that touches the atom (that item's `expected_rev` chain gets +1 from it); `kb_validate_ops.revises_atom(op)` is the test kb_batch uses. There is no other Event in these libraries (`event_not_allowed`).
- An author's `kind` is `activity` or `stage_change` only (`bad_event`).

`kb_validate_ops.py` checks all of it locally: the shape (`bad_event`), the library gate and the stage values (`event_not_allowed`, `bad_event_stage`), the date (`event_date_not_in_source`, report-only).

### 4.30 `add_outcome` (atlas v2)

```json
{"op": "add_outcome", "uid": "kb:case-study/acme-logistics-route-optimisation",
 "metric": "Fuel cost reduction", "value": "12%", "standing": "measured",
 "document": "<doc_id>", "quote": "Fuel costs fell 12% over the first two quarters."}
```

One outcome record on an existing atom: the same five keys as a `fields.outcomes` record (the contract's `outcome_records`; `document` is the file's `doc_id` for an author, `foreign_document` otherwise). **Why an author uses it:** it adds only this record. It never touches another document's records, adding the same record twice is a no-op, and it does not change the atom's rev (so no `expected_rev`, and an earlier op's rev chain is unaffected). `update_atom` `fields.outcomes` is a per-document merge on the server (the records of each document named in the list replace that document's records, so a partial list for a document drops that document's other records; other documents' records stay; `[]` and `null` change nothing and warn `outcomes-empty`; deleting a record is `remove_outcome`) but an author does not rely on it: one op per record states exactly what this item adds. A repeat is a no-op (`outcome-duplicate` warning), so a retried item is safe. A new atom's records stay in `create_atom` `fields.outcomes`. A library without `outcome_records` (`my`) or a category outside its list takes none (`bad_outcome_record`).

### 4.31 `propose_type` (the type recogniser)

`propose_type(proposed_type, nearest, why, example, section, documents, atoms?, reason)`.

```json
{"op": "propose_type", "proposed_type": "service-level", "nearest": "capability",
 "why": "It has terms of its own that a capability has no place for.",
 "example": "99.9 percent uptime", "section": "Uptime",
 "documents": ["<doc_id>"], "atoms": ["kb:capability/acme-hosting"]}
```

Opens a Flag of kind `type-proposal`. It creates no type and changes no atom (no `expected_rev`, no revision). Only the operator adds a type, by a contract change.

- **Only** in a library whose manifest has a `type_recogniser` rule (`no_type_recogniser` otherwise). All `documents` are in that library; an author names only the file's `doc_id` (`foreign_document`).
- `proposed_type`: the kind of thing, which is not an entry type of the library. The write layer stores it as a slug. `nearest`: the closest entry type the library has. `why`: why `nearest` does not fit. `example`: one instance, from the source. `section`: the place in the source. All five are non-empty, and none may carry material the excerpt hard-excludes.
- `atoms`: the atom of this file (uid or `ref`) whose text holds the fact.
- **The fact is still written**, as text in the nearest entry. A proposal never replaces the atom or the `link_document`, so the file stays `ingested`; a `dropped` or `quarantined` file holds its `record_ledger` op only, with no proposal.
- One per proposed type and section (`duplicate_proposal`). The write layer refuses an open proposal with the same text and documents (`duplicate-flag`): remove the op.
- A new **link** type is not proposed here: write `related_to` with `rule: proposed:<verb>` (§4.5).
- kb-ingest step 7.5 sends each proposal to the relation arbiter first. Its `map` ruling removes the op; `create`, `hold` and `unsure` keep it, and `unsure` is put to the operator.
- `kbgraph type-proposals --profile main` counts open proposals against the manifest's thresholds. `resolve_flag` closes one.

## 5. `ref` semantics **[A3]**

- An atom `ref` appears only on `create_atom`. It is the proposed uid, `kb:<category>/<slug>`.
- A **flag ref** is the optional `ref` on `mark_contradiction`, `raise_flag` or `propose_type` (any string, e.g. `flag:<slug>`). It names the Flag that op opens; a later `resolve_flag` in the same file may give it as `flag_id`, so kb-resolve records and resolves a flagless dispute in one batch. Opened once per file and never used before its op (`kb_validate_ops.py`: `ref_created_twice`, `ref_before_create`). `kbapi.py` sends `{"$ref": i, "field": "flag_id"}` for a `mark_contradiction` and `{"$ref": i}` for a `raise_flag` or `propose_type` (api.md §3.4); the promote result maps it under `flags: {ref: flag_id}` (`batch.json` `promote.flags`).
- Any later op in the same file, or in another file of the same sub-batch, may name it wherever a uid is expected (`uid`, `from`, `to`, `other_uid_or_doc`). `kb_batch.py assemble` checks that every ref used is created exactly once in the batch, and that no ref is used before the op that creates it in assembled order (files are assembled in item order).
- Two files proposing the same `ref` is a `path_collision` gate failure. The orchestrator settles it before staging (usually: the second item joins the first's atom in a re-run).
- A ref used across files must be agreed beforehand. Authors only point at a sibling item's ref when the prompt's identity results give it (`new_proposal.proposed_uid` of an identity both items share).
- API v1 resolves them: `kbapi.py` turns each use of a ref into `{"$ref": i}` (op `i` = its create) and returns `created: {ref: uid}` from the promote. An op that uses a ref whose create failed is `skipped` (`depends_on_failed_op`). **[A3]**

## 6. What `kb_validate_ops.py` checks (author self-check)

`python3 <scripts>/kb_validate_ops.py --kb <kb> --ops <file> --library <lib> --writer author --no-remote --out <work>/validate/<id>.json`: exit **0** clean, **1** violations (listed in its `--out` JSON; fix and re-run), **2** stop (missing config), **3** checked nothing (an empty or unparseable file; never a pass).

A thin local pre-check of what lives in the file, with no graph and no contract read: the file's shape and its ten top-level keys (§2), `status` consistent with the ops, one library per file (§3.1: the file's `library`, every `create_atom` / `record_ledger`); each op's name, required arguments and no unknown one (§4); the op allowed for the writer, with the author-only rules (an author cites only its own `doc_id`, gives every create a `ref`, writes no inline edges, sets operator-ignore only from a Board Edits `ignore=true` line for that uid (the one check that reads the raw note: path, `capture_source` and the edits table; §7); kb-resolve's `resolve_flag` carries a `note`); `expected_rev` present where required; refs and flag refs created once and never used before their create in the file (§5); the forbidden fields (write-layer fields, `relationships`, `counterpart`, `category`; `tags` and the own-op fields in `patch.fields`; `lifecycle: disputed` and a `contradicts` edge outside the dispute ops; `title` from an author); the `## State` rules of §4.2a (`state_write`, `bad_state_supersede`), with the proposals found listed as `state_proposals` in the `--out` report and counted in the summary line. Under a v2 contract it also checks, from the pack, the alias table, the identities and the owners found beside the file, the pack-time `packs/atom-libraries.json` (every atom's libraries) and the `create_atom` ops of the batch's other ops files: edges, outcome records, `add_outcome` and `add_event` (§4.29, §4.30). A target whose library none of these places is one `unchecked` summary entry for the file (`type: down_only_unknown`, with a `count`), not one line per edge; down-only is enforced for every target whose library is known. `--no-remote` is accepted and ignored.

Under a v2 contract it also checks two things the write layer would refuse at validate (kb-pipeline 2.2.0, D5): field values outside the manifest's `enums` (`tier`, `region`, `assertion`, `decay` …), and a per-category enum field on a category it is not defined for (`region` on a product) (`bad_enum`; `decay`/`teachable` there only warn); a `create_atom` missing or leaving empty a field the manifest's `required_fields` / `category_extras.<cat>.required_fields` names (`missing_required_field`; fields the write layer owns are skipped), and `sources` entries against the manifest's `sources_rule` on `create_atom`, `update_atom` and `append_lines` (`bad_source`: a directory part where the form is a basename, a `.md` ending where the rule forbids it, a `kb/_raw/<library>/` prefix where the form is a raw path relative to its raw root, absolute paths, links, wikilinks). `--out /dev/null` works (the report is written in place, not through a temp file).

It also checks, on a create, `aliases` for `aliases_required_categories`, the section floors and required sections (`missing_required_section`), the library's `forbidden_fields` (`forbidden_field`, create and update) and, for an isolated library, a ref already held by another library (`ref_taken`).

Everything else the contract decides (categories, field names, dates, stage keys, which categories carry a status or stages, provenance, the library of an existing atom, the rev chain) is the write layer's: it stages and validates the whole batch at `kb_batch.py validate`, and that report is the final word **[A4]**. A file that passes here can still fail there.

## 7. Operator-ignore (libraries whose manifest has an `operator_ignore` rule; today `my`) **[A11]**

The my manifest's `operator_ignore` rule: tag `operator-ignore` on a client, project or task hides it from open-items and task reports (a task is also hidden when its client carries the tag); nothing else changes, status included.

API v1's op is `set_operator_ignore(uid, expected_rev, ignored, date, evidence)`; it writes the tag and an `ignore` Event in one write. Never patch `tags` for this.

- **Tag** (`ignored: true`), two ways, both written as the operator audience:
  - **Ingest, from the board only.** An author sets it only when the item's raw note is a Board Edits note (`raw_path` under `kb/_raw/my/Board Edits/`, frontmatter `capture_source: open-items-board`; folder and value are `kb-pipeline.json` `board`) AND that note's edits table has a `primary` line with edit `ignore=true` for exactly this `uid`. Then: `link_document` for the note first (§4.14), then one `set_operator_ignore` with `ignored: true`, `date` = the line's `edited` value's first ten characters (`2026-12-08T11:26:47.367Z` → `2026-12-08`), `evidence` = `[<the note's doc_id>]`, `reason` naming the board tick. Skip it when the atom already carries the tag (`get_atom` `tags`): the write layer refuses a no-op. Mail, chat, meeting and every other source never tag, whatever they say (`kb_validate_ops.py`: `operator_only`); a wrong uid, a `row` line, another date or other evidence is `board_ignore`.
  - **kb-edit** on the operator's word; `evidence` may be `[]` with the operator's reason.
- **Lift** (`ignored: false`) only on the strong evidence the rule lists, in a source the client already cites, dated after the tag started (`date` = the evidence date, `evidence` = its doc_id): a message or mail the operator authored in that thread or space; a Fireflies meeting it cites in which the operator speaks; a message by anybody there that tags or mentions the operator. Never on an invite, silent attendance, a CC, someone else's message that does not mention the operator, or a board edit (the write layer refuses a Board Edits note as lifting evidence; a board tick only ever tags). Lifting a client also lifts its `part_of` projects and the operator's tasks under them that carry the tag (the result's `cascade`): no extra ops.
- Identity uncertain: keep the tag and log it in `drops`/`notes` for review.

## 8. Worked examples

### 8.1 A new sales case study, with edges

Raw note `kb/_raw/sales/Case Studies/Acme Logistics - Route Optimisation.pptx.md`. Identity: Acme Logistics → `existing`, `eid` `ent:client/acme-logistics`, `uid` `wiki-org:projects/successive/clients/acme-logistics` (sales facet, read at rev 3). The pack shows an existing capability atom for route optimisation.

```json
{"raw_path": "kb/_raw/sales/Case Studies/Acme Logistics - Route Optimisation.pptx.md",
 "doc_id": "9f2c…e41a",
 "library": "sales",
 "reason": "ingest b-2026-12-03-a.1",
 "status": "ingested",
 "ops": [
  {"op": "create_atom", "ref": "kb:case-study/acme-logistics-route-optimisation",
   "library": "sales", "category": "case-study",
   "fields": {"title": "Acme Logistics route optimisation",
              "summary": "Dynamic route planning for Acme Logistics' 400-truck fleet, delivered 2026.",
              "aliases": ["Acme route optimisation"], "tags": ["logistics", "route-optimisation"],
              "sources": ["Acme Logistics - Route Optimisation.pptx"],
              "provenance": {"extracted": 0.8, "inferred": 0.2, "ambiguous": 0.0},
              "base_confidence": 0.8, "lifecycle": "draft", "lifecycle_changed": "2026-12-03",
              "tier": "supporting", "created": "2026-12-03", "updated": "2026-12-03"},
   "sections": [
     ["## Summary", "Successive built a dynamic route-planning service for Acme Logistics' 400-truck fleet. ^[extracted]"],
     ["## Client", "Acme Logistics, a regional freight carrier. ^[extracted]"],
     ["## Solution", "A routing engine fed by live telematics, re-planning every 15 minutes. ^[extracted]"],
     ["## Outcome", "Fuel cost per route fell 12% over the first quarter, measured by Acme's fleet team. ^[extracted]"]],
   "documents": ["9f2c…e41a"]},
  {"op": "update_atom", "uid": "wiki-org:projects/successive/clients/acme-logistics", "expected_rev": 3,
   "patch": {"fields": {"updated": "2026-12-03",
                        "sources": ["Acme Logistics MSA.pdf", "Acme Logistics - Route Optimisation.pptx"]},
             "sections": {"## Engagements": "- Fleet telematics platform (2025). ^[extracted]\n- Route optimisation (2026), see the case study. ^[extracted]"}}},
  {"op": "link_document", "uid": "wiki-org:projects/successive/clients/acme-logistics", "doc_id": "9f2c…e41a",
   "expected_rev": 4},
  {"op": "add_edge", "from": "kb:case-study/acme-logistics-route-optimisation", "type": "related_to",
   "to": "wiki-org:projects/successive/clients/acme-logistics",
   "props": {"evidence": "kb/_raw/sales/Case Studies/Acme Logistics - Route Optimisation.pptx.md"}},
  {"op": "add_edge", "from": "kb:case-study/acme-logistics-route-optimisation", "type": "uses",
   "to": "wiki-org:projects/successive/capabilities/route-optimisation",
   "props": {"evidence": "kb/_raw/sales/Case Studies/Acme Logistics - Route Optimisation.pptx.md"}}
 ],
 "drops": [{"reason": "Slide 9: day rates on our side (hard exclusion)."}],
 "unbanked": [],
 "injection_reports": [],
 "open_questions_logged": false}
```

The client's `expected_rev` goes 3 → 4 because the `update_atom` comes first. The first `add_edge` gives the new case study its relationship: `kbapi` sends it inline with the create, as API v1 requires for a sales atom. The case study is its own subject, so it stays a singleton Entity: no `attach_facet`. Had the deck been the first sales source on Acme, while Acme had only a `my` facet, the file would also `create_atom` a sales client atom (`ref` `kb:client/acme-logistics`) and `attach_facet` it to `ent:client/acme-logistics`. It would never update the my atom.

### 8.2 A my client update with a stage and a task transition

Raw note `kb/_raw/my/Fireflies Data/2026-12-01 ACME call.md`, a call held on 1 Dec 2026. Read at planning time: client `wiki-my:wiki/clients/acme` rev 7 (track `sales`, has `meeting_scheduled`); task `wiki-my:wiki/tasks/acme-share-revised-sow` rev 5, status `in-progress`. In the call the owner says the revised SOW went out that morning and the CTO confirms receiving it, and a new action is agreed.

```json
{"raw_path": "kb/_raw/my/Fireflies Data/2026-12-01 ACME call.md",
 "doc_id": "41ab…07cd",
 "library": "my",
 "reason": "ingest b-2026-12-03-a.2",
 "status": "ingested",
 "ops": [
  {"op": "create_atom", "ref": "kb:task/acme-pricing-options-for-phase-2",
   "library": "my", "category": "task",
   "fields": {"title": "Send Acme pricing options for phase 2",
              "summary": "Acme's CTO asked for two pricing options for phase 2 by the end of next week.",
              "tags": ["acme", "pricing"], "sources": ["Fireflies Data/2026-12-01 ACME call"],
              "lifecycle": "draft", "updated": "2026-12-01",
              "status": "open", "status_updated": "2026-12-01", "owner": "Priya Sharma",
              "source_ref": "ff:01HZACME@1325", "src_key": "ff:01HZACME@1325#acme-pricing-options-for-phase-2"},
   "sections": [
     ["## Ask", "Two pricing options for phase 2, asked for by Acme's CTO in the 1 Dec call."],
     ["## State", "- 2026-12-01: Created from the Acme call; status `open`."]],
   "documents": ["41ab…07cd"]},
  {"op": "add_edge", "from": "kb:task/acme-pricing-options-for-phase-2", "type": "part_of",
   "to": "wiki-my:wiki/clients/acme",
   "props": {"evidence": "kb/_raw/my/Fireflies Data/2026-12-01 ACME call.md"}},
  {"op": "update_atom", "uid": "wiki-my:wiki/clients/acme", "expected_rev": 7,
   "patch": {"fields": {"sources": ["GoogChat Data/Acme space", "Fireflies Data/2026-12-01 ACME call"]},
             "sections": {"## Timeline": "- 2026-11-20: Intro through the partner team.\n- 2026-12-01: Discovery call with the CTO; revised SOW acknowledged; phase-2 pricing requested."}}},
  {"op": "link_document", "uid": "wiki-my:wiki/clients/acme", "doc_id": "41ab…07cd",
   "expected_rev": 8},
  {"op": "set_stage", "uid": "wiki-my:wiki/clients/acme", "expected_rev": 9,
   "key": "meeting_held", "value": "2026-12-01", "evidence": "41ab…07cd",
   "reason": "Call held with Acme's CTO (Fireflies transcript, 1 Dec)."},
  {"op": "link_document", "uid": "wiki-my:wiki/tasks/acme-share-revised-sow", "doc_id": "41ab…07cd",
   "expected_rev": 5},
  {"op": "transition_status", "uid": "wiki-my:wiki/tasks/acme-share-revised-sow", "expected_rev": 6,
   "to_status": "done", "event_date": "2026-12-01", "evidence": "41ab…07cd",
   "reason": "Owner states the revised SOW was sent; Acme's CTO acknowledges receiving it."}
 ],
 "drops": [{"reason": "Small talk about the CTO's travel."}],
 "unbanked": [],
 "injection_reports": [],
 "open_questions_logged": false}
```

Notes: the client's `expected_rev` goes 7 → 8 → 9 (`update_atom`, then `link_document`, then the stage). The client's `status` stays as it is: a stage never moves it. Each existing atom gets its `link_document` **before** the stage or transition that cites the same document as `evidence`: the evidence adds CITES but no FED ledger row (R11), and a `link_document` after it would be refused as `already-cited`. The new task's initial status is a field, not a transition. `source_ref` on the task is the per-message `sourceRef:` line of the raw note, copied verbatim (a Fireflies transcript line: `source_ref_base@<start seconds>`); `src_key` is derived as `<source_ref>#<task slug>`, the slug from the task's uid (contract 2.9.0). Both are left off when the line is missing or `none`. A meeting-prep child task is linked to its parent task when both are known:

```json
{"op": "add_edge", "from": "kb:task/prep-acme-phase-2-call", "type": "part_of",
 "to": "wiki-my:wiki/tasks/acme-phase-2-call",
 "props": {"evidence": "kb/_raw/my/Fireflies Data/2026-12-01 ACME call.md"}}
```

Had the task been blocking another task, the file would also `remove_edge` the `blocked_by` edge into it and name the dependant in the manifest's notes.

### 8.3 A dropped note

Raw note `kb/_raw/sales/Capability Decks/Generic company overview 2024.pptx.md`: a cover page, the standard corporate overview and a contact slide, with nothing that maps to a category.

```json
{"raw_path": "kb/_raw/sales/Capability Decks/Generic company overview 2024.pptx.md",
 "doc_id": "c07e…99b2",
 "library": "sales",
 "reason": "ingest b-2026-12-03-a.1",
 "status": "dropped",
 "ops": [
  {"op": "record_ledger", "doc_id": "c07e…99b2", "library": "sales", "status": "dropped",
   "reason": "Corporate overview and cover pages only; no category content."}
 ],
 "drops": [{"reason": "Corporate overview and cover pages only; no category content."}],
 "unbanked": [],
 "injection_reports": [],
 "open_questions_logged": false}
```

## 9. Assumptions this spec rests on

| # | Assumption | Where |
|---|---|---|
Status after W3 (kb-graph API v1; `references/kbapi-assumptions.md` has the detail):

| # | Assumption | Where | W3 |
|---|---|---|---|
| A3 | `stage_batch(ops[])` takes the ops and resolves `ref`s to atoms created earlier in the batch | §4.1, §5 | changed: `kbapi` translates refs to `$ref` |
| A4 | Each op that revises an atom bumps `rev` by one; `validate_batch` reports per-op violations; a batch can be discarded | §3.2, §6 | changed: not `add_edge` / `attach_facet`; malformed ops refused at stage |
| A5 | `documents` / `link_document` write CITES and FED; `record_ledger` writes the LEDGER edge | §4.1, §4.14, §4.17 | confirmed (`record_ledger` is API v1's) |
| A6 | A changed body at a known raw path is a new Document | §4.13 | changed: VERSION_OF for sales / sd-artefacts only; R2 |
| A10 | `resolve_flag` decisions | §4.16 | changed: `retract`, `keep_disputed`, `supersede`, `merge` + `note` |
| A11 | Operator-ignore | §7 | changed: `set_operator_ignore` |
| A12 | `patch.sections` replaces only the named sections; `null` removes | §4.2 | confirmed |
| A34 | A created atom is a singleton Entity until `attach_facet` moves it; the empty singleton is dropped | §4.1, §4.12 | confirmed |
| A35 | `transition_status` and `set_stage` do the `on_move` / `on_set` list; closing a task removes `blocked_by` edges into it | §4.7–§4.9 | confirmed (Event, not a `## State` line); R4 for `set_stage` |
| A36 | Field mapping: `relationships` and `counterpart` are not fields; the provenance map is flattened by the write layer; write-layer fields are never sent | §4.1 | confirmed; relationships come from edges (inline) |
