#!/usr/bin/env python3
"""
kb_author_groups.py — put the approved author items of one sub-batch into author
groups, deterministically (no agent, no graph call). One author agent per group
writes one ops file per item (skills/kb-ingest/references/workflow-templates.md,
Workflow #2).

    kb_author_groups.py --items <work>/author-items.json --out <work>/groups.json
                        [--config <kb-pipeline.json>]
    kb_author_groups.py --legacy --items … --out … [--max-items 3] [--max-chars 25000]

**2.2.0 default: ``plan_groups``** (proposal A3–A5; tunables in ``kb-pipeline.json``
``grouping``, defaults in ``kb_tuning.py``): families by subject, container (≤
``container_max``), supersession target and document versions; a family of 2+ is one
chain group in source-date order, cut into segments (≤ ``chain_max_items`` items, ≤
``chain_max_chars`` characters), each segment's ``model`` Opus when an item is over
``opus_threshold_chars``; leftover singletons dense alone or paired, simple ones packed
by kind + container; hubs (an Entity named by ``hub_min_families``+ groups) ordered
first, with cite-only plan edits on every other item naming them. **3.3.0:** a subject
family over ``family_split_over`` (40) items splits into parallel sub-families by
engagement (sub-folder), then year, one pursuit or case study kept together. See
``plan_groups``'s docstring. Each group adds ``segments: [{items, model, chars}]``,
``model``, ``shape``, ``subject``, ``container``, ``kinds``, ``hub``; the output adds
``hubs`` and ``stats.by_model`` / ``author_agents`` / ``projected_usd``.

**``--legacy``: the 2.1 rules below** (kept for comparison and old work dirs).

``--items`` is the list of Workflow #2 item objects the orchestrator built after
Checkpoint 1 (a JSON list, or ``{"items": [...]}``). Fields read: ``id``,
``library``, ``complexity``, ``absPath`` (the raw note; its length in characters
is the item's size, ``size`` when the file cannot be read), ``entities`` (the
triage ``entities``, primary subject first), ``identities`` (IdentitySchema rows),
``revision.perAtom`` (``uid``, ``impact``), ``creates`` and ``pointsAt``.

Rules, applied to the items in id order:

1. **Keys.** An item's soft keys are its primary Entity (the first triage entity:
   its ``existing`` eid, its ``new`` proposed_uid, else its normalised name) and
   its thread or space (the raw note's frontmatter ``thread_id``, ``space``,
   ``space_id``, ``conversation_id`` or ``channel``) and its mail subject with
   ``Re:`` / ``Fwd:`` / ``(2)`` prefixes stripped (one family across Gmail thread
   ids, learning #18), and its document family (``doc_family_key``, learning #71:
   the raw file's stem without extensions, WIP / draft / final / copy, ``v<n>``,
   dates and ``(n)``; none under 8 characters), each scoped to the library.
   Its hard keys (supersession targets) are the uids its revision analysis marked
   ``supersede`` or ``extend``.
2. **Hard keys first.** An item whose targets are already held by ONE group joins
   it when the group accepts it; held by several groups, or by one that cannot
   accept it, the item is **deferred**: it is authored after this sub-batch
   promotes, against the promoted graph (the SKILL's deferral path). Two
   concurrent authors never plan writes to the same uid.
3. **Soft keys next.** Otherwise the item joins the first group (lowest gid) that
   shares a soft key and accepts it, else it opens a new group.
4. **Accepts**: same library; neither the group nor the item is ``dense``; fewer
   than ``--max-items`` members; total characters within ``--max-chars`` (an item
   over the cap on its own opens a group of one). Dense items are alone, except
   **versions of one document** (learning #71): an item whose every group member is
   kin (``family_related``: same folder, a version folder such as "… - WIP" counting
   as its parent, and equal family keys or one stem's words inside the other's;
   across folders equal keys of 3+ words) joins it, dense or not, up to
   ``FAMILY_MAX_ITEMS`` (3) members and ``FAMILY_CHARS_FACTOR`` (3) x
   ``--max-chars`` characters, so one author writes the WIP draft and the v2 and
   no rev chain splits them.
5. **Cascade**: an item that points at a new Entity a deferred item would create
   (``pointsAt`` ∩ the deferred item's ``creates``) is deferred too, and leaves
   its group.

Members of a group keep id order, except a family group (every member kin to every
other; ``family: true``), ordered by version label (draft / WIP < unlabelled < v1 <
v2 < final, from the file name and its version folder), then mtime (``mtime``, else
the file's), then id. The author writes their files in member order, and
``kb_batch.py assemble`` reads them in it, so a uid shared inside a group is a
planned rev chain (assemble accepts a chain inside one group of ``groups.json`` and
nowhere else).

Output ``groups.json``::

    {"groups": [{"gid": "g1", "library", "complexity": "simple"|"dense",
                 "chars", "items": ["i001", ...], "keys": [...], "targets": [...],
                 "members": [<the item objects, in order>], "family": true?}],
     "deferred": [{"id", "reason", "after": [gid or item id]}],
     "stats": {"items", "groups", "grouped_items", "deferred", "max_items",
               "max_chars", "family_groups"}}

``groups`` is Workflow #2's ``args.groups`` as is.

Exit: 0 grouped · 2 the items file is missing or unreadable · 3 no items.
"""
import argparse
import datetime
import json
import os
import re
import sys
import unicodedata
from pathlib import Path, PurePosixPath

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402

MAX_ITEMS = 3
MAX_CHARS = 25000
FAMILY_MAX_ITEMS = 3          # versions of one document share a group, dense or not
FAMILY_CHARS_FACTOR = 3       # ... within 3 x max_chars (75,000 by default)
FAMILY_MIN_LEN = 8
THREAD_KEYS = ("thread_id", "space", "space_id", "conversation_id", "channel")
WRITING_IMPACTS = ("supersede", "extend")
_FM_LINE = re.compile(r"^([A-Za-z0-9_-]+)[ \t]*:[ \t]*(.*?)[ \t]*$")
_ID_NUM = re.compile(r"(\d+)")


