"""Typer command line interface for ghr-pypi."""

import http.client
import os
import posixpath
import re
import ssl
import unicodedata
import urllib.error
import zipfile
from collections.abc import Iterable, Mapping
from dataclasses import replace
from fnmatch import fnmatchcase
from importlib import resources
from pathlib import Path, PurePath
from typing import Annotated

import typer

from ghr_pypi import index
from ghr_pypi.config import (
    Config,
    ConfigError,
    check_repository,
    check_slug,
    is_pattern,
    load,
)
from ghr_pypi.targets import SiteContext, available_targets, get_target

app = typer.Typer(add_completion=False, no_args_is_help=True)

# What a GitHub request can raise. urllib wraps a failure to *connect* in
# URLError, but one that happens while the body is being read — a stalled or
# reset download — arrives raw, and would otherwise reach the user as a
# traceback. Deliberately not all of OSError: a full disk while mirroring is
# not a network failure and must not be reported as one.
_NETWORK_ERRORS = (
    urllib.error.URLError,
    TimeoutError,
    ConnectionError,
    ssl.SSLError,
    http.client.HTTPException,
)


def _resolve_config(
    repos: list[str] | None,
    config_path: Path | None,
    *,
    mirror: bool,
    env_repo: str | None,
    target: str | None = None,
) -> Config:
    """Resolve the build configuration from the command line and environment.

    ``env_repo`` is ``$GITHUB_REPOSITORY``; an empty value counts as unset. It
    is the last fallback in both branches and never conflicts with anything the
    user typed: GitHub Actions sets it for every step, so treating it as a
    conflict would break every config file user in CI. It is checked eagerly
    whenever it is set, before any network request, so a broken environment
    fails fast rather than at whichever later point first reads it — even in
    the cases where nothing ends up reading it at all.

    A config with ``files`` and no ``repositories`` is a files-only build: the
    environment is not consulted for a repository, because GitHub Actions
    always sets it and such a build would otherwise be impossible there.
    """
    env_repo = env_repo or None
    if env_repo is not None:
        check_slug(env_repo, "GITHUB_REPOSITORY")
        if is_pattern(env_repo):
            raise ConfigError(f"GITHUB_REPOSITORY {env_repo!r} may not be a pattern")
    repos = list(repos or [])
    if config_path is not None:
        if repos:
            raise ConfigError("with --config, list repositories in the config file")
        if mirror:
            raise ConfigError("with --config, set 'assets: mirror' in the config file")
        if target is not None:
            raise ConfigError("with --config, set 'target' in the config file")
        cfg = load(config_path)
        repositories = cfg.repositories
        if not repositories and not cfg.files:
            if env_repo is None:
                raise ConfigError(
                    f"{config_path} has no 'repositories' or 'files' and "
                    "GITHUB_REPOSITORY is not set"
                )
            repositories = (env_repo,)
    else:
        seen: set[str] = set()
        for repo in repos:
            check_repository(repo, "repository")
            if repo.casefold() in seen:
                raise ConfigError(f"repository {repo!r} given more than once")
            seen.add(repo.casefold())
        if repos:
            repositories = tuple(repos)
        elif env_repo is not None:
            repositories = (env_repo,)
        else:
            raise ConfigError("provide REPO..., set GITHUB_REPOSITORY, or use --config")
        cfg = Config(
            repositories=repositories,
            title=(
                f"{repositories[0]} package index"
                if len(repositories) == 1
                else "Package index"
            ),
            assets="mirror" if mirror else "link",
            target=target or "static",
        )
    url = cfg.url
    if url is None:
        if env_repo is not None:
            url = index.pages_url(env_repo)
        elif config_path is None and len(repositories) == 1:
            # Command line form only. A config that omits `url` has always
            # meant "no install example", and a repository listed there is not
            # necessarily the one serving the site.
            url = index.pages_url(repositories[0])
    return replace(cfg, repositories=repositories, url=url)


# What the build itself writes at the top of the output directory. A package
# served in place from one of these would sit among pages, copies or redirect
# sidecars that the build — and each target's rules for that tree — owns.
_RESERVED_DIRECTORIES = ("simple", "files", "_assets")


