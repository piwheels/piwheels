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


import hashlib
import logging
from queue import Queue
from pathlib import Path
from unittest import mock
from threading import Thread
from time import sleep

import pytest

from conftest import find_messages, WHEEL_METADATA_CONTENT
from piwheels import __version__
from piwheels import const, protocols, transport
from piwheels.audit.audit_packages import (
    main, check_package_index, check_project_pages, check_wheel_metadata_file,
    request_rewrites, MAX_TIMEOUTS)


@pytest.fixture()
def output(tmpdir):
    return Path(str(tmpdir))


@pytest.fixture()
def simple(output):
    (output / 'simple').mkdir()
    return output / 'simple'


@pytest.fixture()
def missing(simple):
    return simple / 'missing.txt'


@pytest.fixture()
def extra(simple):
    return simple / 'extra.txt'


@pytest.fixture()
def broken(simple):
    return simple / 'broken.txt'


def test_help(capsys):
    with pytest.raises(SystemExit):
        main(['--help'])
    out, err = capsys.readouterr()
    assert out.startswith('usage:')
    assert '--extra-file' in out
    assert '--missing-file' in out


def test_version(capsys):
    with pytest.raises(SystemExit):
        main(['--version'])
    out, err = capsys.readouterr()
    assert out.strip() == __version__


# def test_index_parser():
#     data = """\
# <html><body>
# <a name="start"></a>
# <a href="foo-0.1-py3-none-any.whl#sha256=abcdefghijkl">foo-0.1-py3-none-any.whl</a>
# <a class="yanked" href="foo-0.2-py3-none-any.whl#sha256=abcdefghijkl">foo-0.2-py3-none-any.whl</a>
# <a href="foo-0.2.1-py3-none-any.whl#sha256=abcdefghijkl">foo-0.2.1-py3-none-any.whl</a>
# <a class="prerelease" href="foo-0.3b-py3-none-any.whl#sha256=abcdefghijkl">foo-0.3b-py3-none-any.whl</a>
# <a href="foo-0.3-py3-none-any.whl#sha256=abcdefghijkl">foo-0.3-py3-none-any.whl</a>
# <a href="foo-0.4-py3-none-any.whl#sha256=abcdefghijkl">foo-0.4-py3-none-any.whl</a>
# <a name="end"></a>
# </body></html>"""
#     queue = Queue()
#     parser = IndexParser(queue)
#     for i in range(0, len(data), 16):
#         # Deliberately feed in chunks to make sure the parser handles this
#         # correctly
#         parser.feed(data[i:i + 16])
#     assert queue.get(block=False) == (
#         'foo-0.1-py3-none-any.whl#sha256=abcdefghijkl', 'foo-0.1-py3-none-any.whl')
#     assert queue.get(block=False) == (
#         'foo-0.2-py3-none-any.whl#sha256=abcdefghijkl', 'foo-0.2-py3-none-any.whl')
#     assert queue.get(block=False) == (
#         'foo-0.2.1-py3-none-any.whl#sha256=abcdefghijkl', 'foo-0.2.1-py3-none-any.whl')
#     assert queue.get(block=False) == (
#         'foo-0.3b-py3-none-any.whl#sha256=abcdefghijkl', 'foo-0.3b-py3-none-any.whl')
#     assert queue.get(block=False) == (
#         'foo-0.3-py3-none-any.whl#sha256=abcdefghijkl', 'foo-0.3-py3-none-any.whl')
#     assert queue.get(block=False) == (
#         'foo-0.4-py3-none-any.whl#sha256=abcdefghijkl', 'foo-0.4-py3-none-any.whl')


# def test_missing_simple_index(output, simple, caplog, missing, extra):
#     main(['-o', str(output), '-m', str(missing), '-e', str(extra)])
#     assert len(list(find_messages(caplog.records, levelname='ERROR'))) == 1
#     assert missing.read_text() == str(simple / 'index.html') + '\n'
#     assert extra.read_text() == ''


# def test_missing_package_dir(output, simple, caplog, missing, extra):
#     (simple / 'index.html').write_text("""\
# <html>
# <body>
# <a href="foo">foo</a>
# </body>
# </html>""")
#     package_dir = simple / 'foo'
#     main(['-o', str(output), '-m', str(missing), '-e', str(extra)])
#     assert len(list(find_messages(caplog.records, levelname='ERROR'))) == 1
#     assert missing.read_text() == str(package_dir) + '\n'
#     assert extra.read_text() == ''


