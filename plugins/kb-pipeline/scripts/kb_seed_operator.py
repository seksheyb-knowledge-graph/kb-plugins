#!/usr/bin/env python3
"""
kb_seed_operator.py: create the operator's person atom on a fresh install (learning #35a).

    kb_seed_operator.py [--kb <kb>] [--write] [--today YYYY-MM-DD] [--backend fake]

The library rules name "the operator" as the owner of most tasks, and the write layer
refuses an ``owner`` that matches no person atom. A graph without the operator's person
atom therefore fails every new operator-owned task. This script seeds that atom from the
``operator`` block of the kb-pipeline config:

    "operator": {"name": "Pat Lee", "aliases": ["Pat", "pat@example.com"], "library": "my"}

(``library`` may be left out only when the graph has one library.) The
seed is:

1. a raw note ``kb/_raw/<library>/Operator/<slug>.md`` that records the name and aliases
   (the atom's provenance), registered as a Document (``kb_register.py``);
2. one ``create_atom`` person op in ``<kb>/_state/work/edit-<date>-operator-person/
   staging/edit.ops.json``, run through ``kb_batch.py`` assemble, stage (kind ``edit``),
   validate and promote.

Without ``--write`` nothing is written: the summary shows the raw note and the op
(run it only after the operator approves). With ``--write`` an existing person atom whose
title or alias matches the name means there is nothing to do.

Exit 0 seeded (or the plan, without --write) · 1 a step failed (the summary names it;
a staged batch is discarded) · 2 no operator in the config, or no config · 3 the
operator's person atom already exists.
"""
import argparse
import contextlib
import datetime
import io
import json
import re
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402
import kbapi  # noqa: E402

RAW_FAMILY = "Operator"


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-") or "operator"


def operator_of(cfg, libraries):
    """The config's operator block, normalised, or None."""
    op = (cfg or {}).get("operator")
    if not isinstance(op, dict) or not str(op.get("name") or "").strip():
        return None
    name = op["name"].strip()
    aliases = [a.strip() for a in op.get("aliases") or [] if isinstance(a, str) and a.strip()]
    aliases = [a for i, a in enumerate(aliases) if a != name and a not in aliases[:i]]
    lib = op.get("library") or (libraries[0] if len(libraries) == 1 else None)
    return {"name": name, "aliases": aliases, "library": lib}


def existing(client, op):
    """Person atoms in the operator's library whose title or an alias matches."""
    hits = []
    for n in [op["name"]] + op["aliases"]:
        for r in client.resolve_alias(n, libraries=[op["library"]]):
            if r.get("category") in ("person", None) and r["uid"] not in [h["uid"] for h in hits]:
                hits.append(r)
    return [h for h in hits if h.get("category") == "person"] or \
        [h for h in hits if h.get("category") is None]


def raw_note(op, today):
    alias_lines = "\n".join(f"- {a}" for a in op["aliases"]) or "- (none given)"
    return (f"---\nsource_path: \"kb-pipeline-config://operator\"\n"
            f"capture_source: \"kb-pipeline-config\"\ncapture_mode: \"seed\"\n"
            f"extracted_at: \"{today}\"\n---\n"
            f"## Operator\n\n{op['name']} is the operator of this knowledge base: the person "
            f"the library rules mean by \"the operator\". Named in the kb-pipeline config at "
            f"install, {today}.\n\n## Also written as\n\n{alias_lines}\n")


def create_op(op, doc_id, source, today):
    ref = f"kb:person/{slug(op['name'])}"
    return {"op": "create_atom", "ref": ref, "library": op["library"], "category": "person",
            "fields": {"title": op["name"],
                       "summary": "The operator of this knowledge base: the person the "
                                  "library rules mean by \"the operator\", owner of most of "
                                  "its tasks.",
                       "aliases": op["aliases"], "subtype": "internal",
                       "tags": ["internal", "person", "operator"],
                       "sources": [source], "lifecycle": "draft", "updated": today},
            "sections": [["## Role and context",
                          "The operator whose work this knowledge base records: the person "
                          "the Open Items board, the task report and the library rules mean "
                          "by \"the operator\". Role beyond that is not stated in the raw "
                          "^[inferred]."]],
            "documents": [doc_id]}