def _site_relative(
    file: Path, root: Path, aliases: dict[Path, bool]
) -> PurePath | None:
    """Return ``file`` relative to the output directory, or None when outside it.

    Both paths are resolved, and that is not the same as spelled alike: on a
    case-insensitive filesystem ``resolve()`` keeps the case each was typed
    in, so ``--out SITE`` and a config naming ``site/wheels`` are one
    directory that no comparison of the strings finds. With every link
    already resolved away, the same directory spelled differently still has
    the same number of components, so the file's ancestor at that depth is
    the only candidate — and whether it *is* the output directory is asked of
    the filesystem. ``aliases`` caches the answer per ancestor.

    A missing ``root`` needs no special case: nothing is the same file as a
    directory that does not exist, and no existing file is inside one.
    """
    if file.is_relative_to(root):
        return file.relative_to(root)
    depth = len(root.parts)
    if len(file.parts) <= depth:
        return None
    ancestor = Path(*file.parts[:depth])
    if ancestor not in aliases:
        try:
            aliases[ancestor] = os.path.samefile(ancestor, root)
        except OSError:
            aliases[ancestor] = False
    return PurePath(*file.parts[depth:]) if aliases[ancestor] else None


def _fold(name: str) -> str:
    """Return ``name`` as a case- and normalization-insensitive filesystem sees it."""
    return unicodedata.normalize("NFC", name).casefold()


def _on_disk(
    root: Path, relative: PurePath, listings: dict[Path, list[str] | None]
) -> PurePath:
    """Return ``relative`` with each component spelled as it is on disk.

    Walks down from ``root``, looking each component up in the listing of its
    parent: the listing is the one thing that reports the stored name rather
    than echoing the one asked for. ``listings`` caches it per directory —
    in-place files come by the directory.

    A component the listing cannot settle is returned as typed: a directory
    that may be entered but not listed, or a name with no counterpart there
    under any folding this knows.
    """
    directory = root
    parts = []
    for part in relative.parts:
        if directory not in listings:
            try:
                listings[directory] = os.listdir(directory)
            except OSError:
                listings[directory] = None
        names = listings[directory]
        if names is not None and part not in names:
            folded = _fold(part)
            part = next((name for name in names if _fold(name) == folded), part)
        parts.append(part)
        directory = directory / part
    return PurePath(*parts)


def _in_place_site_paths(cfg: Config, out: Path) -> dict[Path, str]:
    """Map each in-place file to its POSIX path relative to the site root.

    Every configured in-place file is a key, whatever becomes of it later:
    one that is excluded or loses a duplicate contest is still in the served
    tree, which is what the directories derived from this mapping are for.

    Raises ``ConfigError`` for one that cannot be served where it sits. The
    config loader cannot make this check — it does not know ``--out`` — and
    it needs nothing but the arguments, so it belongs before any request.

    Paths are compared resolved: ``Config.files`` already is, and ``out`` is
    whatever the user typed. See :func:`_site_relative` for what that does and
    does not settle.
    """
    root = out.resolve()
    located: dict[Path, str] = {}
    aliases: dict[Path, bool] = {}
    listings: dict[Path, list[str] | None] = {}
    for file in cfg.files:
        if file not in cfg.files_in_place:
            continue
        relative = _site_relative(file, root, aliases)
        if relative is None:
            raise ConfigError(
                f"in-place file {file} is not inside the output directory {out}"
            )
        if len(relative.parts) < 2:
            raise ConfigError(
                f"in-place file {file} must be in a subdirectory of the output "
                f"directory {out}"
            )
        for name in _RESERVED_DIRECTORIES:
            # casefolded: on a case-insensitive filesystem "Files" is files/
            if relative.parts[0].casefold() == name:
                raise ConfigError(
                    f"in-place file {file} is inside the reserved '{name}/' "
                    f"directory of {out}"
                )
        # The relative path becomes the link and the directory a target
        # gates, both of which a case-sensitive host takes literally. Where
        # the filesystem let the file be reached under another spelling, the
        # link would 404 there and the gate would name a directory that does
        # not exist. Refused rather than corrected: the filename is part of
        # it, and the index must publish the name the user wrote or none.
        actual = _on_disk(root, relative, listings)
        # by parts: Windows paths compare equal whatever their case
        if actual.parts != relative.parts:
            # shown under the file's own spelling of the output directory, so
            # the two paths differ only where the mismatch is
            spelled = Path(*file.parts[: -len(relative.parts)]) / actual
            raise ConfigError(
                f"in-place file {file} does not match the case of the path on "
                f"disk ({spelled})"
            )
        located[file] = relative.as_posix()
    return located


