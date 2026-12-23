#!/usr/bin/env python3
"""
kb_slice_contract.py — slice a library's contract sections into one excerpt for
agent context.

Ported from wiki-pipeline's ``slice_contract.py`` (docs/cli.md, "Neighbourhoods,
identity, contract"; design §6).

    kb_slice_contract.py --library <lib> [--family <key>] [--sections 'a|b' ...]
                         --out <path> [--backend <name>]

Everything comes from kb-graph's ``get_contract``, never from files on disk: the
manifest (``get_contract(lib, "manifest")``) names what to slice, and the served
rules (``get_contract(lib, "rules")``, ``{file: markdown}``) are sliced.

- When the manifest carries R6's ``excerpt`` (``{default: [{file, heading?}],
  families: {key: [...]}}``), those entries are taken: ``heading`` a ``## ``
  heading of that rules file, absent = the whole file.
- Otherwise its ``excerpt_sections`` (plus the ``--family`` entry's
  ``excerpt_sections`` from ``source_families``) are matched against the served
  rules: a title matches the top-level ``## `` heading equal to it (case-insensitive,
  after ``## ``), failing that the first containing it (substring; the section runs
  to the next ``## ``), or a whole file whose H1 contains it.

``--sections`` replaces the manifest's list. It is repeatable (one title each);
within one value ``|`` separates titles; a single ``--sections`` with no ``|`` is
split on commas (the old form). A heading with a comma ("…: join, do not re-create")
is named with ``|`` or a repeated ``--sections``. With no titles at all, every rules
file is used whole. A title or entry the served rules lack is reported in
``missing``.

The manifest's drift is checked with ``manifest_drift(library)``; a drifted
manifest stops (exit 2). When the drift check cannot run, ``drift`` is null and
the reason is in ``drift_error`` (kb-doctor's preflight is the gate for that).

Ontology v2 (contract 2.0). When the library's contract is v2 (``kb_vocab``), the
excerpt ends with the generated vocabulary block: every edge type with its definition,
both readings (from-end and inverse), its allowed pairs (with subtypes), the close-call
test and counter-example, the edge rules (evidence, last-resort type with
``proposed:<verb>``, one edge per relation, down-only between libraries, aligned
categories, layers), subtypes, assertion and outcome records, the identity tests and
the report-only counts. It comes from the same client: the manifest and
``get_contract(lib, "edges")``. ``--contract-dir`` reads them from a contract dir instead
(a contract not yet served); ``--no-vocabulary`` leaves the block out. A 1.x contract
gets no block.

stdout: ``{out, chars, sections, sources, missing, drift, vocabulary}``; ``sources``
lists the rules files the excerpt came from; ``vocabulary`` is true when the v2 block
was added (``vocabulary_chars``), false otherwise (``vocabulary_error`` when the edges
could not be read).
Exit: 0 clean · 1 errors · 2 no config, no manifest, no served rules, or drift ·
3 nothing matched (empty excerpt).
"""
import argparse
import re
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import kblib  # noqa: E402
import kbapi  # noqa: E402
import kb_vocab  # noqa: E402


def extract_section(text, title):
    """A top-level ``## `` section whose heading is ``title`` (case-insensitive, after
    the ``## ``), else the first whose heading contains it (learning #55)."""
    lines = text.splitlines()
    want = title.strip().lower()
    heads = [(i, line[3:].strip().lower()) for i, line in enumerate(lines)
             if line.startswith("## ")]
    start = next((i for i, h in heads if h == want), None)
    if start is None:
        start = next((i for i, h in heads if want in h), None)
    if start is None:
        return None
    for j in range(start + 1, len(lines)):
        if lines[j].startswith("## "):
            return "\n".join(lines[start:j])
    return "\n".join(lines[start:])


def extract_section_or_file(text, title):
    """``extract_section``, or the WHOLE file when its H1 contains the title."""
    sec = extract_section(text, title)
    if sec is not None:
        return sec
    for line in text.splitlines():
        if line.startswith("# "):
            return text if title.lower() in line.lower() else None
    return None


def family_slug(key, library=None):
    """``_raw/Gmail Data`` -> ``gmail-data``: the excerpt file-name form of a family key.
    With ``library``, a kb-layout key's library segment is dropped too
    (``_raw/my/Gmail Data`` -> ``gmail-data``; learning #80)."""
    k = str(key or "")
    k = k[len("_raw/"):] if k.startswith("_raw/") else k
    if library and k.startswith(f"{library}/"):
        k = k[len(library) + 1:]
    return re.sub(r"[^a-z0-9]+", "-", k.lower()).strip("-")


def resolve_family(keys, family, library=None):
    """The manifest key ``family`` names: the key itself (a manifest item's
    ``family``, e.g. ``_raw/Gmail Data``), its slug (``gmail-data``) or, with
    ``library``, its kb-layout form (``_raw/my/Gmail Data``, learning #80). None when no
    key matches (learning #3)."""
    keys = list(keys or [])
    if family in keys:
        return family
    want = family_slug(family, library)
    hits = [k for k in keys if family_slug(k, library) == want]
    return hits[0] if len(hits) == 1 else None


