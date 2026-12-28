#!/usr/bin/env python3
"""
kblib.py — shared library for the kb-pipeline plugin (stdlib only).

Paths, configuration, work directories, the body hash, raw-path → library and
source-family mapping, manifest loading, JSON I/O and exit codes. Nothing here
talks to kb-graph or Neo4j: that is `kbapi.py`'s job, and `kbapi.py` is the only
module allowed to import `kbgraph` (docs/design.md §3).

Nothing graph-specific lives here (design §3 "What is configurable"): the library
names, the audiences, each library's family prefix and the Knowledge Base root
all come from configuration — kb-graph's own ``config/libraries.yaml`` and
``config/audiences.yaml`` (read-only), the plugin config, or the environment.
Status and stage categories come from the library manifests, read through
kbapi's ``get_contract`` (never from disk).

Raw paths are always Knowledge-Base-relative POSIX strings, e.g.
``kb/_raw/<library>/<folder>/2026-12-01 ACME call.md`` (design §1).
"""
import datetime
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path

# ------------------------------------------------------------------ constants

EXIT_OK = 0        # clean
EXIT_FAIL = 1      # violations, gate failures or errors (details in --out)
EXIT_STOP = 2      # stop: missing config, missing manifest, raw root not set
EXIT_VACUOUS = 3   # checked nothing; never a pass

KB_DIRNAME = "kb"
STATE_DIRNAME = "_state"
WORK_DIRNAME = "work"
CONFIG_NAME = "kb-pipeline.json"
RAW_PREFIX = "kb/_raw/"

ENV_KB_ROOT = "KBGRAPH_KB_ROOT"        # same variable kbgraph.config reads
# kb-pipeline's own root when an instance is configured (3.2.1): kbgraph derives its KB root
# from the instance and refuses a KBGRAPH_KB_ROOT that differs, so the value is moved here
# (kbgraph never reads it; a re-exec child and subprocesses inherit it).
ENV_PIPELINE_KB_ROOT = "KBPIPELINE_KB_ROOT"
ENV_KBGRAPH_ROOT = "KBGRAPH_ROOT"      # overrides config["kbgraph_root"]
ENV_CONFIG = "KBPIPELINE_CONFIG"       # explicit config file path (assumption A18)
ENV_ATLAS_DIR = "ATLAS_DIR"            # atlas checkout; renders ${ATLAS_DIR} in kbgraph_root / python
DEFAULT_ATLAS_DIR = "~/IdeaProjects/kb/atlas"
ENV_INSTANCE_DIR = "KB_INSTANCE_DIR"   # instance root; also the config's optional ``instance_dir``

CONFIG_REQUIRED = ("kbgraph_root", "python")
# ``mcp_server`` has no default: the name of the MCP server the graph is read through, or an
# ordered list of names (3.2.0; the preflight uses the first that answers), is REQUIRED
# wherever the graph is read (kb_paths.require_mcp_servers / require_mcp_server;
# references/mcp-preflight.md).
CONFIG_DEFAULTS = {
    "profile": "main",
    "test_profile": "test",
}

# kb/_raw/<library>/<rest>  ->  <family_prefix><rest> (design §6). A library's
# prefix comes from the plugin config ``libraries.<name>.family_prefix``; a
# library without one uses this default.
DEFAULT_FAMILY_PREFIX = "_raw/"

# kb-graph's own configuration, read-only, under <kbgraph_root>/config/.
KBGRAPH_CONFIG_DIR = "config"   # legacy checkout config: no longer read (instance only)
INSTANCE_SUBDIR = "instance"    # <instance_dir>/instance/{libraries,audiences}.yaml
LIBRARIES_YAML = "libraries.yaml"
AUDIENCES_YAML = "audiences.yaml"

# Same regex as kbgraph.parse.FM_RE and wikilib.FM_RE. Do not "improve" it:
# doc_id equality with kb-graph depends on it byte for byte.
FM_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?", re.S)


# --------------------------------------------------------------------- errors

class KblibError(RuntimeError):
    """Base for kblib errors."""

    exit_code = EXIT_FAIL


class ConfigMissing(KblibError):
    """The plugin config file does not exist. Callers exit EXIT_STOP."""

    exit_code = EXIT_STOP


class ConfigInvalid(KblibError):
    """The plugin config exists but is unreadable or lacks required keys. EXIT_STOP."""

    exit_code = EXIT_STOP


class ManifestMissing(KblibError):
    """A library manifest is missing or unreadable. Callers exit EXIT_STOP."""

    exit_code = EXIT_STOP


class KbRootMissing(ConfigMissing):
    """Neither ``KBGRAPH_KB_ROOT`` nor ``kb_root`` in ``KBPIPELINE_CONFIG`` is set. EXIT_STOP."""


class InstanceConflict(KblibError):
    """KB_INSTANCE_DIR and the config's instance_dir disagree. Callers exit EXIT_STOP."""

    exit_code = EXIT_STOP


class GraphSettingsMissing(KblibError):
    """Libraries or audiences cannot be read (no kb-graph config file and no plugin
    config stand-in, unreadable YAML, or PyYAML absent). Callers exit EXIT_STOP."""

    exit_code = EXIT_STOP


