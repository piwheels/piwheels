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

import os
import errno
import shutil
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from unittest import mock

import pytest
from sqlalchemy.exc import OperationalError

from piwheels import const
from piwheels.master.the_archivist import TheArchivist, next_time


def make_file(base_simple, package, filename, content=b'wheel-bytes',
              metadata=True):
    pkg_dir = base_simple / package
    pkg_dir.mkdir(parents=True, exist_ok=True)
    (pkg_dir / filename).write_bytes(content)
    if metadata:
        (pkg_dir / (filename + '.metadata')).write_bytes(b'metadata-bytes')


@pytest.fixture()
def archivist_config(request, master_config, tmpdir):
    master_config.archive_dir = str(tmpdir.mkdir('archive'))
    master_config.archive_threshold = 10
    master_config.unarchive_threshold = 1
    master_config.archive_interval = 24
    master_config.archive_delay = None
    master_config.archive_at = None
    master_config.archive_min_free = 50
    master_config.unarchive_min_free = 20
    master_config.archive_timeout = 10
    return master_config


@pytest.fixture()
def disk_free(request):
    # Pretend the archive is mounted and both file-systems have plenty of
    # space; tests override the free space per path as required
    free = {}
    def get_disk_stats(path):
        return (1000 * 2**30, free.get(Path(path), 1000 * 2**30))
    with mock.patch('piwheels.master.the_archivist.archive_mounted') as mounted, \
            mock.patch('piwheels.master.the_archivist.info.get_disk_stats',
                       side_effect=get_disk_stats):
        mounted.return_value = True
        yield free


@pytest.fixture()
def task(request, archivist_config, with_schema, disk_free):
    task = TheArchivist(archivist_config)
    # The web_queue (rebuild request) round-trip is exercised separately by
    # TheSecretary/TheScribe's own tests; here we only care that TheArchivist
    # asks for the right package to be rebuilt
    task.web_queue = mock.Mock()
    yield task
    task.close()


def test_do_archive_run_archives_unpopular_files(db, task, archivist_config,
                                                   with_files):
    master_simple = Path(archivist_config.output_path) / 'simple'
    archive_simple = Path(archivist_config.archive_dir) / 'simple'
    for state in with_files:
        make_file(master_simple, 'foo', state.filename)

    task.do_archive_run()

    for state in with_files:
        assert (archive_simple / 'foo' / state.filename).read_bytes() == \
            b'wheel-bytes'
        assert (archive_simple / 'foo' /
                (state.filename + '.metadata')).exists()
        assert not (master_simple / 'foo' / state.filename).exists()
    assert set(db.execute(
        "SELECT location FROM files WHERE package_tag = 'foo'"
    )) == {(const.ARCHIVE_LOCATION,)}
    task.web_queue.send_msg.assert_called_once_with('BOTHNOW', 'foo')
    task.web_queue.recv_msg.assert_called_once()


def test_do_archive_run_unarchives_popular_files(db, task, archivist_config,
                                                   with_files):
    master_simple = Path(archivist_config.output_path) / 'simple'
    archive_simple = Path(archivist_config.archive_dir) / 'simple'
    filenames = [s.filename for s in with_files]
    with db.begin():
        db.execute(
            "UPDATE files SET location = %s", const.ARCHIVE_LOCATION)
        for filename in filenames:
            db.execute(
                "INSERT INTO downloads "
                "(filename, accessed_by, accessed_at) "
                "VALUES (%s, '123.4.5.6', CURRENT_TIMESTAMP)", filename)
    for state in with_files:
        make_file(archive_simple, 'foo', state.filename)

    task.do_archive_run()

    for state in with_files:
        assert (master_simple / 'foo' / state.filename).read_bytes() == \
            b'wheel-bytes'
        assert not (archive_simple / 'foo' / state.filename).exists()
    assert set(db.execute(
        "SELECT location FROM files WHERE package_tag = 'foo'"
    )) == {(const.MASTER_LOCATION,)}
    task.web_queue.send_msg.assert_called_once_with('BOTHNOW', 'foo')


