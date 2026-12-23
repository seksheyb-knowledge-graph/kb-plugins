#!/usr/bin/env python3
"""kb_ingest_cost.py: token usage of an ingest run, per note, stage and library.

MEASUREMENT ONLY. Reads the transcripts Claude Code already writes for a
workflow run and (optionally) the batch's work dir. It changes nothing in the
ingest, makes no model call, has no graph access, and writes only the files
named by --out and --markdown.

A workflow run lives at
  ~/.claude/projects/<project-slug>/<session-id>/subagents/workflows/<wf_id>/
    journal.jsonl            {"type":"started","agentId","label","phase"} ...
                             {"type":"result","agentId","result":{...}}  (no usage, no model)
    agent-<agentId>.jsonl    one transcript per agent; assistant lines carry
                             message.usage and message.model
    agent-<agentId>.meta.json  {"agentType","description","model",...}

One API response with several content blocks is written as several assistant
lines that repeat the same message.id and the same usage. Summing every line
would double or triple count, so usage is taken once per message.id.

Labels (kb mode; see skills/kb-ingest/references/workflow-templates.md):
  triage:<id>  revise:<id>  author:<id>[:retry<k>]   -> that note
  identity:<library>:b<n>[:retry]                    -> shared (a batch of names)
  gate:<atom>                                        -> the note whose atom it gated
                                                        (atom-map.json; before 1.1.0)
  gate:<item>[#k][:retry]                            -> that note (one gatekeeper per
                                                        item, 1.1.0)
  author:<sub-batch>:gN[:retry<k>]                   -> an author group of that sub-batch
                                                        (groups.json of <work>/<sub-batch>,
                                                        kb_author_groups.py): shared when it
                                                        holds several notes. <sub-batch> is
                                                        the work dir's name (the template's
                                                        A.batchId). Group labels g1, g2 ...
                                                        repeat in every sub-batch, so the
                                                        group is keyed on (sub-batch, gid).
  author:gN[:retry<k>]                               -> a bare group label (runs before 1.2.0):
                                                        the sub-batch is read from the agent's
                                                        own prompt ("reason: ingest <sub-batch>",
                                                        else the work path), else from the
                                                        majority of its workflow (one workflow
                                                        = one sub-batch). With neither, the
                                                        group is shared under "sub-batch
                                                        unknown" and per-note rows are
                                                        flagged unreliable.
Wiki mode adds author:gN / gate:gN(k) when the work dir holds a groups.json:
a group of several notes is shared, a group of one is that note. Any other
label (attach:, fix:, match:, an unknown atom) is listed as unmapped and still
counted in the grand total.

Several sub-batches. Pass every sub-batch's work dir (--work repeatable, or --work-glob
"<kb>/_state/work/<run>.*"). Items, atom maps and groups are loaded per work dir; a group is
looked up under its own sub-batch only. The result carries "per_note_reliable" and
"per_note_warnings": false (and a warning in the markdown) when a bare group label could not be
tied to one sub-batch, so its tokens sit under Shared instead of on the wrong notes. Per-note
totals + Shared + unmapped always equal the grand total ("reconciliation").

Scoping to one run. A session that ran several batches holds all their workflows, so
--session-dir alone mixes them. Nothing in a workflow names its batch (item ids such
as i001 repeat from batch to batch), but every transcript line carries a timestamp, so
a run is selected by time: --since / --until (ISO 8601; a time without an offset is UTC)
keep the workflows whose first transcript line falls in that window. --since-work reads
the --work dir's batch.json "started_at" (the batch's own start) as --since. Workflows
with no timestamp are dropped when a window is given, and counted in the summary as
"workflows_skipped". Without any of these flags every workflow is read, as before.

Labels added in 2.2.0 (old labels above still map):
  triage:<id>+N                                      -> packed triage, one agent for <id> and N
                                                        more notes: shared ("triage-pack:<id>+N");
                                                        +0 is that note
  author:<sub-batch>:gNsM[:retry<k>]                 -> chain segment M of family group gN: the
                                                        segment's items (groups[].segments[M-1] of
                                                        groups.json, or a gNsM group entry), else
                                                        costed as group gN
  gate:<sub-batch>:gN[sM][:retry]                    -> one gatekeeper per author group: that group
                                                        (a group of one is its note)

USD (E1). Each agent's usage is priced per model with --prices (default
references/prices.default.json: {"models": {<model-id prefix>: {input, output, cache_read,
cache_creation[, cache_creation_1h]}}}, USD per million tokens; a flat {model: {...}} file such
as an older prices.json also loads). A model id is priced by the longest key that is a
whole-segment prefix of it (claude-opus-5-5 prices claude-opus-5-5 and claude-opus-5-5-<x>; the
family key claude-opus prices a later Opus); a bare alias (sonnet) reads as claude-sonnet. The
1-hour share of cache creation (usage.cache_creation.ephemeral_1h_input_tokens) is priced at
cache_creation_1h when the file has it. A model with no key is counted as $0 and listed in
"unpriced_models". Claude Code's own "<synthetic>" messages (an API error such as a usage
limit, written as an assistant line) carry no tokens: an agent with only those failed. Added keys (the token keys above are unchanged):
  usd                  {prices_file, total, by_stage_model[{stage, model, agents, tokens, usd}],
                        by_model[...], unpriced_models}; stages[].usd and agents[].usd as well
  usd_per_agent        mean USD of a first-pass agent per rate key (triage, identity, revision,
                        author_opus, author_sonnet, gate): the shape of kb-pipeline.json's
                        cost.usd_per_agent, which Checkpoint 1's projection reads
  per_registered_note  {registered, authored, tokens_per_registered, tokens_per_authored,
                        usd_per_registered, usd_per_authored}. Registered = distinct raw paths of
                        the manifest.json new + changed rows of every --run and --work dir (a work
                        dir with no manifest: its batch.json items); authored = items routed
                        "author" in the batch.json files (a deferred item counted once)
  rework               {first_author_pass, author_retry, reauthor, scoped_gate, fix (each
                        {agents, tokens, usd}), rework_tokens, rework_usd, share_tokens, share_usd}.
                        First pass = author agents that are none of: author_retry (label
                        author:…:retry<k>, an in-workflow self-validation retry), reauthor (a
                        fix-round re-author, kb_wf_script.py author --retry: the prompt carries
                        "RETRY for this item"), scoped_gate (gate prompt carries "SCOPED RE-GATE"),
                        fix (a fix: label). share = rework ÷ first author pass
  peak_agents          {peak, at, agents_timed}: most agents in flight at once, from each
                        agent's first and last transcript timestamp (the agents read, so scope
                        with --since/--until to one run)
  projection           with --project only (below)

Projection (Checkpoint 1's projected-cost line). --project <plan.json> takes the planned agent
counts per rate key, {"triage": n, "identity": n, "revision": n, "author_opus": n,
"author_sonnet": n, "gate": n, "notes": n} ("notes" optional, for a per-note figure), and prices
them with usd_per_agent from --rates (an earlier --out JSON, or a flat {key: USD} file), else
kb_tuning's cost.usd_per_agent. With no --session-dir / --workflow-dir it reads no transcript
and prints {"projected_usd", "per_note", "rows", "missing_rates", "rates_from"}; with them the
projection is added to the measured result and uses that run's own rates unless --rates.

Exit codes: 0 done | 2 bad arguments, unreadable work dir or prices file, or a planned stage
with no rate | 3 no agent transcript found. stdout: one JSON summary line.
"""
import argparse
import datetime
import glob
import json
import os
import re
import statistics
import sys

