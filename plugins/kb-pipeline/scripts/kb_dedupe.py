#!/usr/bin/env python3
"""
kb_dedupe.py — mechanical twins among a kb_detect manifest's ``new`` items.

Ported from wiki-pipeline's ``mech_dedupe.py`` (docs/cli.md, "Detect and register").

    kb_dedupe.py --kb <kb> --manifest <work>/manifest.json
                 --ops-out <work>/staging/dedupe.ops.json [--out <path>]

Twins are new items in the SAME folder whose normalised stems are equal:

- docx/pdf twins: same stem, different source extension (``Proposal.docx.md`` /
  ``Proposal.pdf.md``); the longer body wins;
- copy suffixes: `` - Copy``, `` (1)``, macOS sync timestamps fold into the stem.

A basename alone is never an identity: GoogChat names every capture by date, so
two spaces captured the same day share a stem in different folders and are NOT
twins. Identical bodies are already one Document (same ``doc_id``), so they are
not twins either.

The manifest is rewritten in place: losers move from ``new`` to ``duplicates``
with ``duplicate_of`` (the winner's raw path), ``duplicate_of_doc_id`` and
``dedupe_axis``. One ops file holds a ``record_ledger {status: duplicate,
duplicate_of: <winner doc_id>}`` op per duplicate (top-level ``raw_path``,
``doc_id`` and ``library`` null; library per op). With no duplicates no ops file
is left behind. Losers must be registered (kb_register runs before this script)
so their Documents exist when the ops are staged.

Writes nothing to the graph and never connects to it.
Exit: 0 clean · 1 unreadable manifest · 2 no manifest · 3 no new items.
"""
import argparse
import json
import re
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402

SOURCE_EXT_RE = re.compile(
    r"\.(pdf|docx?|pptx?|xlsx?|txt|rtf|csv|odp|ods|odt|key|pages|eml|msg)$", re.I)
SUFFIX_RE = re.compile(
    r"(\s*-\s*copy(\s*\d*)?|\s*\(\d+\)|\s+\d{1,2}\.\d{2}\.\d{2}\s*(am|pm))+\s*$", re.I)
OPS_TOP = ("raw_path", "doc_id", "library", "reason", "status", "ops", "drops", "unbanked",
           "injection_reports", "open_questions_logged")


def _name(raw_path):
    return re.sub(r"\.md$", "", str(raw_path).replace("\\", "/").rsplit("/", 1)[-1], flags=re.I)


def norm_stem(raw_path):
    """Lower-cased stem without ``.md``, the source extension and copy suffixes."""
    stem = SOURCE_EXT_RE.sub("", _name(raw_path))
    stem = SUFFIX_RE.sub("", stem)
    return re.sub(r"\s+", " ", stem).strip().lower()


def twin_key(raw_path):
    """Parent folder + normalised stem. Different folders are never twins."""
    parent = str(raw_path).replace("\\", "/").rsplit("/", 1)[0] if "/" in str(raw_path) else ""
    return parent.lower(), norm_stem(raw_path)


def axis(winner, loser):
    """``stem-twin`` when only the source extension differs, else ``copy-suffix``."""
    def bare(rp):
        return re.sub(r"\s+", " ", SOURCE_EXT_RE.sub("", _name(rp))).strip().lower()
    return "stem-twin" if bare(winner) == bare(loser) else "copy-suffix"


def body_len(abs_path):
    try:
        _, body = kblib.split_frontmatter(kblib.read_text(abs_path))
        return len(body.strip())
    except (OSError, TypeError):
        return 0


def dedupe(manifest):
    """Return (kept_new, new_duplicates). Pure apart from reading note bodies."""
    groups = {}
    for item in manifest.get("new") or []:
        groups.setdefault(twin_key(item["raw_path"]), []).append(item)
    kept, losers = [], []
    for group in groups.values():
        if len(group) == 1:
            kept.extend(group)
            continue
        group.sort(key=lambda i: (-body_len(i.get("abs_path")), i["raw_path"]))
        winner = group[0]
        kept.append(winner)
        for other in group[1:]:
            if other.get("doc_id") and other.get("doc_id") == winner.get("doc_id"):
                kept.append(other)          # same body: one Document, not a twin
                continue
            other.update(duplicate_of=winner["raw_path"],
                         duplicate_of_doc_id=winner.get("doc_id"),
                         dedupe_axis=axis(winner["raw_path"], other["raw_path"]))
            losers.append(other)
    order = {i["raw_path"]: k for k, i in enumerate(manifest.get("new") or [])}
    kept.sort(key=lambda i: order[i["raw_path"]])
    return kept, losers


def ops_file(duplicates, reason):
    ops = []
    for d in duplicates:
        ops.append({"op": "record_ledger", "doc_id": d["doc_id"],
                    "library": d.get("library") or kblib.library_of(d["raw_path"]),
                    "status": "duplicate", "duplicate_of": d.get("duplicate_of_doc_id")
                    or d["duplicate_of"],
                    "reason": f"{d.get('dedupe_axis', 'twin')} of {d['duplicate_of']} "
                              f"(mechanical dedupe)"})
    out = dict.fromkeys(OPS_TOP)
    out.update(reason=reason, status="duplicate", ops=ops, drops=[], unbanked=[],
               injection_reports=[], open_questions_logged=False)
    return out


@kblib.stops_on_config_error
def main(argv=None, client=None):   # client unused: this script never reads or writes the graph
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--kb", help="the kb directory (default: kblib.kb_dir())")
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--ops-out", required=True)
    ap.add_argument("--backend", help="accepted for uniformity; unused")
    ap.add_argument("--out", help="full result JSON")
    args = ap.parse_args(argv)
    mpath = Path(args.manifest)
    summary = {"manifest": str(mpath)}
    if not mpath.is_file():
        summary["error"] = f"manifest not found: {mpath}"
        kblib.emit_summary(summary)
        return kblib.EXIT_STOP
    try:
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or not isinstance(manifest.get("new", []), list):
            raise ValueError("not a kb_detect manifest")
    except (OSError, ValueError) as e:
        summary["error"] = f"cannot read manifest: {e}"
        kblib.emit_summary(summary)
        return kblib.EXIT_FAIL

    checked = len(manifest.get("new") or [])
    kept, losers = dedupe(manifest)
    duplicates = list(manifest.get("duplicates") or []) + losers
    manifest["new"] = kept
    manifest["duplicates"] = duplicates
    counts = manifest.setdefault("counts", {})
    counts["new"] = len(kept)
    counts["duplicates"] = len(duplicates)
    kblib.write_json(mpath, manifest)

    ops_out = Path(args.ops_out)
    if duplicates:
        kblib.write_json(ops_out, ops_file(duplicates, f"dedupe {mpath.parent.name}"))
    elif ops_out.exists():
        ops_out.unlink()                    # a stale file from an earlier run
    summary.update(checked=checked, new=len(kept), duplicates=len(duplicates),
                   new_duplicates=len(losers),
                   ops_out=str(ops_out) if duplicates else None)
    if args.out:
        kblib.write_json(args.out, {"summary": summary, "duplicates": duplicates})
    kblib.emit_summary(summary)
    return kblib.EXIT_OK if checked else kblib.EXIT_VACUOUS


if __name__ == "__main__":
    sys.exit(main())
