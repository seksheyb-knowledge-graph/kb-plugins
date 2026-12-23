#!/usr/bin/env python3
"""
tika_to_md.py

Producer-Consumer Queue Multi-Threaded Extractor for Obsidian with:
- Producer thread queueing file items into a thread-safe queue.Queue
- Consumer Worker Threads processing items asynchronously from the queue
- Thread-safe real-time streaming logging & instant per-file disk writes
- Two independent ingestion modes (see DIRECTORIES / SYNC_DIRECTORIES below)
"""

import argparse
import datetime
import glob
import hashlib
import json
import logging
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import media_extract as M  # noqa: E402

# ==============================================================================
# DEFAULT CONFIGURATION
#
# There are TWO independent sets of input/output directory pairs:
#
#   DIRECTORIES       "legacy" / append-only mode.
#                     A source file is extracted ONLY if no note exists yet.
#                     Existing notes are never re-read and never overwritten.
#                     This is the original behaviour of this script.
#
#   SYNC_DIRECTORIES  "sync" / diff mode.
#                     A source file is (re-)extracted whenever its CONTENT has
#                     actually changed since the last run, so existing notes are
#                     kept up to date with the source documents.
#
# Change detection for sync mode is two-stage, to stay cheap on OneDrive:
#   1. size + mtime are compared against the recorded baseline. If both match,
#      the file is not even opened.
#   2. Only if they differ is a sha256 computed. If the hash still matches the
#      baseline the file is NOT re-extracted (OneDrive rewrites mtimes on sync,
#      which would otherwise cause constant pointless re-extraction).
#
# Baselines live in STATE_FILE, so existing note frontmatter is left untouched.
# ==============================================================================

# Directory pairs are NOT hard-coded in this vendored copy (kb-pipeline plugin).
# They come from <vault>/_state/extract-pairs.json via --vault, or from -i/-o.
#   extract-pairs.json: {"legacy": [{"input_dir": ..., "output_dir": ...}],
#                        "sync":   [{"input_dir": ..., "output_dir": ...}],
#                        "qmd_collection": "<name>"}
DIRECTORIES = []

SYNC_DIRECTORIES = []

OVERWRITE = False     # Set to True to re-process everything, ignoring all change detection
NUM_THREADS = 4       # Consumer worker threads (prevents Tika server lockups)
LOG_FILE = "tika_extraction.log"
STATE_FILE = "sync_state.json"   # Change-detection baselines for SYNC_DIRECTORIES
# ==============================================================================

DEFAULT_JAVA_PATHS = [
    "/opt/homebrew/opt/openjdk/bin/java",
    "/opt/homebrew/opt/openjdk@21/bin/java",
    "/usr/local/opt/openjdk/bin/java",
    "/usr/bin/java",
]

DEFAULT_TIKA_JAR_GLOBS = [
    "/opt/homebrew/Cellar/tika/*/libexec/tika-app-*.jar",
    "/opt/homebrew/share/tika/tika-app-*.jar",
    "/usr/local/share/tika/tika-app-*.jar",
    "~/tika-app-*.jar",
]

IGNORE_DIRS = {".git", ".svn", ".hg", "__pycache__", ".obsidian", ".DS_Store"}
IGNORE_FILES = {".DS_Store", "desktop.ini", "thumbs.db"}

# Allowed document formats that Tika can convert for Knowledge Graph usage
SUPPORTED_EXTENSIONS = {
    # Documents & Text
    ".pdf", ".doc", ".docx", ".rtf", ".odt", ".txt", ".pages", ".epub", ".markdown", ".md",
    ".html", ".htm",
    # Presentations
    ".ppt", ".pptx", ".odp", ".key",
    # Spreadsheets
    ".xls", ".xlsx", ".xlsb", ".ods", ".numbers", ".csv", ".tsv",
    # Emails & Messaging
    ".eml", ".msg"
}
# Videos (transcribed locally) and images (index-only notes) are handled by
# media_extract.py — see M.VIDEO_EXTENSIONS / M.IMAGE_EXTENSIONS. Anything else
# (zip, OneDrive conflict copies like "x.docx-MacBook Pro (4)") stays skipped.

# Tika OCR is OFF unless --ocr is passed. Installing tesseract would otherwise let
# Tika start OCR-ing images on its own, so it is switched off explicitly.
TIKA_NO_OCR_HEADERS = {"X-Tika-PDFOcrStrategy": "no_ocr", "X-Tika-OCRskipOcr": "true"}
TIKA_OCR_HEADERS = {"X-Tika-PDFOcrStrategy": "ocr_only", "X-Tika-OCRskipOcr": "false",
                    "X-Tika-OCRlanguage": "eng"}
OCR_RETRY_EXTENSIONS = {".pdf", ".pptx", ".ppt", ".docx", ".doc", ".odp", ".odt", ".key", ".pages"}
OCR_TIMEOUT = 900
TIKA_NO_OCR_CONFIG = """<?xml version="1.0" encoding="UTF-8"?>
<properties><parsers><parser class="org.apache.tika.parser.DefaultParser">
<parser-exclude class="org.apache.tika.parser.ocr.TesseractOCRParser"/>
</parser></parsers></properties>
"""

TIKA_SERVER_URL = "http://127.0.0.1:9998"

UF_DATALESS = 0x40000000
CLOUD_LOG_FILE = "skipped_onedrive_placeholders.log"
INCOMPATIBLE_LOG_FILE = "skipped_incompatible_files.log"
FAILED_LOG_FILE = "failed_extractions.log"

HASH_CHUNK = 1024 * 1024
STATE_FLUSH_EVERY = 25      # Persist sync_state.json every N recorded entries

thread_local = threading.local()


def setup_logger(log_filename):
    logger = logging.getLogger("TikaExtractor")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()

    c_handler = logging.StreamHandler(sys.stdout)
    c_format = logging.Formatter("%(asctime)s [%(levelname)s] [%(threadName)s] %(message)s", datefmt="%H:%M:%S")
    c_handler.setFormatter(c_format)
    logger.addHandler(c_handler)

    if log_filename:
        f_handler = logging.FileHandler(log_filename, mode="w", encoding="utf-8")
        f_format = logging.Formatter("%(asctime)s [%(levelname)s] [%(threadName)s] %(message)s")
        f_handler.setFormatter(f_format)
        logger.addHandler(f_handler)

    return logger