FIELDS = ("input", "output", "cache_read", "cache_creation")
USAGE_KEYS = {"input": "input_tokens", "output": "output_tokens",
              "cache_read": "cache_read_input_tokens",
              "cache_creation": "cache_creation_input_tokens"}
NOTE_STAGES = ("triage", "revise", "author", "gate")


# ----- reading ---------------------------------------------------------------

def _jsonl(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except ValueError:
                    continue
    except OSError:
        return


def _json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def workflow_dirs(session_dirs, workflow_dirs_):
    out = []
    for d in workflow_dirs_:
        out.append(d)
    for s in session_dirs:
        base = os.path.join(s, "subagents", "workflows")
        if os.path.isdir(base):
            for name in sorted(os.listdir(base)):
                p = os.path.join(base, name)
                if os.path.isdir(p):
                    out.append(p)
    seen, uniq = set(), []
    for d in out:
        key = os.path.realpath(d)
        if key not in seen:
            seen.add(key)
            uniq.append(d)
    return uniq


_INGEST_RE = re.compile(r"reason:\s*ingest\s+([^\s\"'`\\]+)")
_WORKPATH_RE = re.compile(r"_state/work/([^/\s\"'`\\]+)/")


def sub_batch_hint(text):
    """The sub-batch (work dir name) a workflow prompt names: the author prompt's
    ``reason: ingest <sub-batch>`` line, else the first ``_state/work/<sub-batch>/`` path
    (gate and triage prompts carry only paths). None when it names none."""
    if not isinstance(text, str):
        return None
    m = _INGEST_RE.search(text) or _WORKPATH_RE.search(text)
    return m.group(1) if m else None


def _user_text(e):
    c = (e.get("message") or {}).get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return " ".join(b.get("text", "") for b in c if isinstance(b, dict) and isinstance(b.get("text"), str))
    return ""


RETRY_MARK = "RETRY for this item"          # author prompt of a --retry (fix) run
SCOPED_MARK = "SCOPED RE-GATE"              # gate prompt of a Checkpoint 2 scoped re-gate


def read_agent(path):
    """Usage of one agent transcript, counted once per message.id. -> dict: ``usage``
    (FIELDS totals), ``messages``, ``models``, ``by_model`` ({model: FIELDS + ``cache_1h``,
    the 1-hour share of cache creation}), ``first_ts``, ``last_ts``, ``hint`` (the
    sub-batch the first prompt names, or None) and ``marks`` (``retry`` / ``scoped``
    when the first prompt is a fix-round re-author or a scoped re-gate)."""
    per_msg, order = {}, []
    models, first_ts, last_ts, anon = [], None, None, 0
    hint, seen_user, marks = None, False, set()
    for e in _jsonl(path):
        ts = e.get("timestamp")
        if ts:
            first_ts = ts if first_ts is None or ts < first_ts else first_ts
            last_ts = ts if last_ts is None or ts > last_ts else last_ts
        if e.get("type") == "user" and not seen_user:
            seen_user = True
            text = _user_text(e)
            hint = sub_batch_hint(text)
            if RETRY_MARK in text:
                marks.add("retry")
            if SCOPED_MARK in text:
                marks.add("scoped")
        if e.get("type") != "assistant":
            continue
        m = e.get("message") or {}
        u = m.get("usage")
        if not isinstance(u, dict):
            continue
        mid = m.get("id")
        if not mid:
            anon += 1
            mid = "anon-%d" % anon
        row = {f: int(u.get(USAGE_KEYS[f]) or 0) for f in FIELDS}
        split = u.get("cache_creation") if isinstance(u.get("cache_creation"), dict) else {}
        row["cache_1h"] = int(split.get("ephemeral_1h_input_tokens") or 0)
        mod = m.get("model") or ""
        if mid not in per_msg:
            order.append(mid)
            per_msg[mid] = (mod, row)
        else:  # same response repeated per content block: keep the largest
            old = per_msg[mid][1]
            per_msg[mid] = (per_msg[mid][0] or mod, {f: max(old[f], row[f]) for f in row})
        if mod and mod not in models:
            models.append(mod)
    tot = {f: sum(per_msg[i][1][f] for i in order) for f in FIELDS}
    by_model = {}
    for i in order:
        mod, row = per_msg[i]
        acc = by_model.setdefault(mod, {f: 0 for f in FIELDS + ("cache_1h",)})
        for f in acc:
            acc[f] += row[f]
    return {"usage": tot, "messages": len(order), "models": models, "by_model": by_model,
            "first_ts": first_ts, "last_ts": last_ts, "hint": hint, "marks": sorted(marks)}


def read_workflow(wf):
    """[{agent_id, label, phase, usage..., models}] for one workflow dir."""
    labels = {}
    for e in _jsonl(os.path.join(wf, "journal.jsonl")):
        if e.get("type") == "started" and e.get("agentId"):
            labels[e["agentId"]] = (e.get("label") or "", e.get("phase") or "")
    rows = []
    try:
        names = sorted(os.listdir(wf))
    except OSError:
        return rows
    for n in names:
        if not (n.startswith("agent-") and n.endswith(".jsonl")):
            continue
        aid = n[len("agent-"):-len(".jsonl")]
        meta = _json(os.path.join(wf, "agent-%s.meta.json" % aid), {}) or {}
        label, phase = labels.get(aid, ("", ""))
        if not label:
            label = meta.get("description") or ""
        phase = phase or meta.get("workflowPhase") or ""
        r = read_agent(os.path.join(wf, n))
        models, by_model = r["models"], r["by_model"]
        meta_model = meta.get("pickedEffortModel") or meta.get("model")
        if not models and meta_model:
            models = [meta_model]
        if "" in by_model:                   # usage lines with no model: the meta's model
            by_model.setdefault(meta_model or "unknown", {f: 0 for f in by_model[""]})
            moved = by_model.pop("")
            for f, v in moved.items():
                by_model[meta_model or "unknown"][f] += v
        rows.append({"agent_id": aid, "label": label, "phase": phase,
                     "workflow": os.path.basename(wf), "messages": r["messages"],
                     "models": models, "by_model": by_model, "marks": r["marks"],
                     "agent_type": meta.get("agentType"),
                     "first_ts": r["first_ts"], "last_ts": r["last_ts"], "sub_hint": r["hint"],
                     **r["usage"]})
    # one workflow = one sub-batch: an agent whose own prompt names none takes the workflow's majority
    votes = {}
    for r in rows:
        if r["sub_hint"]:
            votes[r["sub_hint"]] = votes.get(r["sub_hint"], 0) + 1
    major = max(sorted(votes), key=lambda k: votes[k]) if votes else None
    for r in rows:
        r["sub_batch"] = r["sub_hint"] or major
    return rows


def parse_ts(text):
    """An ISO 8601 time as an aware datetime (no offset = UTC), or None."""
    if not isinstance(text, str) or not text:
        return None
    try:
        t = datetime.datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)


