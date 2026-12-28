#!/usr/bin/env python3
"""
kb_seed_plan.py — Parallel mode (every Phase 4 wave): create every new Entity of a wave in ONE
seed batch, before any authoring (skills/kb-ingest/SKILL.md, "Parallel mode").

    kb_seed_plan.py plan  --identities <identities.json> --manifest <manifest.json> --out <seed-plan.json>
                          --source-dir <dir> [--alias-table <alias-table.json>] [--contract-dir <dir>]
                          [--run <run id>] [--today YYYY-MM-DD] [--kb <kb dir>]
                          [--config <kb-pipeline.json>] [--persons <person-subtypes.json>]
    kb_seed_plan.py apply --plan <seed-plan.json> --promoted <seed work>/batch.json
                          --identities <identities.json> [--alias-table <refreshed table>] --out <identities.json>
    kb_seed_plan.py check --plan <seed-plan.json> --alias-table <refreshed table>

Why. Authoring in parallel (per raw folder) is safe only against a FIXED Entity set: two
folders that each resolve a name to ``new`` would each create it (duplicate Entities), and
a ref one folder creates does not exist for another until that folder promotes (3a:
"Should the parallel mode split by raw folder?"). So the wave-wide identity pass settles every
name once, and this script turns its ``new`` verdicts (and the ``existing`` Entities that
have no facet in the library yet) into one seed batch that creates them all first.

plan
    Reads the merged ``identities.json`` of the whole wave (``kb_identity_prepass.py
    merge`` over every folder's triage) and the run manifest, and writes ``--out``
    (``seed-plan.json``): ``entities`` (one row per (library, proposed ref): ``names``,
    ``aliases``, ``kind``, ``category``, ``evidence``, the raw paths that name it,
    their folders, ``facet`` and ``eid`` for an existing Entity's new facet, ``stub``),
    ``conflicts``, ``libraries`` (per library: the seed note, its ``doc_id``, the ops file) and
    ``stats``. Per library it writes, into ``--source-dir``:

    - ``seed-source-<library>.md`` — the seed note: one ``##`` section per Entity naming it
      and where it was seen. Copy it to ``<kb>/_raw/<library>/_seeds/<run>.md`` and register
      it (``kb_register.py``) before staging: every stub cites it, and its ``doc_id`` is the
      sha256 of its body (``kblib.body_sha256``), which the plan has already computed;
    - ``seed-<library>.ops.json`` — one ``edit`` ops file: a minimal ``create_atom`` per
      Entity (the contract manifest's required fields, ``tier`` from the category default,
      ``lifecycle: draft``, the floor headings, every claim ``^[extracted]``), plus an
      ``attach_facet`` for an existing Entity's new facet. Stage it as kind ``edit`` in the
      work dir ``<run>-seed`` (``kb_batch.py assemble | stage --kind edit | validate | promote``).

    Stubs are contract-aware: a field the library forbids (``kblib.forbidden_fields``, e.g.
    ``base_confidence``, ``tier``, ``provenance`` in a library that refuses them) is never
    written, and ``aliases`` is never empty (the title). A required field (the manifest's
    ``required_fields`` plus ``category_extras.<category>.required_fields``) that no stub
    carries takes its stub value from the contract's ``defaults.<category>``, then from the
    config's ``seed.stub_defaults`` (``{"*" | <library>: {<category>: {<field>: <value>}}}``;
    a value may be ``$earliest_evidence_date``: the earliest date under the items'
    frontmatter keys ``seed.evidence_date_fields`` (default: date_range_covered,
    date_range, meeting_date, date, sent_at, received_at, created_at, captured_at), read
    below the KB root (``--kb``'s parent); ``$today``; ``$title``). Example for a library
    whose client needs status fields::

        "seed": {"stub_defaults": {"my": {"client": {
            "status": "active-lead", "status_updated": "$earliest_evidence_date",
            "track": "sales", "stages": {}, "stale": false,
            "auto_reopen_on_new_message": false}}}}

    A category with a required field no stub value covers, a stub value outside the field's
    enum, or an entity whose ``$earliest_evidence_date`` finds no date gets no stub
    (``stub: false``, ``why``): its owner item creates it the ordinary way
    (``kb_identity_prepass.py owners``), so it stays in ``owners.json``.

    ``--persons`` (the person pre-pass, ``kb_person_prep.py save``): a seeded person whose
    proposed ref has a row gets ``subtype`` (when the manifest's ``subtypes.<category>``
    lists it) and the row's role line, ``^[inferred]``, in its first body section; the plan
    row carries ``subtype`` (and ``subtype_low_confidence`` for a low-confidence row: list
    those at the seed checkpoint). ``stats`` adds ``subtypes`` and
    ``subtypes_low_confidence``.
    Conflicts (exit 1, the entity is left out of the ops until settled): two refs that claim
    the same normalised name or alias in one library (``alias_collision``), a proposal that
    matches an Entity already in ``--alias-table`` (``matches_existing``: it should have
    resolved ``existing``), a ref that is not ``kb:<category>/<slug>`` (``bad_ref``), and a
    cluster variant row with no base row (``orphan_variant``).

apply
    After the seed batch promoted and the alias table was rebuilt (below): rewrites
    ``identities.json`` so every seeded name is ``existing`` at its server uid (``promote.created``
    of the seed batch maps ref -> uid; ``--alias-table`` gives the ``eid`` of the facet). The
    row keeps ``seeded: {ref, uid, batch}``. Authors then see a settled Entity and write
    ``update_atom`` / ``link_document`` on it; nobody creates it. Exit 1 when a seeded
    name's uid or eid cannot be found (listed).

check
    ``--alias-table`` is the table rebuilt AFTER the seed promote (``kb_neighbourhoods.py``
    with an empty manifest writes it, other libraries' Entities included). Every seeded name
    must resolve in it to an Entity with a facet in its library; the summary also counts the
    Entities of OTHER libraries (``other_library_entities``): the table is what lets a
    later library resolve to an earlier one's Entities and attach a facet instead of
    creating a new Entity. Exit 1 when a seeded name is missing.

Exit: 0 done · 1 conflicts, unfound seeds or missing names (listed) · 2 an input is
missing · 3 nothing to seed.
"""
import argparse
import datetime
import json
import re
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402
import kb_identity_prepass as P  # noqa: E402

