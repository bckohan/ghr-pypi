.. include:: ../refs.rst

.. _targets:

==================
Deployment targets
==================

A **target** writes the files one particular host needs *beside* the index — a cache-header
file, a server configuration snippet — and nothing else. It is selected with the
:ref:`config-target` key or the ``--target`` option, it runs once, after the site is on disk,
and it is handed a read-only description of the finished build.

What a target does **not** do is rewrite URLs. Where the index's links point is decided by
:ref:`config-assets`, and only by it. Keeping the two axes apart is what lets the same index
be deployed anywhere: ``assets`` decides what the site *is*, ``target`` decides what the host
needs to serve it. It is also what keeps targets cheap to write — a new target never has to
understand link rewriting, mirroring, or :pep:`658` sidecars.

The two axes meet in exactly one place, described under :ref:`targets-redirect`:
``assets: redirect`` points every link at a path the *host* must answer, so it is refused
unless the selected target says it can.

The default target is ``static``, which writes nothing. "No deployment artifacts" is a named
choice rather than an absence, so the command line always has a target to call.

The protocol
============

A target is any object with a ``name`` string and an ``emit`` method. There is no base class
to inherit and nothing to call at import time; ``Target`` is a :class:`typing.Protocol`, so a
plain class in your own package satisfies it structurally. Everything below lives in
``ghr_pypi.targets``, except :class:`~ghr_pypi.index.FileEntry`, which is what
``SiteContext.projects`` is made of.

.. autoclass:: ghr_pypi.targets.Target
   :members:

.. autoclass:: ghr_pypi.targets.SiteContext
   :members:

.. autoclass:: ghr_pypi.index.FileEntry

Not every entry is a GitHub release asset. One indexed from :ref:`config-files` is a real
file in the site, and it has an
empty ``api_url`` and an empty ``source_repo``. A target that derives anything from those
fields — a redirect-capable target building its allow-list, above all — must skip such an
entry rather than derive an asset id from it.

Nor is every local entry under ``files/``. By default the build has already copied the file
to ``out_dir/files/<project>/<filename>``. One from an entry marked
:ref:`in_place <config-files-in-place>` was never copied: it is served from wherever it
already sat inside ``out_dir``, and its ``site_path`` says where —
``wheels/foo-1.0-py3-none-any.whl``, a POSIX path relative to the site root, not
URL-encoded. ``site_path`` is empty for every other entry, and an entry that has one has a
``local_path`` too: in place narrows local, it is not an alternative to it.

Helpers in ``ghr_pypi.index`` answer these questions, and should be used instead of
reading ``local_path`` or ``site_path`` directly — they tolerate an entry built without the
key:

.. autofunction:: ghr_pypi.index.is_local

.. autofunction:: ghr_pypi.index.is_in_place

.. autofunction:: ghr_pypi.index.has_copied_files

.. autofunction:: ghr_pypi.index.has_local_files

Note what ``has_copied_files`` does and does not say. It answers "did this build copy
anything into ``files/``?", which is the question a target writing rules for that prefix
has. It is **false** for a build whose only local files are in place, even though
``is_local`` is true for each of them. ``has_local_files`` is the name it had before in-place
files existed, when the two questions were one; it is kept as an alias.

The places a build serves in-place packages from are **not** among these helpers, and are
not to be worked out from the entries. They are
:attr:`SiteContext.in_place_directories <ghr_pypi.targets.SiteContext.in_place_directories>`:
every directory the configuration lists in place, including one none of whose packages
became an entry. A package that is excluded, loses a duplicate-filename contest or is
skipped for its name leaves ``projects`` and stays on disk, so a list derived from
``site_path`` would be short by exactly the directories a gate matters most for. Those
directories are plain POSIX paths; one more helper writes such a path the way the index
links do, for a rule that is matched against a request path:

.. autofunction:: ghr_pypi.index.quote_site_path

.. autofunction:: ghr_pypi.targets.get_target

.. autofunction:: ghr_pypi.targets.available_targets

.. _targets-redirect:

``supports_redirect``
=====================

