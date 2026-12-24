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


from datetime import date, datetime, timedelta, timezone

import pytest

from piwheels import const
from piwheels.master.db import Database, RewritePendingRow


UTC = timezone.utc


@pytest.fixture()
def db_intf(request, master_config, with_schema):
    intf = Database(master_config.dsn)
    def fin():
        intf._conn.close()
    request.addfinalizer(fin)
    return intf


def test_init(master_config, db, with_schema):
    try:
        intf = Database(master_config.dsn)
    finally:
        intf._conn.close()


def test_init_wrong_version(master_config, db, with_schema):
    with db.begin():
        db.execute("UPDATE configuration SET version = '0.0'")
    with pytest.raises(RuntimeError):
        Database(master_config.dsn)


def test_add_new_package(db_intf, db, with_schema):
    assert db.execute("SELECT * FROM packages").first() is None
    assert db_intf.add_new_package('foo')
    assert db.execute("SELECT COUNT(*) FROM packages").first() == (1, )
    assert db.execute("SELECT package, skip FROM packages").first() == ('foo', '')
    assert not db_intf.add_new_package('foo')
    assert db.execute("SELECT COUNT(*) FROM packages").first() == (1, )
    assert db.execute("SELECT package FROM packages").first() == ('foo',)
    assert db_intf.add_new_package('bar', 'skipped')
    assert db.execute("SELECT COUNT(*) FROM packages").first() == (2, )
    assert db.execute("SELECT package, skip FROM packages "
                      "WHERE package = 'bar'").first() == ('bar', 'skipped')


def test_add_new_package_version(db_intf, db, with_package):
    assert db.execute("SELECT * FROM versions").first() is None
    assert db_intf.add_new_package_version(with_package, '0.1')
    assert db.execute(
        "SELECT COUNT(*) FROM versions").first() == (1,)
    assert db.execute(
        "SELECT package, version "
        "FROM versions").first() == (with_package, '0.1')
    assert not db_intf.add_new_package_version(with_package, '0.1')
    assert db.execute(
        "SELECT COUNT(*) FROM versions").first() == (1,)
    assert db.execute(
        "SELECT package, version "
        "FROM versions").first() == (with_package, '0.1')


def test_add_package_name(db_intf, db, with_package):
    assert db.execute(
        "SELECT COUNT(*) from package_names").first() == (1,)
    db_intf.add_package_name('foo', 'Foo')
    assert db.execute(
        "SELECT COUNT(*) from package_names").first() == (2,)
    db_intf.add_package_name(
        'foo', 'FOO', seen=datetime(2000, 1, 1, tzinfo=UTC))
    assert db.execute(
        "SELECT COUNT(*) from package_names").first() == (3,)


def test_get_package_aliases(db_intf, db, with_package):
    assert db_intf.get_package_aliases('foo') == []
    db_intf.add_package_name('foo', 'Foo')
    assert set(db_intf.get_package_aliases('foo')) == {'Foo'}
    db_intf.add_package_name('foo', 'FOO')
    assert set(db_intf.get_package_aliases('foo')) == {'Foo', 'FOO'}


def test_set_package_description(db_intf, db, with_package):
    assert db.execute(
        "SELECT description FROM packages "
        "WHERE package = 'foo'").first() == ('',)
    db_intf.set_package_description(with_package, 'a package')
    assert db.execute(
        "SELECT description FROM packages "
        "WHERE package = 'foo'").first() == ('a package',)


def test_skip_package(db_intf, db, with_package):
    assert db.execute(
        "SELECT skip FROM packages "
        "WHERE package = 'foo'").first() == ('',)
    db_intf.skip_package('foo', 'manual override')
    assert db.execute(
        "SELECT skip FROM packages "
        "WHERE package = 'foo'").first() == ('manual override',)


def test_skip_package_version(db_intf, db, with_package_version):
    assert db.execute(
        "SELECT skip FROM versions "
        "WHERE package = 'foo' "
        "AND version = '0.1'").first() == ('',)
    db_intf.skip_package_version('foo', '0.1', 'binary only')
    assert db.execute(
        "SELECT skip FROM packages "
        "WHERE package = 'foo'").first() == ('',)
    assert db.execute(
        "SELECT skip FROM versions "
        "WHERE package = 'foo' "
        "AND version = '0.1'").first() == ('binary only',)


def test_delete_package(db_intf, db, with_package):
    assert db.execute(
        "SELECT count(*) FROM packages "
        "WHERE package = 'foo'").first() == (1,)
    db_intf.delete_package('foo')
    assert db.execute(
        "SELECT count(*) FROM packages "
        "WHERE package = 'foo'").first() == (0,)


