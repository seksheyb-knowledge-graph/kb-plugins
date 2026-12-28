#!/usr/bin/env python3
"""
kb_identity_prepass.py — resolve what needs no agent before the identity step,
batch what does (per library), and keep a verdict cache.

Ported from wiki-pipeline's ``identity_prepass.py`` (docs/cli.md, "Neighbourhoods,
identity, contract"). Changes: the alias table is ``packs/alias-table.json`` from
``kb_neighbourhoods.py`` (``[{eid, kind, name, aliases, facets: [{uid, library,
category, title}]}]``); an ``existing`` resolution carries ``eid`` and, when the
Entity has a facet in the name's library, that facet's ``uid`` (else ``uid: null``:
the author creates a facet there); names are keyed and batched per library
(identity tests differ per library); the cache is ``<kb>/_state/identity-cache.json``
keyed by library, then normalised name; ``--vault`` became ``--kb``.

Subcommands:

  prepass  triage output + alias table (+ guards, cache, non-entity list) →
           prepass.json: ``resolved`` (no agent), ``batches`` (per library, for the
           identity agent), ``folded`` (strict normalised variants),
           ``alias_collisions`` (``[{key, alias_of, name_or_title_of, matches}]``).
  merge    prepass.json + identity-agent result files → identities.json, one
           IdentitySchema row per (library, name), mechanically validated; names
           left unresolved go to ``identity-retry-ask.json`` beside ``--out``. A
           valid result row for a name the pre-pass settled from the cache replaces
           the cached row (a fresh verdict beats a cached one); the summary lists
           them under ``cache_overridden``. ``--extra-alias-table <path>``
           (repeatable) joins another alias table to ``--alias-table`` by eid: an
           ``existing`` row whose eid is an Entity created after the batch's table
           was built (a previous sub-batch's promote) is accepted once the table
           rebuilt after that promote is passed (3a b.19).
  commit   identities.json (after Checkpoint 1) → the cache. Never caches ``new``
           nor mechanical verdicts. Each ``--override`` ("[<library>:]Name=<resolution>",
           "...=existing:<eid>" or "...=new:kb:<category>/<slug>") also rewrites the
           matching rows of identities.json (resolution; eid and the library's facet
           uid for existing, cleared otherwise; ``new:<uid>`` writes a ``new_proposal``
           {proposed_uid, kind = the uid's category, evidence "operator override",
           aliases}), so ``owners``, the seed plan and the author items see the
           operator's call (learning #68, 3a b.18); stdout lists them under
           ``rewritten``. An override also settles a name merge left in
           ``unresolved`` (it becomes an identities row, ``via: override``).
           ``--extra-alias-table`` as for merge.
  overrides  ``--work W``: the authors' own identity calls (3a b.16, b.17). Lists every
           ``create_atom`` of an identity category of its library (the manifest's
           ``identity_categories`` / ``identity_gate.categories``) and every
           ``attach_facet`` in ``W/staging/*.ops.json`` that no approved identities
           row covers (a ``new`` row's proposed uid, name or alias; an ``existing``
           row with ``uid: null``, by its facet ref, name or eid) as
           ``author_overrides: [{item, op, library, category, ref, title, eid,
           verdict_was}]`` (``verdict_was``: the identities row of that title, or
           ``none``), also written to ``W/author-overrides.json``. Run after the
           authors (Workflow #2), before assemble. Exit 1 when any.
  owners   identities.json + the items routed author → which item creates each new
           Entity and which point at it (``creates`` / ``pointsAt`` per item), skipping
           items not authored; new Entities only dropped items mention are listed
           under ``orphaned`` (override them to no-atom). Learning #17. An ``existing``
           row with ``uid: null`` gets one owner too: it creates the library's new facet
           under the ref ``kb:<kind>/<slug>-<library>`` and attaches it to the eid; the
           owners row adds ``eid`` and ``facet: true`` (learning #69).
  compare  old verdicts (journal or JSON) vs identities.json → verdict diff.

Resolution order for each (library, name), first hit wins:
  1. alias table, exact normalised match to ONE Entity → existing; failing that,
     the space-stripped key ("Sana Life" → "sanalife", learning #22). A match (here
     or in step 2) to an Entity with no facet in the name's library goes to the agent
     with ``note: "facet-missing: ..."`` instead (learning #69). A key shared with a
     guard (a non-identity Entity from ``alias-guards.json``), with a second Entity,
     or an alias that is another Entity's name/title (``alias_collisions`` in the
     output) goes to the agent with ``note: "guard-match|ambiguous|alias-collision:
     <eid> (<field> '<value>'); ..."`` (learning #62). Resolved rows say in ``notes``
     which field matched (``match_field``: name, alias or title)
  2. email / bare domain: local part or domain label vs the alias table
     (one Entity → existing), else non-entity
  3. bot names, then the tool/platform list → non-entity
  4. a carried item's row (3a b.20): ``kb_route.py move --to next`` copied the
     source's identity rows into this sub-batch's ``identities.json``; a ``new``
     row (or one the carry mapped onto the source's ref) of a name a carried item
     (``batch.json`` ``carried_from``) mentions is kept as is (``via: carried-new``
     / ``carried``, ``carried_from``), never asked again. ``--work`` (default:
     ``--out``'s folder) names the sub-batch
  5. cache (no-atom verdict: reused unless a new kind of document names it or
     the TTL passed; existing: reused while its eid is still in the alias table).
     A cached no-atom verdict (not a person's) is NOT reused when a mentioning
     item's raw body names the name as the addressee or client ("prepared for X",
     "use cases for X", "transforming X", "delivered for X", "Client: X", a short
     title line "… for X"): the name goes to the agent with ``note: "cache-reask:
     ..."`` (3a b.18, b.19); ``cache_reask`` lists them
  6. everything else → agent, folded by strict normalised variant and packed
     into batches of related names of ONE library

Ontology v2 (contract 2.0). One Entity holds a facet per library, and a category
may have another name in another library (the org libraries' ``organisation`` = the
private library's ``client``; ``pursuit`` = ``project``; ``capability:practice`` =
``practice``):
the contract's ``aligned_categories`` and kb-graph's ``config/kinds.yaml``, read through
``kb_vocab`` (``--contract-dir``, env ``KBGRAPH_CONTRACT_DIR``, config, else
``get_contract``; unreadable = the Entity kind is used as is). A ``facet-missing`` note
names the category the Entity would take in the name's library, or says that no
category of that library is the same kind of thing. ``owners`` makes a facet's ref in
the library's category (``kb:organisation/<slug>-<library>`` for an Entity of kind
``client``) and adds ``category`` to every owners row. Triage ``entities`` may be
names or ``{name, category}`` objects (the name is used).

Items triage did not find atom-worthy (and ``injection_suspected`` items) are
skipped: they are dropped, so their names need no verdict (learning #13). Every
resolved row carries ``items``, the raw paths that mention the name (learning #16).

Exit: 0 clean · 1 ``merge`` left names unresolved, a result row is unplaceable,
a bad ``--override``, the cache or identities.json changed under ``commit``, or
``overrides`` found author overrides ·
2 an input file is missing (an ``existing`` override without the alias table) ·
3 nothing to resolve / compare / scan.
"""
import argparse
import datetime
import hashlib
import json
import re
import sys
import unicodedata
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
PLUGIN_DIR = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402
import kb_vocab  # noqa: E402

# no-working-relationship: a person who fails the person identity test (learning #15);
# cached for PERSON_NO_ATOM_TTL_DAYS only, so a contact who becomes real is re-asked soon.
NO_ATOM = {"prospect", "social-proof", "prime-vendor", "no-working-relationship"}
PERSON_NO_ATOM = "no-working-relationship"
PERSON_NO_ATOM_TTL_DAYS = 30
RESOLUTIONS = NO_ATOM | {"existing", "new", "non-entity"}
CACHEABLE = NO_ATOM | {"existing"}
MECHANICAL_VIAS = ("alias-table", "alias-squash", "email-alias", "email-local-part", "domain-label", "email",
                   "domain", "bot", "tool-list")
CACHE_VERSION = 2

CORP_SUFFIX = {"pvt", "private", "ltd", "limited", "inc", "incorporated", "llc", "llp",
               "corp", "corporation", "co", "company", "gmbh", "plc", "ag", "sa",
               "pte", "kk", "bv", "srl"}
ARTICLES = {"the"}
INITIALS_SKIP = {"the", "of", "and", "for"}
GENERIC_MAILBOX = {"info", "sales", "support", "admin", "hello", "team", "contact",
                   "billing", "accounts", "noreply", "no-reply", "donotreply",
                   "notifications", "mailer-daemon", "careers", "hr", "office"}
BOT_RE = re.compile(r"\b(notetaker|note taker|fireflies|otter ai|read ai|fathom|"
                    r"meeting bot|noreply|no reply|do not reply|mailer daemon|bot)\b")
EMAIL_RE = re.compile(r"^[^@\s<>\"]+@[^@\s<>\"]+\.[^@\s<>\"]+$")
NAMED_EMAIL_RE = re.compile(r'^\s*"?([^"<>]+?)"?\s*<([^<>\s]+@[^<>\s]+)>\s*$')
DOMAIN_RE = re.compile(r"^(?:https?://)?(?:www\.)?([a-z0-9-]+(?:\.[a-z0-9-]+)+)(?:/\S*)?$", re.I)
SECOND_LEVEL = {"co", "com", "org", "net", "gov", "ac", "edu", "nic"}
PROPOSED_UID_RE = re.compile(r"^kb:[a-z0-9][a-z0-9-]*/[a-z0-9][a-z0-9._-]*$")