# ---------------------------------------------------------------- KB and state

def _explicit_config_file():
    p = os.environ.get(ENV_CONFIG)
    return Path(p).expanduser() if p else None


_KB_ROOT_PIN = None


def pin_kb_dir(kb):
    """Pin the Knowledge Base root for this process from a script's ``--kb <kb dir>``
    (the root is its parent). A pinned root wins over the environment, so a script
    run with ``--kb`` needs no exported ``KBGRAPH_KB_ROOT`` (an agent's shell has none).
    It also sets ``KBGRAPH_KB_ROOT`` in this process's environment, because kb-graph's
    own config reads that variable (``kbapi.connect``) and a re-exec child inherits it:
    the same as a per-command prefix, never exported to the caller's shell."""
    global _KB_ROOT_PIN
    _KB_ROOT_PIN = Path(kb).expanduser().resolve().parent if kb else None
    if _KB_ROOT_PIN is not None:
        if os.environ.get(ENV_INSTANCE_DIR):
            # an instance owns kbgraph's root: never hand kbgraph this one (3.2.1)
            os.environ[ENV_PIPELINE_KB_ROOT] = str(_KB_ROOT_PIN)
        else:
            os.environ[ENV_KB_ROOT] = str(_KB_ROOT_PIN)
    clear_settings_cache()


def release_kb_root_for_instance():
    """An instance is configured: take ``KBGRAPH_KB_ROOT`` out of this process's
    environment, so kbgraph (in process, after a re-exec, in a subprocess) derives its KB
    root from the instance's ``drive_root`` instead of refusing the mismatch. kb-pipeline's
    own root is kept as ``KBPIPELINE_KB_ROOT`` (``kb_root()`` reads it), so ``_state`` and
    ``_raw`` resolve as before. A value kb-pipeline did not set itself (``--kb``) gets a
    warning on stderr. Returns the moved value or None."""
    val = os.environ.pop(ENV_KB_ROOT, None)
    if not val:
        return None
    os.environ.setdefault(ENV_PIPELINE_KB_ROOT, val)
    if _KB_ROOT_PIN is None or str(_KB_ROOT_PIN) != val:
        print(f"kb-pipeline: warning: {ENV_KB_ROOT}={val} removed from the environment for "
              f"kbgraph: {ENV_INSTANCE_DIR}={os.environ.get(ENV_INSTANCE_DIR)} sets the "
              "graph's KB root; kb-pipeline keeps it as its own root "
              f"({ENV_PIPELINE_KB_ROOT})", file=sys.stderr)
    clear_settings_cache()
    return val


def pin_kb_from_argv(argv=None):
    """Apply ``--kb <dir>`` / ``--kb=<dir>`` from argv before a parser that reads the
    libraries is built. Returns the pinned root or None."""
    argv = sys.argv[1:] if argv is None else argv
    for i, a in enumerate(argv):
        if a == "--kb" and i + 1 < len(argv):
            pin_kb_dir(argv[i + 1])
            return _KB_ROOT_PIN
        if a.startswith("--kb="):
            pin_kb_dir(a.split("=", 1)[1])
            return _KB_ROOT_PIN
    return None


def kb_dir_of_work(work):
    """The kb dir a work dir lives in (the ancestor that holds ``_state/work``), or
    None when ``work`` is not under ``<kb>/_state/work/``."""
    if not work:
        return None
    w = Path(work).expanduser().resolve()
    for anc in w.parents:
        if anc.name == WORK_DIRNAME and anc.parent.name == STATE_DIRNAME:
            return anc.parent.parent
    return None


def pin_kb_from_work(work):
    """Pin the Knowledge Base root from ``--work <kb>/_state/work/<id>`` (learning #51:
    a script whose kb dir is derived from ``--work`` must not depend on an exported
    ``KBGRAPH_KB_ROOT``). A root already pinned by ``--kb`` wins and is left alone.
    Returns the kb dir derived from ``work``, or None when ``work`` is not under
    ``<kb>/_state/work/`` (then nothing is pinned)."""
    kb = kb_dir_of_work(work)
    if kb is not None and _KB_ROOT_PIN is None:
        pin_kb_dir(kb)
    return kb