def test_delete_version(db_intf, db, with_package_version):
    assert db.execute(
        "SELECT count(*) FROM versions "
        "WHERE package = 'foo' AND version = '0.1'").first() == (1,)
    db_intf.delete_version('foo', '0.1')
    assert db.execute(
        "SELECT count(*) FROM versions "
        "WHERE package = 'foo' AND version = '0.1'").first() == (0,)


def test_yank_version(db_intf, db, with_package_version):
    assert db.execute(
        "SELECT yanked FROM versions "
        "WHERE package = 'foo' AND version = '0.1'").first() == (False,)
    db_intf.yank_version('foo', '0.1')
    assert db.execute(
        "SELECT yanked FROM versions "
        "WHERE package = 'foo' AND version = '0.1'").first() == (True,)


def test_unyank_version(db_intf, db, with_package_version):
    db_intf.yank_version('foo', '0.1')
    assert db.execute(
        "SELECT yanked FROM versions "
        "WHERE package = 'foo' AND version = '0.1'").first() == (True,)
    db_intf.unyank_version('foo', '0.1')
    assert db.execute(
        "SELECT yanked FROM versions "
        "WHERE package = 'foo' AND version = '0.1'").first() == (False,)


def test_test_package(db_intf, db, with_build_abis):
    assert not db_intf.test_package('foo')
    db_intf.add_new_package('foo')
    assert db_intf.test_package('foo')


def test_package_marked_deleted(db_intf, db, with_package):
    assert not db_intf.package_marked_deleted(with_package)
    db_intf.skip_package(with_package, 'deleted')
    assert db_intf.package_marked_deleted(with_package)


def test_test_package_version(db_intf, db, with_package):
    assert not db_intf.test_package_version(with_package, '0.1')
    db_intf.add_new_package_version(with_package, '0.1')
    assert db_intf.test_package_version(with_package, '0.1')


def test_get_versions_deleted(db_intf, db, with_package_version):
    assert not db_intf.get_versions_deleted('foo')
    db_intf.skip_package_version('foo', '0.1', 'deleted')
    assert db_intf.get_versions_deleted('foo') == {'0.1'}


def test_log_download(db_intf, db, with_files, download_state):
    assert db.execute(
        "SELECT COUNT(*) FROM downloads").first() == (0,)
    db_intf.log_download(download_state)
    assert db.execute(
        "SELECT COUNT(*) FROM downloads").first() == (1,)
    assert db.execute(
        "SELECT filename FROM downloads").first() == (download_state.filename,)


def test_log_metadata_download(db_intf, db, download_metadata_state):
    assert db.execute(
        "SELECT COUNT(*) FROM metadata_downloads").first() == (0,)
    db_intf.log_metadata_download(download_metadata_state)
    assert db.execute(
        "SELECT COUNT(*) FROM metadata_downloads").first() == (1,)
    assert db.execute(
        "SELECT filename FROM metadata_downloads").first() == (download_metadata_state.filename,)


def test_log_project_page_hit(db_intf, db, with_files, project_state):
    assert db.execute(
        "SELECT COUNT(*) FROM project_page_hits").first() == (0,)
    db_intf.log_project(project_state)
    assert db.execute(
        "SELECT COUNT(*) FROM project_page_hits").first() == (1,)
    assert db.execute(
        "SELECT package FROM project_page_hits").first() == (project_state.package,)


def test_log_project_json_download(db_intf, db, with_files, json_state):
    assert db.execute(
        "SELECT COUNT(*) FROM project_json_downloads").first() == (0,)
    db_intf.log_json(json_state)
    assert db.execute(
        "SELECT COUNT(*) FROM project_json_downloads").first() == (1,)
    assert db.execute(
        "SELECT package FROM project_json_downloads").first() == (json_state.package,)


def test_log_web_page_hit(db_intf, db, with_files, page_state):
    assert db.execute(
        "SELECT COUNT(*) FROM web_page_hits").first() == (0,)
    db_intf.log_page(page_state)
    assert db.execute(
        "SELECT COUNT(*) FROM web_page_hits").first() == (1,)
    assert db.execute(
        "SELECT page FROM web_page_hits").first() == (page_state.page,)