def _in_place_directories(in_place: Mapping[Path, str]) -> tuple[str, ...]:
    """Return the sorted, unique site-relative directories of ``in_place``.

    From the mapping of every *configured* in-place file, not from what the
    index ends up listing: this is what a target gates, and a package dropped
    from the index is still on disk.
    """
    return tuple(sorted({posixpath.dirname(path) for path in in_place.values()}))


# What a directory may be called for a target to put credentials in front of
# it. A gate is written into a host's own configuration syntax — an nginx
# location prefix is unquoted — where a space, a quote, a brace or a `;` in a
# name the user chose ends the rule or starts another. The rule belongs to the
# mode rather than to one target, so that it is settled from the arguments,
# before anything is fetched or written, and holds for a target that has not
# been written yet. The nginx target checks again for itself.
_GATEABLE_DIRECTORY = re.compile(r"[A-Za-z0-9._/-]+")


def _check_gateable(directories: Iterable[str]) -> None:
    """Raise ``ConfigError`` for an in-place directory no gate can safely name."""
    for directory in directories:
        if not _GATEABLE_DIRECTORY.fullmatch(directory):
            raise ConfigError(
                f"in-place directory {directory!r} cannot be password-protected "
                "under 'assets: redirect'; use only letters, digits, '.', '_' "
                "and '-' in its path"
            )


def _copied_sources(
    cfg: Config, out: Path, in_place: Mapping[Path, str]
) -> tuple[tuple[Path, ...], int, int]:
    """Return the ``files`` paths to index, and how many were left out, by kind.

    A path to be copied that is already under the output directory is left
    out. A recursive glob beside the output directory matches the copies an
    earlier build wrote under ``files/``; indexed, they would shadow their own
    sources — a deleted package would live on and a rebuilt one stay stale.
    Those are the first count. Anything else under the output directory is the
    second: not a copy of anything, most likely packages meant to be served
    where they sit by an entry that does not say so.

    In-place files are under the output directory by definition and are kept.
    (``out`` need not exist yet; ``resolve()`` does not require it to.)
    """
    root = out.resolve()
    aliases: dict[Path, bool] = {}
    kept = []
    copies = elsewhere = 0
    for path in cfg.files:
        if (
            path in in_place
            or (relative := _site_relative(path, root, aliases)) is None
        ):
            kept.append(path)
        # casefolded for the reason the reserved names are
        elif relative.parts[0].casefold() == "files":
            copies += 1
        else:
            elsewhere += 1
    return tuple(kept), copies, elsewhere


def _expand_patterns(
    repositories: tuple[str, ...],
    exclude: tuple[str, ...],
    token: str,
) -> tuple[str, ...]:
    """Expand ``OWNER/PATTERN`` entries by listing each owner's repositories.

    Matches are sorted and spliced where their pattern stood, because duplicate
    filenames across repositories resolve first-occurrence-wins — order is
    behavior, not presentation. Exclusions apply to expansions only: a
    repository named explicitly is always indexed.

    Every comparison is on casefolded strings, including the per-owner listing
    cache: GitHub owner and repository names are case-insensitive, so
    ``Org/lib-*`` and ``org/app-*`` must share one listing rather than paginate
    the same organization twice.
    """
    listings: dict[str, list[str]] = {}
    resolved: list[str] = []
    seen: set[str] = set()

    def add(repository: str) -> bool:
        """Append ``repository`` unless already resolved; True when it was new."""
        if repository.casefold() in seen:
            return False
        seen.add(repository.casefold())
        resolved.append(repository)
        return True

    for entry in repositories:
        owner, name = entry.split("/")
        if not is_pattern(name):
            add(entry)
            continue
        key = owner.casefold()
        if key not in listings:
            try:
                listings[key] = index.fetch_repositories(owner, token)
            except urllib.error.HTTPError as error:
                if error.code == 404:
                    raise ConfigError(
                        f"{owner!r} is not a visible organization or user"
                    ) from error
                raise
        matched = sorted(
            found
            for found in listings[key]
            if fnmatchcase(found.split("/", 1)[1].casefold(), name.casefold())
        )
        if not matched:
            raise ConfigError(f"no repositories matched {entry!r}")
        kept = [
            found
            for found in matched
            if not any(
                fnmatchcase(found.casefold(), pattern.casefold()) for pattern in exclude
            )
        ]
        if not kept:
            raise ConfigError(
                f"every repository matching {entry!r} is excluded by "
                "exclude_repositories"
            )
        # count what this pattern actually contributes: reporting the match
        # count would overstate it when an earlier pattern already claimed some
        added = 0
        for found in kept:
            added += add(found)
        typer.echo(f"expanded {entry!r} to {added} repositories", err=True)
    return tuple(resolved)


