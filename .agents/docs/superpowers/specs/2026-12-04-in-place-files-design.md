# In-Place Local Files — Design

**Date:** 2026-12-04
**Status:** Approved
**Builds on:** `2026-12-04-local-files-design.md` (including its revisions)

## Problem

Every `files` entry is copied into `<out>/files/<project>/`. When the packages
already live inside the tree the web server serves, the copy duplicates them
for nothing. An entry should be able to say "serve these where they sit".

## Decisions

- **Per-entry opt-in.** A `files` entry is a string (copied, unchanged) or a
  mapping `{path: <string>, in_place: <bool>}`; `in_place` defaults to false.
- **In-place files must be inside `--out`**, in a subdirectory of it, and not
  under the reserved `simple/`, `files/` or `_assets/` trees. Checked by the
  CLI (the config does not know `--out`) before any network request.
- **Sidecars are written beside the wheel** when `metadata` is on.
- **Private indexes:** the nginx target gates each in-place directory under
  `assets: redirect`; the Cloudflare Worker already authenticates everything.
- **No immutable caching** for in-place files: nothing stops them changing.

## Config

```yaml
files:
  - ./dist                 # copied to <out>/files/
  - path: ./site/wheels    # linked where it sits
    in_place: true
```

`path` obeys every rule a string entry does (directory, file, glob, relative
to the config file, hidden files, symlinks, sorting). `Config.files` stays the
ordered tuple of every resolved path; a new
`Config.files_in_place: frozenset[Path]` holds the subset served in place.

Validation errors (`{path}` is the config file):

- `{path}: 'files' entries must be strings or mappings, got {entry!r}`
  (replaces the old "must be strings" message)
- `{path}: files entry {entry!r} has unknown key(s): {names}`
- `{path}: files entry {entry!r} needs a 'path' string`
- `{path}: files entry {entry_path!r}: 'in_place' must be true or false`
- `{path}: {file} is listed both in place and to be copied`

All existing `files` errors apply to the mapping's `path` unchanged.

## CLI

For each in-place file, with `root = out.resolve()`:

- not inside `root` → `error: in-place file {file} is not inside the output
  directory {out}`
- directly in `root` → `error: in-place file {file} must be in a subdirectory
  of the output directory {out}`
- first path component is `simple`, `files` or `_assets` → `error: in-place
  file {file} is inside the reserved '{name}/' directory of {out}`

The existing filter that ignores `files` paths under `--out` applies to copied
paths only. The CLI passes `collect_projects` a mapping of in-place path to
its site-relative POSIX path. `RedirectError` raised by a target's `emit` is
reported as `error: {error}` instead of escaping.

## Index

- `FileEntry` gains `site_path: str` — the POSIX path of an in-place file
  relative to the site root (`wheels/foo-1.0-py3-none-any.whl`), `""`
  otherwise. `index.is_in_place(entry)` reads it tolerantly, like `is_local`.
  An in-place entry is also local (`local_path` set).
- `collect_projects(..., in_place: Mapping[Path, str] = {})`; an in-place
  entry's `url` is `../../` + the URL-quoted `site_path`.
- `copy_local_files` skips in-place entries.
- `extract_metadata` reads an in-place wheel at its own location and writes
  `<wheel>.metadata` beside it, leaving an identical existing sidecar
  untouched; `local_only=True` covers in-place wheels too.
- `index.in_place_directories(projects) -> tuple[str, ...]`: the sorted,
  unique site-relative directories holding in-place files.

Everything else (duplicates, yank, exclude, filename rules, precedence) is
unchanged.

## Targets

- **nginx, `redirect`:** after the `/files/` block, one
  `location ^~ /<dir>/` block per in-place directory with the same
  `auth_basic` directives and `try_files $uri =404`. A directory that does not
  fully match `[A-Za-z0-9._/-]+`, or contains a `..` segment, raises
  `RedirectError` naming it.