def test_log_build(db_intf, db, with_package_version, build_state):
    for file_state in build_state.files.values():
        break
    assert db.execute(
        "SELECT COUNT(*) FROM builds").first() == (0,)
    assert db.execute(
        "SELECT COUNT(*) FROM files").first() == (0,)
    db_intf.log_build(build_state)
    assert db.execute(
        "SELECT COUNT(*) FROM builds").first() == (1,)
    assert db.execute(
        "SELECT COUNT(*) FROM files").first() == (len(build_state.files),)
    assert db.execute(
        "SELECT build_id, package, version "
        "FROM builds").first() == (
            build_state.build_id,
            build_state.package,
            build_state.version)
    assert db.execute(
        "SELECT build_id, filename, filesize, filehash "
        "FROM files "
        "WHERE filename = %s", file_state.filename).first() == (
            build_state.build_id,
            file_state.filename,
            file_state.filesize,
            file_state.filehash)


def test_log_build_failed(db_intf, db, with_package_version, build_state):
    build_state._status = False
    build_state._files = {}
    build_state._output = 'Build failed'
    assert db.execute(
        "SELECT COUNT(*) FROM builds").first() == (0,)
    assert db.execute(
        "SELECT COUNT(*) FROM files").first() == (0,)
    db_intf.log_build(build_state)
    assert db.execute(
        "SELECT COUNT(*) FROM builds").first() == (1,)
    assert db.execute(
        "SELECT COUNT(*) FROM files").first() == (0,)
    assert db.execute(
        "SELECT build_id, package, version "
        "FROM builds").first() == (
            build_state.build_id,
            build_state.package,
            build_state.version)


def test_get_build_abis(db_intf, with_build_abis):
    assert db_intf.get_build_abis() == with_build_abis


def test_get_pypi_serial(db_intf, with_schema):
    assert db_intf.get_pypi_serial() == 0


def test_set_pypi_serial(db_intf, with_schema):
    assert db_intf.get_pypi_serial() == 0
    db_intf.set_pypi_serial(50000)
    assert db_intf.get_pypi_serial() == 50000


def test_get_all_packages(db_intf, with_package):
    assert db_intf.get_all_packages() == {'foo'}


def test_get_all_package_versions(db_intf, with_package_version):
    assert db_intf.get_all_package_versions() == {('foo', '0.1')}


def test_get_build_queue_full(db_intf, with_package_version):
    assert db_intf.get_build_queue() == {'cp34m': [('foo', '0.1')]}


def test_get_build_queue_partial(db_intf, with_build):
    assert db_intf.get_build_queue() == {'cp35m': [('foo', '0.1')]}


def test_get_build_queue_new_project(db, db_intf, with_package_version):
    with db.begin():
        db.execute("UPDATE versions SET released = "
                   "CURRENT_TIMESTAMP AT TIME ZONE 'UTC' - INTERVAL '1 hour'")
    delay = timedelta(hours=2)
    assert db_intf.get_build_queue(new_project_delay=delay) == {}
    assert db_intf.get_build_queue() == {'cp34m': [('foo', '0.1')]}
    # Once the first release is old enough, later ones aren't held back
    with db.begin():
        db.execute("UPDATE versions SET released = "
                   "CURRENT_TIMESTAMP AT TIME ZONE 'UTC' - INTERVAL '3 hours'")
        db.execute("INSERT INTO versions(package, version, released) VALUES "
                   "('foo', '0.2', CURRENT_TIMESTAMP AT TIME ZONE 'UTC')")
    assert db_intf.get_build_queue(new_project_delay=delay) == {
        'cp34m': [('foo', '0.1'), ('foo', '0.2')]}


def test_get_build_queue_new_release(db, db_intf, with_package_version):
    with db.begin():
        db.execute("INSERT INTO versions(package, version, released) VALUES "
                   "('foo', '0.2', "
                   "CURRENT_TIMESTAMP AT TIME ZONE 'UTC' - INTERVAL '1 hour')")
    assert db_intf.get_build_queue(new_release_delay=timedelta(hours=2)) == {
        'cp34m': [('foo', '0.1')]}
    assert db_intf.get_build_queue(
        new_release_delay=timedelta(minutes=30)) == {
        'cp34m': [('foo', '0.1'), ('foo', '0.2')]}


