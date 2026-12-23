# kb-query formats: citations and answer layouts

`scripts/kb_cite_check.py` checks the citation form below mechanically, and
`scripts/kb_answer_check.py` checks the detail layout of §3.6 against the
findings. Change the form here and in those scripts together, never one alone.

## 1. The citation

One form, two parts.

**Inline**, after the claim it supports: `[<uid>](kb://<uid>)`. The link text
and the `kb://` target are the same uid, character for character. A uid looks
like `kb:client/acme` or `wiki-org:projects/successive/clients/acme`.

**Footnote**, in a `Sources` list at the end of the answer, one line per cited
uid and Document: `- <uid> → <doc_id[:12]> → <raw path>`. `doc_id[:12]` is the
first 12 hex characters of the Document's `doc_id`; the raw path is
Knowledge-Base-relative (`kb/_raw/<library>/…`) exactly as `get_documents`
returned it, spaces included. An atom with several Documents gets several
lines. An atom with none gets `- <uid> → no cited document`. The arrow is the
single character `→`, one space each side.

Regexes (also in `kb_cite_check.py`; `UID = [A-Za-z0-9][^\s\[\]()<>]*`):

```
inline    \[(?P<uid>UID)\]\(kb://(?P=uid)\)
footnote  ^[ \t]*[-*][ \t]+(?P<uid>UID)[ \t]+→[ \t]+((?P<doc>[0-9a-f]{12,64})[ \t]+→[ \t]+(?P<raw>\S.*?)|(?P<none>no cited document))[ \t]*$
```

A citation passes when the atom is visible to the audience and not retired,
every footnote line for it names one of its Documents by `doc_id` prefix and a
raw path that Document holds, and at least one footnote line exists. Two uids
in one claim are two citations side by side. Never invent, shorten or "tidy" a
uid, doc_id or path; copy them from the findings file's rows.

A claim sourced from raw (only with `--raw`) carries the same citation of the
atom it was reached from, followed by the marker `(raw-sourced)`.

## 2. Provenance rules

- A line marked `^[inferred]` or `^[ambiguous]` in the atom is reported as
  such: "(inferred)" or "(ambiguous)" right after the claim. A graph edge the
  findings mark `inferred: true` likewise, with its rule where the findings
  give one.
- A fact reached by a hop may say how, in the findings' own `via` words
  ("reached through its evidence edge"); the role and type come from the
  findings, never from this file or a guess. The answer names no edge type the
  findings do not. A relation is worded by its reading from the end the
  sentence starts at (the findings give both readings); never by the stored
  direction when that reads backwards.
- A **derived relation** (a relationship, a current version, an inclusion
  through a transitive type) is said to be worked out, "(derived: <name>)",
  and each result cites the atoms on its path, not the relation.
- An atom with `lifecycle: disputed` is quoted with its `lifecycle_reason`
  and any open Flag (kind and text) in the same paragraph. Never softened,
  never resolved. A hop onto a superseding or contradicting atom is reported
  as that: both uids, neither dropped.
