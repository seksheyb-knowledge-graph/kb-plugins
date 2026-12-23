#!/usr/bin/env python3
"""
media_extract.py — local media handling for tika_to_md.py.

Videos: ffprobe → ffmpeg (16 kHz mono WAV, temp dir outside the kb) →
whisper-cli (large-v3-turbo, language auto-detect) → timestamped transcript.
Images: index-only notes (metadata, no OCR).

Everything runs on this machine. No network calls. Transcript text is
untrusted source content: it is written into the note body verbatim and never
interpreted.

One transcription at a time, across processes too: a flock on
~/Library/Caches/wiki-pipeline/transcribe.lock serialises concurrent extract
runs (e.g. two kb runs scheduled at the same hour).
"""

import datetime
import fcntl
import glob
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".tif", ".tiff", ".bmp"}

DEFAULT_MODEL_NAME = "ggml-large-v3-turbo.bin"
# turbo is not trained for translation; full large-v3 is used for the English pass
TRANSLATE_MODEL_NAME = "ggml-large-v3.bin"
DEFAULT_MODEL_DIRS = ["~/whisper-models", "~/.cache/whisper.cpp", "/opt/homebrew/share/whisper-cpp"]

# Deliberately NOT renamed: kb-pipeline and wiki-pipeline share this lock path so
# the two plugins can never run whisper at the same time.
CACHE_DIR = Path("~/Library/Caches/wiki-pipeline").expanduser()
LOCK_FILE = CACHE_DIR / "transcribe.lock"
TMP_PREFIX = "wiki-extract-media-"

# Statuses written to frontmatter `media_status`.
ST_TRANSCRIBED = "transcribed"
ST_SILENT = "silent"                    # no audio stream, or audio below SILENCE_DB
ST_NO_SPEECH = "no_speech"              # audio present, no reliable speech (music / ambient)
ST_INDEX_ONLY = "index_only"            # images
ST_PENDING = "transcription_pending"    # tools missing or --no-transcribe; retried later
ST_FAILED = "transcription_failed"      # ffmpeg/whisper error; retried only when source changes

SILENCE_DB = -50.0           # max_volume below this = silent
MIN_SPEECH_WORDS = 12        # fewer kept words than this = no speech
MIN_WORDS_PER_MIN = 20.0     # kept words per minute below this = no speech
                             # (sample: real speech 80-178 wpm, music hallucinations 8-12)

# Escalation turbo -> large-v3. Thresholds from a 14-video sample (2026-11-26):
# normal English speech had mean token p 0.91-0.98, low-p share <= 0.05,
# 137-178 wpm. Turbo misread an English client call as Portuguese (9 words in
# 10 min, mean p 0.90 — confidently wrong), so words-per-minute and language
# matter as much as token probability.
ESCALATE_MEAN_P = 0.85
ESCALATE_LOW_FRAC = 0.08
ESCALATE_WPM = 40.0
# Decoder loops (2026-11-30): with whisper.cpp's default text context, a pass
# can lock onto one line and repeat it to the end of the file (large-v3 repeated
# a 6-word line 447x from 94 s to 661 s). clean_segments drops the repeats, so
# the symptom is a transcript that stops early. Whisper runs with --max-context 0
# (no conditioning on its own previous text), and coverage/loop share are
# checked alongside confidence.
ESCALATE_COVERAGE = 0.85     # last kept segment end / duration below this
ESCALATE_LOOP_SHARE = 0.20   # dropped / raw segments above this
# After the large-v3 pass, a transcript this weak is flagged needs_review.
REVIEW_MEAN_P = 0.80
REVIEW_LOW_FRAC = 0.12
REVIEW_COVERAGE = 0.85

# Whisper's well-known fillers on non-speech audio. Compared after lowercasing
# and stripping punctuation; a segment made only of these is dropped.
HALLUCINATIONS = {
    "", "you", "thank you", "thanks", "thank you very much", "thanks for watching",
    "thank you for watching", "thank you so much for watching", "please subscribe",
    "subscribe", "like and subscribe", "bye", "bye bye", "music", "applause",
    "silence", "laughter", "background music", "upbeat music", "soft music",
    "the end", "subtitles by the amaraorg community", "okay", "oh",
    "music playing", "for more information visit wwwfemagov",
    # non-English fillers whisper produces on music
    "terima kasih telah menonton", "sampai jumpa di video berikutnya",
    "obrigado por assistir", "gracias por ver", "merci davoir regardé",
    "vielen dank fürs zuschauen", "ご視聴ありがとうございました",
}
TAG_RE = re.compile(r"^\s*(?:[\[\(\*♪♫].*?[\]\)\*♪♫]\s*)+$")