def test_get_build_queue_source_added(db, db_intf, with_package_version):
    # Adding a source distribution to an old binary only version restarts the
    # release delay
    delay = timedelta(hours=2)
    db_intf.skip_package_version('foo', '0.1', 'binary only')
    assert db_intf.get_build_queue(new_release_delay=delay) == {}
    db_intf.skip_package_version('foo', '0.1', '')
    assert db_intf.get_build_queue(new_release_delay=delay) == {}
    assert db_intf.get_build_queue() == {'cp34m': [('foo', '0.1')]}
    with db.begin():
        db.execute("UPDATE versions "
                   "SET source_added = source_added - INTERVAL '3 hours'")
    assert db_intf.get_build_queue(new_release_delay=delay) == {
        'cp34m': [('foo', '0.1')]}


def test_get_build_queue_unskip_other_reason(db_intf, with_package_version):
    # Lifting any other skip doesn't
    db_intf.skip_package_version('foo', '0.1', 'broken')
    db_intf.skip_package_version('foo', '0.1', '')
    assert db_intf.get_build_queue(new_release_delay=timedelta(hours=2)) == {
        'cp34m': [('foo', '0.1')]}


def test_get_build_queue_binary_only_counts(db, db_intf, with_package_version):
    # A skipped version isn't built, but still shows how old the project is
    # (0.2 is a minute old because db_intf's first query runs in a transaction,
    # and so at a CURRENT_TIMESTAMP, from before it's inserted)
    with db.begin():
        db.execute("UPDATE versions SET skip = 'binary only'")
        db.execute("INSERT INTO versions(package, version, released) VALUES "
                   "('foo', '0.2', "
                   "CURRENT_TIMESTAMP AT TIME ZONE 'UTC' - INTERVAL '1 minute')")
    assert db_intf.get_build_queue(new_project_delay=timedelta(hours=2)) == {
        'cp34m': [('foo', '0.2')]}


def test_get_statistics(db_intf, with_files):
    expected = {
        'packages_built': 1,
        'builds_last_hour': {'cp34m': 0, 'cp35m': 0},
        'builds_time': timedelta(minutes=5),
        'files_count': 2,
        'builds_size': 123456,
        'new_last_hour': 0,
        'downloads_last_hour': 0,
        'downloads_last_month': 0,
    }
    assert db_intf.get_statistics() == expected


@pytest.mark.xfail(reason="downloads_recent view needs fixing")
def test_get_downloads_recent(db_intf, with_downloads):
    assert db_intf.get_downloads_recent() == {'foo': 0}


def test_get_package_files(db_intf, with_files):
    assert db_intf.get_package_files('foo') == {
        s.filename: s.filehash
        for s in with_files
    }


def test_get_version_files(db_intf, with_files):
    assert db_intf.get_version_files('foo', '0.1') == {
        s.filename for s in with_files
    }


def test_get_package_skip(db_intf, with_package):
    assert db_intf.get_package_skip('foo') == ''
    db_intf.skip_package('foo', 'quarantined on PyPI')
    assert db_intf.get_package_skip('foo') == 'quarantined on PyPI'
    assert db_intf.get_package_skip('bar') is None


def test_get_version_skip(db_intf, with_package_version):
    assert db_intf.get_version_skip('foo', '0.1') == ''


def test_get_project_data(db_intf, with_files, project_data):
    assert db_intf.get_project_data('foo') == project_data


@pytest.fixture()
def abi_db(db, with_schema):
    # The current set of ABIs: cp39 is no longer built, but its builds remain
    with db.begin():
        db.execute(
            "INSERT INTO build_abis (abi_tag, skip) VALUES "
            "('cp27mu', 'eol'), ('cp39', 'eol'), ('cp311', ''), ('cp313', '')")
        db.execute("INSERT INTO packages (package) VALUES ('foo')")
    return db


def add_version(db, version, skip=''):
    with db.begin():
        db.execute(
            "INSERT INTO versions (package, version, skip) "
            "VALUES ('foo', %s, %s)", (version, skip))


def add_build(db, version, abi_tag, status=True, file_abi=None):
    with db.begin():
        build_id = db.execute(
            "INSERT INTO builds "
            "(package, version, built_by, duration, status, abi_tag) "
            "VALUES ('foo', %s, 1, INTERVAL '1 minute', %s, %s) "
            "RETURNING build_id", (version, status, abi_tag)).scalar()
        if file_abi is not None:
            platform = 'any' if file_abi == 'none' else 'linux_armv7l'
            py_tag = {
                'none': 'py2.py3' if abi_tag == 'cp27mu' else 'py3',
                'abi3': 'cp311',
            }.get(file_abi, abi_tag)
            filename = 'foo-{v}-{py}-{abi}-{plat}.whl'.format(
                v=version, py=py_tag, abi=file_abi, plat=platform)
            db.execute(
                "INSERT INTO files (filename, build_id, filesize, filehash, "
                "package_tag, package_version_tag, py_version_tag, abi_tag, "
                "platform_tag) VALUES (%s, %s, 1, %s, 'foo', %s, %s, %s, %s)",
                (filename, build_id, '0' * 64, version, py_tag, file_abi,
                 platform))
    return build_id