def split_sections(values):
    """``--sections`` values -> titles (learning #55). The option is repeatable; one
    value splits on ``|`` when it has one; a single ``--sections`` without ``|`` splits
    on commas (the old form), so a heading with a comma is named with ``|`` or by
    giving ``--sections`` more than once."""
    if isinstance(values, str):
        values = [values]
    values = [v for v in values or [] if v is not None]
    out = []
    for v in values:
        if "|" in v:
            parts = v.split("|")
        elif len(values) == 1:
            parts = v.split(",")
        else:
            parts = [v]
        for t in parts:
            t = t.strip()
            if t and t not in out:
                out.append(t)
    return out


def titles_for(manifest, family, sections, library=None):
    if sections:
        return split_sections(sections), False
    titles = list(manifest.get("excerpt_sections") or [])
    unknown_family = False
    if family:
        fams = manifest.get("source_families") or {}
        family = resolve_family(fams, family, library) or family
        if family in fams:
            for t in (fams[family] or {}).get("excerpt_sections") or []:
                if t not in titles:
                    titles.append(t)
        else:
            unknown_family = True
    return titles, unknown_family


def excerpt_entries(manifest, family, library=None):
    """R6's ``excerpt`` entries (default, then the family's) as ``[(file, heading)]``,
    or None when the manifest has no ``excerpt``. Second value: unknown family."""
    ex = manifest.get("excerpt")
    if not isinstance(ex, dict):
        return None, False
    entries = list(ex.get("default") or [])
    unknown_family = False
    if family:
        fams = ex.get("families") or {}
        family = resolve_family(fams, family, library) or family
        if family in fams:
            entries += [e for e in fams[family] or [] if e not in entries]
        else:
            unknown_family = True
    return [(str(e.get("file")), e.get("heading")) for e in entries if isinstance(e, dict)], \
        unknown_family


def slice_entries(rules, entries):
    """``(parts, labels, missing)`` for R6 entries over the served rules."""
    parts, labels, missing = [], [], []
    for f, heading in entries:
        label = f"{f}{' ' + heading if heading else ''}"
        labels.append(label)
        text = rules.get(f)
        sec = text if text is not None and not heading else \
            extract_section(text, heading.lstrip("#").strip()) if text is not None else None
        if sec is None:
            missing.append(label)
        else:
            parts.append((f, sec))
    return parts, labels, missing


def slice_titles(rules, titles):
    """``(parts, missing)`` for titles matched across the served rules files."""
    parts, matched = [], set()
    for f in sorted(rules):
        text = rules[f] or ""
        if not titles:
            parts.append((f, text))
            continue
        for t in titles:
            sec = extract_section_or_file(text, t)
            if sec is not None:
                matched.add(t)
                if (f, sec) not in parts:
                    parts.append((f, sec))
    return parts, [t for t in titles if t not in matched]


def vocabulary_block(lib, manifest, client, contract_dir=None):
    """``(markdown | None, error | None)``: the v2 vocabulary block (module doc)."""
    try:
        if contract_dir:
            v = kb_vocab.load(lib, contract_dir=contract_dir)
        else:
            try:
                edges = client.get_contract(lib, "edges")
            except (kbapi.KbapiError, NotImplementedError, KeyError, ValueError):
                edges = None
            v = kb_vocab.Vocab(lib, manifest, edges, source="get_contract")
            v.kinds = kb_vocab.load_kinds()
    except (kb_vocab.VocabUnavailable, kblib.KblibError) as e:
        return None, f"{type(e).__name__}: {e}"
    if not v.v2:
        return None, None
    try:
        order = list(kblib.graph_settings().get("restrictiveness") or [])
    except kblib.KblibError:
        order = []
    return kb_vocab.render_markdown(v, restrictiveness=order or v.library_order), None


def check_drift(client, library):
    """(drifted: bool | None, error: str | None)."""
    try:
        row = (client.manifest_drift(library) or {}).get(library) or {}
        return bool(row.get("drifted")), None
    except (kbapi.KbapiError, NotImplementedError, kblib.KblibError) as e:
        return None, f"{type(e).__name__}: {e}"


def _connect(args, client):
    if client is not None:
        return client
    kbapi.reexec_if_needed(args.backend)
    return kbapi.connect(backend=args.backend)


