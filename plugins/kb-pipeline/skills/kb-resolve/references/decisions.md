# kb-resolve decisions: ops, write-layer effects, contract source

One section per `resolve_flag` decision, then how a disputed atom with no open Flag is recorded
and decided ("Disputed atoms with no open Flag"). Each gives the ops kb-resolve writes into
`resolve.ops.json` (`--writer resolve`), what the write layer does on top, and the contract text
the change set comes from. Op names and arguments follow `skills/kb-ingest/references/ops-spec.md`
§4 (machine copy `kbapi.OP_REQUIRED`); the API behaviour is kb-graph `docs/api.md` §3.2
(`mark_contradiction`, `resolve_flag`) and `references/kbapi-assumptions.md` A10.

**Contract source.** Read with `kbapi.get_contract(<lib>, "manifest")` (key
`contradiction_procedure`) and `get_contract(<lib>, "rules")` on 2026-12-02, contract version
`1.0.0+5bdbce4b82a8` (the `test` profile's contract). The run-time contract wins: kb-resolve
re-reads both parts for the Flag's library before proposing (SKILL.md step 2) and stops if they
disagree with this file. At authoring time:

- Manifest `contradiction_procedure` (my, sales, sd-artefacts): `all_together` = `lifecycle_disputed`,
  `lifecycle_reason`, `contradicts_edge`, `flag`; `supersession_is_not_contradiction: true`; my
  adds `resolution: "explicit decision recorded against the flag; never silent deletion"`.
- `rules/my/contradictions.md` (no subheadings; last paragraph): "A contradiction is never resolved
  by silently deleting one side. Resolution means an explicit decision recorded against the
  flagged-contradiction entry."
- `rules/<lib>/operational.md` § "Flags and the review log": resolve with
  `resolve_flag(flag_id, decision, note)`, `decision` one of `retract`, `keep_disputed`,
  `supersede`, `merge`; nothing is ever deleted (sales wording; my and sd-artefacts say the same).
- `rules/sales/operational.md` § "Contradictions and supersession": a `contradicts` edge is removed
  only by `resolve_flag(decision="retract")` or by `remove_edge` with a reason starting `resolve:`;
  `update_atom` cannot enter or leave `disputed`.

`<rev>` is the rev read with `get_atom` at planning time; several ops on one uid chain it +1
(ops-spec §3.2). Every op carries a `reason` starting `resolve:`; `resolve_flag` always carries
an explicit, non-empty `note` (the operator's decision in one sentence).

## Common to every decision

| | |
|---|---|
| Op | `{"op":"resolve_flag","flag_id":"<flag id>","decision":"<decision>","note":"<decision>: <why, in one sentence>"}` |
| Write layer does | Flag: `status: resolved`, `resolved_at`, `decision`, `note` (API v1 §3.2). Refuses an unknown flag (`not_found`), a flag already resolved, a decision outside the four, an empty note. A missing note becomes the op's or batch's reason (kbapi; api.md §8), which is why kb-resolve always writes one |
| Both sides | Never deleted. Both atoms keep their revisions, sections, citations and edges |
| CONTRADICTS edge | Kept on every decision except `retract` |
| Not readable | API v1 `flags` does not return the `note` (request R12): the report quotes the note from the ops file and the promote record |

## retract

One account was wrong and is withdrawn; the dispute is closed.

| | |
|---|---|
| Ops | 1. On the **losing** side when it is the flagged-not-disputed atom (`flag.other`): `{"op":"update_atom","uid":"<loser>","expected_rev":<rev>,"patch":{"fields":{"lifecycle":"draft"}},"reason":"resolve: retracted — <the claim> (<winner uid> holds <the account that stands>)"}`. Only when its lifecycle is `verified`; a `draft` loser gets the reason through a section edit instead (`patch.sections` with the corrected text, the withdrawn claim quoted in the reason). 2. `resolve_flag` with `decision: "retract"` |
| Losing side is the disputed atom (`flag.uid`) | 1. `update_atom` on it **before** the `resolve_flag`, correcting the claim in place (`patch.sections` / `patch.fields`, never `lifecycle`: the atom is still disputed and `update_atom` cannot leave `disputed`, refused by both `kb_validate_ops` and the write layer), reason `resolve: retracted — <the withdrawn claim> (<winner uid> holds <the account that stands>)`, `expected_rev` = the rev read. 2. `resolve_flag` `retract`: the write layer restores the atom's prior lifecycle, which now describes the corrected text. The withdrawn claim stays readable in the atom's revisions. An op on the atom after the `resolve_flag` takes the read rev + 1 for the restore's revision (kb_diff counts it, unless another open flag keeps the atom disputed) |
| Write layer does | Removes the CONTRADICTS edge **this flag created** (an older edge it reused stays), reason `resolve: <note>`; restores the disputed atom's lifecycle as it was before this flag (`draft` when none was recorded), clears `lifecycle_reason`, sets `lifecycle_changed`, writes a `resolve_flag` revision on it (rev +1). It does not restore while another open contradiction flag or another CONTRADICTS edge holds the atom (it stays `disputed`, no revision) |
| Several flags on one atom | Retract **newest first**. A flag raised on an atom already disputed records `prior_lifecycle: disputed`; retracting it last leaves the atom `disputed` with no flag and no edge (request R13) |
| Contract source | `rules/sales/operational.md` § "Contradictions and supersession" (edge removed only by retract); `rules/sales/contradictions.md` § "Supersession — a later version of the same source updates in place" (a later version that reverses or withdraws a fact is a contradiction, not a supersession); manifest `lifecycle_values` (`draft`, `verified`, `disputed`: there is no "retracted" value, so the loser drops to `draft` with the reason on the revision) |
| Proven | `tests/test_resolve.py`, `tests/live/test_resolve.py`: `test_retract_restores_the_disputed_side`, `test_retract_when_the_disputed_side_loses`, `test_retract_keeps_dispute_held_by_another_open_flag` |

## keep_disputed

The evidence is genuinely balanced. The decision and why are recorded; nothing else moves.

| | |
|---|---|
| Ops | `resolve_flag` with `decision: "keep_disputed"` only. The note says what would settle it (a later source, a person to ask) |
| Write layer does | Records the decision. Both atoms, their revs, the CONTRADICTS edge and the disputed atom's `lifecycle: disputed` and `lifecycle_reason` stay as they are |
| Contract source | `rules/my/contradictions.md` (resolution is an explicit decision recorded against the flag; never silent deletion); manifest `contradiction_procedure.resolution` (my) |
| Proven | `test_keep_disputed` |

## supersede

The two accounts are one source revising itself (a later version of the same deck, SOW or
thread). Supersession is not contradiction: the earlier atom is updated in place from the later
version.

| | |
|---|---|
| Ops | 1. `{"op":"update_atom","uid":"<atom fed by the earlier version>","expected_rev":<rev>,"documents":["<later version doc_id>"],"patch":{"fields":{…},"sections":{"## <heading>":"<rewritten text>"}},"reason":"supersede: <later doc file name> — <what changed>"}` (kbapi turns `documents` into `patch.add_documents`). Never patch `created` or `lifecycle`; the server sets `updated`. 2. `resolve_flag` with `decision: "supersede"`. File `doc_id` = the later version's doc_id |
| Write layer does | The update: CITES to the later Document, sections replaced, `updated` set, rev +1; the Revision is the source-revision record. The flag records `supersede`. The atom **stays `disputed`** and the CONTRADICTS edge stays (only `retract` clears them; request R14) |
| FED ledger row | `update_atom.documents` cites without the FED ledger edge (request R11). `--writer resolve` may emit `link_document`: to record the later version as feeding the atom, put `{"op":"link_document","uid":"<atom>","doc_id":"<later version doc_id>","expected_rev":<rev>}` first and drop `documents` from the `update_atom` (its `expected_rev` is then `<rev>` + 1) |
| Contract source | `rules/sales/contradictions.md` § "Supersession — a later version of the same source updates in place"; `rules/sd-artefacts/contradictions.md` § "Supersession is not contradiction"; `rules/my/contradictions.md` (paragraph "Contradiction is not the same as supersession"); `rules/<lib>/operational.md` § "Contradictions and supersession" (the supersession write: `update_atom` with `add_documents`, rewritten sections, reason `supersede: <doc> — <what changed>`); manifest `contradiction_procedure.supersession_is_not_contradiction` |
| Proven | `test_supersede` |

## merge

The two atoms describe one subject twice. The keeper absorbs the other's sources, names and
facts.

| | |
|---|---|
| Ops | 1. `{"op":"update_atom","uid":"<keeper>","expected_rev":<rev>,"documents":["<the other atom's doc_ids>"],"patch":{"fields":{"aliases":[<keeper's aliases>, "<other title>"]},"sections":{…}},"reason":"resolve: merge — <other uid> folded in"}`. 2. `resolve_flag` with `decision: "merge"` |
| Not in the resolve batch | `retire_atom` on the folded atom: the write layer's `reconciliation` gate refuses it while the flag's CONTRADICTS edge points at it ("the target is retired"; request R14). The folded atom stays live; offer the retire as a kb-edit run once R14 lands. `add_edge`: kb-resolve emits no edge |
| Entities | `merge_entities` (`{"op":"merge_entities","eids":["<keeper eid>","<other eid>"],"keep":"<keeper eid>"}`) or `attach_facet` joins the two atoms' Entities so the other name becomes an alias; `--writer resolve` may emit both in the same file. `link_document` (instead of `update_atom.documents`) records the other atom's Documents with the FED ledger row (R11) |
| Write layer does | The update: CITES to the other's Documents, aliases, rev +1. The flag records `merge`. The CONTRADICTS edge and the keeper's `disputed` stay (request R14) |
| Contract source | `rules/sales/identity.md` § "Identity grouping (batch close)" (two atoms resolving to the same identity are one subject and must be one atom); `rules/sales/operational.md` § "Atoms, entities and counterparts" (entity operations `merge_entities`, `attach_facet`; retiring never deletes); `rules/<lib>/operational.md` § "Flags and the review log" (`merge` is a decision; nothing is deleted) |
| Proven | `test_merge` (the keeper's update and the decision; the retire refusal on the live backend) |

## Disputed atoms with no open Flag

The vault import left disputed atoms (`lifecycle: disputed` + `lifecycle_reason`) with no Flag;
`kb_disputes.py` lists them as `uncovered` with a `basis` (SKILL.md step 1). On `main`
(2026-12-02, read-only) that is all 35 disputed atoms: 12 `edge`, 7 `reason`, 15 `exception`,
1 `orphan`.

**Contract source.** Manifest `contradiction_procedure.all_together` lists `flag` with the other
three points, and `resolution` (my) says the decision is "recorded against the flag"; so a
flagless dispute first gets its Flag. `disputed_rule.requires_edge` and its `exceptions`
(sales and sd-artefacts `stale_reference`: category `reference`, `reason_starts_with: "Stale:"`;
my `stale_competitor`: `reason_mentions: "stale"`; sd-artefacts `cross_vault_counterpart`: the
reason names the atom's counterpart verbatim) say when no edge is needed.
`rules/sales/operational.md` § "Contradictions and supersession" (decision D3): a decay op
disputes a stale `reference` with a `Stale:` reason and no fake contradiction; kb-graph API
v1.1 ships it as `mark_stale`, and its inverse `clear_stale` (R17). `update_atom` cannot enter
or leave `disputed` (every library's operational.md; refused by the write layer).
`mark_contradiction` on an atom disputed with no open contradiction Flag as subject **adopts**
the dispute (api.md §9.8, R17 done): the Flag's prior lifecycle is the last non-disputed
lifecycle in the atom's revisions (else `draft`), and a reused CONTRADICTS edge no Flag
recorded becomes the Flag's own.

**Recording the Flag.** One batch, ops in this order:

1. any atom corrections the decision brings (as for a Flag: the sections above);
2. `{"op":"mark_contradiction","ref":"flag:<slug>","uid":"<disputed atom>","expected_rev":<rev>,"other_uid_or_doc":"<other side>","reason":"<its lifecycle_reason, or one sentence>"}`;
3. `{"op":"resolve_flag","flag_id":"flag:<slug>","decision":"<decision>","note":"<decision>: <why>"}`.

The `ref` on `mark_contradiction` names the Flag it opens; a later `resolve_flag` in the same
file names it in `flag_id` (kbapi sends the write layer `{"$ref": i, "field": "flag_id"}`,
api.md §3.4; `kb_validate_ops` checks it is opened once and before its use; `kb_batch.py`
records the new id under `promote.flags`, and the atom actually disputed under
`promote.disputes[<ref>].disputed_uid`).

**Contract 2.0, contradiction between libraries.** `mark_contradiction` between two atoms of one
Entity in different libraries is stored on the MORE PRIVATE atom (my, then sales, then
sd-artefacts). Naming the shareable atom as `uid` and the private one as `other_uid_or_doc`
does not fail: kb-graph puts the dispute, its reason, the revision, the Flag's anchor and the
edge's source on the private atom, leaves `uid` unchanged, and returns `disputed_uid` (the
private atom) with `moved_to_private_side: true` and a warning. `expected_rev` is still
checked against `uid`. So write it from the private side (`kb_validate_ops` blocks the other
order as `up_edge` on a v2 contract), and after any promote read `disputed_uid`, never `uid`: a
`retract` by that Flag restores the private atom, not the shareable one.

| basis | Other side (`other_uid_or_doc`) | Write layer does on `mark_contradiction` |
|---|---|---|
| `edge` | the atom at the end of the contradiction-role edge | adopts the dispute; reuses an edge from the disputed atom to it and, as no Flag recorded it, adopts the edge (a `retract` removes it). An edge only pointing **into** the disputed atom is not reused: a second edge, outgoing, is added and owned by the Flag; say so. Keeps the existing `lifecycle_reason` (warning) and the Flag carries the op's reason; a revision on the atom, rev +1 |
| `reason` | the candidate the operator **confirmed** (an atom uid or a doc_id) | adopts the dispute; an atom: adds the missing edge (the contract's four points are then complete); a document: no edge, the Flag carries the doc |
| `exception`, `decay_only` | none: no Flag (below, "Decay-only disputes") | |
| `exception`, other (e.g. sd-artefacts `cross_vault_counterpart`) | the counterpart the reason names (`other`, a `reason` row) | as for `reason` |
| `orphan` | the side the operator names; or the atom's own source document when the operator withdraws the dispute (`adopt-own-source`); if the dispute stays with none known, do not record a Flag: see below | adopts the dispute; a document makes no edge |

**Decisions on a recorded flagless dispute.** The same four, with the same atom ops as for a
Flag. The Flag's prior lifecycle is the one the atom had before the import disputed it (its
last other lifecycle in its revisions, else `draft`; say which before asking).

| Decision | Result |
|---|---|
| `keep_disputed` | complete: the Flag records the decision; the atom keeps `disputed` and its reason |
| `supersede`, `merge` | as for a Flag: the atom stays `disputed` and the edge stays (R14) |
| `retract` | the correction ops apply and the Flag records `retract`; the write layer removes the adopted (or new) edge and restores the prior lifecycle, dropping `lifecycle_reason` (a `resolve_flag` revision, rev +1), unless another open Flag with this subject or another outgoing CONTRADICTS edge holds it |

**Decay-only disputes** (`decay_only: true`: a manifest stale exception, no edge, no Flag;
on `main` 15 of the 35). Not a contradiction, so no Flag and no `resolve_flag`:

| Path | Ops | Result |
|---|---|---|
| re-verified (`clear-stale`) | `{"op":"clear_stale","uid":"<atom>","expected_rev":<rev>,"evidence":["<newer doc_id>"],"valid_as_of":"<YYYY-MM-DD>","reason":"resolve: re-verified — <why>"}` | `lifecycle: verified`, `lifecycle_reason` removed, `valid_as_of` / `expires_on` refreshed, the evidence cited (CITES + FED); rev +1. Refused when the evidence is undated or older than `valid_as_of` (`evidence-date`), `valid_as_of` is not newer (`not-newer`) or still expired (`still-expired`), or a contradiction holds the atom (`not-stale`) |
| still stale (`keep-stale`) | none | nothing to write: the contract allows the dispute; report it as kept |

Never record a decay dispute with `mark_contradiction` against its own source any more (the
contract's interim write before D3): an open contradiction Flag blocks `clear_stale`. An atom
past its window and not yet disputed is disputed with `mark_stale` (kb-edit or kb-resolve,
`reason` required: `valid_as_of <date> exceeds <decay>-decay window.`).

**Dead counterpart** (`basis: dead_counterpart`, pilot D17). The dispute stands only under an
exception that quotes an atom field: sd-artefacts `cross_vault_counterpart` ("lifecycle_reason
names the atom's counterpart value verbatim"; "cross-vault contradictions carry no edge"). The
`counterpart` uid is dead (`dead_counterpart.state`: `missing`, it does not resolve or is not
visible; `retired`; `no_library`). The write layer checks the exception on every `update_atom`
of a disputed atom (kb-graph source kbgraph/write/validate.py, `_disputed_exception`: the counterpart
branch holds while the atom's `counterpart` value is a substring of its `lifecycle_reason`;
`update_atom` refuses a new violation). So clearing `counterpart` on the disputed atom, alone or
before the dispute ends, is refused `disputed-edge`. Two ways out; the operator chooses:

| Path | Ops | Result |
|---|---|---|
| (a) retarget | one `update_atom` setting `patch.fields.counterpart` to the live atom that now holds the contradicting claim (found with `search` / `resolve_alias`, confirmed by the operator) **and** `patch.fields.lifecycle_reason` restated to name that uid verbatim | the atom stays `disputed` under the exception, now resting on a live counterpart; rev +1. A `counterpart` patch without the restated reason is refused (`disputed-edge`). The next `kb_disputes.py` run lists it as `basis: reason`, so a Flag can be recorded later as for any reason row |
| (b) end the dispute | ONE resolve batch: `mark_contradiction` (ref) against the atom's own source document, `resolve_flag` `retract` by the ref, **then** `update_atom` clearing `patch.fields.counterpart` (`null`) with `expected_rev` = read rev + 2 (the mark's revision and the restore's) | the Flag adopts the dispute (no edge: the other side is a document); the retract restores the lifecycle before the dispute and drops `lifecycle_reason`; the atom is then not disputed, so the clear passes. Rev +3 in all |

Order in (b) is load-bearing: the clear before the `mark_contradiction`, or between it and the
`resolve_flag`, is refused (`disputed-edge`); and the dead uid cannot be the
`mark_contradiction` other side (it does not resolve). `kb_validate_ops` accepts
`patch.fields.counterpart` (null or a uid) from `--writer resolve` (D17 case 2), so the clear
rides in the resolve batch (a batch has one kind). If a kb-pipeline without that change refuses
it (`forbidden_patch_field`), fall back to two batches: this resolve batch without the
`update_atom`, then a kb-remediate entity-review batch (writer `remediate`) clearing the
counterpart, its `expected_rev` read after the first promote.

Ops file for (b): the dead counterpart `org:clients/acme` on `sda:case-studies/acme-routing`,
read at rev 5, the atom's own source `<own doc_id>`:

```json
{"raw_path": null, "doc_id": null, "library": "sd-artefacts",
 "reason": "resolve 2026-12-03-acme-routing: retract — the counterpart no longer exists and no live atom holds the claim",
 "status": "edited",
 "ops": [
  {"op": "mark_contradiction", "ref": "flag:acme-routing", "uid": "sda:case-studies/acme-routing",
   "expected_rev": 5, "other_uid_or_doc": "<own doc_id>",
   "reason": "<its lifecycle_reason, verbatim>"},
  {"op": "resolve_flag", "flag_id": "flag:acme-routing", "decision": "retract",
   "note": "retract: org:clients/acme is gone and no live atom holds the claim"},
  {"op": "update_atom", "uid": "sda:case-studies/acme-routing", "expected_rev": 7,
   "patch": {"fields": {"counterpart": null}},
   "reason": "resolve: counterpart cleared — org:clients/acme is missing"}
 ],
 "drops": [], "unbanked": [], "injection_reports": [], "open_questions_logged": false}
```

For (a), the single op (rev 5; the live atom `org:clients/acme-group`):
`{"op":"update_atom","uid":"sda:case-studies/acme-routing","expected_rev":5,"patch":{"fields":{"counterpart":"org:clients/acme-group","lifecycle_reason":"<the reason with org:clients/acme replaced by org:clients/acme-group>"}},"reason":"resolve: counterpart retargeted — org:clients/acme is missing; org:clients/acme-group holds the claim"}`.
`kb_disputes.py` fills both templates (`suggested`); the retarget target too when the reason
names exactly one live atom.

**Orphan, no other side known.** Ask the operator first; a named atom or document makes it a
`reason` row, and withdrawing the dispute is `adopt-own-source` + `retract` (no edge; the
lifecycle is restored). When none is known and the operator keeps the dispute, record the
decision on the atom itself: `{"op":"update_atom","uid":"<atom>","expected_rev":<rev>,"patch":{"fields":{"lifecycle_reason":"<old reason> Re-checked <date>: <what was looked for>; kept disputed until <what would settle it>."}},"reason":"resolve: keep_disputed — <why>"}`.
`lifecycle` is not patched: `update_atom` cannot leave `disputed` (`kb_validate_ops` passes it
to the write layer, which refuses it). The atom still breaks `disputed_rule.requires_edge`;
the report says so.

| | |
|---|---|
| Never | delete a side, `remove_edge` an imported edge (a `retract` removes an adopted one), or patch `lifecycle` |
| Proven | `tests/test_resolve_disputed.py`, `tests/live/test_resolve_disputed_live.py`: `test_discovery_finds_each_kind`, `test_edge_dispute_recorded_and_kept`, `test_edge_dispute_retract_leaves_disputed_R17`, `test_named_candidate_confirmed`, `test_orphan_recheck_keeps_disputed`, `test_orphan_leaves_disputed_R17`, `test_orphan_recorded_against_its_own_source`, `test_decay_only_cleared_R17`; dead counterpart (fake only): `test_dead_counterpart`, `test_clear_alone_is_refused`, `test_clear_before_the_retract_is_refused`, `test_end_dispute_one_batch`, `test_retarget_keeps_the_dispute` |

## Not a decision

- **Supersession found while reading.** When the evidence shows one source revising itself, say so
  plainly: it is not a contradiction. Propose `supersede`.
- **A status move.** New material saying something moved on (a task done) is neither a
  contradiction nor a supersession (`rules/my/contradictions.md`, last two paragraphs). A genuine
  conflict about a move stays a contradiction. A status change that follows from the decision is a
  `transition_status` op in the same file, with evidence, per `skills/kb-edit/references/op-catalogue.md` §3.
- **Deleting a side.** Never. Not `remove_edge`, not hard delete, not `retire_atom` as a way to
  make a dispute go away.
