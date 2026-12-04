.. include:: ./refs.rst

Changelog
=========

2026.12.04.1
------------

* Allow files configurations to use the directory in place instead of copying.


2026.12.04
----------

* New ``files`` configuration key: index wheels and sdists from local
  directories, files and globs, alone or alongside ``repositories``. Local
  files are always copied into ``<out>/files/``; a files-only build needs no
  token. Duplicate filenames between the two sources resolve by the order of
  the keys in the config file.
* The ``nginx`` target gates ``/files/`` with ``auth_basic`` in every
  ``assets: redirect`` build, whether or not it indexed local files, because
  the output directory is never pruned; the ``cloudflare`` target writes its
  ``/files/*`` cache rules whenever local files are indexed. Authors of
  third-party targets that set ``supports_redirect`` must now protect
  ``/files/`` as well as ``/_assets/``: under ``assets: redirect`` the site can
  hold private packages there, and a target that gates only ``/_assets/``
  would serve them openly.
* ``FileEntry`` gained a ``local_path`` key, and ``site.projects`` can now
  contain entries with an empty ``api_url`` and ``source_repo`` — the ones
  indexed from ``files``. A third-party redirect target must skip them
  (``index.is_local``) rather than pass them to ``index.asset_id``.
* A ``files`` entry may now be a mapping, ``{path: ..., in_place: true}``, for
  packages that already sit inside the output directory: they are indexed and
  linked where they are instead of being copied into ``<out>/files/``, and
  their :pep:`658` sidecars are written beside them. An in-place file must be
  in a subdirectory of ``--out`` other than ``simple/``, ``files/`` and
  ``_assets/``; the command line checks that before any request. In-place
  files are not snapshotted, so one changed after a build leaves the index
  advertising a stale hash until the next build, and they get no ``immutable``
  cache policy. On a filesystem that ignores letter case the path must be
  spelled as it is on disk, or the build stops with ``in-place file ... does
  not match the case of the path on disk (...)``. A sidecar already beside an
  in-place wheel is replaced when it differs from the wheel's metadata, with a
  ``warning: ... .metadata replaced`` line. The ``'files' entries must be
  strings`` validation message now reads ``must be strings or mappings``.
* A file reached both by an ``in_place`` entry and by a copied glob or
  directory is served in place, so a recursive glob beside the output
  directory can sit next to an in-place entry. Only a copied entry that names
  such a file literally is an error (``is listed both in place and to be
  copied``).
* The ``ignoring N file(s) under the output directory`` warning is now two.
  Paths under ``<out>/files/`` keep the old wording; paths to be copied from
  anywhere else inside ``--out`` are reported as ``to index files where they
  sit, list them with 'in_place: true'``.
* Under ``assets: redirect`` the ``nginx`` target gates each in-place
  directory — the whole tree beneath it — with its own ``auth_basic``
  location. Every directory the configuration lists in place is gated, whether
  or not any package in it reached the index, for as long as the entry stays.
  A symlink elsewhere in the served tree that points into such a directory is
  not gated. The command line refuses, before any request or write and for
  every target, an in-place directory whose path is outside
  ``[A-Za-z0-9._/-]`` under that mode. The ``cloudflare`` target writes a
  ``.metadata`` content-type rule per in-place directory, and its Worker types
  any ``.whl.metadata`` path. A ``RedirectError`` raised by a target's
  ``emit`` is now reported as ``error: <message>`` rather than escaping.
* ``FileEntry`` gained a ``site_path`` key, with ``index.is_in_place`` to read
  it, and ``SiteContext`` gained ``in_place_directories``. For authors of
  third-party targets: a local entry is no longer necessarily under
  ``files/``; ``index.has_local_files`` is renamed ``index.has_copied_files``
  (the old name remains as an alias), means "files were copied into
  ``files/``" and is false for a build whose local files are all in place;
  ``index.quote_site_path`` URL-encodes a site path as the index links do; and
  a target that sets ``supports_redirect`` must protect every directory in
  ``SiteContext.in_place_directories`` as well as ``/files/`` and
  ``/_assets/``. That field lists every configured in-place directory and must
  not be re-derived from ``projects``: a package dropped from the index is
  still on disk.

2026.11.22
----------

* Drop python 3.10 support.

2026.8.14.1
-----------

* Order packages in the simple index by version order not alphabetical.

2026.8.14
---------

* Do not stop at first page of releases.
* Project pages now list files in :pep:`440` version order, oldest first —
  the lexical filename sort put ``1.10.0`` before ``1.2.0``. A version's
  wheels and sdist stay adjacent, pre-releases sort before their release, and
  files whose version cannot be parsed sort last, matching the :pep:`700`
  ``versions`` list, which was already ordered this way.
* Allow wild card specifiers for repositories within orgs in the config file.
* Deployment targets: ``target: cloudflare`` writes Cloudflare Pages cache
  headers and ``target: nginx`` writes a server snippet, through a documented
  ``ghr_pypi.targets`` plugin interface.
* ``assets: redirect``: serve private repositories without mirroring. Every
  index link points at the site's own ``_assets/`` paths, the build emits an
  allow-list of the published assets beside them, and the ``cloudflare`` target
  ships a token-holding Cloudflare Worker that authenticates the whole site and
  redirects each asset request to GitHub's short-lived signed URL. Targets opt
  in with a ``supports_redirect`` attribute; any target that does not is
  refused the mode.
* The ``nginx`` target now supports ``assets: redirect`` too, serving private
  release assets on **stock nginx** with no additional modules — no njs and no
  ``auth_request``. It emits an ``/_assets/`` location gated by ``auth_basic``
  that proxies to GitHub's asset API and returns the signed 302 unfollowed,
  plus ``ghr-pypi-assets.conf`` — the allow-list as a generated ``map``,
  ``include``\ d at ``http`` level because ``map`` is valid nowhere else.
  Neither file contains the token or a password; both are ``include``\ d from
  paths the build deliberately does not write.
* New ``missing_metadata`` key (``extract`` | ``warn``, default ``extract``),
  accepted only under ``assets: redirect``: it decides whether a wheel whose
  release carries no ``.metadata`` asset is downloaded once so the sidecar can
  be written into the site — :pep:`658` metadata for a private repository
  without mirroring its wheels.
* Added ``ghr-pypi webhook --index-repo OWNER/NAME [--out DIRECTORY]``, which
  writes a standalone Cloudflare Worker (plus ``wrangler.toml`` and a
  ``SETUP.md`` checklist). Pointed at a GitHub organization webhook, it
  validates each delivery's HMAC signature and turns a release published in
  *any* repository the hook covers into a ``repository_dispatch`` that rebuilds
  the index. Independent of ``target``.
* The Pages workflow now also triggers on ``repository_dispatch`` of type
  ``ghr-pypi-rebuild``, which is what the receiver — or a releasing
  repository's own workflow — sends. See "How do I rebuild when another
  repository releases?" for all three ways to keep an aggregating index fresh.
* The tutorials now assume a repository whose release process already attaches
  wheels to its Releases, and none of them writes a package for you. There are
  four: GitHub Pages, indexing other repositories, and a private index under
  ``assets: redirect`` on each of the two redirectors — a Cloudflare Worker and
  stock nginx. The nginx one replaces the static-site walkthrough; content
  negotiation moved to "How do I serve the PEP 691 JSON API?".
* New ``auth: github`` mode for the ``cloudflare`` target under
  ``assets: redirect``: clients authenticate with their **own** fine-grained
  GitHub tokens as the Basic-auth password. Served pages require the token to
  read a ``gate_repository`` (default: the repository the build runs in), and
  each download forwards the client's token to GitHub, which answers per
  repository — per-user identity and revocation, per-repository access
  control, and a Worker that stores no secret at all. Targets opt in with a
  ``supports_github_auth`` attribute, exactly as ``supports_redirect`` works.
* The redirector no longer caches GitHub's signed URLs (in either auth mode):
  under per-user tokens a cached URL minted with one user's authorization
  would answer another user's request, and rather than key the cache per
  token it is gone — one extra GitHub subrequest per download.
* The GitHub token is now named ``GHR_PYPI_TOKEN`` everywhere it appears: the
  CLI reads that environment variable first (``GITHUB_TOKEN`` still works as a
  fallback, so workflows passing the built-in ``github.token`` are unaffected),
  and the Cloudflare redirector and webhook receiver read it as their secret
  name — a **breaking** rename for existing deployments, which must re-bind the
  secret under the new name on their next deploy. The old name was overloaded:
  exporting ``GITHUB_TOKEN`` in a shell hijacks ``gh`` and VSCode git auth, and
  a GitHub Actions secret cannot even be called ``GITHUB_TOKEN``.
* The Cloudflare tutorial is now turnkey: it starts from the
  `cloudflare-pypi-template <https://github.com/bckohan/cloudflare-pypi-template>`_
  repository, whose single idempotent workflow creates the Pages project, binds
  the Worker's secrets, builds, and deploys — entirely from GitHub Actions,
  with nothing run locally. The index rebuilds daily by default; the tutorial
  closes with per-repository ``repository_dispatch`` for instant rebuilds, and
  the organization webhook receiver moved to
  "How do I rebuild when another repository releases?".
* Raised the minimum ``typer`` to 0.18. click 8.3 moved required-option
  enforcement, and typer 0.16/0.17 paired with it stop reporting a missing
  required option at all, passing ``None`` into the command instead —
  ``ghr-pypi webhook`` with no ``--index-repo`` exited 1 complaining about a
  repository named ``None`` rather than 2 with a usage message.
* **Deprecated:** the ``mirror`` key is now ``assets: link | mirror``.
  ``mirror: true`` still works and warns.

2026.8.8
--------

* Support yank/exclude.
* ``repositories`` entries may use an ``fnmatch`` pattern in the name half —
  ``yourorg/*`` indexes every repository the token can read in that owner — with
  a new ``exclude_repositories`` key to subtract from expansions.
* Every GitHub list endpoint is now paginated: repositories with more than 100
  releases are read in full.
* The positional ``REPO`` argument takes zero or more repositories and defaults
  to ``$GITHUB_REPOSITORY``; ``--out`` defaults to ``_site`` and the config
  file's ``repositories`` key is optional. A GitHub Pages workflow can now run
  ``ghr-pypi index`` with no arguments.
* **Breaking:** the index build is now the ``index`` subcommand —
  ``ghr-pypi OWNER/NAME`` becomes ``ghr-pypi index OWNER/NAME``. Bare
  ``ghr-pypi`` prints help.
* Added ``ghr-pypi extract-meta PATH...``, which writes each wheel's :pep:`658`
  core metadata to ``<wheel>.metadata`` for upload as a release asset.


2026.8.6
--------

* Initial release.
* Aggregate releases from multiple repositories via ``--config`` (YAML).
* Template override hooks: a config-specified directory and ``builtin/``-prefixed block inheritance.
* Use GitHub's asset digests instead of downloading to hash; ``missing_digest``
  config policy for digest-less assets.
* Emit a PEP 691/700 JSON Simple API alongside the HTML index, controlled by
  the ``formats`` config key.
* ``mirror`` mode: download assets into the site (private-repo support,
  self-contained output, incremental re-builds).
* Serve PEP 658/714 core metadata: extracted from mirrored wheels, passed
  through from ``.metadata`` release assets, with per-repository coverage
  warnings.
* Release workflow publishes each wheel's PEP 658 ``.metadata`` as a
  release asset.
* ``yanked`` and ``exclude`` config keys, keyed by project then version:
  ``yanked`` marks files PEP 592 yanked (``data-yanked`` in the HTML, a
  ``yanked`` key in the JSON) while leaving them installable by exact pin;
  ``exclude`` keeps them out of the index entirely.
* Versions are computed at build time from git tags; no version strings are
  stored in the repository.
* Added a full Diátaxis documentation manual: tutorials, how-to guides, and
  reference.