def find_java(custom_path=None):
    """
    Locate a REAL java runtime. On macOS /usr/bin/java always exists as a stub
    even with no JDK installed, so every candidate is verified by actually
    running `java -version` before it is accepted.
    """
    def usable(path):
        if not path or not os.path.exists(path):
            return False
        try:
            res = subprocess.run(
                [path, "-version"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15
            )
            return res.returncode == 0
        except Exception:
            return False

    candidates = []
    if custom_path:
        candidates.append(custom_path)

    java_home = os.environ.get("JAVA_HOME")
    if java_home:
        candidates.append(os.path.join(java_home, "bin", "java"))

    candidates.extend(DEFAULT_JAVA_PATHS)

    which_java = shutil.which("java")
    if which_java:
        candidates.append(which_java)

    for candidate in candidates:
        if usable(candidate):
            abs_java = os.path.abspath(candidate)
            java_dir = os.path.dirname(abs_java)
            java_home_dir = os.path.dirname(java_dir)
            os.environ["JAVA_HOME"] = java_home_dir
            if java_dir not in os.environ.get("PATH", "").split(os.pathsep):
                os.environ["PATH"] = java_dir + os.pathsep + os.environ.get("PATH", "")
            return abs_java

    return None


def find_tika_jar(custom_path=None):
    if custom_path and os.path.exists(custom_path):
        return custom_path

    tika_env = os.environ.get("TIKA_APP_JAR")
    if tika_env and os.path.exists(tika_env):
        return tika_env

    # Search for server JAR first if available, else app JAR
    server_matches = glob.glob("/opt/homebrew/Cellar/tika/*/libexec/tika-server-*.jar")
    if server_matches:
        server_matches.sort(reverse=True)
        return server_matches[0]

    for pattern in DEFAULT_TIKA_JAR_GLOBS:
        expanded = os.path.expanduser(pattern)
        matches = glob.glob(expanded)
        if matches:
            matches.sort(reverse=True)
            return matches[0]

    return None


def start_tika_server(java_cmd, tika_jar, logger):
    import urllib.request
    # Check if server is already running
    try:
        req = urllib.request.Request(f"{TIKA_SERVER_URL}/tika", method="GET")
        with urllib.request.urlopen(req, timeout=2) as resp:
            if resp.status == 200:
                logger.info(f"⚡ Connected to existing Tika Server at {TIKA_SERVER_URL}")
                return None, True
    except Exception:
        pass

    # Launch server process if server jar is available
    if "tika-server" in tika_jar:
        logger.info(f"🚀 Launching Tika Server background process with 4GB heap & G1GC ({tika_jar})...")
        env = os.environ.copy()
        proc = subprocess.Popen(
            [
                java_cmd,
                "-Xms1g",
                "-Xmx4g",
                "-XX:+UseG1GC",
                "-XX:+UseStringDeduplication",
                "-XX:G1PeriodicGCInterval=1000",
                "-jar", tika_jar,
                "-p", "9998",
                "-h", "127.0.0.1"
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env
        )
        # Wait for server ready
        for _ in range(30):
            time.sleep(0.5)
            if proc.poll() is not None:
                _, err = proc.communicate()
                logger.error(f"❌ Tika Server process exited prematurely! Returncode: {proc.returncode}")
                logger.error(f"   Stderr: {err.decode('utf-8', errors='replace').strip()}")
                return None, False

            try:
                req = urllib.request.Request(f"{TIKA_SERVER_URL}/tika", method="GET")
                with urllib.request.urlopen(req, timeout=1) as resp:
                    if resp.status == 200:
                        logger.info(f"✅ Tika Server successfully started on {TIKA_SERVER_URL}")
                        return proc, True
            except Exception:
                continue
        logger.warning("⚠️ Tika Server start timed out. Falling back to single-invocation CLI mode.")
    return None, False


def sanitize_yaml_val(val):
    if val is None:
        return '""'
    s = str(val).strip()
    if not s:
        return '""'
    if any(c in s for c in ['"', "'", ':', '{', '}', '[', ']', ',', '&', '*', '#', '?', '|', '-', '<', '>', '=', '!', '%', '@', '`']):
        escaped = s.replace('\\', '\\\\').replace('"', '\\"')
        return f'"{escaped}"'
    return s


def format_yaml_frontmatter(metadata):
    lines = ["---"]
    for key, value in metadata.items():
        lines.append(f"{key}: {sanitize_yaml_val(value)}")
    lines.append("---")
    return "\n".join(lines)


# ==============================================================================
# CHANGE DETECTION (sync mode)
# ==============================================================================

def sha256_file(path):
    """Streaming sha256 so large decks never land fully in memory."""
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(HASH_CHUNK), b""):
                h.update(chunk)
    except Exception:
        return None
    return h.hexdigest()


def load_state(state_path):
    """Load recorded change-detection baselines: {abs_source_path: {...}}."""
    p = Path(state_path)
    if not p.exists():
        return {}
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        entries = data.get("entries") if isinstance(data, dict) else None
        if isinstance(entries, dict):
            return entries
    except Exception:
        pass
    return {}


def save_state(state_path, entries):
    """Atomically persist baselines so an interrupted run cannot corrupt them."""
    tmp = f"{state_path}.tmp"
    payload = {
        "version": 1,
        "updated_at": datetime.datetime.now().astimezone().isoformat(),
        "entries": entries,
    }
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=1, sort_keys=True)
        os.replace(tmp, state_path)
    except Exception:
        pass


def empty_variant(dest_md):
    """Map a note path in _raw to its _raw_empty counterpart."""
    s = str(dest_md)
    if "/_raw/" in s:
        return Path(s.replace("/_raw/", "/_raw_empty/"))
    return Path(s.replace("_raw", "_raw_empty"))


def path_under(path, root):
    """True when `path` is `root` or lies inside it. A path-boundary test, not a
    string prefix: `_raw/x/case-studies` must not claim `_raw/x/case-studies-ssot`
    (learning #44)."""
    path, root = str(path), str(root).rstrip("/")
    return path == root or path.startswith(root + "/")


def note_under_any(note_path, roots):
    """True when a baseline's note (in _raw or _raw_empty) lies under one of `roots`
    (output dirs as given, i.e. in _raw)."""
    for r in roots:
        if path_under(note_path, r) or path_under(note_path, empty_variant(r)):
            return True
    return False


ORPHAN_REASONS = ("source_deleted", "source_root_missing", "pair_removed")


def find_orphans(sync_entries, seen_sources, scanned_sync_roots, missing_sync_roots,
                 configured_roots):
    """Classify baselines that no longer match a live source.

    Returns [(recorded_source, note_path, orphan_reason)], reason one of:
      source_deleted      - its sync pair was scanned and the source file is gone;
      source_root_missing - its pair is configured but the pair's input dir does
                            not exist this run (unmounted, renamed): never a deletion;
      pair_removed        - its note lies under no configured output dir (legacy or
                            sync): the pair was taken out of extract-pairs.json.
    `configured_roots` is None when there is no pairs config to compare against
    (a one-off -i/-o run): then no baseline is called pair_removed."""
    orphans = []
    for recorded_path, recorded in list(sync_entries.items()):
        note_path = recorded.get("note", "")
        if note_under_any(note_path, scanned_sync_roots):
            if recorded_path not in seen_sources and not os.path.exists(recorded_path):
                orphans.append((recorded_path, note_path, "source_deleted"))
        elif note_under_any(note_path, missing_sync_roots):
            orphans.append((recorded_path, note_path, "source_root_missing"))
        elif configured_roots is not None and not note_under_any(note_path, configured_roots):
            orphans.append((recorded_path, note_path, "pair_removed"))
    return orphans


def retire_pair_baselines(state_file, output_dir, configured_roots, write=False):
    """Drop the change baselines of a pair taken out of extract-pairs.json.

    Only baselines whose note lies under `output_dir` (or its _raw_empty twin) are
    touched. Notes on disk are never deleted. Refuses (returns an error) when
    `output_dir` is, contains, or lies inside a configured output dir."""
    for r in configured_roots:
        if path_under(output_dir, r) or path_under(r, output_dir):
            return {"error": f"{output_dir} overlaps the configured output dir {r}: "
                             "take the pair out of extract-pairs.json first", "retired": 0}
    entries = load_state(state_file)
    hits = [k for k, v in entries.items() if note_under_any(v.get("note", ""), [output_dir])]
    notes_on_disk = sum(1 for k in hits if os.path.exists(entries[k].get("note", "")))
    out = {"output_dir": str(output_dir), "state_file": str(state_file),
           "baselines": len(hits), "notes_still_on_disk": notes_on_disk,
           "written": bool(write), "retired": 0}
    if write and hits:
        for k in hits:
            entries.pop(k, None)
        save_state(state_file, entries)
        out["retired"] = len(hits)
    return out


def read_note_extracted_at(note_path):
    """Pull `extracted_at` out of an existing note's YAML frontmatter."""
    try:
        with open(note_path, "r", encoding="utf-8") as f:
            if f.readline().strip() != "---":
                return None
            for _ in range(40):
                line = f.readline()
                if not line or line.strip() == "---":
                    break
                if line.startswith("extracted_at:"):
                    raw = line.split(":", 1)[1].strip().strip('"').strip("'")
                    try:
                        return datetime.datetime.fromisoformat(raw)
                    except ValueError:
                        return None
    except Exception:
        return None
    return None


def existing_note(dest_md, empty_md):
    """Return whichever note already represents this source, or None."""
    try:
        if dest_md.exists() and dest_md.stat().st_size > 0:
            return dest_md
    except Exception:
        pass
    try:
        if empty_md.exists() and empty_md.stat().st_size > 0:
            return empty_md
    except Exception:
        pass
    return None


def decide_sync_action(abs_src, size, mtime, dest_md, empty_md, entry):
    """
    Decide what to do with one source file in sync mode.

    Returns (action, reason, file_hash) where action is one of:
      "skip"    - baseline matches, nothing to do (file never opened)
      "refresh" - content identical, only stat drifted; update baseline only
      "adopt"   - bootstrap: note predates no changes, record baseline, no Tika
      "extract" - run Tika and (re)write the note
    """
    note = existing_note(dest_md, empty_md)

    if entry:
        if note is None:
            # Note was deleted from the vault - rebuild it.
            return "extract", "note missing from vault", None
        if entry.get("size") == size and entry.get("mtime") == mtime:
            return "skip", "unchanged", None
        file_hash = sha256_file(abs_src)
        if file_hash and file_hash == entry.get("hash"):
            return "refresh", "mtime/size drift, content identical", file_hash
        return "extract", "content changed", file_hash

    # ---- No baseline recorded yet: bootstrap against the existing note ----
    if note is None:
        return "extract", "new file", None

    extracted_at = read_note_extracted_at(note)
    if extracted_at is None:
        return "extract", "note has no extracted_at to compare", None

    try:
        src_dt = datetime.datetime.fromtimestamp(mtime).astimezone()
        if src_dt <= extracted_at:
            return "adopt", "note is current, baseline recorded", sha256_file(abs_src)
    except (TypeError, ValueError, OSError):
        return "extract", "unreadable timestamps", None

    return "extract", "source modified after note was extracted", None