def test_do_archive_run_deletes_after_index_written(db, task,
                                                    archivist_config,
                                                    with_files):
    # The master's copies must still exist when the index rewrite is
    # requested, and only be deleted once it has been acknowledged (until
    # then the index still links to them)
    master_simple = Path(archivist_config.output_path) / 'simple'
    for state in with_files:
        make_file(master_simple, 'foo', state.filename)
    present = []
    task.web_queue.recv_msg.side_effect = lambda: present.extend(
        (master_simple / 'foo' / state.filename).exists()
        for state in with_files)

    task.do_archive_run()

    assert present and all(present)
    for state in with_files:
        assert not (master_simple / 'foo' / state.filename).exists()


def test_do_archive_run_skips_missing_files(db, task, archivist_config,
                                             with_files):
    # None of the candidate files exist on disk; the run should not crash,
    # should not update the database, and should not request a rebuild
    task.do_archive_run()

    assert set(db.execute(
        "SELECT location FROM files WHERE package_tag = 'foo'"
    )) == {(const.MASTER_LOCATION,)}
    task.web_queue.send_msg.assert_not_called()


def test_do_archive_run_skips_unmounted_archive(db, task, archivist_config,
                                                 with_files, disk_free):
    master_simple = Path(archivist_config.output_path) / 'simple'
    archive_simple = Path(archivist_config.archive_dir) / 'simple'
    for state in with_files:
        make_file(master_simple, 'foo', state.filename)

    with mock.patch('piwheels.master.the_archivist.archive_mounted') as mounted:
        mounted.return_value = False
        task.do_archive_run()

    for state in with_files:
        assert (master_simple / 'foo' / state.filename).exists()
    assert not archive_simple.exists()
    assert set(db.execute(
        "SELECT location FROM files WHERE package_tag = 'foo'"
    )) == {(const.MASTER_LOCATION,)}
    task.web_queue.send_msg.assert_not_called()


def test_do_archive_run_stops_when_archive_full(db, task, archivist_config,
                                                 with_files, disk_free):
    master_simple = Path(archivist_config.output_path) / 'simple'
    archive_simple = Path(archivist_config.archive_dir) / 'simple'
    for state in with_files:
        make_file(master_simple, 'foo', state.filename)
    disk_free[Path(archivist_config.archive_dir)] = 49 * 2**30

    task.do_archive_run()

    for state in with_files:
        assert (master_simple / 'foo' / state.filename).exists()
        assert not (archive_simple / 'foo' / state.filename).exists()
    assert set(db.execute(
        "SELECT location FROM files WHERE package_tag = 'foo'"
    )) == {(const.MASTER_LOCATION,)}
    task.web_queue.send_msg.assert_not_called()


def test_do_archive_run_no_unarchive_when_master_low(db, task,
                                                      archivist_config,
                                                      with_files, disk_free):
    master_simple = Path(archivist_config.output_path) / 'simple'
    archive_simple = Path(archivist_config.archive_dir) / 'simple'
    filenames = [s.filename for s in with_files]
    with db.begin():
        db.execute(
            "UPDATE files SET location = %s", const.ARCHIVE_LOCATION)
        for filename in filenames:
            db.execute(
                "INSERT INTO downloads "
                "(filename, accessed_by, accessed_at) "
                "VALUES (%s, '123.4.5.6', CURRENT_TIMESTAMP)", filename)
    for state in with_files:
        make_file(archive_simple, 'foo', state.filename)
    disk_free[Path(archivist_config.output_path)] = 19 * 2**30

    task.do_archive_run()

    for state in with_files:
        assert (archive_simple / 'foo' / state.filename).exists()
        assert not (master_simple / 'foo' / state.filename).exists()
    assert set(db.execute(
        "SELECT location FROM files WHERE package_tag = 'foo'"
    )) == {(const.ARCHIVE_LOCATION,)}
    task.web_queue.send_msg.assert_not_called()