def _norm(s):
    s = unicodedata.normalize("NFKC", str(s)).casefold().replace("&", " and ")
    return " ".join(re.sub(r"[^\w\s]|_", " ", s).split())


def _id_key(item_id):
    """i2 < i10: numeric parts compare as numbers."""
    return [int(p) if p.isdigit() else p for p in _ID_NUM.split(str(item_id))]


def _fm_scalars(text):
    fm, _ = kblib.split_frontmatter(text)
    out = {}
    for line in (fm or "").splitlines():
        m = _FM_LINE.match(line)
        if not m or m.group(1) in out:
            continue
        v = m.group(2)
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        out[m.group(1)] = v
    return out


def _read(item):
    p = item.get("absPath")
    if isinstance(p, str) and p:
        try:
            return kblib.read_text(p)
        except OSError:
            return None
    return None


def item_chars(item, text, max_chars):
    if text is not None:
        return len(text)
    size = item.get("size")
    if isinstance(size, int) and size >= 0:
        return size
    return max_chars + 1          # unknown size: alone


def primary_key(item):
    lib = item.get("library")
    ents = [n for n in ((e.get("name") if isinstance(e, dict) else e)
                        for e in (item.get("entities") or []))
            if isinstance(n, str) and n.strip()]
    rows = [r for r in (item.get("identities") or []) if isinstance(r, dict)]
    if not ents and rows:
        ents = [r.get("name") for r in rows if isinstance(r.get("name"), str)]
    if not ents:
        return None
    name = ents[0]
    row = next((r for r in rows if r.get("name") == name), None) \
        or next((r for r in rows if _norm(r.get("name") or "") == _norm(name)), None)
    if row:
        if row.get("resolution") == "existing" and row.get("eid"):
            return f"entity:{lib}:{row['eid']}"
        prop = (row.get("new_proposal") or {}).get("proposed_uid")
        if row.get("resolution") == "new" and prop:
            return f"entity:{lib}:{prop}"
    n = _norm(name)
    return f"entity:{lib}:name:{n}" if n else None


def thread_key(item, text):
    if text is None:
        return None
    fm = _fm_scalars(text)
    for k in THREAD_KEYS:
        v = fm.get(k)
        if v:
            return f"thread:{item.get('library')}:{k}:{v}"
    return None


_SUBJ_PREFIX = re.compile(r"^\s*(?:(?:re|fw|fwd|aw|wg)\s*(?:\[\d+\]|\(\d+\))?\s*:|\(\d+\))\s*",
                          re.I)


def subject_key(item, text):
    """Learning #18: a mail family split across Gmail thread ids (a reply-all fork, a
    forward) shares its subject once Re:/Fwd:/(2) prefixes are stripped."""
    if text is None:
        return None
    s = _fm_scalars(text).get("subject")
    if not s:
        return None
    prev = None
    while prev != s:
        prev, s = s, _SUBJ_PREFIX.sub("", s)
    n = _norm(s)
    return f"subject:{item.get('library')}:{n}" if len(n) >= 12 else None


_DOC_EXT = re.compile(r"\.[A-Za-z][A-Za-z0-9]{0,4}$")
_NB = r"(?<![a-z0-9])"        # not inside a word or number
_NA = r"(?![a-z0-9])"
_FAM_PAREN = re.compile(r"\(\s*\d+\s*\)")
_FAM_DATES = re.compile(_NB + r"(?:\d{4}[-_. ]?\d{2}[-_. ]?\d{2}|\d{1,2}[-_. ]\d{1,2}[-_. ]\d{2,4}"
                        r"|(?:19|20)\d{2})" + _NA)
_FAM_VERSION = re.compile(_NB + r"(?:v|ver|version|rev)[ ._-]*(\d+(?:\.\d+)?)" + _NA)
_FAM_DRAFT = re.compile(_NB + r"(?:wip|draft|drafts|working)" + _NA)
_FAM_FINAL = re.compile(_NB + r"final" + _NA)
_FAM_COPY = re.compile(_NB + r"copy(?:[ ._-]+of)?" + _NA)
_FAM_CONTAINER = re.compile(_NB + r"(?:wip|draft|drafts|old|archive|archived|versions?|final"
                            r"|v\d+(?:\.\d+)?)" + _NA)


def _item_path(item):
    p = item.get("rawPath") or item.get("raw_path") or item.get("absPath")
    return PurePosixPath(str(p).replace("\\", "/")) if isinstance(p, str) and p else None


def _stem(path):
    name = path.name.lower()
    for _ in range(3):           # "deck.pptx.md" -> "deck"; "model-v2.1" keeps ".1"
        stripped = _DOC_EXT.sub("", name)
        if stripped == name or not stripped:
            break
        name = stripped
    return name


def _family_tokens(stem):
    s = _FAM_PAREN.sub(" ", stem)
    s = _FAM_DATES.sub(" ", s.replace("_", " "))
    for rx in (_FAM_VERSION, _FAM_DRAFT, _FAM_FINAL, _FAM_COPY):
        s = rx.sub(" ", s)
    return _norm(s).split()


def doc_family_key(item):
    """Learning #71: versions of one document (a WIP draft, v2, final, a copy) share a
    family key: the raw file's stem, lowercased, without extensions, WIP / draft /
    final / copy markers, ``v<n>`` labels, dates and ``(n)``, scoped by library.
    None when what is left is under ``FAMILY_MIN_LEN`` characters."""
    path = _item_path(item)
    if path is None:
        return None
    key = " ".join(_family_tokens(_stem(path)))
    return f"family:{item.get('library')}:{key}" if len(key) >= FAMILY_MIN_LEN else None


