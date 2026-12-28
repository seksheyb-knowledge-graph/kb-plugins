#!/usr/bin/env python3
"""
kb_wf_script.py — build kb-ingest's Workflow inputs and scripts from the work dir,
so the orchestrator never retypes item paths or hand-builds author args
(learnings #5, #6, #7, #14, #19).

    kb_wf_script.py triage       --work <work> --run <run> [--only i001 i002]
    kb_wf_script.py identity     --work <work> --run <run> [--ask <identity-retry-ask.json>]
    kb_wf_script.py author-items --work <work> --run <run>
    kb_wf_script.py author       --work <work> [--run <run>] [--only <ids>] [--retry <violations.json>]
    kb_wf_script.py gate         --work <work> --run <run> [--only <ids>] [--scoped]
    kb_wf_script.py save <triage|identity|gate> --work <work> --from <task output> [--out <file>]
    common: [--kb <kb>] [--out <script.js>]

``--only`` takes item ids space- or comma-separated (``i007 i022`` or ``i007,i022``).
``author`` accepts ``--run`` and ignores it (its inputs come from ``groups.json``).

Each Workflow subcommand writes ``<work>/wf/<stage>.args.json`` and the complete
script ``<work>/wf/<stage>.js`` (or ``--out``): the template from
``skills/kb-ingest/references/workflow-templates.md``, the guard verbatim from
``injection-guard.md`` (so a saved script never carries a stale guard), the schema
constants from ``agent-schemas.md`` with ``LIBRARIES`` set, and the inputs embedded
as the constant ``A``. Run it with the Workflow tool's ``scriptPath``; pass no
``args``. Re-run the subcommand to regenerate after any input changes.

author-items
    Writes ``<work>/author-items.json``: one Workflow #2 item per ``batch.json``
    item with ``route: author``, from the sub-batch manifest (paths, pack), the run's
    excerpts (the family's when sliced, else the library's), ``triaged.json`` (entities,
    complexity, ``excluded_classes``, the revision analysis), ``identities.json``
    (the rows naming the item's entities), ``owners.json`` when present
    (``creates`` / ``pointsAt``, from ``kb_identity_prepass.py owners``) and the
    item's ``planEdits`` in ``batch.json``. Then run ``kb_author_groups.py``.

author
    Members come from ``groups.json`` (written from author-items.json), each refreshed with
    the current ``batch.json`` ``planEdits``, ``identities.json`` and ``owners.json``. ``--only``
    keeps the groups holding those items; ``--retry`` is ``{item id: {manifest,
    violations}}`` and sets each named item's ``retry``.

gate
    One row per ``refs_or_uids`` entry of ``atom-map.json`` rows with status
    ``ingested``, ``stateProposal`` from ``<work>/validate/<id>.json``,
    ``excludedClasses`` from triage and ``validateWarnings`` (``[{kind, message}]``,
    empty when none): the write-layer warnings of ``<work>/gate-report.json``
    (``kb_batch.py validate``) on that atom, matched by ``subject``, else by op
    ``index`` through the atom-map row's ``ops`` range (#73). ``--scoped`` sets ``scoped: true``, ``work`` and each
    row's fix ``round`` (from ``<work>/fix/<id>.json``, written by ``kb_fixpass.py``).
    ``--state-policy defer`` (scheduled runs) makes State supersession remedies
    ``defer`` findings.

Link-only atoms (fix 5, pre-Phase-4). A twin or one-pager item whose ops file only cites
its document on an atom (``link_document``, maybe ``append_lines``) and does not create or
revise it cannot be gated from its own file: the atom's text is in a sibling item's file (or
already in the graph). Such a row carries ``linkOnly: true`` and, when a sibling item of the
same sub-batch creates or revises the atom, ``siblingItems`` and ``siblingOpsPaths`` (the
sibling's ``<work>/staging/<id>.ops.json``, creator first). The gatekeeper reads the
sibling's file for what the atom claims and audits THIS item's contribution: that its raw
note supports the atom (provenance honesty) and the lines it appends. There is no sibling
path to a hub that is already live (``get_atom`` reads it). An item whose file holds no
ops has no atom-map refs, so it has no rows: ``gate`` lists such an item under
``gate_skipped_no_ops`` in the summary and never calls a gatekeeper for it.

``--work``, ``--run`` and ``--kb`` are made absolute first, so every path written
into the args is absolute (#56). The stdout summary carries ``familyExcerpt``
(``{item id: true|false}``: whether the item's family excerpt
``<run>/excerpts/<lib>--<family slug>.md`` was used; false means the library's
``<lib>.md``), ``familyExcerptFallback`` (items with a family whose sliced excerpt
is absent) (#57) and ``familyExcerptSameAsLibrary`` (items whose family excerpt body,
after its first header comment line, equals the library excerpt's: a real family
excerpt always adds its ``sources.md`` section, so equal content is a bad slice;
learning #80).

save (#60)
    Saves a Workflow return where the next step reads it: ``triage`` →
    ``<work>/triaged.json`` (``{triaged, lost}``: kb_identity_prepass ``--triaged``,
    ``author-items``), ``identity`` → ``<work>/identity-results.json``
    (``{identities}``: ``kb_identity_prepass.py merge --results``; pass ``--out`` for
    the retry pass's file), ``gate`` → ``<work>/gatekeeper.json`` (``{verdicts,
    sampled, skipped, unreturned}``: ``kb_fixpass.py build``). ``--from`` is a JSON
    array of rows, the stage's return object, either wrapped as ``{"results": …}`` or
    ``{"result": …}`` (the Workflow tool's task output),
    or a file (a task log) whose last such JSON value is used. Every row must carry
    its schema's required keys (triage: ``item.id`` and TriageSchema's required keys;
    identity: ``name``, ``library``, ``resolution``; gate: ``ref_or_uid``,
    ``ops_path``, ``verdict``, findings with ``check`` and ``severity``); any
    malformed row refuses the save (nothing written, rows listed under
    ``malformed``). ``chatter_suspected: [{item, field, marker}]`` reports string
    fields ``notes``, ``reason`` and ``drop_reason`` that hold pipeline chatter
    (SendMessage, learnings, run-end, friction, kb-ingest, the session, the
    pipeline; case-insensitive); data is never altered.
    Exit 0 saved · 1 malformed rows · 2 usage, or the input is missing or holds no
    return.

Exit 0 written · 2 an input is missing · 3 nothing to put in the workflow.
"""
import argparse
import json
import re
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
PLUGIN_DIR = SCRIPTS_DIR.parent
REFS = PLUGIN_DIR / "skills" / "kb-ingest" / "references"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kb_review  # noqa: E402
import kb_word_check  # noqa: E402
import kblib  # noqa: E402
import kb_tuning  # noqa: E402
import kb_paths  # noqa: E402