def test_do_archive_run_stops_on_copy_failure(db, task, archivist_config,
                                               with_files, disk_free):
    master_simple = Path(archivist_config.output_path) / 'simple'
    archive_simple = Path(archivist_config.archive_dir) / 'simple'
    filenames = sorted(s.filename for s in with_files)
    assert len(filenames) > 1
    for filename in filenames:
        make_file(master_simple, 'foo', filename)

    real_copy2 = shutil.copy2
    def copy2(src, dst, **kwargs):
        # The first wheel (and its metadata) copies fine; the second runs
        # out of space part way through
        if Path(src).name == filenames[1]:
            Path(dst).write_bytes(b'partial')
            raise OSError(errno.ENOSPC, 'No space left on device')
        return real_copy2(src, dst, **kwargs)

    with mock.patch('piwheels.archive.shutil.copy2', side_effect=copy2):
        task.do_archive_run()

    # The first file was moved and recorded; the second is untouched on the
    # master with no partial copy left in the archive
    assert (archive_simple / 'foo' / filenames[0]).exists()
    assert not (master_simple / 'foo' / filenames[0]).exists()
    assert (master_simple / 'foo' / filenames[1]).exists()
    assert not (archive_simple / 'foo' / filenames[1]).exists()
    assert dict(list(db.execute(
        "SELECT filename, location FROM files WHERE package_tag = 'foo'"
    ))) == {
        filenames[0]: const.ARCHIVE_LOCATION,
        filenames[1]: const.MASTER_LOCATION,
    }
    task.web_queue.send_msg.assert_called_once_with('BOTHNOW', 'foo')


def test_do_archive_run_skips_package_on_copy_failure(db, task,
                                                      archivist_config,
                                                      with_files, caplog):
    # A failure that isn't about space or the mount (e.g. a bad file) skips
    # that package and carries on with the rest
    master_simple = Path(archivist_config.output_path) / 'simple'
    archive_simple = Path(archivist_config.archive_dir) / 'simple'
    filenames = sorted(s.filename for s in with_files)
    for filename in filenames:
        make_file(master_simple, 'foo', filename)
    make_file(master_simple, 'bar', 'bar-1.0-py3-none-any.whl')
    candidates = [('bar', 'bar-1.0-py3-none-any.whl')] + [
        ('foo', filename) for filename in filenames]

    real_copy2 = shutil.copy2
    def copy2(src, dst, **kwargs):
        if Path(src).name == 'bar-1.0-py3-none-any.whl':
            raise OSError(errno.EPERM, 'Operation not permitted')
        return real_copy2(src, dst, **kwargs)

    with mock.patch('piwheels.archive.shutil.copy2', side_effect=copy2), \
            mock.patch.object(task.db, 'get_archive_candidates',
                              return_value=candidates):
        task.do_archive_run()

    assert (master_simple / 'bar' / 'bar-1.0-py3-none-any.whl').exists()
    assert not (archive_simple / 'bar').exists() or \
        not list((archive_simple / 'bar').iterdir())
    for filename in filenames:
        assert (archive_simple / 'foo' / filename).exists()
        assert not (master_simple / 'foo' / filename).exists()
    task.web_queue.send_msg.assert_called_once_with('BOTHNOW', 'foo')
    assert logged(caplog, 'skipped rest of bar while archiving')
    assert logged(caplog, 'finished archive run')


