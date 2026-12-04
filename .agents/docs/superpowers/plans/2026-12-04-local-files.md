# Local Files Source Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers-extended-cc:subagent-driven-development (recommended) or superpowers-extended-cc:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A `files` config key that indexes wheels and sdists from local paths and globs, alone or alongside `repositories`.

**Architecture:** `config.load` resolves `files` entries to absolute package paths and records whether `files` precedes `repositories`. `index.collect_projects` turns those paths into ordinary `FileEntry` records marked with a `local_path`; a new `copy_local_files` step always copies them to `<out>/files/<project>/`, and every GitHub-only step skips them. Targets learn that `/files/` can exist outside mirror mode.

**Tech Stack:** Python ≥ 3.11, PyYAML, typer, pytest; one Cloudflare Worker (`node --test`); Sphinx docs.

**Spec:** `.agents/docs/superpowers/specs/2026-12-04-local-files-design.md`

**Repository rules (AGENTS.md):** never commit or push — the driver does. Every "checkpoint" step below means: stop, report what changed, leave the tree uncommitted.

---

## File Structure

| File | Change |
|---|---|
| `src/ghr_pypi/config.py` | `files` key, `_files()` resolver, `Config.files`, `Config.files_first` |
| `src/ghr_pypi/index.py` | `FileEntry.local_path`, `is_local`, `has_local_files`, `_collect_local`, `copy_local_files`; skips in GitHub-only functions; `extract_metadata(local_only=)` |
| `src/ghr_pypi/cli.py` | files-only resolution, conditional token, copy + local metadata steps, messages |
| `src/ghr_pypi/targets/cloudflare.py` | `/files/*` header rules when local files exist |
| `src/ghr_pypi/targets/nginx.py` | skip local entries in the map; gated `/files/` location under redirect |
| `src/ghr_pypi/targets/_worker.js` | immutable cache + `.metadata` type under `/files/` |
| `tests/test_config.py`, `tests/test_index.py`, `tests/test_cli.py`, `tests/test_targets.py`, `tests/worker/worker.test.mjs` | new tests |
| `doc/source/reference/{configuration,cli,targets}.rst`, `doc/source/how-to/index-a-directory.rst`, `doc/source/how-to/index.rst`, `doc/source/how-to/private-packages-without-mirroring.rst`, `doc/source/changelog.rst`, `README.md`, `AGENTS.md` | documentation |

Task order: 1 → 2 → 3; 4 and 5 depend on 2; 6 last.

---

### Task 1: `files` config key

**Goal:** `config.load` accepts `files`, resolves it to package paths, and records key order.

**Files:**
- Modify: `src/ghr_pypi/config.py`
- Test: `tests/test_config.py`

**Acceptance Criteria:**
- [ ] Literal directory, literal file and glob entries resolve relative to the config file
- [ ] All six validation errors raise `ConfigError` with the spec's wording
- [ ] The same path reached twice is kept once; order is entry order, sorted within an entry
- [ ] `files_first` is False only when both keys are present and `repositories` comes first

**Verify:** `just test tests/test_config.py` → all pass; `just check-types` → clean

**Steps:**

- [ ] **Step 1: Write the failing tests** — append to `tests/test_config.py`:

```python
def touch(directory: Path, *names: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for name in names:
        (directory / name).write_bytes(b"x")


def test_files_defaults_to_empty(tmp_path):
    cfg = load(write(tmp_path, "repositories: [a/b]\n"))
    assert cfg.files == ()
    assert cfg.files_first is True


def test_files_directory_is_scanned_flat_and_sorted(tmp_path):
    touch(tmp_path / "dist", "b-1.0.tar.gz", "a-1.0-py3-none-any.whl", "notes.txt")
    touch(tmp_path / "dist" / "nested", "c-1.0-py3-none-any.whl")
    cfg = load(write(tmp_path, "files: [./dist]\n"))
    assert cfg.files == (
        (tmp_path / "dist" / "a-1.0-py3-none-any.whl").resolve(),
        (tmp_path / "dist" / "b-1.0.tar.gz").resolve(),
    )


def test_files_single_file(tmp_path):
    touch(tmp_path / "extra", "a-1.0-py3-none-any.whl")
    cfg = load(write(tmp_path, "files: [extra/a-1.0-py3-none-any.whl]\n"))
    assert cfg.files == ((tmp_path / "extra" / "a-1.0-py3-none-any.whl").resolve(),)


def test_files_glob_recurses_and_skips_non_packages(tmp_path):
    touch(tmp_path / "wh" / "one", "a-1.0-py3-none-any.whl", "readme.md")
    touch(tmp_path / "wh" / "two", "b-1.0.tar.gz")
    (tmp_path / "wh" / "dir.whl").mkdir()  # a matched directory is not a package
    cfg = load(write(tmp_path, 'files: ["wh/**/*"]\n'))
    assert [path.name for path in cfg.files] == [
        "a-1.0-py3-none-any.whl",
        "b-1.0.tar.gz",
    ]


def test_files_resolve_against_the_config_directory(tmp_path, monkeypatch):
    touch(tmp_path / "cfg" / "dist", "a-1.0.tar.gz")
    cfg_file = tmp_path / "cfg" / "index.yml"
    cfg_file.write_text("files: [dist]\n")
    monkeypatch.chdir(tmp_path)
    assert load(cfg_file).files == ((tmp_path / "cfg" / "dist" / "a-1.0.tar.gz").resolve(),)


def test_files_dedupes_the_same_path_keeping_first_position(tmp_path):
    touch(tmp_path / "dist", "a-1.0.tar.gz", "b-1.0.tar.gz")
    cfg = load(write(tmp_path, 'files: [dist/b-1.0.tar.gz, dist, "dist/*.tar.gz"]\n'))
    assert [path.name for path in cfg.files] == ["b-1.0.tar.gz", "a-1.0.tar.gz"]


@pytest.mark.parametrize(
    "text, message",
    [
        ("files: []\n", "'files' must be a non-empty list of paths"),
        ("files: dist\n", "'files' must be a non-empty list of paths"),
        ("files: [3]\n", "'files' entries must be strings, got 3"),
        ("files: [missing]\n", "files entry 'missing' not found"),
        ("files: [notes.txt]\n", r"is not a wheel \(.whl\) or sdist \(.tar.gz\)"),
        ("files: [empty]\n", "files entry 'empty' contains no wheels or sdists"),
        ('files: ["empty/*"]\n', "matched no wheels or sdists"),
    ],
)
def test_files_validation_errors(tmp_path, text, message):
    (tmp_path / "empty").mkdir()
    (tmp_path / "notes.txt").write_text("x")
    with pytest.raises(ConfigError, match=message):
        load(write(tmp_path, text))


def test_files_null_is_the_same_as_omitted(tmp_path):
    cfg = load(write(tmp_path, "files:\nrepositories: [a/b]\n"))
    assert cfg.files == ()
    assert cfg.files_first is True


@pytest.mark.parametrize(
    "text, expected",
    [
        ("files: [dist]\nrepositories: [a/b]\n", True),
        ("repositories: [a/b]\nfiles: [dist]\n", False),
        ("files: [dist]\n", True),
        ("title: T\nrepositories: [a/b]\ntitle2: x\n", None),
    ],
)
def test_files_first_follows_key_order(tmp_path, text, expected):
    touch(tmp_path / "dist", "a-1.0.tar.gz")
    if expected is None:  # unknown keys still fail; order logic must not mask it
        with pytest.raises(ConfigError, match="unknown key"):
            load(write(tmp_path, text))
        return
    assert load(write(tmp_path, text)).files_first is expected
```

