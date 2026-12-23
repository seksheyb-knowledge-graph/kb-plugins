# Vendored producer scripts

Copied from `plugins/wiki-pipeline/scripts/` at commit `5d24a39` (wiki-pipeline 4.0.0).
Logic is unchanged. Only the lines listed below differ from the source; re-diff
against the source after any wiki-pipeline change.

## tika_to_md.py (3 hunks)

- L55 comment: "(wiki-pipeline plugin)" -> "(kb-pipeline plugin)".
- L1304 `--vault` help: "Path to a knowledge vault." -> "Path to the kb dir (<Knowledge Base>/kb)."
- L1421 error text: "the wiki-extract skill" -> "the kb-extract skill".

The `--vault` flag name is kept so wiki-pipeline's callers and these scripts stay interchangeable.
`resolve_pair_path` (L735) resolves relative pair paths against the `--vault` dir, so with
`--vault <Knowledge Base>/kb` pairs like `_raw/sales/...` land in the kb. Pair dicts are read
with `.get("input_dir")` / `.get("output_dir")`, so extra keys such as `"library"` are ignored.

kb-pipeline's copy **diverges on purpose** (backlog items 44, 46, 47; wiki-pipeline is unchanged). Do not re-sync it over these:
- `path_under`, `note_under_any`, `find_orphans`, `retire_pair_baselines` (new):
  orphans matched on path boundaries (the old string prefix let
  `_raw/x/case-studies` claim `_raw/x/case-studies-ssot`) and tagged
  `orphan_reason` (`source_deleted` | `source_root_missing` | `pair_removed`);
  `--prune` deletes `source_deleted` only.
- `process_directories` takes `configured_pairs` and `summary_file`; tasks carry
  `change` (new|changed); the summary adds `legacy_queued`, `orphan_counts`,
  `new_notes`, `changed_notes`, `summary_file`. `worker_consumer` / `run_media`
  take `written`.
- `main`: `--retire-pair`, `--confirm-retire`, `--summary-out` (default
  `<vault>/_state/logs/last-extract-summary.json`).

## media_extract.py (3 hunks)

- L5 docstring: "temp dir outside the vault" -> "outside the kb".
- L15 docstring: "two vaults scheduled" -> "two kb runs scheduled".
- L38-39: two added comment lines. The lock path `~/Library/Caches/wiki-pipeline/transcribe.lock`
  (`CACHE_DIR`) is deliberately unchanged, so kb-pipeline and wiki-pipeline never transcribe at the same time.

## sessions_to_md.py (8 hunks)

- L6, L9, L12 docstring: "vault's session raw root / wiki-capture / wiki-ingest" -> "kb raw tree's session root / kb-capture / kb-ingest".
- L29: `DEFAULT_OUT_ROOT = "_raw/Cowork Sessions"` -> `"_raw/my/Cowork Sessions"`.
- L506 argparse description: "vault raw note" -> "kb raw note".
- L507 `--vault` help: now "kb dir, <Knowledge Base>/kb (required unless --list)".
- L514 `--out-root` help: "vault-relative" -> "kb-relative".
- L598 comment: "wiki-ingest" -> "kb-ingest".

Not changed on purpose: a comment at L420 that says "vault" and the `--vault` flag name.
