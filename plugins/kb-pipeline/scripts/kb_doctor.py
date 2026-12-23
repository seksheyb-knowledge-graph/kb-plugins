#!/usr/bin/env python3
"""
kb_doctor.py — ten-second probe of the kb-pipeline setup (stdlib only).

Rows ``{check, status: ok|warn|fail, number, action}`` for: config file, kb-graph
root and python, Neo4j (via ``graph_stats``), MCP server registration (config
files are only READ; tokens and headers are never printed), cutover state (for
information only: a Knowledge Base built from scratch never has one), last batch
per kind, last backup age, manifest drift per library, the raw root
(``kb_paths``) and raw notes per library, unfinished work dirs. Every check is independent: an exception becomes
a ``fail`` row, never a crash.

``--preflight`` exits 2 on any ``fail`` in a config, Neo4j, drift or raw-root row;
otherwise 0.

Unfinished work dirs are named with their libraries, stage and age. ``--exclude
<run-id>`` (repeatable) leaves the caller's own run out; ``--library <lib>``
(repeatable; kb-ingest passes its run's library) moves dirs whose items are all other
libraries to a ``work dirs, other libraries`` row, marked ``other library, active``
(last activity under ``ACTIVE_HOURS``) or ``other library, stale`` (check with the
operator), never counted as this run's or advised to resume. ``--out`` also carries
``work_dirs: {unfinished, other_libraries, without_batch_json}``.

``--full`` adds the checks the write layer does not enforce (read-only; no batch is
staged, so nothing is written): stale tasks due to move to needs-review (a DRY RUN from
the manifest's ``transitions_needs_review`` rule), orphans, the ``recheck`` of the loaded
contract against the stored graph (counts by code), worklist counts
(``kb_worklist.load_items``), open Flags and disputed atoms no open Flag covers
(``kb_disputes.Discovery``), expiring references (reference atoms whose ``expires_on`` is
before today, or within ``EXPIRY_WINDOW_DAYS`` of it) and the client-stage soft checks
(report-only; run only for libraries whose manifest declares ``soft_checks``). Row detail
goes to ``--out`` under ``detail``. What the write layer, ``recheck`` or conformance already
cover (ledger, gates, dangling, duplicates) is not re-done. See docs/cli.md.
"""
import argparse
import datetime
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kblib  # noqa: E402
import kbapi  # noqa: E402
import kb_paths  # noqa: E402

AGENTS_DIR = Path(__file__).resolve().parent.parent / "agents"
BACKUP_WARN_DAYS = 2
DEFAULT_STALE_DAYS = 30
SAMPLE_CAP = 20
EXPIRY_WINDOW_DAYS = 30
CRITICAL_PREFIXES = ("config", "kbgraph", "kb root", "raw root", "libraries", "neo4j", "contract", "drift",
                     "mcp server")
DESKTOP_CONFIG = "Library/Application Support/Claude/claude_desktop_config.json"


def row(check, status, number="", action=""):
    return {"check": check, "status": status, "number": number, "action": action}


def _parse_ts(text):
    if not isinstance(text, str):
        return None
    try:
        t = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=datetime.timezone.utc)
    return t


def _age_days(text):
    t = _parse_ts(text)
    if t is None:
        return None
    return (datetime.datetime.now(datetime.timezone.utc) - t).total_seconds() / 86400.0


# ---------------------------------------------------------------------- checks

def check_config(ctx):
    cfg_path = ctx["config_path"]
    try:
        cfg = kblib.load_config(cfg_path)
    except kblib.ConfigMissing:
        return [row("config", "fail", str(cfg_path),
                    "create it: kb-doctor proposes the file and writes it on your approval")]
    except kblib.ConfigInvalid as e:
        return [row("config", "fail", str(cfg_path), f"fix the config: {e}")]
    ctx["config"] = cfg
    return [row("config", "ok", str(cfg_path))]


def check_kbgraph(ctx):
    cfg = ctx.get("config")
    if cfg is None:
        return [row("kbgraph root", "fail", "", "needs the config file"),
                row("kbgraph python", "fail", "", "needs the config file")]
    root = Path(os.environ.get(kblib.ENV_KBGRAPH_ROOT) or cfg["kbgraph_root"]).expanduser()
    py = Path(cfg["python"]).expanduser()
    return [
        row("kbgraph root", "ok" if root.is_dir() else "fail", str(root),
            "" if root.is_dir() else "fix kbgraph_root in the config"),
        row("kbgraph python", "ok" if py.is_file() else "fail", str(py),
            "" if py.is_file() else "run `uv sync` in the kb-graph root, then fix python in the config"),
    ]


def _client(ctx):
    if ctx["client"] is None:
        ctx["client"] = kbapi.connect(backend=ctx["backend"])
    return ctx["client"]


def check_neo4j(ctx):
    stats = _client(ctx).graph_stats()
    return [row("neo4j", "ok", stats.get("atoms", ""))]


def _mcp_names(data):
    names = set()
    if not isinstance(data, dict):
        return names
    servers = data.get("mcpServers")
    if isinstance(servers, dict):
        names.update(servers)
    projects = data.get("projects")
    if isinstance(projects, dict):
        for p in projects.values():
            if isinstance(p, dict) and isinstance(p.get("mcpServers"), dict):
                names.update(p["mcpServers"])
    return names


def _mcp_servers(ctx):
    """``(names, None)`` from the config (a string or an ordered list, 3.2.0), or
    ``(None, message)``: there is no default."""
    try:
        return kb_paths.require_mcp_servers(ctx.get("config") or {}, ctx.get("config_path")), None
    except kb_paths.McpServerMissing as e:
        return None, f"kb-pipeline: {e}"