def abi_statuses(db_intf, version):
    return {
        abi: data['status']
        for abi, data in
        db_intf.get_project_data('foo')['releases'][version]['abis'].items()
    }


def test_build_abis_minor(db_intf, abi_db):
    assert dict(list(abi_db.execute(
        "SELECT abi_tag, minor FROM build_abis"))) == {
            'cp27mu': None, 'cp39': 9, 'cp311': 11, 'cp313': 13}


def test_get_build_abi_info(db_intf, abi_db):
    with abi_db.begin():
        abi_db.execute(
            "UPDATE build_abis SET debian = 'Bookworm' "
            "WHERE abi_tag = 'cp311'")
    # In order of Python version; Python 2 (no minor version) last
    assert db_intf.get_build_abi_info() == [
        ('cp39', None, 9, 'eol'),
        ('cp311', 'Bookworm', 11, ''),
        ('cp313', None, 13, ''),
        ('cp27mu', None, None, 'eol'),
    ]


def test_project_data_none_wheel_from_older_abi(db_intf, abi_db):
    # A pure-Python wheel built on cp39 counts for later ABIs (as it does in
    # the build queue) rather than showing them as pending forever (#312)
    add_version(abi_db, '1.0')
    add_build(abi_db, '1.0', 'cp39', file_abi='none')
    assert abi_statuses(db_intf, '1.0') == {
        'cp311': 'success', 'cp313': 'success'}


def test_project_data_none_wheel_from_newer_abi(db_intf, abi_db):
    # The build queue counts a "none" wheel for every ABI, so it isn't
    # rebuilt for older ABIs; the page agrees
    add_version(abi_db, '1.0')
    add_build(abi_db, '1.0', 'cp313', file_abi='none')
    assert abi_statuses(db_intf, '1.0') == {
        'cp311': 'success', 'cp313': 'success'}


def test_project_data_python2_builds(db_intf, abi_db):
    # cp27mu has no minor version; its builds only count for Python 3 ABIs
    # through "none" wheels, as in the build queue
    add_version(abi_db, '1.0')
    add_build(abi_db, '1.0', 'cp27mu', file_abi='none')
    assert abi_statuses(db_intf, '1.0') == {
        'cp311': 'success', 'cp313': 'success'}
    add_version(abi_db, '2.0')
    add_build(abi_db, '2.0', 'cp27mu', file_abi='cp27mu')
    assert abi_statuses(db_intf, '2.0') == {
        'cp311': 'pending', 'cp313': 'pending'}


def test_project_data_failure_for_other_abi(db_intf, abi_db):
    # A failed build for one ABI leaves the other pending, rather than
    # missing from the output (#312)
    add_version(abi_db, '1.0')
    add_build(abi_db, '1.0', 'cp311', status=False)
    assert abi_statuses(db_intf, '1.0') == {
        'cp311': 'fail', 'cp313': 'pending'}


def test_project_data_compiled_wheel_for_other_abi(db_intf, abi_db):
    add_version(abi_db, '1.0')
    add_build(abi_db, '1.0', 'cp311', file_abi='cp311')
    assert abi_statuses(db_intf, '1.0') == {
        'cp311': 'success', 'cp313': 'pending'}


def test_project_data_abi3_wheel(db_intf, abi_db):
    # An abi3 wheel works on the same and later Python versions only
    add_version(abi_db, '1.0')
    add_build(abi_db, '1.0', 'cp313', file_abi='abi3')
    assert abi_statuses(db_intf, '1.0') == {
        'cp311': 'pending', 'cp313': 'success'}
    add_version(abi_db, '2.0')
    add_build(abi_db, '2.0', 'cp311', file_abi='abi3')
    assert abi_statuses(db_intf, '2.0') == {
        'cp311': 'success', 'cp313': 'success'}


def test_project_data_superseded_build(db_intf, abi_db):
    # A later build of the same pure-Python wheel takes over its file row,
    # leaving the earlier build with no files; the ABI still shows success
    add_version(abi_db, '1.0')
    add_build(abi_db, '1.0', 'cp311')
    add_build(abi_db, '1.0', 'cp313', file_abi='none')
    assert abi_statuses(db_intf, '1.0') == {
        'cp311': 'success', 'cp313': 'success'}