- A reference past its decay window, or with `expires_on` / `valid_as_of` in
  the findings, is flagged: "reference valid as of <date>" (or "expired
  <date>"). An undated reference needs no flag.
- `Open Questions` lines that bear on a claim are quoted verbatim next to it
  ("proposal", "PoC", "no SOW"). An outcomes section headed expected,
  projected or targeted is reported as that, never as a result.
- Facets of one Entity from different libraries are reported **side by side**:
  one line or sub-bullet per library, each with its own uid and citation,
  labelled with the library. Libraries have no precedence; never merge them
  into one statement and never say which is right.
- A figure is copied verbatim from the findings with its section; never
  rounded, re-derived or combined.
- A gap is stated: "No atom in <libraries> covers X (searched: …)". Say when
  the evidence is lexical-search-only (a full-text run, or a fused run with
  `semantic: off`: "not found", not "not there"), and name
  any hop target reported "not visible or not found" without saying anything
  about it.
- Under a narrowed audience or `libraries`, say so once at the top.

## 3. Layouts

Every layout ends with the `Sources` list. Headings below are literal.

### 3.1 Plain answer (`default` and `inventory` briefs)

```
<one-paragraph answer, each claim followed by its inline citation>

**Detail**                       (only when the question needs it)
- <claim> [uid](kb://uid) (inferred)
- <claim> [uid](kb://uid)

**Where the libraries differ**    (only when facets disagree)
- sales: <claim> [uid](kb://uid)
- sd-artefacts: <claim> [uid](kb://uid)

**Gaps**
- <what was asked and not found, with what was searched>

Scope: audience <name>, libraries <effective list>, <date>.

**Sources**
- <uid> → <doc_id[:12]> → <raw path>
```

### 3.6 Detail answers: `proof`, `status` and `who` briefs without a `view`

Pilot 2 graded kb-query thinner than the vault pipeline on proof, status and
who questions: it dropped claims the atoms it read carried, buried
disagreements, mixed measured and projected figures, gave no timeline on who
questions, and once headlined "two people" over a list of four. This layout
closes those gaps. It never applies to a work view (§3.2–3.4 keep the
contract's layout, hidden counts and footer) and never to `default` or
`inventory` briefs (§3.1).

**What the answer is built from.** The findings carry, per detail brief, a
`### Claims` table and a `### Disagreements` table (retrieval protocol §6).
Every claim row is either in the answer or listed under **Left out** with its
id and a reason; nothing is dropped silently. Claims are taken whole from the
atoms read: the shared ones too (a figure two atoms both state is one claim
per atom, cited to each).

```
<headline: the answer in two to four sentences. A count it states ("four people",
"three case studies") equals the bullets of the section that lists them; a who
answer always states its People count as a number.>

**Evidence**          (proof)  one bullet per claim or claim group, cited
**Status**            (status) where it stands, then what is open, owed or next, cited
**People**            (who)    one bullet per person: name, role as the atom states it,
                               what they did, cited; our own staff under **On our side**

**Measured vs projected**     (whenever a claim carries a figure)
| figure | basis | source |
|---|---|---|
| <figure, verbatim> | measured (<section>) / projected (<section>) / unclear (<why>) | [uid](kb://uid) |

**Where the sources disagree**   (whenever the findings list a disagreement)
- <what>: <library or atom A> says … [uidA](kb://uidA); <B> says … [uidB](kb://uidB). Left open.

**Timeline**          (who, and status when claims are dated)
- YYYY-MM-DD: <event> [uid](kb://uid)        (oldest first; every dated claim)

**Left out**          (only when a claim row is not used)
- c<n>: <why it does not answer the question>

**Gaps** · Scope · **Sources**   (as in 3.1)
```

Rules:

- **Basis.** A figure is *measured* only when its atom states it as an observed
  result (an outcome / results section, a stated measurement); *projected* when
  its section or line is headed or worded expected, projected, targeted,
  estimated, modelled or proposed; *unclear* otherwise (say why: ambiguous
  marker, recycled slide, no stated basis). Never upgrade a basis.
- **Disagreements** get their own section even when §2's side-by-side facets
  already show them: two atoms or two libraries giving different figures,
  dates, durations or states for the same thing; a contradiction or
  supersession edge; a disputed atom and the atom it disputes. Each side keeps
  its own citation; the answer never says which is right.
- **Counts agree.** Count the list after writing it, then write the headline.
- **No process narration.** What was searched belongs in Gaps, one line; the
  body is claims.
- Everything in §1 and §2 still holds: every claim cited, markers kept, figures
  verbatim.

`kb_answer_check.py` checks this mechanically (SKILL step 7): each claim's
`key` is in the answer or its id under Left out; figures sit in the table
under their basis; each disagreement cites both sides in its section; a who
answer has a dated, ordered, complete Timeline and a People count that
matches its list.

### 3.2–3.4 Work views: how the layout is derived

The open-items report, the task report and the entity brief are answered from
kb-graph's work views (`open_items`, `tasks`, `entity_brief`; retrieval
protocol §5d), laid out by the **contract's query file for that view, read at
run time**. The plugin carries none of that file's text: the graph's own
contract decides the buckets, headings, columns, sorting and footer, and a
contract change reaches the answer without a plugin release.

**Where the layout comes from.** kb-query calls `get_contract(<library>,
"queries")` for each effective library (`{file: markdown}`) and takes the file
whose frontmatter `mcp_tool` names the view; it copies the file into the
findings under `### Layout source: <library>/<file> (contract <version>)`
beside the view's result. Which library holds it is the contract's business,
never this file's.

**How the answer is built from the two** (fixed here, the same for every view):

1. **Sections** are the view's buckets that hold rows, in the view's
   `bucket_order`. Each is headed as the query file heads that bucket (its
   heading level and wording, markers included); where the file names no
   heading for a bucket, use the view's `title`. A bucket the view returned
   empty is left out when the file says to omit empty buckets, else shown with
   "none".
2. **Groups** inside a bucket are the view's `groups`, in its order, headed as
   the file's grouping rule says (a group with no parent goes last, under the
   file's name for it).
3. **Rows** use the file's row format (its table columns, in its order, or its
   list form) and are filled **only from the view row's own fields**. A column
   the row does not carry is `—`, never filled from elsewhere; a cell the file
   asks for that only an atom section holds is filled only from a
   section read of that atom, cited. Columns the file drops conditionally
   follow the view's own switches where it has them (the task view's
   `show_due`).
