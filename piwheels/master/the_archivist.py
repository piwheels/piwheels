# The piwheels project
#   Copyright (c) 2017 Ben Nuttall <https://github.com/bennuttall>
#   Copyright (c) 2017 Dave Jones <dave@waveform.org.uk>
#
# Redistribution and use in source and binary forms, with or without
# modification, are permitted provided that the following conditions are met:
#
#     * Redistributions of source code must retain the above copyright
#       notice, this list of conditions and the following disclaimer.
#     * Redistributions in binary form must reproduce the above copyright
#       notice, this list of conditions and the following disclaimer in the
#       documentation and/or other materials provided with the distribution.
#     * Neither the name of the copyright holder nor the
#       names of its contributors may be used to endorse or promote products
#       derived from this software without specific prior written permission.
#
# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
# AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
# IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE
# ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE
# LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR
# CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF
# SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS
# INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
# CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE)
# ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
# POSSIBILITY OF SUCH DAMAGE.

"""
Defines the :class:`TheArchivist` task; see class for more details.

.. autoclass:: TheArchivist
    :members:
"""

import errno
from datetime import datetime, timedelta, timezone
from pathlib import Path
from itertools import groupby
from operator import itemgetter

from sqlalchemy.exc import SQLAlchemyError

from .. import const, info, protocols, tasks, transport
from ..archive import archive_mounted, copy_file, delete_file
from .db import Database


UTC = timezone.utc