An **optional** class attribute, not a member of the protocol. Set it to ``True`` to declare
that this target installs something on the host capable of answering the ``_assets/`` paths
:ref:`config-assets` ``redirect`` links to, and of protecting ``/files/``:

.. code-block:: python

   class YourTarget:
       name = "yours"
       supports_redirect = True

The command line reads it as ``getattr(target, "supports_redirect", False)`` and, under
``assets: redirect``, refuses any target that does not declare it — exiting 1 with
``error: target '...' cannot serve 'assets: redirect'; targets that can: ...``, listing every
registered target that does. A target that never sets the attribute is therefore never handed
a mode it cannot serve, and never sees ``SiteContext.assets == "redirect"``.

Declaring it also commits the target to protecting ``/files/``, not only ``/_assets/``. Under
``assets: redirect`` the site can contain private packages there — local :ref:`config-files`
are copied into the site rather than redirected, and an output directory kept between builds
is never pruned — so a target that gates only ``/_assets/`` would serve them openly.

The same commitment covers every directory in ``site.in_place_directories``. Packages
indexed :ref:`in place <config-files-in-place>` are real files outside both prefixes, in
directories of the user's own naming, so neither of those gates sees them. A target that
authenticates every request, as the ``cloudflare`` Worker does, has nothing to add; one that
gates by path, as ``nginx`` does, needs a gate per directory.

That field is what must be gated, and it is deliberately not derived from ``projects``. It
holds every directory the *configuration* lists in place. A package in one of them that is
excluded, loses a duplicate-filename contest or is skipped for an unpublishable name never
becomes an entry in ``projects`` — and is still a file in the served tree. A target that
gated only the directories its entries point into would serve those packages to anyone.

Under ``assets: redirect`` the command line refuses, before the build starts, any in-place
directory whose path does not fully match ``[A-Za-z0-9._/-]+`` (see :ref:`cli`), so a
redirect-capable target is only ever handed names from that set. If a name still cannot be
expressed safely in whatever the target writes, raise ``ghr_pypi.index.RedirectError``
rather than skip it — skipping publishes the packages. The command line prints that
exception's message as ``error: <message>`` and exits 1.

Leaving it out of :class:`~ghr_pypi.targets.Target` is deliberate. A ``@runtime_checkable``
protocol checks that every named attribute *exists*, so adding this one would make
``isinstance(obj, Target)`` **false** for every target that does not set it — including
``static``, and every plugin written before the mode existed. The registry's own tests assert
that ``isinstance`` holds for a built-in, and they would be the first thing to break. An
optional attribute read defensively keeps the protocol describing what every target must have,
and lets a capability be something a target opts into.

The attribute says nothing about *how* the host serves those paths, and the builder does not
care: it writes the links and the manifest, and the target is responsible for the rest. Two
built-ins declare it — ``cloudflare`` with a Worker, ``nginx`` with a ``proxy_pass`` location
on stock nginx — and the two answer the same paths by entirely different means. See
:ref:`howto-private-without-mirroring` for both, deployed.

.. _targets-github-auth:

``supports_github_auth``
========================

The same contract again, for :ref:`config-auth` ``github``: an optional class attribute,
read as ``getattr(target, "supports_github_auth", False)``, refused with
``error: target '...' cannot serve 'auth: github'; targets that can: ...`` when absent.
Declare it only when whatever the target installs on the host can take a client-supplied
GitHub token from the Basic-auth password, validate it against the gate repository for
served pages, and forward it to GitHub's asset API for downloads. Of the built-ins only
``cloudflare`` does — stock nginx has no way to call GitHub per request, which is exactly
the kind of fact this attribute exists to state. ``SiteContext.auth`` and
``SiteContext.gate_repository`` carry the mode and the validated gate to a target that
declared it; every other target only ever sees ``auth == "basic"``.

.. _targets-out-dir:

``out_dir`` versus ``target_dir``
=================================

:class:`~ghr_pypi.targets.SiteContext` carries two directories, and choosing the wrong one is
the mistake with consequences:

``out_dir``
   The site — the value of ``--out``. **Everything under it is published.** Whatever host
   serves the index serves this tree, so a file written here is readable by anyone who can
   reach the index.

