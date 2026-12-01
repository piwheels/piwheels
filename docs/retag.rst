=========
piw-retag
=========

The piw-retag script finds wheels that pip would ignore or misread because of
their filename tags, and fixes them. pip silently skips a file listed in a
package's index if its filename is malformed, if its package tag doesn't match
the package, or if its ABI or platform tag isn't one the installing system
accepts. Such files appear to be available on the project page, but pip never
uses them.

A wheel whose version tag doesn't match the version it was built for isn't
skipped; pip treats it as a release of the version in its filename. This
usually happens with packages that stamp their version at build time (for
example ``citellus-0.1.9.0.20190716004215-py3-none-any.whl``, built for
version ``0.1.9.354070803.20180315221307``). The project page lists the file
under the wrong version, and because the version in the filename is often
higher than any real release, pip may install it in preference to the latest
release.

:program:`piw-slave` checks every wheel it builds for these problems (see
:ref:`slave-wheel-validation`); this script is for wheels built before those
checks existed.

Two kinds of problem are handled:

* **Retaggable** wheels have a manylinux armv7l platform tag (for example
  ``manylinux_2_36_armv7l``). Some build backends, notably poetry-core with a
  build script, tag wheels with the most specific tag the build machine
  supports without running auditwheel. These wheels are copied, retagged as
  ``linux_armv7l`` (which also rewrites the ``Tag:`` lines in their
  :file:`WHEEL` file and its entry in :file:`RECORD`), and imported as a new
  build of the same version. The master generates their ``linux_armv6l``
  equivalents as usual. The original files are then marked deleted.

* **Invalid** wheels have a malformed python or ABI tag (for example
  ``pgawedge-0.0.7-py35, py36-none-any.whl``), an ABI tag other than
  ``none``, ``abi3`` or a CPython ABI (for example
  ``reliq-0.0.43-py3-py3-manylinux2014_armv7l.whl``, which isn't retagged
  because its ABI tag ``py3`` would still be wrong), a package or version tag that
  doesn't match their build (for example ``opengles-0.0.1-py3-none-any.whl``
  built for ``opengl``), or a platform tag that pip on a Raspberry Pi won't
  accept (for example ``manylinux2014_x86_64``, ``win_amd64`` or
  ``linux_arm``). These are marked deleted.

With neither :option:`--retag` nor :option:`--remove-invalid`, the script only
reports what it would do: one tab-separated line per file (action, package,
version, filename, reason) on stdout, followed by a summary.

The script never removes files from disk. Marking a file deleted removes it
from its package's pages; run :program:`piw-audit-packages` with
``--delete-extras`` (and ``--archive-dir`` if appropriate) afterwards to
remove the files themselves.

Synopsis
========

.. code-block:: text

    piw-retag [-h] [--version] [-c FILE] [-q] [-v] [-l FILE] [--retag]
              [--remove-invalid] [-p PACKAGE] [-n N] [-y] [-d DSN]
              [-o PATH] [--archive-dir PATH] [--import-queue ADDR]

Description
===========

.. program:: piw-retag

.. option:: -h, --help

    Show this help message and exit

.. option:: --version

    Show program's version number and exit

.. option:: -c FILE, --configuration FILE

    Specify a configuration file to load

.. option:: -q, --quiet

    Produce less console output

.. option:: -v, --verbose

    Produce more console output

.. option:: -l FILE, --log-file FILE

    Log messages to the specified file

.. option:: --retag

    Retag manylinux armv7l wheels as linux_armv7l and re-import them, marking
    the originals deleted

.. option:: --remove-invalid

    Mark wheels that can't be retagged deleted

.. option:: -p PACKAGE, --package PACKAGE

    Only consider files belonging to the specified package

.. option:: -n N, --limit N

    Process at most N builds (for :option:`--retag`) or files (for
    :option:`--remove-invalid`)

.. option:: -y, --yes

    Run non-interactively; never prompt during operation

.. option:: -d DSN, --dsn DSN

    The database to connect to (default: postgres:///piwheels)

.. option:: -o PATH, --output-path PATH

    The path under which the website was written (default: /var/www)

.. option:: --archive-dir PATH

    The archive server's mount point (the directory containing its "simple"
    directory). If omitted, archived files are skipped when retagging

.. option:: --import-queue ADDR

    The address of the queue used by piw-retag (default:
    ipc:///tmp/piw-import); this should always be an ipc address

Usage
=====

This script must be run on the same node as :program:`piw-master`, while it
is running. Start by reviewing what would change::

    $ piw-retag > retag.tsv

Then try a single package, check its project page, and confirm pip installs
the retagged wheels::

    $ piw-retag --retag --package dbus-fast

Then process the rest, perhaps in batches::

    $ piw-retag --retag --limit 500 --yes
    $ piw-retag --remove-invalid --yes
    $ piw-audit-packages --delete-extras

Each retagged build is recorded as a new build of its version, with build
output listing the original and new filenames.

If a live file already has the retagged name, the original is a duplicate and
is marked deleted (with a warning) instead. This happens with abi3 wheels,
which have the same filename whichever Python version they were built for: two
build slaves with different glibc versions may have tagged the same wheel
differently (for example ``manylinux2014_armv7l`` and
``manylinux_2_24_armv7l``), or another build may have produced a correctly
tagged copy.

Retagging a file is skipped (with a warning) if its file can't be found, if it
can't be read, or if the retagged name belongs to a file that has been marked
deleted (which suggests that version was removed on purpose).