# def test_missing_package_index(output, simple, caplog, missing, extra):
#     (simple / 'index.html').write_text("""\
# <html>
# <body>
# <a href="foo">foo</a>
# </body>
# </html>""")
#     package_dir = simple / 'foo'
#     package_dir.mkdir()
#     main(['-o', str(output), '-m', str(missing), '-e', str(extra)])
#     assert len(list(find_messages(caplog.records, levelname='ERROR'))) == 1
#     assert missing.read_text() == str(package_dir / 'index.html') + '\n'
#     assert extra.read_text() == ''


# def test_missing_wheel_file(output, simple, caplog, missing, extra):
#     (simple / 'index.html').write_text("""\
# <html>
# <body>
# <a href="foo">foo</a>
# </body>
# </html>""")
#     package_dir = simple / 'foo'
#     package_dir.mkdir()
#     (package_dir / 'index.html').write_text("""\
# <html>
# <body>
# <a href="foo-0.1-py3-none-any.whl#sha256=abcdefghijkl">foo-0.1-py3-none-any.whl</a>
# </body>
# </html>""")
#     main(['-o', str(output), '-m', str(missing), '-e', str(extra)])
#     assert len(list(find_messages(caplog.records, levelname='ERROR'))) == 1
#     assert missing.read_text() == str(package_dir / 'foo-0.1-py3-none-any.whl') + '\n'
#     assert extra.read_text() == ''


# def test_unchecked_wheel_file(output, simple, caplog, missing, extra):
#     (simple / 'index.html').write_text("""\
# <html>
# <body>
# <a href="foo">foo</a>
# </body>
# </html>""")
#     package_dir = simple / 'foo'
#     package_dir.mkdir()
#     (package_dir / 'index.html').write_text("""\
# <html>
# <body>
# <a href="foo-0.1-py3-none-any.whl#sha256=abcdefghijkl">foo-0.1-py3-none-any.whl</a>
# </body>
# </html>""")
#     (package_dir / 'foo-0.1-py3-none-any.whl').touch()
#     main(['-o', str(output), '-m', str(missing), '-e', str(extra)])
#     assert len(list(find_messages(caplog.records, levelname='ERROR'))) == 0
#     assert missing.read_text() == ''
#     assert extra.read_text() == ''


# def test_extraneous_wheel_file(output, simple, caplog, missing, extra):
#     (simple / 'index.html').write_text("""\
# <html>
# <body>
# <a href="foo">foo</a>
# </body>
# </html>""")
#     package_dir = simple / 'foo'
#     package_dir.mkdir()
#     (package_dir / 'index.html').write_text("""\
# <html>
# <body>
# <a href="foo-0.1-py3-none-any.whl#sha256=abcdefghijkl">foo-0.1-py3-none-any.whl</a>
# </body>
# </html>""")
#     (package_dir / 'foo-0.1-py3-none-any.whl').touch()
#     (package_dir / 'foo-0.2-py3-none-any.whl').touch()
#     main(['-o', str(output), '-m', str(missing), '-e', str(extra)])
#     assert len(list(find_messages(caplog.records, levelname='ERROR'))) == 1
#     assert missing.read_text() == ''
#     assert extra.read_text() == str(package_dir / 'foo-0.2-py3-none-any.whl') + '\n'


# def test_invalid_wheel_hash(output, simple, caplog, missing, extra, broken):
#     (simple / 'index.html').write_text("""\
# <html>
# <body>
# <a href="foo">foo</a>
# </body>
# </html>""")
#     package_dir = simple / 'foo'
#     package_dir.mkdir()
#     (package_dir / 'index.html').write_text("""\
# <html>
# <body>
# <a href="foo-0.1-py3-none-any.whl#sha512=0123456789abcdef">foo-0.1-py3-none-any.whl</a>
# </body>
# </html>""")
#     (package_dir / 'foo-0.1-py3-none-any.whl').touch()
#     main(['-o', str(output), '-m', str(missing), '-e', str(extra), '-b', str(broken)])
#     assert len(list(find_messages(caplog.records, levelname='ERROR'))) == 1
#     assert missing.read_text() == ''
#     assert extra.read_text() == ''
#     assert broken.read_text() == str(package_dir / 'foo-0.1-py3-none-any.whl') + '\n'