class InputMissing(Exception):
    """A required input file is absent (exit 2)."""


# ------------------------------------------------------------ normalisation

def norm(s):
    """Case/punctuation/suffix-insensitive key. 'The Organic World Pvt. Ltd.' -> 'organic world'."""
    s = unicodedata.normalize("NFKC", str(s)).casefold().replace("&", " and ")
    s = re.sub(r"[^\w\s]|_", " ", s)
    toks = s.split()
    while toks and toks[0] in ARTICLES:
        toks.pop(0)
    while toks and toks[-1] in CORP_SUFFIX:
        toks.pop()
    return " ".join(toks)


def squash(s):
    return norm(s).replace(" ", "")


def tokens(s):
    return set(norm(s).split())


def initials(s):
    t = [w for w in norm(s).split() if w not in INITIALS_SKIP]
    return "".join(w[0] for w in t) if len(t) >= 2 else ""


def sha(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- I/O helpers

def load_json(path, default=None):
    p = Path(path)
    if not p.exists():
        if default is not None:
            return default
        raise InputMissing(f"missing {p}")
    return json.loads(p.read_text(encoding="utf-8"))


# ----------------------------------------------------------------- alias index

def _facet_libraries(f):
    if f.get("library"):
        return [f["library"]]
    return list(f.get("libraries") or [])


class AliasIndex:
    """norm(name|alias|facet title) -> {eid}. Ambiguous keys (>1 eid) never auto-resolve.

    ``guards`` (``packs/alias-guards.json`` rows ``{eid, kind, name, aliases, titles}``,
    Entities of non-identity kinds, learning #62) join the keys only to make them
    ambiguous: a key a guard shares is never resolved, it goes to the agent. Every key
    remembers which field of which Entity produced it (``sources``), and a key that is
    one Entity's alias and another Entity's name or title is an ``alias_collision``."""

    def __init__(self, table, guards=None, isolated=()):
        if not isinstance(table, list):
            raise ValueError("alias table must be a JSON list")
        self.isolated, self._scoped = set(isolated), {}
        self.rows = [r for r in table if isinstance(r, dict) and r.get("eid")]
        self.eids = {r["eid"] for r in self.rows}
        self.kinds = {r.get("kind") for r in self.rows if r.get("kind")}
        self.by_eid = {r["eid"]: r for r in self.rows}
        self.by_key, self.by_squash = {}, {}
        self.src, self.src_squash = {}, {}          # key -> {eid: [(field, value)]}
        if isinstance(guards, dict):
            guards = guards.get("guards")
        self.guards = [g for g in guards or [] if isinstance(g, dict) and g.get("eid")
                       and g["eid"] not in self.eids]
        self.guard_eids = {g["eid"] for g in self.guards}
        self.guard_kind = {g["eid"]: g.get("kind") for g in self.guards}
        for r in self.rows:
            for field, n in self.fields(r):
                self._add(r["eid"], field, n)
        for g in self.guards:
            for field, n in self.fields(g, guard=True):
                self._add(g["eid"], field, n)
        self.collisions = self._collisions()
        self.collision_keys = {c["key"] for c in self.collisions}

    def scoped(self, library):
        """The index a name of ``library`` is matched against (``kblib.scope_alias_rows``):
        this index itself when no library is isolated. A non-identity guard carries no
        library, so an isolated library has none (the write layer still checks its own)."""
        if not self.isolated:
            return self
        if library not in self._scoped:
            self._scoped[library] = AliasIndex(
                kblib.scope_alias_rows(self.rows, library, self.isolated),
                None if library in self.isolated else self.guards)
        return self._scoped[library]

    def _add(self, eid, field, n):
        k = norm(n)
        if not k:
            return
        q = k.replace(" ", "")
        self.by_key.setdefault(k, set()).add(eid)
        self.by_squash.setdefault(q, set()).add(eid)
        for m, key in ((self.src, k), (self.src_squash, q)):
            lst = m.setdefault(key, {}).setdefault(eid, [])
            if (field, n) not in lst:
                lst.append((field, n))

    @staticmethod
    def fields(r, guard=False):
        out = [("name", r.get("name") or "")]
        out += [("alias", str(a)) for a in (r.get("aliases") or [])]
        out += [("title", f.get("title") or "") for f in (r.get("facets") or [])
                if isinstance(f, dict)]
        out += [("title", str(t)) for t in (r.get("titles") or [])]
        return [(f, n) for f, n in out if n]

    def _collisions(self):
        """Keys that are an alias of one identity Entity and the name or title of a
        different Entity (identity or guard): ExampleGroup's alias ExampleAgency vs the client ExampleAgency."""
        out = []
        for key, by in sorted(self.src.items()):
            alias_of = sorted(e for e, fs in by.items()
                              if e in self.eids and any(f == "alias" for f, _ in fs))
            named = sorted(e for e, fs in by.items()
                           if any(f in ("name", "title") for f, _ in fs))
            if any(x != y for x in alias_of for y in named):
                out.append({"key": key, "alias_of": alias_of, "name_or_title_of": named,
                            "matches": self.describe(key)})
        return out

    def describe(self, key, squashed=False):
        """'ent:a (alias 'ExampleAgency'); ent:b (name 'ExampleAgency', guard case-study)' for a key."""
        by = (self.src_squash if squashed else self.src).get(key) or {}
        parts = []
        for eid in sorted(by):
            what = ", ".join(f"{f} {v!r}" for f, v in by[eid])
            if eid in self.guard_eids:
                what += f", guard {self.guard_kind.get(eid) or 'non-identity'}"
            parts.append(f"{eid} ({what})")
        return "; ".join(parts)

    def resolvable(self, eids):
        """True when ``eids`` names ONE identity Entity, no guard and no collision."""
        return bool(eids) and len(eids) == 1 and not (set(eids) & self.guard_eids)

    @staticmethod
    def names(r):
        return [n for _, n in AliasIndex.fields(r)]

    def exact(self, name):
        return self.by_key.get(norm(name)) or None

    def facet_in(self, eid, library):
        """uid of the Entity's single-library facet in ``library``, else None."""
        hits = sorted(f["uid"] for f in (self.by_eid.get(eid, {}).get("facets") or [])
                      if isinstance(f, dict) and f.get("uid")
                      and _facet_libraries(f) == [library])
        return hits[0] if hits else None

    def facets_of(self, eid):
        return {f.get("uid"): _facet_libraries(f)
                for f in (self.by_eid.get(eid, {}).get("facets") or []) if isinstance(f, dict)}

    def candidates(self, name, limit=3):
        """Loose hints only (never a verdict): token subset either way, or acronym."""
        nt, ini = tokens(name), norm(name).replace(" ", "")
        out = []
        for r in self.rows:
            for n in self.names(r):
                tt = tokens(n)
                if not tt or not nt:
                    continue
                sub = (nt < tt or tt < nt) and max(map(len, nt & tt or {""})) >= 4
                acr = len(ini) >= 3 and ini == initials(n)
                if sub or acr:
                    out.append(r["eid"])
                    break
        return out[:limit]


def existing_row(eids, name, library, via, idx, notes=None, key=None, squashed=False):
    """A resolved ``existing`` row when exactly one identity Entity matched (no guard),
    else None. ``key`` (default ``norm(name)``) names what matched, for the notes."""
    if not idx.resolvable(eids):
        return None                     # ambiguous or a guard -> agent
    eid = next(iter(eids))
    k = norm(name) if key is None else key
    what = ", ".join(f"{f} {v!r}" for f, v in
                     ((idx.src_squash if squashed else idx.src).get(k) or {}).get(eid, []))
    matched = f"matched {eid}'s {what}" if what else f"matched {eid}"
    return {"name": name, "library": library, "resolution": "existing", "eid": eid,
            "uid": idx.facet_in(eid, library), "via": via,
            "match_field": (((idx.src_squash if squashed else idx.src).get(k) or {})
                            .get(eid) or [(None, None)])[0][0],
            "notes": f"{notes or f'{via}: normalised match to an Entity name/alias'}; {matched}"}


_VOCABS = {}


def library_vocab(library, contract_dir=None):
    """The library's ``kb_vocab.Vocab`` (cached), or None when it cannot be read."""
    key = (library, str(contract_dir or ""))
    if key not in _VOCABS:
        try:
            _VOCABS[key] = kb_vocab.load(library, contract_dir=contract_dir)
        except Exception:          # noqa: BLE001 — soft: the kind is used as is
            _VOCABS[key] = None
    return _VOCABS[key]


def category_for_kind(kind, library, contract_dir=None):
    """The category an Entity of ``kind`` takes in ``library``: the same-named
    category, else one of the same kind (kinds.yaml), else an aligned one (the
    contract's aligned_categories). ``""`` when the library's categories are known and
    none fits; None when they cannot be read."""
    v = library_vocab(library, contract_dir)
    if v is None or not v.categories or not kind:
        return None
    cats = list(v.categories)
    if kind in cats:
        return kind
    if v.kinds:
        same = v.kinds.categories_for_kind(kind, cats)
        if same:
            return same[0]
    al = [c for c in cats if v.aligned(c, kind)]
    return al[0] if al else ""


def facet_missing_note(eid, via, idx, library=None, contract_dir=None):
    libs = sorted({lib for ls in idx.facets_of(eid).values() for lib in ls})
    note = (f"facet-missing: {eid} has facets in {', '.join(libs) or 'no library'}; "
            f"{via} matched the name only. Apply this library's identity test: existing "
            "(uid null, the author adds a facet here) only if it passes, else a no-atom "
            "verdict")
    kind = _eid_kind(eid)
    if library and kind:
        cat = category_for_kind(kind, library, contract_dir)
        if cat:
            note += f"; a {kind} Entity takes category {cat} in {library}"
        elif cat == "":
            note += (f"; kind-mismatch: no {library} category is a {kind}, so this name is "
                     "another thing with the same name unless the source says otherwise")
    return note


# --------------------------------------------------------- non-entity detection

def load_nonentities(plugin_default, kb_file):
    d = load_json(plugin_default, {"tools": []})
    tools = {norm(t) for t in d.get("tools", [])}
    v = load_json(kb_file, {}) if kb_file else {}
    tools |= {norm(t) for t in v.get("add", [])}
    tools -= {norm(t) for t in v.get("remove", [])}
    return tools


def domain_label(host):
    parts = host.lower().split(".")
    if len(parts) >= 3 and parts[-2] in SECOND_LEVEL:
        return parts[-3]
    return parts[-2]


def classify_mechanical(name, library, idx, tools):
    """Return a resolved row, or None to continue down the chain."""
    raw = name.strip()
    named = NAMED_EMAIL_RE.match(raw)
    if named:
        display, addr = named.group(1), named.group(2)
        hit = idx.exact(display)
        if hit and (r := existing_row(hit, name, library, "alias-table", idx, key=norm(display))):
            return r
        raw = addr
    if EMAIL_RE.match(raw):
        local = raw.partition("@")[0]
        full = idx.exact(raw)
        if full and (r := existing_row(full, name, library, "email-alias", idx)):
            return r
        if local.lower() not in GENERIC_MAILBOX:
            lk = norm(re.sub(r"[._+\-]+", " ", local))
            hit = idx.by_key.get(lk)
            if hit and (r := existing_row(hit, name, library, "email-local-part", idx, key=lk)):
                return r
        return {"name": name, "library": library, "resolution": "non-entity", "via": "email",
                "notes": "email address with no alias-table match; no atom"}
    m = DOMAIN_RE.match(raw)
    if m and " " not in raw:
        dl = domain_label(m.group(1))
        hit = idx.by_squash.get(dl)
        if hit and (r := existing_row(hit, name, library, "domain-label", idx, key=dl,
                                      squashed=True)):
            return r
        return {"name": name, "library": library, "resolution": "non-entity", "via": "domain",
                "notes": "bare domain with no alias-table match; no atom"}
    n = norm(name)
    if BOT_RE.search(n):
        return {"name": name, "library": library, "resolution": "non-entity", "via": "bot",
                "notes": "meeting/mail bot or no-reply sender; no atom"}
    if n in tools:
        return {"name": name, "library": library, "resolution": "non-entity", "via": "tool-list",
                "notes": "tool/platform on the non-entity list; no atom"}
    return None


# ------------------------------------------------------------------- the cache

def cache_path(kb):
    return Path(kb) / kblib.STATE_DIRNAME / "identity-cache.json"


def _file_sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def load_cache(kb):
    """(cache, sha of the file or None). ``entries`` = {library: {norm name: entry}}."""
    p = cache_path(kb)
    if not p.exists():
        return {"version": CACHE_VERSION, "entries": {}}, None
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("entries"), dict):
        raise ValueError(f"{p} is not an identity cache")
    return data, _file_sha(p)


