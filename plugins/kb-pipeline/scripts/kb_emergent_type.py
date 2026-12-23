#!/usr/bin/env python3
"""
kb_emergent_type.py — the end-of-library step of governed emergence (atlas v2): the edge
types the relation arbiter created while a library was ingested enter the contract, and
the edges tagged ``rule: provisional:<type>`` take the new type.

    kb_emergent_type.py --library <lib> [--contract-dir <dir>] [--profile <p>]
                        [--apply [--live]] [--no-retype] [--no-compile-check]
                        [--kbgraph-root <dir>] [--out <file>]
                        [--kb <kb>] [--ontology-dir <dir>] [--backend fake|kbgraph]

Dry run is the default: it writes the ruling report, then works out every contract edit
and the retype, compiles the edited contract in a temp copy (``kbgraph manifest compile``,
when the kb-graph CLI is there) and changes nothing else. ``--apply`` does it for real:

1. the ruling report (``kb_rulings.write_report``: ``<ontology>/reports/<lib>-<date>``);
2. for every type a ``create`` ruling made for the library that is not in its vocabulary:
   - ``origin/emergent-types.md``: one section ``## <type> (<library>)`` with the
     definition, readings, pairs, role, the nearest type and why it does not fit, the test
     and the evidence quotes (created with a header when missing);
   - ``sources/<lib>.yaml`` (and every library whose overrides inherit it): the file is
     appended to ``roots`` and ``files`` when it is not listed, so the compiler accepts
     quotes from it;
   - ``overrides/<lib>.yaml``: the type is added to the ``edge_types`` list in place (or, for
     a library that inherits the list, a new ``edge_types`` entry carries the whole list),
     with a ``more_evidence`` quote; a new entry ``edge_semantics.<type>`` sets its pairs; a
     symmetric type is added to ``edge_logic.symmetric``. Every new entry has a ``source``
     (``emergent-types.md#<heading>``) and a verbatim quote of at most 25 words;
   - ``edges/<lib>.yaml`` (and the edges file of every library that inherits the
     vocabulary): one entry, appended;
   - ``VERSION``: minor bump; ``CHANGES.md``: one row;
3. ``kbgraph manifest compile --library all`` against the edited contract
   (``KBGRAPH_CONTRACT_DIR``); a failed compile restores every file it touched (exit 1);
4. ``kbgraph contract reload --profile <p>`` and ``kbgraph schema apply --profile <p>``;
   a running MCP server still needs its ``reload_contract`` tool;
5. the retype: every edge of the library whose ``rule`` is ``provisional:<type>`` for a
   type now in the vocabulary becomes ``remove_edge`` + ``add_edge`` of that type (the
   ``rule`` dropped, other props kept) in one ops file
   ``<kb>/_state/work/emergent-<lib>-<date>/staging/retype.ops.json``, staged, validated and
   promoted through ``kb_batch.py`` (kind ``remediate``).

Guards: ``--apply`` needs ``--profile``; ``--profile main``, or a contract dir that is the
Knowledge Base's own ``<kb>/contract``, also needs ``--live``. No library name and no edge
type is written in this script: the libraries come from the contract dir, the types from
the rulings, the prefixes from the contract's ``edge_rules``.

Exit 0 done (or planned) · 1 a compile, CLI or batch failure (contract files restored) ·
2 stop (config, a guard) · 3 nothing to do (no created type pending and no provisional edge).
"""
import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import yaml  # noqa: E402

import kblib  # noqa: E402
import kbapi  # noqa: E402
import kb_rulings as R  # noqa: E402

EMERGENT_FILE = "emergent-types.md"
ORIGIN = "origin"
QUOTE_WORDS = 25
LIVE_PROFILES = ("main",)
# the write layer's generic edge props a retyped edge keeps (the rule goes); an emergent
# type has no contract edge_properties of its own
KEEP_PROPS = ("since", "evidence", "inferred")
EMERGENT_HEADER = (
    "# Emergent edge types\n\n"
    "Edge types the relation arbiter created during ingest (atlas v2, governed "
    "emergence). `kb_emergent_type.py` writes one section per library and type at the end "
    "of the library; the entries in `overrides/<library>.yaml` and `edges/<library>.yaml` "
    "cite these lines. A section is never edited by hand: a change is a new ruling and a "
    "new contract version.\n")


class Stop(Exception):
    """A guard or a missing input (exit 2)."""


class Failed(Exception):
    """A compile, CLI or batch failure (exit 1)."""


# ------------------------------------------------------------------ text helpers

def one_line(s):
    """One line, no leading heading or quote marks (the contract's own markdown)."""
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s.lstrip("#> ").strip()