def _family_dir(path):
    """The folder a version sits in, a version folder ("Pod Model - WIP by X", "old",
    "v2") counting as its parent."""
    parent = path.parent
    if parent.name and _FAM_CONTAINER.search(parent.name.lower()):
        parent = parent.parent
    return str(parent)


def version_rank(item):
    """draft / WIP < unlabelled < v1 < v2 < final, read from the file name and a
    version folder it sits in."""
    path = _item_path(item)
    if path is None:
        return (0, 0.0, 1)
    label = _stem(path)
    if path.parent.name and _FAM_CONTAINER.search(path.parent.name.lower()):
        label = path.parent.name.lower() + " " + label
    label = _FAM_DATES.sub(" ", label.replace("_", " "))
    m = _FAM_VERSION.search(label)
    v = float(m.group(1)) if m else 0.0
    if _FAM_FINAL.search(label):
        return (2, v, 1)
    draft = bool(_FAM_DRAFT.search(label))
    if m:
        return (1, v, 0 if draft else 1)
    return (0, 0.0, 0 if draft else 1)


def _mtime(item):
    t = item.get("mtime")
    if isinstance(t, (int, float)):
        return float(t)
    if isinstance(t, str):
        try:
            d = datetime.datetime.fromisoformat(t.replace("Z", "+00:00"))
            if d.tzinfo is None:
                d = d.replace(tzinfo=datetime.timezone.utc)
            return d.timestamp()
        except ValueError:
            pass
    p = item.get("absPath")
    try:
        return os.path.getmtime(p) if isinstance(p, str) and p else 0.0
    except OSError:
        return 0.0


def _family(item):
    key = doc_family_key(item)
    if key is None:
        return None
    path = _item_path(item)
    toks = key.split(":", 2)[2].split()
    return {"key": key, "library": item.get("library"), "dir": _family_dir(path),
            "tokens": frozenset(toks), "rank": version_rank(item), "mtime": _mtime(item)}


def family_related(a, b):
    """Two family infos are one document's versions. In one folder (a version folder
    counting as its parent): equal keys, or one stem's words (2+) inside the other's
    ("Acme-Pod-Model-v2" and, under "Pod Model - WIP by …",
    "Acme_Digital_Pod_Model"). Across folders: equal keys of 3+ words."""
    if not a or not b or a["library"] != b["library"]:
        return False
    if a["dir"] != b["dir"]:     # across folders only a specific name (3+ words) is kin
        return a["key"] == b["key"] and len(a["tokens"]) >= 3
    if a["key"] == b["key"]:
        return True
    small, big = sorted((a["tokens"], b["tokens"]), key=len)
    return len(small) >= 2 and small <= big


def targets(item):
    rev = item.get("revision") or {}
    out = []
    for a in rev.get("perAtom") or rev.get("per_atom") or []:
        if isinstance(a, dict) and a.get("impact") in WRITING_IMPACTS \
                and isinstance(a.get("uid"), str) and a["uid"] not in out:
            out.append(a["uid"])
    return out


def group_items(items, max_items=MAX_ITEMS, max_chars=MAX_CHARS):
    """Pure function: items -> {groups, deferred, stats}. Deterministic."""
    items = sorted((it for it in items if isinstance(it, dict) and it.get("id")),
                   key=lambda it: _id_key(it["id"]))
    info = {}
    for it in items:
        text = _read(it)
        fam = _family(it)
        keys = [k for k in (primary_key(it), thread_key(it, text), subject_key(it, text),
                            fam and fam["key"]) if k]
        info[it["id"]] = {"chars": item_chars(it, text, max_chars), "keys": keys,
                          "targets": targets(it), "family": fam,
                          "dense": it.get("complexity") == "dense"}
    family_items = min(FAMILY_MAX_ITEMS, max_items)
    family_chars = FAMILY_CHARS_FACTOR * max_chars

    def kin(g, it):
        """Every member of g is a version of it's document."""
        f = info[it["id"]]["family"]
        return bool(f) and all(family_related(f, info[m["id"]]["family"])
                               for m in g["members"])

    groups = []          # [{gid, library, dense, chars, members, keys, targets}]
    target_gid = {}      # uid -> gid
    deferred = []

    def accepts(g, it):
        i = info[it["id"]]
        if g["library"] != it.get("library"):
            return False
        if kin(g, it) and len(g["members"]) < family_items \
                and g["chars"] + i["chars"] <= family_chars:
            return True          # versions of one document: one author, dense or not
        return (not g["dense"] and not i["dense"]
                and len(g["members"]) < max_items and g["chars"] + i["chars"] <= max_chars)

    def place(g, it):
        i = info[it["id"]]
        g["members"].append(it)
        g["dense"] = g["dense"] or i["dense"]
        g["chars"] += i["chars"]
        for k in i["keys"]:
            if k not in g["keys"]:
                g["keys"].append(k)
        for t in i["targets"]:
            if t not in g["targets"]:
                g["targets"].append(t)
            target_gid[t] = g["gid"]

    def new_group(it):
        g = {"gid": f"g{len(groups) + 1}", "library": it.get("library"),
             "dense": info[it["id"]]["dense"], "chars": 0, "members": [], "keys": [],
             "targets": []}
        groups.append(g)
        place(g, it)

    by_gid = lambda gid: next(g for g in groups if g["gid"] == gid)  # noqa: E731

    for it in items:
        i = info[it["id"]]
        held = []
        for t in i["targets"]:
            gid = target_gid.get(t)
            if gid and gid not in held:
                held.append(gid)
        if held:
            g = by_gid(held[0])
            if len(held) == 1 and accepts(g, it):
                place(g, it)
            else:
                shared = [t for t in i["targets"] if t in target_gid]
                why = ("shares supersession targets with several groups"
                       if len(held) > 1 else
                       "shares a supersession target with a group that cannot take it "
                       "(dense or at its cap)")
                deferred.append({"id": it["id"], "reason": f"{why}: {', '.join(shared)}",
                                 "after": held})
            continue
        soft = next((g for g in groups if accepts(g, it)
                     and (any(k in g["keys"] for k in i["keys"]) or kin(g, it))), None)
        if soft is not None:
            place(soft, it)
        else:
            new_group(it)

    # cascade: pointing at a new Entity a deferred item would create
    creates = {it["id"]: set(it.get("creates") or []) for it in items}
    changed = True
    while changed:
        changed = False
        gone = {d["id"] for d in deferred}
        lost_refs = set().union(*(creates[x] for x in gone)) if gone else set()
        for g in groups:
            for it in list(g["members"]):
                need = sorted(set(it.get("pointsAt") or []) & lost_refs)
                if need:
                    g["members"].remove(it)
                    owner = sorted(x for x in gone if creates[x] & set(need))
                    deferred.append({"id": it["id"],
                                     "reason": "points at a new Entity a deferred item creates: "
                                               + ", ".join(need),
                                     "after": owner})
                    changed = True
    groups = [g for g in groups if g["members"]]

    out_groups = []
    for n, g in enumerate(groups, 1):
        members = g["members"]
        fams = [info[m["id"]]["family"] for m in members]
        family = len(members) > 1 and all(family_related(a, b) for x, a in enumerate(fams)
                                          for b in fams[x + 1:])
        if family:   # versions in version order (draft < v1 < v2 < final), then mtime
            members = sorted(members, key=lambda m: (info[m["id"]]["family"]["rank"],
                                                     info[m["id"]]["family"]["mtime"],
                                                     _id_key(m["id"])))
        out_groups.append({
            "gid": f"g{n}", "library": g["library"],
            "complexity": "dense" if any(info[m["id"]]["dense"] for m in members)
            else "simple",
            "chars": sum(info[m["id"]]["chars"] for m in members),
            "items": [m["id"] for m in members],
            "keys": sorted({k for m in members for k in info[m["id"]]["keys"]}),
            "targets": sorted({t for m in members for t in info[m["id"]]["targets"]}),
            "members": members,
            **({"family": True} if family else {}),
        })
    # renumbering after the cascade: map old gids in "after"
    old_to_new = {g["gid"]: f"g{n}" for n, g in enumerate(groups, 1)}
    for d in deferred:
        d["after"] = [old_to_new.get(a, a) for a in d["after"]]
    deferred.sort(key=lambda d: _id_key(d["id"]))
    stats = {"items": len(items), "groups": len(out_groups),
             "grouped_items": sum(len(g["items"]) for g in out_groups if len(g["items"]) > 1),
             "deferred": len(deferred), "max_items": max_items, "max_chars": max_chars,
             "family_groups": sum(1 for g in out_groups if g.get("family"))}
    return {"groups": out_groups, "deferred": deferred, "stats": stats}