def in_window(rows, since, until):
    """True when the workflow's first transcript timestamp lies in [since, until]."""
    stamps = [t for t in (parse_ts(r["first_ts"]) for r in rows) if t]
    if not stamps:
        return False
    start = min(stamps)
    return (since is None or start >= since) and (until is None or start <= until)


# ----- mapping ---------------------------------------------------------------

UNKNOWN_SUB = "sub-batch unknown"
_GID_RE = re.compile(r"^g\d+(?:s\d+)?$")       # a group, or a chain segment of one (g3s2)
_SEG_RE = re.compile(r"^(g\d+)s\d+$")


class Mapper:
    """Maps agent labels to notes. ``work`` is one work dir, a list of them, or None; each
    sub-batch's groups are kept apart (``self.groups[sub][gid]``, ``sub`` = the work dir's
    name) so ``g1`` of one sub-batch is never read as ``g1`` of another."""

    def __init__(self, mode, work, library):
        self.mode = mode
        self.library_override = library
        self.items = {}      # item id -> {raw_path, library, family}
        self.atom_item = {}  # atom key -> set(item id)
        self.groups = {}     # sub-batch -> {gid: [item ids]}
        self.raw_item = {}   # raw path -> item id
        self.work_found = False
        self.unreliable = {}  # owner -> why (bare group labels that name no sub-batch)
        self.registered = set()   # raw paths (else ids) of the run manifests' new + changed rows
        self.authored = set()     # raw paths (else ids) of items routed author
        self.authored_known = False
        works = [] if not work else ([work] if isinstance(work, str) else list(work))
        self.works = works
        for w in works:
            self._load(w)

    def add_manifest(self, path):
        """Register the new + changed rows of a manifest.json (a run's or a sub-batch's)."""
        man = _json(path, None)
        if not isinstance(man, dict):
            return 0
        n = 0
        for key in ("new", "changed"):
            for r in man.get(key) or []:
                if isinstance(r, dict) and (r.get("raw_path") or r.get("id")):
                    self.registered.add(r.get("raw_path") or r.get("id"))
                    n += 1
        return n

    def _load(self, work):
        sub = os.path.basename(os.path.normpath(work))
        batch = _json(os.path.join(work, "batch.json"), None)
        items = _json(os.path.join(work, "items.json"), None)
        rows = []
        if isinstance(batch, dict) and isinstance(batch.get("items"), list):
            rows = [{"id": r.get("id"), "raw_path": r.get("raw_path"),
                     "library": r.get("library"), "family": r.get("family"),
                     "route": r.get("route")}
                    for r in batch["items"] if isinstance(r, dict)]
            self.authored_known = True
        elif isinstance(items, list):
            rows = [{"id": r.get("id"), "raw_path": r.get("rawPath"),
                     "library": None, "family": r.get("fam"), "route": None}
                    for r in items if isinstance(r, dict)]
        for r in rows:
            if r["id"]:
                self.items[r["id"]] = r
                if r["raw_path"]:
                    self.raw_item[r["raw_path"]] = r["id"]
            key = r["raw_path"] or r["id"]
            if key and r.get("route") == "author":
                self.authored.add(key)
        if not self.add_manifest(os.path.join(work, "manifest.json")):
            for r in rows:                      # no manifest: the batch's items were registered
                if r["raw_path"] or r["id"]:
                    self.registered.add(r["raw_path"] or r["id"])
        self.work_found = self.work_found or bool(rows) or isinstance(batch, dict)
        amap = _json(os.path.join(work, "atom-map.json"), []) or []
        for row in amap if isinstance(amap, list) else []:
            item = row.get("item") or self.raw_item.get(row.get("raw_path"))
            if not item:
                continue
            keys = list(row.get("refs_or_uids") or [])
            if row.get("staged_path"):
                keys.append(row["staged_path"])
            for k in keys:
                if not isinstance(k, str):
                    continue
                base = k.split("/")[-1]
                if base.lower().endswith(".md"):
                    base = base[:-3]
                for key in (k, base):
                    self.atom_item.setdefault(key, set()).add(item)
        groups = _json(os.path.join(work, "groups.json"), []) or []
        if isinstance(groups, dict):          # kb mode: kb_author_groups.py output
            groups = groups.get("groups") or []
        for g in groups if isinstance(groups, list) else []:
            if g.get("gid") and isinstance(g.get("items"), list):
                self.groups.setdefault(sub, {})[g["gid"]] = list(g["items"])
                # 2.2.0 chain segments, in order: segment k of gN is labelled gNs<k>
                for k, seg in enumerate(g.get("segments") or [], 1):
                    if isinstance(seg, dict) and isinstance(seg.get("items"), list):
                        self.groups[sub].setdefault("%ss%d" % (g["gid"], k), list(seg["items"]))

    def library_of(self, item):
        r = self.items.get(item) or {}
        return self.library_override or r.get("library") or "unknown"

    def family_of(self, item):
        return (self.items.get(item) or {}).get("family")

    def _multi(self):
        return len(self.groups) > 1

    def classify(self, label, sub_batch=None):
        """-> (stage, kind, owner). kind: note | shared | unmapped. ``sub_batch`` is the
        sub-batch the agent's workflow names (read from its prompt), used only for a bare
        group label; a label that carries its own sub-batch wins."""
        m = re.match(r"^triage:(.+)\+(\d+)$", label)       # packed triage (2.2.0): one agent, 1+N notes
        if m:
            n = int(m.group(2))
            if n == 0:
                return self._note("triage", m.group(1))
            return "triage", "shared", "triage-pack:%s+%d (%d notes)" % (m.group(1), n, n + 1)
        m = re.match(r"^(triage|revise):(.+)$", label)
        if m:
            return self._note(m.group(1), m.group(2))
        m = re.match(r"^author:(.+?)(?::retry\d+)?$", label)
        if m:
            return self._note_or_group("author", m.group(1), sub_batch)
        m = re.match(r"^identity:(?:([^:]+):)?(b\d+)(?::retry\d*)?$", label)
        if m:
            name = "identity:%s%s" % ((m.group(1) + ":") if m.group(1) else "", m.group(2))
            return "identity", "shared", name
        m = re.match(r"^gate:(.+)$", label)
        if m:
            return self._gate(m.group(1), sub_batch)
        stage = label.split(":", 1)[0] if ":" in label else "other"
        return stage or "other", "unmapped", label

    def _note(self, stage, item):
        if self.items and item not in self.items:
            return stage, "unmapped", "%s:%s" % (stage, item)
        return stage, "note", item

    def _note_or_group(self, stage, rest, sub_batch=None):
        if ":" in rest:                                 # <sub-batch>:<gid>
            sub, gid = rest.rsplit(":", 1)
            return self._group(stage, sub, gid, True)
        if _GID_RE.match(rest) or any(rest in g for g in self.groups.values()):
            return self._bare_group(stage, rest, sub_batch)
        return self._note(stage, rest)

    def _bare_group(self, stage, gid, sub_batch):
        """A group label with no sub-batch (a run before the label carried it)."""
        if sub_batch:
            return self._group(stage, sub_batch, gid, True)
        seg = _SEG_RE.match(gid)
        holders = [s for s, g in self.groups.items() if gid in g or (seg and seg.group(1) in g)]
        if len(self.groups) <= 1 and holders:           # one work dir: the old, unambiguous case
            return self._group(stage, holders[0], gid, False)
        if len(holders) == 1:                           # only one loaded sub-batch has this group id
            return self._group(stage, holders[0], gid, True)
        owner = "group:%s (%s)" % (gid, UNKNOWN_SUB)
        self.unreliable[owner] = ("bare group label %s names no sub-batch (no prompt hint, %d loaded "
                                  "sub-batches hold it)" % (gid, len(holders)))
        return stage, "shared", owner

    def _group(self, stage, sub, gid, qualify):
        its = (self.groups.get(sub) or {}).get(gid)
        seg = _SEG_RE.match(gid)
        if its is None and seg and seg.group(1) in (self.groups.get(sub) or {}):
            # a chain segment (gNsM, 2.2.0) that groups.json lists only under its family gN:
            # its tokens belong to that family's notes, so it is costed as the family
            gid = seg.group(1)
            its = self.groups[sub][gid]
        if its is None:
            # the group is not in a loaded work dir: keep it apart per (sub-batch, gid), never as a note
            owner = "group:%s:%s (work dir not loaded)" % (sub, gid)
            if self.groups:
                self.unreliable[owner] = "no groups.json for sub-batch %s" % sub
            return stage, "shared", owner
        if len(its) == 1:
            return stage, "note", its[0]
        name = "%s:%s" % (sub, gid) if (qualify or self._multi()) else gid
        return stage, "shared", "group:%s (%d notes)" % (name, len(its))

    def _gate(self, rest, sub_batch=None):
        m = re.match(r"^(?:(.+):)?(g\d+)\(\d+\)$", rest)   # wiki mode: gate:[<sub-batch>:]gN(k)
        if m and (m.group(1) or any(m.group(2) in g for g in self.groups.values())):
            if m.group(1):
                return self._group("gate", m.group(1), m.group(2), True)
            return self._bare_group("gate", m.group(2), sub_batch)
        # kb mode 2.2.0: one gatekeeper per author group (gate:<sub-batch>:gN[sM][:retry])
        m = re.match(r"^(?:(.+):)?(g\d+(?:s\d+)?)(?::retry\d*)?$", rest)
        if m and (m.group(1) or self.groups):
            if m.group(1):
                return self._group("gate", m.group(1), m.group(2), True)
            return self._bare_group("gate", m.group(2), sub_batch)
        # kb mode since 1.1.0: one gatekeeper per item (gate:<item>[#k][:retry])
        m = re.match(r"^([^:#]+)(?:#\d+)?(?::retry)?$", rest)
        if m and m.group(1) in self.items:
            return "gate", "note", m.group(1)
        hit = self.atom_item.get(rest)
        if hit and len(hit) == 1:
            return "gate", "note", next(iter(hit))
        return "gate", "unmapped", "gate:%s" % rest


