.. include:: ../refs.rst

.. _howto-index-a-directory:

====================================
How do I index a directory of files?
====================================

List it under :ref:`config-files`. Nothing has to be attached to a GitHub release, and a build
from files alone needs no token and makes no network request:

.. code-block:: yaml

   # index.yml
   files:
     - ./dist

.. code-block:: sh

   ghr-pypi index --config index.yml --out site

Every wheel and sdist directly inside ``dist/`` is copied to ``site/files/<project>/`` and
indexed with a sha256 and, for wheels, :pep:`658` metadata. Paths are relative to
``index.yml``, not to the working directory. There is no command line equivalent: local files
need the config file.

Picking files more precisely
============================

An entry may be a single file, or a glob — ``**`` reaches into subdirectories, which a plain
directory entry does not:

.. code-block:: yaml

   files:
     - ./vendor/foo-1.0-py3-none-any.whl
     - wheelhouse/**/*.whl

Hidden files — names starting with ``.`` — are never picked up by a directory entry or by a
wildcard. A file whose name holds anything but letters, digits, ``.``, ``_``, ``+`` and
``-``, or has no project name before the version, is skipped with a warning. Every entry has
to produce at least one package, so a typo fails the build instead of quietly indexing
nothing; :ref:`the validation errors <config-errors>` list each message.

Combining with releases
=======================

``files`` and ``repositories`` can be used together. When both supply the same filename, the
key written **first** in the file wins:

.. code-block:: yaml

   files: [./dist]        # first: a local build overrides the released file
   repositories:
     - yourorg/lib-one

The copy that lost is named in a ``warning: duplicate asset ... ignored (...)`` line. Because
this depends on key order, re-check that warning after any tool reformats the file.

Once ``repositories`` is present the build reads GitHub again, so it needs a token as usual.

Keeping the output directory between builds
===========================================

A copy already in ``site/files/`` with the right hash is reused, so a kept output directory
makes rebuilds cheap. Nothing is ever pruned from it, though: a file you delete from ``dist/``
stays in ``site/files/``, unlinked. And under ``assets: mirror`` a leftover local copy can be
taken for the release asset of the same filename when that asset has no API digest. Build
into a clean directory whenever you remove a ``files`` entry or swap the order of the two
keys — :ref:`config-files` has the details.

A glob that reaches into the output directory — ``**/*.whl`` beside ``site/`` — would pick
those kept copies up as if they were sources. The build leaves them out and says so::

   warning: ignoring 2 file(s) under the output directory site; they are copies written by an earlier build

Packages the same glob finds elsewhere inside the output directory are left out too, with a
line of their own that says what to do if they are there on purpose —
`Serving files where they already are`_::

   warning: ignoring 2 file(s) under the output directory site; to index files where they sit, list them with 'in_place: true'

A copy with *different* content under the same filename is replaced, with a warning::

   warning: files/demo-lib/demo_lib-1.0-py3-none-any.whl replaced with different content; caches holding the old file will fail hash verification — bump the version instead of rebuilding it

The ``cloudflare`` target and its Worker serve copied local files with a long-lived
``immutable`` cache policy, so a package rebuilt under the same filename fails hash
verification for anyone holding the old bytes. Bump the version instead.

.. _howto-index-in-place:

Serving files where they already are
====================================

If the packages already live inside the directory your web server serves, copying them to
``site/files/`` only duplicates them. Write the entry as a mapping and mark it ``in_place``:

.. code-block:: yaml

   # index.yml
   files:
     - path: ./site/wheels
       in_place: true

.. code-block:: sh

   ghr-pypi index --config index.yml --out site

Every wheel and sdist directly inside ``site/wheels/`` is indexed and linked where it is —
``simple/<project>/`` links to ``../../wheels/<filename>`` — and nothing is copied; this
build never creates ``site/files/``. ``path`` takes everything a plain entry does (a file, a
glob), and is still relative to ``index.yml``, not to ``--out``, so it names the output
directory itself. The two kinds of entry can be mixed in one list, and a plain glob or
directory that happens to reach an in-place file too changes nothing — the file is served in
place:

.. code-block:: yaml

   files:
     - "**/*.whl"             # everything beside index.yml, copied ...
     - path: ./site/wheels    # ... except these, which stay where they are
       in_place: true

The packages have to be somewhere the site can serve them without colliding with what the
build writes: inside ``--out``, in a subdirectory of it rather than at its root, and not
under ``simple/``, ``files/`` or ``_assets/`` (in any letter case). Anything else stops the
build before it reads a release or writes a file::

   error: in-place file /work/elsewhere/demo_lib-1.0-py3-none-any.whl is not inside the output directory site

