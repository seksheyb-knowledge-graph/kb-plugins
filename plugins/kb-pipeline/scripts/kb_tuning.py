#!/usr/bin/env python3
"""
kb_tuning.py — the ingest tunables (kb-pipeline 2.2.0): triage packing, author and
gatekeeper grouping, and concurrency. Every number has a default here; the
operator's ``kb-pipeline.json`` may override any of them in its ``triage``,
``grouping`` and ``concurrency`` blocks. Nothing is asked at Checkpoint 1: these
are silent defaults (proposal A1–A3, A7, G).

    kb_tuning.py show [--config <kb-pipeline.json>]     # the merged values, as JSON

Blocks and defaults::

    "triage": {
      "pack": [[4000, 8], [12000, 4], [30000, 2]],   # chars below -> notes per Haiku agent; above the last: 1
      "long_form_kinds": ["transcript", "board-edit", "ledger", "deck", "proposal", "sow"],
      "long_form_exts": ["pptx", "ppt", "key", "mp4", "mov", "m4a", "mp3", "wav"],
      "long_form_families": ["Fireflies Data", "Board Edits", "Work Inbox Ledger"],
      "by_family": {}                                # "<family>": {pack, long_form: bool} overrides
    },
    "grouping": {
      "container_max": 8,             # a container of at most this many items forms one family
      "chain_max_items": 6,           # a family segment: at most this many items ...
      "chain_max_chars": 120000,      # ... and this many characters of raw
      "opus_threshold_chars": 30000,  # a segment holding an item over this runs on Opus
      "dense_pair_max_chars": 12000,  # two Sonnet dense items under this, one container, may pair
      "simple_max_items": 6,          # leftover singletons packed by kind + container ...
      "simple_max_chars": 30000,      # ... up to these caps
      "hub_min_families": 3,          # a subject touched by this many families is a hub
      "family_split_over": 40,        # 3.3.0: a subject family over this many items splits
                                      # by engagement (sub-folder), then year; 0 = never
      "fold_folders": ["Demo", "Demos", "Video", "Videos", "Recording", "Recordings",
                       "Archive", "1_Archive", "Older Versions", "Backup slides"]
    },
    "gate": {
      "max_items": 6,                 # small author groups packed per gatekeeper up to ...
      "max_chars": 30000,             # ... this many characters of ops
      "max_atoms": 40                 # atoms per gatekeeper call (a bigger group is split)
    },
    "review": {
      "word_check": {"contract-term": {"clause_field": "rfp_clause", "section": "Term"}},
                                      # categories whose section restates a source clause
      "max_omissions": 12,            # rows per entry shown to the gatekeeper
      "approval_field": "approved_by_ref"    # frontmatter of a version note (kb_strategy_hold)
    },
    "split": {
      "libraries": [],                # where long document notes are cut without being named
      "over_chars": 150000,           # a document note above this is long; 0 = none is
      "part_chars": 25000,            # aimed size of a part
      "exts": ["pdf", "docx", ...]    # of the source file: never a transcript or a thread
    },
    "concurrency": {
      "agent_cap": 55,                # running agents across this session's workflows
      "hard_ceiling": 64,             # Claude Code's own per-session sub-agent ceiling
      "effort": "medium",             # every generated agent() call; never below medium
      "script_limit_bytes": 470000    # under the Workflow tool's 512 KB script cap
    },
    "cost": {"usd_per_agent": {...}}, # projection only (Checkpoint 1 shows it, asks nothing)
    "board": {
      "folder": "Board Edits",        # kb/_raw/<library>/<folder>/: the Open Items Board's notes
      "capture_source": "open-items-board"   # their frontmatter capture_source
    },
    "usage": {"tz": "+05:30", "tz_label": "IST"}   # reset times in the run's usage report

Exit: 0 printed · 2 the config file named does not parse.
"""
import argparse
import copy
import json
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402