# ----- totals ----------------------------------------------------------------

def _zero():
    return {f: 0 for f in FIELDS}


def _add(a, b):
    for f in FIELDS:
        a[f] += b[f]


def _tot(a):
    a["total"] = sum(a[f] for f in FIELDS)
    a["non_cache_read"] = a["total"] - a["cache_read"]
    return a


# ----- prices (USD) ----------------------------------------------------------

DEFAULT_PRICES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              "references", "prices.default.json")
PRICE_FIELDS = ("input", "output", "cache_read", "cache_creation")


def load_prices(path):
    """{model key: {input, output, cache_read, cache_creation[, cache_creation_1h]}} in USD per
    million tokens. Accepts ``{"models": {...}}`` or a flat ``{model: {...}}`` (non-dict values
    such as ``source`` are skipped). Raises ValueError when no model has the four prices."""
    data = _json(path, None)
    if not isinstance(data, dict):
        raise ValueError("prices file unreadable: %s" % path)
    table = data.get("models") if isinstance(data.get("models"), dict) else data
    out = {}
    for k, v in table.items():
        if isinstance(v, dict) and all(isinstance(v.get(f), (int, float)) for f in PRICE_FIELDS):
            out[str(k).lower()] = {f: float(v[f]) for f in v if isinstance(v.get(f), (int, float))}
    if not out:
        raise ValueError("no model prices in %s" % path)
    return out


def price_key(model, prices):
    """The prices key for a model id: the longest key that is a whole-segment prefix of the id
    (a provider prefix such as ``us.anthropic.`` is dropped; a bare alias ``opus`` reads as
    ``claude-opus``). None when no key matches."""
    m = str(model or "").lower().strip()
    if "claude-" in m:
        m = m[m.index("claude-"):]
    elif m and not m.startswith("claude"):
        m = "claude-" + m
    best = None
    for k in prices:
        if m == k or m.startswith(k + "-"):
            if best is None or len(k) > len(best):
                best = k
    return best