REF_RE = re.compile(r"^kb:([a-z0-9][a-z0-9-]*)/([a-z0-9][a-z0-9._-]*)$")
VARIANT_RE = re.compile(r"same entity as (.+?) \(normalised variant\)", re.S)
STUB_BASE_CONFIDENCE = 0.5
SEED_TAG = "seed"


class InputMissing(Exception):
    pass


def _json(path, what):
    p = Path(path)
    if not p.is_file():
        raise InputMissing(f"missing {what}: {p}")
    return json.loads(p.read_text(encoding="utf-8"))


def _rows(data):
    return data.get("identities") if isinstance(data, dict) else data


def _folder(raw_path, library):
    """The raw note's folder below ``<library>`` ('' for a note at the library root)."""
    parts = str(raw_path).split("/")
    for i, seg in enumerate(parts):
        if seg == library and i >= 1 and parts[i - 1] == "_raw":
            return "/".join(parts[i + 1:-1])
    return "/".join(parts[:-1])


# ---------------------------------------------------------------- the plan

def _entity_rows(identities, contract_dir=None):
    """``{(library, ref): {...}}`` from the identity rows, plus ``problems``.

    A ``new`` row with a ``new_proposal`` is the base; a ``new`` cluster variant (no proposal,
    ``notes`` = "same entity as <name> (normalised variant)") joins its base's names. An
    ``existing`` row whose ``uid`` is null is a new facet of that Entity in the library."""
    ents, problems, variants = {}, [], []
    for r in identities or []:
        lib, name = r.get("library"), r.get("name")
        if not (lib and name):
            continue
        res = r.get("resolution")
        if res == "new":
            prop = r.get("new_proposal") or {}
            ref = prop.get("proposed_uid")
            if not ref:
                variants.append(r)
                continue
            e = ents.setdefault((lib, ref), {"library": lib, "proposed_uid": ref, "names": [],
                                              "aliases": [], "kind": prop.get("kind"),
                                              "evidence": prop.get("evidence") or "",
                                              "items": [], "facet": False, "eid": None})
            for a in prop.get("aliases") or []:
                if a not in e["aliases"]:
                    e["aliases"].append(a)
        elif res == "existing" and r.get("eid") and "uid" in r and r["uid"] is None:
            cat = P.category_for_kind(P._eid_kind(r["eid"]), lib, contract_dir) or None
            ref = P.facet_ref(r["eid"], lib, cat)
            if not ref:
                problems.append({"kind": "bad_ref", "library": lib, "names": [name],
                                 "detail": f"no facet ref for {r['eid']}"})
                continue
            e = ents.setdefault((lib, ref), {"library": lib, "proposed_uid": ref, "names": [],
                                              "aliases": [], "kind": P._eid_kind(r["eid"]),
                                              "evidence": "", "items": [], "facet": True,
                                              "eid": r["eid"]})
        else:
            continue
        for n in [name]:
            if n not in e["names"]:
                e["names"].append(n)
        for it in r.get("items") or []:
            if it not in e["items"]:
                e["items"].append(it)
    for r in variants:                                   # cluster variants of a base row
        m = VARIANT_RE.search(r.get("notes") or "")
        base = m.group(1).strip() if m else None
        hit = next((e for (lib, _), e in ents.items()
                    if lib == r["library"] and base in e["names"]), None)
        if hit is None:
            problems.append({"kind": "orphan_variant", "library": r["library"],
                             "names": [r["name"]],
                             "detail": "a variant row with no base row to join"})
            continue
        if r["name"] not in hit["names"]:
            hit["names"].append(r["name"])
        for it in r.get("items") or []:
            if it not in hit["items"]:
                hit["items"].append(it)
    return ents, problems