# def test_invalid_wheel_file(output, simple, caplog, missing, extra, broken):
#     (simple / 'index.html').write_text("""\
# <html>
# <body>
# <a href="foo">foo</a>
# </body>
# </html>""")
#     package_dir = simple / 'foo'
#     package_dir.mkdir()
#     (package_dir / 'index.html').write_text("""\
# <html>
# <body>
# <a href="foo-0.1-py3-none-any.whl#sha256=0123456789abcdef">foo-0.1-py3-none-any.whl</a>
# </body>
# </html>""")
#     (package_dir / 'foo-0.1-py3-none-any.whl').touch()
#     main(['-o', str(output), '-m', str(missing), '-e', str(extra), '-b', str(broken)])
#     assert len(list(find_messages(caplog.records, levelname='ERROR'))) == 1
#     assert missing.read_text() == ''
#     assert extra.read_text() == ''
#     assert broken.read_text() == str(package_dir / 'foo-0.1-py3-none-any.whl') + '\n'


# def test_good_wheel_file(output, simple, caplog, missing, extra, broken):
#     sha256 = hashlib.sha256()
#     (simple / 'index.html').write_text("""\
# <html>
# <body>
# <a href="foo">foo</a>
# </body>
# </html>""")
#     package_dir = simple / 'foo'
#     package_dir.mkdir()
#     (package_dir / 'foo-0.1-py3-none-any.whl').write_bytes(b'\x00' * 10000)
#     sha256.update(b'\x00' * 10000)
#     (package_dir / 'index.html').write_text("""\
# <html>
# <body>
# <a href="foo-0.1-py3-none-any.whl#sha256={hash}">foo-0.1-py3-none-any.whl</a>
# </body>
# </html>""".format(hash=sha256.hexdigest()))
#     main(['-o', str(output), '-m', str(missing), '-e', str(extra), '-b', str(broken)])
#     assert len(list(find_messages(caplog.records, levelname='ERROR'))) == 0
#     assert missing.read_text() == ''
#     assert extra.read_text() == ''
#     assert broken.read_text() == ''


def test_check_wheel_metadata_file_present(tmpdir):
    pkg_dir = Path(str(tmpdir)) / 'simple' / 'foo'
    pkg_dir.mkdir(parents=True)
    wheel = pkg_dir / 'foo-0.1-py3-none-any.whl'
    wheel.touch()
    metadata = wheel.with_suffix('.whl.metadata')
    metadata.touch()
    config = mock.Mock()
    result = check_wheel_metadata_file(config, wheel)
    assert result == metadata
    config.missing_file.write.assert_not_called()


def test_check_wheel_metadata_file_missing_reports(tmpdir, caplog):
    pkg_dir = Path(str(tmpdir)) / 'simple' / 'foo'
    pkg_dir.mkdir(parents=True)
    wheel = pkg_dir / 'foo-0.1-py3-none-any.whl'
    wheel.touch()
    config = mock.Mock()
    config.create_missing_metadata = False
    config.missing_file = None
    with caplog.at_level(logging.ERROR):
        result = check_wheel_metadata_file(config, wheel)
    assert result == wheel.with_suffix('.whl.metadata')
    assert not result.exists()
    assert 'missing' in caplog.text


def test_check_wheel_metadata_file_missing_creates(tmpdir, wheel_bytes):
    pkg_dir = Path(str(tmpdir)) / 'simple' / 'foo'
    pkg_dir.mkdir(parents=True)
    wheel = pkg_dir / 'foo-0.1-py3-none-any.whl'
    wheel.write_bytes(wheel_bytes)
    config = mock.Mock()
    config.create_missing_metadata = True
    result = check_wheel_metadata_file(config, wheel)
    assert result == wheel.with_suffix('.whl.metadata')
    assert result.exists()
    assert result.read_bytes() == WHEEL_METADATA_CONTENT


def audit_config(output, missing=None, **kwargs):
    config = mock.Mock(output_path=output, archive_dir=None,
                       missing_file=missing, extra_file=None,
                       broken_file=None, delete_extras=False, hashes=False,
                       create_missing_metadata=False, copy_missing=False,
                       ensure_project_symlinks=False)
    for key, value in kwargs.items():
        setattr(config, key, value)
    return config


def write_index(pkg_dir, *filenames):
    pkg_dir.mkdir(parents=True, exist_ok=True)
    (pkg_dir / 'index.html').write_text(''.join(
        '<a href="{f}#sha256=abc">{f}</a>\n'.format(f=f) for f in filenames))