``target_dir``
   Operator-side output — the value of ``--target-out``, which defaults to the working
   directory. Nothing here is published; nothing here is copied into ``out_dir``.

The rule follows directly: an artifact the *host* consumes at deploy time belongs in
``out_dir``; an artifact a *person* consumes belongs in ``target_dir``. A server
configuration, a deploy script, an ``htpasswd`` file, anything holding a credential — all
``target_dir``. This is why the ``nginx`` target does not write next to the index: an nginx
snippet under ``out_dir`` would be served to every client that asked for it, and it names the
filesystem path the server roots at.

Because ``--target-out`` defaults to the working directory, an artifact written there lands
wherever the build was run. That is deliberate — it is in front of the operator rather than
buried — and it is why ``emit`` returns its paths: the command line echoes one
``wrote <path> for the <target> target`` line per artifact, so nothing appears silently.

Built-in targets
================

.. list-table::
   :header-rows: 1
   :widths: 16 30 54

   * - Name
     - Writes
     - Contents
   * - ``static``
     - nothing
     - The default. Emits no files and reports none.
   * - ``cloudflare``
     - ``<out>/_headers``, or the redirector
     - Cloudflare Pages cache rules, read at deploy time — **or**, under
       ``assets: redirect``, ``<out>/_worker.js`` plus ``wrangler.toml`` and ``SETUP.md``
       in ``<target-out>``, and no ``_headers`` at all.
   * - ``nginx``
     - ``<target-out>/ghr-pypi.conf``, plus the allow-list
     - A server-block snippet to ``include``; not a complete ``nginx.conf``. Under
       ``assets: redirect`` it gains an ``/_assets/`` location, a ``/files/`` gate and one
       gate per in-place directory, and is joined by
       ``<target-out>/ghr-pypi-assets.conf``, included at **http** level.

``cloudflare``
--------------

What this target writes depends on :ref:`config-assets`, and the two shapes are alternatives
rather than layers.

Under ``assets: link`` and ``assets: mirror`` it writes ``_headers`` into ``out_dir``, because
Cloudflare Pages reads it from the deployed tree — this one *is* a published artifact,
consumed by the host itself.