def _doc_ids(manifest):
    out = {}
    for it in P._manifest_items(manifest):
        if it.get("raw_path"):
            out[it["raw_path"]] = it.get("doc_id")
    return out


def _conflicts(ents, alias_rows):
    """Collisions among the planned Entities and with the existing alias table."""
    out = []
    by_key = {}
    for (lib, ref), e in ents.items():
        for n in list(e["names"]) + list(e["aliases"]):
            k = P.norm(n)
            if k:
                by_key.setdefault((lib, k), set()).add(ref)
    for (lib, k), refs in sorted(by_key.items()):
        if len(refs) > 1:
            out.append({"kind": "alias_collision", "library": lib, "key": k,
                        "refs": sorted(refs),
                        "detail": "two proposed Entities claim one normalised name or alias"})
    isolated = kblib.isolated_libraries()
    by_library = {}

    def existing_for(library):
        if library not in by_library:
            found = by_library[library] = {}
            for row in kblib.scope_alias_rows(alias_rows or [], library, isolated):
                for n in [row.get("name")] + list(row.get("aliases") or []):
                    k = P.norm(n or "")
                    if k:
                        found.setdefault(k, set()).add(row.get("eid"))
        return by_library[library]

    for (lib, ref), e in sorted(ents.items()):
        if e["facet"]:
            continue
        for n in e["names"] + e["aliases"]:
            hit = existing_for(lib).get(P.norm(n))
            if hit:
                out.append({"kind": "matches_existing", "library": lib, "refs": [ref],
                            "names": [n], "eids": sorted(x for x in hit if x),
                            "detail": "a new proposal that names an Entity already in the alias "
                                      "table: it should resolve existing"})
                break
    return out


def _category(ref):
    m = REF_RE.match(ref or "")
    return (m.group(1), m.group(2)) if m else (None, None)


def _manifest_for(library, contract_dir):
    if contract_dir:
        p = Path(contract_dir) / "manifests" / f"{library}.json"
        if p.is_file():
            return json.loads(p.read_text(encoding="utf-8"))
    return kblib.load_manifest(library)


# Fields every stub carries (``stub_op``); a required field outside this set needs a
# stub value from the contract's ``defaults`` or the config's ``seed.stub_defaults``.
STUB_FIELDS = {"title", "category", "tags", "aliases", "summary", "sources", "provenance",
               "base_confidence", "lifecycle", "lifecycle_changed", "tier", "created",
               "updated"}
EARLIEST = "$earliest_evidence_date"
TOKENS = (EARLIEST, "$today", "$title")
DEFAULT_DATE_FIELDS = ("date_range_covered", "date_range", "meeting_date", "date", "sent_at",
                       "received_at", "created_at", "captured_at")
DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")


def seed_config(config=None):
    """The config's ``seed`` block (``stub_defaults``, ``evidence_date_fields``), or {}
    when there is none or the config cannot be read (a stub then fills only what the
    contract's own defaults give)."""
    if isinstance(config, dict):
        cfg = config
    else:
        try:
            cfg = kblib.load_config(config) if config else kblib.load_config()
        except Exception:            # noqa: BLE001 — no config: contract defaults only
            cfg = {}
    blk = cfg.get("seed") if isinstance(cfg, dict) else None
    return blk if isinstance(blk, dict) else {}