def cache_hit(entry, mentions, idx, library, today, ttl_days):
    """None, or the resolved fields. mentions: [{raw_path, doc_id, doc_kind}]."""
    res = entry.get("resolution")
    if res == "existing":
        eid = entry.get("eid")
        if eid in idx.eids:
            return {"resolution": "existing", "eid": eid, "uid": idx.facet_in(eid, library),
                    "notes": f"cache ({entry.get('verdict_date')}): {entry.get('notes', '')}".strip()}
        return None
    if res not in NO_ATOM:
        return None
    try:
        age = (today - datetime.date.fromisoformat(entry["verdict_date"])).days
    except (KeyError, TypeError, ValueError):
        return None
    if age > (min(ttl_days, PERSON_NO_ATOM_TTL_DAYS) if res == PERSON_NO_ATOM else ttl_days):
        return None
    seen = {(e.get("raw_path"), e.get("doc_id")) for e in entry.get("evidence", [])}
    kinds = {norm(k) for k in entry.get("doc_kinds", [])}
    for m in mentions:
        if (m["raw_path"], m["doc_id"]) not in seen and norm(m["doc_kind"]) not in kinds:
            return None                 # a new kind of document names this entity: re-ask
    return {"resolution": res,
            "notes": f"cache ({entry['verdict_date']}): {entry.get('notes', '')}".strip()}


# ------------------------------------------------- cache re-ask (3a b.18, b.19)

# A cached no-atom verdict is set aside when a mentioning item's raw body names the
# name as the addressee or the client. Patterns that name the addressee anywhere on a
# line; a bare "for <name>" counts only on a short, title-like line (a slide title).
ADDRESSEE_ANYWHERE = (r"prepared\s+(?:for|by\s+\S+(?:\s+\S+)?\s+for)", r"use[\s-]+cases?\s+for",
                      r"transforming", r"delivered\s+(?:for|to)",
                      r"(?:proposal|pitch|rfp\s+response|response|submission)\s+(?:for|to)",
                      r"submitted\s+to", r"addressed\s+to", r"built\s+for\s+our\s+client",
                      r"(?:our\s+)?(?:client|customer|end[\s-]+client)\s*[:\-\u2013\u2014|]")
TITLE_LINE_MAX = 90
REASK_SKIP = {PERSON_NO_ATOM}


def _name_re(name):
    words = [re.escape(w) for w in re.split(r"\s+", str(name).strip()) if w]
    if not words:
        return None
    return r"(?<![\w])" + r"[\s\-]+".join(words) + r"(?![\w])"


def addressee_line(name, text):
    """(line number, line) of the first line of ``text`` that names ``name`` as the
    addressee or client, else None. Conservative: a re-ask only sends the name back to
    the agent; it never changes a verdict by itself."""
    nr = _name_re(name)
    if not nr or len(norm(name)) < 2:
        return None
    anywhere = re.compile(r"(?:" + "|".join(ADDRESSEE_ANYWHERE) + r")\s*[\"'\u201c]?\s*" + nr,
                          re.I)
    bare_for = re.compile(r"\bfor\s+(?:the\s+)?" + nr, re.I)
    for i, line in enumerate(text.splitlines(), 1):
        if anywhere.search(line):
            return i, line.strip()
        t = line.strip().lstrip("#*>-| ").strip()
        if len(t) <= TITLE_LINE_MAX and bare_for.search(t):
            return i, line.strip()
    return None


def _raw_file(kb, raw_path):
    """The raw note of a KB-relative ``raw_path`` (``kb/_raw/...`` from the KB root, or a
    path below the kb dir)."""
    rp = str(raw_path or "")
    if rp.startswith(kblib.RAW_PREFIX):
        return Path(kb).parent / rp
    return Path(kb) / rp


def reask_reason(name, mentions, kb, cached):
    """The ``cache-reask:`` note when a mentioning item's raw body names ``name`` as the
    addressee, else None."""
    for m in mentions:
        f = _raw_file(kb, m.get("raw_path"))
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        hit = addressee_line(name, text)
        if hit:
            n, line = hit
            return (f"cache-reask: cached {cached} set aside: {m.get('raw_path')} line {n} "
                    f"names it as the addressee or client: {line[:160]!r}. Judge it from "
                    "the body, not the cached verdict")
    return None


# ------------------------------------------------- carried items (3a b.20)

def carried_rows(work):
    """``{(library, name): row}``: the identity rows of ``<work>/identities.json`` that
    came with an item ``kb_route.py move --to next`` carried here (its ``batch.json`` row
    has ``carried_from``): a ``new`` row with a proposal, or a row the carry mapped onto
    the source's ref (``carried``). The prepass keeps them as they are (``via:
    carried-new`` / ``carried``) instead of asking the agent again: the Entity was
    approved at the source's Checkpoint 1, and its only creating item moved here."""
    if not work:
        return {}
    work = Path(work)
    ident = load_json(work / "identities.json", {}) if (work / "identities.json").is_file() \
        else {}
    rec = load_json(work / "batch.json", {}) if (work / "batch.json").is_file() else {}
    carried = {}
    for it in (rec.get("items") or []) if isinstance(rec, dict) else []:
        if isinstance(it, dict) and it.get("carried_from"):
            for k in (it.get("id"), it.get("raw_path")):
                if k:
                    carried[k] = it["carried_from"]
    if not carried:
        return {}
    rows = ident.get("identities") if isinstance(ident, dict) else ident
    out = {}
    for r in rows or []:
        if not isinstance(r, dict) or not r.get("name") or not r.get("library"):
            continue
        is_new = r.get("resolution") == "new" and \
            (r.get("new_proposal") or {}).get("proposed_uid")
        if is_new or isinstance(r.get("carried"), dict):
            out[(r["library"], r["name"])] = r
    return {"rows": out, "carried": carried} if out else {}


# --------------------------------------------------------------- the prepass

def _manifest_items(man):
    if isinstance(man, list):
        return man
    if not isinstance(man, dict):
        return []
    if "items" in man:
        return man["items"] or []
    return list(man.get("new") or []) + list(man.get("changed") or [])


def entity_names(entities):
    """Triage ``entities`` as names: strings, or ``{name, ...}`` objects (v2 triage may
    give a category with each)."""
    out = []
    for e in entities or []:
        n = e.get("name") if isinstance(e, dict) else e
        if isinstance(n, str) and n.strip() and n not in out:
            out.append(n)
    return out