- [ ] **Step 2: Run and confirm failure**

Run: `just test tests/test_config.py -k files`
Expected: FAIL — `unknown key(s): files` / `Config has no attribute 'files'`

- [ ] **Step 3: Implement** in `src/ghr_pypi/config.py`:

Add `import glob` to the imports. Add `"files",` to `_KNOWN_KEYS` (after `"repositories"`).

Add to `Config`, after `repositories`:

```python
    files: tuple[Path, ...] = ()
    """Resolved, absolute wheel and sdist paths from the ``files`` key, in
    precedence order. Empty when the key was not configured."""
    files_first: bool = True
    """Whether local files are collected before repository releases.

    False only when both keys are present and ``repositories`` is written
    first in the YAML: duplicate filenames resolve first-occurrence-wins, so
    this is the user's precedence choice.
    """
```

Update the `Config` docstring's first paragraph to:

```python
    """Validated build configuration.

    An empty ``repositories`` means the key was not configured, not that the
    index should contain nothing; unless ``files`` is set, the caller must
    supply the repositories from elsewhere.
    """
```

Add above `load`:

```python
_PACKAGE_SUFFIXES = (".whl", ".tar.gz")


def _is_package(candidate: Path) -> bool:
    """Return True for a regular file named like a wheel or sdist."""
    return candidate.name.endswith(_PACKAGE_SUFFIXES) and candidate.is_file()


def _files(path: Path, raw: Any) -> tuple[Path, ...]:
    """Resolve the ``files`` key to absolute package paths.

    An entry with an ``fnmatch`` metacharacter is a glob (``**`` recurses);
    any other is a literal file or a directory scanned non-recursively. Each
    entry's matches are sorted, entries keep their order, and a path reached
    twice keeps its first position.
    """
    if not isinstance(raw, list) or not raw:
        raise ConfigError(f"{path}: 'files' must be a non-empty list of paths")
    base = path.parent.resolve()
    resolved: dict[Path, None] = {}
    for entry in raw:
        if not isinstance(entry, str):
            raise ConfigError(f"{path}: 'files' entries must be strings, got {entry!r}")
        if is_pattern(entry):
            found = sorted(
                candidate
                for match in glob.glob(entry, root_dir=base, recursive=True)
                if _is_package(candidate := (base / match).resolve())
            )
            if not found:
                raise ConfigError(
                    f"{path}: files entry {entry!r} matched no wheels or sdists"
                )
        else:
            target = (base / entry).resolve()
            if target.is_dir():
                found = sorted(
                    candidate for candidate in target.iterdir() if _is_package(candidate)
                )
                if not found:
                    raise ConfigError(
                        f"{path}: files entry {entry!r} contains no wheels or sdists"
                    )
            elif target.is_file():
                if not _is_package(target):
                    raise ConfigError(
                        f"{path}: files entry {entry!r} is not a wheel (.whl) "
                        "or sdist (.tar.gz)"
                    )
                found = [target]
            else:
                raise ConfigError(
                    f"{path}: files entry {entry!r} not found: {target}"
                )
        for candidate in found:
            resolved.setdefault(candidate)
    return tuple(resolved)
```

In `load`, directly after the `repositories` block (before `exclude_repositories`):

```python
    files: tuple[Path, ...] = ()
    if (raw_files := raw.get("files")) is not None:
        files = _files(path, raw_files)
    keys = list(raw)
    # YAML mapping order is the user's precedence choice between the two
    # sources; safe_load preserves it
    files_first = not (
        files and repositories and keys.index("repositories") < keys.index("files")
    )
```

Pass `files=files, files_first=files_first,` to the `Config(...)` call at the end of `load`.

- [ ] **Step 4: Run and confirm pass**

Run: `just test tests/test_config.py` → all pass. Run: `just check-types` → clean. Run: `just fix`.

- [ ] **Step 5: Checkpoint** — report; do not commit.

---

### Task 2: collect, copy and skip local files in `index.py`

**Goal:** Local paths become `FileEntry` records, are copied into the site, and are ignored by every GitHub-only step.

**Files:**
- Modify: `src/ghr_pypi/index.py`
- Test: `tests/test_index.py`

**Acceptance Criteria:**
- [ ] `collect_projects(..., files=, files_first=)` yields local entries with real sha256, size, mtime-based `upload_time`, relative `url`, and `local_path`
- [ ] Duplicates between local files and releases resolve by `files_first`, with the warning
- [ ] `exclude`/`yanked` filters apply to local files
- [ ] `copy_local_files` copies, reuses identical copies, replaces stale ones
- [ ] `mirror_files`, `redirect_urls`, `write_manifest`, `extract_missing_metadata`, `metadata_coverage` skip local entries
- [ ] `extract_metadata(local_only=True)` touches only local wheels
- [ ] No existing test edited except to add a key to a hand-built entry if one breaks

**Verify:** `just test tests/test_index.py` → all pass; `just check-types` → clean

**Steps:**

- [ ] **Step 1: Write the failing tests** — append to `tests/test_index.py` (it already imports `hashlib`, `json`, `pytest`, `index`, `Filters`; add `import os` and `from pathlib import Path` at the top):