def category_defaults(manifest, library, category, stub_defaults=None):
    """The stub values of ``category`` in ``library``: the contract manifest's
    ``defaults.<category>`` (bar ``tier``, which ``stub_op`` reads itself), then the
    config's ``seed.stub_defaults`` — ``"*"`` (every library) under ``<library>``, each
    ``{<category>: {<field>: <value>}}``. A value may be a token: ``$earliest_evidence_date``
    (the earliest date in the entity's items' frontmatter), ``$today``, ``$title``."""
    out = {k: v for k, v in ((manifest.get("defaults") or {}).get(category) or {}).items()
           if k != "tier"}
    for key in ("*", library):
        blk = (stub_defaults or {}).get(key) or {}
        if isinstance(blk, dict) and isinstance(blk.get(category), dict):
            out.update(blk[category])
    return out


def _required(manifest, category):
    need = list(manifest.get("required_fields") or [])
    extra = ((manifest.get("category_extras") or {}).get(category) or {})
    return list(dict.fromkeys(need + list(extra.get("required_fields") or [])))


def _enum_for(manifest, field, category):
    e = (manifest.get("enums") or {}).get(field)
    if isinstance(e, dict):
        e = e.get(category)
    return [str(x) for x in e] if isinstance(e, (list, tuple)) else None


def stub_blocker(manifest, category, library=None, stub_defaults=None):
    """Why a category cannot be seeded as a stub (None when it can): a required field (the
    manifest's ``required_fields`` and ``category_extras.<category>.required_fields``) that
    no stub carries and that neither the contract's defaults nor the config's
    ``seed.stub_defaults`` give, or a stub default outside the field's enum."""
    vals = category_defaults(manifest, library, category, stub_defaults)
    forbidden = kblib.forbidden_fields(library, manifest) if library else frozenset()
    need = [f for f in _required(manifest, category)
            if f not in STUB_FIELDS and f not in vals and f not in forbidden]
    if need:
        return ("the category requires " + ", ".join(need) + " (no stub default in the "
                "contract or seed.stub_defaults): its owner item creates it")
    for f, v in vals.items():
        allowed = _enum_for(manifest, f, category)
        if allowed is not None and isinstance(v, str) and v not in TOKENS and v not in allowed:
            return f"stub default {f}={v!r} is not one of {allowed}"
    return None


def _fm_dates(text, fields):
    """Dates (YYYY-MM-DD) under the frontmatter keys ``fields`` (a key's own line and its
    indented or list continuation lines: ``date_range: {start: …}`` or a nested block)."""
    fm, _ = kblib.split_frontmatter(text)
    out, cur = [], None
    for line in (fm or "").splitlines():
        m = re.match(r"^([A-Za-z_][\w-]*)\s*:(.*)$", line)
        if m:
            cur = m.group(1)
            rest = m.group(2)
        elif line[:1] in (" ", "\t", "-"):
            rest = line
        else:
            cur, rest = None, ""
        if cur in fields:
            out += DATE_RE.findall(rest)
    return out


def earliest_evidence_date(items, root, fields=DEFAULT_DATE_FIELDS):
    """The earliest frontmatter date of the raw notes ``items`` (KB-relative), or None."""
    dates = []
    for rp in items or []:
        p = Path(root) / rp
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        dates += [d for d in _fm_dates(text, set(fields)) if _valid_date(d)]
    return min(dates) if dates else None


def _valid_date(d):
    try:
        datetime.date.fromisoformat(d)
        return True
    except ValueError:
        return False


def stub_values(entity, manifest, category, library, stub_defaults, today, evidence_date):
    """``(values, why)``: the entity's category stub values with tokens filled, or why the
    entity gets no stub (``$earliest_evidence_date`` with no date in its items)."""
    vals = {}
    for f, v in category_defaults(manifest, library, category, stub_defaults).items():
        if v == EARLIEST:
            if not evidence_date:
                return None, (f"{f} = the earliest evidence date, and no frontmatter date "
                              "was found in its notes: its owner item creates it")
            v = evidence_date
        elif v == "$today":
            v = today
        elif v == "$title":
            v = display_name(entity)
        vals[f] = json.loads(json.dumps(v))
    return vals, None