# ------------------------------------------------- 2.2.0: families (proposal A3, A4, A5)

_DATE = re.compile(r"((?:19|20)\d{2})-(\d{2})-(\d{2})")
DATE_KEYS = ("date", "meeting_date", "sent", "created", "date_range_covered", "date_range",
             "start", "started")


def source_date(item, text):
    """The note's source date (``YYYY-MM-DD``): the first frontmatter date key that holds
    a date (a range gives its start), else the item's ``date``, else the file's mtime."""
    if isinstance(item.get("date"), str) and _DATE.search(item["date"]):
        return _DATE.search(item["date"]).group(0)
    if text is not None:
        fm = _fm_scalars(text)
        for k in DATE_KEYS:
            m = _DATE.search(fm.get(k) or "")
            if m:
                return m.group(0)
    t = _mtime(item)
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%d") \
        if t else "9999-12-31"


def container_key(item, text, fold_folders=()):
    """The leaf container: the thread / space id for chat and mail (frontmatter
    ``thread_id``, ``space``, ``space_id``, ``conversation_id``, ``channel``), else the
    raw note's deepest folder, with media and archive subfolders (``fold_folders``,
    case-insensitive) folded into their parent."""
    tk = thread_key(item, text)
    if tk:
        return tk
    path = _item_path(item)
    if path is None:
        return None
    folds = {str(f).casefold() for f in fold_folders}
    d = path.parent
    while d.name and d.name.casefold() in folds:
        d = d.parent
    return f"folder:{item.get('library')}:{d}"


def subject_of(item):
    """The primary Entity key (``primary_key``) when it is a resolved Entity (existing
    eid or new proposed_uid); a bare name is no subject (too weak to join families)."""
    k = primary_key(item)
    return k if k and ":name:" not in k else None


def item_kind(item):
    k = item.get("docKind") or item.get("doc_kind") or item.get("kind")
    return _norm(k) if isinstance(k, str) and k.strip() else "unknown"


def _all_entity_keys(item):
    """Every resolved Entity an item names (existing eid / new proposed_uid), by key."""
    lib = item.get("library")
    out = []
    for r in item.get("identities") or []:
        if not isinstance(r, dict):
            continue
        if r.get("resolution") == "existing" and r.get("eid"):
            k = f"entity:{lib}:{r['eid']}"
        elif r.get("resolution") == "new" and (r.get("new_proposal") or {}).get("proposed_uid"):
            k = f"entity:{lib}:{r['new_proposal']['proposed_uid']}"
        else:
            continue
        if k not in out:
            out.append(k)
    return out


def _label(key, items):
    """A readable name for an entity key (the identity row's name)."""
    tail = key.split(":", 2)[2]
    for it in items:
        for r in it.get("identities") or []:
            if isinstance(r, dict) and tail in (r.get("eid"),
                                                (r.get("new_proposal") or {}).get("proposed_uid")):
                return r.get("name") or tail
    return tail


def _cost(tuning):
    return (tuning.get("cost") or {}).get("usd_per_agent") or {}


# ------------------------------------------------- 3.3.0: big-family split (client-wise runs)