```python
LOCAL_WHEEL = "mirrored-7.0.0-py3-none-any.whl"


def local_files(tmp_path, *names, payload=None):
    """Write package files under tmp_path/src and return their paths."""
    source = tmp_path / "src"
    source.mkdir(exist_ok=True)
    paths = []
    for name in names:
        path = source / name
        path.write_bytes(payload if payload is not None else build_wheel_bytes())
        paths.append(path)
    return paths


def test_collect_local_file_entry(tmp_path):
    (path,) = local_files(tmp_path, LOCAL_WHEEL)
    os.utime(path, (1_700_000_000, 1_700_000_000))
    projects = index.collect_projects([], files=[path])
    (entry,) = projects["mirrored"]
    assert entry == {
        "filename": LOCAL_WHEEL,
        "url": f"../../files/mirrored/{LOCAL_WHEEL}",
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "size": path.stat().st_size,
        "upload_time": "2023-11-14T22:13:20Z",
        "api_url": "",
        "core_metadata": False,
        "metadata_api_url": "",
        "source_repo": "",
        "yanked": False,
        "local_path": str(path),
    }
    assert index.is_local(entry)
    assert index.has_local_files(projects)


def test_github_entries_are_not_local():
    projects = index.collect_projects(FIXTURE_RELEASES, hash_url=fake_hash)
    entries = [entry for files in projects.values() for entry in files]
    assert all(entry["local_path"] == "" for entry in entries)
    assert not index.has_local_files(projects)


def test_is_local_tolerates_an_entry_without_the_key():
    # entries built by hand, by tests or plugins, predate the field
    assert not index.is_local(redirect_entry())


def local_duplicate(tmp_path):
    name = "ghr_pypi_demo_lib-1.0.0-py3-none-any.whl"
    return local_files(tmp_path, name), name


def test_local_file_wins_a_duplicate_when_files_come_first(tmp_path, capsys):
    paths, name = local_duplicate(tmp_path)
    projects = index.collect_projects(
        FIXTURE_RELEASES, hash_url=fake_hash, files=paths, files_first=True
    )
    kept = [e for e in projects["ghr-pypi-demo-lib"] if e["filename"] == name]
    assert len(kept) == 1 and index.is_local(kept[0])
    assert f"warning: duplicate asset {name} ignored (https://" in capsys.readouterr().err


def test_release_wins_a_duplicate_when_repositories_come_first(tmp_path, capsys):
    paths, name = local_duplicate(tmp_path)
    projects = index.collect_projects(
        FIXTURE_RELEASES, hash_url=fake_hash, files=paths, files_first=False
    )
    kept = [e for e in projects["ghr-pypi-demo-lib"] if e["filename"] == name]
    assert len(kept) == 1 and not index.is_local(kept[0])
    assert f"warning: duplicate asset {name} ignored ({paths[0]})" in capsys.readouterr().err


def test_local_files_honor_exclude_and_yank(tmp_path):
    paths = local_files(tmp_path, "pkg-1.0.tar.gz", "pkg-2.0.tar.gz", payload=b"x")
    filters = Filters(yanked={"pkg": {"2.0": "bad"}}, exclude={"pkg": ("1.0",)})
    projects = index.collect_projects([], files=paths, filters=filters)
    assert [(e["filename"], e["yanked"]) for e in projects["pkg"]] == [
        ("pkg-2.0.tar.gz", "bad")
    ]


def test_local_file_with_an_unsafe_name_is_skipped(tmp_path, capsys):
    paths = local_files(tmp_path, ".hidden-1.0.tar.gz", payload=b"x")
    assert index.collect_projects([], files=paths) == {}
    assert "unsafe name" in capsys.readouterr().err


def test_copy_local_files_copies_into_the_site(tmp_path):
    (path,) = local_files(tmp_path, LOCAL_WHEEL)
    projects = index.collect_projects([], files=[path])
    out = tmp_path / "site"
    index.copy_local_files(projects, out)
    dest = out / "files" / "mirrored" / LOCAL_WHEEL
    assert dest.read_bytes() == path.read_bytes()
    assert not list(dest.parent.glob("*.part"))


def test_copy_local_files_reuses_an_identical_copy(tmp_path, monkeypatch):
    (path,) = local_files(tmp_path, LOCAL_WHEEL)
    projects = index.collect_projects([], files=[path])
    out = tmp_path / "site"
    index.copy_local_files(projects, out)

    def explode(*args, **kwargs):
        raise AssertionError("an identical file must not be copied again")

    monkeypatch.setattr(index.shutil, "copyfile", explode)
    index.copy_local_files(projects, out)


def test_copy_local_files_replaces_a_stale_copy(tmp_path):
    (path,) = local_files(tmp_path, LOCAL_WHEEL)
    projects = index.collect_projects([], files=[path])
    dest = tmp_path / "site" / "files" / "mirrored" / LOCAL_WHEEL
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"stale")
    index.copy_local_files(projects, tmp_path / "site")
    assert dest.read_bytes() == path.read_bytes()


def test_copy_local_files_ignores_github_entries(tmp_path):
    projects = index.collect_projects(FIXTURE_RELEASES, hash_url=fake_hash)
    index.copy_local_files(projects, tmp_path / "site")
    assert not (tmp_path / "site").exists()


def mixed_projects(tmp_path):
    """One local wheel plus one redirect-shaped GitHub wheel."""
    (path,) = local_files(tmp_path, LOCAL_WHEEL)
    projects = index.collect_projects([], files=[path])
    projects["demo"] = [redirect_entry(metadata_id="12", core_metadata=True)]
    return projects


def test_github_only_steps_skip_local_entries(tmp_path):
    projects = mixed_projects(tmp_path)
    local = projects["mirrored"][0]
    url = local["url"]
    out = tmp_path / "site"

    index.redirect_urls(projects)
    assert local["url"] == url
    index.extract_missing_metadata(projects, out, "tok", opener=exploding_opener)
    manifest = json.loads(index.write_manifest(projects, out).read_text())
    assert list(manifest["assets"]) == ["11"]
    assert index.metadata_coverage(projects) == {"o/r": (0, 1)}


def test_mirror_files_skips_local_entries(tmp_path):
    (path,) = local_files(tmp_path, LOCAL_WHEEL)
    projects = index.collect_projects([], files=[path])
    index.mirror_files(projects, tmp_path / "site", "tok", opener=exploding_opener)
    assert not (tmp_path / "site" / "files").exists()


def test_extract_metadata_local_only(tmp_path, capsys):
    projects = mixed_projects(tmp_path)
    out = tmp_path / "site"
    index.copy_local_files(projects, out)
    index.extract_metadata(projects, out, local_only=True)
    local = projects["mirrored"][0]
    sidecar = out / "files" / "mirrored" / f"{LOCAL_WHEEL}.metadata"
    assert local["core_metadata"] == hashlib.sha256(sidecar.read_bytes()).hexdigest()
    # the GitHub wheel was neither read nor downgraded
    assert projects["demo"][0]["core_metadata"] is True
    assert capsys.readouterr().err == ""
```

- [ ] **Step 2: Run and confirm failure**

Run: `just test tests/test_index.py -k "local or github_only or github_entries"`
Expected: FAIL — `collect_projects() got an unexpected keyword argument 'files'`

- [ ] **Step 3: Implement** in `src/ghr_pypi/index.py`:

Imports: add `import shutil`, `from datetime import datetime, timezone`, and change `from collections.abc import Callable` to `from collections.abc import Callable, Sequence`.

Module docstring, first paragraph — replace with:

```python
"""Build a PEP 503 "simple" package index from GitHub release assets and local files.

Lists every release in a GitHub repository, collects the ``.whl`` and
``.tar.gz`` assets — together with any configured local files — and writes a
static PyPI-compatible index that GitHub Pages can serve. Links point at the
release assets' download URLs and, when a hash is available, carry
``#sha256=`` fragments so pip verifies the download. Local files are copied
into the site and linked relatively.
"""
```

`FileEntry`: append to the docstring `` ``local_path`` is the absolute source path of a file indexed from the ``files`` configuration key, empty for a GitHub asset; internal, not emitted.`` and add the field `local_path: str` after `yanked`.

Add after the `Projects` alias:

```python
def is_local(entry: FileEntry) -> bool:
    """Return True when ``entry`` came from the ``files`` key, not a release.

    Read with ``.get``: entries built by hand — in tests, or by a plugin
    written before the field existed — do not carry the key.
    """
    return bool(entry.get("local_path"))


def has_local_files(projects: Projects) -> bool:
    """Return True when any indexed file was copied into ``files/`` locally.

    Targets use it: outside mirror mode, ``files/`` exists exactly when this
    is true.
    """
    return any(is_local(entry) for files in projects.values() for entry in files)
```

`collect_projects`: change the signature's tail to

```python
    filters: Filters = NO_FILTERS,
    *,
    files: Sequence[Path] = (),
    files_first: bool = True,
) -> Projects:
```

add this paragraph to the end of its docstring:

```python
    ``files`` are local wheels and sdists (see :func:`is_local`). They share
    the duplicate-filename bookkeeping with the releases and are collected
    before them when ``files_first``, after them otherwise — so that flag
    decides which copy of a duplicated filename wins. They are always hashed
    from disk; ``missing_digest`` and ``defer_hash`` do not apply to them.
```

then in the body: immediately after `seen: set[str] = set()` insert

```python
    if files_first:
        _collect_local(files, projects, seen, filters)
```

immediately before `for files in projects.values():` (the sort loop) insert

```python
    if not files_first:
        _collect_local(files, projects, seen, filters)
```

and rename that sort loop's variable to avoid shadowing the new parameter:

```python
    for entries in projects.values():
        entries.sort(key=_file_sort_key)
```

In the GitHub entry dict inside the loop add `"local_path": "",` after `"yanked": ...`.

Add after `collect_projects`:

```python
def _collect_local(
    files: Sequence[Path], projects: Projects, seen: set[str], filters: Filters
) -> None:
    """Add each local wheel or sdist in ``files`` to ``projects``.

    Applies the same rules, in the same order, as the release loop in
    :func:`collect_projects`: unsafe names warn and skip, exclusion comes
    before the duplicate bookkeeping, first occurrence wins.
    """
    for path in files:
        name = path.name
        if _unsafe_name(name):
            print(
                f"warning: skipping file with unsafe name {name!r}", file=sys.stderr
            )
            continue
        project = project_name_from_filename(name)
        if project is None:
            continue
        version = version_from_filename(name)
        if filters.is_excluded(project, version):
            continue
        if name in seen:
            print(f"warning: duplicate asset {name} ignored ({path})", file=sys.stderr)
            continue
        seen.add(name)
        stat = path.stat()
        normalized = normalize(project)
        projects.setdefault(normalized, []).append(
            {
                "filename": name,
                "url": f"../../files/{normalized}/{name}",
                "sha256": _hash_file(path),
                "size": stat.st_size,
                # the only timestamp a bare file has; omitting it would make
                # uv's exclude-newer drop the file entirely
                "upload_time": datetime.fromtimestamp(
                    stat.st_mtime, tz=timezone.utc
                ).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "api_url": "",
                "core_metadata": False,
                "metadata_api_url": "",
                "source_repo": "",
                "yanked": filters.yank_reason(project, version),
                "local_path": str(path),
            }
        )


def copy_local_files(projects: Projects, out_dir: Path) -> None:
    """Copy every local entry into ``out_dir/files/<project>/``.

    Local files have no URL of their own, so they are served from the site
    under every ``assets`` mode. A destination already holding the same bytes
    is reused; otherwise the copy is staged in a ``.part`` file so a failure
    never leaves a truncated package where the index points.
    """
    for project, files in projects.items():
        project_dir = out_dir / "files" / project
        for entry in files:
            if not is_local(entry):
                continue
            dest = project_dir / entry["filename"]
            if dest.is_file() and _hash_file(dest) == entry["sha256"]:
                continue
            project_dir.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(dest.name + ".part")
            try:
                shutil.copyfile(entry["local_path"], tmp)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
            tmp.replace(dest)
```

Skips — add as the first statement inside each inner `for entry in files:` loop:

- `redirect_urls`, `write_manifest`, `mirror_files`:

```python
            if is_local(entry):
                continue  # served from files/, never from GitHub
```

- `extract_missing_metadata`: change its first condition to

```python
            if (
                is_local(entry)
                or not entry["filename"].endswith(".whl")
                or entry["metadata_api_url"]
            ):
                continue
```

- `metadata_coverage`: change its condition to

```python
            if is_local(entry) or not entry["filename"].endswith(".whl"):
                continue
```

`extract_metadata`: signature `def extract_metadata(projects: Projects, out_dir: Path, *, local_only: bool = False) -> None:`; append to the docstring `With ``local_only`` only entries from the ``files`` key are read — the modes other than mirror have nothing else in ``files/``.`; change the loop's first condition to

```python
            if not entry["filename"].endswith(".whl") or (
                local_only and not is_local(entry)
            ):
                continue
```

- [ ] **Step 4: Run and confirm pass**

Run: `just test tests/test_index.py` → all pass. If a pre-existing test compares a whole collected entry to a literal dict, add `"local_path": ""` to that literal and nothing else. Run: `just test` (full suite still green), `just check-types`, `just fix`.

- [ ] **Step 5: Checkpoint** — report; do not commit.

---

### Task 3: CLI wiring

**Goal:** `ghr-pypi index --config` builds from `files`, with or without repositories, and needs a token only for repositories.

**Files:**
- Modify: `src/ghr_pypi/cli.py`
- Test: `tests/test_cli.py`

**Acceptance Criteria:**
- [ ] Files-only config builds with no token, even with `GITHUB_REPOSITORY` set, and indexes only the files
- [ ] A token is still required whenever repositories are resolved
- [ ] Local files are copied and (with `metadata` on) get sidecars under `link`, `mirror` and `redirect`
- [ ] Key order in the config decides a duplicate
- [ ] Empty-index message names `'files'` when configured; unchanged otherwise

**Verify:** `just test tests/test_cli.py` → all pass; `just check-types` → clean

**Steps:**

- [ ] **Step 1: Write the failing tests** — append to `tests/test_cli.py` (add `from tests.test_index import build_wheel_bytes` to the imports):