def _floor_headings(manifest, category):
    heads = []
    std = (manifest.get("standard_sections") or {}).get(category) or []
    if "## Summary" in std:
        heads.append("## Summary")
    for group in (manifest.get("floors") or {}).get(category) or []:
        if group and group[0] not in heads:
            heads.append(group[0])
    for h in ((manifest.get("category_extras") or {}).get(category) or {}).get(
            "required_sections") or []:
        if h not in heads:
            heads.append(h)
    return heads or ["## Summary"]


def display_name(entity):
    """The title of a seeded Entity: its first name, unless that is all lower case and a
    name or alias with the same normalised form has capitals (identity rows sometimes carry
    the normalised key, e.g. "action property management" beside "Action Property
    Management")."""
    name = entity["names"][0]
    if name != name.lower():
        return name
    for a in entity["names"][1:] + entity["aliases"]:
        if a != a.lower() and P.norm(a) == P.norm(name):
            return a
    return name


def stub_op(entity, manifest, doc_id, source, today, extra=None, person=None):
    """The minimal ``create_atom`` of a seeded Entity (every required field the manifest
    names; every sentence ``^[extracted]``: the only thing the seed knows is where the name
    was seen). ``extra``: the category's stub values (``stub_values``). ``person``: a person
    pre-pass row (``kb_person_prep.py``): its ``subtype`` field and its role line
    (``^[inferred]``). Fields the library forbids (``kblib.forbidden_fields``) are never
    written."""
    cat, _ = _category(entity["proposed_uid"])
    name = display_name(entity)
    n = len(entity["items"])
    summary = f"{name}: named in {n} raw note{'s' if n != 1 else ''} of this library."
    body = (f"{name} is named in {n} raw note{'s' if n != 1 else ''}; this atom was created by the "
            f"seed batch so the Entity exists before the notes are authored. ^[extracted]")
    tier = (((manifest.get("defaults") or {}).get(cat) or {}).get("tier")
            or (manifest.get("tier_values") or ["peripheral"])[-1])
    lifecycle = "draft" if "draft" in (manifest.get("lifecycle_values") or ["draft"]) \
        else (manifest.get("lifecycle_values") or ["draft"])[0]
    fields = {"title": name, "summary": summary + " ^[extracted]",
              "aliases": [a for a in entity["names"][1:] + entity["aliases"]
                          if P.norm(a) != P.norm(name)],
              "tags": [SEED_TAG], "sources": [source],
              "provenance": {"extracted": 1.0, "inferred": 0.0, "ambiguous": 0.0},
              "base_confidence": STUB_BASE_CONFIDENCE, "lifecycle": lifecycle,
              "lifecycle_changed": today, "tier": tier, "created": today, "updated": today}
    # never empty: organisations (aliases_required_categories) are refused without one; the
    # graph's own convention for a single-name Entity is its title as the alias (seed dry run
    # on `test`, 2026-12-06: 28 of 78 stubs refused)
    fields["aliases"] = list(dict.fromkeys(fields["aliases"])) or [name]
    for k, v in (extra or {}).items():
        fields.setdefault(k, v)
    role = None
    if person:
        allowed = (manifest.get("subtypes") or {}).get(cat) or []
        if person.get("subtype") in allowed:
            fields["subtype"] = person["subtype"]
        role = (person.get("role_line") or "").strip().rstrip(".")
        role = f"{role}. ^[inferred]" if role else None
    sections = [[h, body if h != "## Summary" else summary + " ^[extracted]"]
                for h in _floor_headings(manifest, cat)]
    if role:
        i = next((n for n, sct in enumerate(sections) if sct[0] != "## Summary"), 0)
        sections[i][1] = f"{sections[i][1]}\n\n{role}"
        if "provenance" in fields:
            text = " ".join(x[1] for x in sections)
            ex, inf = text.count("^[extracted]"), text.count("^[inferred]")
            tot = (ex + inf) or 1
            fields["provenance"] = {"extracted": round(ex / tot, 2),
                                    "inferred": round(inf / tot, 2), "ambiguous": 0.0}
    try:
        forbidden = kblib.forbidden_fields(entity["library"], manifest)
    except Exception:                # noqa: BLE001 — a manifest without the key
        forbidden = frozenset()
    for f in forbidden:
        fields.pop(f, None)
    return {"op": "create_atom", "ref": entity["proposed_uid"], "library": entity["library"],
            "category": cat, "fields": fields, "sections": sections, "documents": [doc_id]}


