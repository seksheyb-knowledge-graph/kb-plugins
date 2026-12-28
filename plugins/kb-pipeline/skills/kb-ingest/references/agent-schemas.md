# JSON schemas returned by kb-ingest agents (pass via Workflow `schema:`)

One home: every ingest agent's return block is this file's schema, field for field. The workflow pastes these constants into its scripts, with `const LIBRARIES = [...]` set first to the graph's library names (`kblib.libraries()`, from kb-graph `config/libraries.yaml`; pass them in `args`). Nothing here names a library. Adapted from wiki-pipeline's `agent-schemas.md`: atoms are named by graph `uid` (or, before promotion, by the `ref` an ops file proposes), identities by Entity `eid`, and an author returns a manifest of the ops file it wrote. The ops file itself is specified in `ops-spec.md`.

```js
// raw-triage-haiku — one per raw item
const TriageSchema = { type: "object", required: ["library","atom_worthy","doc_kind","multi_doc","entities","categories","complexity"], properties: {
  library: {enum:LIBRARIES},                         // from the raw path: kb/_raw/<library>/…, or the library the prompt gives for a raw note registered in place
  atom_worthy: {type:"boolean"}, doc_kind: {type:"string"}, multi_doc: {type:"boolean"},
  entities: {type:"array", items:{type:"string"}},   // ONLY names that could pass the library's identity test: organisations, people with a real exchange; the note's PRIMARY subject first (kb_author_groups.py groups by it)
  mentions_non_identity: {type:"array", items:{type:"string"}},  // tools, platforms, competitors, bots, bare emails/domains — the identity step ignores these
  categories: {type:"array", items:{type:"string"}}, // the library manifest's categories, best-first
  complexity: {enum:["simple","dense"]},
  excluded_classes: {type:"array", items:{type:"string"}}, // ONLY the library contract's hard-exclusion CLASSES present in the note (e.g. "HR data about a named person"); soft drops (footers, cover-page boilerplate, logo walls) are not classes, mention them in notes; never the material itself; [] when none
  drop_reason: {type:"string"},                      // required when atom_worthy is false; names classes and kinds only, never quotes or paraphrases excluded material
  injection_suspected: {type:"boolean"}, notes: {type:"string"} }};

// revision-analyst-sonnet — one per changed raw note whose previous Document fed atoms
const RevisionSchema = { type:"object", required:["raw_path","classification","per_atom"], properties:{
  raw_path:{type:"string"},                          // KB-relative
  classification:{enum:["noise","additive","revision","vanished"]},
  per_atom:{type:"array", items:{type:"object", required:["uid","impact","rev"], properties:{
    uid:{type:"string"},                             // an atom the previous Document fed
    impact:{enum:["unaffected","extend","supersede","undermined"]},
    rev:{type:"integer", minimum:1},                 // the rev get_atom returned when the analyst read this atom
    reason:{type:"string"},
    currently_disputed:{type:"boolean"} }}},         // lifecycle is disputed / an open contradiction Flag exists
  notes:{type:"string"} }};

// entity-identity-haiku — one row per assigned name
const IdentitySchema = { type:"object", required:["name","library","resolution"], properties:{
  name:{type:"string"},                              // verbatim as assigned
  library:{enum:LIBRARIES},                          // the library whose identity test was applied (the mentioning items' library, as assigned)
  resolution:{enum:["existing","new","prospect","social-proof","prime-vendor","no-working-relationship"]},  // no-working-relationship: a PERSON failing the person identity test (cached 30 days, not 180)   // only the pre-pass may also emit "non-entity" (tool/bot/email/domain: no atom)
  eid:{type:"string"},                               // existing: the Entity, e.g. "ent:client/acme-logistics"
  uid:{type:["string","null"]},                      // existing: the Entity's facet in `library`; null when it has no facet there (the author creates one and attaches it)
  new_proposal:{type:"object", required:["proposed_uid","kind","evidence"], properties:{   // new only
    proposed_uid:{type:"string"},                    // "kb:<category>/<slug>"
    kind:{type:"string"},                            // the Entity kind (client, person, product, …)
    evidence:{type:"string"},                        // what passes the identity test, with the raw path
    aliases:{type:"array", items:{type:"string"}} }},
  notes:{type:"string"} }};                          // which excerpt reason a no-atom verdict maps to; "no edges to this name" where it applies

// Identity agent return: one IdentitySchema row per assigned name, `name` verbatim as given.
const IdentityBatchSchema = { type:"object", required:["identities"], properties:{
  identities:{type:"array", items: IdentitySchema} }};

// atom-author-sonnet / atom-author-dense-opus — one per item of an author group; describes the ONE ops file written for that item
const OpsManifestSchema = { type:"object", required:["raw_path","ops_path","atoms","validator"], properties:{
  raw_path:{type:"string"},                          // KB-relative
  ops_path:{type:"string"},                          // the staging path the prompt gave: <work>/staging/<item-id>.ops.json
  status:{enum:["ingested","dropped","duplicate","quarantined"]},   // the ops file's top-level status
  atoms:{type:"array", items:{type:"object", required:["ref_or_uid","op","category","title"], properties:{
    ref_or_uid:{type:"string"},                      // ref for a create_atom, uid for an existing atom
    op:{enum:["create_atom","update_atom","attach_facet","link_document","transition_status","set_stage","mark_contradiction"]},  // the main op on that atom
    category:{type:"string"}, title:{type:"string"} }}},
  drops:{type:"array", items:{type:"object", properties:{reason:{type:"string"}}}},
  unbanked:{type:"array", items:{type:"string"}},
  injection_reports:{type:"array", items:{type:"string"}},
  open_questions_logged:{type:"boolean"},
  validator:{enum:["pass","fail"]},                  // the last kb_validate_ops.py exit: 0 → pass; anything else → fail
  notes:{type:"string"} }};                          // dependants reported unblocked, entity-merge hints, rev chains

// Author agent return (Workflow #2): one author per author group (kb_author_groups.py: a segment of up to 6 items (2.2.0)),
// one OpsManifestSchema per item, in the group's order; matched to items by ops_path.
const AuthorGroupSchema = { type:"object", required:["group","manifests"], properties:{
  group:{type:"string"},                             // the gid the prompt gave
  manifests:{type:"array", items: OpsManifestSchema} }};

// atom-gatekeeper-sonnet — one verdict per sampled atom of an ops file
const GatekeeperSchema = { type:"object", required:["ref_or_uid","ops_path","verdict"], properties:{
  ref_or_uid:{type:"string"}, ops_path:{type:"string"},
  verdict:{enum:["pass","flag"]},
  findings:{type:"array", items:{type:"object", required:["check","severity"], properties:{
    check:{enum:["bleed-through","recycled-proof-point","manufactured-content","neighbourhood-contradiction","provenance-honesty","state-supersession","hard-exclusion","edge-pair","generic-edge","edge-evidence","cross-library-edge","restated-layer","bundled-atom","atom-rule","bad-event","bad-outcome","omitted-wording"]},
    severity:{enum:["block","warn","defer"]},           // defer: a State supersession the run's STATE POLICY (defer) does not let it write; the suggestion holds the dated line to add
    evidence:{type:"string"}, suggestion:{type:"string"} }}},
  omissions:{type:"array", items:{type:"object", required:["id","ruling"], properties:{   // one per omission the prompt lists for the atom, no others
    id:{type:"string"}, ruling:{enum:["kept","allowed","must-fix"]}, note:{type:"string"} }}} }};

// Gatekeeper agent return (Workflow #3): one gatekeeper per gate unit (2.2.0, proposal G: an author
// group, small groups packed; at most gate.max_atoms atoms per call), one GatekeeperSchema verdict
// per listed atom, "ref_or_uid" verbatim. An atom with no verdict is a flag.
const GateItemSchema = { type:"object", required:["item","verdicts"], properties:{
  item:{type:"string"},                              // the gate unit label the prompt gave: gN (one group), gN+k (gN packed with k more groups), gN#2 (the 2nd unit of a group split over max_atoms); "item:<id>" for an item in no group. Verdicts map to items through ops_path
  verdicts:{type:"array", items: GatekeeperSchema} }};
```

Dropped from wiki-pipeline: `AttachResultSchema` (no attacher; edges are read from both ends) and `SourceMatchSchema` (no backfill; the import built the ledger). `AtomManifestSchema` is replaced by `OpsManifestSchema`.