```python
LOCAL_WHEEL = "mirrored-7.0.0-py3-none-any.whl"


def files_config(tmp_path, extra=""):
    """A config beside a dist/ directory holding one real wheel."""
    dist = tmp_path / "dist"
    dist.mkdir(exist_ok=True)
    (dist / LOCAL_WHEEL).write_bytes(build_wheel_bytes())
    return config_file(tmp_path, f"files: [dist]\n{extra}")


def no_network(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("a files-only build must not touch the network")

    monkeypatch.setattr(index, "fetch_releases", boom)
    monkeypatch.setattr(index, "fetch_repositories", boom)


def test_resolve_files_only_ignores_the_environment(tmp_path):
    cfg = resolve(config=files_config(tmp_path), env_repo="host/site")
    assert cfg.repositories == ()
    assert len(cfg.files) == 1
    # the URL is still derived from the environment, as for any config
    assert cfg.url == "https://host.github.io/site/"


def test_cli_files_only_needs_no_token(tmp_path, monkeypatch):
    monkeypatch.delenv("GHR_PYPI_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("GITHUB_REPOSITORY", "host/site")
    no_network(monkeypatch)
    out = tmp_path / "site"
    result = runner.invoke(
        app, ["index", "--config", str(files_config(tmp_path)), "--out", str(out)]
    )
    assert result.exit_code == 0, all_output(result)
    assert (out / "files" / "mirrored" / LOCAL_WHEEL).is_file()
    assert (out / "files" / "mirrored" / f"{LOCAL_WHEEL}.metadata").is_file()
    page = json.loads((out / "simple" / "mirrored" / "index.json").read_text())
    (entry,) = page["files"]
    assert entry["url"] == f"../../files/mirrored/{LOCAL_WHEEL}"
    assert entry["hashes"]["sha256"]
    assert "sha256" in entry["core-metadata"]
    assert "warning" not in all_output(result)


def test_cli_files_metadata_false_writes_no_sidecar(tmp_path, monkeypatch):
    no_network(monkeypatch)
    out = tmp_path / "site"
    cfg = files_config(tmp_path, "metadata: false\n")
    result = runner.invoke(app, ["index", "--config", str(cfg), "--out", str(out)])
    assert result.exit_code == 0, all_output(result)
    assert not (out / "files" / "mirrored" / f"{LOCAL_WHEEL}.metadata").exists()


def test_cli_token_still_required_with_repositories(tmp_path, monkeypatch):
    monkeypatch.delenv("GHR_PYPI_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    cfg = files_config(tmp_path, "repositories: [a/b]\n")
    result = runner.invoke(
        app, ["index", "--config", str(cfg), "--out", str(tmp_path / "site")]
    )
    assert result.exit_code == 1
    assert "provide --token or set GHR_PYPI_TOKEN" in all_output(result)


@pytest.mark.parametrize("assets", ["link", "mirror"])
def test_cli_mixed_sources(tmp_path, monkeypatch, assets):
    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FIXTURE_RELEASES))
    monkeypatch.setattr(index, "hash_url", lambda url: "cafef00d")

    def fake_mirror(projects, out_dir, token, **kwargs):
        for files in projects.values():
            for entry in files:
                assert not index.is_local(entry) or entry["url"].startswith("../../files/")

    monkeypatch.setattr(index, "mirror_files", fake_mirror)
    cfg = files_config(
        tmp_path, f"repositories: [a/b]\nassets: {assets}\nmetadata: false\n"
    )
    out = tmp_path / "site"
    result = runner.invoke(
        app, ["index", "--config", str(cfg), "--out", str(out), "--token", "x"]
    )
    assert result.exit_code == 0, all_output(result)
    assert "wrote index for 3 project(s)" in result.output
    assert (out / "files" / "mirrored" / LOCAL_WHEEL).is_file()


def test_cli_redirect_with_local_files(tmp_path, monkeypatch):
    no_network(monkeypatch)
    cfg = files_config(tmp_path, "assets: redirect\ntarget: nginx\n")
    out = tmp_path / "site"
    result = runner.invoke(
        app,
        ["index", "--config", str(cfg), "--out", str(out), "--target-out", str(tmp_path / "ops")],
    )
    assert result.exit_code == 0, all_output(result)
    assert json.loads((out / "_assets" / "manifest.json").read_text())["assets"] == {}
    assert (out / "files" / "mirrored" / f"{LOCAL_WHEEL}.metadata").is_file()


@pytest.mark.parametrize(
    "text, local_wins",
    [
        ("files: [dist]\nrepositories: [a/b]\n", True),
        ("repositories: [a/b]\nfiles: [dist]\n", False),
    ],
)
def test_cli_key_order_decides_a_duplicate(tmp_path, monkeypatch, text, local_wins):
    name = "ghr_pypi_demo_lib-1.0.0-py3-none-any.whl"
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / name).write_bytes(build_wheel_bytes())
    monkeypatch.setattr(index, "fetch_releases", fetch_stub(FIXTURE_RELEASES))
    monkeypatch.setattr(index, "hash_url", lambda url: "cafef00d")
    out = tmp_path / "site"
    result = runner.invoke(
        app,
        ["index", "--config", str(config_file(tmp_path, text + "metadata: false\n")),
         "--out", str(out), "--token", "x"],
    )
    assert result.exit_code == 0, all_output(result)
    page = json.loads((out / "simple" / "ghr-pypi-demo-lib" / "index.json").read_text())
    (entry,) = [f for f in page["files"] if f["filename"] == name]
    assert entry["url"].startswith("../../files/") is local_wins
    assert f"duplicate asset {name} ignored" in all_output(result)


def test_cli_empty_index_names_files(tmp_path, monkeypatch):
    no_network(monkeypatch)
    cfg = files_config(tmp_path, 'exclude:\n  mirrored: ["7.0.0"]\n')
    result = runner.invoke(
        app, ["index", "--config", str(cfg), "--out", str(tmp_path / "site")]
    )
    assert result.exit_code == 1
    assert "no package assets found in 'files'; refusing" in all_output(result)


def test_cli_reports_a_local_file_that_vanished(tmp_path, monkeypatch):
    no_network(monkeypatch)
    cfg = files_config(tmp_path)

    def gone(*args, **kwargs):
        raise FileNotFoundError("dist/x.whl")

    monkeypatch.setattr(index, "copy_local_files", gone)
    result = runner.invoke(
        app, ["index", "--config", str(cfg), "--out", str(tmp_path / "site")]
    )
    assert result.exit_code == 1
    assert "error: copying a local file failed" in all_output(result)
```

- [ ] **Step 2: Run and confirm failure**

Run: `just test tests/test_cli.py -k "files or mixed or key_order or local"`
Expected: FAIL — files-only config raises `has no 'repositories'`; token error on the no-token run.

- [ ] **Step 3: Implement** in `src/ghr_pypi/cli.py`:

`_resolve_config`, `--config` branch — replace the `if not repositories:` block with:

```python
        if not repositories and not cfg.files:
            if env_repo is None:
                raise ConfigError(
                    f"{config_path} has no 'repositories' or 'files' and "
                    "GITHUB_REPOSITORY is not set"
                )
            repositories = (env_repo,)
```

and add to its docstring: ``A config with ``files`` and no ``repositories`` is a files-only build: the environment is not consulted for a repository, because GitHub Actions always sets it and such a build would otherwise be impossible there.``

`build_index`:

1. Change the docstring to `"""Build a PEP 503 package index from GitHub release assets and local files."""`.
2. Delete the `if not token:` block at the top. After the `_resolve_config` try/except insert:

```python
    if cfg.repositories and not token:
        typer.echo("error: provide --token or set GHR_PYPI_TOKEN", err=True)
        raise typer.Exit(1)
    # a files-only build reaches nothing that reads it: every consumer below
    # is skipped for local entries, and there are no others
    token = token or ""
```

3. In the `collect_projects` call add `files=cfg.files, files_first=cfg.files_first,` and extend its `except` chain (URLError is an OSError, so it stays first):

```python
    except urllib.error.URLError as error:
        typer.echo(f"error: downloading a release asset failed: {error}", err=True)
        raise typer.Exit(1) from error
    except OSError as error:
        typer.echo(f"error: reading a local file failed: {error}", err=True)
        raise typer.Exit(1) from error
```

4. Replace the `if not projects:` block with:

```python
    if not projects:
        sources = []
        if cfg.files:
            sources.append("'files'")
        if cfg.repositories:
            sources.append(f"releases of {', '.join(cfg.repositories)}")
        typer.echo(
            f"error: no package assets found in {' or in '.join(sources)}; "
            "refusing to build an empty index",
            err=True,
        )
        raise typer.Exit(1)
    try:
        index.copy_local_files(projects, out)
    except OSError as error:
        typer.echo(f"error: copying a local file failed: {error}", err=True)
        raise typer.Exit(1) from error
    if cfg.metadata and cfg.assets != "mirror":
        # mirror mode's own extraction below already covers files/; the other
        # modes have nothing there but the local files just copied
        index.extract_metadata(projects, out, local_only=True)
```

5. Update the `--config` and `--token` help strings: `"YAML config aggregating multiple repositories and local files (list the repositories in it, not on the command line)"` and `help="GitHub API token (not needed for a build from 'files' alone)"`.

- [ ] **Step 4: Run and confirm pass**

Run: `just test tests/test_cli.py` → all pass. An existing test that relied on the token being checked *before* the config (a bad config with no token expecting the token error) must now expect the config error; change only its expected message. Run: `just test`, `just check-types`, `just fix`.

- [ ] **Step 5: Checkpoint** — report; do not commit.

---

### Task 4: targets know `/files/` exists outside mirror mode

**Goal:** Cloudflare caches local files correctly under `link`; nginx gates them under `redirect` and keeps them out of the asset map.

**Files:**
- Modify: `src/ghr_pypi/targets/cloudflare.py`, `src/ghr_pypi/targets/nginx.py`, `src/ghr_pypi/targets/__init__.py` (docstring only)
- Test: `tests/test_targets.py`

**Acceptance Criteria:**
- [ ] cloudflare `_headers` carries the `/files/*` rules under `link` when a local entry exists, and still omits them otherwise
- [ ] nginx redirect snippet has a `^~ /files/` location with `auth_basic` only when a local entry exists
- [ ] nginx asset map contains no key for a local entry and does not raise on its empty `api_url`

**Verify:** `just test tests/test_targets.py` → all pass

**Steps:**

- [ ] **Step 1: Write the failing tests** — append to `tests/test_targets.py`:

```python
FILES = "^~ /files/"


def local_entry():
    return {
        "filename": "loc-1.0-py3-none-any.whl",
        "url": "../../files/loc/loc-1.0-py3-none-any.whl",
        "sha256": "ab" * 32,
        "size": 1,
        "upload_time": None,
        "api_url": "",
        "core_metadata": False,
        "metadata_api_url": "",
        "source_repo": "",
        "yanked": False,
        "local_path": "/src/loc-1.0-py3-none-any.whl",
    }


def with_local(projects=None):
    return {**(projects or {}), "loc": [local_entry()]}


def test_cloudflare_caches_local_files_under_link(tmp_path):
    site = context(tmp_path, assets="link", projects=with_local())
    get_target("cloudflare").emit(site)
    rules = parse_cloudflare_headers((site.out_dir / "_headers").read_text())
    assert rules["/files/*"] == {"Cache-Control": "public, max-age=31536000, immutable"}
    assert rules["/files/*.metadata"] == {"Content-Type": "application/octet-stream"}


def test_nginx_map_skips_local_entries(tmp_path):
    site = context(tmp_path, assets="redirect", projects=with_local(redirect_projects()))
    get_target("nginx").emit(site)
    entries = parse_nginx_map((site.target_dir / "ghr-pypi-assets.conf").read_text())
    assert entries and not any("loc-1.0" in key for key in entries)


def test_nginx_gates_local_files_in_redirect_mode(tmp_path):
    # /_assets/ is the only gated prefix otherwise, and local files are real
    # files under /files/: without this block they would be served to anyone
    site = context(tmp_path, assets="redirect", projects=with_local(redirect_projects()))
    get_target("nginx").emit(site)
    blocks = parse_nginx_locations((site.target_dir / "ghr-pypi.conf").read_text())
    assert set(blocks) == {SERVER, "/", ASSETS, "@ghr_pypi_asset", FILES}
    assert 'auth_basic "ghr-pypi"' in blocks[FILES]
    assert "auth_basic_user_file /etc/nginx/ghr-pypi.htpasswd" in blocks[FILES]
    assert "try_files $uri =404" in blocks[FILES]


@pytest.mark.parametrize("assets", ["link", "mirror"])
def test_nginx_leaves_files_public_outside_redirect_mode(tmp_path, assets):
    site = context(tmp_path, assets=assets, projects=with_local())
    get_target("nginx").emit(site)
    blocks = parse_nginx_locations((site.target_dir / "ghr-pypi.conf").read_text())
    assert FILES not in blocks
```

(`test_cloudflare_omits_file_rules_without_mirroring` and `test_nginx_redirect_adds_no_location_beyond_those_two` already cover the no-local-files cases and must keep passing unedited. If `parse_nginx_map`/`parse_nginx_locations` return shapes that differ from how they are used above, read the helpers at the top of the file and adapt the assertions, not the helpers.)

- [ ] **Step 2: Run and confirm failure**

Run: `just test tests/test_targets.py -k "local"`
Expected: FAIL — `KeyError: '/files/*'`; `RedirectError: '' does not end in a numeric asset id`.

- [ ] **Step 3: Implement**

`src/ghr_pypi/targets/cloudflare.py`: add `from ghr_pypi import index` beside the existing `from ghr_pypi.targets import SiteContext`; change `if site.assets == "mirror":` to

```python
            # files/ holds mirrored assets, and — under any mode — files
            # indexed from the local `files` key
            if site.assets == "mirror" or index.has_local_files(site.projects):
```

and in the `emit` docstring change "Mirrored files never change under a given filename" to "Mirrored and local files never change under a given filename".

`src/ghr_pypi/targets/nginx.py`: in `_asset_map`, first statement inside the per-entry loop:

```python
            if index.is_local(entry):
                continue  # a real file under /files/, not a redirect
```

Add after `_REDIRECT_LOCATION`:

```python
_FILES_LOCATION = """
# --- local files -----------------------------------------------------------
# Packages indexed from the `files` configuration key are copied into the site
# under /files/ instead of being redirected, so the /_assets/ gate above never
# sees them. This block puts them behind the same credentials: in redirect
# mode the packages are private, and a private package must not be the one
# thing on this server anyone can fetch.
#
# `^~` for the reason given above /_assets/: a regex location elsewhere in the
# server block must not be able to take these requests out of the gate.
location ^~ /files/ {{
    auth_basic "ghr-pypi";
    auth_basic_user_file /etc/nginx/ghr-pypi.htpasswd;
    try_files $uri =404;
}}
"""
```

In `NginxTarget.emit`, inside `if site.assets == "redirect":` after the `snippet += _REDIRECT_LOCATION.format(...)` statement:

```python
            if index.has_local_files(site.projects):
                snippet += _FILES_LOCATION.format()
```

`src/ghr_pypi/targets/__init__.py`: in the `SiteContext.assets` docstring replace "there is no ``files/`` directory to describe under ``"link"``" with "``files/`` holds mirrored assets under ``"mirror"`` and, under any mode, files indexed from the local ``files`` key (:func:`ghr_pypi.index.has_local_files`)".

- [ ] **Step 4: Run and confirm pass**

Run: `just test tests/test_targets.py` → all pass. Run: `just check-types`, `just fix`.

- [ ] **Step 5: Checkpoint** — report; do not commit.

---

### Task 5: Worker serves `/files/` as immutable packages

**Goal:** Under `assets: redirect` on Cloudflare, local files are cached like the packages they are and their sidecars are typed.

**Files:**
- Modify: `src/ghr_pypi/targets/_worker.js`
- Test: `tests/worker/worker.test.mjs`, `tests/test_targets.py` (only if the byte-equality test needs no change — it should not)

**Acceptance Criteria:**
- [ ] `/files/...` 200s get `private, max-age=31536000, immutable`
- [ ] `/files/....metadata` is `application/octet-stream`; a wheel under `/files/` keeps its served type
- [ ] `/files/` stays behind auth in both modes (401 without credentials; gate checked under github)
- [ ] Worker coverage thresholds (95 % lines, 90 % branches) still met

**Verify:** `just test-worker` → all pass, thresholds met

**Steps:**

- [ ] **Step 1: Write the failing tests** — append to `tests/worker/worker.test.mjs`. Read the existing `github:` tests first and reuse their env/stub helpers for the last test; the basic-mode tests are:

```js
test("a local file under /files/ is immutable and private", async (t) => {
  installStubs(t);
  const response = await worker.fetch(
    auth("/files/loc/loc-1.0-py3-none-any.whl"),
    makeEnv(),
  );
  assert.equal(response.status, 200);
  assert.equal(
    response.headers.get("Cache-Control"),
    "private, max-age=31536000, immutable",
  );
  // a wheel is not a sidecar: it keeps whatever type Pages served
  assert.notEqual(response.headers.get("Content-Type"), "application/octet-stream");
});

test("a local sidecar under /files/ is typed so a resolver can read it", async (t) => {
  installStubs(t);
  const response = await worker.fetch(
    auth("/files/loc/loc-1.0-py3-none-any.whl.metadata"),
    makeEnv(),
  );
  assert.equal(response.status, 200);
  assert.equal(response.headers.get("Content-Type"), "application/octet-stream");
  assert.match(response.headers.get("Cache-Control") || "", /private.*immutable/);
});

test("a local file is refused without credentials and never reaches GitHub", async (t) => {
  const stubs = installStubs(t);
  const response = await worker.fetch(get("/files/loc/loc-1.0-py3-none-any.whl"), makeEnv());
  assert.equal(response.status, 401);
  assert.equal(stubs.upstreamCalls(), 0);
});
```