META_NAMES = {"triage": "kb-ingest-triage", "identity": "kb-ingest-identity",
              "author": "kb-ingest-author", "gate": "kb-ingest-gate"}
A_LINE = "const A = typeof args === 'string' ? JSON.parse(args) : args"


class Missing(Exception):
    pass


def _load(path, what=None):
    p = Path(path)
    if not p.is_file():
        raise Missing(f"missing {what or p.name}: {p}")
    return json.loads(p.read_text(encoding="utf-8"))


def _kb(args):
    if args.kb:
        return Path(args.kb).expanduser()
    return kblib.kb_dir_of_work(args.work) or kblib.kb_dir()


def _abs(kb, p):
    if not p:
        return p
    q = Path(p)
    return str(q if q.is_absolute() else (Path(kb).parent / q if str(p).startswith("kb/")
                                          else Path(kb) / q))


def _id_key(i):
    m = re.match(r"^i(\d+)$", str(i or ""))
    return (0, int(m.group(1)), "") if m else (1, 0, str(i))


# ---------------------------------------------------------------- templates

def guard_text():
    out = []
    for ln in (REFS / "injection-guard.md").read_text(encoding="utf-8").splitlines():
        if ln.startswith(">"):
            out.append(ln[1:].lstrip(" ") if ln.startswith("> ") else ln[1:])
    if not out:
        raise Missing("injection-guard.md has no quoted guard")
    return "\n".join(out).replace("\\", "\\\\").replace("`", "\\`").replace("${", "\\${")


def _js_blocks(md):
    return re.findall(r"```js\n(.*?)```", md, flags=re.S)


def schemas_text():
    blocks = _js_blocks((REFS / "agent-schemas.md").read_text(encoding="utf-8"))
    if not blocks:
        raise Missing("agent-schemas.md has no js block")
    return blocks[0]


def template(stage):
    md = (REFS / "workflow-templates.md").read_text(encoding="utf-8")
    blocks = _js_blocks(md)
    shared = blocks[0]
    body = next((b for b in blocks if f"name: '{META_NAMES[stage]}'" in b), None)
    if body is None:
        raise Missing(f"workflow-templates.md has no {META_NAMES[stage]} script")
    m = re.match(r"(export const meta = \{.*?\n\}\n)", body, flags=re.S)
    if not m:
        raise Missing(f"{META_NAMES[stage]}: no leading meta block")
    return shared, m.group(1), body[m.end():]


def render(stage, data, part=None):
    shared, meta, body = template(stage)
    if part:                       # chunk k of n (A6): a distinct workflow name per chunk
        meta = meta.replace(f"name: '{META_NAMES[stage]}'",
                            f"name: '{META_NAMES[stage]}-{part[0]}of{part[1]}'", 1)
    shared = re.sub(r"const GUARD = `(?:\\.|[^`\\])*`", lambda _: "const GUARD = `" + guard_text() + "`",
                    shared, count=1, flags=re.S)
    shared = "\n".join(ln for ln in shared.splitlines()
                       if not ln.startswith("// const LIBRARIES")
                       and not ln.startswith("// const TriageSchema"))
    embedded = "const A = " + json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    if A_LINE not in shared:
        raise Missing("workflow-templates.md shared block has no `const A = …` line")
    shared = shared.replace(A_LINE, embedded)
    libs = "const LIBRARIES = " + json.dumps(list(kblib.libraries()))
    return "\n".join([meta.rstrip(), "// generated by kb_wf_script.py: inputs embedded as A; "
                      "regenerate instead of editing", libs, schemas_text().rstrip(),
                      shared.rstrip(), body.lstrip()]) + "\n"


# ------------------------------------------------------------ chunks (A6)

def _units(stage, data):
    """The whole units a stage's script may be cut between: triage packs, identity
    batches, author groups (a chain group's segments stay together), gate units."""
    return {"triage": "packs", "identity": "batches", "author": "groups",
            "gate": "units"}[stage]


def _subset(stage, data, units):
    d = dict(data)
    key = _units(stage, data)
    d[key] = units
    if stage == "triage":
        ids = {i for p in units for i in p}
        d["items"] = [it for it in data["items"] if it["id"] in ids]
    elif stage == "gate":
        idx = sorted({k for u in units for k in u["atoms"]})
        remap = {k: n for n, k in enumerate(idx)}
        d["atoms"] = [data["atoms"][k] for k in idx]
        d[key] = [dict(u, atoms=[remap[k] for k in u["atoms"]]) for u in units]
    return d


def chunk(stage, data, limit):
    """``[data]`` cut into scripts under ``limit`` bytes, by whole units (A6). One
    unit larger than the limit on its own still gets a script (listed as oversize)."""
    key = _units(stage, data)
    units = list(data.get(key) or [])
    if len(render(stage, data).encode("utf-8")) <= limit or len(units) <= 1:
        return [data]
    base = len(render(stage, _subset(stage, data, [])).encode("utf-8"))
    out, cur, size = [], [], base

    def cost(u):
        return len(render(stage, _subset(stage, data, [u])).encode("utf-8")) - base

    for u in units:
        c = cost(u)
        if cur and size + c > limit:
            out.append(cur)
            cur, size = [], base
        cur.append(u)
        size += c
    if cur:
        out.append(cur)
    return [_subset(stage, data, us) for us in out]


# --------------------------------------------------------------- inputs

def manifest_items(work):
    m = _load(Path(work) / "manifest.json", "sub-batch manifest")
    if isinstance(m, list):
        return m
    return m.get("items") or (list(m.get("new") or []) + list(m.get("changed") or []))


def family_slug(family, library=None):
    """The family part of a sliced excerpt's name, ``<lib>--<slug>.md``: the same
    form as ``kb_slice_contract.family_slug`` (``_raw/Gmail Data`` -> ``gmail-data``)."""
    k = str(family or "")
    k = k[len("_raw/"):] if k.startswith("_raw/") else k
    if library and k.startswith(f"{library}/"):
        k = k[len(library) + 1:]
    return re.sub(r"[^a-z0-9]+", "-", k.lower()).strip("-")


# item id -> True when its family's sliced excerpt was used, False when it fell back
# to the library's (or has no family); reported as ``familyExcerpt`` (#57)
_FAMILY_USED = {}
# item id -> the family excerpt path it used (only when used), for the content check
_FAMILY_PATH = {}