def check_mcp(ctx):
    """Which configured names are registered in this machine's Claude config files. With a
    list, one registered name is enough (the preflight probes them in order); a claude.ai
    connector is not in these files, so none registered is a warning, never a failure."""
    names, err = _mcp_servers(ctx)
    if err:
        return [row("mcp server", "fail", "", err)]
    home = Path(os.path.expanduser("~"))
    files = [home / ".claude.json", home / ".claude" / "settings.json", home / DESKTOP_CONFIG]
    registered = set()
    for f in files:
        try:
            if f.is_file():
                registered |= _mcp_names(json.loads(f.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    found = [n for n in names if n in registered]
    if found:
        return [row("mcp server", "ok", ", ".join(found))]
    if len(names) == 1:
        return [row("mcp server", "warn", names[0],
                    f"register the `{names[0]}` MCP server (`kbgraph instance start main`, "
                    "then add it to Claude)")]
    listed = ", ".join(f"`{n}`" for n in names)
    return [row("mcp server", "warn", ", ".join(names),
                f"none of {listed} is registered on this machine: register one, or connect "
                "it as a claude.ai connector (the MCP preflight probes the names in order)")]


def check_cutover(ctx):
    cutover = ctx["build_status"]().get("cutover")
    # API v1 build_status: {"recorded": bool, "at": str | None}
    recorded = cutover.get("recorded") if isinstance(cutover, dict) else bool(cutover)
    # Information only, never warn: a Knowledge Base built from scratch has no vaults
    # and never runs a cutover (kb-graph docs/migration.md §9).
    if not recorded:
        return [row("cutover", "ok", "not declared")]
    at = cutover.get("at") if isinstance(cutover, dict) else None
    return [row("cutover", "ok", f"declared {at}" if at else "declared")]


def check_batches(ctx):
    last = ctx["build_status"]().get("last_batch_by_kind") or {}
    if not last:
        return [row("last batch", "warn", 0, "no promoted batch yet: run kb-ingest")]
    rows = []
    for kind in sorted(last):
        age = _age_days((last[kind] or {}).get("finished"))
        rows.append(row(f"last batch {kind}", "ok", "" if age is None else f"{age:.1f}d ago"))
    return rows


def check_backup(ctx):
    last = ctx["build_status"]().get("last_backup")
    if not last:
        return [row("last backup", "warn", "none", "run `kbgraph backup`")]
    age = _age_days((last.get("at") or last.get("created_at")) if isinstance(last, dict)
                    else last)
    if age is None:
        return [row("last backup", "warn", "unknown", "run `kbgraph backup`")]
    status = "warn" if age > BACKUP_WARN_DAYS else "ok"
    return [row("last backup", status, f"{age:.1f}d ago",
                "run `kbgraph backup`" if status == "warn" else "")]


def check_drift(ctx):
    drift = _client(ctx).manifest_drift()
    rows = []
    for lib in sorted(drift):
        d = drift[lib]
        bad = bool(d.get("drifted")) if isinstance(d, dict) else bool(d)
        rows.append(row(f"drift {lib}", "fail" if bad else "ok", "drifted" if bad else 0,
                        drift_action(lib, d.get("detail") if isinstance(d, dict) else None)
                        if bad else ""))
    return rows


def drift_action(lib, detail):
    """What to do about a drifted manifest, naming what drifted (learning #9). Missing
    files usually mean the contract sources moved, not that the contract changed."""
    detail = [str(x) for x in (detail or []) if str(x).strip()]
    missing = [x for x in detail if "missing" in x]
    said = "; ".join(detail[:3]) + (f"; +{len(detail) - 3} more" if len(detail) > 3 else "")
    if missing:
        return (f"{said}. The contract sources are not where the {lib} manifest's "
                f"contract_base points: if they moved, point kb-graph at the new place "
                f"(do not recompile against a half-empty tree); recompile only for a real "
                f"contract change, then re-run kb-doctor")
    if detail:
        return (f"{said}. The {lib} contract changed since its manifest was compiled: "
                f"recompile the {lib} manifest (kb-graph) and re-run kb-doctor")
    return f"recompile the {lib} manifest (kb-graph) and re-run kb-doctor"


def check_contract(ctx):
    """The contract the write layer applies (API v1.1 ``contract_version``)."""
    v = _client(ctx).contract_version()
    version = (v or {}).get("version") if isinstance(v, dict) else v
    if not version:
        return [row("contract", "fail", "not loaded",
                    "kb-graph has no loadable contract; see `kbgraph reload_contract` / its docs")]
    return [row("contract", "ok", version, "")]


def check_libraries(ctx):
    """Library and audience lists (kb-graph config/*.yaml or the plugin config), and
    the family prefixes in use against those derived from libraries.yaml."""
    cfg = ctx.get("config") or {}
    s = kblib.graph_settings(cfg or None)
    rows = [row("libraries", "ok", ", ".join(s["libraries"]),
                "" if s["sources"].get("libraries") != "plugin config"
                else "read from the plugin config (no kb-graph config/libraries.yaml)"),
            row("audiences", "ok", ", ".join(s["audiences"]))]
    cfg_libs = cfg.get("libraries") if isinstance(cfg.get("libraries"), dict) else {}
    stray = sorted(set(cfg_libs) - set(s["libraries"]))
    if stray:
        rows.append(row("config libraries", "warn", ", ".join(stray),
                        "the kb-pipeline config names libraries kb-graph does not have; "
                        "remove them"))
    suggested = kblib.suggested_family_prefixes(cfg or None)
    for lib in s["libraries"]:
        used = s["family_prefix"][lib]
        want = suggested.get(lib)
        if want and want != used:
            rows.append(row(f"family prefix {lib}", "warn", used,
                            f"libraries.yaml raw folders suggest {want!r}: set "
                            f"libraries.{lib}.family_prefix in the kb-pipeline config"))
        else:
            rows.append(row(f"family prefix {lib}", "ok", used))
    return rows


GRAPH_TOOLS_MARK = "**Graph tools:**"
_FM_KEY = re.compile(r"^(tools|disallowedTools):[ \t]*(.*)$", re.M)


def agent_frontmatter_mcp(agents_dir=AGENTS_DIR):
    """``{agent file name: problem}`` for the agents whose frontmatter would tie them to one
    MCP server. The graph agents (those with a ``**Graph tools:**`` line) find their tools at
    run time from the brief's ``mcp_server`` (references/mcp-preflight.md), so none may carry
    a ``tools:`` line, and no agent may name an ``mcp__`` tool in ``tools:`` or
    ``disallowedTools:``: such an entry is a copy bound by kb-pipeline 3.0.0's ``--bind`` or an
    older release, and the explicit ``tools:`` list hides the graph tools from ToolSearch."""
    out = {}
    for f in sorted(Path(agents_dir).glob("*.md")):
        text = f.read_text(encoding="utf-8")
        m = kblib.FM_RE.match(text)
        fm = m.group(1) if m else ""
        keys = {k: v for k, v in _FM_KEY.findall(fm)}
        if any("mcp__" in v for v in keys.values()):
            out[f.name] = "names an MCP tool in its frontmatter"
        elif GRAPH_TOOLS_MARK in text and "tools" in keys:
            out[f.name] = "has a tools: line"
    return out


def check_agent_tools(ctx):
    """The graph agents name no MCP server: they load ``mcp__<mcp_server>__<tool>`` with
    ToolSearch at run time, so there is nothing to bind. A ``tools:`` line or an ``mcp__``
    entry in an agent's frontmatter is a stale copy (3.0.0 bound or older)."""
    names, err = _mcp_servers(ctx)
    if err:
        return [row("mcp agents", "fail", "", err)]
    agents_dir = Path(ctx.get("agents_dir", AGENTS_DIR))
    bad = agent_frontmatter_mcp(agents_dir)
    if bad:
        detail = "; ".join(f"{f} {why}" for f, why in sorted(bad.items()))
        return [row("mcp agents", "warn", len(bad),
                    f"stale agent frontmatter ({detail}): these agents cannot reach "
                    f"{' or '.join(f'`mcp__{n}__*`' for n in names)} through ToolSearch. Update kb-pipeline (3.1.0 or later) "
                    "and restart Claude Code")]
    graph = sum(1 for f in agents_dir.glob("*.md")
                if GRAPH_TOOLS_MARK in f.read_text(encoding="utf-8"))
    return [row("mcp agents", "ok", graph)]


PLUGIN_JSON = Path(__file__).resolve().parent.parent / ".claude-plugin" / "plugin.json"
# the CLI's installed copy is the installPath in installed_plugins.json (older cache dirs
# are never loaded); the desktop app keeps its own copies, synced from the claude.ai account
# marketplace (learning #79)
INSTALLED_PLUGINS = ".claude/plugins/installed_plugins.json"
PLUGIN_COPY_GLOBS = (
    "Library/Application Support/Claude/local-agent-mode-sessions/*/*/rpm/plugin_*/"
    ".claude-plugin/plugin.json",
)


def _installed_paths(home):
    try:
        j = json.loads((home / INSTALLED_PLUGINS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for key, entries in (j.get("plugins") or {}).items():
        if key.split("@")[0] != "kb-pipeline":
            continue
        for e in entries if isinstance(entries, list) else [entries]:
            if isinstance(e, dict) and e.get("installPath"):
                out.append(Path(e["installPath"]) / ".claude-plugin" / "plugin.json")
    return out


def _version_key(v):
    try:
        return tuple(int(x) for x in str(v).split("-")[0].split("."))
    except ValueError:
        return ()


def _plugin_version(path):
    try:
        j = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, None
    return j.get("name"), j.get("version")


def check_plugin_copies(ctx):
    """Learning #79: the running scripts may come from an older copy of kb-pipeline (the
    desktop app's copy syncs from the account marketplace on its own schedule, apart from
    ``claude plugin update``). Warn when this copy, or any other copy found, is older than
    the newest one."""
    here = Path(ctx.get("plugin_json") or PLUGIN_JSON)
    _, mine = _plugin_version(here)
    home = Path(ctx.get("plugin_home") or Path.home())
    copies = {}
    found = list(_installed_paths(home))
    for pat in ctx.get("plugin_globs") or PLUGIN_COPY_GLOBS:
        found += list(home.glob(pat))
    for f in found:
        name, ver = _plugin_version(f)
        if name == "kb-pipeline" and ver:
            copies[str(f.parent.parent)] = ver
    if mine:
        copies.setdefault(str(here.parent.parent), mine)
    if not copies:
        return [row("plugin copies", "ok", "", "no other copy found")]
    newest = max(copies.values(), key=_version_key)
    old = {d: v for d, v in copies.items() if _version_key(v) < _version_key(newest)}
    if mine and _version_key(mine) < _version_key(newest):
        return [row("plugin copies", "warn", mine,
                    f"these scripts are kb-pipeline {mine} ({here.parent.parent}); {newest} is "
                    f"installed. Run the newest copy's scripts, and sync the knowledge-plugins "
                    f"marketplace in the desktop app so its sessions and scheduled tasks load it")]
    if old:
        return [row("plugin copies", "warn", len(old),
                    f"older kb-pipeline copies than {newest}: "
                    + "; ".join(f"{v} at {d}" for d, v in sorted(old.items()))
                    + ". Desktop-app sessions and scheduled tasks may load them: sync the "
                      "knowledge-plugins marketplace in the app")]
    return [row("plugin copies", "ok", newest, f"{len(copies)} copies, all {newest}")]


def check_raw(ctx):
    try:
        r = kb_paths.resolve(ctx["kb"])
    except kblib.KblibError as e:
        return [row("raw root", "fail", "not set", str(e))]
    root, source = r["raw_root"], r["source"]
    problems = ([] if root.is_dir() else [f"no raw folder at {root}"]) + r["notes"]
    rows = [row("raw root", "warn" if problems else "ok", source, "; ".join(problems))]
    for lib in kblib.libraries(ctx.get("config") or None):
        d = root / lib
        if not d.is_dir():
            rows.append(row(f"raw {lib}", "warn", 0, f"no raw folder at {d}"))
            continue
        n = sum(1 for _ in d.rglob("*.md"))
        rows.append(row(f"raw {lib}", "ok" if n else "warn", n,
                        "" if n else "nothing to ingest: run kb-capture or kb-extract"))
    return rows


FINISHED_STAGES = ("closed",)


def _finished(ctx, d):
    """A work dir is finished when its batch.json says closed, or a close record
    exists for it in _state/batches/ (a promoted batch has one; D19)."""
    rec = kblib.read_json(d / "batch.json") if (d / "batch.json").exists() else None
    rec = rec if isinstance(rec, dict) else {}
    if rec.get("stage") in FINISHED_STAGES:
        return True
    closes = ctx["kb"] / kblib.STATE_DIRNAME / "batches"
    return any((closes / f"{name}.json").exists()
               for name in {d.name, rec.get("batch")} if isinstance(name, str) and name)


ACTIVE_HOURS = 6        # another library's dir touched within this is a live run
NAMES_SHOWN = 5


def _strs(v):
    if isinstance(v, str):
        return [v] if v else []
    return [x for x in v if isinstance(x, str) and x] if isinstance(v, list) else []


def _rows_libs(rows):
    out = []
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict):
            out += [x for x in _strs(r.get("library")) if x not in out]
    return out


def _work_libraries(work, d, rec, depth=0):
    """Libraries a work dir's batch touches: ``items[].library`` (a sub-batch has no
    top-level library key); else a run record's ``library`` / ``libraries``; else its
    manifest rows or ``atom-map.json`` rows; else (an attach dir) its parent batch's."""
    libs = _rows_libs(rec.get("items"))
    if not libs:
        libs = sorted(set(_strs(rec.get("library")) + _strs(rec.get("libraries"))))
    if not libs and (d / "manifest.json").is_file():
        man = kblib.read_json(d / "manifest.json")
        rows = man if isinstance(man, list) else [
            r for k in ("items", "new", "changed", "vanished")
            for r in ((man or {}).get(k) or [] if isinstance(man, dict) else [])]
        libs = _rows_libs(rows)
    if not libs and (d / "atom-map.json").is_file():
        libs = _rows_libs(kblib.read_json(d / "atom-map.json"))
    parent = rec.get("parent_batch")
    if not libs and depth < 2 and isinstance(parent, str) and parent and "/" not in parent:
        pd = work / parent
        prec = kblib.read_json(pd / "batch.json") if (pd / "batch.json").is_file() else None
        if isinstance(prec, dict):
            libs = _work_libraries(work, pd, prec, depth + 1)
    return sorted(libs)


def _work_age_days(rec):
    """Days since the batch's last recorded activity: the latest ``history[].at``,
    else ``started_at``. None when neither parses."""
    stamps = [h.get("at") for h in rec.get("history") or [] if isinstance(h, dict)]
    stamps.append(rec.get("started_at"))
    ages = [a for a in (_age_days(t) for t in stamps) if a is not None]
    return max(0.0, min(ages)) if ages else None


def _fmt_age(days):
    if days is None:
        return "age unknown"
    h = days * 24
    if h < 1:
        return f"{int(round(h * 60))}m"
    if h < 48:
        return f"{int(h)}h"
    return f"{int(days)}d"


def _describe(w):
    return (f"{w['name']} ({', '.join(w['libraries']) or 'library unknown'}, "
            f"{w['stage'] or 'no stage'}, {_fmt_age(w['age_days'])})")


def _listing(ws, suffix=None):
    parts = [_describe(w) + (f": {suffix(w)}" if suffix else "") for w in ws[:NAMES_SHOWN]]
    if len(ws) > NAMES_SHOWN:
        parts.append(f"and {len(ws) - NAMES_SHOWN} more")
    return "; ".join(parts)


def check_work(ctx):
    """Unfinished work dirs (learning #4): the calling run's own dirs (``--exclude
    <run-id>``: the run dir and its ``<run-id>.<n>`` sub-batches) are not counted, and
    a dir with staging but no batch.json (another skill's, e.g. a kb-remediate draft)
    is its own row, so an ingest preflight is not warned about work that is not its.

    Each unfinished dir is named with its libraries, stage and age (learning #64).
    With ``--library <lib>`` (the calling run's library), a dir whose libraries are all
    other libraries is not this run's: it is not counted on the ``work dirs`` row and
    gets no resume advice. It goes on the ``work dirs, other libraries`` row as
    ``other library, active`` (last activity under ``ACTIVE_HOURS``: a concurrent run;
    leave it) or ``other library, stale`` (check with the operator)."""
    work = ctx["kb"] / kblib.STATE_DIRNAME / kblib.WORK_DIRNAME
    own = [x for x in (ctx.get("exclude") or []) if x]
    mine = [x for x in (ctx.get("library") or []) if x]
    bad = []
    if mine:
        try:
            known = list(kblib.libraries(ctx.get("config") or None))
        except Exception:  # no graph settings: take --library as given
            known = mine
        bad = [x for x in mine if x not in known]
        if bad:
            mine = []
    unfinished, other, foreign = [], [], []
    if work.is_dir():
        for d in sorted(work.iterdir()):
            if not d.is_dir() or any(d.name == x or d.name.startswith(x + ".")
                                     or d.name.startswith(x + "-attach") for x in own):
                continue
            if (d / "batch.json").exists():
                if _finished(ctx, d):
                    continue
                rec = kblib.read_json(d / "batch.json")
                rec = rec if isinstance(rec, dict) else {}
                w = {"name": d.name, "libraries": _work_libraries(work, d, rec),
                     "stage": rec.get("stage") if isinstance(rec.get("stage"), str) else None,
                     "age_days": _work_age_days(rec)}
                if mine and w["libraries"] and not set(w["libraries"]) & set(mine):
                    w["active"] = (w["age_days"] is not None
                                   and w["age_days"] * 24 < ACTIVE_HOURS)
                    other.append(w)
                else:
                    unfinished.append(w)
            elif (d / "staging").is_dir():
                foreign.append(d.name)
    n = len(unfinished)
    rows = [row("work dirs", "warn" if n else "ok", n,
                ("run kb-ingest to resume or discard the unfinished batch: "
                 + _listing(unfinished)) if n else "")]
    if bad:
        rows.append(row("work dirs --library", "warn", ", ".join(bad),
                        "not a library of this knowledge base: work dirs are reported "
                        "without a library filter"))
    if other:
        stale = [w for w in other if not w["active"]]
        rows.append(row(
            "work dirs, other libraries", "warn" if stale else "ok", len(other),
            "not this run's, never resume them: " + _listing(
                sorted(other, key=lambda w: w["active"]),
                lambda w: "other library, active" if w["active"]
                else "other library, stale: check with the operator")))
    if foreign:
        rows.append(row("work dirs without batch.json", "warn", len(foreign),
                        "not kb-ingest's (a kb-remediate or kb-edit draft): finish or remove "
                        "it from that skill: " + ", ".join(foreign[:5])))
    if ctx.get("detail") is not None:
        ctx["detail"]["work dirs"] = {"unfinished": unfinished, "other_libraries": other,
                                      "without_batch_json": foreign}
    return rows


def check_operator(ctx):
    """The operator's person atom (learning #35a): operator-owned tasks fail the owner rule
    without it. Seeded by ``kb_seed_operator.py`` from the config's ``operator`` block."""
    import kb_seed_operator as S
    cfg = ctx.get("config")
    if cfg is None:
        return [row("operator", "warn", "", "needs the config file")]
    c = _client(ctx)
    op = S.operator_of(cfg, list(c.libraries()))
    if op is None:
        return [row("operator", "warn", "not configured",
                    "add \"operator\": {\"name\", \"aliases\"} to the config, then seed the "
                    "person atom: kb_seed_operator.py (shows the plan; --write on approval)")]
    if op["library"] not in c.libraries():
        return [row("operator", "warn", "no library",
                    "set operator.library in the config to the library the operator's "
                    "person atom goes in")]
    found = S.existing(c, op)
    if found:
        return [row("operator", "ok", found[0]["uid"])]
    return [row("operator", "warn", f"no person atom for {op['name']} in {op['library']}",
                "new operator-owned tasks fail the owner rule: kb_seed_operator.py shows the "
                "plan; --write on approval")]


def _cached(ctx):
    def build_status():
        if "build_status" not in ctx["cache"]:
            ctx["cache"]["build_status"] = _client(ctx).build_status()
        return ctx["cache"]["build_status"]
    return build_status


CHECKS = (
    ("config", check_config), ("kbgraph", check_kbgraph), ("libraries", check_libraries),
    ("neo4j", check_neo4j), ("mcp agents", check_agent_tools),
    ("plugin copies", check_plugin_copies),
    ("mcp server", check_mcp), ("cutover", check_cutover), ("last batch", check_batches),
    ("last backup", check_backup), ("contract", check_contract), ("drift", check_drift), ("raw", check_raw),
    ("work dirs", check_work), ("operator", check_operator),
)


# ------------------------------------------------------------- --full checks

def _date(text):
    if not isinstance(text, str) or len(text) < 10:
        return None
    try:
        return datetime.date.fromisoformat(text[:10])
    except ValueError:
        return None


def _libs_of(item):
    libs = item.get("libraries") if isinstance(item, dict) else None
    return [libs] if isinstance(libs, str) else list(libs or [])


def _tally(values):
    out = {}
    for v in values:
        key = "unknown" if v is None else str(v)
        out[key] = out.get(key, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: (-kv[1], kv[0])))


def check_stale_tasks(ctx):
    """DRY RUN of the needs-review sweep, from each library's manifest rule. Nothing is moved
    (the sweep's own ``dry_run`` stages a Batch record, so it is not used)."""
    c, today = _client(ctx), ctx["today"]
    rules = {}
    for lib in c.libraries():
        rule = (c.get_contract(lib, "manifest") or {}).get("transitions_needs_review")
        if isinstance(rule, dict) and rule.get("from"):
            rules[lib] = rule
    if not rules:
        return [row("stale tasks", "ok", "n/a",
                    "no library manifest declares transitions_needs_review")]
    tasks = {}
    for b in c.tasks(owner="*").get("buckets") or []:
        for g in b.get("groups") or []:
            for r in g.get("tasks") or []:
                tasks.setdefault(r.get("uid"), r)
    would = []
    for lib, rule in sorted(rules.items()):
        days = int(rule.get("after_days_without_state_change") or DEFAULT_STALE_DAYS)
        for uid, r in sorted(tasks.items()):
            if r.get("libraries") and lib not in _libs_of(r):
                continue
            if r.get("category") not in (None, rule.get("category")):
                continue
            if r.get("status") not in rule["from"]:
                continue
            dates = [d for d in (_date(r.get("last_state")), _date(r.get("status_updated"))) if d]
            if not dates:
                try:
                    f = c.get_atom(uid).get("fields") or {}
                except Exception:
                    f = {}
                dates = [d for d in (_date(f.get("status_updated")), _date(f.get("updated"))) if d]
            if not dates and _date(r.get("updated_at")):
                dates = [_date(r.get("updated_at"))]
            if dates and (today - max(dates)).days >= days:
                would.append({"uid": uid, "title": r.get("title"), "library": lib,
                              "from_status": r.get("status"), "to_status": rule.get("to"),
                              "last_activity": max(dates).isoformat(),
                              "age_days": (today - max(dates)).days, "threshold_days": days})
    ctx["detail"]["stale tasks"] = {"dry_run": True, "would_move": would}
    return [row("stale tasks", "warn" if would else "ok", len(would),
                "dry run, nothing moved: the needs-review sweep is an explicit operator step "
                "(detail in --out)" if would else "")]


def check_orphans(ctx):
    items = _client(ctx).find_orphans()
    ctx["detail"]["orphans"] = {"by_category": _tally(i.get("category") for i in items),
                                "samples": [{"uid": i.get("uid"), "title": i.get("title"),
                                             "category": i.get("category")}
                                            for i in items[:SAMPLE_CAP]]}
    return [row("orphans", "warn" if items else "ok", len(items),
                "atoms with no edge: connect them (kb-edit) or retire them" if items else "")]


def check_recheck(ctx):
    """The loaded contract against the stored atoms and edges (operator only): one row, counts
    by code; the failing items are in the ``--out`` detail."""
    res = _client(ctx).recheck()
    items = res.get("items") or []
    failing = (int(res.get("failing_atoms", sum(1 for i in items if i.get("kind") == "atom")))
               + int(res.get("failing_edges", sum(1 for i in items if i.get("kind") == "edge"))))
    by_code = res.get("by_code")
    if not isinstance(by_code, dict):
        by_code = _tally(v.get("code") for it in items for v in it.get("violations") or [])
    ctx["detail"]["recheck"] = {
        "contract_version": res.get("contract_version"),
        "checked_atoms": res.get("checked_atoms"), "checked_edges": res.get("checked_edges"),
        "failing_atoms": res.get("failing_atoms"), "failing_edges": res.get("failing_edges"),
        "by_code": dict(by_code), "items": items[:SAMPLE_CAP]}
    codes = ", ".join(f"{k}: {v}" for k, v in by_code.items())
    return [row("recheck", "warn" if failing else "ok", failing,
                f"by code: {codes}; work them with kb-remediate or kb-edit" if failing else "")]


def check_worklist(ctx):
    """Counts of the worklists kb-remediate works (read-only: ``kb_worklist.load_items``)."""
    import kb_worklist
    try:
        wdir = Path(ctx["worklist_dir"]) if ctx.get("worklist_dir") else kb_worklist.default_dir()
        items, _ = kb_worklist.load_items(wdir)
    except kblib.KblibError:
        return [row("worklist", "ok", "none", "no worklist directory: nothing to remediate")]
    done = kb_worklist.done_ids(ctx["kb"])
    counts = {}
    for it in items:
        status = "done" if it["id"] in done else it["status"]
        c = counts.setdefault(it["kind"], {"open": 0, "done": 0})
        c["done" if status == "done" else "open"] += 1
    n_open = sum(c["open"] for c in counts.values())
    ctx["detail"]["worklist"] = {"dir": str(wdir), "counts": counts}
    kinds = ", ".join(f"{k} {v['open']}" for k, v in sorted(counts.items()) if v["open"])
    return [row("worklist", "warn" if n_open else "ok", n_open,
                f"open items by kind: {kinds}; work them with kb-remediate" if n_open else "")]


def check_flags_disputes(ctx):
    """Open contradiction Flags, and disputed atoms no open Flag covers, from
    ``kb_disputes.Discovery`` (read-only)."""
    import kb_disputes
    c = _client(ctx)
    res = kb_disputes.Discovery(c, list(c.libraries())).run()
    counts = res["counts"]
    # An atom whose dispute kb-resolve closed as keep_disputed stays disputed with a
    # resolved Flag by design: counted apart, not as work left for kb-resolve.
    kept = [u for u in res["uncovered"]
            if (u.get("decided") or {}).get("decision") == "keep_disputed"]
    todo = [u for u in res["uncovered"] if u not in kept]
    ctx["detail"]["disputes"] = {
        "counts": dict(counts, kept_disputed=len(kept), uncovered_undecided=len(todo)),
        "flags": [{"id": f.get("id"), "text": (f.get("text") or "")[:160]}
                  for f in res["flags"][:SAMPLE_CAP]],
        "uncovered": [{"uid": u["uid"], "basis": u["basis"]} for u in todo[:SAMPLE_CAP]],
        "kept_disputed": [{"uid": u["uid"], "flag_id": u["decided"]["flag_id"]}
                          for u in kept[:SAMPLE_CAP]]}
    return [row("open flags", "warn" if counts["open_flags"] else "ok", counts["open_flags"],
                "work them with kb-resolve" if counts["open_flags"] else ""),
            row("disputed no flag", "warn" if todo else "ok", len(todo),
                "disputed atoms no open Flag covers: kb-resolve decides each" if todo else ""),
            row("kept disputed", "ok", len(kept),
                "disputed by decision (Flag closed keep_disputed); a settler is named in "
                "the Flag's note" if kept else "")]


def check_expiring(ctx):
    """Reference atoms past their ``expires_on`` (expired) or within the window (expiring)."""
    c, today = _client(ctx), ctx["today"]
    horizon = today + datetime.timedelta(days=EXPIRY_WINDOW_DAYS)
    items = list(c.expiring_references(horizon.isoformat(), libraries=list(c.libraries())))

    def expired(i):
        d = _date(i.get("expires_on"))
        return d is not None and d < today
    n_expired = sum(1 for i in items if expired(i))
    n_expiring = len(items) - n_expired
    ctx["detail"]["expiring references"] = {
        "window_days": EXPIRY_WINDOW_DAYS, "before": horizon.isoformat(),
        "expired": n_expired, "expiring": n_expiring,
        "by_category": _tally(i.get("category") for i in items),
        "samples": [{"uid": i.get("uid"), "title": i.get("title"),
                     "expires_on": i.get("expires_on"), "expired": expired(i)}
                    for i in items[:SAMPLE_CAP]]}
    return [row("expiring references", "warn" if n_expired else "ok", len(items),
                f"{n_expired} expired, {n_expiring} expiring within {EXPIRY_WINDOW_DAYS} days: "
                f"review or refresh them (kb-edit)" if items else "")]


def check_soft_checks(ctx):
    """Client-stage soft checks (report-only), for libraries whose manifest declares them."""
    c = _client(ctx)
    libs = list(c.libraries())
    apply_to = [lib for lib in libs
                if (kblib.load_manifest(lib, client=c) or {}).get("soft_checks")]
    skipped = [lib for lib in libs if lib not in apply_to]
    if not apply_to:
        ctx["detail"]["soft checks"] = {"applicable": False, "skipped": skipped}
        return [row("soft checks", "ok", "n/a", "no library manifest declares soft_checks")]
    res = c.client_soft_checks(libraries=apply_to)
    items = res.get("items") or []
    total = int(res.get("total", len(items)))
    by_check = _tally(i.get("check") for i in items)
    ctx["detail"]["soft checks"] = {
        "applicable": True, "libraries": apply_to, "skipped": skipped, "total": total,
        "by_check": by_check,
        "samples": [{"uid": i.get("uid"), "check": i.get("check"),
                     "message": (i.get("message") or "")[:160]} for i in items[:SAMPLE_CAP]]}
    codes = ", ".join(f"{k}: {v}" for k, v in by_check.items())
    note = f"skipped (no soft_checks in the manifest): {', '.join(skipped)}" if skipped else ""
    return [row("soft checks", "warn" if total else "ok", total,
                "; ".join(x for x in (f"by check: {codes}" if codes else "", note,
                                      "report-only: fix in kb-edit" if total else "") if x))]


FULL_CHECKS = (
    ("stale tasks", check_stale_tasks), ("orphans", check_orphans), ("recheck", check_recheck),
    ("worklist", check_worklist), ("flags", check_flags_disputes),
    ("expiring references", check_expiring), ("soft checks", check_soft_checks),
)


def build_proposal(kbgraph_root, mcp_server, instance_dir=None):
    """The first-run config: paths from the kb-graph checkout, the MCP server name (or
    ordered list of names) the operator gives (required, no default) and each library's family prefix derived from
    libraries.yaml (``kblib.suggested_family_prefixes``; ``_raw/`` where nothing is derived)."""
    root = Path(kbgraph_root).expanduser()
    cfg = {"kbgraph_root": str(root), "python": str(root / ".venv" / "bin" / "python"),
           "profile": kblib.CONFIG_DEFAULTS["profile"],
           "test_profile": kblib.CONFIG_DEFAULTS["test_profile"],
           "mcp_server": mcp_server}
    if instance_dir:
        cfg["instance_dir"] = str(Path(instance_dir).expanduser())
    probe = dict(cfg)
    saved = os.environ.pop(kblib.ENV_KBGRAPH_ROOT, None)   # the proposal's root, not env's
    try:
        libs = kblib.libraries(probe)
        suggested = kblib.suggested_family_prefixes(probe)
    finally:
        if saved is not None:
            os.environ[kblib.ENV_KBGRAPH_ROOT] = saved
    cfg["libraries"] = {lib: {"family_prefix": suggested.get(lib, kblib.DEFAULT_FAMILY_PREFIX)}
                        for lib in libs}
    return cfg


def propose_config(kb, kbgraph_root, write, operator=None, mcp_server=None,
                   instance_dir=None):
    explicit = os.environ.get(kblib.ENV_CONFIG)
    path = Path(explicit).expanduser() if explicit else kb / kblib.STATE_DIRNAME / kblib.CONFIG_NAME
    root = kbgraph_root or os.environ.get(kblib.ENV_KBGRAPH_ROOT)
    summary = {"config_path": str(path), "written": False}
    if not root:
        summary["error"] = ("no kb-graph checkout: pass --kbgraph-root or set "
                            f"{kblib.ENV_KBGRAPH_ROOT}")
        kblib.emit_summary(summary)
        return kblib.EXIT_STOP
    if isinstance(mcp_server, (list, tuple)):
        mcp_server = list(mcp_server)
    try:
        names = kb_paths.require_mcp_servers({"mcp_server": mcp_server}, path)
        mcp_server = names[0] if len(names) == 1 else names
    except kb_paths.McpServerMissing as e:
        summary["error"] = f"{e}: pass --mcp-server <name> (the name Claude registers the graph under)"
        kblib.emit_summary(summary)
        return kblib.EXIT_STOP
    cfg = build_proposal(root, mcp_server, instance_dir)
    if operator and operator.get("name"):
        cfg["operator"] = {k: v for k, v in operator.items() if v}
    summary["config"] = cfg
    if "operator" not in cfg:
        summary["note"] = ("no operator given: pass --operator-name (and --operator-alias) so "
                           "kb_seed_operator.py can seed the operator's person atom")
    summary["python_exists"] = Path(cfg["python"]).is_file()
    if write:
        if path.exists():
            summary["error"] = f"{path} exists; kb-doctor never overwrites the config"
            kblib.emit_summary(summary)
            return kblib.EXIT_FAIL
        kblib.write_json(path, cfg)
        summary["written"] = True
    kblib.emit_summary(summary)
    return kblib.EXIT_OK


def run_checks(ctx, checks=CHECKS):
    rows = []
    for name, fn in checks:
        try:
            rows.extend(fn(ctx))
        except Exception as e:  # each check is independent
            rows.append(row(name, "fail", "", f"{type(e).__name__}: {e}"))
    return rows


@kblib.stops_on_config_error
def main(argv=None, client=None):
    ap = argparse.ArgumentParser(description="kb-pipeline health probe")
    ap.add_argument("--kb", default=None)
    ap.add_argument("--preflight", action="store_true")
    ap.add_argument("--exclude", action="append", default=[],
                    help="a run id whose work dirs (run dir, sub-batches, attach dirs) are the "
                         "caller's own and not counted as unfinished")
    ap.add_argument("--library", action="append", default=[],
                    help="the calling run's library (repeatable): unfinished work dirs whose "
                         "items are all other libraries are reported apart, as another "
                         "library's active or stale run, never as this run's to resume")
    ap.add_argument("--backend", choices=kbapi.BACKENDS, default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--full", action="store_true",
                    help="also run the audit checks: stale tasks (dry run), orphans, recheck, "
                         "worklist counts, open flags, disputed atoms without a flag, expiring "
                         "references, soft checks (read-only)")
    ap.add_argument("--today", default=None, help="YYYY-MM-DD for the stale-task check (tests)")
    ap.add_argument("--propose-config", action="store_true",
                    help="print the first-run config proposal (nothing is written)")
    ap.add_argument("--write-config", action="store_true",
                    help="with --propose-config: write it (only after the operator approves; "
                         "never overwrites)")
    ap.add_argument("--instance-dir", default=None,
                    help="with --propose-config: the instance root (kb-contract checkout); "
                         "libraries and audiences are read from <instance>/instance/ and "
                         "instance_dir is written to the proposal")
    ap.add_argument("--kbgraph-root", default=None,
                    help="with --propose-config: the kb-graph checkout (default: env "
                         "KBGRAPH_ROOT)")
    ap.add_argument("--mcp-server", default=None, nargs="+", metavar="NAME",
                    help="with --propose-config: the MCP server name the graph is registered "
                         "under, or several names in the order the preflight probes them "
                         "(required; there is no default)")
    ap.add_argument("--operator-name", default=None,
                    help="with --propose-config: the operator's full name (the person atom "
                         "kb_seed_operator.py seeds)")
    ap.add_argument("--operator-alias", action="append", default=[],
                    help="with --propose-config: another way the operator is written "
                         "(repeatable: first name, email, \"Last, First\")")
    ap.add_argument("--operator-library", default=None,
                    help="with --propose-config: the library the operator's person atom goes in "
                         "(needed when the graph has more than one)")
    args = ap.parse_args(argv)

    if not args.kb:
        try:
            kblib.kb_root()
        except kblib.KbRootMissing as e:
            rows = [row("kb root", "fail", "", f"{e}")]
            stop = args.preflight or args.propose_config
            kblib.emit_summary({"kb": None, "ok": 0, "warn": 0, "fail": 1,
                                "preflight": args.preflight, "stop": stop, "rows": rows})
            return kblib.EXIT_STOP if stop else kblib.EXIT_OK
    kb = Path(args.kb).expanduser() if args.kb else kblib.kb_dir()
    if args.propose_config:
        return propose_config(kb, args.kbgraph_root, args.write_config,
                              {"name": args.operator_name, "aliases": args.operator_alias,
                               "library": args.operator_library},
                              args.mcp_server, args.instance_dir)
    explicit = os.environ.get(kblib.ENV_CONFIG)
    cfg_path = Path(explicit).expanduser() if explicit else kb / kblib.STATE_DIRNAME / kblib.CONFIG_NAME
    # Like every live script: hop to the config's interpreter when neo4j/kbgraph are not
    # importable here. A missing or invalid config, or a failed hop, is left to the rows.
    if client is None:
        try:
            kbapi.reexec_if_needed(args.backend, config=kblib.load_config(cfg_path))
        except (kblib.KblibError, kbapi.KbapiError):
            pass
    ctx = {"kb": kb, "exclude": args.exclude, "library": args.library, "config_path": cfg_path, "client": client, "backend": args.backend,
           "cache": {}, "config": None, "detail": {}}
    ctx["today"] = _date(args.today) if args.today else datetime.date.today()
    if ctx["today"] is None:
        raise kblib.ConfigInvalid(f"--today must be YYYY-MM-DD, got {args.today!r}")
    ctx["build_status"] = _cached(ctx)

    rows = run_checks(ctx, CHECKS + FULL_CHECKS if args.full else CHECKS)
    counts = {s: sum(1 for r in rows if r["status"] == s) for s in ("ok", "warn", "fail")}
    stop = args.preflight and any(
        r["status"] == "fail" and r["check"].startswith(CRITICAL_PREFIXES) for r in rows)
    if args.out:
        kblib.write_json(args.out, {"rows": rows, **counts, "preflight": args.preflight,
                                    "stop": stop, "full": args.full, "read_only": True,
                                    "library": args.library,
                                    "work_dirs": ctx["detail"].get("work dirs"),
                                    **({"detail": ctx["detail"]} if args.full else {})})
    kblib.emit_summary({"kb": str(kb), "ok": counts["ok"], "warn": counts["warn"],
                        "fail": counts["fail"], "preflight": args.preflight,
                        "stop": stop, "rows": rows})
    return kblib.EXIT_STOP if stop else kblib.EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
