#!/usr/bin/env python3
"""
kb_paths.py — where the raw tree and the plugin's state live on disk (stdlib only).

One resolver, used by every script and skill that builds a ``kb/_raw`` path
(kb-extract, kb-capture, kb_detect, kb_register, kb_doctor), and by other
plugins' skills that write raw notes for kb-ingest (daily-ops).

**Raw root**, first that is set (the same sources, in the same order, as daily-ops's
``scripts/kb_paths.py``):

1. env ``KB_RAW_ROOT``: an absolute path to the raw folder. The operator sets it
   in ``~/.claude/settings.json`` under ``"env"`` (README, "Raw root").
2. The Knowledge Base root's ``kb/_raw``: ``<kb>/_raw`` for the kb dir a script was
   given (``--kb``), else ``<KBGRAPH_KB_ROOT>/kb/_raw``. ``KBGRAPH_KB_ROOT`` names
   the "Knowledge Base" folder, so the raw tree is under its ``kb/`` folder. This
   is today's layout, so a setup that sets only ``KBGRAPH_KB_ROOT`` behaves as before.
3. ``raw_root`` in the config file ``KBPIPELINE_CONFIG`` names (the regular config,
   ``<kb>/_state/kb-pipeline.json``, can only be found once the KB root is known,
   i.e. at step 2). Absolute; ``~`` is expanded.
4. ``kb/_raw`` under ``kb_root`` in that same file (kb-pipeline only: how
   ``kblib.kb_root()`` has always read it, so behaviour is unchanged).
5. Otherwise :class:`RawRootMissing` (exit 2) with a message naming the settings.

A raw root inside a vault (a ``wiki-*`` folder, or below a folder holding
``.obsidian``) is refused (exit 2): there is never a fallback to a vault path.
When two set sources name different folders, the first wins and the difference is
reported (``notes``; kb-doctor's ``raw root`` row warns).

**Raw paths stay Knowledge-Base-relative.** A Document's raw path in the graph is
``kb/_raw/<library>/<rest>`` whatever the raw root is: :func:`raw_path_of` maps a
file under the raw root to that form, and :func:`disk_path` maps it back. A raw
path outside ``kb/_raw/`` (a vault note registered in place, ``wiki-org/_raw/…``)
resolves against the Knowledge Base root.

**State root**: ``<raw root>/../_state`` (as in daily-ops). With the default
layout that is ``<kb>/_state``, which is also where kb-pipeline keeps its own
config and work dirs (``kblib.state_dir()``, unchanged).

CLI (one JSON line on stdout; exit 2 with the message on stderr when unresolved)::

    python3 kb_paths.py roots [--kb <kb dir>]       # {raw_root, raw_source, state_root, state_source, notes}
    python3 kb_paths.py resolve <raw path> [--kb <kb dir>]   # {raw_path, disk_path}
    python3 kb_paths.py capture [--kb <kb dir>]     # kb-capture's target + raw_root, raw_rel, out_dir
    python3 kb_paths.py mcp-server [--kb <kb dir>]  # the configured MCP server names, one bare line each

``mcp-server`` is the first step of every skill that reads the graph
(``references/mcp-preflight.md``): the names come only from ``mcp_server`` in the
kb-pipeline config, a string or an ordered list of names (3.2.0); there is no default,
and exit 2 with the message on stderr when unset. The preflight probes the names in
order and the first that answers is the one name for the whole run.
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kblib  # noqa: E402

ENV_RAW_ROOT = "KB_RAW_ROOT"
CONFIG_RAW_ROOT = "raw_root"
RAW_DIRNAME = "_raw"
RAW_PREFIX = kblib.RAW_PREFIX          # "kb/_raw/"


class RawRootMissing(kblib.ConfigMissing):
    """No raw root can be resolved, or a configured one is unusable. Exit 2."""


def _missing(detail=""):
    return RawRootMissing(
        f"raw root not set{': ' + detail if detail else ''}. Set {ENV_RAW_ROOT} to the absolute "
        f"path of the raw folder (~/.claude/settings.json \"env\"), or `{CONFIG_RAW_ROOT}` in the "
        f"kb-pipeline config, or {kblib.ENV_KB_ROOT} (raw root = <root>/kb/_raw). "
        "Never a vault path: nothing is written until one is set")


def _absolute(value, source):
    if not isinstance(value, str) or not value.strip():
        raise _missing(f"{source} is empty")
    p = Path(value.strip()).expanduser()
    if not p.is_absolute():
        raise _missing(f"{source} is {value!r}, not an absolute path")
    return p


VAULT_DIR = re.compile(r"^wiki-[A-Za-z0-9_-]+$")


def _kb(kb=None):
    """The kb dir: the one given, else ``<KBGRAPH_KB_ROOT>/kb`` (env or a ``--kb``
    pin), else None. ``kb_root`` in ``KBPIPELINE_CONFIG`` is step 4, not this."""
    if kb is not None:
        return Path(kb).expanduser()
    if (kblib._KB_ROOT_PIN is not None or os.environ.get(kblib.ENV_KB_ROOT)
            or os.environ.get(kblib.ENV_PIPELINE_KB_ROOT)):
        return kblib.kb_dir()
    return None


def _read_json(p):
    try:
        data = json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None          # kblib.load_config reports an unreadable config
    return data if isinstance(data, dict) else None


def _config_key(path, key):
    """``(absolute path, file)`` for ``key`` in the JSON file ``path``; None if unset."""
    if path is None or not Path(path).is_file():
        return None
    data = _read_json(path)
    if not data or data.get(key) in (None, ""):
        return None
    return _absolute(str(data[key]), f"`{key}` in {path}"), str(path)


def _vault_guard(root):
    """Refuse a raw root inside an Obsidian vault (as daily-ops does)."""
    for part in Path(root).parts:
        if VAULT_DIR.match(part):
            raise _missing(f"raw root {root} is inside a vault folder ({part}); never a vault path")
    probe = Path(root)
    while probe != probe.parent:
        if (probe / ".obsidian").is_dir():
            raise _missing(f"raw root {root} is inside an Obsidian vault ({probe})")
        probe = probe.parent


def _same(a, b):
    return os.path.normpath(str(a)) == os.path.normpath(str(b))


def resolve(kb=None):
    """``{raw_root, source, notes}`` by the module's order; RawRootMissing when unset
    or refused. ``notes`` names every other set source that points elsewhere."""
    found = []                                   # (path, source), in order
    env = os.environ.get(ENV_RAW_ROOT)
    if env:
        found.append((_absolute(env, f"env {ENV_RAW_ROOT}"), f"env {ENV_RAW_ROOT}"))
    kbd = _kb(kb)
    if kbd is not None:
        found.append((kbd / RAW_DIRNAME, "kb dir (--kb)/_raw" if kb is not None
                      else f"env {kblib.ENV_KB_ROOT} (+ /kb/_raw)"))
    explicit = kblib._explicit_config_file()
    cfg = explicit if explicit is not None else (
        kbd / kblib.STATE_DIRNAME / kblib.CONFIG_NAME if kbd is not None else None)
    key = _config_key(cfg, CONFIG_RAW_ROOT)
    if key is not None:
        found.append((key[0], f"{CONFIG_RAW_ROOT} in {key[1]}"))
    if explicit is not None:
        kr = _config_key(explicit, "kb_root")
        if kr is not None:
            found.append((kr[0] / kblib.KB_DIRNAME / RAW_DIRNAME, f"kb_root in {kr[1]} (+ /kb/_raw)"))
    if not found:
        raise _missing()
    root, source = found[0]
    notes = [f"{s} gives {p}, which differs from {root}; {source} wins by the resolution "
             f"order (set {ENV_RAW_ROOT} to choose)"
             for p, s in found[1:] if not _same(p, root)]
    _vault_guard(root)
    return {"raw_root": root, "source": source, "notes": notes}


def resolve_raw_root(kb=None):
    """``(raw_root, source)``; :class:`RawRootMissing` when none is set (module doc)."""
    r = resolve(kb)
    return r["raw_root"], r["source"]


def raw_root(kb=None):
    """The raw folder on disk (module doc for the order)."""
    return resolve(kb)["raw_root"]


def resolve_state_root(kb=None):
    """``(state_root, source)``: ``<raw root>/../_state``."""
    r = resolve(kb)
    return Path(os.path.normpath(r["raw_root"] / ".." / kblib.STATE_DIRNAME)), \
        f"beside the raw root ({r['source']})"


def state_root(kb=None):
    return resolve_state_root(kb)[0]


def raw_path_of(path, kb=None):
    """A file under the raw root → its raw path ``kb/_raw/<rel>`` (POSIX); else None."""
    root = raw_root(kb)
    try:
        rel = Path(path).expanduser().resolve().relative_to(root.expanduser().resolve())
    except (ValueError, OSError):
        return None
    rel = rel.as_posix()
    return RAW_PREFIX + rel if rel not in ("", ".") else None


def disk_path(raw_path, kb=None):
    """A KB-relative raw path → the file on disk. ``kb/_raw/<rest>`` maps under the
    raw root; any other KB-relative path resolves against the Knowledge Base root."""
    rp = str(raw_path).replace("\\", "/")
    if rp.startswith(RAW_PREFIX):
        return raw_root(kb) / rp[len(RAW_PREFIX):]
    kbd = Path(kb).expanduser() if kb is not None else kblib.kb_dir()   # KbRootMissing → exit 2
    return kbd.parent / rp


def library_dir(library, kb=None):
    """``<raw root>/<library>``."""
    return raw_root(kb) / library


def capture_target(kb=None, config=None):
    """``kblib.capture_target`` plus where the note goes on disk: ``raw_root``,
    ``raw_rel`` (``<library>/<folder>``, relative to the raw root) and ``out_dir``
    (``<raw_root>/<raw_rel>``). kb-capture writes with ``--vault <raw_root>
    --out-root <raw_rel>``."""
    t = kblib.capture_target(config)
    root = raw_root(kb)
    rel = f"{t['library']}/{t['folder']}"
    t.update({"raw_root": str(root), "raw_rel": rel, "out_dir": str(root / rel)})
    return t


class McpServerMissing(kblib.ConfigInvalid):
    """``mcp_server`` is not set in the kb-pipeline config, or an entry is malformed. Exit 2."""


class McpServerNotConfigured(kblib.ConfigInvalid):
    """A name passed for the run (``--mcp-server``) is not one of the configured names, or
    the config holds several names and none was chosen. Exit 2."""


MCP_SERVER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _valid_name(name):
    return isinstance(name, str) and bool(MCP_SERVER_RE.match(name.strip())) and "__" not in name


def _where(path):
    if path is None:
        try:
            path = kblib.config_path()
        except kblib.KblibError:
            path = Path("<kb>") / kblib.STATE_DIRNAME / kblib.CONFIG_NAME
    return Path(path).parent


def require_mcp_servers(cfg, path=None):
    """The configured MCP server names, in order, from the loaded config ``cfg``
    (``kblib.load_config()``).

    ``mcp_server`` is a string (one name) or an ordered list of names (3.2.0): the
    preflight probes them in order and the first that answers is the name for the run
    (references/mcp-preflight.md). There is no default: a missing or empty value, an
    empty list, or any malformed entry raises :class:`McpServerMissing` (exit 2) with
    the one message every skill shows. Each name is a bare MCP server name (letters,
    digits, ``.``, ``_``, ``-``; never ``__``), so it can sit in ``mcp__<name>__<tool>``
    unambiguously. A repeated name is kept once, at its first place. ``path`` is only
    the config file named in the message (default: where ``kblib.config_path()`` puts it)."""
    value = (cfg or {}).get("mcp_server")
    entries = value if isinstance(value, list) else [value]
    if entries and all(_valid_name(n) for n in entries):
        out = []
        for n in entries:
            if n.strip() not in out:
                out.append(n.strip())
        return out
    empty = value in (None, "", [])
    if empty:
        bad = ""
    elif isinstance(value, list):
        wrong = [n for n in value if not _valid_name(n)]
        bad = f" (got {wrong[0]!r} in the list, not a plain server name)"
    else:
        bad = f" (got {value!r}, not a plain server name)"
    raise McpServerMissing(
        f"no MCP server configured. Set mcp_server in {_where(path)}/{kblib.CONFIG_NAME} "
        f'(e.g. "atlas"){bad}')


def require_mcp_server(cfg, path=None, chosen=None):
    """THE MCP server name for this run, from the configured names
    (:func:`require_mcp_servers`).

    ``chosen`` is the name the skill's preflight resolved (``--mcp-server``): it must be
    one of the configured names, else :class:`McpServerNotConfigured` (never a name that
    is not configured). Without ``chosen``, a single configured name is the name; several
    names raise :class:`McpServerNotConfigured`, because only the preflight's probe can
    tell which one is connected."""
    names = require_mcp_servers(cfg, path)
    if chosen is not None:
        c = chosen.strip() if isinstance(chosen, str) else chosen
        if c in names:
            return c
        raise McpServerNotConfigured(
            f"MCP server {chosen!r} is not configured: mcp_server in "
            f"{_where(path)}/{kblib.CONFIG_NAME} lists {', '.join(names)}")
    if len(names) == 1:
        return names[0]
    raise McpServerNotConfigured(
        f"mcp_server lists several MCP servers ({', '.join(names)}): pass --mcp-server "
        "<name>, the one the MCP preflight resolved (references/mcp-preflight.md)")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Resolve the kb raw root and state root.")
    ap.add_argument("command", choices=("roots", "resolve", "capture", "mcp-server"))
    ap.add_argument("raw_path", nargs="?", help="for resolve: a KB-relative raw path")
    ap.add_argument("--kb", help="kb dir (<Knowledge Base>/kb); default from KBGRAPH_KB_ROOT")
    a = ap.parse_args(argv)
    if a.command == "mcp-server":
        try:
            if a.kb:
                kblib.pin_kb_dir(a.kb)
            for name in require_mcp_servers(kblib.load_config(), kblib.config_path()):
                print(name)
        except kblib.KblibError as e:
            print(f"kb-pipeline: {e}", file=sys.stderr)
            return kblib.EXIT_STOP
        return kblib.EXIT_OK
    try:
        if a.command == "roots":
            r = resolve(a.kb)
            sr, ss = resolve_state_root(a.kb)
            out = {"raw_root": str(r["raw_root"]), "raw_source": r["source"],
                   "state_root": str(sr), "state_source": ss, "notes": r["notes"]}
        elif a.command == "capture":
            out = capture_target(a.kb)
        else:
            if not a.raw_path:
                ap.error("resolve needs a raw path")
            out = {"raw_path": a.raw_path, "disk_path": str(disk_path(a.raw_path, a.kb))}
    except kblib.KblibError as e:
        print(f"kb_paths: {e}", file=sys.stderr)
        return kblib.EXIT_STOP
    print(json.dumps(out, ensure_ascii=False))
    return kblib.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