def join_triaged(triaged_path, manifest_path):
    """-> [{raw_path, doc_id, library, doc_kind, family, entities, mentions_other}]"""
    t = load_json(triaged_path)
    rows = t["triaged"] if isinstance(t, dict) else t
    info = {}
    for it in _manifest_items(load_json(manifest_path)):
        for k in (it.get("id"), it.get("raw_path")):
            if k:
                info[k] = it
    out = []
    for r in rows or []:
        item, tri = r.get("item") or {}, r.get("triage") or {}
        rp = item.get("rawPath") or item.get("raw_path")
        mi = info.get(item.get("id")) or info.get(rp) or {}
        library = (tri.get("library") or item.get("library") or mi.get("library")
                   or kblib.library_of(rp))
        out.append({"raw_path": rp, "id": item.get("id") or mi.get("id"),
                    "atom_worthy": tri.get("atom_worthy") is not False,
                    "injection": bool(tri.get("injection_suspected")),
                    "doc_id": item.get("doc_id") or mi.get("doc_id") or "",
                    "library": library,
                    "doc_kind": tri.get("doc_kind", ""),
                    "family": item.get("family") or mi.get("family") or "",
                    "entities": entity_names(tri.get("entities")),
                    "mentions_other": tri.get("mentions_non_identity") or []})
    return out


def pack(groups, size, max_mentions):
    """First-fit-decreasing; a group stays together unless it alone exceeds a cap."""
    batches = []
    for g in sorted(groups, key=lambda g: (-len(g), g[0]["name"])):
        for b in batches:
            if (len(b["names"]) + len(g) <= size
                    and b["mentions"] + sum(len(x["items"]) for x in g) <= max_mentions):
                b["names"].extend(g)
                b["mentions"] += sum(len(x["items"]) for x in g)
                break
        else:
            cur = None
            for x in g:
                n = len(x["items"])
                if cur is None or len(cur["names"]) >= size or cur["mentions"] + n > max_mentions:
                    cur = {"names": [], "mentions": 0}
                    batches.append(cur)
                cur["names"].append(x)
                cur["mentions"] += n
    return [b["names"] for b in batches]


def _agent_groups(pending, idx):
    """Fold strict variants and union related names, within ONE library's pending names."""
    by_key = {}
    for n in sorted(pending):
        by_key.setdefault(norm(n), []).append(n)
    folded, reps = {}, []
    for names in by_key.values():
        rep = names[0]
        reps.append({"name": rep, "variants": names[1:],
                     "items": [{"raw_path": m["raw_path"], "doc_kind": m["doc_kind"],
                                "family": m["family"]} for n in names for m in pending[n]]})
        for v in names[1:]:
            folded[v] = rep
    parent = {r["name"]: r["name"] for r in reps}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i, x in enumerate(reps):
        itx = {m["raw_path"] for m in x["items"]}
        for y in reps[i + 1:]:
            ity = {m["raw_path"] for m in y["items"]}
            tx, ty = tokens(x["name"]), tokens(y["name"])
            sub = (tx < ty or ty < tx) and max(map(len, tx & ty or {""})) >= 4
            nx, ny = norm(x["name"]).replace(" ", ""), norm(y["name"]).replace(" ", "")
            acr = ((len(nx) >= 3 and nx == initials(y["name"]))
                   or (len(ny) >= 3 and ny == initials(x["name"])))
            co = itx == ity and len(itx) >= 2
            if sub or acr or co:
                parent[find(x["name"])] = find(y["name"])
    groups = {}
    for r in reps:
        groups.setdefault(find(r["name"]), []).append(r)
    for g in groups.values():
        for r in g:
            r["related"] = [o["name"] for o in g if o is not r]
            r["alias_candidates"] = idx.candidates(r["name"])
    return folded, reps, list(groups.values())


def cmd_prepass(a):
    _VOCABS.clear()
    kb = Path(a.kb).expanduser() if a.kb else kblib.kb_dir()
    gp = Path(a.alias_guards) if a.alias_guards else \
        Path(a.alias_table).with_name("alias-guards.json")
    if a.alias_guards and not gp.is_file():
        raise InputMissing(f"missing {gp}")
    idx = AliasIndex(load_json(a.alias_table), load_json(gp) if gp.is_file() else None,
                     kblib.isolated_libraries())
    tools = load_nonentities(PLUGIN_DIR / "references" / "identity-nonentities.default.json",
                             kb / kblib.STATE_DIRNAME / "identity-nonentities.json")
    cache, _ = load_cache(kb)
    today = datetime.date.fromisoformat(a.today) if a.today else datetime.date.today()
    rows = join_triaged(a.triaged, a.manifest)

    unplaced = [r["raw_path"] for r in rows if r["library"] not in kblib.libraries()]
    rows = [r for r in rows if r["library"] in kblib.libraries()]
    not_authored = [r["raw_path"] for r in rows if not r["atom_worthy"] or r["injection"]]
    rows = [r for r in rows if r["atom_worthy"] and not r["injection"]]
    mentions = {}                       # (library, name) -> [mention]

    def mention(r):
        return {"raw_path": r["raw_path"], "doc_id": r["doc_id"], "doc_kind": r["doc_kind"],
                "family": r["family"], "id": r.get("id")}

    for r in rows:
        for n in r["entities"]:
            mentions.setdefault((r["library"], n), []).append(mention(r))
    # Triage's mentions_non_identity are never recovered as identities, even when one
    # matches an alias (D8, operator rule): triage's call stands. The key stays for
    # readers of prepass.json and is always empty.
    recovered = []

    resolved, pending, hints, reasked = [], {}, {}, []
    entries = cache.get("entries", {})
    carry = carried_rows(a.work if getattr(a, "work", None) else Path(a.out).parent)
    full = idx
    for (lib, name), ms in mentions.items():
        idx = full.scoped(lib)
        row, sq = None, None
        hit = idx.exact(name)
        if hit:
            row = existing_row(hit, name, lib, "alias-table", idx)
        elif (sq := idx.by_squash.get(squash(name))):
            row = existing_row(sq, name, lib, "alias-squash", idx,
                               notes="alias-squash: matches an Entity's name/alias with the "
                                     "spaces removed", key=squash(name), squashed=True)
        if row is None and (hit or sq):
            # learning #62: an ambiguous key, a guard (non-identity Entity) or an alias
            # collision: the agent decides, told what matched
            k, sqd = (norm(name), False) if hit else (squash(name), True)
            ids = sorted(e for e in (hit or sq) if e in idx.eids)
            label = ("guard-match" if not ids else
                     "alias-collision" if not sqd and k in idx.collision_keys else "ambiguous")
            hints[(lib, name)] = (ids, f"{label}: {idx.describe(k, sqd)}")
        if row is None:
            row = classify_mechanical(name, lib, idx, tools)
        if row and row["resolution"] == "existing" and row.get("uid") is None:
            # Learning #69: a name-only match to an Entity with no facet in this library
            # says nothing about this library's identity test (a deck in one library naming
            # a company known only from another library's mail may be a prospect): the
            # agent decides.
            hints[(lib, name)] = ([row["eid"]], facet_missing_note(
                row["eid"], row["via"], idx, lib, getattr(a, "contract_dir", None)))
            row = None
            pending.setdefault(lib, {})[name] = ms
            continue
        if row is None and carry and (lib, name) in carry["rows"]:
            src = sorted({carry["carried"].get(m.get("id")) or carry["carried"].get(m["raw_path"])
                          for m in ms} - {None})
            if src:
                row = json.loads(json.dumps(carry["rows"][(lib, name)]))
                row["via"] = "carried-new" if row.get("resolution") == "new" else "carried"
                row["carried_from"] = src[0]
                row["notes"] = (f"{row['via']}: settled in {src[0]} and carried with its "
                                f"item; not asked again. {row.get('notes') or ''}").strip()
        if row is None:
            e = (entries.get(lib) or {}).get(norm(name))
            if e and (c := cache_hit(e, ms, idx, lib, today, a.cache_ttl_days)):
                why = (reask_reason(name, ms, kb, c["resolution"])
                       if c["resolution"] in NO_ATOM - REASK_SKIP else None)
                if why:
                    prev = hints.get((lib, name))
                    hints[(lib, name)] = ((prev or ([], ""))[0],
                                          why + (f"; {prev[1]}" if prev else ""))
                    reasked.append({"library": lib, "name": name, "cached": c["resolution"]})
                else:
                    row = {"name": name, "library": lib, "via": "cache", **c}
        if row:
            row["items"] = _uniq_list(m["raw_path"] for m in ms)
            resolved.append(row)
        else:
            pending.setdefault(lib, {})[name] = ms

    idx = full
    folded, batches, agent_names = {}, [], 0
    for lib in kblib.libraries():
        if lib not in pending:
            continue
        f, reps, groups = _agent_groups(pending[lib], idx.scoped(lib))
        if f:
            folded[lib] = f
        for r in reps:
            hit = next((hints[(lib, n)] for n in [r["name"]] + r["variants"]
                        if (lib, n) in hints), None)
            if hit:
                eids, r["note"] = hit
                r["alias_candidates"] = eids + [c for c in r["alias_candidates"]
                                                if c not in eids]
        agent_names += len(reps)
        for names in pack(groups, a.batch_size, a.max_mentions):
            for n in names:
                n["library"] = lib
            batches.append({"batch": len(batches) + 1, "library": lib, "names": names})

    out = {"resolved": resolved, "folded": folded, "batches": batches,
           "alias_collisions": idx.collisions,
           "recovered_from_non_identity": recovered, "unplaced": unplaced,
           "cache_reask": reasked,
           "skipped_not_authored": not_authored,
           "stats": {"unique_names": len(mentions), "resolved_no_agent": len(resolved),
                     "skipped_items": len(not_authored),
                     "folded_variants": sum(len(f) for f in folded.values()),
                     "agent_names": agent_names, "agent_batches": len(batches),
                     "facet_missing": sum(1 for _, n in hints.values()
                                          if n.startswith("facet-missing")),
                     "alias_collisions": len(idx.collisions),
                     "cache_reask": len(reasked),
                     "by_library": {lib: sum(1 for k in mentions if k[0] == lib)
                                    for lib in kblib.libraries()},
                     "by_via": {v: sum(1 for r in resolved if r["via"] == v)
                                for v in sorted({r["via"] for r in resolved})},
                     "unplaced": len(unplaced)}}
    kblib.write_json(a.out, out)
    kblib.emit_summary(out["stats"])
    if unplaced:
        return kblib.EXIT_FAIL
    return kblib.EXIT_OK if mentions else kblib.EXIT_VACUOUS