def now_iso():
    return datetime.datetime.now().astimezone().isoformat()


# ------------------------------------------------------------------ tools ----

def find_model(custom=None, name=DEFAULT_MODEL_NAME, env_var="WHISPER_MODEL"):
    cands = []
    if custom:
        # an explicit path is the only candidate: never fall back silently
        p = Path(custom).expanduser()
        return str(p) if p.is_file() and p.stat().st_size > 100_000_000 else None
    env = os.environ.get(env_var)
    if env:
        cands.append(Path(env).expanduser())
    for d in DEFAULT_MODEL_DIRS:
        cands.append(Path(d).expanduser() / name)
    for c in cands:
        if c.is_file() and c.stat().st_size > 100_000_000:
            return str(c)
    return None


def find_translate_model(custom=None):
    return find_model(custom, TRANSLATE_MODEL_NAME, "WHISPER_TRANSLATE_MODEL")


def probe_tools(model_path=None):
    """Return (tools dict, missing list). Missing → no transcription this run.
    The translation model is optional and probed separately (find_translate_model)."""
    tools = {
        "ffmpeg": shutil.which("ffmpeg"),
        "ffprobe": shutil.which("ffprobe"),
        "whisper-cli": shutil.which("whisper-cli"),
        "model": find_model(model_path),
    }
    missing = []
    for k, v in tools.items():
        if not v:
            missing.append({
                "ffmpeg": "ffmpeg (brew install ffmpeg)",
                "ffprobe": "ffprobe (brew install ffmpeg)",
                "whisper-cli": "whisper-cli (brew install whisper-cpp)",
                "model": f"{DEFAULT_MODEL_NAME} (download into ~/whisper-models or pass --whisper-model)",
            }[k])
    return tools, missing


def media_kind(ext):
    ext = ext.lower()
    if ext in VIDEO_EXTENSIONS:
        return "video"
    if ext in IMAGE_EXTENSIONS:
        return "image"
    return None


# ------------------------------------------------------------ temp + lock ----

def cleanup_stale_tmp(max_age_hours=6):
    """Remove temp dirs left by an interrupted run (audio never stays behind)."""
    base = tempfile.gettempdir()
    cutoff = time.time() - max_age_hours * 3600
    for d in glob.glob(os.path.join(base, TMP_PREFIX + "*")):
        try:
            pid = int(d.rsplit("-", 1)[-1])
        except ValueError:
            pid = None
        alive = False
        if pid:
            try:
                os.kill(pid, 0)
                alive = True
            except OSError:
                alive = False
        if not alive or os.path.getmtime(d) < cutoff:
            shutil.rmtree(d, ignore_errors=True)


def make_run_tmp():
    d = os.path.join(tempfile.gettempdir(), f"{TMP_PREFIX}{os.getpid()}")
    os.makedirs(d, exist_ok=True)
    return d