Spell the path as it is on disk, too. A filesystem that ignores case will find
``site/Wheels`` when the directory is ``wheels``, but the link built from it would 404 on a
host that does not, so the build refuses the mismatch and shows the stored spelling::

   error: in-place file /work/site/Wheels/demo_lib-1.0-py3-none-any.whl does not match the case of the path on disk (/work/site/wheels/demo_lib-1.0-py3-none-any.whl)

One thing *is* written into your directory: with :ref:`config-metadata` on, which is the
default, each wheel gets a ``<wheel>.metadata`` sidecar beside it, so the build needs write
access there. A sidecar that is already correct is left untouched; one that is there with
different content is replaced, and the build says so::

   warning: wheels/demo_lib-1.0-py3-none-any.whl.metadata replaced: it did not match the wheel's metadata

**Choose it** when the output directory is the long-lived, served tree and the packages are
large or many — a wheelhouse you maintain on the server, say — so that a second copy costs
real disk and real build time. **Keep copying** when the packages come from somewhere
transient or outside the site (a ``dist/`` a workflow just built), when the output directory
is rebuilt from scratch, or when anything else may rewrite the files:

* **A file changed in place after a build leaves the index advertising a stale hash until
  the next build**, and every install of that file fails hash verification in the meantime.
  A copied file is a snapshot, verified against the hash the index publishes; an in-place
  file cannot be. Rebuild whenever the directory changes, and publish a new version rather
  than new bytes under an old filename.
* In-place files get no long-lived ``immutable`` cache policy from the ``cloudflare`` target,
  for the same reason: nothing guarantees they stay the same.
* A plain entry that points into ``--out`` is *not* treated as in place. Its files are
  dropped with an ``ignoring N file(s) under the output directory`` warning that ends
  ``to index files where they sit, list them with 'in_place: true'``. The mapping form is
  the only way to index packages that live there.

:ref:`config-files-in-place` has every rule.

In a private index
==================

Local files are served from the site itself, so they are exactly as private as the host makes
``/files/`` — or, for files served in place, their own directories. With ``assets: redirect``
the ``cloudflare`` and ``nginx`` targets put them
behind the same credentials as the release assets; under ``link`` and ``mirror`` neither
target protects them. Under ``auth: github`` there is no per-repository check for a local
file: anyone who passes the :ref:`gate repository <config-gate-repository>` can download it.

Under ``assets: redirect`` the name of an in-place directory is restricted, whichever target
serves it: letters, digits, ``.``, ``_`` and ``-``, with ``/`` between components. Its path
is written into the host's configuration to gate it, so anything else — a space, for
instance — is refused rather than escaped, before the build fetches or writes anything::

   error: in-place directory 'my wheels' cannot be password-protected under 'assets: redirect'; use only letters, digits, '.', '_' and '-' in its path

For files served in place, the ``cloudflare`` Worker needs nothing more — it authenticates
every request. The ``nginx`` snippet gates each in-place directory with a ``location`` block
of its own, and that protection has edges a copied file's does not:

* **It follows the configuration, not the index.** Every directory an ``in_place`` entry
  lists a package from is gated, including one whose packages were all left out of the
  index — excluded, or beaten to a filename by another source — because they are still
  files in the served tree. But remove the entry from ``files`` and the next generated
  ``ghr-pypi.conf`` has no block for that directory, while the packages are still there,
  and now nothing protects them. Remove the files when you remove the entry, or keep a
  ``location`` of your own for the directory.
* **It covers the whole directory tree**, not only the packages: everything in the
  directory and beneath it goes behind the password. Give private packages a directory of
  their own.
* **It covers that path only.** A symlink elsewhere in the served tree that points into an
  in-place directory — ``site/alias -> wheels`` — is a second URL for the same packages,
  and it is not gated: the build gates the real directory and knows nothing of the link.
  Do not keep such links in a private site.

The *build* needs no token when it has only files, but what the two targets generate under
``assets: redirect`` still expects one, because it is the same whether or not there are
release assets to redirect:

* The ``nginx`` snippet ``include``\ s ``/etc/nginx/ghr-pypi-token.conf``, and nginx will not
  start without that file. Nothing reads the token for a local file, so an empty file there
  is enough.
* The ``cloudflare`` target's ``SETUP.md`` lists ``GHR_PYPI_TOKEN`` as required under
  ``auth: basic``. The Worker reads it only when it forwards an ``/_assets/`` download to
  GitHub, which never happens for a local file; the other two secrets are checked on every
  request.

:ref:`targets` describes both.