def seed_source(library, entities, run, today):
    lines = ["---", f'source_path: "kb-pipeline-seed://{run}/{library}"',
             'capture_source: "kb-pipeline"', 'capture_mode: "seed"',
             f'extracted_at: "{today}"', "---",
             f"## Seed list: {run}", "",
             "The Entities named by this library's raw notes that the identity pass settled "
             "before authoring. Each section names the Entity and where it was seen.", ""]
    for e in entities:
        lines += [f"## {display_name(e)}", ""]
        also = [a for a in e["names"][1:] + e["aliases"] if P.norm(a) != P.norm(e["names"][0])]
        if also:
            lines.append("Also written as: " + "; ".join(dict.fromkeys(also)) + ".")
        seen = e["items"][:5]
        lines.append("Named in: " + "; ".join(seen) + (f"; and {len(e['items']) - 5} more."
                                                       if len(e["items"]) > 5 else "."))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def plan(identities, manifest, alias_rows=None, contract_dir=None, run="run", today=None,
         manifests=None, seed_cfg=None, root=None, persons=None):
    """``(plan dict, {library: (seed note text, ops file dict)})``. ``manifests`` maps a
    library to its contract manifest (default: read through ``_manifest_for``).
    ``seed_cfg``: the config's ``seed`` block (default: ``seed_config()``). ``root``: the KB
    root the items' raw paths are read from (for ``$earliest_evidence_date``; default
    ``kblib.kb_root()``). ``persons``: person pre-pass rows keyed by proposed ref
    (``kb_person_prep.py``)."""
    today = today or datetime.date.today().isoformat()
    seed_cfg = seed_config() if seed_cfg is None else seed_cfg
    stub_defaults = seed_cfg.get("stub_defaults") or {}
    date_fields = tuple(seed_cfg.get("evidence_date_fields") or DEFAULT_DATE_FIELDS)
    persons = persons or {}
    ents, problems = _entity_rows(_rows(identities), contract_dir)
    docs = _doc_ids(manifest)
    conflicts = problems + _conflicts(ents, alias_rows)
    bad_refs = {(lib, ref) for (lib, ref) in ents if not REF_RE.match(ref or "")}
    for lib, ref in sorted(bad_refs):
        conflicts.append({"kind": "bad_ref", "library": lib, "refs": [ref],
                          "detail": "a proposed ref is kb:<category>/<slug>"})
    held = {(c["library"], r) for c in conflicts for r in c.get("refs") or []}
    manifests = dict(manifests or {})
    by_lib, out_files, rows = {}, {}, []
    for (lib, ref), e in sorted(ents.items()):
        e["items"] = sorted(e["items"])
        e["folders"] = sorted({_folder(p, lib) for p in e["items"]})
        cat, _ = _category(ref)
        e["category"] = cat
        e["mentions"] = len(e["items"])
        e["doc_ids"] = sorted({docs[p] for p in e["items"] if docs.get(p)})
        why = None
        if (lib, ref) in held:
            why = "conflict: settle it first"
        elif cat is None:
            why = "bad ref"
        else:
            if lib not in manifests:
                manifests[lib] = _manifest_for(lib, contract_dir)
            why = stub_blocker(manifests[lib], cat, lib, stub_defaults)
            if why is None:
                vals = category_defaults(manifests[lib], lib, cat, stub_defaults)
                date = None
                if EARLIEST in [v for v in vals.values() if isinstance(v, str)]:
                    date = earliest_evidence_date(e["items"], _root(root), date_fields)
                e["stub_values"], why = stub_values(e, manifests[lib], cat, lib,
                                                    stub_defaults, today, date)
        e["stub"] = why is None
        if why:
            e["why"] = why
        rows.append(e)
        if e["stub"]:
            by_lib.setdefault(lib, []).append(e)
    libs = {}
    for lib, es in sorted(by_lib.items()):
        text = seed_source(lib, es, run, today)
        doc_id = kblib.body_sha256(text)
        source = f"seed-{run}"
        ops = []
        for e in es:
            prow = persons.get((lib, e["proposed_uid"])) or persons.get(e["proposed_uid"])
            ops.append(stub_op(e, manifests[lib], doc_id, source, today,
                               e.get("stub_values"), prow))
            if prow and "subtype" in ops[-1]["fields"]:
                e["subtype"] = prow["subtype"]
                if prow.get("confidence") == "low":
                    e["subtype_low_confidence"] = True
            if e["facet"]:
                ops.append({"op": "attach_facet", "uid": e["proposed_uid"], "eid": e["eid"]})
        f = {"raw_path": f"kb/_raw/{lib}/_seeds/{run}.md", "doc_id": doc_id, "library": lib,
             "reason": f"seed {run}: the library's new Entities before authoring",
             # an ingest file of the seed note (raw_path + doc_id): validated with --writer
             # author; its create_atoms' documents give the seed note its FED ledger rows
             "status": "ingested", "ops": ops, "drops": [], "unbanked": [],
             "injection_reports": [], "open_questions_logged": False}
        out_files[lib] = (text, f)
        libs[lib] = {"entities": len(es), "ops": len(ops), "doc_id": doc_id,
                     "seed_note": f"seed-source-{lib}.md", "ops_file": f"seed-{lib}.ops.json",
                     "register_as": f"kb/_raw/{lib}/_seeds/{run}.md"}
    stats = {"entities": len(rows), "stubs": sum(1 for e in rows if e["stub"]),
             "facets": sum(1 for e in rows if e["facet"]),
             "needs_owner": sum(1 for e in rows if not e["stub"] and "conflict" not in
                                (e.get("why") or "")),
             "conflicts": len(conflicts),
             "subtypes": sum(1 for e in rows if e.get("subtype")),
             "subtypes_low_confidence": sum(1 for e in rows if e.get("subtype_low_confidence")),
             "cross_folder": sum(1 for e in rows if len(e["folders"]) > 1),
             "by_library": {lib: sum(1 for e in rows if e["library"] == lib)
                            for lib in sorted({e["library"] for e in rows})}}
    return ({"run": run, "generated_at": today, "entities": rows, "conflicts": conflicts,
             "libraries": libs, "stats": stats}, out_files)