def _warn_missing_metadata(projects: index.Projects) -> None:
    """Warn per repository about wheels the index can advertise no metadata for.

    Link mode can never close this gap — the sidecar would have to live at
    GitHub's ``<url>.metadata``, which we cannot write — and redirect mode
    under ``missing_metadata: warn`` has chosen not to. Same gap, same warning.
    """
    for repo_name, (missing, total) in index.metadata_coverage(projects).items():
        if missing:
            typer.echo(
                f"warning: {repo_name}: {missing} of {total} wheels have no "
                ".metadata asset; resolvers must download full wheels for "
                "dependency metadata",
                err=True,
            )


@app.command("index")
def build_index(
    repos: Annotated[
        list[str] | None,
        typer.Argument(
            metavar="[REPO]...",
            help="GitHub repositories as OWNER/NAME; defaults to "
            "$GITHUB_REPOSITORY (omit when using --config)",
        ),
    ] = None,
    out: Annotated[Path, typer.Option(help="Directory to write the index to")] = Path(
        "_site"
    ),
    config: Annotated[
        Path | None,
        typer.Option(
            "--config",
            help=(
                "YAML config aggregating multiple repositories and local files "
                "(list the repositories in it, not on the command line)"
            ),
        ),
    ] = None,
    token: Annotated[
        str | None,
        # Two names for one value, in preference order. GHR_PYPI_TOKEN exists
        # because exporting GITHUB_TOKEN in a shell hijacks gh and VSCode git
        # auth, and a GitHub Actions secret cannot even be named GITHUB_TOKEN —
        # the GITHUB_ prefix is reserved. The old name stays honored so a
        # workflow passing the built-in `github.token` keeps working.
        typer.Option(
            envvar=["GHR_PYPI_TOKEN", "GITHUB_TOKEN"],
            help="GitHub API token (not needed for a build from 'files' alone)",
        ),
    ] = None,
    mirror: Annotated[
        bool,
        typer.Option(
            "--mirror",
            help="Download assets into the site instead of linking to GitHub; "
            "shorthand for 'assets: mirror' (with --config, set that in the "
            "config file instead)",
        ),
    ] = False,
    target: Annotated[
        str | None,
        typer.Option(
            "--target",
            help="Deployment target emitting host artifacts "
            "(with --config, set 'target' in the config file instead)",
        ),
    ] = None,
    target_out: Annotated[
        Path,
        typer.Option(
            "--target-out",
            help="Directory for operator artifacts that must NOT be published "
            "(allowed with --config, like --out)",
        ),
    ] = Path("."),
) -> None:
    """Build a PEP 503 package index from GitHub release assets and local files."""
    try:
        cfg = _resolve_config(
            repos,
            config,
            mirror=mirror,
            env_repo=os.environ.get("GITHUB_REPOSITORY"),
            target=target,
        )
        # here, with the rest of the configuration: knowable from the
        # arguments alone, so before any request and before anything is written
        in_place = _in_place_site_paths(cfg, out)
        in_place_directories = _in_place_directories(in_place)
        if cfg.assets == "redirect":
            # the one mode whose packages are private, so the one in which
            # each of these directories has to be put behind credentials
            _check_gateable(in_place_directories)
    except ConfigError as error:
        typer.echo(f"error: {error}", err=True)
        raise typer.Exit(1) from error
    if cfg.repositories and not token:
        typer.echo("error: provide --token or set GHR_PYPI_TOKEN", err=True)
        raise typer.Exit(1)
    # a files-only build reaches nothing that reads it: every consumer below
    # is skipped for local entries, and there are no others
    token = token or ""
    # Resolve the target and claim its output directory before the first
    # network request. Both failures are knowable from the arguments alone, so
    # discovering either one after downloading every asset and writing the
    # whole site would be a waste the user cannot avoid.
    try:
        selected = get_target(cfg.target)
    except ValueError as error:
        typer.echo(f"error: {error}", err=True)
        raise typer.Exit(1) from error
    if cfg.assets == "redirect" and not getattr(selected, "supports_redirect", False):
        # optional attribute, read defensively: a target written before the
        # mode existed simply cannot serve it, and must not have to declare so
        qualified = sorted(
            name
            for name, candidate in available_targets().items()
            if getattr(candidate, "supports_redirect", False)
        )
        typer.echo(
            f"error: target {cfg.target!r} cannot serve 'assets: redirect'; "
            f"targets that can: {', '.join(qualified)}",
            err=True,
        )
        raise typer.Exit(1)
    if cfg.auth == "github":
        # same defensive read as supports_redirect, for the same reason
        if not getattr(selected, "supports_github_auth", False):
            qualified = sorted(
                name
                for name, candidate in available_targets().items()
                if getattr(candidate, "supports_github_auth", False)
            )
            typer.echo(
                f"error: target {cfg.target!r} cannot serve 'auth: github'; "
                f"targets that can: {', '.join(qualified)}",
                err=True,
            )
            raise typer.Exit(1)
        if cfg.gate_repository is None:
            # The workflow's own repository is the index repository for every
            # template deployment, which is exactly the gate the mode wants.
            gate = os.environ.get("GITHUB_REPOSITORY")
            if not gate:
                typer.echo(
                    "error: 'auth: github' needs 'gate_repository' "
                    "(or $GITHUB_REPOSITORY)",
                    err=True,
                )
                raise typer.Exit(1)
            try:
                check_slug(gate, "GITHUB_REPOSITORY")
                if _WEBHOOK_DOT_SEGMENT.search(gate) or ".." in gate:
                    raise ConfigError(f"GITHUB_REPOSITORY {gate!r} is not OWNER/NAME")
            except ConfigError as error:
                typer.echo(f"error: {error}", err=True)
                raise typer.Exit(1) from error
            cfg = replace(cfg, gate_repository=gate)
    try:
        target_out.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        typer.echo(f"error: cannot create --target-out {target_out}: {error}", err=True)
        raise typer.Exit(1) from error
    try:
        cfg = replace(
            cfg,
            repositories=_expand_patterns(
                cfg.repositories, cfg.exclude_repositories, token
            ),
        )
    except ConfigError as error:
        typer.echo(f"error: {error}", err=True)
        raise typer.Exit(1) from error
    except (*_NETWORK_ERRORS, index.PaginationError) as error:
        typer.echo(f"error: listing repositories failed: {error}", err=True)
        raise typer.Exit(1) from error
    releases = []
    try:
        for current in cfg.repositories:
            fetched = index.fetch_releases(current, token)
            for release in fetched:
                # fetched payloads are fresh json.load output; safe to tag in place
                release["_source_repo"] = current
            releases.extend(fetched)
    except (*_NETWORK_ERRORS, index.PaginationError) as error:
        typer.echo(f"error: GitHub API request for {current} failed: {error}", err=True)
        raise typer.Exit(1) from error
    local_files, copies, elsewhere = _copied_sources(cfg, out, in_place)
    if copies:
        typer.echo(
            f"warning: ignoring {copies} file(s) under the output directory {out}; "
            "they are copies written by an earlier build",
            err=True,
        )
    if elsewhere:
        # not copies of anything: saying they were would send the user looking
        # for a build that never ran, when the entry only needs marking
        typer.echo(
            f"warning: ignoring {elsewhere} file(s) under the output directory "
            f"{out}; to index files where they sit, list them with "
            "'in_place: true'",
            err=True,
        )
    try:
        # pass via module attribute so tests can monkeypatch index.hash_url
        projects = index.collect_projects(
            releases,
            hash_url=index.hash_url,
            missing_digest=cfg.missing_digest,
            defer_hash=cfg.assets == "mirror",
            metadata=cfg.metadata,
            filters=cfg.filters,
            files=local_files,
            files_first=cfg.files_first,
            in_place=in_place,
        )
    except _NETWORK_ERRORS as error:
        typer.echo(f"error: downloading a release asset failed: {error}", err=True)
        raise typer.Exit(1) from error
    except index.LocalFileError as error:
        typer.echo(f"error: reading a local file failed: {error}", err=True)
        raise typer.Exit(1) from error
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
        # mirror mode's own extraction below already covers every wheel the
        # site serves; the other modes serve none but the local ones — just
        # copied into files/, or in place
        try:
            index.extract_metadata(projects, out, local_only=True)
        except OSError as error:
            typer.echo(
                f"error: writing metadata for a local file failed: {error}", err=True
            )
            raise typer.Exit(1) from error
    if cfg.assets == "mirror":
        try:
            index.mirror_files(projects, out, token)
        except index.MirrorError as error:
            typer.echo(f"error: {error}", err=True)
            raise typer.Exit(1) from error
        except _NETWORK_ERRORS as error:
            typer.echo(f"error: downloading a release asset failed: {error}", err=True)
            raise typer.Exit(1) from error
        if cfg.metadata:
            try:
                index.extract_metadata(projects, out)
            except OSError as error:
                typer.echo(f"error: writing package metadata failed: {error}", err=True)
                raise typer.Exit(1) from error
    elif cfg.assets == "redirect":
        try:
            # redirect_urls first: it rejects a malformed or missing api_url,
            # so a bad entry fails before any wheel is downloaded. It does not
            # modify api_url, so the two calls after it still see what they
            # need — do not "optimise" this order back.
            index.redirect_urls(projects)
            if cfg.metadata and cfg.missing_metadata == "extract":
                index.extract_missing_metadata(projects, out, token)
            index.write_manifest(projects, out)
        except index.RedirectError as error:
            typer.echo(f"error: {error}", err=True)
            raise typer.Exit(1) from error
        except _NETWORK_ERRORS as error:
            typer.echo(f"error: downloading a release asset failed: {error}", err=True)
            raise typer.Exit(1) from error
        if cfg.metadata and cfg.missing_metadata == "warn":
            # 'warn' buys back the downloads by giving up the sidecars, which
            # leaves exactly the gap link mode has — so it reports it the same way
            _warn_missing_metadata(projects)
    elif cfg.metadata:
        _warn_missing_metadata(projects)
    index_url = cfg.url.rstrip("/") + "/simple/" if cfg.url else None
    index.write_site(
        projects,
        out,
        title=cfg.title,
        index_url=index_url,
        templates_dir=cfg.templates,
        formats=cfg.formats,
    )
    # after write_site, which is what creates out_dir: the target runs against
    # the finished site, so it can read the tree it is describing
    try:
        result = selected.emit(
            SiteContext(
                projects=projects,
                out_dir=out,
                target_dir=target_out,
                title=cfg.title,
                index_url=index_url,
                assets=cfg.assets,
                formats=cfg.formats,
                auth=cfg.auth,
                gate_repository=cfg.gate_repository,
                in_place_directories=in_place_directories,
            )
        )
        if isinstance(result, (str, bytes)) or not isinstance(result, Iterable):
            # a target that returns None — the shape a plugin author gets by
            # forgetting the return — would otherwise blow up as a bare
            # TypeError in the echo loop, after the success line was printed
            typer.echo(
                f"error: {cfg.target} target returned {type(result).__name__}, "
                "expected a sequence of paths",
                err=True,
            )
            raise typer.Exit(1)
        # materialize inside this guard rather than iterating lazily below:
        # emit is annotated Sequence, but a plugin that ignores that and
        # yields as it writes would otherwise defer every write past this
        # except clause and fail after the build reported success
        written = list(result)
    except index.RedirectError as error:
        # a target refusing something it cannot serve safely. A verdict on
        # the configuration, so it reads like the other RedirectErrors above
        # rather than as a failure of the target
        typer.echo(f"error: {error}", err=True)
        raise typer.Exit(1) from error
    except OSError as error:
        typer.echo(f"error: {cfg.target} target failed: {error}", err=True)
        raise typer.Exit(1) from error
    typer.echo(f"wrote index for {len(projects)} project(s) to {out}")
    # naming each artifact is what keeps one landing outside the published
    # tree — --target-out defaults to the working directory — from being a
    # surprise the operator only finds at commit time
    for path in written:
        typer.echo(f"wrote {path} for the {cfg.target} target")