def quote_of(line, words=QUOTE_WORDS):
    """The first ``words`` words of ``line``, after the compiler's normalisation (emphasis
    and code marks dropped, whitespace collapsed), so it occurs verbatim under its heading."""
    s = line.replace("**", "").replace("`", "").replace("*", "")
    return " ".join(s.split()[:words])


def heading_of(etype, library):
    return f"{etype} ({library})"


def reading(text, first, second):
    """``<from> … <to>`` form of a reading; a bare verb phrase gets the ends added."""
    t = one_line(text)
    if not t:
        return None
    if first in t or second in t:
        return t
    return f"{first} {t} {second}"


def pairs_line(pairs):
    out = []
    for p in pairs:
        to = p.get("to")
        out.append(f"{p.get('from')} → {', '.join(to) if isinstance(to, list) else to}")
    return "; ".join(out)


def merge_pairs(pairs, more):
    """Union of ``[{from, to: [..]}]`` lists, order kept."""
    out = [{"from": p["from"], "to": list(p["to"]) if isinstance(p.get("to"), list)
            else p.get("to")} for p in pairs or [] if isinstance(p, dict) and p.get("from")]
    for p in more or []:
        if not isinstance(p, dict) or not p.get("from"):
            continue
        tos = p["to"] if isinstance(p.get("to"), list) else [p.get("to")]
        cur = next((q for q in out if q["from"] == p["from"]), None)
        if cur is None:
            out.append({"from": p["from"], "to": [t for t in tos if t]})
            continue
        if not isinstance(cur["to"], list):
            continue                   # "any" already covers it
        for t in tos:
            if t and t not in cur["to"]:
                cur["to"].append(t)
    return out


def bump_minor(semver):
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)(.*)$", semver.strip())
    if not m:
        raise Stop(f"VERSION {semver!r} is not semver")
    return f"{m.group(1)}.{int(m.group(2)) + 1}.0"


# ------------------------------------------------------------------ what to create

def pending_types(rows, library):
    """``{type: spec}`` for every type the library's effective ``create`` rulings made.

    A spec carries the first create ruling's definition fields, the pairs of every create
    ruling for the type plus those of ``map`` rulings onto it (reversed when flipped), the
    evidence examples, the relations seen and the ruling ids."""
    eff = [r for r in R.effective(rows).values() if r.get("library") == library]
    out = {}
    for r in sorted(eff, key=lambda r: str(r.get("at") or "")):
        if r.get("ruling") != "create" or not r.get("type"):
            continue
        t = r["type"]
        spec = out.setdefault(t, {"type": t, "library": library, "ruling": r, "rulings": [],
                                  "pairs": [], "examples": [], "seen": 0})
        spec["rulings"].append(r["id"])
        spec["pairs"] = merge_pairs(spec["pairs"], r.get("pairs") or [
            {"from": r.get("from_category"), "to": [r.get("to_category")]}])
    for r in eff:
        t = r.get("type")
        if t not in out or r.get("ruling") not in ("map", "create"):
            continue
        a, b = r.get("from_category"), r.get("to_category")
        if r.get("flip"):
            a, b = b, a
        spec = out[t]
        if r["ruling"] == "map":
            spec["rulings"].append(r["id"])
            spec["pairs"] = merge_pairs(spec["pairs"], [{"from": a, "to": [b]}])
        for ex in r.get("examples") or []:
            if ex.get("quote") and len(spec["examples"]) < 3:
                spec["examples"].append({"quote": ex["quote"], "raw_path": ex.get("raw_path")})
        spec["seen"] += int((r.get("seen") or {}).get("relations") or 0)
    return out


# ------------------------------------------------------------------ the contract dir

class ContractDir:
    """Text-level edits of one contract directory, kept in memory until ``write``."""

    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        if not (self.root / "sources").is_dir() or not (self.root / "overrides").is_dir():
            raise Stop(f"{self.root} is not a contract directory (no sources/ or overrides/)")
        self.texts = {}               # rel -> new text
        self.orig = {}                # rel -> original text (None: new file)

    def read(self, rel):
        if rel in self.texts:
            return self.texts[rel]
        p = self.root / rel
        return p.read_text(encoding="utf-8") if p.is_file() else None

    def put(self, rel, text):
        if rel not in self.orig:
            p = self.root / rel
            self.orig[rel] = p.read_text(encoding="utf-8") if p.is_file() else None
        self.texts[rel] = text

    def changed(self):
        return sorted(r for r, t in self.texts.items() if t != self.orig.get(r))

    def write(self, root=None):
        root = Path(root) if root else self.root
        for rel in self.changed():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(self.texts[rel], encoding="utf-8")

    def restore(self):
        for rel, text in self.orig.items():
            p = self.root / rel
            if text is None:
                if p.exists():
                    p.unlink()
            else:
                p.write_text(text, encoding="utf-8")

    def libraries(self):
        return sorted(p.stem for p in (self.root / "overrides").glob("*.yaml"))

    def overrides(self, library):
        return yaml.safe_load(self.read(f"overrides/{library}.yaml") or "") or {}

    def children(self, library):
        """Libraries whose overrides inherit ``library`` (directly or further down)."""
        out = []
        for lib in self.libraries():
            seen, cur = set(), self.overrides(lib).get("inherits")
            while cur and cur not in seen:
                if cur == library:
                    out.append(lib)
                    break
                seen.add(cur)
                cur = self.overrides(cur).get("inherits") if cur in self.libraries() else None
        return out

    def manifest(self, library):
        p = self.root / "manifests" / f"{library}.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


