#!/usr/bin/env python3
"""
kb_triage_pack.py — pack the notes of one triage workflow into Haiku agents by size
(kb-pipeline 2.2.0, proposal A1). ``kb_wf_script.py triage`` calls ``pack()``; the
CLI prints the packing for a triage args file, for a look before the run.

    kb_triage_pack.py --args <work>/wf/triage.args.json [--config <kb-pipeline.json>]

Rules (tunables in ``kb-pipeline.json`` ``triage``; defaults in ``kb_tuning.py``):

1. **Long-form notes are alone**: a note whose raw file extension is in
   ``long_form_exts`` (decks, media), whose source family ends in one of
   ``long_form_families`` (meeting transcripts, board edits, ledgers), or whose file
   name names a ``long_form_kinds`` word (transcript, proposal, SOW, deck, …) gets
   one agent. A ``by_family`` entry ``{"<family>": {"long_form": true}}`` forces it.
2. **Everything else is packed by size, within one container** (the thread / space
   id from the frontmatter, else the leaf folder with media and archive subfolders
   folded in: ``kb_author_groups.container_key``): ``pack`` is a list of
   ``[below_chars, per_agent]`` rows, smallest first (default ``<4k 8, <12k 4, <30k 2``,
   above the last row 1). A ``by_family`` entry ``{"pack": [...]}`` replaces the rows
   for that family. Notes of one container and one size tier fill agents in path
   order; tiers and containers never mix.
3. A changed note (``changeKind: changed``) is never packed: its revision analyst
   follows its own triage, so it stays one per agent.

``pack(items)`` returns ``[[item ids]]`` (every id exactly once, deterministic). An
agent holding several notes classifies each on its own (the batch prompt in
workflow-templates.md, Workflow #1a); ids it leaves out are re-run one per agent in
the same workflow.

Summary: ``{items, agents, by_size: {per_agent: agents}, long_form, projected_usd}``.
Exit: 0 printed · 2 the args file is missing or unreadable · 3 no items.
"""
import argparse
import json
import re
import sys
from pathlib import Path, PurePosixPath

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402
import kb_tuning  # noqa: E402
import kb_author_groups as AG  # noqa: E402


def _ext(raw_path):
    name = PurePosixPath(str(raw_path or "")).name.lower()
    if name.endswith(".md"):
        name = name[:-3]
    return name.rsplit(".", 1)[-1] if "." in name else ""


def _family_tail(family):
    f = str(family or "").replace("\\", "/").rstrip("/")
    return f.rsplit("/", 1)[-1].casefold()


def _family_cfg(tcfg, family):
    by = tcfg.get("by_family") or {}
    if not family:
        return {}
    for k, v in by.items():
        if isinstance(v, dict) and (k == family or _family_tail(k) == _family_tail(family)):
            return v
    return {}


def item_size(item):
    """Characters of the raw note (``size`` when the file cannot be read)."""
    p = item.get("absPath")
    if isinstance(p, str) and p:
        try:
            return len(kblib.read_text(p))
        except OSError:
            pass
    z = item.get("size")
    return z if isinstance(z, int) and z >= 0 else 10 ** 9      # unknown: alone


def long_form(item, tcfg):
    fc = _family_cfg(tcfg, item.get("family"))
    if "long_form" in fc:
        return bool(fc["long_form"])
    raw = item.get("rawPath") or item.get("raw_path") or item.get("absPath") or ""
    if _ext(raw) in {str(e).lower() for e in tcfg.get("long_form_exts") or ()}:
        return True
    tail = _family_tail(item.get("family"))
    if tail and tail in {_family_tail(f) for f in tcfg.get("long_form_families") or ()}:
        return True
    stem = re.sub(r"[^a-z0-9]+", " ", PurePosixPath(str(raw)).name.lower())
    words = set(stem.split())
    for k in tcfg.get("long_form_kinds") or ():
        kw = re.sub(r"[^a-z0-9]+", " ", str(k).lower()).split()
        if kw and all(w in words for w in kw):
            return True
    return False


def per_agent(size, rows):
    for below, n in sorted(([int(b), int(n)] for b, n in rows), key=lambda r: r[0]):
        if size < below:
            return max(1, n)
    return 1


def pack(items, tuning=None):
    """``[[ids]]``: the agents of one triage workflow. Deterministic."""
    t = tuning if isinstance(tuning, dict) else kb_tuning.merged()
    tcfg, folds = t["triage"], t["grouping"].get("fold_folders") or ()
    buckets = {}
    singles = []
    for it in sorted((i for i in items if isinstance(i, dict) and i.get("id")),
                     key=lambda i: (str(i.get("rawPath") or ""), AG._id_key(i["id"]))):
        if it.get("changeKind") == "changed" or long_form(it, tcfg):
            singles.append([it["id"]])
            continue
        rows = _family_cfg(tcfg, it.get("family")).get("pack") or tcfg.get("pack") or []
        n = per_agent(item_size(it), rows)
        if n <= 1:
            singles.append([it["id"]])
            continue
        text = None
        try:
            text = kblib.read_text(it["absPath"]) if it.get("absPath") else None
        except OSError:
            pass
        cont = AG.container_key(dict(it, rawPath=it.get("rawPath")), text, folds) or ""
        buckets.setdefault((it.get("library") or "", cont, n), []).append(it["id"])
    packs = []
    for key in sorted(buckets, key=lambda k: (k[0], k[1], k[2])):
        ids, n = buckets[key], key[2]
        packs.extend(ids[j:j + n] for j in range(0, len(ids), n))
    return packs + singles


def stats(packs, tuning=None):
    t = tuning if isinstance(tuning, dict) else kb_tuning.merged()
    by = {}
    for p in packs:
        by[len(p)] = by.get(len(p), 0) + 1
    usd = float(((t.get("cost") or {}).get("usd_per_agent") or {}).get("triage", 0))
    return {"items": sum(map(len, packs)), "agents": len(packs),
            "by_size": {str(k): by[k] for k in sorted(by)},
            "projected_usd": round(len(packs) * usd, 2)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--args", required=True, help="<work>/wf/triage.args.json")
    ap.add_argument("--config", help="a kb-pipeline.json (default: the plugin config)")
    a = ap.parse_args(argv)
    try:
        data = json.loads(Path(a.args).read_text(encoding="utf-8"))
        cfg = json.loads(Path(a.config).read_text(encoding="utf-8")) if a.config else None
    except (OSError, ValueError) as e:
        kblib.emit_summary({"error": str(e)})
        return kblib.EXIT_STOP
    items = data.get("items") if isinstance(data, dict) else data
    if not items:
        kblib.emit_summary({"items": 0, "agents": 0})
        return kblib.EXIT_VACUOUS
    t = kb_tuning.merged(cfg)
    packs = pack(items, t)
    kblib.emit_summary(dict(stats(packs, t),
                            long_form=sum(1 for p in packs if len(p) == 1
                                          and long_form(next(i for i in items if i["id"] == p[0]),
                                                        t["triage"]))))
    return kblib.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