def usd_of(by_model, prices, unpriced=None):
    """USD of one agent's per-model usage. Models with no price add nothing and are
    collected in ``unpriced``. Cache creation is split into its 5-minute and 1-hour parts
    when the price table has ``cache_creation_1h``."""
    total = 0.0
    for model, u in (by_model or {}).items():
        k = price_key(model, prices)
        if k is None:
            if unpriced is not None and sum(u.get(f, 0) for f in FIELDS):
                unpriced.add(model or "unknown")
            continue
        p = prices[k]
        one_h = min(u.get("cache_1h", 0), u["cache_creation"]) if "cache_creation_1h" in p else 0
        total += (u["input"] * p["input"] + u["output"] * p["output"]
                  + u["cache_read"] * p["cache_read"]
                  + (u["cache_creation"] - one_h) * p["cache_creation"]
                  + one_h * p.get("cache_creation_1h", 0.0)) / 1e6
    return total


def family(model):
    m = str(model or "").lower()
    for f in ("opus", "sonnet", "haiku", "fable", "mythos"):
        if f in m:
            return f
    return "other"


def main_model(a):
    """The model that carried most of an agent's tokens (its first recorded model on a tie)."""
    bm = a.get("by_model") or {}
    if bm:
        return max(bm, key=lambda k: (sum(bm[k][f] for f in FIELDS), -list(bm).index(k)))
    return (a.get("models") or ["unknown"])[0]


# rate keys of kb_tuning's ``cost.usd_per_agent`` (the Checkpoint 1 projection)
RATE_KEYS = ("triage", "identity", "revision", "author_opus", "author_sonnet", "gate")


def rate_key(stage, model):
    if stage == "revise":
        return "revision"
    if stage == "author":
        return "author_opus" if family(model) in ("opus", "fable", "mythos") else "author_sonnet"
    return stage if stage in RATE_KEYS else None


def rework_kind(a):
    """None for first-pass work; else the kind of rework an agent is: ``author_retry`` (an
    in-workflow self-validation retry, label ``author:…:retry<k>``), ``reauthor`` (a fix-round
    re-author: ``kb_wf_script.py author --retry``, prompt carries the RETRY block), ``scoped_gate``
    (a Checkpoint 2 scoped re-gate) or ``fix`` (a ``fix:`` label)."""
    label, marks = a.get("label") or "", a.get("marks") or []
    if a["stage"] == "author":
        if "retry" in marks:
            return "reauthor"
        if re.search(r":retry\d+$", label):
            return "author_retry"
        return None
    if a["stage"] == "gate" and "scoped" in marks:
        return "scoped_gate"
    if a["stage"] == "fix":
        return "fix"
    return None