Add one `github:` test modelled on "github: a static sidecar and the manifest sit behind the gate": request `/files/loc/loc-1.0-py3-none-any.whl` with a token the gate stub refuses and assert the same refusal status that test asserts, then with an accepted token and assert 200.

- [ ] **Step 2: Run and confirm failure**

Run: `just test-worker`
Expected: the first two new tests FAIL (`private, max-age=300`; type not set); the auth tests already pass — they pin existing behavior.

- [ ] **Step 3: Implement** in `src/ghr_pypi/targets/_worker.js`:

Add below the `ASSET_PREFIX` constant:

```js
// Files indexed from the local `files` key are copied into the site here and
// served as static files, behind the same auth as everything else.
const FILES_PREFIX = "/files/";
```

Replace the body of `serveStatic` with:

```js
async function serveStatic(request, env, metadata) {
  const response = await env.ASSETS.fetch(request);
  if (response.status !== 200) return response;
  const pathname = new URL(request.url).pathname;
  // A local package is immutable under its filename exactly as a sidecar is
  // under its asset id, and its own `.metadata` needs the same explicit type.
  const file = pathname.startsWith(FILES_PREFIX);
  const sidecar = metadata || (file && pathname.endsWith(METADATA_SUFFIX));
  const headers = new Headers(response.headers);
  headers.set("Cache-Control", sidecar || file ? SIDECAR_CACHE : PAGE_CACHE);
  if (sidecar) headers.set("Content-Type", "application/octet-stream");
  return new Response(response.body, {
    status: response.status,
    statusText: response.statusText,
    headers,
  });
}
```

Update the comment above `SIDECAR_CACHE` to read: `// A sidecar is immutable under its `<asset id>/<filename>` path, and a local or mirrored file under `/files/` likewise.`

- [ ] **Step 4: Run and confirm pass**

Run: `just test-worker` → all pass with thresholds met. Run: `just test tests/test_targets.py` → still green (the packaged-worker byte comparison reads the same file).

- [ ] **Step 5: Checkpoint** — report; do not commit.

---

### Task 6: Documentation and full gate

**Goal:** `files` is documented everywhere a reader would look, and the whole project gate passes.

**Files:**
- Modify: `doc/source/reference/configuration.rst`, `doc/source/reference/cli.rst`, `doc/source/reference/targets.rst`, `doc/source/how-to/index.rst`, `doc/source/how-to/private-packages-without-mirroring.rst`, `doc/source/changelog.rst`, `README.md`, `AGENTS.md`
- Create: `doc/source/how-to/index-a-directory.rst`

**Acceptance Criteria:**
- [ ] `configuration.rst` has a `files` section, summary row, all six errors verbatim, corrected key count, and the example
- [ ] `cli.rst` reflects the conditional token, the files-only rule and the new/changed messages
- [ ] `targets.rst` describes `/files/` per target, including the nginx gate
- [ ] The `auth: github` limitation for local files is stated in the `files` section and the private-packages how-to
- [ ] `just check-all` exits 0

**Verify:** `just check-docs && just docs` build without warnings; `just check-all` → exit 0

**Steps:**

- [ ] **Step 1: `reference/configuration.rst`**

a. Intro paragraph: add ``files`` to the list of keys only the config file can set, and change "The configuration file is the only way to aggregate a fixed list of repositories into one index" to "... and the only way to index local files".

b. Both occurrences of "thirteen" → "fourteen".

c. Summary table: insert after the `config-repositories` row:

```rst
   * - :ref:`config-files`
     - list of paths or globs
     - *optional*
     - Local wheels and sdists; always copied into ``<out>/files/``
```

d. `repositories` section: change the `:Default:` to begin "none — falls back to ``$GITHUB_REPOSITORY``, unless :ref:`config-files` is set, in which case the build is files-only." and the sentence "If nothing supplies a repository, the build fails" to "If nothing supplies a repository and :ref:`config-files` is absent, the build fails".

e. Insert this section after `exclude_repositories` and before `templates`:

```rst
.. _config-files:

``files``
---------

:Type: list of strings
:Default: none — only release assets are indexed
:Constraints: When present, must be a non-empty list of strings. Each entry is
              a path or a glob, resolved relative to the **directory containing
              the config file**. Every entry must yield at least one wheel
              (``.whl``) or sdist (``.tar.gz``).

Indexes wheels and sdists from the local filesystem — a ``dist/`` directory a
workflow just built, a vendored wheelhouse — alone or alongside
:ref:`config-repositories`. An entry containing ``*``, ``?`` or ``[`` is a
glob; anything else is a literal path:

.. list-table::
   :header-rows: 1
   :widths: 24 76

   * - Entry
     - Contributes
   * - a directory
     - Every wheel and sdist directly inside it. Subdirectories are not
       searched.
   * - a file
     - That file, which must be a wheel or sdist.
   * - a glob
     - Every matching wheel and sdist; ``**`` matches any depth of
       directories. Matches that are not packages are skipped, so ``dist/*``
       works on a directory that also holds other files.

.. code-block:: yaml

   files:
     - ./dist
     - ./extra/foo-1.0-py3-none-any.whl
     - wheelhouse/**/*.whl

A path whose real name contains a glob character has to be escaped the way
globs escape them — ``[[]`` for a literal ``[``. The same file reached through
two entries is indexed once, silently.

**Local files are always copied into the site**, at
``<out>/files/<project>/<filename>``, and linked relatively — whatever
:ref:`config-assets` says. A file has no URL of its own to link to, so
``assets`` governs release assets only. Each file is hashed from disk, its
``upload-time`` is the file's modification time, and when
:ref:`config-metadata` is enabled its :pep:`658` metadata is extracted beside
it. A copy already in place with the same hash is reused; files removed from
the source are **not** pruned from ``<out>/files/``. :ref:`config-yanked` and
:ref:`config-exclude` apply to local files exactly as to release assets.

With ``files`` and no ``repositories`` the build is **files-only**: it does not
fall back to ``$GITHUB_REPOSITORY``, makes no network request, and needs no
token.

**Precedence is the order of the two keys in this file.** When a local file
and a release asset share a filename, whichever of ``files`` and
``repositories`` is written first wins, and the other copy is reported:

.. code-block:: text

   warning: duplicate asset demo_lib-1.0-py3-none-any.whl ignored (...)

.. code-block:: yaml

   files: [./dist]          # written first: a local file overrides a release
   repositories:
     - yourorg/lib-one

.. warning::

   YAML does not treat mapping order as meaningful, so a formatter or linter
   that sorts keys can silently flip this precedence. The duplicate warning
   names the copy that lost — check it after reformatting.

Under ``assets: redirect`` local files sit behind the same credentials as the
index. Under :ref:`config-auth` ``github`` that means the
:ref:`gate repository <config-gate-repository>` alone: a local file has no
source repository for GitHub to rule on, so **anyone whose token passes the
gate can download every local file**. Publish a package as a release asset
instead if its audience is narrower than the gate's.
```

f. `assets` section: add one sentence at the end of the opening paragraph: "Files from :ref:`config-files` are outside this choice: they are always copied into ``<out>/files/``."

g. `metadata` section: add a bullet: "**Local files** (:ref:`config-files`): metadata is extracted from every local wheel and written beside its copy in ``<out>/files/``, under every ``assets`` mode."

h. Validation errors: insert after the `'repositories' contains duplicates` entry:

```rst
``{path}: 'files' must be a non-empty list of paths``
   **Cause:** ``files`` is present but is not a list, or is an empty list. A bare string —
   ``files: dist`` — is the usual mistake.
   **Fix:** write it as a YAML list, or remove the key.

``{path}: 'files' entries must be strings, got {entry!r}``
   **Cause:** an entry parsed as something other than a string.
   **Fix:** quote it.

``{path}: files entry {entry!r} matched no wheels or sdists``
   **Cause:** a glob entry matched no ``.whl`` or ``.tar.gz`` file. Remember the pattern is
   relative to the config file, and that ``*`` does not cross directories — use ``**``.
   **Fix:** correct the pattern, or build the packages before building the index.

``{path}: files entry {entry!r} contains no wheels or sdists``
   **Cause:** a directory entry exists but holds no package directly inside it.
   Subdirectories are not searched.
   **Fix:** point at the directory that holds the packages, or use a ``**`` glob.

``{path}: files entry {entry!r} is not a wheel (.whl) or sdist (.tar.gz)``
   **Cause:** a literal entry names a file of another kind.
   **Fix:** name a wheel or sdist, or the directory containing them.

``{path}: files entry {entry!r} not found: {resolved}``
   **Cause:** a literal entry does not exist. The resolved absolute path is included.
   **Fix:** correct the path; it is relative to the config file, not the working directory.
```

i. Complete example: add before `repositories:` (so the example also demonstrates precedence):

```yaml
   # Optional. Local wheels and sdists: directories (scanned flat), single
   # files, or globs, relative to THIS file. Always copied into site/files/.
   # Written above 'repositories', so a local file wins a duplicate filename.
   files:
     - ./dist
```

- [ ] **Step 2: `reference/cli.rst`**

a. Move the ``error: provide --token or set GHR_PYPI_TOKEN`` entry in "Every ``index`` exit-1 condition" to directly after the configuration errors, and replace its body with: "No token was supplied, or the value was empty (``GITHUB_TOKEN`` is also read, as a fallback), and the build has repositories to read. Checked once the configuration is resolved; a build from :ref:`config-files` alone never needs a token."

b. In the ``index`` and ``GHR_PYPI_TOKEN`` section add: "A token is required whenever the build reads a repository. A configuration with :ref:`config-files` and no ``repositories`` runs without one."

c. Wherever the page says a config without ``repositories`` falls back to ``$GITHUB_REPOSITORY``, add "unless it sets :ref:`config-files`". Update the quoted error to ``{path} has no 'repositories' or 'files' and GITHUB_REPOSITORY is not set``.

d. Replace the empty-index entry's heading with ``error: no package assets found in <sources>; refusing to build an empty index`` and add: "``<sources>`` is ``releases of <repos>``, ``'files'``, or ``'files' or in releases of <repos>``. With ``files`` this needs every local file to have been removed by :ref:`config-exclude`."

e. Add, after the "downloading a release asset failed" entry:

```rst
``error: reading a local file failed: <reason>``
   A file from :ref:`config-files` could not be read while it was being hashed — it was
   removed or became unreadable after the configuration was validated.

``error: copying a local file failed: <reason>``
   A file from :ref:`config-files` could not be copied into ``<out>/files/`` — the source
   vanished, or the output directory is not writable or is full.
```

f. Update the command's one-line description and the ``--config``/``--token`` option text to match the new help strings from Task 3.

- [ ] **Step 3: `reference/targets.rst`**

In each built-in target's description, add:

- ``cloudflare``: "The ``/files/*`` rules are written under ``assets: mirror`` and whenever the build indexed local :ref:`config-files`. Under ``assets: redirect`` the Worker serves ``/files/`` behind the same authentication as the index, with ``private, max-age=31536000, immutable`` and ``application/octet-stream`` for ``.metadata``."
- ``nginx``: "Under ``assets: redirect``, when the build indexed local :ref:`config-files`, the snippet gains a ``location ^~ /files/`` block behind the same ``auth_basic`` as ``/_assets/``. Local files never appear in the allow-list map. Under ``link`` and ``mirror`` ``/files/`` is public, as mirrored files are."

In the ``SiteContext``/writing-a-target material, document `index.is_local(entry)` and `index.has_local_files(projects)`: "an entry from :ref:`config-files` has empty ``api_url`` and ``source_repo``; a redirect-capable target must skip it rather than derive an asset id from it."

- [ ] **Step 4: New how-to** — create `doc/source/how-to/index-a-directory.rst`:

```rst
.. include:: ../refs.rst

.. _howto-index-a-directory:

====================================
How do I index a directory of files?
====================================

List it under :ref:`config-files`. Nothing has to be attached to a GitHub
release, and a build from files alone needs no token:

.. code-block:: yaml

   # index.yml
   files:
     - ./dist

.. code-block:: sh

   ghr-pypi index --config index.yml --out site

Every wheel and sdist directly inside ``dist/`` is copied to
``site/files/<project>/`` and indexed with a sha256 and, for wheels, :pep:`658`
metadata. Paths are relative to ``index.yml``.

Picking files more precisely
============================

An entry may be a single file, or a glob — ``**`` reaches into subdirectories,
which a plain directory entry does not:

.. code-block:: yaml

   files:
     - ./vendor/foo-1.0-py3-none-any.whl
     - wheelhouse/**/*.whl

Combining with releases
=======================

``files`` and ``repositories`` can be used together. When both supply the same
filename, the key written **first** in the file wins:

.. code-block:: yaml

   files: [./dist]        # first: a local build overrides the released file
   repositories:
     - yourorg/lib-one

The copy that lost is named in a ``warning: duplicate asset ... ignored`` line.
Because this depends on key order, re-check that warning after any tool
reformats the file.

In a private index
==================

Local files are served from the site itself, so they are exactly as private as
the host makes ``/files/``. With ``assets: redirect`` the ``cloudflare`` and
``nginx`` targets put them behind the index's credentials. Under
``auth: github`` there is no per-repository check for a local file: anyone who
passes the :ref:`gate repository <config-gate-repository>` can download it.
```

Add `index-a-directory` to the toctree in `doc/source/how-to/index.rst` after `index-an-organization`, and add "how to index a directory of files," to that page's opening sentence.

- [ ] **Step 5: Remaining pages**

- `doc/source/how-to/private-packages-without-mirroring.rst`: in the section describing `auth: github` semantics add a paragraph: "Files indexed from :ref:`config-files` are the exception to per-repository downloads. They are static files in the site with no source repository, so the gate is the only check: every token that can read the gate repository can download every local file."
- `doc/source/changelog.rst`: add a new top section (below the include/title, above `2026.11.22`) titled `Unreleased` with:

```rst
* New ``files`` configuration key: index wheels and sdists from local
  directories, files and globs, alone or alongside ``repositories``. Local
  files are always copied into ``<out>/files/``; a files-only build needs no
  token. Duplicate filenames between the two sources resolve by the order of
  the keys in the config file.
* The ``nginx`` target gates ``/files/`` with ``auth_basic`` under
  ``assets: redirect`` when local files are indexed.
```

  If the changelog has a convention for unreleased entries visible in git history (`git log -p -3 -- doc/source/changelog.rst`), follow that instead of the `Unreleased` title.
- `README.md` and `AGENTS.md`: change "from GitHub release assets" in the one-line project description to "from GitHub release assets and local files".

- [ ] **Step 6: Full gate**

Run: `just check-docs` → clean. Run: `just docs` → builds with no warnings (broken `:ref:` targets show up here). Run: `just check-all` → exit 0. Run: `just test` and `just test-worker` → all pass.

- [ ] **Step 7: Checkpoint** — report the full verification output; do not commit.