def own_entry(overrides, key):
    return next((e for e in overrides.get("rules") or [] if e.get("key") == key), None)


def _entry_span(lines, key):
    """``(start, end)`` line indices of the override entry ``- key: <key>`` (end exclusive:
    the next entry, a top-level key, or EOF; trailing blank and comment lines excluded)."""
    pat = re.compile(r"^(\s*)- key:\s*['\"]?" + re.escape(key) + r"['\"]?\s*$")
    for i, line in enumerate(lines):
        m = pat.match(line)
        if not m:
            continue
        ind = len(m.group(1))
        j = i + 1
        while j < len(lines):
            s = lines[j]
            if s.strip() and not s.lstrip().startswith("#"):
                cur = len(s) - len(s.lstrip())
                if cur < ind or (cur == ind and s.lstrip().startswith("- ")):
                    break
            j += 1
        while j > i + 1 and (not lines[j - 1].strip() or lines[j - 1].lstrip().startswith("#")):
            j -= 1
        return i, j, ind
    return None


def _insert_in_list(lines, start, end, label, item):
    """Add ``item`` to the YAML list under ``label:`` inside ``lines[start:end]`` (block or
    flow form). Returns the new lines, or None when the label is not there."""
    pat = re.compile(r"^(\s*)" + re.escape(label) + r":\s*(.*)$")
    for i in range(start, end):
        m = pat.match(lines[i])
        if not m:
            continue
        ind, rest = m.group(1), m.group(2).strip()
        if rest.startswith("["):
            inner = rest[1:rest.rindex("]")].strip() if "]" in rest else ""
            new = f"[{inner}, {item}]" if inner else f"[{item}]"
            return lines[:i] + [f"{ind}{label}: {new}"] + lines[i + 1:]
        if rest:
            return None
        j, last, item_ind = i + 1, None, None
        while j < end:
            s = lines[j]
            st = s.lstrip()
            if st.startswith("- ") and (item_ind is None or len(s) - len(st) == item_ind):
                item_ind = len(s) - len(st)
                last = j
                j += 1
                continue
            if not s.strip() or st.startswith("#"):
                j += 1
                continue
            if item_ind is not None and len(s) - len(st) > item_ind:
                j += 1                 # a wrapped scalar of the last item
                last = j - 1
                continue
            break
        if last is None:
            return lines[:i + 1] + [f"{ind}- {item}"] + lines[i + 1:]
        return lines[:last + 1] + [f"{' ' * item_ind}- {item}"] + lines[last + 1:]
    return None


def _append_more_evidence(lines, start, end, ind, source, quote):
    """Add one ``more_evidence`` item to the entry ``lines[start:end]``."""
    body = " " * (ind + 2)
    item = [f"{body}- source: {_yq(source)}", f"{body}  quote: {_yq(quote)}"]
    for i in range(start, end):
        if re.match(r"^\s*more_evidence:\s*$", lines[i]):
            j = i + 1
            while j < end and (lines[j].startswith(body + "-") or lines[j].startswith(body + " ")
                               or not lines[j].strip()):
                j += 1
            item_ind = len(lines[i + 1]) - len(lines[i + 1].lstrip()) if i + 1 < end else len(body)
            pad = " " * item_ind
            return lines[:j] + [f"{pad}- source: {_yq(source)}",
                                f"{pad}  quote: {_yq(quote)}"] + lines[j:]
    return lines[:end] + [f"{body}more_evidence:"] + item + lines[end:]


def _yq(s):
    """A YAML scalar for ``s`` on one line."""
    return json.dumps(str(s), ensure_ascii=False)