@app.command("extract-meta")
def extract_meta(
    paths: Annotated[
        list[Path],
        typer.Argument(
            metavar="PATH...",
            help="Wheels, or directories to scan (non-recursively) for *.whl",
        ),
    ],
) -> None:
    """Write each wheel's PEP 658 core metadata to <wheel>.metadata.

    Upload the sidecars alongside their wheels in the same release: the index
    can only advertise metadata that lives at the wheel's own URL plus
    .metadata.
    """
    wheels: list[Path] = []
    for path in paths:
        if not path.exists():
            typer.echo(f"error: {path} does not exist", err=True)
            raise typer.Exit(1)
        if path.is_dir():
            found = sorted(path.glob("*.whl"))
            if not found:
                typer.echo(f"error: no wheels in {path}", err=True)
                raise typer.Exit(1)
            wheels.extend(found)
        elif path.suffix == ".whl":
            wheels.append(path)
        else:
            typer.echo(f"error: {path} is not a wheel", err=True)
            raise typer.Exit(1)
    wheels = list(dict.fromkeys(wheels))
    # read everything before writing anything: either every sidecar lands or
    # none does, so a failure never leaves a release half-annotated
    payloads: list[tuple[Path, bytes]] = []
    for wheel in wheels:
        try:
            payloads.append(
                (index.metadata_path(wheel), index.read_wheel_metadata(wheel))
            )
        except (OSError, zipfile.BadZipFile) as error:
            typer.echo(
                f"error: cannot extract metadata from {wheel}: {error}", err=True
            )
            raise typer.Exit(1) from error
    for target, payload in payloads:
        try:
            target.write_bytes(payload)
        except OSError as error:
            typer.echo(f"error: cannot write {target}: {error}", err=True)
            raise typer.Exit(1) from error
        typer.echo(f"wrote {target}")
    typer.echo(f"extracted metadata from {len(wheels)} wheel(s)")