``/simple/*`` is given a short ``max-age`` with ``must-revalidate``: the index changes on
every release. Under ``assets: mirror``, and under ``assets: link`` whenever the build
copied local :ref:`config-files` into the site, two more rules are added — ``/files/*`` is
``immutable`` with a one-year ``max-age``, because a mirrored or local file never changes
under a given filename, and ``/files/*.metadata`` is pinned to ``application/octet-stream``,
which
Pages would otherwise guess wrong for an extension it does not know. The ``.metadata`` rule
carries no ``Cache-Control`` of its own on purpose: Pages joins the headers of every matching
rule, so it inherits immutability from ``/files/*`` above it, and a second copy could only
drift out of step with the first.

Under ``assets: link`` with no copied local files neither ``/files/`` rule is written,
because there is no ``files/`` directory to describe — that includes a build whose local
files are all served :ref:`in place <config-files-in-place>`. Both rules state a ``public``
cache policy, and nothing in this shape authenticates anyone: local files are as public as
the rest of the site.

Each directory the configuration lists in place (``site.in_place_directories``) gets one
rule of its own, under both of these modes — ``/<directory>/*.metadata``, pinned to
``application/octet-stream`` for the same reason as above, with the directory URL-encoded as
the index links encode it, by the same function:

.. code-block:: text

   /wheels/*.metadata
     Content-Type: application/octet-stream

That is all. There is **no** ``Cache-Control`` rule for an in-place directory: nothing stops
a file changing where it sits, so the target does not call it immutable, and it is served
under whatever Pages applies by default. The rule is written per directory whether or not
:ref:`config-metadata` is on, and whether or not any package in the directory reached the
index.

Under ``assets: redirect`` it writes the redirector **instead**, and **no** ``_headers`` file
at all:

``<out>/_worker.js``
   The redirector, in Pages' *advanced mode*. Pages reads it from the build output root and
   never serves it. Every request reaches it first, so its Basic auth gates the whole index,
   and it fetches its allow-list from the deployed ``_assets/manifest.json`` rather than
   carrying build data — a new release needs a Pages deploy, never a Worker redeploy.

``<target-out>/wrangler.toml``
   The deploy manifest. Operator-side (see :ref:`targets-out-dir`), and **regenerated on
   every build**: it hardcodes ``name = "ghr-pypi"``, so if your Pages project is called
   something else, the rename has to be re-applied after each build — or the file kept
   outside ``--target-out``.

``<target-out>/SETUP.md``
   The deploy steps and the secrets they need. Operator-side because a page describing how
   the index is gated must not be published.

``_headers`` is absent by design, not by omission. Cloudflare documents that "custom headers
defined in the ``_headers`` file are not applied to responses generated by Pages Functions,
even if the request URL matches a rule defined in ``_headers``" — and in advanced mode every
response, index pages included, is generated by ``_worker.js``. A ``_headers`` file here would
be inert *and* misleading: it states a ``public`` cache policy, and this mode puts the whole
site behind Basic auth, so a reader would take away both a rule that is not in force and one
that must not be. The Worker sets the caching and the ``.metadata`` content type itself, on
the responses it delegates to the assets binding, marking every delegated 200 ``private``.
Non-200s are passed through untouched, so a delegated 404 or 304 carries no ``Cache-Control``
at all — an immutable year on a miss would outlive the miss.

Local :ref:`config-files` need nothing extra here. They are static files under ``/files/``,
and every request reaches the Worker first, so they sit behind the same authentication as the
index pages — the shared credentials under :ref:`config-auth` ``basic``, the gate repository
check under ``github``, where there is no per-repository decision for a file that has no
repository. The Worker serves a 200 under ``/files/`` with
``private, max-age=31536000, immutable``, and a ``/files/`` path ending in ``.metadata`` as
``application/octet-stream``. Local files never appear in ``_assets/manifest.json``.

Files served :ref:`in place <config-files-in-place>` need nothing extra either, and for the
same reason: they are static files, and no request reaches one without passing the Worker's
authentication first. What differs is the caching. Outside ``/files/`` and ``/_assets/`` the
Worker cannot know a file is the build's own, so a 200 for an in-place package gets the
index pages' policy — ``private, max-age=300`` — and not the immutable year. Its sidecar is
recognised by suffix alone: any 200 whose path ends in ``.whl.metadata`` is served as
``application/octet-stream``, wherever it is.

A build from ``files`` alone needs no GitHub token, but what this target generates does not
change with it: under ``auth: basic``, ``SETUP.md`` still lists ``GHR_PYPI_TOKEN`` as one of
three required secrets. The Worker reads that secret in one place only — when it forwards an
``/_assets/`` download to GitHub — and an index with no release assets never gets that far,
so for local files the token goes unused. ``GHR_PYPI_USER`` and ``GHR_PYPI_PASSWORD`` are
checked on every request and are needed as written.

``nginx``
---------

Writes ``ghr-pypi.conf`` into ``target_dir`` — see :ref:`targets-out-dir` for why not beside
the index. The snippet is meant to be ``include``\ d inside a ``server`` block; it sets
``root`` to the resolved absolute path of ``out_dir``, turns ``autoindex`` off, and adds
three settings the index actually depends on:

``absolute_redirect off``
   nginx's default directory redirect is absolute and bakes in the ``listen`` port of the
   server block that issued it. Behind a TLS-terminating proxy, or on a non-standard internal
   port, that address is unreachable from outside. A relative ``Location`` lets the client
   keep resolving against the port it connected on.

``default_type application/octet-stream``
   ``.metadata`` has no ``mime.types`` entry, so nginx would serve it as ``text/plain``.
   Setting the fallback fixes that without a ``types { }`` block, which in this context would
   *replace* the inherited map and break every ``.html`` and ``.json``.

``try_files $uri $uri/ =404``
   ``$uri/`` rather than a literal ``index.html`` lets a directory request reach the index
   module, which redirects a bare ``/simple`` to ``/simple/`` before serving it — and that
   redirect is what makes the relative hrefs in the generated pages resolve.

The snippet stops there. It sets **no** caching directives — no ``expires``, no
``Cache-Control`` — and does not configure ``Accept``-header content negotiation for
:pep:`691`. Both are worth having and both are yours to add, in the ``server`` block that
``include``\ s this file: :ref:`howto-json-api` has the negotiation ``map`` and locations, and
:ref:`tutorial-nginx` builds the server block they go in.

Under ``assets: redirect``
~~~~~~~~~~~~~~~~~~~~~~~~~~

Everything above still applies — the site is still served from ``root`` — and three things are
added: the ``/_assets/`` gate, the allow-list, and the ``/files/`` gate for local
:ref:`config-files` — plus one more gate for each directory of packages indexed
:ref:`in place <config-files-in-place>`. The redirector is stock
nginx: ``map``, ``auth_basic``, ``try_files`` and
``proxy_pass`` are all compiled in by default, so there is no njs, no ``auth_request``, and no
module to install.

``<target-out>/ghr-pypi.conf``
   Gains ``location ^~ /_assets/``, which authenticates with ``auth_basic``, serves anything
   that exists on disk, and hands everything else to a named location that adds the
   operator's token and proxies to GitHub's asset API. GitHub's 302 to a signed URL is
   returned to the client rather than followed, so no package bytes pass through the server.

   Every ``assets: redirect`` build, whether or not it indexed local :ref:`config-files`, also
   gains ``location ^~ /files/``, behind the same ``auth_basic`` realm and the same
   ``auth_basic_user_file`` as ``/_assets/``, answering ``try_files $uri =404``. Local files
   are copied into the site rather than redirected, so the ``/_assets/`` gate never sees
   them, and the output directory is never pruned, so files left there by an earlier build
   must stay private too; without this block a private package would be the one thing on the
   server anyone could fetch. The block is written **only** under ``assets: redirect`` — under
   ``assets: link`` and ``mirror`` the snippet has no ``auth_basic`` at all, so ``/files/`` is
   as public as the ``server`` block it is included in makes it, local files and mirrored
   ones alike.

   A build from ``files`` alone needs no GitHub token, but the snippet is the same one: it
   still carries the ``/_assets/`` location and its ``include`` of
   ``/etc/nginx/ghr-pypi-token.conf``, and nginx refuses to start when that file is missing.
   Local files never use the token, so for such an index the file only has to exist — an
   empty one is enough. ``ghr-pypi-assets.conf`` is still written, with an empty map, and
   still has to be included at ``http`` level.

   After the ``/files/`` block comes one ``location ^~ /<directory>/`` block for each
   directory in ``site.in_place_directories`` — every directory the configuration lists
   packages in :ref:`in place <config-files-in-place>` — with the same
   ``auth_basic`` realm, the same ``auth_basic_user_file`` and ``try_files $uri =404``. The
   directories are sorted, and a nested pair — ``wheels`` and ``wheels/old`` — gets a block
   each; nginx routes to the longest matching prefix. A directory is gated whether or not
   any of its packages reached the index: one that is excluded, loses a duplicate filename
   or is skipped for its name is still a file under ``root``. Four things about these
   blocks differ from ``/files/``, and each is a limit on what they promise:

   * **They follow the configuration.** ``/files/`` is gated in every redirect build; an
     in-place directory is gated only while an ``in_place`` entry lists a package in it.
     Drop the entry from ``files`` and the next snippet has no block for the directory,
     while the packages are still under ``root``. The generated comment says so in the
     block itself. Remove the files, or keep a gate of your own.
   * **They gate the whole tree.** The prefix covers everything in the directory and
     everything beneath it, packages or not.
   * **They gate the real directory only.** A symlink elsewhere in the served tree that
     points into an in-place directory — ``site/alias -> real`` — is a second URL for the
     same packages, ``/alias/...``, and no block covers it. The build gates the directory
     the files resolve to and does not look for links to it.
   * **Not every directory name is accepted.** A location prefix is unquoted nginx syntax —
     a space ends it, and a ``;``, a brace or a newline starts a directive of someone else's
     choosing — so a directory whose site-relative path is not made entirely of letters,
     digits, ``.``, ``_``, ``-`` and ``/`` is refused rather than escaped. The command line
     does that before the build starts, for every target, with ``error: in-place directory
     '...' cannot be password-protected under 'assets: redirect'; use only letters, digits,
     '.', '_' and '-' in its path`` — see :ref:`cli`. The target checks again for itself,
     for a caller that is not the command line: ``emit`` raises ``RedirectError`` before
     writing either file for such a name, or for one with a ``..`` component.

   Under ``assets: link`` and ``mirror`` an in-place directory changes nothing in the
   snippet: there is no block for it and no restriction on its name, and it is as public as
   the rest of ``root``. ``default_type`` already types its ``.metadata`` sidecars.

   The snippet ends with a note that every prefix gate matches the normalized URI and so
   relies on nginx's default ``merge_slashes on``: turned off, ``//files/...`` skips them.
   The same note says the index pages are not behind ``auth_basic``, only the packages under
   ``/_assets/`` and ``/files/`` — and each in-place directory, when there are any — and
   offers a stanza that gates ``/simple/`` too.

``<target-out>/ghr-pypi-assets.conf``
   The allow-list, as a generated ``map`` from published ``_assets/`` URI to GitHub asset API
   path. **Regenerated on every build, and nginx must be reloaded to see it** —
   ``nginx -s reload``. The map is compiled at configuration load, so a running server keeps
   serving the previous one. This is where the two redirectors differ: Cloudflare picks a new
   release up when the site is redeployed, whereas here the index page lists a package whose
   downloads 404 until the reload. Local files never appear in the map: they are real files
   under ``/files/``, served as soon as the site is copied over, with no reload.

There are two files because ``map`` is valid only in ``http`` context and the rest of the
snippet is ``server`` context — one file cannot be ``include``\ d at both. So
``ghr-pypi-assets.conf`` goes inside ``http { }`` and ``ghr-pypi.conf`` inside the
``server { }`` beneath it. Both are operator artifacts in ``target_dir``; neither may be
published (see :ref:`targets-out-dir`).

Three properties of the generated output are worth stating outright, because each is a
deliberate constraint on what this target will write:

**Neither file contains a credential.** The GitHub token and the Basic auth passwords are
reached by ``include`` and ``auth_basic_user_file``, naming two paths the build does *not*
write. Cloudflare's token is a Pages secret bound by the operator; nginx has no such vault, and
this output lands in a build directory and plausibly a git repository — so a build tool that
put a token in its own output would put it wherever that output goes.

**The** ``auth_basic`` **realm is a fixed literal**, not :ref:`config-title`. The realm is a
quoted nginx string, and interpolating user configuration into one is a config injection.

**The map is what keeps the location from being an open proxy.** A request for a URI it does
not list is a 404. Without it, anyone past ``auth_basic`` could aim the token at any asset it
can read — including repositories this index never listed, since a token's reach is wider than
a build's.

The ``^~`` is load-bearing and is not decoration. A plain prefix location loses to *any*
matching regex location in the same ``server`` block, so one ordinary operator rule —
``location ~ \.whl$ { }`` to add cache headers is the usual shape — would take every asset
request into a block with no ``auth_basic`` in it and serve private files unauthenticated.
``^~`` tells nginx to stop considering regex locations once this prefix is the longest match.
``tests/test_nginx_live.py`` puts exactly that hostile neighbour in the ``server`` block of
every test it runs.

The emitted files carry their own setup instructions as comments — the two paths to create,
the ``htpasswd`` invocation and its bcrypt caveat, which ``resolver`` to use, and where the CA
bundle lives on distributions other than Debian. They are the ``SETUP.md`` of this target, and
they are regenerated with the config, so read them there. :ref:`howto-private-without-mirroring`
covers the deployment and the failure modes.

.. _targets-entry-point:

Registering a target
====================

Targets are discovered through the ``ghr_pypi.targets`` entry point group. The entry point's
name is the name used in ``target:`` and ``--target``; its value must be **a callable that
returns a** :class:`~ghr_pypi.targets.Target` — a class is the usual choice, since calling it
constructs an instance:

.. code-block:: toml

   [project.entry-points."ghr_pypi.targets"]
   fastly = "your_package.targets:FastlyTarget"

Discovery happens on every ``index`` run, over every installed distribution. Two rules keep
that from being a hazard:

* **A built-in wins a name collision.** A plugin registering ``nginx`` is ignored with a
  warning on stderr naming both the entry point and its value. An installed dependency must
  never silently change what a build emits.
* **A plugin that raises while loading is skipped, not propagated.** A stale entry point, a
  value that is not importable, a value that is not callable — each produces the same warning
  and the build continues. An unreferenced plugin, possibly installed transitively, must not
  be able to fail a build that only ever asked for a built-in target.

Both warnings name the entry point *and* its value, because a transitively installed plugin
is otherwise very hard to trace back to the distribution that brought it in.

.. code-block:: text

   warning: ignoring plugin target 'nginx' from your_pkg:NginxTarget: that name is built in

For a worked example, see :ref:`howto-write-a-target`.

.. _targets-hazards:

Two hazards worth knowing
=========================

``emit`` must return a materialized sequence
--------------------------------------------

The return type is :class:`~collections.abc.Sequence`, deliberately not
:class:`~collections.abc.Iterable`. Every write must have happened by the time ``emit``
returns.

A generator that yielded each path as it wrote it would satisfy ``Iterable`` but not
``Sequence``, and a type checker run over the plugin rejects it — which is where the mistake
should be caught, because a generator moves the moment a write can fail out of the target and
into whoever consumes the result.

``ghr-pypi``'s own command line is defensive about it regardless. It materializes whatever a
target returns *inside* the error handling around the ``emit`` call, so a generator that
slipped past type checking still fails cleanly as
``error: <target> target failed: <reason>``, exit 1, with no traceback and no success line.
It also rejects a return value that is not a sequence at all — ``None``, the shape you get by
forgetting the ``return`` — with
``error: <target> target returned <type>, expected a sequence of paths``.

Both of those are this caller being careful, not a guarantee of the protocol. Another consumer
of a target need not be, which is why the contract is a materialized sequence rather than
"whatever the CLI happens to survive". Write your paths to a list and return it.

``isinstance`` against the protocol proves almost nothing
---------------------------------------------------------

:class:`~ghr_pypi.targets.Target` is ``@runtime_checkable``, which makes
``isinstance(obj, Target)`` legal. It is also nearly meaningless: a runtime-checkable protocol
checks that the named attributes **exist**, not their signatures and not their return types.
An object whose ``emit`` takes no arguments, or returns ``None``, passes.

Treat a passing ``isinstance`` as "has the right attribute names" and nothing more.

Reaching for a type checker is not enough on its own either. Nothing structurally ties a
plugin to ``Target``: a class is only checked against a protocol where it is *assigned* to
one, and a plugin is normally only ever named in an entry point, which no checker reads. A
class with ``def emit(self) -> None`` — wrong parameters and wrong return — passes
``isinstance`` **and** passes both mypy and pyright.

What closes the gap is one explicit conformance assertion, next to the class:

.. code-block:: python

   _check: Target = YourTarget()   # type-checked conformance; isinstance cannot do this

That assignment is the point where the checker compares your class against the protocol. With
it, both mypy and pyright reject the shape above and name the mismatch. mypy puts it this way:

.. code-block:: text

   Expected:
       def emit(self, site: SiteContext) -> Sequence[Path]
   Got:
       def emit(self) -> None

pyright reports the same incompatibility in its own wording. Without the assertion, neither
has anything to compare and both report success.

See also
========

* :ref:`config-target` — the configuration key, and why the name is not validated there.
* :ref:`config-assets` — the other axis: where the index's links point.
* :ref:`cli` — ``--target``, ``--target-out``, and every target-related exit-1 message.
* :ref:`howto-write-a-target` — a target written, registered and run end to end.
* :ref:`howto-private-without-mirroring` — both redirectors, deployed.