def _insert_entries(text, entries):
    """Append override entries at the end of ``rules:`` (before a later top-level key)."""
    dumped = yaml.safe_dump(entries, sort_keys=False, allow_unicode=True, width=100)
    block = [("  " + ln) if ln else ln for ln in dumped.rstrip("\n").split("\n")]
    lines = text.rstrip("\n").split("\n")
    in_rules, at = False, len(lines)
    for i, line in enumerate(lines):
        if re.match(r"^rules:\s*$", line):
            in_rules = True
            continue
        if in_rules and re.match(r"^[A-Za-z_][\w-]*:", line):
            at = i
            while at > 0 and (not lines[at - 1].strip() or lines[at - 1].startswith("#")):
                at -= 1
            break
    if not in_rules:
        raise Stop("the overrides file has no `rules:` list")
    return "\n".join(lines[:at] + block + lines[at:]) + "\n"


# ------------------------------------------------------------------ planning

def emergent_section(spec, version, today):
    r = spec["ruling"]
    lib, t = spec["library"], spec["type"]
    inv = reading(r.get("inverse_reads_as"), "<to>", "<from>") \
        if r.get("direction") == "directed" else None
    lines = {
        "definition": f"Definition: {one_line(r.get('definition'))}",
        "direction": f"Direction: {r.get('direction')}. Reads as: "
                     f"{reading(r.get('reads_as'), '<from>', '<to>')}."
                     + (f" Inverse reading: {inv}." if inv else ""),
        "pairs": f"Allowed pairs: {pairs_line(spec['pairs'])}.",
        "role": f"Role: {r.get('role') or 'generic'}. Nearest existing type: "
                f"{one_line(r.get('nearest'))}. Why it does not fit: "
                f"{one_line(r.get('why_not_nearest'))}",
    }
    body = [f"## {heading_of(t, lib)}", "", lines["definition"], "", lines["direction"], "",
            lines["pairs"], "", lines["role"], ""]
    if r.get("test"):
        body += [f"Close-call test: {one_line(r.get('test'))}", ""]
    for ex in spec["examples"]:
        body += [f"Evidence: \"{one_line(ex['quote'])}\""
                 + (f" ({ex['raw_path']})" if ex.get("raw_path") else ""), ""]
    body += [f"Ruling: {', '.join(spec['rulings'])} ({r.get('source', 'arbiter')}, "
             f"{str(r.get('at') or '')[:10]}); entered the contract in {version} on {today}.",
             ""]
    return "\n".join(body), lines


def edges_entry(spec, source):
    r = spec["ruling"]
    directed = r.get("direction") == "directed"
    entry = {
        "definition": one_line(r.get("definition")),
        "source": source,
        "direction": r.get("direction"),
        "reads_as": reading(r.get("reads_as"), "<from>", "<to>"),
        "inverse_reads_as": reading(r.get("inverse_reads_as"), "<to>", "<from>")
        if directed else None,
        "transitive": False,
        "chain": False,
        "pairs": spec["pairs"],
        "role": r.get("role") or "generic",
        "test": one_line(r.get("test")) or None,
        "example": ({"reads": one_line(spec["examples"][0]["quote"]), "rid": None}
                    if spec["examples"] else None),
        "emergent": {"rulings": spec["rulings"], "nearest": r.get("nearest"),
                     "why_not_nearest": one_line(r.get("why_not_nearest"))},
        "seen": spec["seen"],
    }
    return {k: v for k, v in entry.items() if v is not None or k == "inverse_reads_as"}