# ------------------------------------------------------------------- merge

def _eid_kind(eid):
    """'ent:<kind>/<slug>' -> kind, else None."""
    if not isinstance(eid, str) or not eid.startswith("ent:") or "/" not in eid:
        return None
    return eid[4:].split("/", 1)[0] or None


def isolated_ref(uid, library, isolated):
    """A new Entity's ref in an isolated library ends ``-<library>``: the same name may be an
    atom of another library, and a ref that equals an existing uid fails ``path_collision``."""
    lib = re.sub(r"[^a-z0-9-]+", "-", str(library).lower()).strip("-")
    if library not in isolated or str(uid).endswith(f"-{lib}"):
        return uid
    return f"{uid}-{lib}"


def validate_row(r, idx):
    """None when the row is valid (and normalised in place), else the reason."""
    if not isinstance(r, dict) or not r.get("name"):
        return "row without a name"
    if r.get("library") not in kblib.libraries():
        return f"invalid library {r.get('library')!r}"
    kinds = idx.kinds                      # every library's, before the library scope
    everywhere, isolated = idx.eids, idx.isolated
    idx = idx.scoped(r["library"])
    res = r.get("resolution")
    if res not in RESOLUTIONS - {"non-entity"}:
        return f"invalid resolution {res!r}"
    if res == "existing":
        eid = r.get("eid")
        if eid not in everywhere and _eid_kind(eid) and _eid_kind(eid) not in kinds:
            # D9: an existing Entity of a kind the alias table does not carry (a case
            # study, a product) is not an identity: no facet is attached, and the author
            # links to its atom as a neighbour. Recorded, not refused.
            r.update(resolution="non-entity",
                     notes=(f"agent matched {eid}, a {_eid_kind(eid)} Entity, not an identity "
                            "kind: no facet; link its atom as a neighbour"
                            + (f" ({r['uid']})" if r.get("uid") else "")))
            r.pop("eid", None)
            r.pop("uid", None)
            r.pop("new_proposal", None)
            return None
        if eid not in idx.eids and eid in everywhere:
            return (f"{eid} has no facet the {r['library']} library may share (an isolated "
                    "library shares no Entity with another): answer new or a no-atom verdict")
        if eid not in idx.eids:
            return ("existing without an eid that is in the alias table (an Entity created "
                    "after the table was built: rebuild the table and pass it with "
                    "--extra-alias-table)")
        facets = idx.facets_of(eid)
        uid = r.get("uid")
        if uid:
            if uid not in facets:
                return f"uid {uid!r} is not a facet of {eid}"
            if facets[uid] != [r["library"]]:
                return f"uid {uid!r} is not {eid}'s facet in library {r['library']!r}"
        else:
            r["uid"] = idx.facet_in(eid, r["library"])
    else:
        r.pop("eid", None)
        r.pop("uid", None)
    if res == "new":
        np_ = r.get("new_proposal") or {}
        if not PROPOSED_UID_RE.match(str(np_.get("proposed_uid") or "")):
            return "new without a proposed_uid of the form kb:<category>/<slug>"
        if not np_.get("kind") or not np_.get("evidence"):
            return "new without kind and evidence"
        np_["proposed_uid"] = isolated_ref(np_["proposed_uid"], r["library"], isolated)
    else:
        r.pop("new_proposal", None)
    return None


def cmd_merge(a):
    pre = load_json(a.prepass)
    idx = AliasIndex(merged_alias_rows([a.alias_table] + list(a.extra_alias_table or [])),
                     isolated=kblib.isolated_libraries())
    ask = [n for b in pre.get("batches") or [] for n in b["names"]]
    asked_libs = {}
    for n in ask:
        asked_libs.setdefault(n["name"], set()).add(n["library"])
    got, invalid = {}, {}
    for f in a.results or []:
        d = load_json(f)
        rows = d
        if isinstance(d, dict):
            rows = d.get("results") if "results" in d else d.get("identities")
        for r in rows or []:
            if not isinstance(r, dict):
                continue
            if not r.get("library") and len(asked_libs.get(r.get("name"), ())) == 1:
                r = dict(r, library=next(iter(asked_libs[r["name"]])))
            key = (r.get("library"), r.get("name", "?"))
            why = validate_row(r, idx)
            if why:
                invalid[key] = why
            else:
                got[key] = {**r, "via": "agent"}
                invalid.pop(key, None)
    # A fresh agent verdict beats a cached one (3a: Contoso Group stayed a cached prospect
    # beside the results file's client verdict). Only cache rows give way: an alias-table or
    # other mechanical row is not a judgment call. The fresh row keeps the cache row's items.
    final, overridden = [], []
    for r in pre.get("resolved") or []:
        key = (r.get("library"), r.get("name"))
        if r.get("via") == "cache" and key in got:
            fresh = dict(got[key], items=r.get("items") or got[key].get("items") or [])
            overridden.append({"library": key[0], "name": key[1],
                               "cached": r.get("resolution"), "fresh": fresh.get("resolution")})
            final.append(fresh)
        else:
            final.append(r)
    unresolved = []
    for n in ask:
        key = (n["library"], n["name"])
        row = got.get(key)
        if not row:
            unresolved.append({"name": n["name"], "library": n["library"],
                               "reason": invalid.get(key, "no row returned"),
                               "items": n["items"], "related": n.get("related", []),
                               "alias_candidates": n.get("alias_candidates", []),
                               **({"note": n["note"]} if n.get("note") else {})})
            continue
        row["items"] = _uniq_list(m.get("raw_path") for m in n.get("items") or [])
        final.append(row)
        for v in n.get("variants") or []:
            c = {k: val for k, val in row.items() if k != "new_proposal"}
            c.update({"name": v, "via": "cluster",
                      "notes": f"same entity as {n['name']} (normalised variant)"})
            if row["resolution"] == "new":
                aliases = row["new_proposal"].setdefault("aliases", [])
                if v not in aliases:
                    aliases.append(v)
            final.append(c)
    out = {"identities": final, "unresolved": unresolved,
           "counts": {r: sum(1 for x in final if x["resolution"] == r) for r in sorted(RESOLUTIONS)},
           "new_for_checkpoint": [x for x in final if x["resolution"] == "new"]}
    kblib.write_json(a.out, out)
    retry_path = Path(a.out).with_name("identity-retry-ask.json")
    if unresolved:
        batches = []
        for lib in kblib.libraries():
            us = [u for u in unresolved if u["library"] == lib]
            for i in range(0, len(us), 6):
                batches.append({"batch": len(batches) + 1, "library": lib, "names": [
                    {"name": u["name"], "library": lib, "variants": [], "items": u["items"],
                     "related": u["related"], "alias_candidates": u["alias_candidates"],
                     **({"note": u["note"]} if u.get("note") else {})}
                    for u in us[i:i + 6]]})
        kblib.write_json(retry_path, {"resolved": [], "folded": {}, "stats": {},
                                      "recovered_from_non_identity": [], "batches": batches})
    kblib.emit_summary({"counts": out["counts"], "unresolved": len(unresolved),
                        "retry": str(retry_path) if unresolved else None,
                        "cache_overridden": overridden})
    if unresolved:
        return kblib.EXIT_FAIL
    return kblib.EXIT_OK if final else kblib.EXIT_VACUOUS


def _uniq_list(seq):
    out = []
    for x in seq:
        if x and x not in out:
            out.append(x)
    return out


def _id_key(i):
    m = re.match(r"^i(\d+)$", str(i or ""))
    return (0, int(m.group(1)), "") if m else (1, 0, str(i))


def facet_ref(eid, library, category=None):
    """The batch ref of the facet an Entity gets in ``library`` (learning #69):
    ``kb:<category>/<slug>-<library>`` (``category`` the library's name for the Entity's
    kind, ontology v2; default the kind), apart from any existing facet's uid. The write
    layer makes the real uid from the title; the ref only joins the owner's create to
    the other items' edges."""
    kind = category or _eid_kind(eid)
    slug = eid.split("/", 1)[1] if isinstance(eid, str) and "/" in eid else ""
    slug = re.sub(r"[^a-z0-9._-]+", "-", slug.lower()).strip("-")
    lib = re.sub(r"[^a-z0-9-]+", "-", str(library).lower()).strip("-")
    if not kind or not slug:
        return None
    return f"kb:{kind}/{slug}-{lib}"