_WEBHOOK_WORKER = "webhook_worker.js"

# The Worker's name, and therefore the host in its workers.dev URL. Shared by
# the manifest and the checklist so the payload URL the operator is told to
# paste into GitHub is the one the deploy actually creates.
_WEBHOOK_NAME = "ghr-pypi-webhook"

# Pinned rather than "today", for the reason the cloudflare target pins its
# own: a compatibility date states which runtime semantics the Worker was
# tested against, so regenerating the bundle must not silently move it.
_WEBHOOK_COMPATIBILITY_DATE = "2026-08-09"

# The shape webhook_worker.js enforces on INDEX_REPO at runtime, restated here
# so a repository it would refuse — with a 500 on every delivery, long after
# the deploy looked fine — is refused while it is still a typo on a command
# line. It is also what keeps the interpolation below honest: check_slug alone
# admits quotes and newlines, which would rewrite the generated wrangler.toml.
_WEBHOOK_REPO = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")
_WEBHOOK_DOT_SEGMENT = re.compile(r"(^|/)\.+($|/)")

_WEBHOOK_WRANGLER = """\
# Generated by ghr-pypi. REGENERATED ON EVERY RUN — re-apply any edit.
name = "{name}"
main = "worker.js"
compatibility_date = "{compatibility_date}"

[vars]
INDEX_REPO = "{index_repo}"
"""

