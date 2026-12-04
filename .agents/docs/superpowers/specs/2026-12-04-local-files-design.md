# Local Files Source — Design

**Date:** 2026-12-04
**Status:** Approved

## Problem

An index can only be built from GitHub release assets. There is no way to
index wheels and sdists that already sit in a directory — a `dist/` folder a
workflow just built, a vendored wheelhouse, a one-off file that was never
released.

## Decisions

- **A new top-level `files` key**, a sibling of `repositories`. Config-only:
  no command line flag, like every key but `--mirror` and `--target`.
- **Entries are literal paths or globs.** An entry containing any of `*`, `?`
  or `[` is a glob; anything else is a literal path. This is the same
  detection rule `repositories` uses (`config.is_pattern`).
- **Local files are always copied into the site**, at
  `<out>/files/<project>/<filename>`, whatever `assets` is. `assets` keeps
  governing GitHub-sourced files only, so `files` and `repositories` mix under
  `link`, `mirror` and `redirect`.
- **Duplicate precedence follows key order in the YAML.** Whichever of `files`
  and `repositories` is written first is collected first, and the existing
  first-occurrence-wins rule (with its stderr warning) decides. YAML does not
  guarantee mapping order semantically, so a key-sorting formatter can flip
  precedence; this is documented, and the duplicate warning names the loser.
- **`files` without `repositories` is a files-only build.** It does not fall
  back to `$GITHUB_REPOSITORY` — Actions always sets that, which would make a
  files-only build impossible in CI — and it needs no token.
- **Validation happens in `config.load`**, which stays network-free; touching
  the local filesystem there has precedent (`templates`).

## Config

```yaml
files:
  - ./dist                              # directory, scanned non-recursively
  - ./extra/foo-1.0-py3-none-any.whl    # single wheel or sdist
  - wheelhouse/**/*.whl                 # glob; ** recurses
repositories:                           # optional; written second, so it loses ties
  - yourorg/lib-one
```

All entries resolve relative to the directory containing the config file.

| Entry | Resolves to | Error when |
|---|---|---|
| literal directory | every `*.whl` and `*.tar.gz` directly inside, sorted by name | directory holds no packages |
| literal file | that file | it is not a `.whl` or `.tar.gz` |
| literal, missing | — | always |
| glob | matched regular files that are packages, sorted; matched directories are not descended into, other matches skipped silently | no package matched |

A real path containing `*`, `?` or `[` must be escaped glob-style (`[[]`).

Resolved paths are concatenated in entry order and de-duplicated by resolved
path (the same file reached through two entries is one file, silently). Two
*different* paths with the same filename are both kept; collection resolves
them first-wins with the usual duplicate warning.

### `Config` fields

```python
files: tuple[Path, ...] = ()
"""Resolved, absolute package paths from the 'files' key, in precedence order."""
files_first: bool = True
"""True when 'files' precedes 'repositories' in the config, or either is absent."""
```

`files` joins `_KNOWN_KEYS`. `files_first` is read from the key order of the
dict `yaml.safe_load` returns.

### New validation errors

- `{path}: 'files' must be a non-empty list of paths`
- `{path}: 'files' entries must be strings, got {entry!r}`
- `{path}: files entry {entry!r} not found: {resolved}`
- `{path}: files entry {entry!r} is not a wheel (.whl) or sdist (.tar.gz)`
- `{path}: files entry {entry!r} contains no wheels or sdists`
- `{path}: files entry {entry!r} matched no wheels or sdists`

## Collection (`index.py`)

`FileEntry` gains `local_path: str` — the absolute source path, `""` for a
GitHub asset; internal, never emitted.

`collect_projects` gains keyword arguments `files: Sequence[Path] = ()` and
`files_first: bool = True`. Local files and releases feed the same `seen` set
and the same filter logic, in the configured order. For a local file:

| Field | Value |
|---|---|
| `sha256` | hashed from the file (always; `missing_digest` and `defer_hash` do not apply) |
| `size` | `stat().st_size` |
| `upload_time` | mtime, UTC, RFC 3339 — imperfect in CI, but omitting it makes uv's `exclude-newer` drop the file |
| `url` | `../../files/<project>/<filename>` |
| `api_url`, `metadata_api_url`, `source_repo` | `""` |
| `core_metadata` | `False` until extraction |
| `yanked` | from `filters`, as for any file |

`exclude` drops local files before the duplicate bookkeeping, as for assets.
Names failing `_unsafe_name` are skipped with the existing warning. The
duplicate warning for a local loser names its path instead of a URL.

New functions:

- `copy_local_files(projects, out_dir)` — copies each entry with a
  `local_path` to `out_dir/files/<project>/`, reusing an existing destination
  whose sha256 matches; copies via a `.part` file like `mirror_files`.
- `has_local_files(projects) -> bool` — for targets.

Changed to skip entries with a `local_path`: `mirror_files`, `redirect_urls`,
`write_manifest`, `extract_missing_metadata`, `metadata_coverage`.

`extract_metadata` gains `local_only: bool = False`. Under `mirror` the
existing call already covers local files (they are in `files/`); under `link`
and `redirect` the CLI calls it with `local_only=True` when `metadata` is on.
A `.metadata` file in the source directory is ignored; the sidecar is always
extracted from the wheel.

## CLI