def plan_contract(cd, library, specs, today):
    """Edit ``cd`` in memory for every spec; returns ``(version, notes)``."""
    semver = (cd.read("VERSION") or "").strip()
    version = bump_minor(semver) if semver else None
    notes = []
    fam = [library] + cd.children(library)

    # emergent-types.md
    rel_md = f"{ORIGIN}/{EMERGENT_FILE}"
    md = cd.read(rel_md) or EMERGENT_HEADER
    quotes = {}
    for t, spec in specs.items():
        sec, lines = emergent_section(spec, version or "the next version", today)
        quotes[t] = lines
        if re.search(r"(?m)^## " + re.escape(heading_of(t, library)) + r"\s*$", md):
            notes.append(f"{rel_md}: section {heading_of(t, library)!r} already there; kept")
            continue
        md = md.rstrip("\n") + "\n\n" + sec
    cd.put(rel_md, md)

    # sources/<lib>.yaml of the library and its children: register the file
    for lib in fam:
        rel = f"sources/{lib}.yaml"
        text = cd.read(rel)
        if text is None:
            raise Stop(f"{rel} is missing")
        data = yaml.safe_load(text) or {}
        if data.get("base", "kb") != ORIGIN:
            raise Stop(f"{rel}: base {data.get('base')!r}; {EMERGENT_FILE} lives in {ORIGIN}/, "
                       "which only a base of origin resolves")
        if EMERGENT_FILE in (data.get("files") or []):
            continue
        lines = text.rstrip("\n").split("\n")
        for label in ("roots", "files"):
            got = _insert_in_list(lines, 0, len(lines), label, EMERGENT_FILE)
            if got is None:
                raise Stop(f"{rel}: no `{label}:` list to register {EMERGENT_FILE} in")
            lines = got
        new = "\n".join(lines) + "\n"
        back = yaml.safe_load(new)
        if EMERGENT_FILE not in back.get("roots", []) or EMERGENT_FILE not in back.get("files", []):
            raise Failed(f"{rel}: registering {EMERGENT_FILE} did not parse back")
        cd.put(rel, new)
        notes.append(f"{rel}: {EMERGENT_FILE} added to roots and files")

    # overrides/<lib>.yaml
    rel = f"overrides/{library}.yaml"
    text = cd.read(rel)
    ov = yaml.safe_load(text) or {}
    current = list(cd.manifest(library).get("edge_types") or [])
    new_entries = []
    for t, spec in specs.items():
        src = f"{EMERGENT_FILE}#{heading_of(t, library)}"
        q = quotes[t]
        lines = text.rstrip("\n").split("\n")
        span = _entry_span(lines, "edge_types")
        if span:
            start, end, ind = span
            got = _insert_in_list(lines, start, end, "value", t)
            if got is None:
                raise Failed(f"{rel}: cannot add {t!r} to the edge_types value in place")
            lines = got
            start, end, ind = _entry_span(lines, "edge_types")
            lines = _append_more_evidence(lines, start, end, ind, src, quote_of(q["definition"]))
            text = "\n".join(lines) + "\n"
        elif not any(e.get("key") == "edge_types" for e in new_entries):
            new_entries.append({"key": "edge_types", "value": current + [t],
                                "applies_to": "write", "source": src,
                                "quote": quote_of(q["definition"]),
                                "note": "emergent types; the inherited list plus the "
                                        "types created for this library"})
        else:
            next(e for e in new_entries if e["key"] == "edge_types")["value"].append(t)
        key = f"edge_semantics.{t}"
        if own_entry(ov, key):
            notes.append(f"{rel}: {key} already set; kept")
        else:
            new_entries.append({"key": key, "value": spec["pairs"], "applies_to": "write",
                                "source": src, "quote": quote_of(q["pairs"]),
                                "note": f"emergent type (rulings {', '.join(spec['rulings'])})"})
        if spec["ruling"].get("direction") == "symmetric":
            lines = text.rstrip("\n").split("\n")
            span = _entry_span(lines, "edge_logic")
            got = None
            if span:
                start, end, _ = span
                got = _insert_in_list(lines, start, end, "symmetric", t)
            if got is not None:
                text = "\n".join(got) + "\n"
            else:
                sym = list((cd.manifest(library).get("edge_logic") or {}).get("symmetric") or [])
                new_entries.append({"key": "edge_logic.symmetric", "value": sym + [t],
                                    "applies_to": "write", "source": src,
                                    "quote": quote_of(q["direction"])})
    if new_entries:
        text = _insert_entries(text, new_entries)
    back = yaml.safe_load(text) or {}
    keys = [e.get("key") for e in back.get("rules") or []]
    if len(keys) != len(set(keys)):
        raise Failed(f"{rel}: an override key would be set twice")
    et = own_entry(back, "edge_types")
    for t in specs:
        if et is None or t not in (et.get("value") or []):
            if not any(e.get("key") == "edge_types" and t in e["value"] for e in new_entries):
                raise Failed(f"{rel}: {t!r} did not land in edge_types")
    cd.put(rel, text)

    # edges/<lib>.yaml of the library and of children that inherit the vocabulary
    for lib in fam:
        if lib != library and own_entry(cd.overrides(lib), "edge_types"):
            continue                   # the child has its own vocabulary
        erel = f"edges/{lib}.yaml"
        etext = cd.read(erel)
        if etext is None:
            notes.append(f"{erel}: no edges file; nothing appended")
            continue
        have = yaml.safe_load(etext) or {}
        add = {}
        for t, spec in specs.items():
            if t in have:
                notes.append(f"{erel}: {t!r} already there; kept")
                continue
            add[t] = edges_entry(spec, f"origin/{EMERGENT_FILE}#{heading_of(t, library)}")
        if add:
            dumped = yaml.safe_dump(add, sort_keys=False, allow_unicode=True, width=100)
            etext = etext.rstrip("\n") + "\n# emergent types (kb_emergent_type.py)\n" + dumped
            if set(add) - set(yaml.safe_load(etext) or {}):
                raise Failed(f"{erel}: the appended entries did not parse back")
            cd.put(erel, etext)

    # VERSION and CHANGES.md
    if version:
        cd.put("VERSION", version + "\n")
        ch = cd.read("CHANGES.md")
        if ch is not None:
            cd.put("CHANGES.md", changes_row(ch, version, library, specs, today))
    return version, notes