def _root(root):
    if root is not None:
        return Path(root)
    try:
        return kblib.kb_root()
    except Exception:                # noqa: BLE001 — no root: no dates found
        return Path(".")


def load_persons(path):
    """Person pre-pass rows (``kb_person_prep.py save``: ``{rows: [{uid, library,
    subtype, role_line, confidence}]}``) keyed by (library, uid)."""
    d = _json(path, "person pre-pass rows")
    rows = d.get("rows") if isinstance(d, dict) else d
    return {(r.get("library"), r["uid"]): r for r in rows or []
            if isinstance(r, dict) and r.get("uid")}


def cmd_plan(a):
    ident = _json(a.identities, "identities.json")
    man = _json(a.manifest, "manifest.json")
    alias = _json(a.alias_table, "alias table") if a.alias_table else None
    cfg = None
    if a.config:
        cfg = seed_config(_json(a.config, "kb-pipeline.json"))
    persons = load_persons(a.persons) if a.persons else None
    root = Path(a.kb).expanduser().parent if a.kb else None
    p, files = plan(ident, man, alias, a.contract_dir, a.run, a.today, seed_cfg=cfg,
                    root=root, persons=persons)
    kblib.write_json(a.out, p)
    sd = Path(a.source_dir)
    sd.mkdir(parents=True, exist_ok=True)
    for lib, (text, ops) in files.items():
        (sd / p["libraries"][lib]["seed_note"]).write_text(text, encoding="utf-8")
        kblib.write_json(sd / p["libraries"][lib]["ops_file"], ops)
    kblib.emit_summary(dict(p["stats"], out=str(a.out), source_dir=str(sd),
                            libraries=sorted(p["libraries"])))
    if p["conflicts"]:
        return kblib.EXIT_FAIL
    return kblib.EXIT_OK if p["entities"] else kblib.EXIT_VACUOUS


# ------------------------------------------------------------ apply / check

def _eid_of(alias_rows, uid):
    for row in alias_rows or []:
        for f in row.get("facets") or []:
            if isinstance(f, dict) and f.get("uid") == uid:
                return row.get("eid")
    return None


