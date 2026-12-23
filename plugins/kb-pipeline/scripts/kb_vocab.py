#!/usr/bin/env python3
"""
kb_vocab.py — one library's edge vocabulary and authoring rules, read from the
contract (ontology v2: contract 2.0 ``edges/<lib>.yaml`` and the manifest keys of
``KB/_state/work/atlas-v2/wave-2/contract-interface.md``). A library module, no CLI.

Nothing here names an edge type: every type, pair, reading, property and rule comes
from the contract at run time (docs/design.md §13; tests/test_no_edge_names.py).

Where the contract is read from, first hit wins:

1. ``contract_dir`` passed by the caller (a script's ``--contract-dir``);
2. env ``KBGRAPH_CONTRACT_DIR`` (the variable kb-graph itself reads);
3. the plugin config's ``contract_dir``;
4. kb-graph's ``get_contract(library, "edges")`` and ``(library, "manifest")`` on the
   caller's client, or on ``kbapi.contract_reader`` (which, on the kbgraph backend,
   honours ``KBGRAPH_CONTRACT_DIR`` too).

A contract dir is read directly: ``manifests/<lib>.json`` (absent keys are simply
absent) and ``edges/<lib>.yaml``. This lets a contract that is being written (contract
2.0 before it compiles or loads) be checked against.

``Vocab.v2`` is true when the contract carries the v2 keys (any ``edge_rules`` key
ending ``_rule_prefix`` or ``cross_library``, or an edges entry with
``inverse_reads_as``). The v2 checks of ``kb_validate_ops.py`` and the vocabulary block
of ``kb_slice_contract.py`` run only then, so a 1.x contract behaves as before.

Pairs. The manifest's ``edge_semantics.<type>`` wins over the edges file's ``pairs``.
An entry is ``{from, to}``; ``from`` a category, a list or a comma string; ``to`` a list
or a string; an end may be ``any`` (or ``*``), ``<category>:<subtype>``, or ``same``
(the same category as the other end; also ``same_category: true`` on the entry).
``unconstrained`` / ``null`` / no entry means any pair.

The fallback type. An ``edge_rules`` key ``<type>_rule_prefix`` whose ``<type>`` is in
the vocabulary makes that type the last resort: accepted only with ``rule`` starting the
prefix. ``provisional_rule_prefix`` is the arbiter's prefix (no type of that name).
When no such key exists, a type with ``role: generic`` and unconstrained pairs is it.

Category alignment across libraries: the manifest's ``aligned_categories``
(contract 2.0: ``{<category>[:<subtype>]: {<other library>: <category>[:<subtype>]}}``),
and kb-graph's ``config/kinds.yaml`` (``category_kind``, ``compatible``) under the
kb-graph root, read-only. Two categories are aligned when the manifest maps one to the
other, or they have the same kind or a compatible pair of kinds.

Evidence. Ontology v2 atom rule 9 and 05 ("an edge with no evidence quote and no
document-and-section ... blocking") require evidence on every edge. The interface's
comment "except membership-only types" is not applied by role (contract 2.0 gives the
``membership`` role to engagement types too); only types an ``edge_rules.evidence_exempt``
list names would be exempt, and contract 2.0 has none.
"""
import json
import os
import re
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402

ENV_CONTRACT_DIR = "KBGRAPH_CONTRACT_DIR"
ANY = "any"
SAME = "same"
RULE_PREFIX_SUFFIX = "_rule_prefix"
PROVISIONAL_KEY = "provisional" + RULE_PREFIX_SUFFIX
MEMBERSHIP_ROLE = "membership"
GENERIC_ROLE = "generic"
REPORT_ONLY = ("report_only", "report-only", "report", None, "")

# A pair end: (category, subtype). subtype None = any subtype.
_ANY_END = (ANY, None)


class VocabUnavailable(Exception):
    """The contract could not be read (no contract dir, no reachable get_contract)."""


# ------------------------------------------------------------------ reading