def test_do_archive_run_copies_symlinks_last(db, task, archivist_config):
    # The armv6l links sort before the armv7l wheels they point to, but are
    # copied after them, so a link never exists on the archive without its
    # target
    master_simple = Path(archivist_config.output_path) / 'simple'
    archive_simple = Path(archivist_config.archive_dir) / 'simple'
    make_file(master_simple, 'foo', 'foo-1.0-cp311-cp311-linux_armv7l.whl')
    (master_simple / 'foo' / 'foo-1.0-cp311-cp311-linux_armv6l.whl'
     ).symlink_to('foo-1.0-cp311-cp311-linux_armv7l.whl')
    (master_simple / 'foo' / 'foo-1.0-cp311-cp311-linux_armv6l.whl.metadata'
     ).symlink_to('foo-1.0-cp311-cp311-linux_armv7l.whl.metadata')
    candidates = [
        ('foo', 'foo-1.0-cp311-cp311-linux_armv6l.whl'),
        ('foo', 'foo-1.0-cp311-cp311-linux_armv7l.whl'),
    ]

    real_symlink = os.symlink
    def symlink(target, path):
        assert (Path(path).parent / target).exists()
        return real_symlink(target, path)

    with mock.patch('os.symlink', side_effect=symlink) as m, \
            mock.patch.object(task.db, 'get_archive_candidates',
                              return_value=candidates), \
            mock.patch.object(task.db, 'set_files_location') as set_location:
        task.do_archive_run()

    assert m.call_count == 2
    assert os.readlink(
        archive_simple / 'foo' / 'foo-1.0-cp311-cp311-linux_armv6l.whl'
    ) == 'foo-1.0-cp311-cp311-linux_armv7l.whl'
    set_location.assert_called_once_with([
        'foo-1.0-cp311-cp311-linux_armv7l.whl',
        'foo-1.0-cp311-cp311-linux_armv6l.whl',
    ], const.ARCHIVE_LOCATION)


def test_do_archive_run_stops_when_mount_lost(db, task, archivist_config,
                                              with_files, caplog):
    master_simple = Path(archivist_config.output_path) / 'simple'
    make_file(master_simple, 'bar', 'bar-1.0-py3-none-any.whl')
    filenames = sorted(s.filename for s in with_files)
    for filename in filenames:
        make_file(master_simple, 'foo', filename)
    candidates = [('bar', 'bar-1.0-py3-none-any.whl')] + [
        ('foo', filename) for filename in filenames]

    def copy2(src, dst, **kwargs):
        raise OSError(errno.ENOTCONN, 'Transport endpoint is not connected')

    with mock.patch('piwheels.archive.shutil.copy2', side_effect=copy2), \
            mock.patch('piwheels.master.the_archivist.archive_mounted',
                       side_effect=[True, False]), \
            mock.patch.object(task.db, 'get_archive_candidates',
                              return_value=candidates):
        task.do_archive_run()

    for filename in filenames:
        assert (master_simple / 'foo' / filename).exists()
    task.web_queue.send_msg.assert_not_called()
    assert logged(caplog, 'stopped archiving: failed to copy bar/')


def logged(caplog, prefix):
    return any(r.getMessage().startswith(prefix) for r in caplog.records)


def test_do_archive_run_logs_candidate_counts(db, task, archivist_config,
                                              with_files, caplog):
    candidates = [('bar', 'bar-1.0.whl'), ('foo', 'foo-1.0.whl'),
                  ('foo', 'foo-2.0.whl')]
    with mock.patch.object(task.db, 'get_archive_candidates',
                           return_value=candidates):
        task.do_archive_run()
    assert logged(caplog, 'found 3 files in 2 packages for archiving')
    assert logged(caplog, 'found 0 files in 0 packages for unarchiving')


def test_first_run_delayed(task):
    # Restarting the master shouldn't immediately run the expensive archive
    # queries
    with mock.patch.object(task, 'do_archive_run') as run:
        for interval in task.intervals:
            interval.handler = run
            interval.poll()
    assert not run.called


def test_first_run_delay_defaults_to_interval(task):
    interval, = task.intervals
    assert interval.interval == timedelta(hours=24)
    # The first run is due one interval after the task starts
    due = interval.last_run + interval.interval
    expected = datetime.now(tz=timezone.utc) + timedelta(hours=24)
    assert abs(due - expected) < timedelta(minutes=1)