def test_project_data_skipped_version(db_intf, abi_db):
    add_version(abi_db, '1.0', skip='binary only')
    assert abi_statuses(db_intf, '1.0') == {
        'cp311': 'skip', 'cp313': 'skip'}


def test_delete_build(db_intf, db, with_files, build_state_hacked):
    assert db.execute(
        "SELECT COUNT(*) FROM builds").first() == (1,)
    assert db.execute(
        "SELECT COUNT(*) FROM files").first() == (len(build_state_hacked.files),)
    db_intf.delete_build('foo', '0.1')
    assert db.execute(
        "SELECT COUNT(*) FROM builds").first() == (0,)
    assert db.execute(
        "SELECT COUNT(*) FROM files").first() == (0,)


def test_store_rewrites_pending(db_intf, db, with_package):
    state = [
        RewritePendingRow('foo', datetime(2001, 1, 1, 12, 34, 56, tzinfo=UTC), 'PROJECT'),
    ]
    assert db.execute(
        "SELECT COUNT(*) FROM rewrites_pending").first() == (0,)
    db_intf.save_rewrites_pending(state)
    assert db.execute(
        "SELECT COUNT(*) FROM rewrites_pending").first() == (1,)
    assert db_intf.load_rewrites_pending() == state


def test_delete_rewrites_pending(db_intf, db, with_package):
    state = [
        RewritePendingRow('foo', datetime(2001, 1, 1, 12, 34, 56, tzinfo=UTC), 'PROJECT'),
        RewritePendingRow('bar', datetime(2001, 1, 1, 12, 35, 0, tzinfo=UTC), 'BOTH'),
        RewritePendingRow('baz', datetime(2001, 1, 1, 12, 36, 0, tzinfo=UTC), 'PROJECT'),
    ]
    db_intf.save_rewrites_pending(state)
    # Packages not in the table are ignored
    db_intf.delete_rewrites_pending(['foo', 'baz', 'quux'])
    assert db_intf.load_rewrites_pending() == state[1:2]
    db_intf.delete_rewrites_pending([])
    assert db_intf.load_rewrites_pending() == state[1:2]


def test_store_rewrites_pending_session_timezone(db_intf, db, with_package):
    # The timestamps must survive the round trip whatever the database
    # session's timezone; added_at is a TIMESTAMP (without time zone) holding
    # UTC, and an hour's error delays the rewrites by an hour on restart
    # (#283)
    with db_intf._conn.begin():
        db_intf._conn.execute("SET TIME ZONE 'Europe/London'")
    state = [
        RewritePendingRow('foo', datetime(2001, 7, 1, 12, 34, 56, tzinfo=UTC), 'BOTH'),
    ]
    db_intf.save_rewrites_pending(state)
    assert db.execute(
        "SELECT added_at FROM rewrites_pending").first() == (
            datetime(2001, 7, 1, 12, 34, 56),)
    assert db_intf.load_rewrites_pending() == state


def test_get_archive_candidates(db_intf, with_files):
    # with_files puts 2 files on a single build with no downloads, still at
    # the default location ('/simple'); both are candidates for archiving
    # under any positive threshold
    assert set(db_intf.get_archive_candidates(10)) == {
        ('foo', s.filename) for s in with_files
    }
    # A threshold of 0 downloads means "fewer than 0", which is impossible
    assert db_intf.get_archive_candidates(0) == []


def test_get_archive_candidates_excludes_other_locations(
        db_intf, db, with_files):
    with db.begin():
        db.execute(
            "UPDATE files SET location = %s WHERE filename = %s",
            const.ARCHIVE_LOCATION, with_files[0].filename)
    assert db_intf.get_archive_candidates(10) == [
        ('foo', with_files[1].filename)
    ]


def test_get_archive_candidates_excludes_deleted(db_intf, db, with_files):
    with db.begin():
        db.execute(
            "UPDATE files SET deleted_at = CURRENT_TIMESTAMP "
            "WHERE filename = %s", with_files[0].filename)
    assert db_intf.get_archive_candidates(10) == [
        ('foo', with_files[1].filename)
    ]


