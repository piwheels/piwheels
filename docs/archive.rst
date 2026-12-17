==========================
Archiving and piw-archive
==========================

piwheels moves wheel files whose builds see little download traffic off the
master onto a separate archive server, to keep the master's disk usage down,
and moves them back if they become popular again. This is done automatically
by the master, with :program:`piw-archive` available as a manual override
for one-off moves.

Automatic archiving
====================

The :program:`piw-master` service runs an internal task, ``TheArchivist``,
which periodically:

#. Queries the database for files whose builds received few downloads in the
   last month, and moves them from the master to the archive server. Builds
   less than a month old are left alone, as they haven't had a month to
   gather downloads.
#. Queries the database for archived files whose builds have become popular
   again, and moves them back to the master.
#. For each affected package, updates the database's record of the new
   file location(s) and rewrites that package's index and project pages,
   waiting until they've been written. These rewrites aren't queued behind
   other page rewrites (such as a rebuild of every project page), so they
   happen straight away.
#. Deletes the source-side copy of each file once it's confirmed to have
   been copied and the database and index have been updated, so the index
   never links to a file that's been removed.

This task is only enabled when :option:`piw-master --archive-dir` is given
(pointing at the archive's web root on the archive server's mount). Its
behaviour can be tuned
with :option:`piw-master --archive-threshold`,
:option:`piw-master --unarchive-threshold`, and
:option:`piw-master --archive-interval`; see :doc:`master` for details.

Mounting the archive
--------------------

The master reaches the archive server over `sshfs`_, mounted by a
:manpage:`systemd(1)` service rather than :file:`/etc/fstab`. This means
systemd restarts the mount if sshfs dies, and clears a stale mount before
remounting. First, as the piwheels user on the master, set up key-based SSH
access to the archive server, with a ``piwheelsarchive`` entry in
:file:`~/.ssh/config`:

.. code-block:: text
    :caption: ~piwheels/.ssh/config

    Host piwheelsarchive
        HostName archive1.piwheels.org
        User piwheels
        IdentityFile ~/.ssh/id_rsa

The key must not need a passphrase, since the service can't prompt for one.
Connect once by hand so that the archive's host key is recorded:

.. code-block:: console

    # apt install sshfs
    # su - piwheels
    $ ssh-copy-id piwheelsarchive
    $ ssh piwheelsarchive true
    $ mkdir ~/archive

Then install the service, setting ``ARCHIVE_REMOTE`` and ``ARCHIVE_MOUNT``
to suit. The archive's web root (the ``www`` directory containing
``simple``) sits within the mount, so with the default ``ARCHIVE_MOUNT``
pass :file:`/home/piwheels/archive/www` to
:option:`piw-master --archive-dir`:

.. literalinclude:: ../piwheels-archive-mount.service
    :language: ini
    :caption: /etc/systemd/system/piwheels-archive-mount.service

.. code-block:: console

    # systemctl daemon-reload
    # systemctl enable --now piwheels-archive-mount.service

:file:`piwheels-master.service` is ordered after this service and *wants*
it, but doesn't *require* it. If the archive is unavailable, the master
keeps running and building, and ``TheArchivist`` skips its runs until the
mount is back (see below).

.. _sshfs: https://github.com/libfuse/sshfs

Safeguards
----------

* Nothing is moved unless :option:`piw-master --archive-dir` exists on a
  different file-system to the master's output path. If the archive server's
  file-system isn't mounted, the "archive" would just be a directory on the
  master's own disk. (It's normally a directory *within* the mount, so a
  plain mount point check isn't enough.)
* Archiving stops when the archive server has less than
  :option:`piw-master --archive-min-free` GB free, and unarchiving stops when
  the master has less than :option:`piw-master --unarchive-min-free` GB free.
  Free space is re-checked before each package.
* The first run happens :option:`piw-master --archive-delay` hours after the
  master starts (by default one :option:`piw-master --archive-interval`)
  rather than immediately, so a restart doesn't add the expensive candidate
  queries to the database's start-up load. Alternatively,
  :option:`piw-master --archive-at` runs it at a fixed time each day (UTC),
  so it can be kept clear of other heavy database jobs such as a nightly
  backup. The candidate queries are cancelled if they exceed
  :option:`piw-master --archive-timeout` minutes.
* A database error abandons the current run without stopping the master;
  the next run reconnects.
* Files are copied under a temporary name and renamed into place, so a
  duplicate left at the destination by an earlier run is replaced, and is
  never removed if the copy fails.
* If a copy fails, any temporary copy is removed and any files already
  copied for that package are recorded as moved. The rest of that package is
  skipped until the next run, and the pass carries on with the next package.
  If the destination ran out of space or the archive is no longer mounted,
  the rest of the pass is abandoned instead.

.. _archive-delete:

Deleting archived files
-----------------------

When :option:`piw-master --archive-dir` is configured, deleting a package or
version deletes its files (and their ``.metadata`` files) from the archive as
well as the master. This covers :program:`piw-remove` (including
:option:`piw-remove --builds`) and deletions from PyPI. Both locations are checked, which also clears up any duplicate
copies left by an interrupted archive run, and an emptied package directory
is removed from the archive.