def peak_concurrency(agents):
    """Most agents running at once, from each agent's first and last transcript timestamp.
    -> {"peak", "at", "agents_timed"}; an agent with no timestamp is left out."""
    ev = []
    for a in agents:
        t0, t1 = parse_ts(a.get("first_ts")), parse_ts(a.get("last_ts"))
        if t0 is None:
            continue
        ev.append((t0, 1))
        ev.append((t1 or t0, -1))
    ev.sort(key=lambda e: (e[0], -e[1]))          # a start at the same instant as an end overlaps it
    cur = peak = 0
    at = None
    for t, d in ev:
        cur += d
        if cur > peak:
            peak, at = cur, t
    return {"peak": peak, "at": at.isoformat() if at else None, "agents_timed": len(ev) // 2}


def _r(x, n=4):
    return round(x, n) if isinstance(x, float) else x


def money(agents, prices, mapper, prices_path):
    """USD by stage and model, per note, rework share and the per-agent rates."""
    unpriced = set()
    by_sm, by_model, rates, rework = {}, {}, {}, {}
    total = 0.0
    for a in agents:
        a["usd"] = usd_of(a.get("by_model"), prices, unpriced)
        total += a["usd"]
        for model, u in (a.get("by_model") or {}).items():
            tok = sum(u[f] for f in FIELDS)
            usd = usd_of({model: u}, prices)
            row = by_sm.setdefault((a["stage"], model), {"stage": a["stage"], "model": model,
                                                         "agents": 0, "tokens": 0, "usd": 0.0})
            row["agents"] += 1 if model == main_model(a) else 0
            row["tokens"] += tok
            row["usd"] += usd
            mrow = by_model.setdefault(model, {"model": model, "price_key": price_key(model, prices),
                                               "agents": 0, "tokens": 0, "usd": 0.0})
            mrow["agents"] += 1 if model == main_model(a) else 0
            mrow["tokens"] += tok
            mrow["usd"] += usd
        rk = rate_key(a["stage"], main_model(a))
        if rk and not rework_kind(a):
            r = rates.setdefault(rk, [0, 0.0])
            r[0] += 1
            r[1] += a["usd"]
        kind = rework_kind(a) or ("first_author_pass" if a["stage"] == "author" else None)
        if kind:
            w = rework.setdefault(kind, {"agents": 0, "tokens": 0, "usd": 0.0})
            w["agents"] += 1
            w["tokens"] += a["total"]
            w["usd"] += a["usd"]
    first = rework.get("first_author_pass", {"agents": 0, "tokens": 0, "usd": 0.0})
    parts = {k: rework.get(k, {"agents": 0, "tokens": 0, "usd": 0.0})
             for k in ("author_retry", "reauthor", "scoped_gate", "fix")}
    rw_tok = sum(p["tokens"] for p in parts.values())
    rw_usd = sum(p["usd"] for p in parts.values())
    reg = len(mapper.registered)
    auth = len(mapper.authored) if mapper.authored_known else None
    grand_tok = sum(a["total"] for a in agents)
    return {
        "usd": {
            "prices_file": prices_path,
            "total": _r(total, 2),
            "by_stage_model": [dict(r, usd=_r(r["usd"])) for r in
                               sorted(by_sm.values(), key=lambda r: (r["stage"], r["model"]))],
            "by_model": [dict(r, usd=_r(r["usd"])) for r in sorted(by_model.values(), key=lambda r: r["model"])],
            "unpriced_models": sorted(unpriced),
        },
        "usd_per_agent": {k: _r(rates[k][1] / rates[k][0]) for k in RATE_KEYS if k in rates},
        "usd_per_agent_basis": {k: rates[k][0] for k in RATE_KEYS if k in rates},
        "per_registered_note": {
            "registered": reg or None, "authored": auth,
            "tokens_per_registered": (grand_tok // reg) if reg else None,
            "tokens_per_authored": (grand_tok // auth) if auth else None,
            "usd_per_registered": _r(total / reg) if reg else None,
            "usd_per_authored": _r(total / auth) if auth else None,
        },
        "rework": {
            "first_author_pass": {k: _r(v) for k, v in first.items()},
            **{k: {kk: _r(vv) for kk, vv in v.items()} for k, v in parts.items()},
            "rework_tokens": rw_tok, "rework_usd": _r(rw_usd),
            "share_tokens": _r(rw_tok / first["tokens"]) if first["tokens"] else None,
            "share_usd": _r(rw_usd / first["usd"]) if first["usd"] else None,
        },
    }


def project(plan, rates, notes=None):
    """Projected USD of a planned run: ``plan`` is {rate key: planned agents}; ``rates`` is
    usd_per_agent ({rate key: USD}). -> {"rows", "total", "missing_rates", "per_note"}."""
    rows, total, missing = [], 0.0, []
    for k, n in plan.items():
        if not isinstance(n, (int, float)) or n <= 0:
            continue
        r = rates.get(k)
        if not isinstance(r, (int, float)):
            missing.append(k)
            continue
        rows.append({"stage": k, "agents": n, "usd_per_agent": r, "usd": _r(n * r, 2)})
        total += n * r
    return {"rows": rows, "total": _r(total, 2), "missing_rates": sorted(missing),
            "notes": notes, "per_note": _r(total / notes, 3) if notes else None}


def build(agents, mapper, n_items):
    notes, shared, libs, stages = {}, {}, {}, {}
    unmapped, unmapped_tot, grand = [], _zero(), _zero()
    for a in agents:
        _add(grand, a)
        st = stages.setdefault(a["stage"], {"agents": 0, "totals": [], **_zero()})
        st["agents"] += 1
        _add(st, a)
        st["totals"].append(sum(a[f] for f in FIELDS))
        if a["kind"] == "note":
            n = notes.setdefault(a["owner"], {"item": a["owner"], "agents": 0,
                                              "stages": {}, **_zero()})
            n["agents"] += 1
            _add(n, a)
            s = n["stages"].setdefault(a["stage"], {"agents": 0, **_zero()})
            s["agents"] += 1
            _add(s, a)
        elif a["kind"] == "shared":
            s = shared.setdefault((a["owner"], a["stage"]),
                                  {"name": a["owner"], "agents": 0,
                                   "stage": a["stage"], **_zero()})
            s["agents"] += 1
            _add(s, a)
        else:
            unmapped.append(a["label"])
            _add(unmapped_tot, a)
    note_rows = []
    for item, n in sorted(notes.items()):
        n["library"] = mapper.library_of(item)
        n["family"] = mapper.family_of(item)
        for s in n["stages"].values():
            _tot(s)
        note_rows.append(_tot(n))
        lb = libs.setdefault(n["library"], {"library": n["library"], "notes": 0,
                                            "agents": 0, **_zero()})
        lb["notes"] += 1
        lb["agents"] += n["agents"]
        _add(lb, n)
    stage_rows = []
    for name, st in sorted(stages.items()):
        totals = st.pop("totals")
        st["stage"] = name
        st["median_agent_total"] = int(statistics.median(totals)) if totals else 0
        stage_rows.append(_tot(st))
    per_note_stage = {}
    for name in NOTE_STAGES:
        vals = [n["stages"][name]["total"] for n in note_rows if name in n["stages"]]
        if vals:
            per_note_stage[name] = {"notes": len(vals), "median": int(statistics.median(vals)),
                                    "total": sum(vals)}
    nt = [n["total"] for n in note_rows]
    shared_rows = [_tot(s) for s in sorted(shared.values(), key=lambda r: (r["name"], r["stage"]))]
    grand = _tot(grand)
    sh_total = sum(r["total"] for r in shared_rows)
    note_total = sum(nt)
    unm_total = _tot(unmapped_tot)["total"]
    warnings = ["%s: %s" % (k, v) for k, v in sorted(mapper.unreliable.items())]
    return {
        "notes": note_rows,
        "libraries": [_tot(v) for v in sorted(libs.values(), key=lambda r: r["library"])],
        "shared": shared_rows,
        "stages": stage_rows,
        "per_note_stage": per_note_stage,
        "per_note_median_total": int(statistics.median(nt)) if nt else None,
        "unmapped": sorted(set(unmapped)),
        "unmapped_total": unm_total,
        "per_note_reliable": not warnings,
        "per_note_warnings": warnings,
        "reconciliation": {"notes": note_total, "shared": sh_total, "unmapped": unm_total,
                           "grand_total": grand["total"],
                           "adds_up": note_total + sh_total + unm_total == grand["total"]},
        "grand_total": grand,
        "items_in_run": n_items,
        "grand_total_per_item_mean": (grand["total"] // n_items) if n_items else None,
    }


# ----- markdown --------------------------------------------------------------

def _fmt(n):
    return "{:,}".format(n)


def markdown(res):
    g = res["grand_total"]
    L = ["# Ingest cost (measured)", "",
         "Agents %d, notes mapped %d, items in run %s. Grand total %s tokens "
         "(input %s, output %s, cache read %s, cache creation %s)." % (
             len(res["agents"]), len(res["notes"]), res["items_in_run"] or "n/a",
             _fmt(g["total"]), _fmt(g["input"]), _fmt(g["output"]),
             _fmt(g["cache_read"]), _fmt(g["cache_creation"])), "",
         "## Per stage", "",
         "| Stage | Agents | Model | Median agent total | Total | Input | Output | Cache read | Cache creation |",
         "|---|---:|---|---:|---:|---:|---:|---:|---:|"]
    models = {}
    for a in res["agents"]:
        for m in a["models"]:
            models.setdefault(a["stage"], [])
            if m not in models[a["stage"]]:
                models[a["stage"]].append(m)
    for s in res["stages"]:
        L.append("| %s | %d | %s | %s | %s | %s | %s | %s | %s |" % (
            s["stage"], s["agents"], ", ".join(models.get(s["stage"], [])) or "not recorded",
            _fmt(s["median_agent_total"]), _fmt(s["total"]), _fmt(s["input"]),
            _fmt(s["output"]), _fmt(s["cache_read"]), _fmt(s["cache_creation"])))
    L += ["", "## Per library", "", "| Library | Notes | Agents | Total | Input | Output | Cache read | Cache creation |",
          "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for r in res["libraries"]:
        L.append("| %s | %d | %d | %s | %s | %s | %s | %s |" % (
            r["library"], r["notes"], r["agents"], _fmt(r["total"]), _fmt(r["input"]),
            _fmt(r["output"]), _fmt(r["cache_read"]), _fmt(r["cache_creation"])))
    L += ["", "## Per note", ""]
    if not res.get("per_note_reliable", True):
        L += ["**Per-note rows are unreliable:** some author groups could not be tied to one "
              "sub-batch (bare `gN` labels from before labels carried the sub-batch, and no "
              "prompt or work dir named it). Their tokens are under Shared. Use the totals.", ""]
        L += ["- %s" % w for w in res["per_note_warnings"]] + [""]
    L += ["Stage columns are token totals of agents that map to the note alone. "
          "Identity batches and multi-note groups are under Shared, never split.", "",
          "| Item | Library | Family | Triage | Revise | Author | Gate | Total |",
          "|---|---|---|---:|---:|---:|---:|---:|"]
    for n in res["notes"]:
        cells = [_fmt(n["stages"][s]["total"]) if s in n["stages"] else "" for s in NOTE_STAGES]
        L.append("| %s | %s | %s | %s | %s |" % (n["item"], n["library"], n["family"] or "", " | ".join(cells), _fmt(n["total"])))
    L += ["", "## Shared", ""]
    if res["shared"]:
        L += ["| Name | Stage | Agents | Total | Input | Output | Cache read | Cache creation |",
              "|---|---|---:|---:|---:|---:|---:|---:|"]
        for s in res["shared"]:
            L.append("| %s | %s | %d | %s | %s | %s | %s | %s |" % (
                s["name"], s["stage"], s["agents"], _fmt(s["total"]), _fmt(s["input"]),
                _fmt(s["output"]), _fmt(s["cache_read"]), _fmt(s["cache_creation"])))
    else:
        L.append("None.")
    L += ["", "## Unmapped labels", ""]
    L += ["- `%s`" % u for u in res["unmapped"]] or ["None."]
    if res.get("usd"):
        L += _money_md(res)
    return "\n".join(L) + "\n"


def _usd(x):
    return "n/a" if x is None else "${:,.2f}".format(x)


def _money_md(res):
    u, pn, rw, pk = res["usd"], res["per_registered_note"], res["rework"], res["peak_agents"]
    L = ["", "## Cost (USD)", "",
         "Priced with `%s`. Total **%s**." % (os.path.basename(u["prices_file"] or ""), _usd(u["total"])), "",
         "| Stage | Model | Agents | Tokens | Cost |", "|---|---|---:|---:|---:|"]
    for r in u["by_stage_model"]:
        L.append("| %s | %s | %d | %s | %s |" % (r["stage"], r["model"], r["agents"], _fmt(r["tokens"]), _usd(r["usd"])))
    if u["unpriced_models"]:
        L += ["", "Not priced (no key in the prices file; counted as $0): %s." % ", ".join(
            "`%s`" % m for m in u["unpriced_models"])]
    L += ["", "- **Per note:** %s per registered note (%s), %s per authored note (%s); "
          "tokens %s per registered, %s per authored." % (
              _usd(pn["usd_per_registered"]), pn["registered"] or "n/a",
              _usd(pn["usd_per_authored"]), pn["authored"] if pn["authored"] is not None else "n/a",
              _fmt(pn["tokens_per_registered"]) if pn["tokens_per_registered"] else "n/a",
              _fmt(pn["tokens_per_authored"]) if pn["tokens_per_authored"] else "n/a")]
    share = rw["share_tokens"]
    L += ["- **Rework:** %s of the first author pass's tokens (first pass %s; in-workflow author "
          "retries %s, fix-round re-authors %s, scoped re-gates %s, fix agents %s); %s." % (
              "{:.0%}".format(share) if share is not None else "n/a",
              _fmt(rw["first_author_pass"]["tokens"]), _fmt(rw["author_retry"]["tokens"]),
              _fmt(rw["reauthor"]["tokens"]), _fmt(rw["scoped_gate"]["tokens"]),
              _fmt(rw["fix"]["tokens"]), _usd(rw["rework_usd"]))]
    L += ["- **Peak agents:** %d in flight%s (from transcript start and end times)." % (
        pk["peak"], " at %s" % pk["at"] if pk["at"] else "")]
    if res.get("usd_per_agent"):
        L += ["- **USD per agent** (first-pass agents; the `cost.usd_per_agent` block of "
              "kb-pipeline.json): " + ", ".join("%s %s" % (k, v) for k, v in res["usd_per_agent"].items()) + "."]
    return L


# ----- main ------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(description="Token usage per note, stage and library from workflow transcripts (read-only).")
    ap.add_argument("--session-dir", action="append", default=[],
                    help="a session dir holding subagents/workflows/ (repeatable)")
    ap.add_argument("--workflow-dir", action="append", default=[],
                    help="one workflow dir holding journal.jsonl and agent-*.jsonl (repeatable)")
    ap.add_argument("--work", action="append", default=[],
                    help="a sub-batch's work dir (batch.json, atom-map.json, groups.json; items.json "
                         "in wiki mode). Repeatable: pass every sub-batch of the run, so a group "
                         "(g1, g2 ...) is read in its own sub-batch")
    ap.add_argument("--work-glob", action="append", default=[],
                    help="a glob of work dirs, e.g. '<kb>/_state/work/b-2026-12-06-b.*' (repeatable)")
    ap.add_argument("--since", help="keep only workflows that started at or after this ISO time "
                                    "(no offset = UTC)")
    ap.add_argument("--until", help="keep only workflows that started at or before this ISO time")
    ap.add_argument("--since-work", action="store_true",
                    help="use --work's batch.json started_at as --since (one batch's run)")
    ap.add_argument("--mode", choices=("kb", "wiki"), default="kb")
    ap.add_argument("--library", help="library name to report (wiki mode has none recorded)")
    ap.add_argument("--run", action="append", default=[],
                    help="a run dir (<kb>/_state/work/<run-id>): its manifest.json new + changed rows "
                         "are the registered notes, and its batch.json sub_batches are added as --work "
                         "(repeatable)")
    ap.add_argument("--prices", default=DEFAULT_PRICES,
                    help="prices JSON, USD per million tokens per model key "
                         "(default: references/prices.default.json)")
    ap.add_argument("--project", help="projection: a plan JSON {triage, identity, revision, author_opus, "
                                      "author_sonnet, gate: planned agents[, notes]}; with no transcript "
                                      "flags only the projection is computed")
    ap.add_argument("--rates", help="for --project: an earlier --out JSON (its usd_per_agent) or a "
                                    "{rate key: USD} file; default: kb_tuning cost.usd_per_agent")
    ap.add_argument("--out", help="full JSON result")
    ap.add_argument("--markdown", help="markdown report")
    args = ap.parse_args(argv)

    plan = None
    if args.project:
        plan = _json(args.project, None)
        if isinstance(plan, dict) and isinstance(plan.get("agents"), dict):
            plan = dict(plan["agents"], notes=plan.get("notes"))
        if not isinstance(plan, dict):
            print(json.dumps({"error": "--project is not a JSON object: %s" % args.project, "exit": 2}))
            return 2
        if not (args.session_dir or args.workflow_dir):
            return _project_only(args, plan)

    try:
        prices = load_prices(args.prices)
    except ValueError as e:
        print(json.dumps({"error": str(e), "exit": 2}))
        return 2

    works = []
    for rd in args.run:
        if not os.path.isdir(rd):
            print(json.dumps({"error": "not a directory: %s" % rd, "exit": 2}))
            return 2
        for sb in (_json(os.path.join(rd, "batch.json"), {}) or {}).get("sub_batches") or []:
            name = sb if isinstance(sb, str) else (sb or {}).get("batch") or (sb or {}).get("id")
            p = os.path.join(os.path.dirname(os.path.normpath(rd)), str(name)) if name else None
            if p and os.path.isdir(p) and p not in works:
                works.append(p)

    for d in args.session_dir + args.workflow_dir:
        if not os.path.isdir(d):
            print(json.dumps({"error": "not a directory: %s" % d, "exit": 2}))
            return 2
    works += [w for w in args.work if w not in works]
    for pat in args.work_glob:
        hit = sorted(d for d in glob.glob(os.path.expanduser(pat)) if os.path.isdir(d))
        if not hit:
            print(json.dumps({"error": "--work-glob matched no directory: %s" % pat, "exit": 2}))
            return 2
        works += [d for d in hit if d not in works]
    for w in works:
        if not os.path.isdir(w):
            print(json.dumps({"error": "not a directory: %s" % w, "exit": 2}))
            return 2

    since = until = None
    for flag, val in (("--since", args.since), ("--until", args.until)):
        if val and parse_ts(val) is None:
            print(json.dumps({"error": "%s is not an ISO 8601 time: %s" % (flag, val), "exit": 2}))
            return 2
    since, until = parse_ts(args.since), parse_ts(args.until)
    if args.since_work:
        if not works:
            print(json.dumps({"error": "--since-work needs --work", "exit": 2}))
            return 2
        stamps = [parse_ts((_json(os.path.join(w, "batch.json"), {}) or {}).get("started_at")) for w in works]
        if any(t is None for t in stamps):
            bad = next(w for w, t in zip(works, stamps) if t is None)
            print(json.dumps({"error": "no started_at in %s" % os.path.join(bad, "batch.json"),
                              "exit": 2}))
            return 2
        started = min(stamps)                      # the earliest sub-batch's start
        since = max(since, started) if since else started
    if since and until and since > until:
        print(json.dumps({"error": "--since is after --until", "exit": 2}))
        return 2

    dirs = workflow_dirs(args.session_dir, args.workflow_dir)
    skipped = 0
    mapper = Mapper(args.mode, works, args.library)
    for rd in args.run:
        mapper.add_manifest(os.path.join(rd, "manifest.json"))
    agents = []
    for wf in dirs:
        wf_rows = read_workflow(wf)
        if (since or until) and not in_window(wf_rows, since, until):
            skipped += 1
            continue
        for a in wf_rows:
            stage, kind, owner = mapper.classify(a["label"], a.get("sub_batch"))
            a.update(stage=stage, kind=kind, owner=owner)
            _tot(a)
            agents.append(a)
    if not agents:
        print(json.dumps({"error": "no agent transcript found", "workflows": len(dirs) - skipped,
                          "workflows_skipped": skipped, "exit": 3}))
        return 3

    res = build(agents, mapper, len(mapper.items) or None)
    stamps = [a["first_ts"] for a in agents if a["first_ts"]]
    res.update(mode=args.mode, workflows=len(dirs) - skipped, workflows_skipped=skipped,
               since=since.isoformat() if since else None,
               until=until.isoformat() if until else None, work_found=mapper.work_found,
               first_ts=min(stamps) if stamps else None,
               last_ts=max(a["last_ts"] for a in agents if a["last_ts"]) if stamps else None)
    res.update(money(agents, prices, mapper, args.prices))
    res["peak_agents"] = peak_concurrency(agents)
    stage_usd = {}
    for a in agents:
        stage_usd[a["stage"]] = stage_usd.get(a["stage"], 0.0) + a["usd"]
    for s in res["stages"]:
        s["usd"] = _r(stage_usd.get(s["stage"], 0.0))
    if plan is not None:
        rates = _rates(args.rates) if args.rates else res["usd_per_agent"]
        res["projection"] = project({k: v for k, v in plan.items() if k != "notes"}, rates or {},
                                    plan.get("notes"))
    res["agents"] = [dict({k: a[k] for k in ("label", "stage", "kind", "owner", "workflow", "agent_id",
                                             "sub_batch", "models", "messages", "input", "output", "cache_read",
                                             "cache_creation", "total", "first_ts", "last_ts")},
                          usd=_r(a["usd"], 6), rework=rework_kind(a), model=main_model(a))
                     for a in agents]
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(res, fh, indent=2)
    if args.markdown:
        with open(args.markdown, "w", encoding="utf-8") as fh:
            fh.write(markdown(res))
    pn = res["per_registered_note"]
    print(json.dumps({"agents": len(agents), "workflows": len(dirs) - skipped,
                      "workflows_skipped": skipped, "notes": len(res["notes"]),
                      "shared": len(res["shared"]), "unmapped": len(res["unmapped"]),
                      "per_note_reliable": res["per_note_reliable"],
                      "total_tokens": res["grand_total"]["total"], "total_usd": res["usd"]["total"],
                      "usd_per_registered": pn["usd_per_registered"],
                      "usd_per_authored": pn["usd_per_authored"],
                      "rework_share": res["rework"]["share_tokens"],
                      "peak_agents": res["peak_agents"]["peak"],
                      "unpriced_models": res["usd"]["unpriced_models"],
                      "projected_usd": (res.get("projection") or {}).get("total"),
                      "out": args.out, "markdown": args.markdown}))
    return 0


def _rates(path):
    """usd_per_agent from an earlier --out JSON, or a flat {rate key: USD} file."""
    d = _json(path, None)
    if isinstance(d, dict) and isinstance(d.get("usd_per_agent"), dict):
        d = d["usd_per_agent"]
    return {k: v for k, v in (d or {}).items() if isinstance(v, (int, float))} if isinstance(d, dict) else {}


def _project_only(args, plan):
    """--project with no transcripts: price a planned run (Checkpoint 1's projected-cost line)."""
    if args.rates:
        rates, basis = _rates(args.rates), args.rates
        if not rates:
            print(json.dumps({"error": "no usd_per_agent rates in %s" % args.rates, "exit": 2}))
            return 2
    else:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import kb_tuning                                  # late: the only plugin import here
        rates = dict((kb_tuning.merged().get("cost") or {}).get("usd_per_agent") or {})
        basis = "kb_tuning cost.usd_per_agent"
    res = project({k: v for k, v in plan.items() if k != "notes"}, rates, plan.get("notes"))
    res["rates_from"] = basis
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump({"projection": res}, fh, indent=2)
    print(json.dumps({"projected_usd": res["total"], "per_note": res["per_note"],
                      "missing_rates": res["missing_rates"], "rates_from": basis,
                      "rows": res["rows"], "out": args.out}))
    return 2 if res["missing_rates"] else 0


if __name__ == "__main__":
    sys.exit(main())