# A checklist, not an explanation: every command below is `wrangler ...` and
# never `wrangler pages ...`, because this is a standalone Worker. The Pages
# family would bind the secrets to a Pages project instead, and the receiver
# would answer every delivery with "Receiver is not configured".
_WEBHOOK_SETUP = """\
# Deploying the ghr-pypi webhook receiver

This Worker turns a release published in *any* repository the webhook covers
into a `repository_dispatch` that rebuilds the index in
`{index_repo}`. Without it, only a release in that repository rebuilds it.

Generated by ghr-pypi and **regenerated on every run**, along with the
`wrangler.toml` beside it — edits to either are lost.

Run everything below from the directory holding this file: wrangler discovers
`wrangler.toml` by walking up from the working directory, and that file is
where the Worker's name and `INDEX_REPO` come from.

Every command is a plain `wrangler ...`. This is a standalone Worker, not a
Pages project, so the `wrangler pages ...` family would configure something
else and leave this receiver unconfigured.

## 1. Deploy

```
wrangler deploy
```

This publishes the Worker and prints its URL, of the form
`https://{name}.<your-subdomain>.workers.dev` —
the payload URL step 3 asks for.

Deploy first, unlike a Pages project, where the secrets have to be bound before
the deployment that reads them. A Worker is the other way round: `wrangler
secret put` publishes a new version immediately, so a secret bound in step 2
needs no redeploy — while running step 2 first would find no Worker of this
name and offer to create a placeholder one instead, which a non-interactive
shell accepts silently. Between the two steps the receiver answers every
request with `500 Receiver is not configured`, which is safe: it is failing
closed, and nothing is pointed at it until step 3.

## 2. Bind both secrets

```
wrangler secret put WEBHOOK_SECRET
wrangler secret put GHR_PYPI_TOKEN
```

Both are required, and neither ever leaves the Worker. `WEBHOOK_SECRET` is any
high-entropy string — keep it, because step 3 asks GitHub for the same value.
`GHR_PYPI_TOKEN` needs `contents: write` and nothing else on
`{index_repo}` — on a fine-grained token, the *Contents* permission at
*Read and write*. That is what `POST /repos/OWNER/NAME/dispatches` requires.

Rotating either one later is this step again, with no redeploy.

## 3. Create the webhook

In the organization (or repository) settings, under Webhooks → Add webhook:

- **Payload URL** — the URL step 1 printed.
- **Content type** — `application/json`.
- **Secret** — the exact `WEBHOOK_SECRET` value from step 2. A mismatch is a
  401 on every delivery, visible in the hook's Recent Deliveries.
- **Which events** — "Let me select individual events", then **Releases**
  only. Everything else is signature-checked and dropped with a 204, so
  sending more only burns invocations.

The two scopes need different standing, and the organization one is the
stricter: GitHub requires an organization **owner** to create an organization
webhook, while a repository webhook needs only repository ownership or admin
access on that repository. One organization webhook covers every repository the
organization owns, which is the point of this receiver; per-repository hooks are
the fallback when you administer the repositories but do not own the
organization.

GitHub sends a `ping` on creation; the receiver answers `200 pong`, so a green
first delivery means the secret matches.

## 4. Make the index repository listen

The index repository —
`{index_repo}` — must have a workflow triggered by `repository_dispatch` on the
type `ghr-pypi-rebuild`, which is the event type this Worker sends. Until it
does, every hop still reports success and nothing rebuilds: GitHub's dispatch
endpoint answers this Worker `204 No Content`, and this Worker answers GitHub
`202`, a green delivery. Neither number says whether a workflow was listening.
"""