def changes_row(text, version, library, specs, today):
    names = ", ".join(f"`{t}`" for t in specs)
    rids = ", ".join(r for s in specs.values() for r in s["rulings"])
    lines = text.rstrip("\n").split("\n")
    nums = [(i, int(m.group(1))) for i, ln in enumerate(lines)
            for m in [re.match(r"^\|\s*(\d+)\s*\|", ln)] if m]
    row_text = (f"Edges | — | new | Contract **{version}** ({today}): emergent edge types "
                f"{names} for {library}, created by the relation arbiter during ingest "
                f"(rulings {rids}); `origin/{EMERGENT_FILE}`, `edge_types`, "
                f"`edge_semantics`, `edges/{library}.yaml`; provisional edges retyped by "
                f"`kb_emergent_type.py`. | Governed emergence: a stated relation no type "
                f"covered recurred across sources and the arbiter ruled create. |")
    if nums:
        i, n = max(nums, key=lambda x: (x[1], x[0]))
        lines.insert(i + 1, f"| {n + 1} | {row_text}")
        return "\n".join(lines) + "\n"
    return "\n".join(lines) + f"\n\n## {version} ({today})\n\n| {row_text}\n"


# ------------------------------------------------------------------ kb-graph CLI

def run_cli(cmd, env):
    """Run one kb-graph CLI command; ``(returncode, stdout, stderr)``. Tests patch it."""
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=900, env=env)
    return proc.returncode, proc.stdout, proc.stderr


def cli_env(contract_dir):
    env = dict(os.environ)
    env["KBGRAPH_CONTRACT_DIR"] = str(contract_dir)
    return env


def compile_contract(exe, contract_dir):
    rc, so, se = run_cli([str(exe), "manifest", "compile", "--library", "all",
                          "--kb-root", str(contract_dir)], cli_env(contract_dir))
    return {"exit": rc, "out": (so or "").strip()[-2000:], "err": (se or "").strip()[-2000:]}


def kbgraph_exe(root):
    if root is None:
        return None
    exe = Path(root).expanduser() / ".venv" / "bin" / "kbgraph"
    return exe if exe.is_file() else None


# ------------------------------------------------------------------ retype

def retype_ops(client, library, types, prefix):
    """``(ops, edges)``: remove + add for every provisional edge of ``types``."""
    ops, seen = [], []
    for t in types:
        try:
            rows = client.edges_by_rule(prefix + t, libraries=[library])
        except kbapi.Unsupported as e:
            raise Failed(f"the backend cannot list edges by rule: {e}")
        for e in rows:
            props = {k: v for k, v in (e.get("props") or {}).items()
                     if k in KEEP_PROPS and v is not None}
            reason = f"emergent type {t}: retype provisional edge"
            ops.append({"op": "remove_edge", "id": e["id"], "reason": reason})
            ops.append({"op": "add_edge", "from": e["from"], "type": t, "to": e["to"],
                        "props": props, "reason": reason})
            seen.append({"id": e["id"], "type": t, "from": e["from"], "to": e["to"]})
    return ops, seen


def run_batch(work, client):
    import kb_batch
    steps = []
    for argv in (["assemble"], ["stage", "--kind", "remediate", "--reason",
                                f"emergent types: retype provisional edges ({work.name})"],
                 ["validate", "--out", str(work / "gate-report.json")], ["promote"]):
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = kb_batch.main(argv[:1] + ["--work", str(work)] + argv[1:], client=client)
        steps.append({"step": argv[0], "exit": rc, "out": buf.getvalue().strip()[-600:]})
        if rc != 0:
            raise Failed(f"kb_batch {argv[0]} exited {rc}: {buf.getvalue().strip()[-400:]}")
    return steps


def work_dir_for(kb, library, today):
    base = Path(kb) / kblib.STATE_DIRNAME / "work"
    n = 1
    while True:
        w = base / (f"emergent-{library}-{today}" + (f"-{n}" if n > 1 else ""))
        if not w.exists():
            return w
        n += 1


# ------------------------------------------------------------------ main