class TheArchivist(tasks.PauseableTask):
    """
    This task periodically moves wheel files between the master and the
    archive server: files whose builds have received few downloads recently
    are moved to the archive to free up space on the master, while archived
    files that have become popular again are moved back. After moving a
    package's files it updates the database's record of their location and
    requests a rebuild of that package's index page.

    This mirrors the (formerly manual) archive process, but stops short of
    the audit/symlink-repair steps of that process, which remain a manual
    task; see the operations documentation.

    Several safeguards limit what a run will do:

    * Nothing is moved unless the archive directory exists on a different
      file-system to the master's output path (see
      :func:`~piwheels.archive.archive_mounted`); if the archive server's
      file-system isn't mounted, the "archive" would just be a directory on
      the master's own disk.
    * Archiving stops when the archive has less than ``--archive-min-free``
      GB free.
    * Unarchiving stops when the master has less than
      ``--unarchive-min-free`` GB free.
    * If a copy fails (e.g. the destination runs out of space), the partial
      copy is removed and the current pass stops.

    This task is deliberately not paused when the master runs low on disk
    space (it's what frees that space); see
    :meth:`~piwheels.master.PiWheelsMaster.check_disk_space`.

    The first run happens ``--archive-delay`` hours after the master starts
    (by default one ``--archive-interval``, not immediately), so restarting
    the master doesn't immediately add the expensive candidate queries to the
    database's start-up load. Alternatively, ``--archive-at`` runs it at a
    fixed time each day (UTC), whenever the master was started, so it can be
    kept clear of other heavy database jobs (such as a nightly backup). Those
    queries are cancelled if they exceed ``--archive-timeout``. A database
    error abandons the current run without stopping the master; the next run
    reconnects.
    """
    name = 'master.the_archivist'

    def __init__(self, config):
        super().__init__(config)
        self.db = Database(config.dsn)
        self.output_path = Path(config.output_path)
        self.master_simple = self.output_path / 'simple'
        self.archive_dir = Path(config.archive_dir)
        self.archive_simple = self.archive_dir / 'simple'
        self.archive_min_free = config.archive_min_free
        self.unarchive_min_free = config.unarchive_min_free
        self.archive_threshold = config.archive_threshold
        self.unarchive_threshold = config.unarchive_threshold
        self.query_timeout = timedelta(minutes=config.archive_timeout)
        self.reconnect_db = False
        self.quitting = False
        self.web_queue = self.socket(
            transport.REQ, protocol=reversed(protocols.the_scribe))
        self.web_queue.connect(config.web_queue)
        self.archive_at = config.archive_at
        if self.archive_at is None:
            interval = timedelta(hours=config.archive_interval)
            if config.archive_delay is None:
                delay = interval
            else:
                delay = timedelta(hours=config.archive_delay)
            self.every(
                interval, self.do_archive_run, run_now=False, delay=delay)
        else:
            self.next_run = next_time(self.archive_at)
            self.every(timedelta(minutes=1), self.check_archive_time)

    def check_archive_time(self):
        """
        With ``--archive-at``, start an archive run once its time of day has
        come. The next run is scheduled before this one starts, so however
        long a run takes, runs stay at the same time each day.
        """
        if datetime.now(tz=UTC) >= self.next_run:
            self.next_run = next_time(self.archive_at)
            self.logger.info('next archive run at %s', self.next_run)
            self.do_archive_run()

    def close(self):
        self.db.close()
        super().close()

    def quit(self):
        """
        Overridden to cancel any running query, and to abandon a run in
        progress after the current package, so shutdown isn't held up.
        """
        self.quitting = True
        try:
            self.db._conn.connection.cancel()
        except Exception:  # pylint: disable=broad-except
            # No connection (or nothing to cancel); nothing to do
            pass
        super().quit()

    def do_archive_run(self):
        """
        Runs one archiving pass (master to archive) followed by one
        unarchiving pass (archive to master).
        """
        if not archive_mounted(self.archive_dir, self.output_path):
            self.logger.error(
                'skipping archive run: %s is missing or on the same '
                'file-system as %s; is the archive server mounted?',
                self.archive_dir, self.output_path)
            return
        if self.reconnect_db:
            try:
                self.db.reconnect()
            except SQLAlchemyError as exc:
                self.logger.error(
                    'skipping archive run: database unavailable: %s', exc)
                return
            self.reconnect_db = False
        self.logger.info('starting archive run')
        try:
            self._move_files(
                self.db.get_archive_candidates(
                    self.archive_threshold, self.query_timeout),
                self.master_simple, self.archive_simple,
                const.ARCHIVE_LOCATION, 'archiving', self.archive_min_free)
            self._move_files(
                self.db.get_unarchive_candidates(
                    self.unarchive_threshold, self.query_timeout),
                self.archive_simple, self.master_simple,
                const.MASTER_LOCATION, 'unarchiving', self.unarchive_min_free)
        except SQLAlchemyError as exc:
            # Includes the candidate queries exceeding query_timeout (or
            # being cancelled by quit), and the database going away. Files
            # are only deleted from their source once the database records
            # their new location, so abandoning a run part way through only
            # ever leaves harmless duplicates
            self.reconnect_db = True
            if self.quitting:
                self.logger.warning('abandoned archive run during shutdown')
            else:
                self.logger.error('abandoned archive run: %s', exc)
            return
        self.logger.info('finished archive run')

    def _move_files(self, candidates, src_simple, dst_simple, new_location,
                     verb, min_free):
        # candidates is a list of (package, filename) tuples, ordered by
        # package (see get_archive_candidates/get_unarchive_candidates)
        self.logger.info(
            'found %d files in %d packages for %s',
            len(candidates), len({package for package, _ in candidates}),
            verb)
        for package, group in groupby(candidates, key=itemgetter(0)):
            if self.quitting:
                self.logger.warning('stopped %s during shutdown', verb)
                return
            # Re-check before every package as a single pass can move a lot
            # of data
            _, free = info.get_disk_stats(dst_simple.parent)
            if free / 2**30 < min_free:
                self.logger.warning(
                    'stopped %s: only %.1f GB free at %s (minimum %s GB)',
                    verb, free / 2**30, dst_simple.parent, min_free)
                return
            # Files before symlinks (the armv6l links to armv7l wheels sort
            # first), so a link is never left on the destination without
            # its target
            filenames = sorted(
                (filename for _, filename in group),
                key=lambda filename:
                    (src_simple / package / filename).is_symlink())
            moved = []
            error = None
            for filename in filenames:
                try:
                    if copy_file(src_simple, dst_simple, package, filename):
                        moved.append(filename)
                except OSError as exc:
                    error = exc
                    break
            if error is not None:
                # Still record whatever was copied before the failure
                self._commit_moves(package, moved, src_simple, new_location,
                                   verb)
                if (error.errno in (errno.ENOSPC, errno.EDQUOT) or
                        not archive_mounted(self.archive_dir,
                                            self.output_path)):
                    # Every other package would fail the same way
                    self.logger.error(
                        'stopped %s: failed to copy %s/%s: %s',
                        verb, package, filename, error)
                    return
                # Most likely a problem with this one file; carry on with
                # the other packages, retrying this one on the next run
                self.logger.error(
                    'skipped rest of %s while %s: failed to copy %s: %s',
                    package, verb, filename, error)
                continue
            if len(moved) < len(filenames):
                self.logger.warning(
                    '%d of %d files for %s not found while %s',
                    len(filenames) - len(moved), len(filenames), package,
                    verb)
            self._commit_moves(package, moved, src_simple, new_location, verb)

    def _commit_moves(self, package, moved, src_simple, new_location, verb):
        if not moved:
            return
        self.logger.info('%s %d files for %s', verb, len(moved), package)
        # The DB is only updated, and the source files only deleted, once the
        # copies are confirmed on disk: a crash between here and the deletion
        # below leaves a harmless duplicate, never a dangling database
        # reference
        self.db.set_files_location(moved, new_location)
        # Not PROJECT: the simple index is what links to the files. And not
        # BOTH, which TheSecretary only buffers: the source files can't be
        # deleted until the index no longer links to them, and a buffered
        # rewrite can wait behind hours of others (e.g. during a rebuild of
        # every page). BOTHNOW is only acknowledged once it's been written
        self.web_queue.send_msg('BOTHNOW', package)
        self.web_queue.recv_msg()
        for filename in moved:
            delete_file(src_simple, package, filename)


def next_time(at, now=None):
    """
    Returns the next :class:`~datetime.datetime` (UTC) after *now* (default:
    the current time) whose time of day is *at* (a :class:`~datetime.time`,
    UTC).
    """
    if now is None:
        now = datetime.now(tz=UTC)
    result = datetime.combine(now.date(), at, tzinfo=UTC)
    if result <= now:
        result += timedelta(days=1)
    return result
