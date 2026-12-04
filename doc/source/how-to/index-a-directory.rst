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

A copy with *different* content under the same filename is replaced, with a warning::

   warning: files/demo-lib/demo_lib-1.0-py3-none-any.whl replaced with different content; caches holding the old file will fail hash verification — bump the version instead of rebuilding it

The ``cloudflare`` target and its Worker serve local files with a long-lived ``immutable``
cache policy, so a package rebuilt under the same filename fails hash verification for anyone
holding the old bytes. Bump the version instead.

In a private index
==================

Local files are served from the site itself, so they are exactly as private as the host makes
``/files/``. With ``assets: redirect`` the ``cloudflare`` and ``nginx`` targets put them
behind the same credentials as the release assets; under ``link`` and ``mirror`` neither
target protects them. Under ``auth: github`` there is no per-repository check for a local
file: anyone who passes the :ref:`gate repository <config-gate-repository>` can download it.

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