def _parser():
    ap = argparse.ArgumentParser(description="End-of-library step of governed emergence.")
    ap.add_argument("--library", required=True)
    ap.add_argument("--contract-dir", help="contract directory (default env "
                                           "KBGRAPH_CONTRACT_DIR, else <kb>/contract)")
    ap.add_argument("--profile", help="kb-graph profile for reload, schema and the retype")
    ap.add_argument("--apply", action="store_true", help="write (default: dry run)")
    ap.add_argument("--live", action="store_true",
                    help="allow --apply on profile main or on the Knowledge Base's contract")
    ap.add_argument("--no-retype", action="store_true")
    ap.add_argument("--no-compile-check", action="store_true",
                    help="dry run: do not compile the edited contract in a temp copy")
    ap.add_argument("--kbgraph-root", help="kb-graph checkout (default kblib.kbgraph_root())")
    ap.add_argument("--out", help="write the full summary (with the diffs) here")
    ap.add_argument("--today", help="date for the report, the section and CHANGES (tests)")
    ap.add_argument("--kb")
    ap.add_argument("--ontology-dir")
    ap.add_argument("--backend", choices=kbapi.BACKENDS)
    return ap


def _diffs(cd):
    import difflib
    out = {}
    for rel in cd.changed():
        old = (cd.orig.get(rel) or "").splitlines(keepends=True)
        new = cd.texts[rel].splitlines(keepends=True)
        out[rel] = "".join(difflib.unified_diff(old, new, f"a/{rel}", f"b/{rel}"))
    return out


def _emit(summary, code, out=None):
    summary["exit"] = code
    full = dict(summary)
    if out:
        kblib.write_json(Path(out), full)
    summary.pop("diffs", None)
    print(json.dumps(summary, ensure_ascii=False, default=str))
    return code


@kblib.stops_on_config_error
def main(argv=None, client=None):
    args = _parser().parse_args(argv)
    if argv is None and client is None and not args.no_retype:
        # the live backend may need the config's interpreter: hop BEFORE any work, or the
        # re-executed process would find the contract already edited
        try:
            kbapi.reexec_if_needed(args.backend)
        except (kbapi.KbapiError, kblib.KblibError) as e:
            sys.stderr.write(f"kb_emergent_type: no live backend here ({e}); the retype "
                             "will fail and say so\n")
    summary = {"cmd": "emergent-type", "library": args.library,
               "mode": "apply" if args.apply else "dry-run"}
    try:
        return _main(args, client, summary, argv)
    except Stop as e:
        summary["error"] = str(e)
        return _emit(summary, kblib.EXIT_STOP, args.out)
    except Failed as e:
        summary["error"] = str(e)
        return _emit(summary, kblib.EXIT_FAIL, args.out)