@app.command("webhook")
def webhook(
    index_repo: Annotated[
        str,
        typer.Option(
            "--index-repo",
            help="Repository whose Pages workflow rebuilds the index, as OWNER/NAME",
        ),
    ],
    out: Annotated[
        Path,
        typer.Option("--out", help="Directory to write the receiver into"),
    ] = Path("webhook"),
) -> None:
    """Write a Cloudflare Worker that rebuilds the index on a release elsewhere.

    A release in the index's own repository already triggers its Pages
    workflow; a release anywhere else does not, so an aggregating index goes
    stale. Deploy this receiver and point an organization webhook at it.

    Use this only where you have the standing to create the webhook: an
    organization webhook requires an organization owner, a repository webhook
    ownership or admin access on that repository. SETUP.md, written beside the
    Worker, is the deployment checklist.
    """
    # validate before creating anything: a rejected --index-repo must not leave
    # an empty directory behind for the operator to wonder about
    try:
        check_slug(index_repo, "--index-repo")
    except ConfigError as error:
        typer.echo(f"error: {error}", err=True)
        raise typer.Exit(1) from error
    if is_pattern(index_repo):
        typer.echo(
            f"error: --index-repo {index_repo!r} must name one repository, "
            "not a pattern",
            err=True,
        )
        raise typer.Exit(1)
    if (
        not _WEBHOOK_REPO.match(index_repo)
        or ".." in index_repo
        or _WEBHOOK_DOT_SEGMENT.search(index_repo)
    ):
        typer.echo(
            f"error: --index-repo {index_repo!r} is not a GitHub repository name; "
            "use letters, digits, '.', '_' and '-' either side of the slash",
            err=True,
        )
        raise typer.Exit(1)
    worker = (
        resources.files("ghr_pypi")
        .joinpath(_WEBHOOK_WORKER)
        .read_text(encoding="utf-8")
    )
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        typer.echo(f"error: cannot create --out {out}: {error}", err=True)
        raise typer.Exit(1) from error
    for name, content in (
        ("worker.js", worker),
        (
            "wrangler.toml",
            _WEBHOOK_WRANGLER.format(
                name=_WEBHOOK_NAME,
                compatibility_date=_WEBHOOK_COMPATIBILITY_DATE,
                index_repo=index_repo,
            ),
        ),
        ("SETUP.md", _WEBHOOK_SETUP.format(name=_WEBHOOK_NAME, index_repo=index_repo)),
    ):
        target = out / name
        try:
            target.write_text(content, encoding="utf-8")
        except OSError as error:
            typer.echo(f"error: cannot write {target}: {error}", err=True)
            raise typer.Exit(1) from error
        typer.echo(f"wrote {target}")
    # the three lines above name files; this one names the next move, which for
    # a bundle that nothing deploys on its own is the part an operator misses
    typer.echo(f"wrote a webhook receiver for {index_repo} to {out}; see SETUP.md")