DEFAULTS = {
    "triage": {
        "pack": [[4000, 8], [12000, 4], [30000, 2]],
        "long_form_kinds": ["transcript", "board-edit", "board edits", "ledger", "deck",
                            "proposal", "sow"],
        "long_form_exts": ["pptx", "ppt", "key", "mp4", "mov", "m4a", "mp3", "wav"],
        "long_form_families": ["Fireflies Data", "Board Edits", "Work Inbox Ledger"],
        "by_family": {},
    },
    "grouping": {
        "container_max": 8,
        "chain_max_items": 6,
        "chain_max_chars": 120000,
        "opus_threshold_chars": 30000,
        "dense_pair_max_chars": 12000,
        "simple_max_items": 6,
        "simple_max_chars": 30000,
        "hub_min_families": 3,
        "family_split_over": 40,
        "fold_folders": ["Demo", "Demos", "Video", "Videos", "Recording", "Recordings",
                         "Archive", "1_Archive", "Older Versions", "Backup slides"],
    },
    "gate": {
        "max_items": 6,
        "max_chars": 30000,
        "max_atoms": 40,
    },
    "review": {
        "word_check": {"contract-term": {"clause_field": "rfp_clause", "section": "Term"}},
        "max_omissions": 12,
        "approval_field": "approved_by_ref",
    },
    "split": {
        "libraries": [],
        "over_chars": 150000,
        "part_chars": 25000,
        "exts": ["pdf", "docx", "doc", "rtf", "odt"],
    },
    "concurrency": {
        "agent_cap": 55,
        "hard_ceiling": 64,
        "effort": "medium",
        "script_limit_bytes": 470000,
        "max_write_ops": 400,
    },
    "cost": {
        # measured USD per agent (wave 4.2, 1,243 agents); refresh from kb_ingest_cost.py.
        # Used only for the projected cost Checkpoint 1 shows; never a gate.
        "usd_per_agent": {"triage": 0.011, "identity": 0.036, "revision": 0.15,
                          "author_opus": 1.74, "author_sonnet": 0.30, "gate": 0.13},
    },
    # The Open Items Board's sync notes (kb-pipeline 2.3.0): an ingest author may set
    # operator-ignore only from an ignore=true line of such a note (kb_validate_ops.py).
    "board": {
        "folder": "Board Edits",
        "capture_source": "open-items-board",
    },
    # The run's usage report (kb_usage.py, kb-pipeline 2.3.0): the time zone reset times
    # are shown in.
    "usage": {
        "tz": "+05:30",
        "tz_label": "IST",
    },
}

EFFORTS = ("medium", "high", "xhigh", "max")   # never "low" (proposal A7)
BLOCKS = tuple(DEFAULTS)


def _config(config=None):
    """The config dict: the one given, else the plugin config when it loads, else {}.
    A missing or unreadable config never stops a tuning read (defaults apply)."""
    if isinstance(config, dict):
        return config
    try:
        return kblib.load_config(config) if config else kblib.load_config()
    except Exception:            # ConfigMissing / ConfigInvalid / no KB root: defaults
        return {}


def merged(config=None):
    """All blocks, the config's values over the defaults (one level deep per block)."""
    cfg = _config(config)
    out = copy.deepcopy(DEFAULTS)
    for block in BLOCKS:
        over = cfg.get(block)
        if isinstance(over, dict):
            for k, v in over.items():
                out[block][k] = copy.deepcopy(v)
    eff = str(out["concurrency"].get("effort") or "medium").lower()
    out["concurrency"]["effort"] = eff if eff in EFFORTS else "medium"
    cap = int(out["concurrency"]["agent_cap"])
    ceiling = int(out["concurrency"]["hard_ceiling"])
    out["concurrency"]["agent_cap"] = max(1, min(cap, ceiling))
    return out


def block(name, config=None):
    return merged(config)[name]


def triage(config=None):
    return block("triage", config)


def grouping(config=None):
    return block("grouping", config)


def gate(config=None):
    return block("gate", config)


def review(config=None):
    return block("review", config)


def split(config=None):
    return block("split", config)


def cost(config=None):
    return block("cost", config)


def concurrency(config=None):
    return block("concurrency", config)


def effort(value=None, config=None):
    """The effort every generated agent() call uses: ``value`` when it is a valid
    level, else the config's, else medium. ``low`` (and anything unknown) is raised
    to medium: sub-agents run at the session's selected level, never lower."""
    v = str(value or "").lower()
    if v in EFFORTS:
        return v
    return concurrency(config)["effort"]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("show")
    s.add_argument("--config", help="a kb-pipeline.json (default: the plugin config)")
    a = ap.parse_args(argv)
    cfg = None
    if a.config:
        try:
            cfg = json.loads(Path(a.config).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            kblib.emit_summary({"error": f"config: {e}"})
            return kblib.EXIT_STOP
    print(json.dumps(merged(cfg), indent=1))
    return kblib.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