def cmd_owners(a):
    """Learning #17: the owner of each new Entity is the first AUTHORED item (by id)
    of its library that mentions it; the other authored items point at its ref.
    Learning #69: likewise for an ``existing`` Entity with no facet in the library
    (``uid: null``): its owner creates the facet (ref ``facet_ref``) and attaches it to
    the eid; the owners row carries ``eid`` and ``facet: true``."""
    _VOCABS.clear()
    ident = load_json(a.identities)
    ident = ident.get("identities") if isinstance(ident, dict) else ident
    authored = load_json(a.author_items)
    authored = authored.get("items") if isinstance(authored, dict) else authored
    later = set()
    if any(isinstance(x, dict) and "route" in x for x in authored or []):
        later = {x.get("id") for x in authored if x.get("route") == "deferred"}
        authored = [x for x in authored if x.get("route") == "author"]   # batch.json items
    ids = {x.get("id") if isinstance(x, dict) else x for x in authored or []}
    prev = {}
    if getattr(a, "keep", None) and Path(a.keep).is_file():   # a re-route keeps owners
        for o in (load_json(a.keep).get("owners") or []):       # already chosen (learning #21)
            prev[(o.get("library"), o.get("proposed_uid"))] = o.get("owner")
    rows = join_triaged(a.triaged, a.manifest)
    by_name = {}
    for r in rows:
        for n in r["entities"]:
            by_name.setdefault((r["library"], n), []).append(r)
    owners, items, orphaned, deferred = {}, {}, [], []
    for r in ident or []:
        lib = r.get("library")
        facet_eid = None
        if r.get("resolution") == "new":
            uid = (r.get("new_proposal") or {}).get("proposed_uid")
        elif r.get("resolution") == "existing" and r.get("eid") and "uid" in r \
                and r["uid"] is None:
            # learning #69: an existing Entity with no facet in this library gets ONE new
            # facet, made by one owner item; the others point at its ref.
            facet_eid = r["eid"]
            uid = facet_ref(facet_eid, lib,
                            category_for_kind(_eid_kind(facet_eid), lib,
                                              getattr(a, "contract_dir", None)) or None)
        else:
            continue
        if not uid:
            continue
        ms = sorted({m["id"] for m in by_name.get((lib, r["name"]), []) if m.get("id")},
                    key=_id_key)
        mine = [i for i in ms if i in ids]
        if not mine and any(i in later for i in ms):
            deferred.append({"name": r["name"], "library": lib, "proposed_uid": uid,
                             "mentioned_by": [i for i in ms if i in later],
                             **({"eid": facet_eid} if facet_eid else {})})
            continue
        if not mine:
            if facet_eid:
                continue                # nothing to create: the Entity exists already
            orphaned.append({"name": r["name"], "library": lib, "proposed_uid": uid,
                             "mentioned_by": ms,
                             "do": "no authored item mentions it: override to a no-atom "
                                   "verdict, or re-route an item that earns it"})
            continue
        m_cat = re.match(r"^kb:([a-z0-9][a-z0-9-]*)/", uid)
        o = owners.setdefault((lib, uid), {"library": lib, "proposed_uid": uid,
                                           "category": m_cat.group(1) if m_cat else None,
                                           "names": [], "owner": None, "items": []})
        if facet_eid:
            o.update(eid=facet_eid, facet=True)
        o["names"].append(r["name"])
        o["items"] = sorted(set(o["items"]) | set(mine), key=_id_key)
        keep = prev.get((lib, uid))
        o["owner"] = keep if keep in o["items"] else o["items"][0]
    for o in owners.values():
        for i in o["items"]:
            row = items.setdefault(i, {"creates": [], "pointsAt": []})
            (row["creates"] if i == o["owner"] else row["pointsAt"]).append(o["proposed_uid"])
    out = {"owners": list(owners.values()), "items": items, "orphaned": orphaned,
           "deferred": deferred}
    kblib.write_json(a.out, out)
    kblib.emit_summary({"new_entities": sum(1 for o in owners.values() if not o.get("facet")),
                        "new_facets": sum(1 for o in owners.values() if o.get("facet")),
                        "orphaned": len(orphaned), "deferred": len(deferred), "out": a.out})
    if orphaned:
        return kblib.EXIT_FAIL
    return kblib.EXIT_OK if owners else kblib.EXIT_VACUOUS


# ------------------------------------------------------------------ commit

def _parse_overrides(items):
    """'Name=res' (every library) or '<library>:Name=res', where ``res`` is a resolution,
    ``existing:<eid>`` or ``new:<proposed uid>`` (``new:kb:<category>/<slug>``, 3a b.18)
    -> {(library|None, name): (res, eid or proposed uid or None)}."""
    out = {}
    for o in items or []:
        lhs, sep, rhs = o.partition("=")
        if not sep or not lhs or not rhs:
            raise ValueError(f"override {o!r} is not Name=resolution")
        res, colon, eid = rhs.partition(":")
        res, eid = res.strip(), (eid.strip() or None) if colon else None
        if res not in RESOLUTIONS:
            raise ValueError(f"override {o!r}: unknown resolution {res!r}")
        if eid is not None and res not in ("existing", "new"):
            raise ValueError(f"override {o!r}: only existing takes an eid, and new a uid")
        if colon and eid is None:
            raise ValueError(f"override {o!r}: {res}: needs a value "
                             f"({'existing:<eid>' if res == 'existing' else 'new:<uid>'})")
        if res == "new" and eid is not None and not PROPOSED_UID_RE.match(eid):
            raise ValueError(f"override {o!r}: new:<uid> takes kb:<category>/<slug>")
        lib, colon, name = lhs.partition(":")
        if colon and lib in kblib.libraries():
            out[(lib, name)] = (res, eid)
        else:
            out[(None, lhs)] = (res, eid)
    return out


def _override_for(over, lib, name):
    """(key, (res, eid)) of the override that applies to (lib, name), else (None, None).
    A library-qualified override beats a bare one."""
    for k in ((lib, name), (None, name)):
        if k in over:
            return k, over[k]
    return None, None


def merged_alias_rows(paths):
    """The rows of one or more alias tables, joined by ``eid`` (3a b.19: the batch's table
    was built before the previous sub-batch promoted; a table rebuilt after that promote
    holds its new Entities). A later table's name and aliases are added to an earlier
    row's, and its facets joined by uid. Every path must exist."""
    rows, order = {}, []
    for p in paths:
        p = Path(p)
        if not p.is_file():
            raise InputMissing(f"missing {p}")
        table = load_json(p)
        if not isinstance(table, list):
            raise ValueError(f"{p}: an alias table is a JSON list")
        for r in table:
            if not isinstance(r, dict) or not r.get("eid"):
                continue
            have = rows.get(r["eid"])
            if have is None:
                rows[r["eid"]] = json.loads(json.dumps(r))
                order.append(r["eid"])
                continue
            als = list(have.get("aliases") or [])
            for x in [r.get("name")] + list(r.get("aliases") or []):
                if x and x != have.get("name") and x not in als:
                    als.append(x)
            have["aliases"] = als
            uids = {f.get("uid") for f in have.get("facets") or [] if isinstance(f, dict)}
            have["facets"] = list(have.get("facets") or []) + [
                f for f in r.get("facets") or [] if isinstance(f, dict)
                and f.get("uid") not in uids]
    return [rows[e] for e in order]


def _alias_index_for(a):
    """The alias table beside the work dir (``--alias-table`` or
    ``<identities dir>/packs/alias-table.json``) joined with every
    ``--extra-alias-table``, or None when there is none."""
    extra = list(getattr(a, "extra_alias_table", None) or [])
    p = Path(a.alias_table) if getattr(a, "alias_table", None) else \
        Path(a.identities).parent / "packs" / "alias-table.json"
    if not p.is_file():
        if getattr(a, "alias_table", None):
            raise InputMissing(f"missing {p}")
        if not extra:
            return None
        return AliasIndex(merged_alias_rows(extra), isolated=kblib.isolated_libraries())
    return AliasIndex(merged_alias_rows([p] + extra), isolated=kblib.isolated_libraries())


def override_proposal(name, uid, old=None):
    """The ``new_proposal`` of a ``new:<uid>`` override (3a b.18: an override to ``new``
    must carry a proposal, or ``owners`` and the seed plan never see the Entity). ``kind``
    is the uid's category; the agent's aliases, if any, are kept."""
    aliases = [a for a in ((old or {}).get("aliases") or []) if a]
    if name not in aliases:
        aliases.insert(0, name)
    return {"proposed_uid": uid, "kind": uid[3:].split("/", 1)[0],
            "evidence": "operator override", "aliases": aliases}


def _settle_unresolved(unresolved, over):
    """Names left in ``unresolved`` that an override settles become identities rows
    (3a b.19: an override for a name merge could not place matched nothing).
    -> (new rows, remaining unresolved)."""
    rows, rest = [], []
    for u in unresolved or []:
        okey, ov = _override_for(over, u.get("library"), u.get("name"))
        if okey is None:
            rest.append(u)
            continue
        items = _uniq_list((m.get("raw_path") if isinstance(m, dict) else m)
                           for m in u.get("items") or [])
        rows.append({"name": u["name"], "library": u["library"], "resolution": "unresolved",
                     "via": "override", "items": items,
                     "notes": f"unresolved by merge ({u.get('reason', '?')}); operator override"})
    return rows, rest