- `_resolve_config`: with `--config`, when `cfg.files` is set and
  `repositories` is absent, `repositories` stays empty — no
  `$GITHUB_REPOSITORY` fallback, no error. `url` derivation is unchanged.
- The token is required only when `repositories` is non-empty; the check moves
  after config resolution.
- Order of work: collect → `copy_local_files` → the existing per-mode branch →
  local metadata extraction (non-mirror modes) → `write_site` → target.
- The empty-index error names both sources: `no package assets found in
  'files' or in releases of ...`.
- `OSError` from copying is reported as `error: copying {path} failed: ...`,
  exit 1.

## Targets

Local files live at `/files/`, a path only `mirror` used before.

- **cloudflare, `link`/`mirror`:** the `/files/*` header rules are written
  when `assets == "mirror"` **or** `has_local_files(projects)`.
- **cloudflare, `redirect`:** every response already comes from the Worker,
  behind its auth, so `/files/` is gated with the pages (under `auth: github`,
  by the gate repository — anyone who passes the gate can download local
  files). The Worker is changed to serve `/files/*` with the immutable cache
  policy and `.metadata` under it as `application/octet-stream`, instead of
  the 5-minute page policy.
- **nginx, `redirect`:** only `/_assets/` is behind `auth_basic` today, so
  `/files/` would be served open. When `has_local_files(projects)`, the
  snippet gains a `location ^~ /files/` block with the same `auth_basic`
  directives. `_asset_map` skips local entries.
- **nginx, `link`/`mirror`** and **static:** unchanged; `/files/` is public,
  as mirrored files already are.

## Testing

- `test_config.py`: each entry shape, each error, de-duplication, relative
  resolution, `files_first` both ways and with one key absent.
- `test_index.py`: local entry fields, hashing, exclusion, yanking, duplicate
  resolution in both orders, `copy_local_files` reuse and replacement, every
  skip in the GitHub-only functions, `extract_metadata(local_only=True)`.
- `test_cli.py`: files-only build with no token and `GITHUB_REPOSITORY` set;
  mixed build under each `assets` mode; token still required with
  repositories; empty-index message.
- `test_targets.py`: cloudflare `_headers` under `link` with local files;
  nginx `/files/` block under redirect with and without local files; asset map
  skips local entries.
- `tests/worker/worker.test.mjs`: `/files/` cache policy and `.metadata`
  content type, behind auth in both modes.

## Documentation

- `reference/configuration.rst`: `files` section, summary row, key count
  ("thirteen" → "fourteen"), validation errors, complete example, and notes
  under `repositories` (fallback rule), `assets`, `metadata`.
- `reference/cli.rst`: token requirement, new runtime errors.
- `reference/targets.rst`: `/files/` behavior per target.
- New how-to `how-to/index-a-directory.rst`, linked from the how-to index.
- `changelog.rst` entry; README and AGENTS.md one-line descriptions mention
  directories.

## Out of scope

- A command line flag for `files`.
- Remote sources (URLs, buckets) and linking to files hosted elsewhere.
- Pruning files removed from a source directory out of `<out>/files/` —
  mirrored files are not pruned either.
- Using `.metadata` sidecars found beside local wheels.

## Revisions made during implementation review

These supersede the sections above where they differ.

- **Two more validation errors:** `'files' entries must not be empty` (an empty
  or whitespace-only entry used to scan the config directory) and
  `cannot read files entry {entry!r}: {error}` (an `OSError` while resolving).
- **Symlinks:** a symlinked package keeps the link's own filename; directories
  above it are resolved, which is what de-duplication compares.
- **Hidden files** are not picked up by a directory entry or a wildcard.
  Matches within an entry sort by POSIX path, the same on every platform.
- **`copy_local_files` verifies the copy** against the hash taken at
  collection and fails the build on a mismatch; it warns when it replaces an
  existing copy that had different content (immutable cache policy).
- **`index.LocalFileError`** is raised when a local file cannot be read at
  collection, so network `OSError`s are not reported as local-file failures.
  A failed local sidecar write is reported rather than raised.
- **nginx gates `/files/` in every `assets: redirect` build**, not only when
  the build has local files: `<out>/files/` is never pruned, so files left by
  an earlier build must not become public when `files` is removed.
- **CLI order:** local files are copied and their metadata extracted before
  the per-mode branch (mirror-mode extraction needs them in place).
- **Known limitation, documented:** under `assets: mirror` with a reused
  output directory, a leftover local copy can satisfy a digest-less release
  asset of the same filename.
- **Files under the output directory are ignored.** The CLI drops every
  `cfg.files` path inside `out.resolve()` before collection and prints
  `warning: ignoring {n} file(s) under the output directory {out}; they are
  copies written by an earlier build`. A recursive glob beside `--out`
  otherwise matches the site's own `files/` copies on the second build, which
  sort first and shadow the sources (a deleted or rebuilt package served
  stale). `Config.files` is left as loaded, so the empty-index error still
  names `'files'`.
- **Local filenames are restricted to `[A-Za-z0-9._+-]+` with a non-empty
  project name.** `_collect_local` warns and skips anything else (`#`, `?`, a
  space, a newline; `-1.0.tar.gz`, whose page would overwrite
  `simple/index.html`). GitHub sanitises asset names and a directory does not;
  the release-asset loop is unchanged, and the `unsafe name` check keeps its
  own message.