def make_entry(abs_src, size, mtime, file_hash, note_path, status):
    return {
        "size": size,
        "mtime": mtime,
        "hash": file_hash,
        "note": str(note_path),
        "status": status,
        "extracted_at": datetime.datetime.now().astimezone().isoformat(),
    }


# ==============================================================================
# EXTRACTION
# ==============================================================================

def run_tika_server_extract(file_path, timeout=30, ocr=False):
    import urllib.request
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/octet-stream",
        "Connection": "close",
    }
    if ocr:
        # Embedded images (slides, inline pictures) must be parsed to be OCR'd.
        headers.update(TIKA_OCR_HEADERS)
    else:
        headers["X-Tika-SkipEmbedded"] = "true"
        headers.update(TIKA_NO_OCR_HEADERS)
    req = urllib.request.Request(
        f"{TIKA_SERVER_URL}/rmeta/text",
        headers=headers,
        method="PUT"
    )
    try:
        with open(file_path, "rb") as f:
            file_data = f.read()
        with urllib.request.urlopen(req, data=file_data, timeout=timeout) as resp:
            if resp.status == 200:
                res_body = resp.read().decode("utf-8", errors="replace")
                data = json.loads(res_body)
                if data and isinstance(data, list):
                    meta = data[0]
                    content = meta.get("X-TIKA:content", "")
                    if ocr:
                        # with embedded parsing on, image text lands in later entries
                        content = "\n\n".join(
                            (m.get("X-TIKA:content") or "").strip() for m in data
                        ).strip()
                    return meta, content, True
    except Exception:
        pass
    return {}, "", False


def tika_no_ocr_config():
    """A tika-config.xml that drops the Tesseract parser, for the CLI fallback."""
    path = os.path.join(M.CACHE_DIR, "tika-no-ocr.xml")
    try:
        os.makedirs(M.CACHE_DIR, exist_ok=True)
        if not os.path.exists(path):
            with open(path, "w", encoding="utf-8") as f:
                f.write(TIKA_NO_OCR_CONFIG)
        return path
    except Exception:
        return None


def run_tika_cmd_single(java_cmd, tika_jar, file_path, timeout=30):
    """
    Combined single CLI invocation retrieving metadata + text combined using tika-app.
    """
    if tika_jar and "tika-server" in os.path.basename(tika_jar):
        # the server jar has no CLI; use the tika-app jar next to it
        apps = sorted(glob.glob(os.path.join(os.path.dirname(tika_jar), "tika-app-*.jar")), reverse=True)
        tika_jar = apps[0] if apps else None
    if not java_cmd or not tika_jar:
        return {}, "", False

    cmd = [java_cmd, "-Xmx4g", "-jar", tika_jar]
    cfg = tika_no_ocr_config()
    if cfg:
        cmd.append(f"--config={cfg}")
    cmd += ["-j", "-t", str(file_path)]
    try:
        res = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout
        )
        if res.returncode == 0 and res.stdout.strip():
            try:
                data = json.loads(res.stdout)
                if data and isinstance(data, list):
                    meta = data[0]
                    content = meta.get("X-TIKA:content", "")
                    return meta, content, True
            except Exception:
                return {}, res.stdout, True
        return {}, "", False
    except Exception:
        return {}, "", False


def tika_timeout(size_bytes):
    """30 s floor, plus ~2 s per MB — big decks and workbooks timed out at a flat 30 s
    and were written to _raw_empty as if they were scanned images."""
    return int(30 + (size_bytes or 0) / 1e6 * 2)


def worker_consumer(task_queue, java_cmd, tika_jar, use_server, logger, state, state_lock,
                    sync_entries, entries_lock, state_file, ocr=False, written=None):
    """
    Consumer thread: pulls files from task_queue, extracts content using Tika Server REST or CLI,
    formats YAML frontmatter, writes to disk immediately, and updates progress logging.

    In sync mode it also records a change-detection baseline for each file, and clears the
    stale counterpart note when a file moves between _raw and _raw_empty.
    """
    import mimetypes

    def record(abs_path, size, mtime, file_hash, note_path, status, enabled):
        if not enabled:
            return
        with entries_lock:
            sync_entries[abs_path] = make_entry(abs_path, size, mtime, file_hash, note_path, status)
            if len(sync_entries) % STATE_FLUSH_EVERY == 0:
                save_state(state_file, sync_entries)

    while True:
        try:
            task = task_queue.get(timeout=1)
        except queue.Empty:
            break

        src_file = task["src"]
        rel_path = task["rel"]
        output_path = task["out"]
        mode = task["mode"]
        known_hash = task.get("hash")

        start_time = time.time()
        abs_path = os.path.abspath(src_file)
        dest_file = output_path / rel_path.with_suffix(rel_path.suffix + ".md")
        empty_dest_file = empty_variant(dest_file)

        try:
            file_stat = os.stat(abs_path)
            file_size = file_stat.st_size
            file_mtime = file_stat.st_mtime
        except Exception:
            file_size = 0
            file_mtime = 0

        extracted_at = datetime.datetime.now().astimezone().isoformat()
        tika_meta = {}
        content_body = ""
        success = False

        timeout = tika_timeout(file_size)
        if use_server:
            tika_meta, content_body, success = run_tika_server_extract(abs_path, timeout=timeout)

        if not success:
            tika_meta, content_body, success = run_tika_cmd_single(java_cmd, tika_jar, abs_path, timeout=timeout)

        # ---- Opt-in OCR retry, only for documents that came back empty ----
        ocr_used = False
        if (ocr and use_server and not content_body.strip()
                and Path(abs_path).suffix.lower() in OCR_RETRY_EXTENSIONS):
            o_meta, o_body, o_ok = run_tika_server_extract(abs_path, timeout=OCR_TIMEOUT, ocr=True)
            if o_ok and o_body.strip():
                tika_meta, content_body, success, ocr_used = o_meta, o_body, True, True

        # ---- No text content extracted: write a placeholder into _raw_empty ----
        stripped_body = content_body.strip()
        if not success or not stripped_body:
            elapsed = time.time() - start_time

            guessed, _ = mimetypes.guess_type(abs_path)
            fail_meta = {
                "source_path": abs_path,
                "relative_path": str(rel_path),
                "file_name": os.path.basename(abs_path),
                "file_size_bytes": file_size,
                "extracted_at": extracted_at,
                "mime_type": guessed or "application/octet-stream",
                # a Tika error/timeout is not the same as a document with no text
                "extraction_status": "empty_or_scanned_image" if success else "extraction_failed",
            }
            fail_frontmatter = format_yaml_frontmatter(fail_meta)
            fail_markdown = f"{fail_frontmatter}\n\n*(No text content extracted - scanned image or empty document)*\n"

            os.makedirs(empty_dest_file.parent, exist_ok=True)
            with open(empty_dest_file, "w", encoding="utf-8") as f:
                f.write(fail_markdown)

            # A file that previously had content but no longer does: drop the stale note.
            if mode == "sync" and dest_file.exists():
                try:
                    dest_file.unlink()
                    logger.info(f"   ↳ removed stale note now empty: {dest_file.name}")
                except Exception:
                    pass

            record(abs_path, file_size, file_mtime,
                   known_hash or sha256_file(abs_path), empty_dest_file, "empty",
                   mode == "sync")

            with state_lock:
                state["failed"] += 1
                state["processed"] += 1
                idx = state["processed"]
                total = state["total"]
                pct = (idx / total) * 100
                logger.warning(f"[{idx}/{total}] ({pct:.1f}%) ❌ [{elapsed:.2f}s] Empty/scanned file (saved note to _raw_empty): {rel_path}")
                # Legacy mode uses this log as a permanent skip list. Sync mode relies on
                # sync_state.json instead, so it must not poison the legacy memory log.
                if mode == "legacy":
                    try:
                        with open(FAILED_LOG_FILE, "a", encoding="utf-8") as f_fail:
                            f_fail.write(f"[{elapsed:.2f}s] {abs_path}\n")
                    except Exception:
                        pass
            task_queue.task_done()
            continue

        # ---- Text extracted successfully ----
        mime_type = tika_meta.get("Content-Type")
        if isinstance(mime_type, list):
            mime_type = mime_type[0]
        if not mime_type or mime_type == "application/octet-stream":
            guessed, _ = mimetypes.guess_type(abs_path)
            mime_type = guessed or "application/octet-stream"

        meta_dict = {
            "source_path": abs_path,
            "relative_path": str(rel_path),
            "file_name": os.path.basename(abs_path),
            "file_size_bytes": file_size,
            "extracted_at": extracted_at,
            "mime_type": mime_type,
        }

        if "dc:title" in tika_meta and tika_meta["dc:title"]:
            meta_dict["title"] = tika_meta["dc:title"]
        if "dc:creator" in tika_meta and tika_meta["dc:creator"]:
            meta_dict["author"] = tika_meta["dc:creator"]
        if ocr_used:
            meta_dict["text_source"] = "ocr_tesseract"

        frontmatter = format_yaml_frontmatter(meta_dict)
        full_markdown = f"{frontmatter}\n\n{stripped_body}\n"

        # Write final markdown file immediately to disk
        os.makedirs(dest_file.parent, exist_ok=True)
        with open(dest_file, "w", encoding="utf-8") as f:
            f.write(full_markdown)

        # A file that was previously empty but now yields text: drop the placeholder.
        if mode == "sync" and empty_dest_file.exists():
            try:
                empty_dest_file.unlink()
                logger.info(f"   ↳ removed stale _raw_empty placeholder: {empty_dest_file.name}")
            except Exception:
                pass

        record(abs_path, file_size, file_mtime,
               known_hash or sha256_file(abs_path), dest_file, "ok",
               mode == "sync")

        elapsed = time.time() - start_time

        with state_lock:
            state["completed"] += 1
            state["processed"] += 1
            if written is not None:
                written[task.get("change", "new")].append(str(dest_file))
            idx = state["processed"]
            total = state["total"]
            pct = (idx / total) * 100
            verb = task.get("reason", "new")
            logger.info(f"[{idx}/{total}] ({pct:.1f}%) ✅ [{elapsed:.2f}s] Wrote ({verb}): {rel_path} -> {dest_file.name}")

        task_queue.task_done()