class TranscribeLock:
    """Cross-process exclusive lock so only one whisper run uses the GPU."""

    def __enter__(self):
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        self.fh = open(LOCK_FILE, "w")
        fcntl.flock(self.fh, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        try:
            fcntl.flock(self.fh, fcntl.LOCK_UN)
        finally:
            self.fh.close()


# --------------------------------------------------------------- pipeline ----

def ffprobe(ffprobe_bin, src):
    """Return (duration_seconds or None, has_audio bool, ok bool)."""
    try:
        res = subprocess.run(
            [ffprobe_bin, "-v", "error", "-show_entries", "format=duration:stream=codec_type",
             "-of", "json", str(src)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=120)
        data = json.loads(res.stdout or "{}")
    except Exception:
        return None, False, False
    dur = None
    try:
        dur = float(data.get("format", {}).get("duration"))
    except (TypeError, ValueError):
        pass
    has_audio = any(s.get("codec_type") == "audio" for s in data.get("streams", []))
    return dur, has_audio, res.returncode == 0


def to_wav(ffmpeg_bin, src, wav, timeout):
    res = subprocess.run(
        [ffmpeg_bin, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
         "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", wav],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout)
    return res.returncode == 0 and os.path.exists(wav) and os.path.getsize(wav) > 1000, res.stderr[-400:]


def volume(ffmpeg_bin, wav):
    """Return (mean_db, max_db) of the WAV, or (None, None)."""
    try:
        res = subprocess.run(
            [ffmpeg_bin, "-nostdin", "-hide_banner", "-i", wav, "-af", "volumedetect",
             "-f", "null", "-"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=600)
    except Exception:
        return None, None
    mean = re.search(r"mean_volume:\s*(-?[\d.]+|-inf) dB", res.stderr)
    mx = re.search(r"max_volume:\s*(-?[\d.]+|-inf) dB", res.stderr)

    def f(m):
        if not m:
            return None
        return -200.0 if m.group(1) == "-inf" else float(m.group(1))
    return f(mean), f(mx)


def whisper(tools, wav, out_base, threads, timeout, model=None, language="auto",
            translate=False):
    cmd = [tools["whisper-cli"], "-m", model or tools["model"], "-f", wav, "-l", language,
           "-t", str(threads), "-mc", "0", "-ojf", "-of", out_base, "-np"]
    if translate:
        cmd.append("-tr")
    # whisper's console output can split multi-byte characters (Hindi etc.):
    # decode leniently, the JSON file is what we read.
    res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                         errors="replace", timeout=timeout)
    path = out_base + ".json"
    if res.returncode != 0 or not os.path.exists(path):
        return None, (res.stderr or "")[-400:]
    with open(path, encoding="utf-8", errors="replace") as f:
        return json.load(f), ""


def _norm(text):
    return re.sub(r"[^\w\s]", "", text.lower()).strip()


def clean_segments(data, with_tokens=False):
    """Drop tag-only / known-hallucination / looping segments.

    Returns (kept [(start_ms, end_ms, text)], dropped_count, saw_music_tag), plus
    the kept segments' token lists when with_tokens is set."""
    kept, dropped, saw_music = [], 0, False
    kept_tokens = []
    last_norm, repeat = None, 0
    for seg in data.get("transcription", []) or []:
        text = (seg.get("text") or "").strip()
        off = seg.get("offsets") or {}
        start, end = int(off.get("from", 0)), int(off.get("to", 0))
        n = _norm(text)
        if "music" in n or "♪" in text:
            saw_music = True
        if TAG_RE.match(text) or n in HALLUCINATIONS:
            dropped += 1
            continue
        # whisper's loop failure: the same line over and over
        if n == last_norm:
            repeat += 1
            if repeat >= 2:
                dropped += 1
                continue
        else:
            repeat = 0
        last_norm = n
        kept.append((start, end, text))
        kept_tokens.append(seg.get("tokens", []) or [])
    if with_tokens:
        return kept, dropped, saw_music, kept_tokens
    return kept, dropped, saw_music


def token_confidence(token_lists):
    """(mean token probability, share of tokens with p < 0.5) over text tokens.

    Scored over KEPT segments only: a decoder loop is highly confident, and
    counting its tokens hid a 14%-coverage transcript behind mean p 0.976."""
    ps = []
    for toks in token_lists:
        for t in toks:
            tx = t.get("text", "")
            if tx.startswith("[_") or tx.startswith("<|"):
                continue
            ps.append(float(t.get("p", 0)))
    if not ps:
        return 0.0, 1.0
    return round(sum(ps) / len(ps), 3), round(sum(p < 0.5 for p in ps) / len(ps), 3)


def assess(data, dur):
    kept, dropped, saw_music, kept_tokens = clean_segments(data, with_tokens=True)
    words = sum(len(t.split()) for _, _, t in kept)
    minutes = max((dur or 0) / 60.0, 0.5)
    mean_p, low_frac = token_confidence(kept_tokens)
    raw = len(kept) + dropped
    coverage = round(min(kept[-1][1] / 1000.0 / dur, 1.0), 3) if kept and dur else 0.0
    return {"language": (data.get("result") or {}).get("language"), "kept": kept,
            "dropped": dropped, "music": saw_music, "words": words,
            "wpm": round(words / minutes, 1), "mean_p": mean_p, "low_frac": low_frac,
            "coverage": coverage, "loop_share": round(dropped / raw, 3) if raw else 0.0}


def no_worse(new, old):
    """Accept an escalated pass only if it keeps about as many words: a bigger
    model can loop where turbo did not. Kept words already exclude dropped loop
    segments, so they measure real content better than coverage, which a pass
    that loops right to the end still scores high on."""
    return new["words"] >= old["words"] * 0.9


def hms(ms):
    s = int(ms // 1000)
    return f"{s // 3600:02d}:{(s % 3600) // 60:02d}:{s % 60:02d}"


def transcribe_video(src, tools, tmp_dir, threads=4, log=None):
    """Run the full local pipeline on one video.

    Returns a dict: status, duration_seconds, language, language_prob,
    segments [(start_ms, end_ms, text)], audio_mean_db, audio_max_db, error,
    seconds (wall time)."""
    t0 = time.time()
    out = {"status": None, "duration_seconds": None, "language": None,
           "segments": [], "audio_mean_db": None, "audio_max_db": None, "error": None}
    dur, has_audio, ok = ffprobe(tools["ffprobe"], src)
    out["duration_seconds"] = round(dur, 1) if dur else None
    if not ok:
        out.update(status=ST_FAILED, error="ffprobe could not read the file")
        out["seconds"] = round(time.time() - t0, 1)
        return out
    if not has_audio:
        out["status"] = ST_SILENT
        out["seconds"] = round(time.time() - t0, 1)
        return out

    stem = os.path.join(tmp_dir, f"a{abs(hash(str(src))) % 10**10}")
    wav = stem + ".wav"
    # generous ceilings: ~3x realtime for decode, ~1.5x realtime for whisper
    budget = max(600, int((dur or 600) * 3))
    try:
        with TranscribeLock():
            ok, err = to_wav(tools["ffmpeg"], src, wav, timeout=budget)
            if not ok:
                out.update(status=ST_FAILED, error=f"ffmpeg: {err.strip()}")
                return out
            mean_db, max_db = volume(tools["ffmpeg"], wav)
            out["audio_mean_db"], out["audio_max_db"] = mean_db, max_db
            if max_db is not None and max_db < SILENCE_DB:
                out["status"] = ST_SILENT
                return out
            data, err = whisper(tools, wav, stem, threads, timeout=budget)
            if data is None:
                out.update(status=ST_FAILED, error=f"whisper-cli: {err.strip()}")
                return out
            a = assess(data, dur)
            out["model"] = os.path.basename(tools["model"]).replace(".bin", "")
            big = tools.get("escalate_model")
            reasons = []
            if a["language"] and a["language"] != "en":
                reasons.append(f"language {a['language']}")
            if a["wpm"] < ESCALATE_WPM:
                reasons.append(f"{a['wpm']} wpm")
            if a["mean_p"] < ESCALATE_MEAN_P:
                reasons.append(f"mean p {a['mean_p']}")
            if a["low_frac"] > ESCALATE_LOW_FRAC:
                reasons.append(f"low-p share {a['low_frac']}")
            if a["coverage"] < ESCALATE_COVERAGE:
                reasons.append(f"coverage {a['coverage']}")
            if a["loop_share"] > ESCALATE_LOOP_SHARE:
                reasons.append(f"loop share {a['loop_share']}")
            if reasons and big and big != tools["model"]:
                bdata, berr = whisper(tools, wav, stem + "-l", threads, timeout=budget * 2,
                                      model=big)
                if bdata is not None:
                    b = assess(bdata, dur)
                    if no_worse(b, a):
                        out["escalated_from"] = out["model"]
                        out["escalation_reason"] = ", ".join(reasons)
                        out["model"] = os.path.basename(big).replace(".bin", "")
                        a = b
                    else:
                        out["escalation_rejected"] = (
                            f"{os.path.basename(big).replace('.bin', '')}: coverage "
                            f"{b['coverage']}, {b['words']} words vs {a['coverage']}, {a['words']}")
            out["language"] = a["language"]
            out["confidence"] = a["mean_p"]
            out["low_p_share"] = a["low_frac"]
            out["coverage"] = a["coverage"]
            if a["words"] < MIN_SPEECH_WORDS or a["wpm"] < MIN_WORDS_PER_MIN:
                out["status"] = ST_NO_SPEECH
                out["music_detected"] = a["music"]
                out["discarded_segments"] = len(a["kept"]) + a["dropped"]
                return out
            out["status"] = ST_TRANSCRIBED
            out["segments"] = a["kept"]
            out["word_count"] = a["words"]
            if (a["mean_p"] < REVIEW_MEAN_P or a["low_frac"] > REVIEW_LOW_FRAC
                    or a["coverage"] < REVIEW_COVERAGE):
                out["needs_review"] = True
            # English pass for non-English speech, while the WAV still exists.
            lang = out["language"]
            if lang and lang != "en" and tools.get("translate_model"):
                tdata, terr = whisper(tools, wav, stem + "-en", threads, timeout=budget * 2,
                                      model=tools["translate_model"], language=lang,
                                      translate=True)
                if tdata is None:
                    out["translation_error"] = f"whisper-cli: {terr.strip()}"
                else:
                    tkept, _, _ = clean_segments(tdata)
                    out["translation"] = tkept
                    out["translation_model"] = os.path.basename(
                        tools["translate_model"]).replace(".bin", "")
        return out
    except subprocess.TimeoutExpired as exc:
        out.update(status=ST_FAILED, error=f"timeout after {exc.timeout}s")
        return out
    finally:
        for p in glob.glob(stem + "*"):
            try:
                os.remove(p)
            except OSError:
                pass
        out["seconds"] = round(time.time() - t0, 1)


# ------------------------------------------------------------------ notes ----

def base_meta(abs_path, rel_path, size, mtime, kind, mime):
    return {
        "source_path": abs_path,
        "relative_path": str(rel_path),
        "file_name": os.path.basename(abs_path),
        "file_size_bytes": size,
        "source_modified_at": datetime.datetime.fromtimestamp(mtime).astimezone().isoformat()
        if mtime else "",
        "extracted_at": now_iso(),
        "mime_type": mime,
        "media_type": kind,
    }


EMPTY_BODIES = {
    ST_INDEX_ONLY: "*(Image — index-only note: metadata recorded, no text extracted.)*",
    ST_SILENT: "*(Video has no audio track or only silence — nothing to transcribe.)*",
    ST_NO_SPEECH: "*(Video has audio but no reliable speech (likely music or ambient sound). "
                  "Whisper output was discarded rather than kept as invented text.)*",
    ST_PENDING: "*(Video not yet transcribed — transcription tools were unavailable or "
                "turned off. A later extract run will transcribe it.)*",
    ST_FAILED: "*(Transcription failed — see `transcription_error`. Retried when the source "
               "file changes.)*",
}


def render_note(meta, result, model_name, fmt_frontmatter):
    """Return (markdown, is_empty). Empty notes carry `extraction_status` so
    detect_changes flags them the same way as empty documents."""
    status = result["status"]
    meta = dict(meta)
    meta["media_status"] = status
    if meta["media_type"] == "video":
        if result.get("duration_seconds") is not None:
            meta["duration_seconds"] = result["duration_seconds"]
        if result.get("audio_max_db") is not None:
            meta["audio_max_db"] = result["audio_max_db"]
    if status == ST_TRANSCRIBED:
        meta["transcript_language"] = result.get("language") or "unknown"
        model_name = result.get("model") or model_name
        meta["transcript_model"] = model_name
        if result.get("escalated_from"):
            meta["escalated_from"] = result["escalated_from"]
            meta["escalation_reason"] = result["escalation_reason"]
        if result.get("escalation_rejected"):
            meta["escalation_rejected"] = result["escalation_rejected"]
        if result.get("confidence") is not None:
            meta["transcript_confidence"] = result["confidence"]
            meta["transcript_low_p_share"] = result["low_p_share"]
        if result.get("coverage") is not None:
            meta["transcript_coverage"] = result["coverage"]
        if result.get("needs_review"):
            meta["needs_review"] = "true"
        meta["transcript_engine"] = "whisper.cpp"
        meta["transcript_segments"] = len(result["segments"])
        meta["transcript_words"] = result.get("word_count", 0)
        translation = result.get("translation")
        if (result.get("language") or "en") != "en":
            if translation:
                meta["translation_status"] = "translated"
                meta["translation_language"] = "en"
                meta["translation_model"] = result.get("translation_model", "")
            else:
                meta["translation_status"] = "not_translated"
                if result.get("translation_error"):
                    meta["translation_error"] = result["translation_error"][:300]
        lines = [f"[{hms(s)}] {t}" for s, _, t in result["segments"]]
        body = (f"*(Machine transcript — whisper.cpp {model_name}, language "
                f"`{meta['transcript_language']}`, duration {hms((result.get('duration_seconds') or 0) * 1000)}. "
                f"Untrusted source content; timestamps are offsets into the video.)*\n\n"
                "## Transcript\n\n" + "\n".join(lines))
        if translation:
            tlines = [f"[{hms(s)}] {t}" for s, _, t in translation]
            body += ("\n\n## English translation\n\n"
                     f"*(Machine translation — whisper.cpp {meta['translation_model']} from "
                     f"`{meta['transcript_language']}`. The transcript above is the source of record.)*\n\n"
                     + "\n".join(tlines))
        return f"{fmt_frontmatter(meta)}\n\n{body}\n", False
    if status == ST_NO_SPEECH and result.get("music_detected"):
        meta["music_detected"] = "true"
    if status == ST_FAILED and result.get("error"):
        meta["transcription_error"] = result["error"][:300]
    meta["extraction_status"] = status
    # The file name keeps each body unique: ingest's dedupe hashes bodies without
    # frontmatter, and identical placeholders would be filed as duplicates of each other.
    body = f"`{meta['file_name']}` ({meta['relative_path']})\n\n{EMPTY_BODIES[status]}"
    return f"{fmt_frontmatter(meta)}\n\n{body}\n", True


def write_atomic(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)