def kb_root():
    """The Knowledge Base root.

    Order: a root pinned by ``--kb`` (:func:`pin_kb_dir`); env ``KBGRAPH_KB_ROOT``, or
    ``KBPIPELINE_KB_ROOT`` where an instance took it over (:func:`release_kb_root_for_instance`); else ``kb_root`` in the config file named by
    env ``KBPIPELINE_CONFIG`` (the regular config lives *inside* the KB root, so
    it cannot name the root itself — assumption A18). There is no default: with
    neither, KbRootMissing (exit 2). kb-doctor detects a candidate and asks.
    """
    if _KB_ROOT_PIN is not None:
        return _KB_ROOT_PIN
    env = os.environ.get(ENV_KB_ROOT) or os.environ.get(ENV_PIPELINE_KB_ROOT)
    if env:
        return Path(env).expanduser()
    explicit = _explicit_config_file()
    if explicit is not None and explicit.is_file():
        try:
            data = json.loads(explicit.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if isinstance(data, dict) and data.get("kb_root"):
            return Path(data["kb_root"]).expanduser()
    raise KbRootMissing(
        f"Knowledge Base root not set: export {ENV_KB_ROOT}=<Knowledge Base folder>, or "
        f"set kb_root in the file {ENV_CONFIG} names; run kb-doctor")


def kb_dir():
    """``<root>/kb``: the raw root and the plugin's state live under it."""
    return kb_root() / KB_DIRNAME


def state_dir():
    return kb_dir() / STATE_DIRNAME


def config_path():
    """``KBPIPELINE_CONFIG`` if set, else ``<kb>/_state/kb-pipeline.json``."""
    explicit = _explicit_config_file()
    return explicit if explicit is not None else state_dir() / CONFIG_NAME


def atlas_dir():
    """The atlas checkout: env ``ATLAS_DIR``, else ``~/IdeaProjects/kb/atlas``."""
    return str(Path(os.environ.get(ENV_ATLAS_DIR) or DEFAULT_ATLAS_DIR).expanduser())


def render_atlas_dir(value):
    """Replace ``${ATLAS_DIR}`` in a config path value (``kbgraph_root``, ``python``)."""
    if isinstance(value, str) and "${ATLAS_DIR}" in value:
        return value.replace("${ATLAS_DIR}", atlas_dir())
    return value


def _norm_instance(val):
    return str(Path(render_atlas_dir(str(val))).expanduser())


def instance_dir(config=None):
    """The instance root: env ``KB_INSTANCE_DIR``, else the config's ``instance_dir``
    (``~`` and ``${ATLAS_DIR}`` rendered), else None. When both are set and differ after
    realpath, raises InstanceConflict (exit 2) naming both: a stale shell variable must
    not silently point the pipeline at another knowledge base."""
    env = os.environ.get(ENV_INSTANCE_DIR)
    cfgv = (config or {}).get("instance_dir")
    if env and cfgv:
        e, c = _norm_instance(env), _norm_instance(cfgv)
        if os.path.realpath(e) != os.path.realpath(c):
            raise InstanceConflict(
                f"{ENV_INSTANCE_DIR}={e} (environment) and instance_dir={c} (kb-pipeline "
                "config) name different instances; unset the environment variable or fix "
                "instance_dir in kb-pipeline.json")
        return e
    val = env or cfgv
    if not val:
        return None
    return _norm_instance(val)


def load_config(path=None):
    """Read and check the plugin config (design §3).

    Raises ConfigMissing (exit 2) when the file is absent and ConfigInvalid
    (exit 2) when it is not a JSON object or lacks ``kbgraph_root`` / ``python``.
    Optional keys get their defaults; ``backend`` is optional (A18).
    """
    p = Path(path) if path else config_path()
    if not p.is_file():
        raise ConfigMissing(
            f"kb-pipeline config not found at {p}; run kb-doctor to create it")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ConfigInvalid(f"cannot read kb-pipeline config {p}: {e}") from e
    if not isinstance(data, dict):
        raise ConfigInvalid(f"kb-pipeline config {p} is not a JSON object")
    missing = [k for k in CONFIG_REQUIRED if not data.get(k)]
    if missing:
        raise ConfigInvalid(f"kb-pipeline config {p} lacks {', '.join(missing)}")
    out = dict(CONFIG_DEFAULTS)
    out.update(data)
    for key in ("kbgraph_root", "python"):
        out[key] = render_atlas_dir(out[key])
    return out


def kbgraph_root(config=None):
    """kb-graph checkout: env ``KBGRAPH_ROOT``, else the config's ``kbgraph_root``.

    With neither, ConfigMissing/ConfigInvalid propagate (exit 2).
    """
    env = os.environ.get(ENV_KBGRAPH_ROOT)
    if env:
        return Path(env).expanduser()
    cfg = config if config is not None else load_config()
    return Path(render_atlas_dir(cfg["kbgraph_root"])).expanduser()


def ensure_state_scaffold():
    """Create ``<kb>/_state/`` and ``<kb>/_state/work/``. Returns the state dir."""
    sd = state_dir()
    (sd / WORK_DIRNAME).mkdir(parents=True, exist_ok=True)
    return sd


_BATCH_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def work_dir(batch_id, create=True):
    """``<kb>/_state/work/<batch_id>/`` (never /tmp, never a vault)."""
    if not isinstance(batch_id, str) or not _BATCH_ID_RE.match(batch_id) or ".." in batch_id:
        raise KblibError(f"bad batch id {batch_id!r}")
    d = state_dir() / WORK_DIRNAME / batch_id
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


# ------------------------------------------------------------------ body hash

def split_frontmatter(text):
    """Return ``(frontmatter_text_or_None, body)``; same as kbgraph.parse."""
    m = FM_RE.match(text)
    if not m:
        return None, text
    return m.group(1), text[m.end():]


def body_sha256(text):
    """``doc_id``: sha256 of the body after frontmatter, ``.strip()``-ed, UTF-8.

    Takes the note TEXT (not a path), exactly like ``kbgraph.parse.body_sha256``.
    """
    _, body = split_frontmatter(text)
    return hashlib.sha256(body.strip().encode("utf-8")).hexdigest()


def read_text(path):
    """Read a note as wikilib.read_text does: UTF-8, errors replaced, universal
    newlines (CRLF → LF before hashing). The ledger hashes kb-graph imports were
    made this way; kb-graph's own file reader is not written yet (assumption A19).
    """
    return Path(path).read_text(encoding="utf-8", errors="replace")


def file_body_sha256(path):
    return body_sha256(read_text(path))


# --------------------------------------------------------- libraries, families

def _posix(raw_path):
    return str(raw_path).replace("\\", "/") if raw_path is not None else ""


def library_of(raw_path, libraries=None):
    """``kb/_raw/<library>/<rest>`` → library; anything else → None.

    ``libraries`` defaults to the graph's configured names (:func:`libraries`).
    """
    p = _posix(raw_path)
    if not p.startswith(RAW_PREFIX):
        return None
    lib, sep, rest = p[len(RAW_PREFIX):].partition("/")
    if not (sep and rest):
        return None
    known = libraries if libraries is not None else _configured_libraries()
    return lib if lib in known else None


def family_path(raw_path, libraries=None):
    """Map a new raw path into its manifest's vault-style prefix (design §6).

    ``kb/_raw/<library>/<rest>`` → ``<family_prefix(library)><rest>``. The prefix is
    the plugin config's ``libraries.<library>.family_prefix``, else ``_raw/``.
    Other paths → None.
    """
    lib = library_of(raw_path, libraries)
    if lib is None:
        return None
    rest = _posix(raw_path)[len(RAW_PREFIX) + len(lib) + 1:]
    return family_prefix(lib) + rest


def source_family(manifest, raw_path):
    """Longest ``source_families`` key that is the family path or a folder prefix of it."""
    fp = family_path(raw_path)
    if fp is None or not isinstance(manifest, dict):
        return None
    best = None
    for key in (manifest.get("source_families") or {}):
        k = key.rstrip("/")
        if fp == k or fp.startswith(k + "/"):
            if best is None or len(k) > len(best.rstrip("/")):
                best = key
    return best


DEFAULT_CAPTURE_FOLDER = "Cowork Sessions"


def capture_target(config=None):
    """Where kb-capture writes a session note, from configuration only.

    Plugin config ``capture: {library, folder}``; ``folder`` defaults to
    ``Cowork Sessions``. Without ``library``, the one library whose manifest has
    a ``source_families`` key ending in ``/<folder>`` is used; none or several
    → KblibError (exit 2), never a guess. The chosen library's manifest must
    declare that family. Returns ``{library, folder, out_root, raw_prefix, family}``
    where ``out_root`` is relative to the kb dir (``_raw/<library>/<folder>``).
    ``kb_paths.capture_target()`` adds where that is on disk.
    """
    if config is None:
        try:
            config = load_config()
        except KblibError:
            config = {}
    cap = (config or {}).get("capture") or {}
    folder = (cap.get("folder") or DEFAULT_CAPTURE_FOLDER).strip("/")

    def family_key(lib):
        m = load_manifest(lib, config or None)
        for key in (m.get("source_families") or {}):
            if key.rstrip("/").split("/")[-1] == folder:
                return key
        return None

    lib = cap.get("library")
    if lib:
        key = family_key(lib)
        if key is None:
            raise KblibError(f"library {lib!r} has no source family for {folder!r} in its "
                             f"manifest; add one (see references/session-source-rules.md)")
    else:
        found = [(l, k) for l in libraries(config or None) for k in [family_key(l)] if k]
        if len(found) != 1:
            names = [l for l, _ in found]
            raise KblibError(f"set capture.library in the kb-pipeline config: "
                             f"{'no library' if not found else 'libraries ' + str(names)} "
                             f"declare a {folder!r} source family")
        lib, key = found[0]
    out_root = f"_raw/{lib}/{folder}"
    return {"library": lib, "folder": folder, "out_root": out_root,
            "raw_prefix": f"{RAW_PREFIX}{lib}/{folder}/", "family": key}


def contract_source(config=None):
    """kb-graph's own contract reader (``kbapi.KbgraphContract``) when the kbgraph
    backend is importable in this process, else None. With a source, libraries and
    audiences come from kb-graph's package (API v1 §5); without one from kb-graph's
    config files or the plugin config. Contract parts never come from disk: see
    :func:`load_manifest`."""
    import kbapi   # late: kbapi imports kblib
    return kbapi.contract_source(config)


def load_manifest(library, config=None, client=None):
    """A library's compiled contract manifest (a dict, read-only):
    ``get_contract(library, "manifest")`` on ``client``, or, with none, on
    ``kbapi.contract_reader(config)`` (kb-graph's get_contract on the kbgraph
    backend; the fake's fixtures). Raises ManifestMissing (exit 2) for an unknown
    library or a manifest the server does not serve.
    """
    import kbapi   # late: kbapi imports kblib
    known = libraries(config)
    if library not in known:
        raise ManifestMissing(f"unknown library {library!r}; expected one of {list(known)}")
    if client is None:
        client = kbapi.contract_reader(config)
    try:
        data = client.get_contract(library, "manifest")
    except kbapi.KbapiError as e:
        raise ManifestMissing(f"no contract manifest for {library!r}: {e}") from e
    if not isinstance(data, dict):
        raise ManifestMissing(f"kb-graph returned no contract manifest for {library!r}")
    return data


def isolated_libraries(config=None, client=None, manifests=None):
    """The libraries whose manifest sets ``edge_rules.isolated: true``: such a library links
    to no other library and shares no Entity with one. ``manifests`` ({library: manifest}),
    when given, is used as read; else each manifest is loaded. A library whose manifest
    cannot be read counts as not isolated (the write layer still refuses a link)."""
    out = set()
    for lib in libraries(config):
        if manifests is not None:
            m = manifests.get(lib)
        else:
            try:
                m = load_manifest(lib, config, client=client)
            except Exception:
                m = None
        rules = (m or {}).get("edge_rules")
        if isinstance(rules, dict) and rules.get("isolated") is True:
            out.add(lib)
    return out


def scope_alias_rows(rows, library, isolated):
    """The alias-table rows a name of ``library`` may match. An isolated library sees only
    Entities with a facet in it, and only those facets; every other library sees no facet of
    an isolated one (an Entity left with none is dropped). No isolated library: ``rows``."""
    if not isolated:
        return rows
    out = []
    for r in rows:
        facets = [f for f in r.get("facets") or [] if isinstance(f, dict)]
        libs = lambda f: [f["library"]] if f.get("library") else list(f.get("libraries") or [])
        if library in isolated:
            keep = [f for f in facets if libs(f) == [library]]
        else:
            keep = [f for f in facets if not set(libs(f)) & set(isolated)]
        if keep or (not facets and library not in isolated):
            out.append(dict(r, facets=keep))
    return out


# ------------------------------------------------- graph settings (configured)
#
# Library names and audiences come from kb-graph's config/libraries.yaml and
# config/audiences.yaml (read-only). The plugin config's ``libraries`` and
# ``audiences`` keys stand in for a graph that has no such files; its
# ``libraries.<name>.family_prefix`` entries apply either way. Results are cached
# per process, keyed on the paths and modification times they were read from.

_SETTINGS_CACHE = {}


def _soft_config():
    """The plugin config as a dict, or ``{}`` when it (or the KB root) is absent.

    A malformed config still raises ConfigInvalid.
    """
    try:
        return load_config()
    except ConfigInvalid:
        raise
    except ConfigMissing:
        return {}


def _soft_config_file():
    try:
        return config_path()
    except ConfigMissing:
        return None


def _mtime(p):
    try:
        return Path(p).stat().st_mtime_ns
    except (OSError, TypeError):
        return None


def _soft_kbgraph_root(config):
    env = os.environ.get(ENV_KBGRAPH_ROOT)
    if env:
        return Path(env).expanduser()
    if config and config.get("kbgraph_root"):
        return Path(render_atlas_dir(config["kbgraph_root"])).expanduser()
    return None


def load_yaml(path):
    """Read a YAML file with PyYAML, imported lazily. GraphSettingsMissing (exit 2)
    when PyYAML is absent or the file is unreadable."""
    try:
        import yaml  # optional dependency, only for kb-graph's config files
    except ImportError as e:
        raise GraphSettingsMissing(
            f"PyYAML is needed to read {path} but is not installed for {sys.executable}; "
            "install it (python3 -m pip install pyyaml), or put `libraries` and "
            "`audiences` in the kb-pipeline config") from e
    try:
        with open(path, encoding="utf-8") as f:
            return yaml.safe_load(f)
    except (OSError, yaml.YAMLError) as e:
        raise GraphSettingsMissing(f"cannot read {path}: {e}") from e


def _norm_prefix(prefix):
    p = _posix(prefix).strip()
    if not p:
        return DEFAULT_FAMILY_PREFIX
    return p if p.endswith("/") else p + "/"


def graph_settings(config=None):
    """Everything graph-specific the plugin reads, as one dict (cached per process).

    ``{"libraries": (name, ...), "library_info": {name: {...}}, "restrictiveness":
    [...], "audiences": {name: {"libraries": (...), "can_write": bool}},
    "family_prefix": {name: str}, "vaults": {...}, "sources": {...}}``.

    Libraries: ``<instance_dir>/instance/libraries.yaml`` when an instance is configured
    (missing file: error), else the
    plugin config's ``libraries`` keys (in order). Audiences: ``audiences.yaml``,
    else the plugin config's ``audiences``. ``kbgraph_root`` is env
    ``KBGRAPH_ROOT``, then the plugin config (as for :func:`load_manifest`).
    Raises GraphSettingsMissing (exit 2) when a list cannot be found or is malformed.
    """
    cfg = config if config is not None else _soft_config()
    src = contract_source(cfg)
    if src is not None:
        return _settings_from_source(src, cfg)
    cfg_file = _soft_config_file() if config is None else None
    inst = instance_dir(cfg)
    if inst:
        # An instance is configured: its files, never the checkout's (work) config.
        root = Path(inst)
        lib_yaml = root / INSTANCE_SUBDIR / LIBRARIES_YAML
        aud_yaml = root / INSTANCE_SUBDIR / AUDIENCES_YAML
        for f in (lib_yaml, aud_yaml):
            if not f.is_file():
                raise GraphSettingsMissing(
                    f"{f} not found: the instance {inst} must hold {INSTANCE_SUBDIR}/"
                    f"{LIBRARIES_YAML} and {AUDIENCES_YAML} (the checkout's config/ is "
                    "never used when an instance is configured)")
    else:
        root = lib_yaml = aud_yaml = None
    key = (str(root), str(cfg_file), _mtime(cfg_file), _mtime(lib_yaml), _mtime(aud_yaml),
           json.dumps({k: cfg.get(k) for k in ("libraries", "audiences")}, sort_keys=True,
                      default=str))
    if key in _SETTINGS_CACHE:
        return _SETTINGS_CACHE[key]

    cfg_libs = cfg.get("libraries") if isinstance(cfg.get("libraries"), dict) else {}
    sources = {}
    if lib_yaml is not None and lib_yaml.is_file():
        data = load_yaml(lib_yaml) or {}
        libs = data.get("libraries") if isinstance(data, dict) else None
        if not isinstance(libs, dict) or not libs:
            raise GraphSettingsMissing(f"{lib_yaml} has no `libraries` mapping")
        order = [str(k) for k in libs]
        info = {str(k): dict(v or {}) for k, v in libs.items()}
        restrict = [str(x) for x in (data.get("restrictiveness") or [])]
        vaults = data.get("vaults") if isinstance(data.get("vaults"), dict) else {}
        sources["libraries"] = str(lib_yaml)
    elif cfg_libs:
        order = [str(k) for k in cfg_libs]
        info = {str(k): dict(v or {}) for k, v in cfg_libs.items()}
        restrict, vaults = [], {}
        sources["libraries"] = "plugin config"
    else:
        raise GraphSettingsMissing(
            "library list not found: no instance configured (set instance_dir in the "
            f"kb-pipeline config or {ENV_INSTANCE_DIR}) and no `libraries` key in the "
            "kb-pipeline config; the kb-graph checkout's config/ is not read; run kb-doctor")

    cfg_auds = cfg.get("audiences") if isinstance(cfg.get("audiences"), dict) else None
    if aud_yaml is not None and aud_yaml.is_file():
        data = load_yaml(aud_yaml) or {}
        raw_auds = data.get("audiences") if isinstance(data, dict) else None
        if not isinstance(raw_auds, dict) or not raw_auds:
            raise GraphSettingsMissing(f"{aud_yaml} has no `audiences` mapping")
        sources["audiences"] = str(aud_yaml)
    elif cfg_auds:
        raw_auds = cfg_auds
        sources["audiences"] = "plugin config"
    else:
        raise GraphSettingsMissing(
            "audience list not found: no instance configured (set instance_dir in the "
            f"kb-pipeline config or {ENV_INSTANCE_DIR}) and no `audiences` key in the "
            "kb-pipeline config; the kb-graph checkout's config/ is not read; run kb-doctor")
    auds = {}
    for name, a in raw_auds.items():
        if not isinstance(a, dict) or not isinstance(a.get("libraries"), (list, tuple)):
            raise GraphSettingsMissing(f"audience {name!r} needs a `libraries` list")
        libs = tuple(str(x) for x in a["libraries"])
        unknown = [x for x in libs if x not in order]
        if unknown:
            raise GraphSettingsMissing(
                f"audience {name!r} names unknown libraries {unknown}; known: {order}")
        auds[str(name)] = {"libraries": libs, "can_write": bool(a.get("can_write"))}

    prefixes = {}
    for lib in order:
        entry = cfg_libs.get(lib) if isinstance(cfg_libs.get(lib), dict) else {}
        prefixes[lib] = _norm_prefix(entry.get("family_prefix") or DEFAULT_FAMILY_PREFIX)

    out = {"libraries": tuple(order), "library_info": info, "restrictiveness": restrict,
           "audiences": auds, "family_prefix": prefixes, "vaults": vaults,
           "sources": sources}
    _SETTINGS_CACHE[key] = out
    return out


def _settings_from_source(src, cfg):
    """graph_settings() from kb-graph's package (``kbapi.KbgraphContract``)."""
    key = ("kbgraph", str(src.root), json.dumps(cfg.get("libraries"), sort_keys=True,
                                                default=str))
    if key in _SETTINGS_CACHE:
        return _SETTINGS_CACHE[key]
    st = src.settings()
    order = list(st["libraries"])
    cfg_libs = cfg.get("libraries") if isinstance(cfg.get("libraries"), dict) else {}
    prefixes = {}
    for lib in order:
        entry = cfg_libs.get(lib) if isinstance(cfg_libs.get(lib), dict) else {}
        prefixes[lib] = _norm_prefix(entry.get("family_prefix") or DEFAULT_FAMILY_PREFIX)
    for name, a in st["audiences"].items():
        unknown = [x for x in a["libraries"] if x not in order]
        if unknown:
            raise GraphSettingsMissing(
                f"audience {name!r} names unknown libraries {unknown}; known: {order}")
    out = {"libraries": tuple(order), "library_info": st["library_info"],
           "restrictiveness": st["restrictiveness"], "audiences": st["audiences"],
           "family_prefix": prefixes, "vaults": st["vaults"],
           "sources": {"libraries": "kb-graph (kbgraph.libraries)",
                       "audiences": "kb-graph (kbgraph.scope)",
                       "contract": "kb-graph (kbgraph.contract)"}}
    _SETTINGS_CACHE[key] = out
    return out


def clear_settings_cache():
    _SETTINGS_CACHE.clear()


def libraries(config=None):
    """The graph's library names, in configured order (GraphSettingsMissing → exit 2)."""
    return graph_settings(config)["libraries"]


_configured_libraries = libraries


def audiences(config=None):
    """``{audience: {"libraries": (...), "can_write": bool}}`` (GraphSettingsMissing → exit 2)."""
    return graph_settings(config)["audiences"]


def writer_audience(auds=None):
    """The audience writes and default reads run as: the one that can write and
    sees the most libraries (first in configured order on a tie); with no writing
    audience, the first one. ``auds`` defaults to :func:`audiences`."""
    auds = auds if auds is not None else audiences()
    if not auds:
        raise GraphSettingsMissing("no audiences configured")
    writers = [n for n, a in auds.items() if a.get("can_write")]
    if not writers:
        return next(iter(auds))
    return max(writers, key=lambda n: len(auds[n].get("libraries") or ()))


def family_prefix(library, config=None):
    """The library's family prefix: ``libraries.<library>.family_prefix`` in the plugin
    config, else ``_raw/``. Always ends with ``/``."""
    return graph_settings(config)["family_prefix"].get(library, DEFAULT_FAMILY_PREFIX)


def library_choices():
    """``libraries()`` for argparse ``choices=``, or None when they cannot be read
    yet (the script then stops with exit 2 when it needs them)."""
    try:
        return list(libraries())
    except KblibError:
        return None


def common_folder_prefix(folders):
    """Longest common prefix of the PARENT folders of ``folders``, ending in ``/``
    (``""`` when there is none). ``["_raw/a/x", "_raw/a/y"]`` → ``"_raw/a/"``.

    Parents, not the folders themselves: a raw note lands at
    ``kb/_raw/<library>/<folder name>/...``, so the prefix stops above the folder
    names (a library with one raw folder still gets that folder's parent)."""
    parents = [_posix(f).strip("/").split("/")[:-1] for f in folders
               if _posix(f).strip("/")]
    if not parents:
        return ""
    common = parents[0]
    for p in parents[1:]:
        n = 0
        while n < len(common) and n < len(p) and common[n] == p[n]:
            n += 1
        common = common[:n]
    return "/".join(common) + "/" if common else ""


def suggested_family_prefixes(config=None):
    """``{library: prefix}`` derived from libraries.yaml ``vaults.*.raw_folders``:
    the common folder prefix of each library's raw folders. kb-doctor shows these
    in its first-run config proposal; nothing reads them at run time."""
    folders = {}
    for v in (graph_settings(config).get("vaults") or {}).values():
        if not isinstance(v, dict):
            continue
        for folder, lib in (v.get("raw_folders") or {}).items():
            folders.setdefault(str(lib), []).append(str(folder))
    out = {}
    for lib, fs in folders.items():
        pre = common_folder_prefix(fs)
        if pre:
            out[lib] = pre
    return out


# ------------------------------------------------- manifest-driven categories
# ``manifest``: one already read; else ``load_manifest`` (get_contract on
# ``client``, or on kbapi.contract_reader when the caller holds none).

def status_categories(library, manifest=None, client=None):
    """Categories that carry a status in ``library``: the keys of its manifest's
    ``enums.status`` (empty when the manifest defines none)."""
    m = manifest if manifest is not None else load_manifest(library, client=client)
    st = ((m.get("enums") or {}).get("status")) if isinstance(m, dict) else None
    if isinstance(st, (dict, list, tuple)):
        return frozenset(str(k) for k in st)
    return frozenset()


def stage_categories(library, manifest=None, client=None):
    """Categories that carry stages (and a track) in ``library``: only where the
    manifest has a ``stages_rule``; its ``categories``, else the keys of
    ``enums.track``."""
    m = manifest if manifest is not None else load_manifest(library, client=client)
    if not isinstance(m, dict) or not isinstance(m.get("stages_rule"), dict):
        return frozenset()
    cats = m["stages_rule"].get("categories") or ((m.get("enums") or {}).get("track") or {})
    return frozenset(str(c) for c in cats)


def stale_categories(library, manifest=None, client=None):
    """Categories that may carry ``stale``: the manifest's ``stale_rule.categories``."""
    m = manifest if manifest is not None else load_manifest(library, client=client)
    if not isinstance(m, dict) or not isinstance(m.get("stale_rule"), dict):
        return frozenset()
    return frozenset(str(c) for c in (m["stale_rule"].get("categories") or ()))


def forbidden_fields(library, manifest=None, client=None):
    """The manifest's ``forbidden_fields``: fields the library refuses on an atom."""
    m = manifest if manifest is not None else load_manifest(library, client=client)
    if not isinstance(m, dict):
        return frozenset()
    return frozenset(str(f) for f in (m.get("forbidden_fields") or ()))


# ------------------------------------------------------------------- JSON I/O

def read_json(path, default=None):
    """Load JSON; return ``default`` when the file is absent."""
    p = Path(path)
    if not p.exists():
        return default
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def write_json(path, data):
    """Atomic JSON write (temp file + fsync + rename) in the target's directory."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return p


def read_jsonl(path):
    p = Path(path)
    if not p.exists():
        return []
    out = []
    with open(p, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def append_jsonl(path, row):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


# ---------------------------------------------------------- registration log
# kb_register.py appends one row per Document it registers. kb-graph API v1
# cannot list a library's Documents or every Document at one raw path (request
# R2 in kb-graph/docs/api-requests.md); kb_detect.py reads this log for those.

REGISTRATIONS_NAME = "registrations.jsonl"


def registrations_path(kb):
    """``<kb>/_state/registrations.jsonl``."""
    return Path(kb) / STATE_DIRNAME / REGISTRATIONS_NAME


def read_registrations(kb):
    """Rows ``{raw_path, doc_id, library, previous_doc_id, write_batch_id, at}``,
    oldest first; unreadable lines are skipped."""
    p = registrations_path(kb)
    if not p.exists():
        return []
    out = []
    with open(p, encoding="utf-8") as f:
        for line in f:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("raw_path") and row.get("doc_id"):
                out.append(row)
    return out


def append_registration(kb, row):
    append_jsonl(registrations_path(kb), row)


def split_ids(values):
    """Item ids from a CLI list (``nargs="+"``) or one string: each value is split on
    commas and stripped, empties dropped, order kept, duplicates dropped. So
    ``i007 i022``, ``i007,i022`` and ``i007, i022`` all give ``["i007", "i022"]``."""
    if values is None:
        return []
    if isinstance(values, str):
        values = [values]
    out = []
    for v in values:
        for part in str(v).split(","):
            part = part.strip()
            if part and part not in out:
                out.append(part)
    return out


def emit_summary(summary, stream=None):
    """Print the one-line JSON summary every script ends with (design §4)."""
    stream = stream or sys.stdout
    stream.write(json.dumps(summary, ensure_ascii=False, sort_keys=True) + "\n")
    stream.flush()


def stops_on_config_error(main):
    """Decorate a script's ``main``: a KblibError that escapes it (KB root not set,
    config missing, libraries or audiences unreadable) becomes the one-line JSON
    summary ``{"error", "exit"}`` and its exit code (2 for configuration), never a
    traceback."""
    import functools

    @functools.wraps(main)
    def wrapper(*args, **kwargs):
        global _KB_ROOT_PIN
        argv = args[0] if args else kwargs.get("argv")
        saved = (_KB_ROOT_PIN, os.environ.get(ENV_KB_ROOT), os.environ.get(ENV_PIPELINE_KB_ROOT))
        pin_kb_from_argv(argv)            # --kb pins the root for every script (pilot D1, D5)
        try:
            return main(*args, **kwargs)
        except KblibError as e:
            emit_summary({"error": str(e), "exit": e.exit_code})
            return e.exit_code
        finally:                          # in-process callers (tests) get their state back
            _KB_ROOT_PIN = saved[0]
            for key, val in ((ENV_KB_ROOT, saved[1]), (ENV_PIPELINE_KB_ROOT, saved[2])):
                if val is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = val
            clear_settings_cache()
    return wrapper


def stops_on_any_error(main):
    """``stops_on_config_error`` for a script whose exit 1 is a normal result (notes held,
    parts written, problems listed). Python also exits 1 on an uncaught exception, so a
    caller would take a crash for that result: here every error ends as EXIT_STOP, with
    its one-line summary, and the traceback of an unexpected one on stderr."""
    import functools
    import traceback

    def stop(e):
        if not isinstance(e, KblibError):
            traceback.print_exc()
        emit_summary({"error": f"{type(e).__name__}: {e}", "exit": EXIT_STOP})
        return EXIT_STOP

    @functools.wraps(main)
    def inner(*args, **kwargs):
        try:
            return main(*args, **kwargs)
        except Exception as e:
            return stop(e)

    guarded = stops_on_config_error(inner)

    @functools.wraps(main)
    def wrapper(*args, **kwargs):
        try:
            return guarded(*args, **kwargs)
        except Exception as e:                # before main: the KB root of --kb
            return stop(e)
    return wrapper


# ---------------------------------------------------------------------- time

def now_iso():
    """Local time with offset, second precision (wikilib's format)."""
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def today():
    return datetime.date.today().isoformat()