def test_check_package_index_missing_dir(output, simple):
    # e.g. a new package whose pages haven't been written yet: reported, and
    # the audit carries on with the next package
    missing = mock.Mock()
    db = mock.Mock()
    assert check_package_index(audit_config(output, missing), 'foo', db)
    missing.write.assert_any_call(str(simple / 'foo'))
    db.get_package_aliases.assert_not_called()


def test_check_package_index_missing_index(output, simple):
    (simple / 'foo').mkdir()
    missing = mock.Mock()
    db = mock.Mock()
    assert check_package_index(audit_config(output, missing), 'foo', db)
    missing.write.assert_any_call(str(simple / 'foo' / 'index.html'))
    db.get_package_aliases.assert_not_called()


def test_check_package_index_good(output, simple):
    write_index(simple / 'foo', 'foo-0.1-py3-none-any.whl')
    (simple / 'foo' / 'foo-0.1-py3-none-any.whl').touch()
    (simple / 'foo' / 'foo-0.1-py3-none-any.whl.metadata').touch()
    db = mock.Mock()
    db.get_package_aliases.return_value = []
    assert not check_package_index(audit_config(output), 'foo', db)


def mock_db(**locations):
    db = mock.Mock()
    db.get_package_aliases.return_value = []
    db.get_project_data.return_value = {'releases': {'0.2': {'files': {
        filename: {'location': location}
        for filename, location in locations.items()
    }}}}
    return db


WHEEL = 'foo-0.2-py3-none-any.whl'


@pytest.fixture()
def archive(output):
    archive = output / 'archive'
    (archive / 'simple' / 'foo').mkdir(parents=True)
    return archive


def test_check_package_index_stale_keeps_extras(output, simple, archive):
    # The index links to a file on the master, but the database says it's
    # been moved to the archive (and the index wasn't rewritten): the
    # package needs rewriting, and the file on the archive mustn't be deleted
    # as an extra, as it's the one the index should link to
    write_index(simple / 'foo', WHEEL)
    archived = archive / 'simple' / 'foo' / WHEEL
    archived.touch()
    db = mock_db(**{WHEEL: const.ARCHIVE_LOCATION})
    config = audit_config(output, delete_extras=True, archive_dir=archive)
    assert check_package_index(config, 'foo', db)
    assert archived.exists()
    assert not (simple / 'foo' / WHEEL).exists()


def test_check_package_index_misplaced_reported(output, simple, archive):
    # The index and database agree the file's on the master, but it's on the
    # archive: rewriting won't help, and without --copy-missing it's only
    # reported (and not deleted as an extra)
    write_index(simple / 'foo', WHEEL)
    archived = archive / 'simple' / 'foo' / WHEEL
    archived.touch()
    db = mock_db(**{WHEEL: const.MASTER_LOCATION})
    config = audit_config(output, delete_extras=True, archive_dir=archive)
    assert not check_package_index(config, 'foo', db)
    assert archived.exists()
    assert not (simple / 'foo' / WHEEL).exists()


def test_check_package_index_misplaced_copied(output, simple, archive):
    write_index(simple / 'foo', WHEEL)
    archived = archive / 'simple' / 'foo' / WHEEL
    archived.write_bytes(b'wheel')
    archived.with_name(WHEEL + '.metadata').write_bytes(b'metadata')
    db = mock_db(**{WHEEL: const.MASTER_LOCATION})
    config = audit_config(output, archive_dir=archive, copy_missing=True)
    with mock.patch('piwheels.audit.audit_packages.archive_mounted',
                    return_value=True):
        assert not check_package_index(config, 'foo', db)
    assert (simple / 'foo' / WHEEL).read_bytes() == b'wheel'
    assert (simple / 'foo' / (WHEEL + '.metadata')).read_bytes() == b'metadata'
    # The archive's copy is left alone (it's reported as an extra)
    assert archived.exists()


def test_check_package_index_misplaced_unmounted(output, simple, archive):
    # Nothing's copied if the archive isn't mounted
    write_index(simple / 'foo', WHEEL)
    (archive / 'simple' / 'foo' / WHEEL).touch()
    db = mock_db(**{WHEEL: const.MASTER_LOCATION})
    config = audit_config(output, archive_dir=archive, copy_missing=True)
    with mock.patch('piwheels.audit.audit_packages.archive_mounted',
                    return_value=False):
        assert not check_package_index(config, 'foo', db)
    assert not (simple / 'foo' / WHEEL).exists()