If the archive isn't mounted at the time, the master deletes the files it
holds and logs an error listing the files that may be left on the archive.
Delete those by hand once the archive is back (the database no longer refers
to them, so :program:`piw-audit-packages` won't find them if the whole
package was deleted).

.. _low-disk:

Low disk space on the master
----------------------------

When the master's output path has :option:`piw-master --low-disk` GB free or
less, the master enters "low disk" mode. Only the work that adds files stops:
the build slaves are put to sleep, ``TheArchitect`` stops queuing builds, and
:program:`piw-import` is refused. Everything else keeps running, including
``TheArchivist``, download logging, and index page rebuilds (which archiving
depends on, so index pages don't link to files that have moved). The master
leaves low disk mode by itself once free space recovers to
:option:`piw-master --low-disk-resume` GB.

This is separate from putting the master to sleep from :program:`piw-monitor`,
which still pauses everything. Recovering disk space never wakes a master the
operator has put to sleep, and waking it while disk space is still low leaves
the builds paused.

.. _archive-audit-runbook:

Manual audit and symlink repair
================================

The automatic task only copies files, updates the database, and rebuilds
indexes; it deliberately does **not** audit the resulting directories or
repair symlinks, since these are filesystem consistency checks best run
without a build in progress for the package concerned. Run these manually
from time to time (e.g. after a large batch of archiving, or if
:program:`piw-audit-packages` or the website reports missing files):

.. code-block:: console

    $ piw-audit-packages <package> --delete-extras --ensure-project-symlinks \
        --archive-dir /path/to/archive/www

See :program:`piw-audit-packages` for the full set of options.

If a package's simple index links to files that are missing, the audit
reports them but won't delete that package's extraneous files, since they
may be the only copies of the files the index should link to. The database
decides how to fix each one:

* If the database puts the file somewhere other than the index does, the
  index is out of date (e.g. it wasn't rewritten after the file moved to or
  from the archive). Add ``--rewrite-pages`` (with the master running) to
  have the master rewrite the pages of such packages, and of any whose
  simple index, project page, or project JSON is missing.

* If the database agrees with the index, the file is in the wrong place.
  Add ``--copy-missing`` to copy it from the other side (the master or the
  archive) if it's there. The other side's copy is then extraneous, and is
  removed by ``--delete-extras``.

Run the audit again afterwards to check the result.

armv6l wheels are relative symlinks to their armv7l counterpart (see
:func:`~piwheels.states.BuildState.create_armv6_symlink`). Moving the
armv7l file to or from the archive without its armv6l symlink (or vice
versa) leaves a dangling symlink on whichever side no longer has both. To
find and repair these after an archiving run, from the directory containing
the list of moved ``package/filename`` entries:

.. code-block:: console

    $ BASE=/path/to/simple  # master or archive "simple" directory, as appropriate
    $ while read -r f; do
    >     path="$BASE/$f"
    >     [ -L "$path" ] && ! [ -e "$path" ] && echo "$f"
    > done < files.txt > broken.txt
    $ grep armv6l broken.txt | sed 's/armv6l/armv7l/g' > armv7.txt
    $ while read -r f; do
    >     armv7="$BASE/$f"
    >     armv6="${armv7/armv7l/armv6l}"
    >     [ -e "$armv7" ] && [ ! -e "$armv6" ] && [ ! -L "$armv6" ] && \
    >         ln -s "$(basename "$armv7")" "$armv6"
    > done < armv7.txt

piw-archive
===========

The :program:`piw-archive` script is used to manually move files from the
master to the archive or vice-versa. Unlike the automatic task, it only
copies files; it does not update the database or rebuild indexes, so it
should be followed by a manual database update and, if needed, the audit
steps above. This script must be run on the same node as the
:doc:`piw-master <master>` service.

Synopsis
--------

.. code-block:: text

    piw-archive [-h] [--version] [-o PATH] --archive-dir PATH [--unarchive]
                [--min-free GB] files_file

Description
-----------

.. program:: piw-archive

.. option:: files_file

    The text file containing the list of wheels to archive, one
    ``package/filename`` per line

.. option:: -h, --help

    Show this help message and exit

.. option:: --version

    Show program's version number and exit

.. option:: -o PATH, --output-path PATH

    The path under which the website is stored

.. option:: --archive-dir PATH

    The archive's web root (the directory containing its ``simple``
    directory) on the archive server's mount (required)

.. option:: --unarchive

    Move files from the archive back to the master, instead of from the
    master to the archive

.. option:: --min-free GB

    Stop before copying any file that would leave the destination (the
    archive server, or the master with :option:`--unarchive`) with less than
    this much free space. Defaults to ``50`` when archiving and ``20`` when
    unarchiving, the same as :option:`piw-master --archive-min-free` and
    :option:`piw-master --unarchive-min-free`

The script refuses to run if :option:`--archive-dir` is missing or on the
same file-system as :option:`--output-path`, i.e. if the archive isn't
mounted.
If it stops early (for lack of space, or because a copy failed), it exits
with an error saying how many files weren't copied. Files listed before that
point have been copied; any partial copy is removed.