def test_get_archive_candidates_excludes_new_builds(db_intf, db, with_files):
    # A file built in the last month hasn't had a month to gather downloads,
    # so it isn't a candidate however few it's had
    with db.begin():
        db.execute(
            "UPDATE builds SET built_at = "
            "CURRENT_TIMESTAMP AT TIME ZONE 'UTC' - INTERVAL '1 day'")
    assert db_intf.get_archive_candidates(10) == []
    with db.begin():
        db.execute(
            "UPDATE builds SET built_at = "
            "CURRENT_TIMESTAMP AT TIME ZONE 'UTC' - INTERVAL '32 days'")
    assert set(db_intf.get_archive_candidates(10)) == {
        ('foo', s.filename) for s in with_files
    }


def test_get_unarchive_candidates(db_intf, db, with_files):
    with db.begin():
        db.execute(
            "UPDATE files SET location = %s", const.ARCHIVE_LOCATION)
        for filename in (s.filename for s in with_files):
            db.execute(
                "INSERT INTO downloads "
                "(filename, accessed_by, accessed_at) "
                "VALUES (%s, '123.4.5.6', CURRENT_TIMESTAMP)", filename)
    # Both files share a build, so both share the combined download count
    # (2 downloads, one per file)
    assert set(db_intf.get_unarchive_candidates(1)) == {
        ('foo', s.filename) for s in with_files
    }
    assert db_intf.get_unarchive_candidates(2) == []


def test_get_unarchive_candidates_excludes_master_location(
        db_intf, db, with_files):
    with db.begin():
        db.execute(
            "INSERT INTO downloads "
            "(filename, accessed_by, accessed_at) "
            "VALUES (%s, '123.4.5.6', CURRENT_TIMESTAMP)",
            with_files[0].filename)
    # Files are still at the default '/simple' location, so they're not
    # unarchive candidates regardless of download count
    assert db_intf.get_unarchive_candidates(0) == []


def test_set_files_location(db_intf, db, with_files):
    filenames = [s.filename for s in with_files]
    db_intf.set_files_location(filenames, const.ARCHIVE_LOCATION)
    assert set(db.execute(
        "SELECT location FROM files WHERE package_tag = 'foo'"
    )) == {(const.ARCHIVE_LOCATION,)}


def test_archive_candidates_timeout(db_intf, db, with_files):
    expected = set(db_intf.get_archive_candidates(10))
    assert set(db_intf.get_archive_candidates(
        10, timedelta(minutes=10))) == expected
    assert db_intf.get_unarchive_candidates(
        0, timedelta(minutes=10)) == []
    # The timeout is local to the query's transaction
    assert db_intf._conn.scalar("SHOW statement_timeout") == '0'


def test_get_initial_statistics_empty(db_intf, db, with_schema):
    assert db_intf.get_initial_statistics() == {'downloads_all': 0}
    assert list(db.execute("SELECT * FROM downloads_by_month")) == []


def test_get_initial_statistics(db_intf, db, with_schema):
    def add_download(accessed_at):
        with db.begin():
            db.execute(
                "INSERT INTO downloads (filename, accessed_by, accessed_at) "
                "VALUES ('foo-0.1-py3-none-any.whl', '192.168.0.1', "
                + accessed_at + ")")
    add_download("'2025-01-15 12:00:00'")
    add_download("'2025-01-31 23:59:59'")
    add_download("'2025-03-01 00:00:00'")
    add_download("CURRENT_TIMESTAMP AT TIME ZONE 'UTC'")

    assert db_intf.get_initial_statistics() == {'downloads_all': 4}
    # Complete months are stored (months with no downloads aren't); the
    # current month isn't
    stored = dict(list(db.execute(
        "SELECT month, total FROM downloads_by_month")))
    assert stored[date(2025, 1, 1)] == 2
    assert stored[date(2025, 3, 1)] == 1
    assert date(2025, 2, 1) not in stored
    assert sum(stored.values()) == 3

    # Subsequent calls use the stored totals rather than re-counting them,
    # and pick up new downloads in the current month
    add_download("CURRENT_TIMESTAMP AT TIME ZONE 'UTC'")
    assert db_intf.get_initial_statistics() == {'downloads_all': 5}
    assert dict(list(db.execute(
        "SELECT month, total FROM downloads_by_month"))) == stored
    with db.begin():
        db.execute(
            "UPDATE downloads_by_month SET total = 100 "
            "WHERE month = '2025-01-01'")
    assert db_intf.get_initial_statistics() == {'downloads_all': 103}