def test_check_package_index_deletes_extras(output, simple):
    write_index(simple / 'foo')
    extra = simple / 'foo' / 'foo-0.1-py3-none-any.whl'
    extra.touch()
    db = mock.Mock()
    db.get_package_aliases.return_value = []
    config = audit_config(output, delete_extras=True)
    assert not check_package_index(config, 'foo', db)
    assert not extra.exists()


def test_check_project_pages(output):
    project_dir = output / 'project' / 'foo'
    missing = mock.Mock()
    config = audit_config(output, missing)
    assert check_project_pages(config, 'foo')
    missing.write.assert_any_call(str(project_dir / 'index.html'))
    missing.write.assert_any_call(str(project_dir / 'json' / 'index.json'))
    (project_dir / 'json').mkdir(parents=True)
    (project_dir / 'index.html').touch()
    (project_dir / 'json' / 'index.json').touch()
    assert not check_project_pages(config, 'foo')


@pytest.fixture()
def import_queue_name(tmpdir):
    return 'ipc://' + str(tmpdir.join('import-queue'))


@pytest.fixture()
def import_queue(mock_context, import_queue_name):
    # mock_context stops request_rewrites closing the shared context
    queue = mock_context.socket(transport.REP, protocol=protocols.mr_chase)
    queue.hwm = 1
    queue.bind(import_queue_name)
    yield queue
    queue.close()


def test_request_rewrites(output, import_queue, import_queue_name):
    config = audit_config(output, import_queue=import_queue_name, timeout=10)
    replies = [('DONE', 'REBUILD'), ('ERROR', 'unknown package bar')]
    received = []

    def master():
        for reply in replies:
            received.append(import_queue.recv_msg())
            import_queue.send_msg(*reply)

    thread = Thread(target=master, daemon=True)
    thread.start()
    request_rewrites(config, ['foo', 'bar'])
    thread.join(10)
    assert received == [('REBUILD', ['BOTH', 'foo']),
                        ('REBUILD', ['BOTH', 'bar'])]


def test_request_rewrites_no_master(output, mock_context,
                                    import_queue_name, caplog):
    # After MAX_TIMEOUTS requests in a row with no reply, the master is
    # assumed to be down; every package without a reply is listed
    config = audit_config(output, import_queue=import_queue_name, timeout=0.1)
    packages = ['foo', 'bar', 'baz', 'quux', 'xyzzy']
    with pytest.raises(RuntimeError,
                       match='rewrites of 5 of 5 packages may not have been'):
        request_rewrites(config, packages)
    no_reply = [r.getMessage() for r in caplog.records
                if r.getMessage().startswith('no reply')]
    assert len(no_reply) == MAX_TIMEOUTS
    for package in packages:
        assert any(r.getMessage() == 'rewrite of pages for %s may not have '
                   'been requested' % package for r in caplog.records)


def test_request_rewrites_slow_master(output, import_queue,
                                      import_queue_name, caplog):
    # A request that times out (e.g. while the master is busy writing other
    # pages) doesn't stop the rest being requested
    caplog.set_level(logging.INFO)
    config = audit_config(output, import_queue=import_queue_name, timeout=2)
    received = []

    def master():
        # bar's request times out after 2s; baz's is sent then, and replied
        # to once the master is free 1s later
        for delay in (0, 3, 0):
            received.append(import_queue.recv_msg())
            sleep(delay)
            import_queue.send_msg('DONE', 'REBUILD')

    thread = Thread(target=master, daemon=True)
    thread.start()
    with pytest.raises(RuntimeError,
                       match='rewrites of 1 of 3 packages may not have been'):
        request_rewrites(config, ['foo', 'bar', 'baz'])
    thread.join(10)
    assert received == [('REBUILD', ['BOTH', 'foo']),
                        ('REBUILD', ['BOTH', 'bar']),
                        ('REBUILD', ['BOTH', 'baz'])]
    assert any(r.getMessage() == 'rewrite of pages for bar may not have been '
               'requested' for r in caplog.records)
    assert any(r.getMessage() == 'requested rewrite of pages for baz'
               for r in caplog.records)


def test_check_package_index_no_archive_dir(output, simple, archive, caplog):
    # A package with nothing on the archive has no directory there; that's
    # not worth a warning
    write_index(simple / 'bar')
    config = audit_config(output, archive_dir=archive)
    with caplog.at_level(logging.WARNING):
        assert not check_package_index(config, 'bar', mock_db())
    assert 'could not access archive dir' not in caplog.text