def contract_dir_from(explicit=None, config=None):
    """The contract dir to read directly, or None (go through get_contract)."""
    for cand in (explicit, os.environ.get(ENV_CONTRACT_DIR)):
        if cand:
            return Path(cand).expanduser()
    cfg = config if config is not None else _soft_config()
    if isinstance(cfg, dict) and cfg.get("contract_dir"):
        return Path(cfg["contract_dir"]).expanduser()
    return None


def _soft_config():
    try:
        return kblib._soft_config()
    except kblib.KblibError:
        return {}


def _read_dir(cdir, library):
    cdir = Path(cdir)
    if not cdir.is_dir():
        raise VocabUnavailable(f"contract dir {cdir} does not exist")
    manifest, edges = {}, None
    mp = cdir / "manifests" / f"{library}.json"
    if mp.is_file():
        try:
            manifest = json.loads(mp.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise VocabUnavailable(f"cannot read {mp}: {e}") from e
    ep = cdir / "edges" / f"{library}.yaml"
    if ep.is_file():
        try:
            edges = kblib.load_yaml(ep)
        except kblib.KblibError as e:
            raise VocabUnavailable(str(e)) from e
    if not manifest and edges is None:
        raise VocabUnavailable(f"contract dir {cdir} has no manifest or edges for {library!r}")
    return manifest if isinstance(manifest, dict) else {}, edges


def _read_served(library, client=None, config=None):
    import kbapi   # late: kbapi imports kblib
    try:
        if client is None:
            client = kbapi.contract_reader(config)
        manifest = client.get_contract(library, "manifest") or {}
        try:
            edges = client.get_contract(library, "edges")
        except (kbapi.KbapiError, NotImplementedError, KeyError, ValueError):
            edges = None
    except (kbapi.KbapiError, kblib.KblibError, NotImplementedError) as e:
        raise VocabUnavailable(f"{type(e).__name__}: {e}") from e
    return manifest if isinstance(manifest, dict) else {}, edges


def load(library, client=None, contract_dir=None, config=None, kinds=True):
    """The ``Vocab`` of ``library``. Raises VocabUnavailable."""
    cdir = contract_dir_from(contract_dir, config)
    if cdir is not None:
        manifest, edges = _read_dir(cdir, library)
        source = f"dir:{cdir}"
    else:
        manifest, edges = _read_served(library, client, config)
        source = "get_contract"
    v = Vocab(library, manifest, edges, source=source)
    if kinds:
        v.kinds = load_kinds(config)
    return v


def load_kinds(config=None, path=None):
    """``Kinds`` from kb-graph's ``config/kinds.yaml`` (read-only), or an empty one."""
    p = Path(path) if path else None
    if p is None:
        cfg = config if config is not None else _soft_config()
        inst = kblib.instance_dir(cfg)
        p = Path(inst) / kblib.INSTANCE_SUBDIR / "kinds.yaml" if inst else None   # never the checkout's
    if p is None or not p.is_file():
        return Kinds({})
    try:
        return Kinds(kblib.load_yaml(p) or {})
    except kblib.KblibError:
        return Kinds({})


class Kinds:
    """Category → kind, and the compatible kind pairs (kb-graph ``kinds.yaml``)."""

    def __init__(self, data):
        data = data if isinstance(data, dict) else {}
        self.category_kind = {str(k): str(v) for k, v in
                              (data.get("category_kind") or {}).items()}
        self.compatible = set()
        for p in data.get("compatible") or []:
            if isinstance(p, (list, tuple)) and len(p) == 2:
                self.compatible.add((str(p[0]), str(p[1])))
                self.compatible.add((str(p[1]), str(p[0])))

    def __bool__(self):
        return bool(self.category_kind)

    def kind(self, category):
        return self.category_kind.get(category)

    def aligned(self, a, b):
        """True when categories ``a`` and ``b`` are the same thing (same kind or a
        compatible pair of kinds); a category is always aligned with itself."""
        if a == b:
            return True
        ka, kb_ = self.kind(a), self.kind(b)
        if not ka or not kb_:
            return False
        return ka == kb_ or (ka, kb_) in self.compatible

    def kind_aligned(self, kind, category):
        """True when an Entity of ``kind`` may hold a facet of ``category``."""
        k = self.kind(category)
        if not k or not kind:
            return False
        return k == kind or (k, kind) in self.compatible

    def categories_for_kind(self, kind, categories):
        """The categories (of one library, in order) an Entity of ``kind`` may take:
        same-kind categories first, then compatible ones."""
        cats = list(categories or [])
        same = [c for c in cats if self.kind(c) == kind]
        if same:
            return same
        return [c for c in cats if self.kind_aligned(kind, c)]


# --------------------------------------------------------------- the model

def _split_end(raw):
    """``"person:client-contact"`` → ``("person", "client-contact")``; ``"any"`` →
    ``("any", None)``."""
    s = str(raw).strip()
    if s in ("*", ANY, ""):
        return _ANY_END
    if s == SAME:
        return (SAME, None)
    cat, _, sub = s.partition(":")
    return (cat.strip(), sub.strip() or None)


def _ends(value):
    if value is None:
        return [_ANY_END]
    if isinstance(value, str):
        value = [x for x in value.split(",")] if "," in value else [value]
    if not isinstance(value, (list, tuple)):
        return [_ANY_END]
    return [_split_end(x) for x in value if str(x).strip()] or [_ANY_END]


def parse_pairs(raw):
    """A pairs value → ``None`` (unconstrained) or ``[(from_ends, to_ends, same)]``."""
    if raw is None or raw == "unconstrained" or raw == ANY:
        return None
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return None
    out = []
    for e in raw:
        if not isinstance(e, dict):
            continue
        fr, to = _ends(e.get("from")), _ends(e.get("to"))
        same = bool(e.get("same_category")) or any(c == SAME for c, _ in fr + to)
        fr = [x for x in fr if x[0] != SAME] or [_ANY_END]
        to = [x for x in to if x[0] != SAME] or [_ANY_END]
        out.append((fr, to, same))
    if not out:
        return None
    if all(not s and fr == [_ANY_END] and to == [_ANY_END] for fr, to, s in out):
        return None
    return out


def _end_str(end):
    c, s = end
    return c if not s else f"{c}:{s}"


def _same_category_only(pairs):
    """The categories when ``pairs`` is exactly ``c → c`` for each of several (an
    expanded "same category"), else None."""
    cats = []
    for fr, to, same in pairs:
        if same or len(fr) != 1 or fr != to or fr[0][1] is not None:
            return None
        cats.append(fr[0][0])
    return cats if len(cats) >= 4 else None


def pairs_text(pairs, categories=None):
    """Pairs as one line: ``case-study → organisation; pursuit → organisation``. An
    expanded same-category list reads ``same category``; with ``categories`` (the
    library's), the ones it leaves out are named."""
    if pairs is None:
        return "any → any"
    same_only = _same_category_only(pairs)
    if same_only:
        missing = [c for c in (categories or []) if c not in same_only]
        return "same category" + (f" (not {', '.join(missing)})" if missing else "")
    parts = []
    for fr, to, same in pairs:
        f = ", ".join(_end_str(x) for x in fr)
        t = ", ".join(_end_str(x) for x in to)
        if same and fr == [_ANY_END] and to == [_ANY_END]:
            parts.append("same category")
        else:
            parts.append(f"{f} → {t}" + (" (same category)" if same else ""))
    return "; ".join(parts)


class TypeDef:
    def __init__(self, name, entry, manifest_pairs=None, has_manifest_pairs=False):
        e = entry if isinstance(entry, dict) else {}
        self.name = name
        self.definition = e.get("definition")
        self.reads_as = e.get("reads_as")
        self.inverse_reads_as = e.get("inverse_reads_as")
        direction = str(e.get("direction") or "directed")
        self.symmetric = direction == "symmetric" or bool(e.get("symmetric"))
        self.direction = "symmetric" if self.symmetric else "directed"
        self.transitive = bool(e.get("transitive"))
        self.chain = bool(e.get("chain"))
        self.properties = e.get("properties") if isinstance(e.get("properties"), dict) else {}
        self.test = e.get("test")
        self.example = e.get("example")
        self.counterexample = e.get("counterexample")
        self.role = e.get("role") or GENERIC_ROLE
        self.pairs = parse_pairs(manifest_pairs if has_manifest_pairs else e.get("pairs"))

    def reading(self):
        """``(forward, inverse)`` as short verb phrases (``<from>``/``<to>`` stripped)."""
        return _verb(self.reads_as), _verb(self.inverse_reads_as)


def _verb(s):
    if not s:
        return None
    s = re.sub(r"<\s*(from|to)\s*>", "", str(s))
    s = re.sub(r"^\s*(A|B)\s+|\s+(A|B)\s*$", "", s.strip())
    return re.sub(r"\s+", " ", s).strip() or None


class Vocab:
    def __init__(self, library, manifest, edges, source=""):
        self.library = library
        self.manifest = manifest if isinstance(manifest, dict) else {}
        self.edges_raw = edges if isinstance(edges, dict) else {}
        self.source = source
        self.kinds = Kinds({})
        m = self.manifest
        cats = m.get("categories")
        self.categories = list(cats) if isinstance(cats, (dict, list)) else []
        self.subtypes = {str(k): [str(x) for x in (v or [])]
                         for k, v in (m.get("subtypes") or {}).items()
                         if isinstance(v, (list, tuple))}
        self.subtype_check = m.get("subtype_check")
        self.edge_rules = m.get("edge_rules") if isinstance(m.get("edge_rules"), dict) else {}
        sem = m.get("edge_semantics") if isinstance(m.get("edge_semantics"), dict) else {}
        self.pair_check = sem.get("check")
        names = list(m.get("edge_types") or []) if isinstance(m.get("edge_types"), list) else []
        for t in self.edges_raw:
            if t not in names:
                names.append(t)
        self.types = {}
        for t in names:
            t = str(t)
            self.types[t] = TypeDef(t, self.edges_raw.get(t), sem.get(t), t in sem)
        props = m.get("edge_properties")
        self.edge_properties = {}
        for t, td in self.types.items():
            spec = (props or {}).get(t) if isinstance(props, dict) else None
            if spec is None:
                spec = td.properties or None
            if isinstance(spec, dict) and spec:
                self.edge_properties[t] = spec
        self.cardinality = [c for c in (m.get("cardinality") or []) if isinstance(c, dict)]
        g = m.get("organisation_guard")
        self.organisation_guard = g if isinstance(g, dict) else None
        a = m.get("assertion")
        self.assertion = a if isinstance(a, dict) else None
        o = m.get("outcome_records")
        self.outcome_records = o if isinstance(o, dict) else None
        # Events (contract 2.x): `event_rules` says dated activity is an Event; a library
        # whose `enums.stage` maps a category to stage values records a change of that
        # stage as an Event (the library's rules/<lib>/categories.md), not an edge update.
        er = m.get("event_rules")
        self.event_rules = er if isinstance(er, dict) else None
        en = m.get("enums") if isinstance(m.get("enums"), dict) else {}
        st = en.get("stage") if isinstance(en.get("stage"), dict) else {}
        self.stage_enums = {str(c): [str(x) for x in (vals or [])]
                            for c, vals in st.items() if isinstance(vals, (list, tuple))}
        self.fallback = {}            # type -> required rule prefix
        for k, v in self.edge_rules.items():
            if k.endswith(RULE_PREFIX_SUFFIX) and k != PROVISIONAL_KEY:
                t = k[: -len(RULE_PREFIX_SUFFIX)]
                if t in self.types and isinstance(v, str):
                    self.fallback[t] = v
        if not self.fallback:
            gen = [t for t, td in self.types.items()
                   if td.role == GENERIC_ROLE and td.pairs is None
                   and (self.edges_raw.get(t) or {}).get("role") == GENERIC_ROLE]
            if len(gen) == 1 and self.edge_rules.get(PROVISIONAL_KEY):
                self.fallback[gen[0]] = "proposed:"
        self.provisional_prefix = self.edge_rules.get(PROVISIONAL_KEY)
        self.aligned_categories = m.get("aligned_categories") \
            if isinstance(m.get("aligned_categories"), dict) else {}
        self._align = set()
        for here, there in self.aligned_categories.items():
            if not isinstance(there, dict):
                continue
            for _, other in there.items():
                a, b = str(here).partition(":")[0], str(other).partition(":")[0]
                self._align.update({(a, b), (b, a)})
        lay = m.get("layers")
        self.layers = lay if isinstance(lay, dict) else None
        it = m.get("identity_tests")
        self.identity_tests = it if isinstance(it, dict) else {}
        lo = self.edge_rules.get("library_order")
        self.library_order = [str(x) for x in lo] if isinstance(lo, list) else []
        ex = self.edge_rules.get("evidence_exempt")
        self.evidence_exempt_types = {str(x) for x in ex} if isinstance(ex, list) else set()
        self.v2 = (any(k.endswith(RULE_PREFIX_SUFFIX) or k == "cross_library"
                       for k in self.edge_rules)
                   or any(isinstance(e, dict) and "inverse_reads_as" in e
                          for e in self.edges_raw.values()))

    # -- rules ------------------------------------------------------------

    @property
    def activity_events(self):
        """True when the library's contract has Events for dated activity (``event_rules``)."""
        return self.event_rules is not None

    def stage_values(self, category=None):
        """The stage values of ``category`` for a stage-change Event (``enums.stage``), or
        the union over every category when ``category`` is None; None when the library has
        no stage-change Events (or the category carries no stage)."""
        if not self.stage_enums:
            return None
        if category is None:
            return list(dict.fromkeys(x for vals in self.stage_enums.values() for x in vals))
        return self.stage_enums.get(category)

    @property
    def evidence_required(self):
        return bool(self.edge_rules.get("evidence_required", self.v2))

    @property
    def no_two_way(self):
        return bool(self.edge_rules.get("no_two_way_same_type", self.v2))

    @property
    def down_only(self):
        return str(self.edge_rules.get("cross_library") or "") == "down_only"

    @property
    def contradicts_same_entity(self):
        return str(self.edge_rules.get("contradicts_cross_library") or "") == "same_entity_only"

    def evidence_exempt(self, type_name):
        """Only types the contract's ``edge_rules.evidence_exempt`` names (module doc)."""
        return type_name in self.evidence_exempt_types

    @property
    def can_align(self):
        """True when categories of other libraries can be compared with this one's."""
        return bool(self._align) or bool(self.kinds)

    def aligned(self, a, b):
        """Categories ``a`` and ``b`` (of any two libraries) are the same thing."""
        if a == b:
            return True
        if (a, b) in self._align:
            return True
        return bool(self.kinds) and self.kinds.aligned(a, b)

    def subtype_blocking(self):
        return self.subtype_check not in REPORT_ONLY

    def subtype_ok(self, category, subtype):
        """True / False, or None when the category declares no subtypes."""
        allowed = self.subtypes.get(category)
        if allowed is None:
            return None
        return subtype in allowed

    # -- pairs ------------------------------------------------------------

    def _cat_match(self, want, actual):
        if want == ANY:
            return True
        if actual is None:
            return None
        return self.aligned(want, actual)

    def _end_match(self, end, cat, sub):
        """True / False / None (unknown: the atom's category or subtype is unknown).
        ``sub``: None unknown, ``""`` the atom has no subtype, else its subtype."""
        want_cat, want_sub = end
        c = self._cat_match(want_cat, cat)
        if c is not True:
            return c
        if want_sub is None:
            return True
        if sub is None:
            return None
        return sub == want_sub

    def _pairs_match(self, td, frm, to):
        fcat, fsub = frm
        tcat, tsub = to
        best = "no"
        for fr, tt, same in td.pairs:
            for end_f in fr:
                mf = self._end_match(end_f, fcat, fsub)
                if mf is False:
                    continue
                for end_t in tt:
                    mt = self._end_match(end_t, tcat, tsub)
                    if mt is False:
                        continue
                    ms = True
                    if same:
                        ms = None if fcat is None or tcat is None else \
                            self.aligned(fcat, tcat)
                    if ms is False:
                        continue
                    if mf is True and mt is True and ms is True:
                        return "ok"
                    best = "unknown"
        return best

    def pair_status(self, type_name, frm, to):
        """``frm``/``to`` = ``(category | None, subtype)``, subtype None = unknown,
        ``""`` = none. Returns ``"ok"``, ``"unknown"`` (could match only under an
        unknown category or subtype), ``"no"`` or ``"unconstrained"``. A type outside
        the vocabulary returns ``"no"``. A symmetric type is tried both ways."""
        td = self.types.get(type_name)
        if td is None:
            return "no"
        if td.pairs is None:
            return "unconstrained"
        got = self._pairs_match(td, frm, to)
        if got != "ok" and td.symmetric:
            rev = self._pairs_match(td, to, frm)
            if rev == "ok" or (rev == "unknown" and got == "no"):
                return rev
        return got

    def types_ending_at(self, category):
        """Types whose allowed pairs can end at ``category`` (for authors' look-ups)."""
        out = []
        for t, td in self.types.items():
            if td.pairs is None:
                continue
            if any(any(e[0] in (category, ANY) for e in tt) for _, tt, _ in td.pairs):
                out.append(t)
        return out

    def snake_readings(self):
        """``{snake_case reading: (type, "forward"|"inverse")}`` for the declared types,
        so a proposed verb that is a declared reading can be named."""
        out = {}
        for t, td in self.types.items():
            out.setdefault(snake(t), (t, "forward"))
            fwd, inv = td.reading()
            if fwd:
                out.setdefault(snake(fwd), (t, "forward"))
            if inv:
                out.setdefault(snake(inv), (t, "inverse"))
        return out

    # -- rendering --------------------------------------------------------

    def summary(self):
        return {"library": self.library, "source": self.source, "v2": self.v2,
                "types": len(self.types), "fallback": sorted(self.fallback),
                "subtypes": sorted(self.subtypes), "kinds": bool(self.kinds)}


def snake(s):
    s = re.sub(r"[^a-z0-9]+", "_", str(s).strip().lower())
    return s.strip("_")


def _short(x, n=None):
    if x is None:
        return ""
    if isinstance(x, dict):
        if x.get("reads"):
            s = str(x["reads"])
        else:
            why, ins = x.get("why"), x.get("instead")
            s = " ".join(p for p in (str(why) if why else "",
                                     f"Instead: {ins}." if ins else "") if p)
    else:
        s = str(x)
    s = re.sub(r"\s+", " ", s).strip()
    if n and len(s) > n:
        s = s[: n - 1].rstrip() + "…"
    return s


def render_identity_tests(v):
    """The manifest's ``identity_tests`` as markdown (who earns an atom, what is the
    same thing and what is not), or "" when the contract has none."""
    tests = v.identity_tests or {}
    if not tests:
        return ""
    label = {"earned_by": "Earns an atom", "not_earned_by": "Earns none",
             "not_the_same": "Not the same Entity", "same_when": "Same atom when",
             "stays_text": "Stays text", "fallback": "Otherwise",
             "resolve_from": "Resolve from", "attendee_rule": "Attendees",
             "roles": "Roles"}
    L = ["### Identity tests (contract; who earns an atom, what is one thing)"]
    for cat, spec in tests.items():
        if not isinstance(spec, dict):
            continue
        bits = []
        for k, val in spec.items():
            if k == "check" or val in (None, "", []):
                continue
            txt = "; ".join(map(str, val)) if isinstance(val, list) else str(val)
            bits.append(f"{label.get(k, k.replace('_', ' ').capitalize())}: {txt}.")
        L.append(f"- `{cat}`: " + " ".join(bits))
    L.append("")
    return "\n".join(L)


def render_markdown(v, restrictiveness=None, examples=False):
    """The author-facing vocabulary block for ``v`` (markdown), generated from the
    contract. Compact: one table and one short entry per type (definition, test, the
    counter-example with what to do instead; the positive example only with
    ``examples``), then the rules."""
    lib = v.library
    L = [f"## Edge vocabulary v2 — {lib} (generated from the contract's edges/{lib}.yaml "
         f"and manifest; authoritative)", ""]
    L.append("Every edge is `from TYPE to`, in the direction given here, written ONCE. "
             "A note often states a relation from the other end (\"X is to do Y\", \"Z was "
             "proven by W\"): find the type by its INVERSE reading and write the edge from "
             "the type's from-end. Never write the inverse as a second edge. Pairs are a "
             "closed list: an edge whose ends are not an allowed pair is refused.")
    L.append("")
    L.append("| Type | A … B (from-end reading) | B … A (inverse reading) | Allowed pairs (from → to) |")
    L.append("|---|---|---|---|")
    for t, td in v.types.items():
        fwd, inv = td.reading()
        if td.symmetric:
            inv = (inv or fwd or "") + " (symmetric)"
        L.append(f"| `{t}` | {fwd or ''} | {inv or ''} | "
                 f"{pairs_text(td.pairs, v.categories)} |")
    L.append("")
    L.append("### Tests for close calls")
    for t, td in v.types.items():
        bits = []
        if td.definition:
            bits.append(_short(td.definition))
        if td.test:
            bits.append("Test: " + _short(td.test))
        if td.example and examples:
            bits.append("E.g. " + _short(td.example))
        if td.counterexample:
            bits.append("Not: " + _short(td.counterexample))
        flags = [f for f, on in (("transitive", td.transitive), ("chain", td.chain)) if on]
        if flags:
            bits.append("(" + ", ".join(flags) + ")")
        L.append(f"- `{t}`: " + " ".join(bits))
    L.append("")
    L.append("### Edge rules")
    if v.evidence_required:
        exempt = [t for t in v.types if v.evidence_exempt(t)]
        L.append("- **Evidence.** Every edge carries `props.evidence`: a verbatim quote from "
                 "this note in double quotes (`\"…\"`, at least 8 characters), or the section "
                 "that shows it by structure (`§<heading or table>`, optionally `: \"<the row "
                 "or line>\"`; then also `inferred: true`), e.g. an attendee list. A file or "
                 "folder name is never evidence; no evidence, no edge."
                 + (f" Membership types ({', '.join(f'`{t}`' for t in exempt)}) may omit it "
                    "when the source gives none." if exempt else ""))
    for t, prefix in sorted(v.fallback.items()):
        L.append(f"- **Last resort `{t}`.** Only when no declared type fits, even flipped; "
                 f"always with `props.rule: \"{prefix}<verb>\"` (the verb you would have used, "
                 "snake_case) and the evidence quote. Authors propose; they never invent a "
                 "type. Never to mean \"read together\".")
    if v.provisional_prefix:
        L.append(f"- `props.rule` values starting `{v.provisional_prefix}` are the arbiter's; "
                 "authors never write them.")
    if v.no_two_way:
        L.append("- **One edge per relation.** Never the same type both ways between two "
                 "atoms; a symmetric type is stored once.")
    if v.down_only:
        order = list(restrictiveness or [])
        L.append("- **Between libraries: down only.** An edge starts at this library's atom "
                 "and may point at an atom of this library or a more shareable one, never "
                 "at a more private one"
                 + (f" (most private first: {' → '.join(order)})" if order else "")
                 + ". Point at the target Entity's atom in this library when there is one.")
        al = {k: d for k, d in (v.aligned_categories or {}).items() if isinstance(d, dict)}
        if al:
            L.append("- **Same thing in other libraries** (one Entity, a facet per library): "
                     + "; ".join(f"`{k}` = " + ", ".join(f"{lib2} `{c}`" for lib2, c in d.items())
                                 for k, d in al.items()) + ".")
    if v.contradicts_same_entity:
        L.append("- A contradiction across libraries is only between two atoms of the same "
                 "Entity, from the private layer to the base (mark_contradiction).")
    if v.edge_properties:
        L.append("- **Edge properties** besides `evidence`, `since`, `inferred`, `rule`: "
                 + "; ".join(f"`{t}`: " + ", ".join(
                     f"`{k}`" + (f" ({'/'.join(map(str, s))})" if isinstance(s, list) else "")
                     for k, s in spec.items()) for t, spec in v.edge_properties.items())
                 + ". Written only when the source states them. No other type takes one.")
    lay = v.layers or {}
    if lay.get("base_order"):
        L.append("- **Layers.** One Entity's facets layer "
                 f"{' → '.join(map(str, lay['base_order']))} (base first). Before writing an "
                 "atom of an aligned category, read the Entity's facets in the more shareable "
                 "libraries and write only what this library adds: never restate the base.")
    L.append("")
    if v.subtypes:
        L.append("### Subtypes (field `subtype`, closed lists; optional)")
        for c, vals in v.subtypes.items():
            L.append(f"- `{c}`: {', '.join(vals)}")
        L.append("A pair end written `category:subtype` needs that subtype on the atom.")
        L.append("")
    if v.assertion or v.outcome_records:
        L.append("### Assertion and outcome records")
        a = v.assertion or {}
        for c, vals in (a.get("on_category") or {}).items():
            L.append(f"- `{c}` carries `{a.get('field', 'assertion')}`: "
                     f"{' / '.join(map(str, vals))} (set it from what the source says; "
                     "edges carry no status).")
        o = v.outcome_records or {}
        if o:
            fields = o.get("fields") or {}
            standing = fields.get("standing") if isinstance(fields, dict) else None
            L.append(f"- Outcome records on {', '.join(f'`{c}`' for c in o.get('categories') or [])}: "
                     f"one per quantified result, in `fields.{o.get('field', 'outcomes')}` as "
                     f"`{{{', '.join(fields) if isinstance(fields, dict) else ''}}}`"
                     + (f"; standing {' / '.join(map(str, standing))}" if isinstance(standing, list) else "")
                     + f". Excluded: {o.get('excluded') or 'prices, rates, payment terms'}.")
            L.append("- On an atom that already exists (another document may have given it records), "
                     "add each record with one `add_outcome` op "
                     "`{uid, metric, value, standing, document, quote}` (`document` this note's doc_id): "
                     "it is idempotent and never touches another document's records. "
                     "`create_atom` carries the records of a new atom in `fields."
                     f"{o.get('field', 'outcomes')}`; an `update_atom` does not carry them.")
        L.append("")
    if v.activity_events or v.stage_enums:
        L.append("### Events (`add_event`)")
        if v.activity_events:
            L.append("- Dated activity the source states (a meeting held, a proposal sent, a decision "
                     "taken) is an Event on the atom it concerns, never a line of text: "
                     "`add_event {uid, date, text, done_by, evidence: [<doc_id>], event_reason?}`. "
                     "`date` is the date the source gives (YYYY-MM-DD); `done_by` who did it as the "
                     "source names them; `event_reason` only when the source says why. "
                     "No date in the source, no Event.")
        for c, vals in v.stage_enums.items():
            L.append(f"- A change of `{c}` stage is an Event, not an edge update: `add_event "
                     "{uid, kind: \"stage_change\", stage, from_stage?, date, text, done_by, "
                     f"evidence}}` with `stage` one of {', '.join(f'`{x}`' for x in vals)} "
                     "(`from_stage` from the same list, only when the source says what it moved from). "
                     "Only when the source states the change and its date. The Event sets the "
                     "atom's `stage` itself and adds one rev: do not also patch `fields.stage` "
                     "on an existing atom, and write it as the last op on that atom.")
        if not v.activity_events:
            L.append("- This library has no other Events: dated activity is not recorded as one here.")
        L.append("")
    idt = render_identity_tests(v)
    if idt:
        L.append(idt)
    if v.cardinality:
        L.append("### Counts the report checks (report-only)")
        for c in v.cardinality:
            excl = c.get("exclusive_to_same_target")
            if isinstance(excl, list) and excl:
                L.append(f"- never both {' and '.join(f'`{t}`' for t in excl)} between the "
                         "same two atoms")
                continue
            what = c.get("edge") or "/".join(c.get("any_of") or [])
            if not what or not c.get("category"):
                continue
            lim = []
            if c.get("min") is not None:
                lim.append(f"min {c['min']}")
            if c.get("max") is not None:
                lim.append(f"max {c['max']}")
            cat = c.get("category") + (f":{c['subtype']}" if c.get("subtype") else "")
            unless = c.get("unless")
            L.append(f"- `{cat}` {c.get('direction', 'out')} `{what}`: {', '.join(lim)}"
                     + (f" (none when `{unless.get('field')}` is {unless.get('equals')})"
                        if isinstance(unless, dict) else ""))
        L.append("")
    return "\n".join(L).rstrip() + "\n"