- **nginx, other modes; static:** unchanged.
- **cloudflare, `link`/`mirror`:** per in-place directory, a
  `/<dir>/*.metadata` rule setting `Content-Type: application/octet-stream`.
  No `Cache-Control` rule for in-place files.
- **cloudflare, `redirect`:** the Worker types any 200 whose path ends in
  `.whl.metadata` as `application/octet-stream`; only `/files/` and extracted
  `_assets` sidecars get the immutable policy.

## Limitation (documented)

A file that changes in place after the build leaves the index advertising a
stale hash until the next build. Copied files are snapshotted and verified;
in-place files cannot be.

## Testing

Config: both entry shapes, each new error, mixing, conflict. Index: URL,
`site_path`, no copy, sidecar beside the wheel and left alone when identical,
`in_place_directories`. CLI: the three location errors, an end-to-end build
whose links resolve to the files on disk, mixed copied + in-place, the
copied-only output filter. Targets: nginx blocks and the refusal, cloudflare
rules. Worker: the `.whl.metadata` type outside `/files/`.

## Revisions made during review

Where these differ from the sections above, these are what the code does.

1. **Every configured in-place directory is gated, not only those with
   surviving entries.** `SiteContext` gained
   `in_place_directories: tuple[str, ...] = ()`: the sorted, unique
   site-relative POSIX directories of all configured in-place files, computed
   by the CLI from the mapping `_in_place_site_paths` returns. The nginx and
   cloudflare targets read it. A directory whose files were all excluded, lost
   a duplicate-filename contest or were skipped for an unsafe name previously
   got no `location` block and was served without auth under
   `assets: redirect`. `index.in_place_directories(projects)` is removed, so
   there is one source of truth.
2. **Unsafe in-place directory names are refused early, for every redirect
   build.** With the location errors — before the token check and any request
   — the CLI refuses, when `assets` is `redirect`, any in-place directory not
   fully matching `[A-Za-z0-9._/-]+`: `error: in-place directory
   {directory!r} cannot be password-protected under 'assets: redirect'; use
   only letters, digits, '.', '_' and '-' in its path`. The nginx target keeps
   its own check in `emit` as defence in depth; through the CLI it no longer
   fires.
3. **In-place wins over a copied glob or directory scan.** A file reached by
   an in-place entry and by a copied glob or directory is in place, whatever
   the entry order, and keeps the position of its first occurrence in
   `Config.files`. `is listed both in place and to be copied` remains only
   when a copied entry names that exact file literally.
4. **On-disk case must match.** For each in-place file the CLI walks the
   components from the output root down and requires each to appear exactly
   in `os.listdir` of its parent (cached per directory), else `error: in-place
   file {file} does not match the case of the path on disk ({actual})`.
   Raised after the three location errors for the same file. Separately, an
   `--out` spelled in another case than the config path is recognised as the
   same directory (`os.path.samefile` on the file's ancestor at the output
   root's depth) instead of producing a false "not inside the output
   directory"; the filter for copied paths under `--out` uses the same test.
5. **A differing sidecar beside an in-place wheel is replaced with a
   warning.** `extract_metadata` prints `warning: {site_path}.metadata
   replaced: it did not match the wheel's metadata` before writing. No
   warning for copies under `files/`, identical sidecars, or a first write.
6. **The "ignoring files under the output directory" warning is split.**
   Copied paths under `<out>/files/` keep `they are copies written by an
   earlier build`; other copied paths under `--out` get `to index files where
   they sit, list them with 'in_place: true'`. Both may appear in one build.
7. **Small items.** `index.has_local_files` is renamed
   `index.has_copied_files`, with the old name kept as an alias;
   `index.quote_site_path` is the one helper that URL-quotes a site path, used
   by the index links and the cloudflare `_headers` rules; the
   reserved-directory check is tested to ignore case.

Documented limitation added: a symlink elsewhere in the served tree that
points into an in-place directory is a second, ungated URL for the same
packages under nginx — the build gates the real directory only.