_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "sept", "oct", "nov",
           "dec", "january", "february", "march", "april", "june", "july", "august",
           "september", "october", "november", "december")
_YEAR_TOK = re.compile(r"^(?:19|20)\d{2}$")
_FINE_DATE_TOK = re.compile(r"^(?:q[1-4]|h[12]|fy\d{2,4}|(?:19|20)\d{2}q[1-4]|q[1-4](?:19|20)\d{2})$")


def _date_tokens(seg):
    """The tokens of a folder name when it is a date folder (every token a year, a quarter,
    a half, ``FY<n>`` or a month: "2025", "Q1 2022", "2023-Q4", "FY24"), else None."""
    toks = [t for t in re.split(r"[\s_.\-]+", seg.casefold()) if t]
    if toks and all(_YEAR_TOK.match(t) or _FINE_DATE_TOK.match(t) or t in _MONTHS
                    for t in toks):
        return toks
    return None


def _rel_folders(item):
    """The raw note's folder names below ``_raw/<library>/`` (the whole folder path when
    the path has no ``_raw`` segment)."""
    path = _item_path(item)
    if path is None:
        return []
    parts = list(path.parent.parts)
    if "_raw" in parts:
        parts = parts[parts.index("_raw") + 2:]
    return [p for p in parts if p not in ("", "/", ".")]


def _subject_name(item):
    ents = [n for n in ((e.get("name") if isinstance(e, dict) else e)
                        for e in (item.get("entities") or []))
            if isinstance(n, str) and n.strip()]
    if not ents:
        ents = [r.get("name") for r in (item.get("identities") or [])
                if isinstance(r, dict) and isinstance(r.get("name"), str)]
    return ents[0] if ents else None


def _names_folder(seg, name):
    """A folder named for the subject: equal words ignoring spaces ("Think Shift" /
    "ExampleCo"), or one's words inside the other's ("Example" / "Example Inc.")."""
    a, b = _norm(seg).split(), _norm(name or "").split()
    ja, jb = "".join(a), "".join(b)
    if len(ja) < 3 or len(jb) < 3:
        return False
    return ja == jb or set(a) <= set(b) or set(b) <= set(a)


def engagement_of(item, date):
    """3.3.0. ``(engagement, year)`` of an item of a big subject family.

    The **client folder** is the shallowest folder named for the item's subject
    (``_names_folder``), else the folder right after the last date folder, else none.
    The engagement is the client folder plus its sub-folder (``""`` for a note directly
    in the client folder), prefixed by the folders above it; a client folder found by name
    counts as one folder whatever its spelling. Year folders are not part of
    it (one engagement spans years: ``delivered-projects/2024/Iris/SOW`` and
    ``…/2025/Iris/SOW`` are one); finer date folders (a quarter, a month) are, so a
    proposal filed under ``proposals/2022/Q1 2022/<client>/`` is its own pursuit. With no
    client folder the engagement is the note's own folder. The year is the first year
    folder on the path, else the source date's year."""
    folders = _rel_folders(item)
    year = next((t for f in folders for t in (_date_tokens(f) or []) if _YEAR_TOK.match(t)),
                None) or (date or "")[:4]
    name = _subject_name(item)
    ci = next((k for k, f in enumerate(folders)
               if not _date_tokens(f) and name and _names_folder(f, name)), None)
    named = ci is not None
    if ci is None:
        last_date = max((k for k, f in enumerate(folders) if _date_tokens(f)), default=None)
        if last_date is not None and last_date + 1 < len(folders):
            ci = last_date + 1
    if ci is None:
        return "folder:" + "/".join(_norm(f) for f in folders), year
    key = []
    for f in folders[:ci]:
        toks = _date_tokens(f)
        if toks is None:
            key.append(_norm(f))
        else:
            fine = [t for t in toks if not _YEAR_TOK.match(t)]
            if fine:                      # a quarter / month folder: part of the pursuit
                key.append(_norm(f))
    # a folder named for the subject is the client folder whatever its spelling ("Northwind",
    # "Northwind Learning Materials LLC"); one found after a date folder may name a pursuit
    key.append("@client" if named else _norm(folders[ci]))
    sub = next((f for f in folders[ci + 1:] if not _date_tokens(f)), "")
    key.append(_norm(sub))
    return "/".join(key), year


def split_family(members, info, over):
    """3.3.0. Split one subject family of more than ``over`` items into sub-families.

    Items are keyed by engagement (``engagement_of``); an engagement still over ``over``
    items is keyed by engagement and year. Items of one key join; items that touch the
    same pursuit or case study join across keys: a shared supersession target
    (``targets``), versions of one document (``family_related``), or a shared explicit ref
    the item carries (``creates``, ``updates``, ``chainRefs``; the subject itself never
    joins). Returns ``[(engagement label, [items])]`` in member order, or None when that
    leaves one sub-family."""
    eng = {m["id"]: info[m["id"]]["engagement"] for m in members}
    count = {}
    for e, _ in eng.values():
        count[e] = count.get(e, 0) + 1
    key = {i: (e if count[e] <= over else f"{e}|{y}") for i, (e, y) in eng.items()}
    parent = {m["id"]: m["id"] for m in members}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            lo, hi = sorted((ra, rb), key=_id_key)
            parent[hi] = lo

    subjects = {info[m["id"]]["subject"].split(":", 2)[2] for m in members
                if info[m["id"]]["subject"]}
    first = {}
    for m in members:
        i = m["id"]
        refs = [("k", key[i])] + [("t", t) for t in info[i]["targets"]]
        for fld in ("creates", "updates", "chainRefs"):
            for r in m.get(fld) or []:
                if isinstance(r, str) and r and r not in subjects:
                    refs.append(("r", r))
        for r in refs:
            if r in first:
                union(first[r], i)
            else:
                first[r] = i
    for x, a in enumerate(members):
        fa = info[a["id"]]["family"]
        if not fa:
            continue
        for b in members[x + 1:]:
            if family_related(fa, info[b["id"]]["family"]):
                union(a["id"], b["id"])
    subs = {}
    for m in members:
        subs.setdefault(find(m["id"]), []).append(m)
    if len(subs) < 2:
        return None
    out = []
    for root in sorted(subs, key=_id_key):
        ms = subs[root]
        labels = sorted({key[m["id"]] for m in ms})
        out.append((labels[0] + (f" (+{len(labels) - 1})" if len(labels) > 1 else ""), ms))
    return out