def run(args, client):
    lib = args.library
    summary = {"out": args.out, "library": lib, "family": args.family}
    client = _connect(args, client)
    manifest = kblib.load_manifest(lib, client=client)   # ManifestMissing / Config* -> 2
    try:
        rules = client.get_contract(lib, "rules") or {}
    except kbapi.KbapiError as e:
        raise kblib.ManifestMissing(f"no rules contract for {lib!r}: {e}") from e
    if not isinstance(rules, dict) or not rules:
        summary["error"] = f"kb-graph serves no rules for {lib!r} (get_contract rules)"
        return summary, kblib.EXIT_STOP

    drifted, drift_error = check_drift(client, lib)
    summary["drift"] = drifted
    if drift_error:
        summary["drift_error"] = drift_error
    if drifted:
        summary["error"] = f"manifest for {lib!r} has drifted from its contract; recompile it"
        return summary, kblib.EXIT_STOP

    entries, unknown_family = (None, False) if args.sections else \
        excerpt_entries(manifest, args.family, lib)
    if entries is not None:
        parts, sections, missing = slice_entries(rules, entries)
    else:
        sections, unknown_family = titles_for(manifest, args.family, args.sections, lib)
        parts, missing = slice_titles(rules, sections)
    if unknown_family:
        # learning #80: a family key that matches nothing used to fall back to the
        # library excerpt silently, under the family's file name. Refuse instead: no
        # file is written, so kb_wf_script reports the item in familyExcerptFallback.
        summary["unknown_family"] = True
        fams = sorted(((manifest.get("excerpt") or {}).get("families") or {})
                      or (manifest.get("source_families") or {}))
        summary["error"] = (f"family {args.family!r} matches no source family of {lib!r} "
                            f"(known: {', '.join(fams) or 'none'}); nothing written. Pass the "
                            f"manifest key or its slug, or slice without --family")
        return summary, kblib.EXIT_FAIL
    # The served rules are organised under their own headings; until the manifest
    # names exact excerpt entries (kb-graph request R6), a section the manifest asks
    # for may have no matching heading. An author must never get fewer rules than
    # the contract holds, so the excerpt then carries the library's other served
    # rules files whole (larger, never thinner); with R6 entries the manifest is
    # trusted and a missing entry is only reported. Whole files, because a missing section may
    # sit under a different heading in any of them. `missing` still lists what did
    # not match; --no-fallback turns this off.
    if missing and entries is None and not args.sections and not args.no_fallback:
        # whole files: a missing section may sit under another heading of any file
        parts = [(f, str(rules[f])) for f in sorted(rules) if str(rules[f]).strip()]
        summary["fallback"] = "full_rules"
    body = "\n\n".join(f"<!-- rules/{lib}/{f} -->\n{sec}" for f, sec in parts)
    sources = list(dict.fromkeys(f for f, _ in parts))
    header = (f"<!-- contract excerpt for library {lib}"
              f"{' family ' + args.family if args.family else ''}, sliced from "
              f"get_contract({lib}, rules) at {kblib.now_iso()}; the served rules are "
              f"authoritative -->\n\n")
    rules_found = bool(body.strip())
    vocab_md, vocab_err = (None, None) if args.no_vocabulary else \
        vocabulary_block(lib, manifest, client, args.contract_dir)
    summary["vocabulary"] = bool(vocab_md)
    if vocab_md:
        body = (body + "\n\n" if body.strip() else "") + \
            f"<!-- vocabulary v2: generated from the {lib} contract -->\n" + vocab_md
        summary["vocabulary_chars"] = len(vocab_md)
    if vocab_err:
        summary["vocabulary_error"] = vocab_err
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(header + body, encoding="utf-8")
    summary.update(chars=len(body), sections=sections or ["<whole files>"], sources=sources,
                   missing=missing)
    return summary, (kblib.EXIT_OK if rules_found else kblib.EXIT_VACUOUS)


@kblib.stops_on_config_error
def main(argv=None, client=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--library", required=True, choices=kblib.library_choices())
    ap.add_argument("--family", help="a source family: the manifest item's `family` "
                                     "(e.g. '_raw/Gmail Data') or its slug ('gmail-data')")
    ap.add_argument("--sections", action="append",
                    help="section titles (replace excerpt_sections); repeatable, one title "
                         "per option, or several in one value separated by '|'; a single "
                         "--sections without '|' is split on commas (old form)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--no-fallback", action="store_true",
                    help="debugging only: do not add whole rules files when excerpt sections "
                         "are missing (production and the pilot run the default)")
    ap.add_argument("--no-vocabulary", action="store_true",
                    help="leave out the generated v2 vocabulary block")
    ap.add_argument("--contract-dir", help="read the v2 vocabulary (manifest and edges) "
                    "from this contract dir instead of get_contract")
    ap.add_argument("--kb", help="the kb dir; pins the Knowledge Base root, so no exported "
                                 "KBGRAPH_KB_ROOT is needed (always pass it)")
    ap.add_argument("--backend", choices=kbapi.BACKENDS)
    args = ap.parse_args(argv)
    try:
        summary, rc = run(args, client)
    except kblib.KblibError as e:
        kblib.emit_summary({"out": args.out, "library": args.library, "error": str(e)})
        return e.exit_code
    except (kbapi.KbapiError, NotImplementedError) as e:
        kblib.emit_summary({"out": args.out, "library": args.library,
                            "error": f"{type(e).__name__}: {e}"})
        return kblib.EXIT_STOP
    except OSError as e:
        kblib.emit_summary({"out": args.out, "library": args.library,
                            "error": f"{type(e).__name__}: {e}"})
        return kblib.EXIT_FAIL
    kblib.emit_summary(summary)
    return rc


if __name__ == "__main__":
    sys.exit(main())