def load_log_paths(log_filepath):
    """
    Parses a log file and returns a set of absolute file paths previously recorded.
    """
    paths = set()
    p = Path(log_filepath)
    if p.exists():
        try:
            with open(p, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    if line.startswith("[") and "]" in line:
                        filepath = line.split("]", 1)[1].strip()
                    else:
                        filepath = line
                    if filepath:
                        paths.add(os.path.abspath(filepath))
        except Exception:
            pass
    return paths


def resolve_pair_path(value, base):
    """Pair paths from extract-pairs.json: absolute (or ~) as given, relative ones
    against `base` (the vault), never against the current working directory."""
    p = Path(value.strip()).expanduser()
    if not p.is_absolute():
        p = Path(base) / p
    return p.resolve()


def read_note_field(note_path, key):
    """Read one top-level frontmatter value from a note (first 60 lines)."""
    try:
        with open(note_path, "r", encoding="utf-8") as f:
            if f.readline().strip() != "---":
                return None
            for _ in range(60):
                line = f.readline()
                if not line or line.strip() == "---":
                    break
                if line.startswith(key + ":"):
                    return line.split(":", 1)[1].strip().strip('"').strip("'")
    except Exception:
        return None
    return None


RETRYABLE_EMPTY = {"empty_or_scanned_image", "extraction_failed"}


def process_directories(legacy_pairs, sync_pairs, java_cmd, tika_jar, num_threads=NUM_THREADS,
                        overwrite=OVERWRITE, log_file=LOG_FILE, include_cloud_files=False,
                        state_file=STATE_FILE, prune=False, pairs_base=None,
                        transcribe=True, media_only=False, whisper_model=None,
                        whisper_threads=4, ocr=False, retry_empty=False,
                        translate=True, translate_model=None, escalate=True,
                        configured_pairs=None, summary_file=None):
    """`configured_pairs`: every pair in extract-pairs.json (legacy + sync, before
    --only filters them), used to tell a removed pair's baselines from real
    deletions; None for a one-off -i/-o run. `summary_file`: also write the
    TIKA_SUMMARY_JSON object there (kb_register.py --manifest reads it)."""
    logger = setup_logger(log_file)
    pairs_base = pairs_base or os.getcwd()

    # Media tooling: a missing tool never stops document extraction.
    media_tools, media_missing = M.probe_tools(whisper_model)
    can_transcribe = transcribe and not media_missing
    large_model = M.find_translate_model(translate_model)
    media_tools["translate_model"] = large_model if translate else None
    media_tools["escalate_model"] = large_model if escalate else None
    can_translate = bool(can_transcribe and media_tools["translate_model"])
    media_model_name = os.path.basename(media_tools["model"] or M.DEFAULT_MODEL_NAME).replace(".bin", "")

    # 1. Load persistent memory logs (legacy mode) and change baselines (sync mode)
    already_failed_paths = load_log_paths(FAILED_LOG_FILE)
    already_cloud_paths = load_log_paths(CLOUD_LOG_FILE)
    already_incompatible_paths = load_log_paths(INCOMPATIBLE_LOG_FILE)
    sync_entries = load_state(state_file)
    entries_lock = threading.Lock()

    total_pairs = len(legacy_pairs) + len(sync_pairs)

    logger.info("=" * 65)
    logger.info("⚡ Producer-Consumer Queue Extractor for Obsidian")
    logger.info(f"Legacy Pairs (append-only):  {len(legacy_pairs)}")
    logger.info(f"Sync Pairs (diff-based):     {len(sync_pairs)}")
    logger.info(f"Queue Consumers:             {num_threads} worker threads")
    if sync_pairs:
        logger.info(f"Change Baselines:            {len(sync_entries)} recorded in {state_file}")
    if already_failed_paths:
        logger.info(f"Persistent Memory:           Loaded {len(already_failed_paths)} previously failed file(s) from {FAILED_LOG_FILE}")
    if not include_cloud_files:
        logger.info(f"OneDrive Cloud Placeholders: Skipping Dataless Files (Logged -> {CLOUD_LOG_FILE})")
    logger.info(f"Incompatible File Filter:    Skipping Unsupported Exts (Logged -> {INCOMPATIBLE_LOG_FILE})")
    if not transcribe:
        logger.info("Video Transcription:         OFF (--no-transcribe) - videos get index notes")
    elif media_missing:
        logger.warning("Video Transcription:         UNAVAILABLE - missing: " + "; ".join(media_missing))
    else:
        logger.info(f"Video Transcription:         ON ({media_model_name}, one at a time)")
        if can_translate:
            logger.info("English Translation:         ON (ggml-large-v3, non-English speech only)")
        elif translate:
            logger.warning(f"English Translation:         UNAVAILABLE - missing {M.TRANSLATE_MODEL_NAME}")
        if media_tools["escalate_model"]:
            logger.info("Low-confidence Escalation:   ON (turbo -> ggml-large-v3)")
    logger.info(f"OCR (empty documents):       {'ON' if ocr else 'OFF'}")
    if media_only:
        logger.info("Media Only:                  ON - documents are scanned but not extracted")
    if overwrite:
        logger.info("Force Mode:                  ON - all change detection bypassed")
    if log_file:
        logger.info(f"Main Log File:               {log_file}")
    logger.info("=" * 65)

    # Ensure log headers exist if files are being created for the first time
    if not Path(CLOUD_LOG_FILE).exists():
        with open(CLOUD_LOG_FILE, "w", encoding="utf-8") as f_cloud:
            f_cloud.write("# OneDrive Cloud Placeholders (Skipped to prevent OS I/O hanging)\n\n")

    if not Path(INCOMPATIBLE_LOG_FILE).exists():
        with open(INCOMPATIBLE_LOG_FILE, "w", encoding="utf-8") as f_incomp:
            f_incomp.write("# Incompatible Files (Skipped due to unsupported extensions)\n\n")

    if not Path(FAILED_LOG_FILE).exists():
        with open(FAILED_LOG_FILE, "w", encoding="utf-8") as f_fail:
            f_fail.write("# Failed / Timed Out Extractions\n\n")

    all_pending_tasks = []
    seen_sources = set()      # every compatible source seen in sync dirs, for orphan detection
    scanned_sync_roots = []   # output dirs of sync pairs scanned this run
    missing_sync_roots = []   # output dirs of sync pairs whose input dir is missing

    agg = {
        "scanned": 0, "compatible": 0, "incompatible": 0, "cloud": 0,
        "prev_failed": 0, "note_exists": 0,
        "sync_unchanged": 0, "sync_refreshed": 0, "sync_adopted": 0,
        "sync_changed": 0, "sync_new": 0,
        "media_video": 0, "media_image": 0, "media_pending_requeued": 0,
        "empty_requeued": 0, "docs_held_media_only": 0, "legacy_queued": 0,
    }

    # 2. Scan every directory pair from both arrays
    numbered = [(p, "legacy") for p in legacy_pairs] + [(p, "sync") for p in sync_pairs]

    for idx, (entry_cfg, mode) in enumerate(numbered, 1):
        inp_str = entry_cfg.get("input_dir", "").strip()
        outp_str = entry_cfg.get("output_dir", "").strip()
        if not inp_str or not outp_str:
            logger.warning(f"Skipping invalid directory pair entry [{idx}/{total_pairs}]: {entry_cfg}")
            continue

        input_path = resolve_pair_path(inp_str, pairs_base)
        output_path = resolve_pair_path(outp_str, pairs_base)

        if not input_path.exists():
            logger.error(f"[{idx}/{total_pairs}] Input path '{input_path}' does not exist. Skipping.")
            if mode == "sync":
                missing_sync_roots.append(str(output_path))
            continue

        os.makedirs(output_path, exist_ok=True)
        if mode == "sync":
            scanned_sync_roots.append(str(output_path))

        logger.info(f"\n--- [Dir Pair {idx}/{total_pairs}] ({mode}) Scanning: {input_path} ---")
        dir_files = []
        if input_path.is_file():
            dir_files.append((input_path, Path(input_path.name)))
        else:
            for root, dirs, files in os.walk(input_path):
                dirs[:] = [d for d in dirs if d not in IGNORE_DIRS and not d.startswith(".")]
                for file in files:
                    if file in IGNORE_FILES or file.startswith("."):
                        continue
                    full_file_path = Path(root) / file
                    rel_path = full_file_path.relative_to(input_path)
                    dir_files.append((full_file_path, rel_path))

        d = {
            "pending": [], "note_exists": 0, "prev_failed": 0, "compatible": 0,
            "incompatible": 0, "cloud": 0,
            "unchanged": 0, "refreshed": 0, "adopted": 0, "changed": 0, "new": 0,
            "video": 0, "image": 0,
        }

        def requeue_reason(kind, dest_md, empty_dest_md):
            """Extra re-queue rules on top of normal change detection:
            a video whose note says transcription is pending (once tools exist),
            and, with --retry-empty, a document stuck in _raw_empty."""
            note = existing_note(dest_md, empty_dest_md)
            if note is None:
                return None
            if note == dest_md:
                # a non-English transcript written before the translation model existed
                if (kind == "video" and can_translate
                        and read_note_field(note, "translation_status") == "not_translated"):
                    return "translation pending"
                return None
            if kind == "video" and can_transcribe:
                if read_note_field(note, "media_status") == M.ST_PENDING:
                    return "transcription pending"
            if kind == "doc" and retry_empty:
                if read_note_field(note, "extraction_status") in RETRYABLE_EMPTY:
                    return "retry empty"
            return None

        for src_file, rel_path in dir_files:
            abs_src_str = os.path.abspath(src_file)

            # Legacy mode keeps its permanent failed-file skip list.
            # Sync mode deliberately ignores it: a file that failed once must be
            # retried if its content later changes. --retry-empty overrides it.
            if (mode == "legacy" and not overwrite and not retry_empty
                    and abs_src_str in already_failed_paths):
                d["prev_failed"] += 1
                continue

            ext = src_file.suffix.lower()
            kind = "doc" if ext in SUPPORTED_EXTENSIONS else M.media_kind(ext)
            if kind is None:
                d["incompatible"] += 1
                if abs_src_str not in already_incompatible_paths:
                    already_incompatible_paths.add(abs_src_str)
                    with open(INCOMPATIBLE_LOG_FILE, "a", encoding="utf-8") as f_incomp:
                        f_incomp.write(f"{abs_src_str}\n")
                continue

            if kind == "doc":
                d["compatible"] += 1
            else:
                d[kind] += 1

            try:
                st = src_file.stat()
                is_dataless = sys.platform == "darwin" and bool(getattr(st, "st_flags", 0) & UF_DATALESS)
            except Exception:
                st = None
                is_dataless = False

            if is_dataless and not include_cloud_files:
                d["cloud"] += 1
                if abs_src_str not in already_cloud_paths:
                    already_cloud_paths.add(abs_src_str)
                    with open(CLOUD_LOG_FILE, "a", encoding="utf-8") as f_cloud:
                        f_cloud.write(f"{abs_src_str}\n")
                continue

            dest_md = output_path / rel_path.with_suffix(rel_path.suffix + ".md")
            empty_dest_md = empty_variant(dest_md)

            # ---------------- LEGACY MODE: extract only if no note exists ----------------
            if mode == "legacy":
                rq = None
                had_note = existing_note(dest_md, empty_dest_md) is not None
                if not overwrite and had_note:
                    rq = requeue_reason(kind, dest_md, empty_dest_md)
                    if rq is None:
                        d["note_exists"] += 1
                        continue
                d["pending"].append({
                    "src": src_file, "rel": rel_path, "out": output_path,
                    "mode": "legacy", "reason": rq or "new", "hash": None, "kind": kind,
                    "change": "changed" if had_note else "new",
                })
                continue

            # ---------------- SYNC MODE: extract only if content changed ----------------
            seen_sources.add(abs_src_str)

            if overwrite:
                d["changed"] += 1
                had_note = existing_note(dest_md, empty_dest_md) is not None
                d["pending"].append({
                    "src": src_file, "rel": rel_path, "out": output_path,
                    "mode": "sync", "reason": "forced", "hash": None, "kind": kind,
                    "change": "changed" if had_note else "new",
                })
                continue

            size = st.st_size if st else 0
            mtime = st.st_mtime if st else 0
            action, reason, file_hash = decide_sync_action(
                abs_src_str, size, mtime, dest_md, empty_dest_md, sync_entries.get(abs_src_str)
            )
            if action in ("skip", "refresh", "adopt"):
                rq = requeue_reason(kind, dest_md, empty_dest_md)
                if rq:
                    action, reason = "extract", rq

            if action == "skip":
                d["unchanged"] += 1
            elif action in ("refresh", "adopt"):
                note = existing_note(dest_md, empty_dest_md)
                status = "empty" if (note and note == empty_dest_md) else "ok"
                with entries_lock:
                    sync_entries[abs_src_str] = make_entry(
                        abs_src_str, size, mtime, file_hash, note or dest_md, status
                    )
                d["refreshed" if action == "refresh" else "adopted"] += 1
            else:
                is_new = existing_note(dest_md, empty_dest_md) is None
                d["new" if is_new else "changed"] += 1
                d["pending"].append({
                    "src": src_file, "rel": rel_path, "out": output_path,
                    "mode": "sync", "reason": reason, "hash": file_hash, "kind": kind,
                    "change": "new" if is_new else "changed",
                })

        agg["scanned"] += len(dir_files)
        agg["media_video"] += d["video"]
        agg["media_image"] += d["image"]
        agg["compatible"] += d["compatible"]
        agg["incompatible"] += d["incompatible"]
        agg["cloud"] += d["cloud"]
        agg["prev_failed"] += d["prev_failed"]
        agg["note_exists"] += d["note_exists"]
        agg["sync_unchanged"] += d["unchanged"]
        agg["sync_refreshed"] += d["refreshed"]
        agg["sync_adopted"] += d["adopted"]
        agg["sync_changed"] += d["changed"]
        agg["sync_new"] += d["new"]
        if mode == "legacy":
            agg["legacy_queued"] += len(d["pending"])
        all_pending_tasks.extend(d["pending"])

        logger.info(f"Directory Pair [{idx}/{total_pairs}] Metrics ({mode}):")
        logger.info(f"  Input:            {input_path}")
        logger.info(f"  Output:           {output_path}")
        logger.info(f"  Scanned:          {len(dir_files)}  (videos: {d['video']}, images: {d['image']})")
        if mode == "legacy":
            logger.info(f"  Compatible:       {d['compatible']} | Notes Exists: {d['note_exists']} | Pending: {len(d['pending'])}")
            logger.info(f"  Memory Skipped:   Prev Failed: {d['prev_failed']} | Cloud Placeholders: {d['cloud']} | Incompatible: {d['incompatible']}")
        else:
            logger.info(f"  Compatible:       {d['compatible']} | Pending: {len(d['pending'])}")
            logger.info(f"  Diff:             Unchanged: {d['unchanged']} | Changed: {d['changed']} | New: {d['new']}")
            logger.info(f"  Baseline:         Adopted: {d['adopted']} | Refreshed (stat drift): {d['refreshed']}")
            logger.info(f"  Filtered:         Cloud Placeholders: {d['cloud']} | Incompatible: {d['incompatible']}")

    # 3. Orphan detection: baselines whose source file has disappeared
    #    Each is tagged with an orphan_reason (learning #44): source_deleted,
    #    source_root_missing or pair_removed. Only source_deleted is ever pruned.
    orphans = []
    if not overwrite:
        configured_roots = None
        if configured_pairs is not None:
            configured_roots = [str(resolve_pair_path(p["output_dir"], pairs_base))
                                for p in configured_pairs if (p.get("output_dir") or "").strip()]
            # a one-off -i/-o pair run alongside the config counts as configured
            configured_roots += [str(resolve_pair_path(p["output_dir"], pairs_base))
                                 for p in list(legacy_pairs) + list(sync_pairs)
                                 if (p.get("output_dir") or "").strip()]
        orphans = find_orphans(sync_entries, seen_sources, scanned_sync_roots,
                               missing_sync_roots, configured_roots)
    orphan_counts = {r: sum(1 for o in orphans if o[2] == r) for r in ORPHAN_REASONS}

    # Persist any baselines adopted/refreshed during the scan
    if sync_pairs:
        save_state(state_file, sync_entries)

    doc_tasks = [t for t in all_pending_tasks if t.get("kind", "doc") == "doc"]
    media_tasks = [t for t in all_pending_tasks if t.get("kind", "doc") != "doc"]
    if media_only:
        agg["docs_held_media_only"] = len(doc_tasks)
        doc_tasks = []
    # images first (instant), then videos shortest-file-first so early progress is visible
    media_tasks.sort(key=lambda t: (t["kind"] != "image", _safe_size(t["src"])))

    logger.info("\n" + "=" * 65)
    logger.info("📊 UNIFIED QUEUE BATCH SUMMARY")
    logger.info(f" Total Files Scanned:                 {agg['scanned']}")
    logger.info(f" Compatible Tika Files:               {agg['compatible']}")
    logger.info(f" Media Files (videos / images):       {agg['media_video']} / {agg['media_image']}")
    logger.info(" -- legacy (append-only) --")
    logger.info(f" Already Processed Notes (Vault):     {agg['note_exists']}")
    logger.info(f" Previously Failed (Memory Skipped):  {agg['prev_failed']}  (Logged -> {FAILED_LOG_FILE})")
    logger.info(" -- sync (diff-based) --")
    logger.info(f" Unchanged (no work):                 {agg['sync_unchanged']}")
    logger.info(f" Baseline Adopted (bootstrap):        {agg['sync_adopted']}")
    logger.info(f" Baseline Refreshed (stat drift):     {agg['sync_refreshed']}")
    logger.info(f" Changed -> queued for re-extract:    {agg['sync_changed']}")
    logger.info(f" New -> queued for extract:           {agg['sync_new']}")
    logger.info(f" Orphaned notes (source deleted):     {orphan_counts['source_deleted']}")
    logger.info(f" Orphans, pair input dir missing:     {orphan_counts['source_root_missing']}")
    logger.info(f" Orphans, pair removed from config:   {orphan_counts['pair_removed']}")
    logger.info(" -- filtered --")
    logger.info(f" OneDrive Cloud Placeholders:         {agg['cloud']}  (Logged -> {CLOUD_LOG_FILE})")
    logger.info(f" Incompatible Files (Filtered):       {agg['incompatible']}  (Logged -> {INCOMPATIBLE_LOG_FILE})")
    logger.info(f" Enqueued Documents:                  {len(doc_tasks)}"
                + (f"  ({agg['docs_held_media_only']} held by --media-only)" if media_only else ""))
    logger.info(f" Enqueued Media:                      {len(media_tasks)}")
    logger.info("=" * 65 + "\n")

    # 4. Handle orphans (report by default, delete only with --prune)
    #    --prune acts on source_deleted only: a missing input root or a removed
    #    pair is never a reason to delete notes (see --retire-pair for the latter).
    if orphans:
        logger.info(f"🧹 {len(orphans)} baseline(s) with no live source:")
        for recorded_path, note_path, why in orphans:
            logger.info(f"    [{why}] {note_path}   (source: {recorded_path})")
        deleted = [o for o in orphans if o[2] == "source_deleted"]
        if prune and deleted:
            for recorded_path, note_path, _ in deleted:
                try:
                    if note_path and os.path.exists(note_path):
                        os.remove(note_path)
                        logger.info(f"    ✂️  Deleted orphaned note: {note_path}")
                    sync_entries.pop(recorded_path, None)
                except Exception as exc:
                    logger.warning(f"    Could not delete {note_path}: {exc}")
            save_state(state_file, sync_entries)
        elif deleted:
            logger.info("    (Re-run with --prune to delete the source_deleted notes.)\n")
        if orphan_counts["pair_removed"]:
            logger.info("    (pair_removed: retire those baselines with --retire-pair <output_dir>.)\n")

    mstats = {"escalated": 0, "needs_review": [], "translated": 0, "transcribed": 0, M.ST_SILENT: 0, M.ST_NO_SPEECH: 0, M.ST_INDEX_ONLY: 0,
              M.ST_PENDING: 0, M.ST_FAILED: 0, "deferred": 0,
              "transcribe_seconds": 0.0, "audio_seconds": 0.0, "non_english": []}

    written = {"new": [], "changed": []}   # notes written to _raw this run (learning #46)

    def emit_summary(extracted=0, failed_now=0):
        summary = {
            "scanned": agg["scanned"], "compatible": agg["compatible"],
            "legacy_note_exists": agg["note_exists"],
            "legacy_queued": agg["legacy_queued"],
            "sync_unchanged": agg["sync_unchanged"],
            "sync_adopted": agg["sync_adopted"],
            "sync_refreshed": agg["sync_refreshed"],
            "changed": agg["sync_changed"], "new": agg["sync_new"],
            "extracted": extracted, "empty_or_failed": failed_now,
            "cloud_skipped": agg["cloud"], "incompatible": agg["incompatible"],
            "orphans": [{"note": n, "source": s, "orphan_reason": why} for s, n, why in orphans],
            "orphan_counts": orphan_counts,
            "new_notes": sorted(written["new"]),
            "changed_notes": sorted(written["changed"]),
            "state_file": str(state_file),
            "summary_file": str(summary_file) if summary_file else None,
            # ---- media (3.5.0) ----
            "media_videos": agg["media_video"], "media_images": agg["media_image"],
            "media_queued": len(media_tasks),
            "transcription": ("off" if not transcribe else
                              "unavailable" if media_missing else "on"),
            "media_tools_missing": media_missing,
            "transcribed": mstats["transcribed"],
            "translation": ("on" if can_translate else
                            "off" if not translate else "unavailable"),
            "translated": mstats["translated"],
            "escalated": mstats["escalated"],
            "needs_review": mstats["needs_review"],
            "media_silent": mstats[M.ST_SILENT],
            "media_no_speech": mstats[M.ST_NO_SPEECH],
            "media_index_only": mstats[M.ST_INDEX_ONLY],
            "media_pending": mstats[M.ST_PENDING],
            "media_failed": mstats[M.ST_FAILED],
            "media_deferred": mstats["deferred"],
            "transcribe_seconds": round(mstats["transcribe_seconds"]),
            "audio_seconds": round(mstats["audio_seconds"]),
            "non_english": mstats["non_english"],
            "docs_held_media_only": agg["docs_held_media_only"],
            "ocr": bool(ocr),
        }
        if summary_file:
            try:
                Path(summary_file).parent.mkdir(parents=True, exist_ok=True)
                tmp = f"{summary_file}.tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(summary, f, ensure_ascii=False, indent=1)
                os.replace(tmp, summary_file)
            except OSError as exc:
                logger.warning(f"Could not write the summary file {summary_file}: {exc}")
        print("TIKA_SUMMARY_JSON: " + json.dumps(summary, ensure_ascii=False))

    if not doc_tasks and not media_tasks:
        logger.info("✅ Everything is already up to date! Nothing new to extract.")
        emit_summary()
        return

    state = {"completed": 0, "failed": 0, "processed": 0, "total": len(doc_tasks)}
    state_lock = threading.Lock()
    start_total_time = time.time()

    # 5-8. Documents: Tika server + worker threads over one queue
    if doc_tasks:
        server_proc, use_server = start_tika_server(java_cmd, tika_jar, logger)
        task_queue = queue.Queue()
        for item in doc_tasks:
            task_queue.put(item)
        logger.info(f"Spawning {num_threads} Consumer Worker Threads to process Unified Queue...\n")
        threads = []
        try:
            for t_idx in range(num_threads):
                t = threading.Thread(
                    target=worker_consumer,
                    args=(task_queue, java_cmd, tika_jar, use_server, logger, state, state_lock,
                          sync_entries, entries_lock, state_file, ocr, written),
                    name=f"Worker-{t_idx+1}",
                    daemon=True
                )
                t.start()
                threads.append(t)
            task_queue.join()
            for t in threads:
                t.join()
        finally:
            # Always persist baselines, even on Ctrl-C, so progress is never lost.
            if sync_pairs:
                with entries_lock:
                    save_state(state_file, sync_entries)
            if server_proc:
                try:
                    server_proc.terminate()
                except Exception:
                    pass

    # 9. Media: one at a time, note + baseline written per item (resumable)
    if media_tasks:
        run_media(media_tasks, media_tools, can_transcribe, media_model_name, whisper_threads,
                  logger, mstats, sync_entries, entries_lock, state_file, written)

    total_elapsed = time.time() - start_total_time

    logger.info("\n" + "=" * 65)
    logger.info("🎉 Unified Batch Extraction Completed!")
    logger.info(f" Legacy Notes Already Present:  {agg['note_exists']}")
    logger.info(f" Sync Unchanged (untouched):    {agg['sync_unchanged']}")
    logger.info(f" Newly Extracted & Saved:       {state['completed']}")
    logger.info(f" Failed / Empty Extractions:    {state['failed']}")
    if media_tasks:
        logger.info(f" Media: transcribed {mstats['transcribed']} | silent {mstats[M.ST_SILENT]} | "
                    f"no speech {mstats[M.ST_NO_SPEECH]} | images {mstats[M.ST_INDEX_ONLY]} | "
                    f"pending {mstats[M.ST_PENDING]} | failed {mstats[M.ST_FAILED]} | "
                    f"deferred {mstats['deferred']}")
        logger.info(f" Transcription Time:            {mstats['transcribe_seconds']:.0f}s for "
                    f"{mstats['audio_seconds'] / 60:.1f} min of video")
    logger.info(f" Change Baselines Recorded:     {len(sync_entries)}  ({state_file})")
    logger.info(f" Total Execution Time:          {total_elapsed:.1f} seconds")
    logger.info("=" * 65)
    emit_summary(extracted=state["completed"], failed_now=state["failed"])


def _safe_size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def run_media(tasks, tools, can_transcribe, model_name, threads, logger, mstats,
              sync_entries, entries_lock, state_file, written=None):
    """Process media tasks sequentially. Every finished item writes its note and
    (sync mode) its baseline before the next starts, so an interrupted run resumes
    where it stopped; an unfinished video simply has no new note/baseline yet."""
    import mimetypes
    M.cleanup_stale_tmp()
    tmp_dir = M.make_run_tmp()
    total = len(tasks)
    try:
        for i, task in enumerate(tasks, 1):
            src, rel, out, mode, kind = task["src"], task["rel"], task["out"], task["mode"], task["kind"]
            abs_path = os.path.abspath(src)
            dest_md = out / rel.with_suffix(rel.suffix + ".md")
            empty_md = empty_variant(dest_md)
            try:
                st = os.stat(abs_path)
                size, mtime = st.st_size, st.st_mtime
            except OSError:
                size, mtime = 0, 0
            mime = mimetypes.guess_type(abs_path)[0] or "application/octet-stream"
            meta = M.base_meta(abs_path, rel, size, mtime, kind, mime)

            if kind == "image":
                result = {"status": M.ST_INDEX_ONLY}
            elif not can_transcribe:
                if existing_note(dest_md, empty_md) is not None:
                    # keep the current note (maybe a real transcript); retry next run
                    mstats["deferred"] += 1
                    logger.info(f"[media {i}/{total}] ⏸  deferred (no transcription tools): {rel}")
                    continue
                result = {"status": M.ST_PENDING}
            else:
                logger.info(f"[media {i}/{total}] 🎙  transcribing ({size / 1e6:.0f} MB): {rel}")
                result = M.transcribe_video(src, tools, tmp_dir, threads=threads)
                mstats["transcribe_seconds"] += result.get("seconds") or 0
                mstats["audio_seconds"] += result.get("duration_seconds") or 0

            text, is_empty = M.render_note(meta, result, model_name, format_yaml_frontmatter)
            target, other = (empty_md, dest_md) if is_empty else (dest_md, empty_md)
            M.write_atomic(target, text)
            if other.exists():
                try:
                    other.unlink()
                except OSError:
                    pass
            status = result["status"]
            if written is not None and not is_empty:
                written[task.get("change", "new")].append(str(target))
            mstats["transcribed" if status == M.ST_TRANSCRIBED else status] += 1
            lang = result.get("language")
            mstats["escalated"] += bool(result.get("escalated_from"))
            if result.get("needs_review"):
                mstats["needs_review"].append(str(target))
            if status == M.ST_TRANSCRIBED and lang and lang != "en":
                done = bool(result.get("translation"))
                mstats["translated"] += done
                mstats["non_english"].append({"note": str(target), "language": lang,
                                              "translated": done})

            if mode == "sync":
                with entries_lock:
                    sync_entries[abs_path] = make_entry(
                        abs_path, size, mtime, task.get("hash") or sha256_file(abs_path),
                        target, status)
                    save_state(state_file, sync_entries)

            extra = ""
            if kind == "video" and result.get("seconds") is not None:
                extra = (f" [{result['seconds']:.0f}s for {(result.get('duration_seconds') or 0) / 60:.1f} min"
                         + (f", lang {lang}" if lang else "") + "]")
            if result.get("error"):
                extra += f" error: {result['error'][:160]}"
            logger.info(f"[media {i}/{total}] {status}{extra}: {rel}")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        with entries_lock:
            if sync_entries:
                save_state(state_file, sync_entries)


def main():
    parser = argparse.ArgumentParser(
        description="Producer-Consumer Queue Document Extractor for Obsidian using Apache Tika."
    )
    parser.add_argument(
        "--vault",
        help="Path to the kb dir (<Knowledge Base>/kb). Loads directory pairs from "
             "<vault>/_state/extract-pairs.json and routes state + logs into "
             "<vault>/_state/. The plugin-standard way to run this script."
    )
    parser.add_argument(
        "-i", "--input",
        help="Path to input directory. If specified, overrides both DIRECTORIES config lists."
    )
    parser.add_argument(
        "-o", "--output",
        help="Path to output directory for Markdown files. Required if -i/--input is provided."
    )
    parser.add_argument(
        "-m", "--mode", choices=["legacy", "sync"], default="sync",
        help="Mode for a CLI-specified -i/-o pair: 'legacy' extracts only when no note exists, "
             "'sync' re-extracts whenever the source changed (default: sync)."
    )
    parser.add_argument(
        "--only", choices=["legacy", "sync", "both"], default="both",
        help="Run only one of the configured arrays (default: both)."
    )
    parser.add_argument(
        "-f", "--force", action="store_true", default=OVERWRITE,
        help="Force re-extraction of everything, bypassing all change detection."
    )
    parser.add_argument(
        "-t", "--threads", type=int, default=NUM_THREADS,
        help=f"Number of parallel queue worker threads (default: {NUM_THREADS})."
    )
    parser.add_argument(
        "--include-cloud-files", action="store_true", default=False,
        help="Process dataless OneDrive cloud placeholders (may cause OS download delays/blocking)."
    )
    parser.add_argument(
        "--prune", action="store_true", default=False,
        help="Delete notes in sync dirs whose source file no longer exists (orphan_reason "
             "source_deleted only; default: report only)."
    )
    parser.add_argument(
        "--retire-pair", action="append", metavar="OUTPUT_DIR",
        help="Retire the change baselines of a pair already taken out of extract-pairs.json "
             "(its orphans show as pair_removed). Lists them; add --confirm-retire to drop "
             "them from the state file. Notes are never deleted. Needs --vault; runs nothing else."
    )
    parser.add_argument(
        "--confirm-retire", action="store_true", default=False,
        help="With --retire-pair: actually drop the baselines (default: report only)."
    )
    parser.add_argument(
        "--summary-out", metavar="PATH",
        help="Also write the TIKA_SUMMARY_JSON object to PATH (default with --vault: "
             "<vault>/_state/logs/last-extract-summary.json). kb_register.py --manifest reads it."
    )
    parser.add_argument(
        "--state-file", default=STATE_FILE,
        help=f"Path to the change-detection baseline file (default: {STATE_FILE})."
    )
    parser.add_argument(
        "--log-file", default=LOG_FILE,
        help=f"Log file path (default: {LOG_FILE}). Set to empty to disable log file."
    )
    parser.add_argument(
        "--java-path",
        help="Custom path to java binary (e.g. /opt/homebrew/opt/openjdk/bin/java)."
    )
    parser.add_argument(
        "--tika-jar",
        help="Custom path to tika-app jar file (e.g. /path/to/tika-app.jar)."
    )
    parser.add_argument(
        "--no-transcribe", action="store_true", default=False,
        help="Do not transcribe videos. New videos get index notes marked "
             "transcription_pending; a later run with transcription transcribes them."
    )
    parser.add_argument(
        "--media-only", action="store_true", default=False,
        help="Process only the media backlog (videos/images); documents are scanned "
             "(baselines kept) but not extracted."
    )
    parser.add_argument(
        "--whisper-model",
        help=f"Path to the whisper.cpp model (default: ~/whisper-models/{M.DEFAULT_MODEL_NAME}, "
             "or $WHISPER_MODEL)."
    )
    parser.add_argument(
        "--whisper-threads", type=int, default=4,
        help="CPU threads for whisper-cli (default: 4; the GPU does most of the work)."
    )
    parser.add_argument(
        "--ocr", action="store_true", default=False,
        help="Retry documents that extract empty with Tesseract OCR via Tika (off by default)."
    )
    parser.add_argument(
        "--retry-empty", action="store_true", default=False,
        help="Re-extract documents whose note sits in _raw_empty as empty_or_scanned_image "
             "or extraction_failed (ignores the legacy failed-file list)."
    )

    parser.add_argument(
        "--no-escalate", action="store_true", default=False,
        help="Do not re-run low-confidence turbo transcripts with ggml-large-v3."
    )
    parser.add_argument(
        "--no-translate", action="store_true", default=False,
        help="Skip the English translation pass for non-English videos."
    )
    parser.add_argument(
        "--translate-model",
        help=f"Path to the large model used for escalation and translation (default: ~/whisper-models/{M.TRANSLATE_MODEL_NAME}, "
             "or $WHISPER_TRANSLATE_MODEL)."
    )

    args = parser.parse_args()

    # A scheduler stopping the run sends SIGTERM: turn it into SystemExit so the
    # finally-blocks still save baselines, stop child processes and delete temp audio.
    import signal
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))

    # ---- --vault: per-vault config/state/logs under <vault>/_state/ ----
    global CLOUD_LOG_FILE, INCOMPATIBLE_LOG_FILE, FAILED_LOG_FILE
    vault_pairs = None
    pairs_base = None
    if args.vault:
        vault = Path(args.vault).expanduser().resolve()
        if not vault.is_dir():
            print(f"Error: vault path does not exist: {vault}", file=sys.stderr)
            sys.exit(1)
        state_dir = vault / "_state"
        log_dir = state_dir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        pairs_file = state_dir / "extract-pairs.json"
        if not pairs_file.exists() and not args.input:
            print(f"Error: no {pairs_file} — create it (the kb-extract skill "
                  f"does this on first run) or pass -i/-o.", file=sys.stderr)
            sys.exit(1)
        if pairs_file.exists():
            try:
                with open(pairs_file, encoding="utf-8") as f:
                    cfg = json.load(f)
            except Exception as exc:
                print(f"Error: unreadable {pairs_file}: {exc}", file=sys.stderr)
                sys.exit(1)
            vault_pairs = {
                "legacy": cfg.get("legacy") or [],
                "sync": cfg.get("sync") or [],
            }
            pairs_base = str(vault)   # relative pair paths resolve against the vault
        if args.summary_out is None:
            args.summary_out = str(log_dir / "last-extract-summary.json")
        if args.state_file == STATE_FILE:
            args.state_file = str(state_dir / "sync_state.json")
        if args.log_file == LOG_FILE:
            args.log_file = str(log_dir / "tika_extraction.log")
        CLOUD_LOG_FILE = str(log_dir / "skipped_onedrive_placeholders.log")
        INCOMPATIBLE_LOG_FILE = str(log_dir / "skipped_incompatible_files.log")
        FAILED_LOG_FILE = str(log_dir / "failed_extractions.log")

    if args.retire_pair:
        if vault_pairs is None:
            print("Error: --retire-pair needs --vault with an extract-pairs.json.", file=sys.stderr)
            sys.exit(2)
        configured_roots = [str(resolve_pair_path(p["output_dir"], pairs_base))
                            for p in vault_pairs["legacy"] + vault_pairs["sync"]
                            if (p.get("output_dir") or "").strip()]
        results, failed = [], False
        for out_dir in args.retire_pair:
            r = retire_pair_baselines(args.state_file, str(resolve_pair_path(out_dir, pairs_base)),
                                      configured_roots, write=args.confirm_retire)
            failed = failed or bool(r.get("error"))
            results.append(r)
        print("RETIRE_SUMMARY_JSON: " + json.dumps({"pairs": results}, ensure_ascii=False))
        sys.exit(1 if failed else 0)

    java_cmd = find_java(args.java_path)
    if not java_cmd:
        print(
            "Error: Could not locate a working Java runtime.\n"
            "       (On macOS /usr/bin/java exists as a stub even with no JDK installed.)\n"
            "       Install one with:  brew install openjdk",
            file=sys.stderr
        )
        sys.exit(1)

    tika_jar = find_tika_jar(args.tika_jar)
    if not tika_jar:
        print(
            "Error: Could not locate tika-app jar file.\n"
            "       Install it with:  brew install tika\n"
            "       Or point at one:  --tika-jar /path/to/tika-app.jar  (or set TIKA_APP_JAR)",
            file=sys.stderr
        )
        sys.exit(1)

    if args.input:
        if not args.output:
            print("Error: When specifying -i/--input, -o/--output is also required.", file=sys.stderr)
            sys.exit(1)
        pair = {"input_dir": args.input.strip(), "output_dir": args.output.strip()}
        legacy_pairs = [pair] if args.mode == "legacy" else []
        sync_pairs = [pair] if args.mode == "sync" else []
        pairs_base = None   # -i/-o are shell paths: relative to the current directory
    elif vault_pairs is not None:
        legacy_pairs = vault_pairs["legacy"] if args.only in ("legacy", "both") else []
        sync_pairs = vault_pairs["sync"] if args.only in ("sync", "both") else []
    else:
        legacy_pairs = DIRECTORIES if args.only in ("legacy", "both") else []
        sync_pairs = SYNC_DIRECTORIES if args.only in ("sync", "both") else []

    if not legacy_pairs and not sync_pairs:
        print("Error: No input/output directories defined in DIRECTORIES / SYNC_DIRECTORIES config or CLI args.", file=sys.stderr)
        sys.exit(1)

    process_directories(
        legacy_pairs=legacy_pairs,
        sync_pairs=sync_pairs,
        java_cmd=java_cmd,
        tika_jar=tika_jar,
        num_threads=args.threads,
        overwrite=args.force,
        log_file=args.log_file,
        include_cloud_files=args.include_cloud_files,
        state_file=args.state_file,
        prune=args.prune,
        pairs_base=pairs_base,
        transcribe=not args.no_transcribe,
        media_only=args.media_only,
        whisper_model=args.whisper_model,
        whisper_threads=args.whisper_threads,
        ocr=args.ocr,
        retry_empty=args.retry_empty,
        translate=not args.no_translate,
        translate_model=args.translate_model,
        escalate=not args.no_escalate,
        # absolute, so a one-off -i/-o run (pairs_base = cwd) still compares correctly
        configured_pairs=([{"output_dir": str(resolve_pair_path(p["output_dir"], str(vault)))}
                           for p in vault_pairs["legacy"] + vault_pairs["sync"]
                           if (p.get("output_dir") or "").strip()]
                          if vault_pairs is not None else None),
        summary_file=args.summary_out,
    )


if __name__ == "__main__":
    main()