def _main(args, client, summary, argv):
    today = args.today or kblib.today()
    kb = Path(args.kb).expanduser() if args.kb else kblib.kb_dir()
    contract_dir = Path(args.contract_dir or os.environ.get("KBGRAPH_CONTRACT_DIR")
                        or (kb / "contract")).expanduser().resolve()
    live_contract = contract_dir == (kb / "contract").expanduser().resolve()
    if args.apply:
        if not args.profile:
            raise Stop("--apply needs --profile (the instance to reload and retype on)")
        if (args.profile in LIVE_PROFILES or live_contract) and not args.live:
            raise Stop("--apply on profile main or on the Knowledge Base's own contract needs "
                       "--live")
    paths = R.Paths(kb, args.ontology_dir)
    # 1. the ruling report, first
    rep, md, js = R.write_report(paths, args.library)
    summary["report"] = {"md": str(md), "json": str(js), "counts": rep["counts"]}

    cd = ContractDir(contract_dir)
    if args.library not in cd.libraries():
        raise Stop(f"{args.library!r} is not a library of {contract_dir}")
    manifest = cd.manifest(args.library)
    vocab = list(manifest.get("edge_types") or [])
    rules = manifest.get("edge_rules") or {}
    prov = rules.get("provisional_rule_prefix") or R.DEFAULT_PROVISIONAL_PREFIX
    rows = R.load_rulings(paths)
    specs = pending_types(rows, args.library)
    entered = [t for t in specs if t in vocab]
    todo = {t: s for t, s in specs.items() if t not in vocab}
    summary.update(contract_dir=str(contract_dir), created=sorted(specs),
                   already_in_contract=entered, to_enter=sorted(todo))
    root = Path(args.kbgraph_root).expanduser() if args.kbgraph_root else _soft_root()
    exe = kbgraph_exe(root)

    version, notes = (None, [])
    if todo:
        version, notes = plan_contract(cd, args.library, todo, today)
    summary.update(version=version, notes=notes, files=cd.changed())
    summary["diffs"] = _diffs(cd)

    if not args.apply:
        if todo and not args.no_compile_check:
            if exe is None:
                summary["compile_check"] = "skipped: no kb-graph CLI (--kbgraph-root)"
            else:
                with tempfile.TemporaryDirectory() as tmp:
                    copy = Path(tmp) / "contract"
                    shutil.copytree(contract_dir, copy,
                                    ignore=shutil.ignore_patterns(".*", "__pycache__"))
                    cd.write(copy)
                    res = compile_contract(exe, copy)
                summary["compile_check"] = res
                if res["exit"] != 0:
                    summary["error"] = "the edited contract does not compile (temp copy)"
                    return _emit(summary, kblib.EXIT_FAIL, args.out)
        summary["retype"] = _retype_plan(args, client, specs, prov, vocab, todo)
        if not todo and not summary["retype"].get("edges"):
            return _emit(summary, kblib.EXIT_VACUOUS, args.out)
        return _emit(summary, kblib.EXIT_OK, args.out)

    # --apply
    if todo:
        if exe is None:
            raise Stop("no kb-graph CLI: pass --kbgraph-root (or set kbgraph_root)")
        mans = {p.name: p.read_text(encoding="utf-8")
                for p in (contract_dir / "manifests").glob("*.json")}
        cd.write()
        res = compile_contract(exe, contract_dir)
        summary["compile"] = res
        if res["exit"] != 0:
            cd.restore()
            for name, text in mans.items():
                (contract_dir / "manifests" / name).write_text(text, encoding="utf-8")
            summary["restored"] = True
            raise Failed("kbgraph manifest compile failed; contract files restored")
        for step in (["contract", "reload"], ["schema", "apply"]):
            rc, so, se = run_cli([str(exe), *step, "--profile", args.profile],
                                 cli_env(contract_dir))
            summary.setdefault("cli", []).append({"cmd": " ".join(step), "exit": rc,
                                                  "out": (so or se or "").strip()[-600:]})
            if rc != 0:
                raise Failed(f"kbgraph {' '.join(step)} --profile {args.profile} exited {rc} "
                             "(the contract is edited and compiled; re-run it by hand)")
        vocab = list(cd.manifest(args.library).get("edge_types") or [])
    if args.no_retype:
        summary["retype"] = "skipped (--no-retype)"
        return _emit(summary, kblib.EXIT_OK, args.out)
    os.environ["KBGRAPH_CONTRACT_DIR"] = str(contract_dir)
    types = [t for t in specs if t in vocab]
    try:
        if client is None:
            kw = {"profile": args.profile} \
                if kbapi.resolve_backend(args.backend) == "kbgraph" else {}
            client = kbapi.connect(backend=args.backend, **kw)
        ops, edges = retype_ops(client, args.library, types, prov)
    except (kbapi.KbapiError, kblib.KblibError, NotImplementedError) as e:
        raise Failed(f"retype not done ({type(e).__name__}: {e}); the contract is updated: "
                     f"re-run with the same arguments to retype")
    summary["retype"] = {"types": types, "edges": len(edges)}
    if not ops:
        return _emit(summary, kblib.EXIT_OK if todo else kblib.EXIT_VACUOUS, args.out)
    work = work_dir_for(kb, args.library, today)
    (work / "staging").mkdir(parents=True)
    ops_file = {"raw_path": None, "doc_id": None, "library": args.library,
                "reason": f"emergent types {', '.join(types)}: retype provisional edges",
                "status": "edited", "ops": ops, "drops": [], "unbanked": [],
                "injection_reports": [], "open_questions_logged": False}
    kblib.write_json(work / "staging" / "retype.ops.json", ops_file)
    summary["retype"]["work"] = str(work)
    summary["retype"]["batch"] = run_batch(work, client)
    return _emit(summary, kblib.EXIT_OK, args.out)


def _retype_plan(args, client, specs, prov, vocab, todo):
    """Dry run: the provisional edges that would be retyped (read-only)."""
    if args.no_retype:
        return {"skipped": "--no-retype"}
    try:
        if client is None:
            kw = {"profile": args.profile} if args.profile and \
                kbapi.resolve_backend(args.backend) == "kbgraph" else {}
            client = kbapi.connect(backend=args.backend, **kw)
        _, edges = retype_ops(client, args.library, list(specs), prov)
    except (kbapi.KbapiError, kblib.KblibError, NotImplementedError, Failed) as e:
        return {"error": f"{type(e).__name__}: {e}"}
    return {"types": sorted(specs), "edges": len(edges), "sample": edges[:10]}


def _soft_root():
    try:
        return kblib.kbgraph_root()
    except kblib.KblibError:
        return None


if __name__ == "__main__":
    sys.exit(main())