def plan_groups(items, tuning=None):
    """Proposal A4 (generic similar-items grouping), A3 (group shapes), A5 (hubs).

    1. Keys per item: ``subject`` (primary Entity), ``container`` (thread / space, else
       the leaf folder with media and archive subfolders folded in), ``kind`` (triage
       doc_kind), plus its document-version family and its supersession targets.
    2. Families: union-find over items of one library sharing a subject, a version
       family, a supersession target, or a container of at most ``container_max`` items.
    3. A family of 2+ items is one **chain group**: members by source date (versions of
       one document adjacent, in version order), cut into sequential **segments** of at
       most ``chain_max_items`` items and ``chain_max_chars`` characters. Each segment is
       one author agent; later segments read the earlier segments' ops files.
    4. Model per segment: Opus when any member is over ``opus_threshold_chars``, else
       Sonnet.
    5. Leftover singletons: dense ones alone (Opus over the threshold, else Sonnet; two
       Sonnet dense ones under ``dense_pair_max_chars`` of one container pair); simple
       ones packed by kind + container up to ``simple_max_items`` / ``simple_max_chars``.
    6. Hubs: an Entity named by items of ``hub_min_families`` or more groups. Its own
       chain (the group whose subject it is) is ordered first; every other item naming
       it gets a plan edit: cite it (link_document, append_lines), never rewrite it.

    3.3.0, big-family split: before step 3, a family of more than ``family_split_over``
    items (0: never) is split into sub-families (``split_family``: by engagement, an
    engagement still over the limit by year; one pursuit or case study kept together).
    Each sub-family of 2+ items is a chain group carrying ``split``; a one-item part joins
    the leftovers. A subject spread over 2+ sub-families is always a hub; its home is its
    largest sub-family, and its other items get the cite-only plan edit.
    ``stats.family_split``: ``over``, ``families_split``, ``sub_families``, ``subjects``,
    ``longest_chain_before``, ``longest_chain_after``.

    Returns ``{groups, deferred: [], hubs, stats}``. Deterministic."""
    import kb_tuning
    t = tuning if isinstance(tuning, dict) else kb_tuning.merged()
    gcfg = t["grouping"]
    items = sorted((it for it in items if isinstance(it, dict) and it.get("id")),
                   key=lambda it: _id_key(it["id"]))
    if not items:
        return {"groups": [], "deferred": [], "hubs": [], "stats": {"items": 0, "groups": 0}}
    opus_at = int(gcfg["opus_threshold_chars"])
    info = {}
    for it in items:
        text = _read(it)
        info[it["id"]] = {
            "chars": item_chars(it, text, opus_at),
            "subject": subject_of(it),
            "container": container_key(it, text, gcfg.get("fold_folders") or ()),
            "kind": item_kind(it),
            "family": _family(it),
            "targets": targets(it),
            "date": source_date(it, text),
            "dense": it.get("complexity") == "dense",
            "keys": [k for k in (primary_key(it), thread_key(it, text), subject_key(it, text))
                     if k],
            "entities": _all_entity_keys(it),
        }
        info[it["id"]]["engagement"] = engagement_of(it, info[it["id"]]["date"])
    # --- 2. families (union-find)
    parent = {it["id"]: it["id"] for it in items}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            lo, hi = sorted((ra, rb), key=_id_key)
            parent[hi] = lo

    lib = {it["id"]: it.get("library") for it in items}
    cont_size = {}
    for it in items:
        c = info[it["id"]]["container"]
        if c:
            cont_size[c] = cont_size.get(c, 0) + 1
    first = {}
    for it in items:
        i = info[it["id"]]
        keys = []
        if i["subject"]:
            keys.append(("s", i["subject"]))
        for tg in i["targets"]:
            keys.append(("t", tg))
        c = i["container"]
        if c and cont_size[c] <= int(gcfg["container_max"]):
            keys.append(("c", c))
        for k in keys:
            k = (lib[it["id"]],) + k
            if k in first:
                union(first[k], it["id"])
            else:
                first[k] = it["id"]
    # versions of one document (learning #71)
    for x, a in enumerate(items):
        fa = info[a["id"]]["family"]
        for b in items[x + 1:]:
            if fa and family_related(fa, info[b["id"]]["family"]):
                union(a["id"], b["id"])
    fams = {}
    for it in items:
        fams.setdefault(find(it["id"]), []).append(it)

    def order(members):
        """Source date order; versions of one document adjacent, in version order,
        placed at their earliest member's date."""
        runs = []
        for m in members:
            f = info[m["id"]]["family"]
            run = next((r for r in runs if f and all(family_related(f, info[o["id"]]["family"])
                                                     for o in r)), None)
            if run is None:
                runs.append([m])
            else:
                run.append(m)
        out = []
        for r in sorted(runs, key=lambda r: (min(info[m["id"]]["date"] for m in r),
                                             min(_id_key(m["id"]) for m in r))):
            if len(r) > 1:
                r = sorted(r, key=lambda m: (info[m["id"]]["family"]["rank"],
                                             info[m["id"]]["date"],
                                             info[m["id"]]["family"]["mtime"],
                                             _id_key(m["id"])))
            out.extend(r)
        return out

    def model_for(ms):
        return "opus" if any(info[m["id"]]["chars"] > opus_at for m in ms) else "sonnet"

    def segments(ms):
        segs, cur, cc = [], [], 0
        for m in ms:
            c = info[m["id"]]["chars"]
            if cur and (len(cur) >= int(gcfg["chain_max_items"])
                        or cc + c > int(gcfg["chain_max_chars"])):
                segs.append(cur)
                cur, cc = [], 0
            cur.append(m)
            cc += c
        if cur:
            segs.append(cur)
        return segs

    raw = []          # (kind, members, segments)
    singles = []
    split_over = int(gcfg.get("family_split_over") or 0)
    split_of = {}     # raw index -> {subject, part, parts, engagement}
    split_subjects = {}   # subject key -> {"items", "parts"}
    longest_before = 0
    split_families = 0
    sub_families = 0
    for root in sorted(fams, key=_id_key):
        ms = fams[root]
        if len(ms) > 1:
            ms = order(ms)
            whole = segments(ms)
            longest_before = max(longest_before, len(whole))
            subs = split_family(ms, info, split_over) \
                if split_over and len(ms) > split_over else None
            if not subs:
                raw.append(("chain", ms, whole))
                continue
            split_families += 1
            sub_families += len(subs)
            subj = next((info[m["id"]]["subject"] for m in ms if info[m["id"]]["subject"]),
                        None)
            spread = {}
            for part, (_, sm) in enumerate(subs):
                for m in sm:
                    if info[m["id"]]["subject"]:
                        spread.setdefault(info[m["id"]]["subject"], set()).add(part)
            for k, parts in spread.items():
                if len(parts) > 1:      # a subject in 2+ sub-families: a hub (below)
                    split_subjects[k] = {"items": len(ms), "parts": len(subs)}
            for part, (label, sm) in enumerate(subs, 1):
                if len(sm) == 1:
                    singles.append(sm[0])
                    continue
                sm = order(sm)
                split_of[len(raw)] = {"subject": subj, "part": part, "parts": len(subs),
                                      "engagement": label, "family_items": len(ms)}
                raw.append(("chain", sm, segments(sm)))
        else:
            singles.append(ms[0])
    # --- 5. leftovers
    dense = [m for m in singles if info[m["id"]]["dense"]]
    simple = [m for m in singles if not info[m["id"]]["dense"]]
    pair_max = int(gcfg["dense_pair_max_chars"])
    used = set()
    for m in dense:
        if m["id"] in used:
            continue
        used.add(m["id"])
        i = info[m["id"]]
        mate = None
        if i["chars"] < pair_max and i["container"]:
            mate = next((o for o in dense if o["id"] not in used
                         and info[o["id"]]["chars"] < pair_max
                         and info[o["id"]]["container"] == i["container"]
                         and o.get("library") == m.get("library")), None)
        if mate is not None:
            used.add(mate["id"])
            raw.append(("pair", [m, mate], [[m, mate]]))
        else:
            raw.append(("single", [m], [[m]]))
    buckets = {}
    for m in simple:
        i = info[m["id"]]
        buckets.setdefault((m.get("library"), i["kind"], i["container"] or ""), []).append(m)
    for key in sorted(buckets, key=lambda k: tuple(str(x) for x in k)):
        cur, cc = [], 0
        for m in sorted(buckets[key], key=lambda m: (info[m["id"]]["date"], _id_key(m["id"]))):
            c = info[m["id"]]["chars"]
            if cur and (len(cur) >= int(gcfg["simple_max_items"])
                        or cc + c > int(gcfg["simple_max_chars"])):
                raw.append(("pack" if len(cur) > 1 else "single", cur, [cur]))
                cur, cc = [], 0
            cur.append(m)
            cc += c
        if cur:
            raw.append(("pack" if len(cur) > 1 else "single", cur, [cur]))
    # --- 6. hubs
    ent_groups = {}
    for n, (_, ms, _) in enumerate(raw):
        for m in ms:
            for k in info[m["id"]]["entities"]:
                ent_groups.setdefault(k, set()).add(n)
    hub_min = int(gcfg["hub_min_families"])
    # 3.3.0: a split subject is always a hub (its sub-families run in parallel; one, the
    # largest, updates its atom and the others cite it)
    hub_keys = sorted(k for k, gs in ent_groups.items()
                      if len(gs) >= hub_min or (k in split_subjects and len(gs) > 1))
    home = {}
    for k in hub_keys:
        owners = [n for n, (_, ms, _) in enumerate(raw)
                  if any(info[m["id"]]["subject"] == k for m in ms)]
        if k in split_subjects and owners:
            owners = sorted(owners, key=lambda n: (-len(raw[n][1]), n))
        home[k] = owners[0] if owners else None
    hub_rank = {n: True for n in home.values() if n is not None}
    order_idx = sorted(range(len(raw)), key=lambda n: (0 if n in hub_rank else 1, n))
    # --- build groups
    groups = []
    gid_of = {}
    for pos, n in enumerate(order_idx, 1):
        kind, ms, segs = raw[n]
        gid = f"g{pos}"
        gid_of[n] = gid
        seg_rows = [{"items": [m["id"] for m in s], "model": model_for(s),
                     "chars": sum(info[m["id"]]["chars"] for m in s)} for s in segs]
        members = []
        for m in ms:
            edits = list(m.get("planEdits") or [])
            for k in hub_keys:
                h = home[k]
                if k in info[m["id"]]["entities"] and (info[m["id"]]["subject"] != k
                                                       or k in split_subjects):
                    why = (f"its family of {split_subjects[k]['items']} items is split into "
                           f"{split_subjects[k]['parts']} sub-families that run in parallel"
                           if k in split_subjects and info[m["id"]]["subject"] == k
                           else "many groups of this sub-batch name it")
                    note = (f"HUB {_label(k, items)} ({k.split(':', 2)[2]}): {why}. "
                            "Cite it only: link_document plus at most one "
                            "append_lines for what your note adds; never update_atom it"
                            + (f" (author group {gid_of.get(h) or 'g?'} owns its changes)"
                               if h is not None and h != n else "")
                            + ". Edges to it are fine, and creating it when you own it is fine.")
                    if note not in edits and h != n:
                        edits.append(note)
            members.append(dict(m, planEdits=edits) if edits != list(m.get("planEdits") or [])
                           else m)
        fams_ = [info[m["id"]]["family"] for m in ms]
        version_family = len(ms) > 1 and all(family_related(a, b) for x, a in enumerate(fams_)
                                              for b in fams_[x + 1:])
        g = {"gid": gid, "library": ms[0].get("library"), "shape": kind,
             "complexity": "dense" if any(info[m["id"]]["dense"] for m in ms) else "simple",
             "chars": sum(info[m["id"]]["chars"] for m in ms),
             "items": [m["id"] for m in ms],
             "keys": sorted({k for m in ms for k in info[m["id"]]["keys"]}),
             "targets": sorted({x for m in ms for x in info[m["id"]]["targets"]}),
             "subject": next((info[m["id"]]["subject"] for m in ms if info[m["id"]]["subject"]),
                             None),
             "container": info[ms[0]["id"]]["container"],
             "kinds": sorted({info[m["id"]]["kind"] for m in ms}),
             "model": "opus" if any(s["model"] == "opus" for s in seg_rows) else "sonnet",
             "segments": seg_rows, "members": members}
        if version_family:
            g["family"] = True
        if kind == "chain":
            g["client_chain"] = True       # 2.1.x readers: a planned chain
        if n in hub_rank:
            g["hub"] = True
        if n in split_of:
            g["split"] = dict(split_of[n])
        groups.append(g)
    hubs = []
    for k in hub_keys:
        hubs.append({"key": k, "name": _label(k, items),
                     "home": gid_of.get(home[k]) if home[k] is not None else None,
                     "groups": sorted((gid_of[n] for n in ent_groups[k]), key=_id_key)})
    # --- stats and projection (information for Checkpoint 1; nothing is asked)
    segs = [s for g in groups for s in g["segments"]]
    by_model = {}
    for s in segs:
        r = by_model.setdefault(s["model"], {"agents": 0, "items": 0, "chars": 0})
        r["agents"] += 1
        r["items"] += len(s["items"])
        r["chars"] += s["chars"]
    usd = _cost(t)
    proj = {f"author_{mdl}": round(r["agents"] * float(usd.get(f"author_{mdl}", 0)), 2)
            for mdl, r in by_model.items()}
    shapes = {}
    for g in groups:
        shapes[g["shape"]] = shapes.get(g["shape"], 0) + 1
    stats = {"items": len(items), "groups": len(groups), "author_agents": len(segs),
             "by_model": by_model, "shapes": shapes,
             "segmented_groups": sum(1 for g in groups if len(g["segments"]) > 1),
             "dense_items": sum(1 for i in info.values() if i["dense"]),
             "opus_candidates": sum(1 for i in info.values() if i["chars"] > opus_at),
             "hubs": len(hubs), "family_groups": sum(1 for g in groups if g.get("family")),
             "grouped_items": sum(len(g["items"]) for g in groups if len(g["items"]) > 1),
             "deferred": 0, "projected_usd": proj,
             "family_split": {"over": split_over, "families_split": split_families,
                              "sub_families": sub_families,
                              "subjects": len(split_subjects),
                              "longest_chain_before": longest_before,
                              "longest_chain_after": max((len(g["segments"]) for g in groups
                                                          if g["shape"] == "chain"),
                                                         default=0)},
             "projected_usd_total": round(sum(proj.values()), 2),
             "grouping": {k: gcfg[k] for k in gcfg if k != "fold_folders"}}
    return {"groups": groups, "deferred": [], "hubs": hubs, "stats": stats}