def _run(main, argv, client):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = main(argv, client=client)
    lines = buf.getvalue().strip().splitlines()
    try:
        out = json.loads(lines[-1]) if lines else {}
    except ValueError:
        out = {"output": buf.getvalue()[-400:]}
    return code, out


def seed(kb, client, op, today, write):
    lib = op["library"]
    raw_rel = f"{RAW_FAMILY}/{slug(op['name'])}"
    raw_abs = kb / "_raw" / lib / f"{raw_rel}.md"
    batch = f"edit-{today}-operator-person"
    reason = (f"edit {batch}: seed the operator's person atom from the kb-pipeline config "
              f"(fresh install); operator-owned tasks need a person atom to pass the owner rule")
    text = raw_note(op, today)
    plan = {"library": lib, "raw_path": str(raw_abs), "batch": batch,
            "op": create_op(op, "<doc_id of the raw note>", raw_rel, today)}
    if not write:
        return kblib.EXIT_OK, dict(plan, written=False)

    if not raw_abs.is_file():
        raw_abs.parent.mkdir(parents=True, exist_ok=True)
        raw_abs.write_text(text, encoding="utf-8")
    doc_id = kblib.file_body_sha256(raw_abs)
    import kb_register
    work = kblib.work_dir(batch)
    man = work / "register.json"
    kblib.write_json(man, [str(raw_abs)])
    code, out = _run(kb_register.main, ["--kb", str(kb), "--manifest", str(man)], client)
    if code not in (kblib.EXIT_OK, kblib.EXIT_VACUOUS):
        return kblib.EXIT_FAIL, dict(plan, step="register", error=out)

    staging = work / "staging"
    staging.mkdir(parents=True, exist_ok=True)
    the_op = create_op(op, doc_id, raw_rel, today)
    kblib.write_json(staging / "edit.ops.json",
                     {"raw_path": None, "doc_id": doc_id, "library": lib, "reason": reason,
                      "status": "edited", "ops": [the_op], "drops": [], "unbanked": [],
                      "injection_reports": [], "open_questions_logged": False})
    import kb_batch
    w = ["--work", str(work)]
    for step, argv in (("assemble", ["assemble"] + w),
                       ("stage", ["stage"] + w + ["--kind", "edit", "--reason", reason]),
                       ("validate", ["validate"] + w + ["--out", str(work / "gate-report.json")]),
                       ("promote", ["promote"] + w)):
        code, out = _run(kb_batch.main, argv, client)
        if code != kblib.EXIT_OK:
            if step in ("validate", "promote"):
                _run(kb_batch.main, ["discard"] + w, client)
            return kblib.EXIT_FAIL, dict(plan, op=the_op, step=step, error=out)
    return kblib.EXIT_OK, dict(plan, op=the_op, written=True, doc_id=doc_id,
                               uid=the_op["ref"])


@kblib.stops_on_config_error
def main(argv=None, client=None):
    ap = argparse.ArgumentParser(description="Seed the operator's person atom (fresh install).")
    ap.add_argument("--kb")
    ap.add_argument("--write", action="store_true",
                    help="write it (only after the operator approves the plan)")
    ap.add_argument("--today", help="YYYY-MM-DD (tests)")
    ap.add_argument("--backend", choices=kbapi.BACKENDS)
    a = ap.parse_args(argv)
    kb = Path(a.kb).expanduser() if a.kb else kblib.kb_dir()
    cfg = kblib.load_config()
    if client is None:
        kbapi.reexec_if_needed(a.backend, config=cfg)
        client = kbapi.connect(a.backend)
    libs = list(client.libraries())
    op = operator_of(cfg, libs)
    if op is None or op["library"] not in libs:
        kblib.emit_summary({"error": "no operator, or no operator library of this graph, in "
                                     "the kb-pipeline config: add \"operator\": {\"name\", "
                                     "\"aliases\", \"library\"} (kb-doctor --propose-config "
                                     "--operator-name … --operator-library …)",
                            "libraries": libs})
        return kblib.EXIT_STOP
    found = existing(client, op)
    if found:
        kblib.emit_summary({"exists": [h["uid"] for h in found], "operator": op})
        return kblib.EXIT_VACUOUS
    today = a.today or datetime.date.today().isoformat()
    code, summary = seed(kb, client, op, today, a.write)
    kblib.emit_summary(dict(summary, operator=op))
    return code


if __name__ == "__main__":
    sys.exit(main())