def apply_seed(identities, plan_, created, alias_rows=None, batch=None):
    """``(identities with the seeded rows rewritten, unfound)``."""
    seeded = {}
    for e in plan_.get("entities") or []:
        if not e.get("stub"):
            continue
        for n in e["names"]:
            seeded[(e["library"], n)] = e
    unfound = []
    rows = _rows(identities)
    for r in rows or []:
        e = seeded.get((r.get("library"), r.get("name")))
        if e is None or r.get("resolution") not in ("new", "existing"):
            continue
        ref = e["proposed_uid"]
        uid = (created or {}).get(ref)
        eid = e.get("eid") or _eid_of(alias_rows, uid)
        if not uid or not eid:
            unfound.append({"library": e["library"], "name": r["name"], "ref": ref,
                            "uid": uid, "eid": eid})
            continue
        r.pop("new_proposal", None)
        r.update(resolution="existing", uid=uid, eid=eid, seeded={"ref": ref, "uid": uid,
                                                                    "batch": batch})
    if isinstance(identities, dict):
        identities["counts"] = {x: sum(1 for r in rows if r.get("resolution") == x)
                                for x in sorted(P.RESOLUTIONS)}
        identities["new_for_checkpoint"] = [r for r in rows if r.get("resolution") == "new"]
    return identities, unfound


def cmd_apply(a):
    plan_ = _json(a.plan, "seed-plan.json")
    rec = _json(a.promoted, "the seed batch's batch.json")
    prom = rec.get("promote") or {}
    if not (rec.get("stage") in ("promoted", "closed") or prom.get("status") == "promoted"):
        raise InputMissing(f"the seed batch is {rec.get('stage')}: promote it first")
    ident = _json(a.identities, "identities.json")
    alias = _json(a.alias_table, "alias table") if a.alias_table else None
    ident, unfound = apply_seed(ident, plan_, prom.get("created") or {}, alias, rec.get("batch"))
    kblib.write_json(a.out, ident)
    kblib.emit_summary({"rewritten": sum(1 for r in _rows(ident) if r.get("seeded")),
                        "unfound": unfound, "out": a.out})
    return kblib.EXIT_FAIL if unfound else kblib.EXIT_OK


def check_table(plan_, alias_rows):
    """``(missing, other_library_entities)``: seeded names the table does not resolve to an
    Entity with a facet in their library, and the count of Entities that have a facet in a
    library other than the plan's."""
    idx = P.AliasIndex(alias_rows or [], isolated=kblib.isolated_libraries())
    libs = set(plan_.get("libraries") or [])
    missing = []
    for e in plan_.get("entities") or []:
        if not e.get("stub"):
            continue
        for n in e["names"]:
            scoped = idx.scoped(e["library"])
            eids = scoped.exact(n) or set()
            ok = any(scoped.facet_in(x, e["library"]) for x in eids if x in scoped.eids)
            if not ok:
                missing.append({"library": e["library"], "name": n, "ref": e["proposed_uid"]})
    other = sum(1 for r in alias_rows or []
                if any(set(P._facet_libraries(f)) - libs for f in r.get("facets") or []
                       if isinstance(f, dict)))
    return missing, other


def cmd_check(a):
    plan_ = _json(a.plan, "seed-plan.json")
    table = _json(a.alias_table, "alias table")
    missing, other = check_table(plan_, table)
    kblib.emit_summary({"seeded": sum(1 for e in plan_.get("entities") or [] if e.get("stub")),
                        "missing": missing, "other_library_entities": other,
                        "alias_rows": len(table)})
    return kblib.EXIT_FAIL if missing else kblib.EXIT_OK


def _parser():
    ap = argparse.ArgumentParser(description="Phase 4 wave seed batch: new Entities before authoring.")
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("plan")
    p.add_argument("--identities", required=True)
    p.add_argument("--manifest", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--source-dir", required=True)
    p.add_argument("--alias-table")
    p.add_argument("--contract-dir")
    p.add_argument("--run", default="run")
    p.add_argument("--today")
    p.add_argument("--kb", help="the kb dir; its parent is the root the raw paths are read "
                                "from (default: the configured KB root)")
    p.add_argument("--config", help="a kb-pipeline.json whose seed block to use (default: "
                                    "the plugin config)")
    p.add_argument("--persons", help="person pre-pass rows (kb_person_prep.py save): sets "
                                     "each seeded person's subtype and role line")
    p.set_defaults(fn=cmd_plan)
    q = sp.add_parser("apply")
    q.add_argument("--plan", required=True)
    q.add_argument("--promoted", required=True)
    q.add_argument("--identities", required=True)
    q.add_argument("--alias-table")
    q.add_argument("--out", required=True)
    q.set_defaults(fn=cmd_apply)
    c = sp.add_parser("check")
    c.add_argument("--plan", required=True)
    c.add_argument("--alias-table", required=True)
    c.set_defaults(fn=cmd_check)
    return ap


@kblib.stops_on_config_error
def main(argv=None, client=None):
    a = _parser().parse_args(argv)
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