def _parser():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--items", required=True,
                    help="Workflow #2 item objects (JSON list or {items: [...]})")
    ap.add_argument("--out", required=True, help="<work>/groups.json")
    ap.add_argument("--legacy", action="store_true",
                    help="the 2.1 grouping (same Entity / thread, --max-items, --max-chars, "
                         "dense alone); default: families and segments (A4)")
    ap.add_argument("--max-items", type=int, default=MAX_ITEMS, help="--legacy only")
    ap.add_argument("--max-chars", type=int, default=MAX_CHARS, help="--legacy only")
    ap.add_argument("--config", help="a kb-pipeline.json whose grouping block to use "
                                     "(default: the plugin config, else the built-in defaults)")
    ap.add_argument("--kb", help="accepted for uniformity; unused")
    ap.add_argument("--backend", help="accepted for uniformity; unused (no graph calls)")
    return ap


def main(argv=None, client=None):   # client unused: no graph calls
    a = _parser().parse_args(argv)
    try:
        data = json.loads(Path(a.items).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        kblib.emit_summary({"error": f"items file: {e}"})
        return kblib.EXIT_STOP
    items = data.get("items") if isinstance(data, dict) else data
    if not isinstance(items, list) or not items:
        kblib.emit_summary({"items": 0, "groups": 0})
        return kblib.EXIT_VACUOUS
    if a.legacy:
        res = group_items(items, max(1, a.max_items), max(1, a.max_chars))
    else:
        import kb_tuning
        cfg = None
        if a.config:
            try:
                cfg = json.loads(Path(a.config).read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:
                kblib.emit_summary({"error": f"config: {e}"})
                return kblib.EXIT_STOP
        res = plan_groups(items, kb_tuning.merged(cfg))
    kblib.write_json(a.out, res)
    summary = dict(res["stats"], out=str(a.out),
                   sizes=[len(g["items"]) for g in res["groups"]],
                   deferred_ids=[d["id"] for d in res["deferred"]])
    if res.get("hubs"):
        summary["hub_names"] = [h["name"] for h in res["hubs"]]
    kblib.emit_summary(summary)
    return kblib.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