4. **Order** is the view's. The view already applies the contract's sort; the
   answer never re-sorts, re-buckets, re-derives a status or drops a row.
5. **Header and footer counts** come from the view's `summary`, `hidden`,
   `bucket_counts`, `total` and (task view) `scope` / `excluded_by_scope`,
   worded as the file's header and footer rules say. Hidden items are counted,
   never listed: the view hid them.
6. **Never more than the view.** A rule in the query file that needs data the
   view did not return (an inference, a judgement, a status change) is not
   applied; the answer states the view's data as returned.

**Citation rules that override the query file** (§1 and §2 apply in full):

- Every row carries its inline citation `[uid](kb://uid)`: in a table, after
  the row's title in its first column (the file's columns otherwise unchanged);
  in a list, after the item. A group heading that names an atom (a parent
  client, project or workstream) cites it too.
- Every cited uid gets its footnote lines in **Sources** (`get_documents`; in
  the entity brief, the `evidence_for` chain), §1 form. Where the file asks for
  another citation form (wikilinks, plain names), the §1 form replaces it.
- A footer item that names an atom (an overdue task, a disputed atom) cites it.
- §2's provenance rules hold inside every row: `lifecycle: disputed` with its
  reason, `(inferred)` marks, a stale row flagged as the view flags it.
- The answer ends with **Gaps** (the view's `gaps` and `unresolved` where it
  returns them, a view outside the audience or the requested libraries, rows
  whose atom was not readable), **Scope** and **Sources**, as in 3.1.

**When there is no query file** for the view in the effective libraries, the
answer opens with "No contract query file for `<view>` in <libraries>;
stand-in layout." and uses the stand-in below. **When the view's library is
outside the audience or the requested libraries**, the view is not called and
the answer is a gap: "The `<view>` view needs a library outside this scope."

### 3.2 Open items

- **Brief:** `kind: status`, `view: open_items` (the view takes no arguments).
- **View rows:** buckets of `groups` (`{name, key, items}`), each item `{uid,
  title, category, status, status_updated, summary, status_line, lifecycle,
  lifecycle_reason}`; footer data in `summary` (open projects, open client
  pursuits, due in the next 7 days, overdue tasks, needs-review tasks, critical
  flags) and `hidden`; `fidelity` notes what the view could not reproduce and is
  stated once under Scope.
- **Stand-in:** `| item | category | status | status line | uid |`, one table
  per bucket, items grouped by category, each row cited inline, then Gaps,
  Scope and Sources.

### 3.3 Task report

- **Brief:** `kind: status` (or `who` when the question asks who owes what),
  `view: tasks` with the arguments the question gives (`owner`: a name, or
  `all` for every task; `status`; `parent`; `due_before`); no arguments is the
  contract's default scope.
- **View rows:** buckets of `groups` (`{parent, tasks}`; `parent: null` is the
  unattached group), each task `{uid, title, status, owner, due,
  status_updated, parent, parents, blocked_by, last_state, state_age_days,
  stale, overdue, days_overdue, closed?}`; each bucket's `show_due`; `scope`
  (`mode`, `owner`) and `excluded_by_scope` for the header; `hidden` and
  `summary` for the footer. A blocker in `blocked_by` that is cited is cited
  like any row.
- **Stand-in:** `| task | owner | status | due | parent | uid |`, overdue first,
  each row cited, then Gaps, Scope and Sources.

### 3.4 Entity brief

- **Brief:** `kind: default` (`who` or `status` when the question is one of
  those), `view: entity_brief` with the Entity's `eid` (`resolve_alias` resolves the
  name), plus `evidence_for(eid)` for the citation chain.
- **View rows:** `{eid, name, kind, facets, brief_type, …}`, where `brief_type`
  picks the query file's section for that brief (the section whose heading
  names the brief type; a `brief_type` the file has no section for uses the
  stand-in), the fields that brief type adds, and always `unresolved` (open
  questions, disputed atoms), `freshness` and `gaps`, printed even when empty.
  Facets from different libraries stay side by side (§2).
- **Stand-in:** the Entity's name, kind and aliases (cited to one facet), then
  one block per library facet (library, uid, category, lifecycle, the facts
  asked for, each cited), the edges worth knowing with their role, type and
  `inferred` marks, then Gaps, Scope and Sources.

### 3.5 Connections and proof chains

- **"How is X connected to Y"** (`connect` brief, `find_paths`): one line per
  path the findings report, nodes in order, each node cited, each edge written
  `-[<role>/<TYPE>]->` exactly as the findings give it (`(inferred)` where it
  is). Shortest path first; no path within the hop limit is a gap.
- **A proof chain** (`kind: proof` on an entity, `evidence_for`): the claim,
  then its chain as the Sources lines state it (atom → document → raw path).
  Nothing beyond what the facets say is claimed.