def apply_overrides(ident, over, idx):
    """Rewrite the identities rows an override names, in place (learning #68): the run's
    later steps (``owners``, the author items) read identities.json, not the cache.
    ``new:<uid>`` writes a proper ``new_proposal`` (``override_proposal``).
    -> (rewritten [{library, name, from, to, eid, uid}], unmatched override strings)."""
    rewritten, used = [], set()
    for r in ident:
        name, lib = r.get("name"), r.get("library")
        okey, ov = _override_for(over, lib, name)
        if okey is None:
            continue
        used.add(okey)
        res, eid = ov
        before = (r.get("resolution"), r.get("eid"), r.get("uid"),
                  (r.get("new_proposal") or {}).get("proposed_uid"))
        if res == "existing":
            eid = eid or (r.get("eid") if r.get("resolution") == "existing" else None)
            if not eid:
                raise ValueError(f"override {lib}:{name}=existing needs an eid: "
                                 "use existing:<eid>")
            if idx is None:
                raise InputMissing("an existing override needs the alias table "
                                   "(--alias-table, or <work>/packs/alias-table.json)")
            if eid not in idx.scoped(lib).eids:
                raise ValueError(f"override {lib}:{name}=existing:{eid}: {eid} is not in "
                                 "the alias table")
            r.update(resolution="existing", eid=eid, uid=idx.scoped(lib).facet_in(eid, lib))
            r.pop("new_proposal", None)
        elif res == "new":
            old = r.get("new_proposal") if r.get("resolution") == "new" else None
            if eid:                                     # new:<uid>
                r["new_proposal"] = override_proposal(name, eid, old)
            elif not (old or {}).get("proposed_uid"):
                raise ValueError(f"override {lib}:{name}=new: the row has no proposal; "
                                 "name the Entity with new:kb:<category>/<slug>")
            r["resolution"] = "new"
            r.pop("eid", None)
            r.pop("uid", None)
        else:
            r["resolution"] = res
            r.pop("eid", None)
            r.pop("uid", None)
            r.pop("new_proposal", None)
        after = (r.get("resolution"), r.get("eid"), r.get("uid"),
                 (r.get("new_proposal") or {}).get("proposed_uid"))
        if after != before:
            r["override"] = {"source": "human", "from": before[0],
                             "from_eid": before[1], "from_uid": before[2]}
            rewritten.append({"library": lib, "name": name, "from": before[0],
                              "to": res, "eid": r.get("eid"), "uid": r.get("uid"),
                              **({"proposed_uid": after[3]} if res == "new" else {})})
    unmatched = sorted(f"{k[0]}:{k[1]}" if k[0] else k[1] for k in over if k not in used)
    return rewritten, unmatched


def cmd_commit(a):
    kb = Path(a.kb).expanduser() if a.kb else kblib.kb_dir()
    ident_path = Path(a.identities)
    if not ident_path.exists():
        raise InputMissing(f"missing {ident_path}")
    ident_sha = _file_sha(ident_path)
    ident_doc = json.loads(ident_path.read_text(encoding="utf-8"))
    ident = ident_doc["identities"]
    over = _parse_overrides(a.override)
    settled, rest = _settle_unresolved(ident_doc.get("unresolved"), over)
    if settled:
        ident.extend(settled)
        ident_doc["unresolved"] = rest
    original = {(r.get("library"), r.get("name")): dict(r) for r in ident}
    rewritten, unmatched = apply_overrides(
        ident, over, _alias_index_for(a) if any(v[0] == "existing" for v in over.values())
        else None)
    ment = {}
    for r in join_triaged(a.triaged, a.manifest):
        for n in r["entities"]:
            ment.setdefault((r["library"], n), []).append(r)
    cache, expected = load_cache(kb)
    cache["version"] = CACHE_VERSION
    entries = cache.setdefault("entries", {})
    wrote, skipped = 0, []
    for r in ident:
        name, lib = r.get("name"), r.get("library")
        if lib not in kblib.libraries() or not name:
            skipped.append({"name": name, "library": lib, "reason": "no library"})
            continue
        okey, _ = _override_for(over, lib, name)
        if okey is not None and okey[0] is None:
            # D11: a bare override was the operator's call for this batch's items; only a
            # library-qualified override ("<library>:Name=res") is cached, in that library.
            skipped.append({"name": name, "library": lib,
                            "reason": "bare override: this batch only, not cached"})
            continue
        res = r["resolution"]
        via = (original.get((lib, name)) or r).get("via")
        if res not in CACHEABLE or (via in MECHANICAL_VIAS and okey is None):
            continue                     # never `new`, `non-entity` or a mechanical verdict
        if res == "existing" and not r.get("eid"):
            skipped.append({"name": name, "library": lib, "reason": "existing without eid"})
            continue
        key = norm(name)
        lib_entries = entries.setdefault(lib, {})
        old = lib_entries.get(key)
        ev = {(e.get("raw_path"), e.get("doc_id")): e for e in (old or {}).get("evidence", [])}
        for m in ment.get((lib, name), []):
            ev[(m["raw_path"], m["doc_id"])] = {"raw_path": m["raw_path"], "doc_id": m["doc_id"],
                                                "doc_kind": m["doc_kind"]}
        ev_hash = sha("|".join(sorted(f"{p}@{h}" for p, h in ev)))
        if via == "cache" and old is not None and okey is None:
            old["evidence"] = list(ev.values())[-50:]
            old["doc_kinds"] = sorted({e.get("doc_kind", "") for e in ev.values()})
            old["evidence_hash"] = ev_hash
            continue
        lib_entries[key] = {
            "name": name, "library": lib, "resolution": res,
            "eid": r.get("eid") if res == "existing" else None,
            "verdict_date": a.today or kblib.today(), "batch": a.batch,
            "source": "human" if okey is not None else "agent",
            "evidence_hash": ev_hash, "evidence": list(ev.values())[-50:],
            "doc_kinds": sorted({e.get("doc_kind", "") for e in ev.values()}),
            "notes": (r.get("notes") or "")[:300]}
        wrote += 1
    p = cache_path(kb)
    now_sha = _file_sha(p) if p.exists() else None
    if now_sha != expected:
        kblib.emit_summary({"cache": str(p), "error": "cache changed since it was read; re-run"})
        return kblib.EXIT_FAIL
    if rewritten:
        if _file_sha(ident_path) != ident_sha:
            kblib.emit_summary({"identities": str(ident_path),
                                "error": "identities changed since they were read; re-run"})
            return kblib.EXIT_FAIL
        ident_doc["identities"] = ident
        if isinstance(ident_doc.get("counts"), dict):
            ident_doc["counts"] = {res: sum(1 for x in ident if x.get("resolution") == res)
                                   for res in sorted(RESOLUTIONS)}
        if "new_for_checkpoint" in ident_doc:
            ident_doc["new_for_checkpoint"] = [x for x in ident if x.get("resolution") == "new"]
        kblib.write_json(ident_path, ident_doc)
    kblib.write_json(p, cache)
    kblib.emit_summary({"cache": str(p), "written_or_updated": wrote, "skipped": len(skipped),
                        "entries": sum(len(v) for v in entries.values()),
                        "identities": str(ident_path), "rewritten": rewritten,
                        "unmatched_overrides": unmatched})
    return kblib.EXIT_OK if ident else kblib.EXIT_VACUOUS


# ---------------------------------------------------------------- overrides

def identity_categories(library, contract_dir=None, fallback=()):
    """The library's identity categories: the manifest's ``identity_categories`` and
    ``identity_gate.categories`` (as ``kb_neighbourhoods`` reads them); ``fallback``
    when the manifest names none or cannot be read."""
    v = library_vocab(library, contract_dir)
    m = v.manifest if v is not None else {}
    cats = set(m.get("identity_categories") or [])
    cats |= set((m.get("identity_gate") or {}).get("categories") or [])
    return cats or set(fallback)


def _uid_category(uid):
    m = re.match(r"^kb:([a-z0-9][a-z0-9-]*)/", str(uid or ""))
    return m.group(1) if m else None


def cmd_overrides(a):
    """B3 (3a b.16, b.17): an author who creates an identity-category atom (or attaches a
    facet) that identity did not approve has overridden the verdict; list it."""
    _VOCABS.clear()
    work = Path(a.work)
    kblib.pin_kb_from_work(work)
    ident_path = Path(a.identities) if a.identities else work / "identities.json"
    ident = load_json(ident_path)
    ident = ident.get("identities") if isinstance(ident, dict) else ident
    staging = sorted((work / "staging").glob("*.ops.json")) if (work / "staging").is_dir() \
        else []
    approved, by_name, facet_eids = {}, {}, {}
    for r in ident or []:
        lib, res = r.get("library"), r.get("resolution")
        by_name.setdefault((lib, norm(r.get("name") or "")), r)
        if res == "new":
            prop = r.get("new_proposal") or {}
            if prop.get("proposed_uid"):
                for n in [r.get("name")] + list(prop.get("aliases") or []):
                    approved.setdefault(lib, {}).setdefault("names", set()).add(norm(n or ""))
                approved.setdefault(lib, {}).setdefault("refs", set()).add(prop["proposed_uid"])
        elif res == "existing" and r.get("eid") and r.get("uid") is None and "uid" in r:
            cat = category_for_kind(_eid_kind(r["eid"]), lib, a.contract_dir) or None
            ref = facet_ref(r["eid"], lib, cat)
            approved.setdefault(lib, {}).setdefault("names", set()).add(norm(r.get("name") or ""))
            if ref:
                approved.setdefault(lib, {}).setdefault("refs", set()).add(ref)
            facet_eids.setdefault(lib, set()).add(r["eid"])
        elif isinstance(r.get("carried"), dict) and r["carried"].get("ref"):
            approved.setdefault(lib, {}).setdefault("refs", set()).add(r["carried"]["ref"])
    fallback = {_uid_category((r.get("new_proposal") or {}).get("proposed_uid"))
                for r in ident or []} - {None}
    cats_of = {}
    out, scanned = [], 0
    for f in staging:
        item = f.name[:-len(".ops.json")]
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
        except ValueError:
            continue
        scanned += 1
        file_lib = doc.get("library") or kblib.library_of(doc.get("raw_path") or "")
        titles = {}
        for op in doc.get("ops") or []:
            if not isinstance(op, dict):
                continue
            lib = op.get("library") or file_lib
            if lib not in cats_of:
                cats_of[lib] = identity_categories(lib, a.contract_dir, fallback)
            ok = approved.get(lib) or {}
            if op.get("op") == "create_atom":
                cat = op.get("category") or _uid_category(op.get("ref"))
                title = (op.get("fields") or {}).get("title") or ""
                titles[op.get("ref")] = title
                if cat not in cats_of[lib]:
                    continue
                if op.get("ref") in (ok.get("refs") or ()) or \
                        norm(title) in (ok.get("names") or ()):
                    continue
                was = by_name.get((lib, norm(title)))
                out.append({"item": item, "op": "create_atom", "library": lib,
                            "category": cat, "ref": op.get("ref"), "title": title,
                            "verdict_was": (was or {}).get("resolution") or "none",
                            **({"verdict_name": was.get("name")} if was else {})})
            elif op.get("op") == "attach_facet":
                ref, eid = op.get("uid") or op.get("ref"), op.get("eid")
                if eid in facet_eids.get(lib, ()) or ref in (ok.get("refs") or ()):
                    continue
                if any(o["item"] == item and o["ref"] == ref for o in out):
                    continue                    # its create is listed already
                title = titles.get(ref) or ""
                was = by_name.get((lib, norm(title))) if title else None
                out.append({"item": item, "op": "attach_facet", "library": lib, "ref": ref,
                            "eid": eid, "title": title,
                            "verdict_was": (was or {}).get("resolution") or "none"})
    res = {"author_overrides": out, "scanned": scanned, "identities": str(ident_path)}
    kblib.write_json(a.out or work / "author-overrides.json", res)
    kblib.emit_summary({"author_overrides": out, "scanned": scanned,
                        "out": str(a.out or work / "author-overrides.json")})
    if not scanned:
        return kblib.EXIT_VACUOUS
    return kblib.EXIT_FAIL if out else kblib.EXIT_OK


