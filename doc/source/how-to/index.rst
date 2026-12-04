.. include:: ../refs.rst

.. _how-to:

=============
How-To Guides
=============

Answers to the questions that come up once the index is running: how to serve a private
repository — by mirroring it, or without mirroring at all — how to aggregate several
repositories, how to index an entire organization, how to index a directory of files,
how to rebuild when another
repository releases, how to
make rebuilds fast, how to pull a bad release, why a build failed, how to write a deployment
target for a host that has none. Each guide states the
problem as a question, answers it, and shows the commands or configuration that get you
there — they assume you already know what the
tool does. If you do not, start with the :ref:`tutorials <tutorials>`; for the exhaustive list
of options, see the :ref:`reference <reference>`.

.. toctree::
   :maxdepth: 1
   :caption: Contents:

   private-repository
   private-packages-without-mirroring
   aggregate-repositories
   index-an-organization
   index-a-directory
   customize-pages
   rebuild-on-release
   fast-rebuilds
   publish-metadata
   json-api
   avoid-pypi
   yank-a-release
   deleted-releases
   build-failed
   other-hosts
   write-a-target