def _insert_file(db, build_id, filename, deleted=False):
    package_tag, version_tag, *_, py_tag, abi_tag, platform_tag = (
        filename[:-len('.whl')].split('-'))
    db.execute(
        "INSERT INTO files "
        "(filename, build_id, filesize, filehash, package_tag, "
        "package_version_tag, py_version_tag, abi_tag, platform_tag, "
        "deleted_at) "
        "VALUES (%s, %s, 123, %s, %s, %s, %s, %s, %s, %s)",
        filename, build_id, '0' * 64, package_tag, version_tag, py_tag,
        abi_tag, platform_tag,
        datetime(2026, 1, 1) if deleted else None)


def test_get_mistagged_files_none(db_intf, with_files):
    assert db_intf.get_mistagged_files() == []


def test_get_mistagged_files(db_intf, db, with_files):
    with db.begin():
        build_id = db.execute(
            "SELECT build_id FROM files WHERE filename = %s",
            with_files[0].filename).scalar()
        for filename in [
            # Fine: canonicalizes to the build's package
            'Foo-0.1-py3-none-any.whl',
            # Bad platforms
            'foo-0.1-cp34-cp34m-manylinux_2_36_armv7l.whl',
            'foo-0.1-cp34-cp34m-win_amd64.whl',
            # Bad package tag
            'opengles-0.1-py3-none-any.whl',
            # Version tag differs (callers must compare properly)
            'foo-0.1.0-py2-none-any.whl',
            # Malformed python / ABI tags
            'foo-0.1-py3  #universal=1-none-any.whl',
            'foo-0.1-py35, py36-none-any.whl',
            'foo-0.1-py3-no ne-any.whl',
            # Well-formed but bad ABI tags
            'foo-0.1-py3-py3-linux_armv7l.whl',
            # Fine ABI tags
            'foo-0.1-cp34-abi3-linux_armv7l.whl',
            'foo-0.1-cp311-cp311-linux_armv6l.whl',
        ]:
            _insert_file(db, build_id, filename)
        # Deleted files are excluded
        _insert_file(db, build_id, 'foo-0.1-cp34-cp34m-linux_arm.whl',
                     deleted=True)
    rows = db_intf.get_mistagged_files()
    assert {row.filename for row in rows} == {
        'foo-0.1-cp34-cp34m-manylinux_2_36_armv7l.whl',
        'foo-0.1-cp34-cp34m-win_amd64.whl',
        'foo-0.1.0-py2-none-any.whl',
        'opengles-0.1-py3-none-any.whl',
        'foo-0.1-py3  #universal=1-none-any.whl',
        'foo-0.1-py35, py36-none-any.whl',
        'foo-0.1-py3-no ne-any.whl',
        'foo-0.1-py3-py3-linux_armv7l.whl',
    }
    row, = [r for r in rows if r.platform_tag == 'manylinux_2_36_armv7l']
    assert row.build_id == build_id
    assert row.package == 'foo'
    assert row.version == '0.1'
    assert row.build_abi_tag == 'cp34m'
    assert row.duration == timedelta(seconds=300)
    assert row.package_tag == 'foo'
    assert row.package_version_tag == '0.1'
    assert row.py_version_tag == 'cp34'
    assert row.abi_tag == 'cp34m'
    assert row.platform_tag == 'manylinux_2_36_armv7l'
    assert row.location == '/simple'
    assert db_intf.get_mistagged_files('foo') == rows
    assert db_intf.get_mistagged_files('bar') == []


def test_mark_file_deleted(db_intf, db, with_files):
    db_intf.mark_file_deleted(with_files[0].filename)
    with db.begin():
        rows = {
            row.filename: row.deleted_at
            for row in db.execute("SELECT filename, deleted_at FROM files")
        }
    assert rows[with_files[0].filename] is not None
    assert rows[with_files[1].filename] is None


def test_test_file_exists(db_intf, db, with_files):
    assert db_intf.test_file_exists(with_files[0].filename)
    assert not db_intf.test_file_exists('foo-0.1-py3-none-any.whl')
    db_intf.mark_file_deleted(with_files[0].filename)
    # Deleted files still exist as far as the primary key is concerned
    assert db_intf.test_file_exists(with_files[0].filename)


def test_test_file_live(db_intf, db, with_files):
    assert db_intf.test_file_live(with_files[0].filename)
    assert not db_intf.test_file_live('foo-0.1-py3-none-any.whl')
    db_intf.mark_file_deleted(with_files[0].filename)
    assert not db_intf.test_file_live(with_files[0].filename)


def test_get_file_dependencies(db_intf, with_files):
    assert db_intf.get_file_dependencies(with_files[0].filename) == {
        'apt': ['libc6'], 'pip': ['bar']}
    assert db_intf.get_file_dependencies('foo-0.1-py3-none-any.whl') == {}