# ------------------------------------------------------------------ compare

def walk(o, out):
    if isinstance(o, dict):
        if "name" in o and o.get("resolution") in RESOLUTIONS:
            out.append(o)
        for v in o.values():
            walk(v, out)
    elif isinstance(o, list):
        for v in o:
            walk(v, out)
    elif isinstance(o, str) and o[:1] in "{[":
        try:
            walk(json.loads(o), out)
        except ValueError:
            pass


def load_old(path):
    """A journal.jsonl (any nested object with name + resolution) or a JSON list/dict of rows.
    -> {(library or None, name): row}; a later row for the same key wins."""
    found = []
    text = Path(path).read_text(encoding="utf-8")
    try:
        walk(json.loads(text), found)
    except ValueError:
        for line in text.splitlines():
            try:
                walk(json.loads(line), found)
            except ValueError:
                pass
    return {(o.get("library"), o["name"]): o for o in found}


def cmd_compare(a):
    p = Path(a.old)
    if not p.exists():
        raise InputMissing(f"missing {p}")
    old = load_old(p)
    new_rows = load_json(a.identities)["identities"]
    by_key = {(r.get("library"), r["name"]): r for r in new_rows}
    by_name = {}
    for r in new_rows:
        by_name.setdefault(r["name"], []).append(r)
    diffs, same = [], 0
    for (lib, n), o in sorted(old.items(), key=lambda kv: (kv[0][1], kv[0][0] or "")):
        cands = [by_key[(lib, n)]] if lib and (lib, n) in by_key else \
            ([] if lib else by_name.get(n, []))
        if not cands:
            diffs.append({"name": n, "library": lib, "old": o["resolution"], "new": None,
                          "kind": "missing",
                          "reason": "name not in the new run (triage tightening dropped it, or fold)"})
            continue
        if any(r["resolution"] == o["resolution"] and r.get("eid") == o.get("eid")
               for r in cands):
            same += 1
            continue
        r = cands[0]
        if o["resolution"] in NO_ATOM and r["resolution"] in NO_ATOM | {"non-entity"}:
            kind = "equivalent-no-atom"
        else:
            kind = "MATERIAL"
        diffs.append({"name": n, "library": lib or r.get("library"), "old": o["resolution"],
                      "old_eid": o.get("eid"), "new": r["resolution"], "new_eid": r.get("eid"),
                      "via": r.get("via"), "kind": kind})
    out = {"compared": len(old), "identical": same, "differences": diffs,
           "material": sum(1 for d in diffs if d["kind"] in ("MATERIAL", "missing"))}
    kblib.write_json(a.out, out)
    kblib.emit_summary({k: out[k] for k in ("compared", "identical", "material")})
    return kblib.EXIT_OK if old else kblib.EXIT_VACUOUS


# --------------------------------------------------------------------- main

def build_parser():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sp = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--backend", help="accepted for uniformity; unused (no graph calls)")

    p = sp.add_parser("prepass")
    p.add_argument("--kb", help="the kb directory (default: kblib.kb_dir())")
    p.add_argument("--alias-table", required=True, help="<work>/packs/alias-table.json")
    p.add_argument("--alias-guards",
                   help="non-identity Entities that make alias keys ambiguous (default: "
                        "alias-guards.json beside --alias-table, when present)")
    p.add_argument("--triaged", required=True, help="triage return JSON ({triaged:[{item,triage}]})")
    p.add_argument("--manifest", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--batch-size", type=int, default=12)
    p.add_argument("--max-mentions", type=int, default=40)
    p.add_argument("--cache-ttl-days", type=int, default=180)
    p.add_argument("--today")
    p.add_argument("--contract-dir", help="read the libraries' categories from this "
                                          "contract dir (default: kb_vocab's order)")
    p.add_argument("--work", help="the sub-batch dir whose identities.json and batch.json "
                                  "hold carried items' rows (default: --out's folder)")
    common(p)
    p.set_defaults(fn=cmd_prepass)
    m = sp.add_parser("merge")
    m.add_argument("--kb", help="the kb directory; only pins the KB root (the library list)")
    m.add_argument("--prepass", required=True)
    m.add_argument("--alias-table", required=True)
    m.add_argument("--results", nargs="*", default=[],
                   help="identity-agent result files; none when the prepass asked nothing")
    m.add_argument("--extra-alias-table", action="append", default=[],
                   help="another alias table joined to --alias-table by eid (repeatable): "
                        "the table rebuilt after the previous promote, so an Entity "
                        "created since the batch's table was built is accepted")
    m.add_argument("--out", required=True)
    common(m)
    m.set_defaults(fn=cmd_merge)
    c = sp.add_parser("commit")
    c.add_argument("--kb", help="the kb directory (default: kblib.kb_dir())")
    c.add_argument("--identities", required=True)
    c.add_argument("--triaged", required=True)
    c.add_argument("--manifest", required=True)
    c.add_argument("--batch", required=True)
    c.add_argument("--override", action="append",
                   help='"Name=resolution" or "<library>:Name=resolution"; resolution may be '
                        '"existing:<eid>" or "new:kb:<category>/<slug>" (Checkpoint 1 edit). '
                        'Also rewrites the matching rows of --identities, and settles a '
                        'name merge left unresolved')
    c.add_argument("--alias-table",
                   help="for an existing override's facet uid (default: "
                        "<identities dir>/packs/alias-table.json)")
    c.add_argument("--extra-alias-table", action="append", default=[],
                   help="another alias table joined by eid (repeatable), as for merge")
    c.add_argument("--today")
    common(c)
    c.set_defaults(fn=cmd_commit)
    o = sp.add_parser("owners")
    o.add_argument("--identities", required=True)
    o.add_argument("--triaged", required=True)
    o.add_argument("--manifest", required=True)
    o.add_argument("--author-items", required=True,
                   help="<work>/batch.json (its items with route author) or a list of "
                        "item ids / item objects")
    o.add_argument("--out", required=True)
    o.add_argument("--keep", help="a previous owners.json: keep each owner it chose while "
                                  "that item is still authored (a mid-run re-route)")
    o.add_argument("--kb")
    o.add_argument("--contract-dir", help="read the libraries' categories from this "
                                          "contract dir (default: kb_vocab's order)")
    o.set_defaults(fn=cmd_owners)
    v = sp.add_parser("overrides")
    v.add_argument("--work", required=True, help="the sub-batch dir (its staging/*.ops.json)")
    v.add_argument("--identities", help="default: <work>/identities.json")
    v.add_argument("--out", help="default: <work>/author-overrides.json")
    v.add_argument("--contract-dir", help="read the identity categories from this contract "
                                          "dir (default: kb_vocab's order)")
    v.set_defaults(fn=cmd_overrides)
    d = sp.add_parser("compare")
    d.add_argument("--kb", help="the kb directory; only pins the KB root (the library list)")
    d.add_argument("--old", required=True)
    d.add_argument("--identities", required=True)
    d.add_argument("--out", required=True)
    common(d)
    d.set_defaults(fn=cmd_compare)
    return ap


@kblib.stops_on_config_error
def main(argv=None, client=None):   # client unused: the alias table is a file
    a = build_parser().parse_args(argv)
    try:
        return a.fn(a)
    except InputMissing as e:
        kblib.emit_summary({"cmd": a.cmd, "error": str(e)})
        return kblib.EXIT_STOP
    except (OSError, ValueError, KeyError, TypeError) as e:
        kblib.emit_summary({"cmd": a.cmd, "error": f"{type(e).__name__}: {e}"})
        return kblib.EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main())