@pytest.mark.parametrize('delay', [0, 1.5])
def test_first_run_delay(archivist_config, with_schema, disk_free, delay):
    archivist_config.archive_delay = delay
    task = TheArchivist(archivist_config)
    try:
        interval, = task.intervals
        assert interval.interval == timedelta(hours=24)
        due = interval.last_run + interval.interval
        expected = datetime.now(tz=timezone.utc) + timedelta(hours=delay)
        assert abs(due - expected) < timedelta(minutes=1)
    finally:
        task.close()


def test_queries_use_timeout(task):
    with mock.patch.object(task, 'db') as db:
        db.get_archive_candidates.return_value = []
        db.get_unarchive_candidates.return_value = []
        task.do_archive_run()
    assert db.get_archive_candidates.call_args == mock.call(
        10, timedelta(minutes=10))
    assert db.get_unarchive_candidates.call_args == mock.call(
        1, timedelta(minutes=10))


def test_db_error_abandons_run(task, caplog):
    with mock.patch.object(task, 'db') as db:
        db.get_archive_candidates.side_effect = OperationalError(
            'SELECT', {}, Exception('canceling statement due to statement '
                                    'timeout'))
        task.do_archive_run()
        assert not db.get_unarchive_candidates.called
        assert logged(caplog, 'abandoned archive run: ')
        # The next run reconnects first; if that fails, the run is skipped
        db.reconnect.side_effect = OperationalError(
            'connect', {}, Exception('the database system is shutting down'))
        db.get_archive_candidates.reset_mock()
        task.do_archive_run()
        assert db.reconnect.call_count == 1
        assert not db.get_archive_candidates.called
        assert logged(caplog, 'skipping archive run: database unavailable')
        # Once the database is back, runs resume
        db.reconnect.side_effect = None
        db.get_archive_candidates.side_effect = None
        db.get_archive_candidates.return_value = []
        db.get_unarchive_candidates.return_value = []
        task.do_archive_run()
        assert db.reconnect.call_count == 2
        assert db.get_unarchive_candidates.called
        task.do_archive_run()
        assert db.reconnect.call_count == 2


def test_quit_cancels_query(task):
    with mock.patch.object(task, 'db') as db:
        task.quit()
        assert db._conn.connection.cancel.call_count == 1
        assert task.quitting


def test_quit_stops_moving_files(db, task, archivist_config, with_files):
    master_simple = Path(archivist_config.output_path) / 'simple'
    for state in with_files:
        make_file(master_simple, 'foo', state.filename)
    task.quitting = True
    task.do_archive_run()
    for state in with_files:
        assert (master_simple / 'foo' / state.filename).exists()
    task.web_queue.send_msg.assert_not_called()


@pytest.mark.parametrize('now, expected', [
    (datetime(2026, 12, 14, 1, 0, tzinfo=timezone.utc),
     datetime(2026, 12, 14, 3, 30, tzinfo=timezone.utc)),
    (datetime(2026, 12, 14, 3, 30, tzinfo=timezone.utc),
     datetime(2026, 12, 15, 3, 30, tzinfo=timezone.utc)),
    (datetime(2026, 12, 14, 23, 0, tzinfo=timezone.utc),
     datetime(2026, 12, 15, 3, 30, tzinfo=timezone.utc)),
])
def test_next_time(now, expected):
    assert next_time(time(3, 30), now) == expected


def test_archive_at(archivist_config, with_schema, disk_free):
    archivist_config.archive_at = time(3, 30)
    task = TheArchivist(archivist_config)
    try:
        interval, = task.intervals
        assert interval.handler == task.check_archive_time
        assert task.next_run == next_time(time(3, 30))
        with mock.patch.object(task, 'do_archive_run') as run:
            # Not yet time
            task.check_archive_time()
            assert not run.called
            # Time has come: run, and schedule tomorrow's run before
            # starting, so the run's duration doesn't shift the next
            task.next_run = datetime.now(tz=timezone.utc) - timedelta(
                minutes=1)
            def check_next_run():
                assert task.next_run == next_time(time(3, 30))
            run.side_effect = check_next_run
            task.check_archive_time()
            assert run.call_count == 1
            task.check_archive_time()
            assert run.call_count == 1
    finally:
        task.close()