def excerpt_info(run, lib, family):
    """``(path, family_used)``: ``<run>/excerpts/<lib>--<family slug>.md`` when it
    exists, else ``<run>/excerpts/<lib>.md`` (Missing when that is absent too)."""
    ex = Path(run) / "excerpts"
    if family:
        p = ex / f"{lib}--{family_slug(family, lib)}.md"
        if p.is_file():
            return str(p), True
    p = ex / f"{lib}.md"
    if not p.is_file():
        raise Missing(f"no contract excerpt {p}; run kb_slice_contract.py first")
    return str(p), False


def excerpt_for(run, lib, family, item=None):
    path, used = excerpt_info(run, lib, family)
    if item is not None:
        _FAMILY_USED[item] = used
        if used:
            _FAMILY_PATH[item] = path
    return path


def _excerpt_body(path):
    """An excerpt's text without its first line when that is the header comment (it
    names the library and family and the slice time), stripped; None if unreadable."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return None
    lines = text.splitlines()
    if lines and lines[0].lstrip().startswith("<!--"):
        lines = lines[1:]
    return "\n".join(lines).strip()


def same_as_library(family_path):
    """True when the family excerpt's body equals ``<lib>.md``'s beside it (learning
    #80: the family slice added nothing, so it is a bad slice)."""
    fp = Path(family_path)
    lib = fp.name.split("--", 1)[0]
    lp = fp.parent / f"{lib}.md"
    fb, lb = _excerpt_body(fp), _excerpt_body(lp)
    return fb is not None and lb is not None and fb == lb


def _excerpt_report(cmd, data, families):
    """The stdout summary's ``familyExcerpt`` ({id: bool}) and
    ``familyExcerptFallback`` (items with a family whose sliced excerpt is absent)."""
    used, paths = dict(_FAMILY_USED), dict(_FAMILY_PATH)
    if cmd == "author":
        for g in data.get("groups") or []:
            for m in g.get("members") or []:
                path = str(m.get("excerptPath") or "")
                used[m["id"]] = Path(path).name.startswith(
                    f"{m.get('library') or g.get('library')}--")
                if used[m["id"]]:
                    paths[m["id"]] = path
    if not used:
        return {}
    used = {k: used[k] for k in sorted(used, key=_id_key)}
    same = {}
    return {"familyExcerpt": used,
            "familyExcerptFallback": [i for i, u in used.items() if not u and families.get(i)],
            "familyExcerptSameAsLibrary": [
                i for i in used if i in paths
                and same.setdefault(paths[i], same_as_library(paths[i]))]}


def _families(work):
    try:
        return {it.get("id"): it.get("family") for it in manifest_items(work)}
    except Missing:
        return {}


def _mcp_server(a=None):
    """The run's MCP server name, put in ``args`` as ``mcpServer`` so every agent brief
    carries ``mcp_server`` (references/mcp-preflight.md). ``--mcp-server`` is the name the
    preflight resolved: it must be one of the configured names, and it is required when
    ``mcp_server`` lists more than one. No default: unset stops the run (exit 2)."""
    return kb_paths.require_mcp_server(kblib.load_config(), kblib.config_path(),
                                       chosen=getattr(a, "mcp_server", None))


def triage_args(a, kb):
    """Workflow #1's inputs. A manifest row with ``carried_from`` (``kb_route.py move
    --to next`` copied it, with its approved triage row) is never triaged again: it is
    left out and its id listed under ``carried_skipped`` (also with ``--only``)."""
    work, run = Path(a.work), Path(a.run)
    only = set(kblib.split_ids(a.only)) if a.only else None
    items, carried = [], []
    for it in sorted(manifest_items(work), key=lambda x: _id_key(x.get("id"))):
        if only and it.get("id") not in only:
            continue
        if it.get("carried_from"):
            carried.append(it.get("id"))
            continue
        changed = bool(it.get("prev_doc_id"))
        items.append({"id": it["id"], "rawPath": it["raw_path"],
                      "absPath": it.get("abs_path") or _abs(kb, it["raw_path"]),
                      "docId": it["doc_id"], "library": it["library"],
                      "family": it.get("family"),
                      "packPath": _abs(kb, it.get("pack_path")),
                      "excerptPath": excerpt_for(run, it["library"], it.get("family"), it["id"]),
                      "changeKind": "changed" if changed else "new",
                      "prevDocId": it.get("prev_doc_id"),
                      "ledgerAtoms": it.get("ledger_atoms") or [],
                      "prevBodyPath": _abs(kb, it.get("prev_body_path"))})
    import kb_triage_pack
    tun = kb_tuning.merged()
    packs = kb_triage_pack.pack(items, tun)
    return {"kb": str(kb), "batchId": work.name, "libraries": list(kblib.libraries()),
            "mcpServer": _mcp_server(a),
            "effort": kb_tuning.effort(a.effort), "items": items, "packs": packs,
            "packStats": kb_triage_pack.stats(packs, tun), "carried_skipped": carried}


def identity_args(a, kb):
    work, run = Path(a.work), Path(a.run)
    src = Path(a.ask) if a.ask else work / "identity-prepass.json"
    batches = _load(src).get("batches") or []
    excerpts = {}
    for it in manifest_items(work):
        lib, fam = it["library"], it.get("family")
        excerpts[lib] = excerpt_for(run, lib, None)
        path = excerpt_for(run, lib, fam, it["id"])
        if fam and _FAMILY_USED[it["id"]]:       # the key the template builds (#57)
            excerpts[f"{lib}--{family_slug(fam, lib)}"] = path
    return {"kb": str(kb), "libraries": list(kblib.libraries()),
            "isolatedLibraries": sorted(kblib.isolated_libraries()),
            "mcpServer": _mcp_server(a),
            "effort": kb_tuning.effort(a.effort),
            "aliasTable": str(work / "packs" / "alias-table.json"), "excerpts": excerpts,
            "batches": batches}


def _triaged(work):
    t = _load(Path(work) / "triaged.json")
    rows = t.get("triaged") if isinstance(t, dict) else t
    return {r["item"]["id"]: r for r in rows or [] if isinstance(r, dict) and r.get("item")}


def author_items(a, kb):
    work, run = Path(a.work), Path(a.run)
    rec = _load(work / "batch.json")
    man = {it["id"]: it for it in manifest_items(work)}
    tri = _triaged(work)
    ident = _load(work / "identities.json").get("identities") or []
    owners_p = work / "owners.json"
    owners = (_load(owners_p).get("items") or {}) if owners_p.is_file() else {}
    out = []
    for row in sorted(rec.get("items") or [], key=lambda r: _id_key(r.get("id"))):
        if row.get("route") != "author":
            continue
        i = row["id"]
        it, t = man.get(i), tri.get(i)
        if it is None or t is None:
            raise Missing(f"{i}: not in the sub-batch manifest or triaged.json")
        tr, rev = t.get("triage") or {}, t.get("revision")
        ents = tr.get("entities") or []
        lib = it["library"]
        ids = [r for r in ident if r.get("library") == lib and r.get("name") in ents]
        item = {"id": i, "rawPath": it["raw_path"],
                "absPath": it.get("abs_path") or _abs(kb, it["raw_path"]),
                "docId": it["doc_id"], "library": lib, "family": it.get("family"),
                "excerptPath": excerpt_for(run, lib, it.get("family"), i),
                "packPath": _abs(kb, it.get("pack_path")),
                "complexity": row.get("complexity") or tr.get("complexity") or "simple",
                "docKind": tr.get("doc_kind"), "mtime": it.get("mtime"), "size": it.get("size"),
                "entities": ents, "opsPath": str(work / "staging" / f"{i}.ops.json"),
                "identities": ids,
                "creates": (owners.get(i) or {}).get("creates", []),
                "pointsAt": (owners.get(i) or {}).get("pointsAt", []),
                "planEdits": row.get("planEdits") or [],
                "excludedClasses": tr.get("excluded_classes") or [],
                "revision": None, "retry": None}
        if rev and it.get("prev_doc_id"):   # a changed note: the author writes the delta
            item["revision"] = {"classification": rev.get("classification"),
                                "prevDocId": it.get("prev_doc_id"),
                                "prevBodyPath": _abs(kb, it.get("prev_body_path")),
                                "perAtom": [{"uid": p.get("uid"), "impact": p.get("impact"),
                                             "rev": p.get("rev"), "reason": p.get("reason"),
                                             "currently_disputed": p.get("currently_disputed")}
                                            for p in rev.get("per_atom") or []]}
        out.append(item)
    return out


def _current_members(work):
    """``member -> member`` with what may have changed since ``groups.json`` was written:
    ``planEdits`` from ``batch.json`` (an operator's words for a fix round), and the
    identity rows and ``creates`` / ``pointsAt`` from ``identities.json`` / ``owners.json``.
    ``groups.json`` is never regenerated, so without this those edits never reach the
    author. The row's list replaces the member's, so a changed or removed edit takes effect;
    the group planner's own hub notes (``HUB ...``) are kept."""
    work = Path(work)

    def opt(name):
        p = work / name
        return _load(p) if p.is_file() else None

    rec, ident, owners = opt("batch.json"), opt("identities.json"), opt("owners.json")
    rows = {r.get("id"): r for r in (rec or {}).get("items") or [] if isinstance(r, dict)}

    def refresh(m):
        m = dict(m)
        row = rows.get(m["id"])
        if row is not None:
            now = list(row.get("planEdits") or [])
            hubs = [e for e in m.get("planEdits") or []
                    if str(e).startswith("HUB ") and e not in now]
            m["planEdits"] = now + hubs
        if ident is not None:
            ents = m.get("entities") or []
            now = [r for r in ident.get("identities") or []
                   if r.get("library") == m.get("library") and r.get("name") in ents]
            if now:
                m["identities"] = now
        if owners is not None:
            own = (owners.get("items") or {}).get(m["id"]) or {}
            m["creates"], m["pointsAt"] = own.get("creates", []), own.get("pointsAt", [])
        return m

    return refresh


def author_args(a, kb):
    work = Path(a.work)
    refresh = _current_members(work)
    groups = _load(work / "groups.json").get("groups") or []
    only = set(kblib.split_ids(a.only)) if a.only else None
    retry = _load(Path(a.retry)) if a.retry else {}
    keep = []
    for g in groups:
        if only and not (set(g.get("items") or []) & only):
            continue
        g = dict(g, members=[dict(refresh(m), retry=retry.get(m["id"]) or m.get("retry"))
                             for m in g.get("members") or []])
        keep.append(normalise_group(g))
    return {"kb": str(kb), "batchId": work.name, "workDir": str(work),
            "isolatedLibraries": sorted(kblib.isolated_libraries()),
            "mcpServer": _mcp_server(a),
            "effort": kb_tuning.effort(a.effort),
            "scriptsDir": str(SCRIPTS_DIR),
            "opsSpec": str(REFS / "ops-spec.md"),
            "identitiesPath": str(work / "identities.json"), "groups": keep}


def normalise_group(g):
    """Every group the author template sees has ``segments: [{items, model}]`` (2.2.0
    groups.json carries them; a 2.1 groups.json gets one segment, Opus when the group
    is dense, as 2.1 routed it) and ``model`` (Opus when any segment is)."""
    segs = [s for s in (g.get("segments") or []) if isinstance(s, dict) and s.get("items")]
    if not segs:
        segs = [{"items": list(g.get("items") or [m["id"] for m in g.get("members") or []]),
                 "model": "opus" if g.get("complexity") == "dense" else "sonnet"}]
    have = {m["id"] for m in g.get("members") or []}
    segs = [dict(s, items=[i for i in s["items"] if i in have]) for s in segs]
    segs = [s for s in segs if s["items"]]
    return dict(g, segments=segs,
                model="opus" if any(s.get("model") == "opus" for s in segs) else "sonnet")


def _op_atom(op):
    """The atom an op acts on (a create's ref, an update's uid, an edge's source)."""
    if not isinstance(op, dict):
        return None
    for k in ("ref", "uid", "from"):
        if isinstance(op.get(k), str):
            return op[k]
    return None


def validate_warnings(work, atom_map):
    """``{(item, refOrUid): [{kind, message}]}`` from ``<work>/gate-report.json``
    (``kb_batch.py validate --out``; #73). A warning goes to the atom its ``subject``
    names (an edge subject ``a->b`` by its source); else, by its op ``index``, to the
    item whose atom-map ``ops: [start, end]`` holds it (as ``kb_batch.item_for``),
    on the atom that op acts on, or on every atom of that item when the op names
    none of them."""
    rep = Path(work) / "gate-report.json"
    if not rep.is_file():
        return {}
    try:
        warnings = (json.loads(rep.read_text(encoding="utf-8")) or {}).get("warnings") or []
    except (ValueError, AttributeError):
        return {}
    ops = []
    bo = Path(work) / "batch-ops.json"
    if bo.is_file():
        try:
            ops = (json.loads(bo.read_text(encoding="utf-8")) or {}).get("ops") or []
        except (ValueError, AttributeError):
            ops = []
    rows = [r for r in atom_map if isinstance(r, dict)]
    owner = {}
    for r in rows:
        for u in r.get("refs_or_uids") or []:
            owner.setdefault(u, r.get("item"))
    out = {}
    for w in warnings:
        if not isinstance(w, dict):
            continue
        entry = {"kind": w.get("kind"), "message": w.get("message")}
        subj = w.get("subject") if isinstance(w.get("subject"), str) else None
        cands = [subj] + ([subj.split("->", 1)[0]] if subj and "->" in subj else [])
        hit = next((c for c in cands if c in owner), None)
        if hit:
            out.setdefault((owner[hit], hit), []).append(entry)
            continue
        idx = w.get("index")
        if not isinstance(idx, int) or isinstance(idx, bool):
            continue
        row = next((r for r in rows if (r.get("ops") or [0, 0])[0] <= idx
                    < (r.get("ops") or [0, 0])[1]), None)
        if row is None:
            continue
        uids = list(row.get("refs_or_uids") or [])
        on = _op_atom(ops[idx]) if 0 <= idx < len(ops) else None
        for u in ([on] if on in uids else uids):
            out.setdefault((row.get("item"), u), []).append(entry)
    return out


def _groups_index(work):
    """``{item: (group position, gid, model of its segment, [member items])}`` from
    ``<work>/groups.json``; {} when absent (each item is then its own group)."""
    p = Path(work) / "groups.json"
    if not p.is_file():
        return {}
    try:
        gs = (json.loads(p.read_text(encoding="utf-8")) or {}).get("groups") or []
    except (OSError, ValueError, AttributeError):
        return {}
    out = {}
    for n, g in enumerate(gs):
        g = normalise_group(g) if g.get("members") else dict(
            g, segments=g.get("segments") or [{"items": g.get("items") or [],
                                               "model": g.get("model") or "sonnet"}])
        items = list(g.get("items") or [])
        for s in g.get("segments") or []:
            for i in s.get("items") or []:
                out[i] = (n, g.get("gid"), s.get("model") or "sonnet", items)
    return out


def _ops_chars(work, item):
    try:
        return (Path(work) / "staging" / f"{item}.ops.json").stat().st_size
    except OSError:
        return 0


def gate_units(work, atoms, tuning=None):
    """Proposal G: one gatekeeper per AUTHOR GROUP (it sees the whole chain, so
    cross-item rev chains and duplicates are visible). Small groups are packed up to
    ``gate.max_items`` items and ``gate.max_chars`` characters of ops; a group with an
    Opus segment, or over the character cap, gets its own gatekeeper; a unit holds at
    most ``gate.max_atoms`` atoms (a larger group is split, in item order).
    Returns ``[{label, gids, items, atoms: [indexes into atoms]}]``."""
    t = tuning if isinstance(tuning, dict) else kb_tuning.merged()
    gcfg = t["gate"]
    max_items, max_chars = int(gcfg["max_items"]), int(gcfg["max_chars"])
    max_atoms = int(gcfg.get("max_atoms") or 40)
    gi = _groups_index(work)
    by_group, order = {}, []
    for k, row in enumerate(atoms):
        i = row["item"]
        n, gid, model, _ = gi.get(i, (10 ** 6 + len(order), f"item:{i}", "sonnet", [i]))
        if gid not in by_group:
            by_group[gid] = {"pos": n, "gid": gid, "items": [], "atoms": [], "opus": False}
            order.append(gid)
        g = by_group[gid]
        if i not in g["items"]:
            g["items"].append(i)
        g["atoms"].append(k)
        g["opus"] = g["opus"] or model == "opus"
    groups = sorted((by_group[x] for x in order), key=lambda g: (g["pos"], _id_key(g["gid"])))
    for g in groups:
        g["chars"] = sum(_ops_chars(work, i) for i in g["items"])
    units, cur = [], None

    def flush():
        nonlocal cur
        if cur:
            units.append(cur)
        cur = None

    for g in groups:
        alone = (g["opus"] or g["chars"] > max_chars or len(g["items"]) >= max_items
                 or len(g["atoms"]) > max_atoms)
        if alone:
            flush()
            for s in range(0, len(g["atoms"]), max_atoms):
                part = g["atoms"][s:s + max_atoms]
                items = [i for i in g["items"] if any(atoms[k]["item"] == i for k in part)]
                units.append({"gids": [g["gid"]], "items": items, "atoms": part,
                              "chars": g["chars"]})
            continue
        if cur and (len(cur["items"]) + len(g["items"]) > max_items
                    or cur["chars"] + g["chars"] > max_chars
                    or len(cur["atoms"]) + len(g["atoms"]) > max_atoms):
            flush()
        if cur is None:
            cur = {"gids": [], "items": [], "atoms": [], "chars": 0}
        cur["gids"].append(g["gid"])
        cur["items"] += g["items"]
        cur["atoms"] += g["atoms"]
        cur["chars"] += g["chars"]
    flush()
    seen = {}
    for u in units:
        base = u["gids"][0] + (f"+{len(u['gids']) - 1}" if len(u["gids"]) > 1 else "")
        seen[base] = seen.get(base, 0) + 1
        u["label"] = base + (f"#{seen[base]}" if seen[base] > 1 else "")
        u.pop("chars", None)
    for u in units:      # every item's group siblings, for cross-item reading (G)
        sib = []
        for i in u["items"]:
            for j in gi.get(i, (0, None, None, [i]))[3]:
                if j not in sib:
                    sib.append(j)
        u["groupOpsPaths"] = [str(Path(work) / "staging" / f"{j}.ops.json") for j in sib
                              if (Path(work) / "staging" / f"{j}.ops.json").is_file()]
    return units


LINK_OPS = ("link_document",)
APPEND_OPS = ("append_lines",)


def _item_ops(work, item):
    """The ops of ``<work>/staging/<item>.ops.json`` ([] when absent or unreadable)."""
    p = Path(work) / "staging" / f"{item}.ops.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    ops = data.get("ops") if isinstance(data, dict) else None
    return [o for o in ops or [] if isinstance(o, dict)]


def touch_kinds(ops, u):
    """How a file's ops touch ``u``: a set of ``create`` (create_atom with that ref),
    ``link`` (link_document), ``append`` (append_lines) and ``other`` (any other op that
    names ``u`` as its uid or the source of an edge)."""
    out = set()
    for op in ops:
        name = op.get("op")
        if name == "create_atom":
            if op.get("ref") == u:
                out.add("create")
        elif op.get("uid") == u:
            out.add("link" if name in LINK_OPS else "append" if name in APPEND_OPS else "other")
        elif name == "add_edge" and op.get("from") == u:
            out.add("other")
    return out


def link_only(kinds):
    """True when a file only cites its document on the atom: link_document and/or
    append_lines, nothing that creates or revises it."""
    return bool(kinds) and kinds <= {"link", "append"}


def sibling_info(work, amap, item, u, cache):
    """``([item ids], [ops paths])`` of the OTHER items of the sub-batch that write atom
    ``u`` (creator first, then reviser), from their staging files."""
    found = []
    for r in amap:
        j = r.get("item")
        if j == item or u not in (r.get("refs_or_uids") or []):
            continue
        ops = cache.setdefault(j, _item_ops(work, j))
        k = touch_kinds(ops, u)
        if "create" in k:
            found.append((0, j))
        elif "other" in k:
            found.append((1, j))
    found = sorted(set(found), key=lambda t: (t[0], _id_key(t[1])))
    ids = [j for _, j in found]
    return ids, [str(Path(work) / "staging" / f"{j}.ops.json") for j in ids]


def gate_args(a, kb):
    work, run = Path(a.work), Path(a.run)
    man = {it["id"]: it for it in manifest_items(work)}
    tri = _triaged(work)
    only = set(kblib.split_ids(a.only)) if a.only else None
    atoms = []
    amap = _load(work / "atom-map.json")
    vwarn = validate_warnings(work, amap)
    record = kblib.read_json(work / "batch.json") or {}
    cache = {}
    no_ops = []
    for r in amap:
        i = r.get("item")
        if r.get("status") != "ingested" or i not in man or (only and i not in only):
            continue
        if not (r.get("refs_or_uids") or []):
            no_ops.append(i)
            continue
        it = man[i]
        v = work / "validate" / f"{i}.json"
        props = {p.get("uid") for p in (_load(v).get("state_proposals") or [])} \
            if v.is_file() else set()
        excl = ((tri.get(i) or {}).get("triage") or {}).get("excluded_classes") or []
        own = cache.setdefault(i, _item_ops(work, i))
        gaps = kb_word_check.omissions(own, r["refs_or_uids"], it.get("doc_id"),
                                       it.get("abs_path") or _abs(kb, it["raw_path"]), kb)
        for u in r.get("refs_or_uids") or []:
            row = {"item": i, "refOrUid": u, "opsPath": str(work / "staging" / f"{i}.ops.json"),
                   "rawPath": it["raw_path"],
                   "absPath": it.get("abs_path") or _abs(kb, it["raw_path"]),
                   "library": it["library"], "packPath": _abs(kb, it.get("pack_path")),
                   "excerptPath": excerpt_for(run, it["library"], it.get("family"), i),
                   "validateWarnings": vwarn.get((i, u), [])}
            if gaps.get(u):
                row["omissions"] = gaps[u]
            near = kb_review.near_duplicates(record, u)
            if near:
                row["nearDuplicates"] = [{"refs": [x for x in n["refs"] if x != u],
                                          "names": n.get("names"), "against": n.get("against")}
                                         for n in near]
            if u in props:
                row["stateProposal"] = True
            if excl:
                row["excludedClasses"] = excl
            if link_only(touch_kinds(own, u)):
                row["linkOnly"] = True
                sib, paths = sibling_info(work, amap, i, u, cache)
                if sib:
                    row["siblingItems"], row["siblingOpsPaths"] = sib, paths
            if a.scoped:
                fx = work / "fix" / f"{i}.json"
                row["round"] = (_load(fx).get("round") or 1) if fx.is_file() else 1
            atoms.append(row)
    out = {"atoms": atoms, "units": gate_units(work, atoms), "statePolicy": a.state_policy,
           "workDir": str(work), "batchId": work.name, "effort": kb_tuning.effort(a.effort),
           "mcpServer": _mcp_server(a)}
    if no_ops:
        out["skippedNoOps"] = sorted(set(no_ops), key=_id_key)
    if a.scoped:
        out.update(scoped=True, work=str(work))
    return out


# ------------------------------------------------------------------- save (#60)

OMITTED = "omitted-wording"
SAVE_FILES = {"triage": "triaged.json", "identity": "identity-results.json",
              "gate": "gatekeeper.json"}
# the list each stage's return holds, and the keys kept beside it
SAVE_LIST = {"triage": "triaged", "identity": "identities", "gate": "verdicts"}
SAVE_KEEP = {"triage": ("lost",), "identity": (), "gate": ("sampled", "skipped", "unreturned")}
TRIAGE_REQUIRED = ("library", "atom_worthy", "doc_kind", "multi_doc", "entities", "categories",
                   "complexity")
IDENTITY_REQUIRED = ("name", "library", "resolution")
GATE_REQUIRED = ("ref_or_uid", "ops_path", "verdict")
CHATTER_FIELDS = ("notes", "reason", "drop_reason")
CHATTER_MARKERS = ("SendMessage", "learnings", "run-end", "friction", "kb-ingest",
                   "the session", "the pipeline")


def _json_values(text):
    """Every top-level JSON object or array in ``text``, in order (a whole-file JSON
    document is one value; a log with JSON in it gives each value it holds)."""
    try:
        return [json.loads(text)]
    except ValueError:
        pass
    dec, out, i, n = json.JSONDecoder(), [], 0, len(text)
    while i < n:
        if text[i] in "{[":
            try:
                v, end = dec.raw_decode(text, i)
            except ValueError:
                i += 1
                continue
            out.append(v)
            i = end
        else:
            i += 1
    return out


def _stage_return(stage, v):
    """``(rows, extra)`` when ``v`` is a return of ``stage`` (a JSON array of rows, the
    stage's own object, or either wrapped as ``{"results": …}``), else None."""
    for _ in range(3):
        if isinstance(v, dict) and SAVE_LIST[stage] not in v:
            # "result": the Workflow tool's task output wraps the script's return
            for key in ("results", "result"):
                if key in v:
                    v = v[key]
                    break
        if isinstance(v, str) and v.lstrip()[:1] in ("{", "["):
            try:
                v = json.loads(v)
            except ValueError:
                return None
    if isinstance(v, list):
        return v, {}
    if isinstance(v, dict) and isinstance(v.get(SAVE_LIST[stage]), list):
        return v[SAVE_LIST[stage]], {k: v[k] for k in SAVE_KEEP[stage] if k in v}
    return None


def _row_id(stage, r, n):
    if not isinstance(r, dict):
        return f"#{n}"
    if stage == "triage":
        it = r.get("item")
        return (it.get("id") if isinstance(it, dict) else None) or f"#{n}"
    if stage == "identity":
        return f"{r.get('library') or '?'}:{r.get('name')}" if r.get("name") else f"#{n}"
    item = _item_of_ops(r.get("ops_path"))
    return f"{item}:{r.get('ref_or_uid')}" if item else (r.get("ref_or_uid") or f"#{n}")


def _item_of_ops(ops_path):
    m = re.search(r"([^/\\]+)\.ops\.json$", str(ops_path or ""))
    return m.group(1) if m else None


def _missing(d, keys):
    return [k for k in keys if not isinstance(d, dict) or k not in d or d[k] is None]


def _row_problems(stage, r):
    if not isinstance(r, dict):
        return ["not an object"]
    probs = []
    if stage == "triage":
        it, tr = r.get("item"), r.get("triage")
        if not isinstance(it, dict) or not it.get("id"):
            probs.append("item.id missing")
        if not isinstance(tr, dict):
            probs.append("triage missing (the agent returned nothing)")
        else:
            probs += [f"triage.{k} missing" for k in _missing(tr, TRIAGE_REQUIRED)]
        rev = r.get("revision")
        if rev is not None:
            if not isinstance(rev, dict):
                probs.append("revision is not an object")
            else:
                probs += [f"revision.{k} missing"
                          for k in _missing(rev, ("classification", "per_atom"))]
    elif stage == "identity":
        probs += [f"{k} missing" for k in _missing(r, IDENTITY_REQUIRED)]
    else:
        probs += [f"{k} missing" for k in _missing(r, GATE_REQUIRED)]
        if r.get("verdict") not in (None, "pass", "flag"):
            probs.append(f"verdict {r.get('verdict')!r} is not pass or flag")
        fs = r.get("findings")
        if fs is not None and not isinstance(fs, list):
            probs.append("findings is not a list")
        for k, f in enumerate(fs if isinstance(fs, list) else []):
            miss = _missing(f, ("check", "severity"))
            if miss:
                probs.append(f"findings[{k}]: {', '.join(miss)} missing")
            elif f["severity"] not in ("block", "warn", "defer"):
                probs.append(f"findings[{k}].severity {f['severity']!r} is not block, warn "
                             "or defer")
    return probs


def chatter(stage, rows):
    """``[{item, field, marker}]``: string fields ``notes``, ``reason`` and
    ``drop_reason`` (at any depth) holding a pipeline-chatter marker, case-insensitive.
    Report only; the data is never altered."""
    out = []

    def walk(x, path, rid):
        if isinstance(x, dict):
            for k, v in x.items():
                sub = f"{path}.{k}" if path else k
                if k in CHATTER_FIELDS and isinstance(v, str):
                    low = v.casefold()
                    for m in CHATTER_MARKERS:
                        if m.casefold() in low:
                            out.append({"item": rid, "field": sub, "marker": m})
                else:
                    walk(v, sub, rid)
        elif isinstance(x, list):
            for k, v in enumerate(x):
                walk(v, f"{path}[{k}]", rid)

    for n, r in enumerate(rows):
        walk(r, "", _row_id(stage, r, n))
    return out


def _keep_carried(work, out, rows):
    """Triage rows of carried items survive a later ``save triage``: ``triage_args``
    skips manifest rows with ``carried_from``, so the new return lacks them, and
    overwriting ``triaged.json`` would drop their approved rows. Returns the rows to
    write (new rows, then kept carried rows) and the kept ids."""
    try:
        carried = {it.get("id") for it in manifest_items(work) if it.get("carried_from")}
    except Exception:
        carried = set()
    if not carried or not out.is_file():
        return rows, []
    try:
        old = (json.loads(out.read_text(encoding="utf-8")) or {}).get(SAVE_LIST["triage"]) or []
    except (OSError, ValueError, AttributeError):
        return rows, []
    have = {_row_id("triage", r, n) for n, r in enumerate(rows)}
    kept = [r for n, r in enumerate(old)
            if _row_id("triage", r, n) in carried and _row_id("triage", r, n) not in have]
    return rows + kept, [_row_id("triage", r, 0) for r in kept]


def omission_findings(verdict):
    """A verdict whose ``must-fix`` omissions are block findings too, so that the fix round
    and Checkpoint 2, which read findings, see them."""
    must = [o for o in verdict.get("omissions") or [] if o.get("ruling") == "must-fix"]
    if not must:
        return verdict
    findings = list(verdict.get("findings") or [])
    told = " ".join(str(f.get("evidence")) for f in findings if f.get("check") == OMITTED)
    findings += [{"check": OMITTED, "severity": "block",
                  "evidence": f"{o.get('id')}: {o.get('note') or 'wording of the source clause is missing'}",
                  "suggestion": "Restore the missing wording from the source clause."}
                 for o in must if str(o.get("id")) not in told]
    return dict(verdict, verdict="flag", findings=findings)


def save(a):
    """``(exit, summary extra)`` for ``save <stage> --work W --from F [--out O]``."""
    if not Path(a.work).is_dir():
        raise Missing(f"missing work dir: {a.work}")
    srcs = [Path(f).expanduser() for f in (a.from_ if isinstance(a.from_, list) else [a.from_])]
    rows, extra = [], {}
    for src in srcs:          # 2.2.0 (A6): one task output per chunk script, saved together
        if not src.is_file():
            raise Missing(f"missing task output: {src}")
        try:
            text = src.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            raise Missing(f"unreadable task output {src}: {e}") from e
        got = None
        for v in reversed(_json_values(text)):
            got = _stage_return(a.stage, v)
            if got is not None:
                break
        if got is None:
            raise Missing(f"{src}: no JSON array, {{\"results\": [...]}} or "
                          f"{{\"{SAVE_LIST[a.stage]}\": [...]}} in it")
        rows += got[0]
        for k, v in got[1].items():
            extra[k] = (extra.get(k) or []) + v if isinstance(v, list) else v
    src = srcs[0] if len(srcs) == 1 else [str(x) for x in srcs]
    out = Path(a.out).expanduser().resolve() if a.out else Path(a.work) / SAVE_FILES[a.stage]
    res = {"stage": a.stage, "from": src if isinstance(src, list) else str(src), "out": str(out), "rows": len(rows),
           "chatter_suspected": chatter(a.stage, rows)}
    bad = []
    for n, r in enumerate(rows):
        probs = _row_problems(a.stage, r)
        if probs:
            bad.append({"row": n, "id": _row_id(a.stage, r, n), "problems": probs})
    if bad:
        res.update(malformed=bad, written=False)
        return kblib.EXIT_FAIL, res
    if a.stage == "triage":
        rows, kept = _keep_carried(Path(a.work), out, rows)
        if kept:
            res["carried_kept"] = kept
    if a.stage == "gate":
        rows = [omission_findings(r) for r in rows]
    kblib.write_json(out, dict({SAVE_LIST[a.stage]: rows}, **extra))
    res["written"] = True
    if a.stage == "gate":
        res["review_recorded"] = kb_review.record(Path(a.work), rows)
    return kblib.EXIT_OK, res


BUILDERS = {"triage": (triage_args, lambda d: d["items"]),
            "identity": (identity_args, lambda d: d["batches"]),
            "author": (author_args, lambda d: d["groups"]),
            "gate": (gate_args, lambda d: d["atoms"])}


def _parser():
    ap = argparse.ArgumentParser(description="Build kb-ingest Workflow inputs and scripts.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sv = sub.add_parser("save", help="save a Workflow task output where the next step reads it")
    sv.add_argument("stage", choices=sorted(SAVE_FILES))
    sv.add_argument("--work", required=True)
    sv.add_argument("--from", dest="from_", required=True, nargs="+",
                    help="the task output: a JSON array, {\"results\": [...]}, the stage's "
                         "return object, or a file whose last JSON value is one of those")
    sv.add_argument("--out", help="default <work>/triaged.json | identity-results.json | "
                                  "gatekeeper.json")
    sv.add_argument("--kb")
    for name in ("triage", "identity", "author-items", "author", "gate"):
        p = sub.add_parser(name)
        p.add_argument("--work", required=True)
        p.add_argument("--kb")
        p.add_argument("--out")
        if name != "author":
            p.add_argument("--run", required=True, help="the run dir (holds excerpts/)")
        else:
            p.add_argument("--run", help="accepted and ignored: author reads groups.json")
        if name in ("triage", "author", "gate"):
            p.add_argument("--only", nargs="+", metavar="ID",
                           help="item ids, space- or comma-separated")
        if name == "identity":
            p.add_argument("--ask", help="identity-retry-ask.json for the retry pass")
        if name == "author":
            p.add_argument("--retry", help="{item id: {manifest, violations}}")
        if name != "author-items":
            p.add_argument("--mcp-server", help="the MCP server name the preflight resolved "
                                                "(references/mcp-preflight.md); must be one "
                                                "of mcp_server's names, required when it "
                                                "lists more than one")
            p.add_argument("--effort", help="the session's selected effort level for every "
                                            "agent() call (default: concurrency.effort in "
                                            "kb-pipeline.json, else medium; low is raised to "
                                            "medium)")
            p.add_argument("--limit", type=int, help="script size cap in bytes (default "
                                                    "concurrency.script_limit_bytes, 470000)")
        if name == "gate":
            p.add_argument("--scoped", action="store_true")
            p.add_argument("--state-policy", choices=["propose", "defer"], default="propose",
                           help="defer: State supersession remedies become defer findings "
                                "(scheduled runs, unattended-policy U3)")
    return ap


@kblib.stops_on_config_error
def main(argv=None):
    a = _parser().parse_args(argv)
    # #56: absolute from here on, so every path written into the args is absolute
    for k in ("work", "run", "kb"):
        if getattr(a, k, None):
            setattr(a, k, str(Path(getattr(a, k)).expanduser().resolve()))
    kblib.pin_kb_from_work(a.work)        # #51: --work <kb>/_state/work/<id> pins the root
    _FAMILY_USED.clear()
    _FAMILY_PATH.clear()
    summary = {"subcommand": a.cmd, "work": a.work}
    try:
        work = Path(a.work)
        if a.cmd == "save":
            code, extra = save(a)
            summary.update(extra)
        elif a.cmd == "author-items":
            items = author_items(a, _kb(a))
            out = Path(a.out) if a.out else work / "author-items.json"
            kblib.write_json(out, items)
            summary.update(out=str(out), items=len(items))
            summary.update(_excerpt_report(a.cmd, {}, _families(work)))
            code = kblib.EXIT_OK if items else kblib.EXIT_VACUOUS
        else:
            build, count = BUILDERS[a.cmd]
            data = build(a, _kb(a))
            if a.cmd == "triage":             # summary only, never embedded in the script
                summary["carried_skipped"] = data.pop("carried_skipped", [])
            if a.cmd == "gate":
                summary["gate_skipped_no_ops"] = data.pop("skippedNoOps", [])
                summary["link_only"] = sum(1 for r in data["atoms"] if r.get("linkOnly"))
                summary["link_only_no_sibling"] = sum(1 for r in data["atoms"]
                                                      if r.get("linkOnly") and not r.get("siblingOpsPaths"))
                try:
                    summary["review_snapshot"] = bool(kb_review.snapshot(work, data["atoms"]))
                except kb_review.Stop as e:
                    raise Missing(str(e)) from e
            if a.cmd == "triage":
                summary["triage_packing"] = data.pop("packStats", {})
            wf = work / "wf"
            kblib.write_json(wf / f"{a.cmd}.args.json", data)
            out = Path(a.out) if a.out else wf / f"{a.cmd}.js"
            out.parent.mkdir(parents=True, exist_ok=True)
            limit = int(a.limit or kb_tuning.concurrency()["script_limit_bytes"])
            parts = chunk(a.cmd, data, limit)
            for old in out.parent.glob(f"{out.stem}-*of*.js"):
                old.unlink()                  # a stale chunk of an earlier build
            paths = []
            if len(parts) == 1:
                out.write_text(render(a.cmd, data), encoding="utf-8")
                paths.append(out)
            else:
                if out.exists():
                    out.unlink()              # never leave the unchunked script to run
                for k, d in enumerate(parts, 1):
                    q = out.with_name(f"{out.stem}-{k}of{len(parts)}.js")
                    q.write_text(render(a.cmd, d, (k, len(parts))), encoding="utf-8")
                    paths.append(q)
            n = len(count(data))
            sizes = [q.stat().st_size for q in paths]
            summary.update(script=str(paths[0]), scripts=[str(q) for q in paths],
                           script_bytes=sizes, oversize=[str(q) for q, z in zip(paths, sizes)
                                                         if z > limit],
                           args=str(wf / f"{a.cmd}.args.json"), entries=n,
                           effort=data.get("effort"))
            if a.cmd == "author":
                summary["author_agents"] = sum(len(g["segments"]) for g in data["groups"])
                summary["opus_agents"] = sum(1 for g in data["groups"] for s in g["segments"]
                                             if s.get("model") == "opus")
            if a.cmd == "gate":
                summary["gatekeepers"] = len(data["units"])
            summary.update(_excerpt_report(a.cmd, data, _families(work)))
            code = kblib.EXIT_OK if n else kblib.EXIT_VACUOUS
    except Missing as e:
        summary["error"], code = str(e), kblib.EXIT_STOP
    summary["exit"] = code
    kblib.emit_summary(summary)
    return code


if __name__ == "__main__":
    sys.exit(main())
