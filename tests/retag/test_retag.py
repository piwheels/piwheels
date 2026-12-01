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


import io
import zipfile
from pathlib import Path
from datetime import timedelta
from collections import namedtuple
from unittest import mock

import pytest

from piwheels import retag
from piwheels.retag import main, classify, find_problems, RETAG, REMOVE


Row = namedtuple('Row', (
    'build_id', 'package', 'version', 'build_abi_tag', 'duration',
    'filename', 'package_tag', 'package_version_tag', 'py_version_tag',
    'abi_tag', 'platform_tag', 'location'))


def make_row(filename, package='foo', version='0.1', build_id=1,
             location='/simple'):
    parts = filename[:-4].split('-')
    return Row(build_id, package, version, 'cp311', timedelta(minutes=1),
               filename, parts[0], parts[1], parts[-3], parts[-2], parts[-1],
               location)


def make_wheel(name='foo', version='0.1', tag='cp311-cp311-linux_armv7l'):
    dist_info = '{}-{}.dist-info'.format(name, version)
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, 'w') as arc:
        arc.writestr('foo/__init__.py', b'')
        arc.writestr(dist_info + '/METADATA',
                     'Metadata-Version: 2.1\nName: {}\nVersion: {}\n\n'.format(
                         name, version))
        arc.writestr(dist_info + '/WHEEL',
                     'Wheel-Version: 1.0\nTag: {}\n'.format(tag))
        arc.writestr(dist_info + '/RECORD', '')
    return archive.getvalue()


@pytest.fixture()
def output_path(tmpdir):
    return Path(str(tmpdir.mkdir('www')))


def put_file(simple_root, package, filename, data=None):
    pkg_dir = simple_root / 'simple' / package
    pkg_dir.mkdir(parents=True, exist_ok=True)
    if data is None:
        parts = filename[:-4].split('-')
        data = make_wheel(name=parts[0], version=parts[1],
                          tag='-'.join(parts[-3:]))
    (pkg_dir / filename).write_bytes(data)


@pytest.fixture()
def db():
    with mock.patch('piwheels.retag.Database') as db_cls:
        db = db_cls.return_value
        db.get_mistagged_files.return_value = []
        db.test_file_exists.return_value = False
        db.test_file_live.return_value = False
        db.get_file_dependencies.return_value = {}
        yield db


@pytest.fixture()
def do_import():
    with mock.patch('piwheels.retag.do_import') as m:
        yield m


@pytest.fixture()
def do_rebuild():
    with mock.patch('piwheels.retag.do_rebuild') as m:
        yield m


@pytest.mark.parametrize('filename, package, version, expected', [
    ('foo-0.1-py3-none-any.whl', 'foo', '0.1', None),
    ('foo-0.1-cp311-cp311-linux_armv7l.whl', 'foo', '0.1', None),
    ('foo-1.0-py3-none-any.whl', 'foo', '1.0.0', None),
    ('foo-0.1-cp311-cp311-manylinux_2_36_armv7l.whl', 'foo', '0.1', RETAG),
    ('foo-0.1-cp311-cp311-manylinux2014_armv7l.whl', 'foo', '0.1', RETAG),
    ('foo-0.1-cp311-cp311-manylinux_2_17_armv7l.manylinux2014_armv7l.whl',
     'foo', '0.1', RETAG),
    ('foo-0.1-cp311-cp311-manylinux_2_36_armv8l.whl', 'foo', '0.1', REMOVE),
    ('foo-0.1-cp311-cp311-manylinux2014_x86_64.whl', 'foo', '0.1', REMOVE),
    ('foo-0.1-cp311-cp311-linux_arm.whl', 'foo', '0.1', REMOVE),
    ('opengles-0.0.1-py3-none-any.whl', 'opengl', '0.0.1', REMOVE),
    ('foo-0.2-py3-none-any.whl', 'foo', '0.1', REMOVE),
    # Retaggable platform, but wrong package: remove, don't retag
    ('bar-0.1-cp311-cp311-manylinux_2_36_armv7l.whl', 'foo', '0.1', REMOVE),
    # Malformed python tags (https://github.com/piwheels/piwheels/issues/383)
    ('playground_data-0.5.6-py3  #universal=1-none-any.whl',
     'playground-data', '0.5.6', REMOVE),
    ('pgawedge-0.0.7-py35, py36-none-any.whl', 'pgawedge', '0.0.7', REMOVE),
    ('thunes-0.22-= py37-none-any.whl', 'thunes', '0.22', REMOVE),
    ('foo-0.1-py35, py36-none-manylinux_2_36_armv7l.whl', 'foo', '0.1',
     REMOVE),
    # Bad ABI tags: retaggable platform, but retagging wouldn't help
    ('reliq-0.0.43-py3-py3-manylinux2014_armv7l.whl', 'reliq', '0.0.43',
     REMOVE),
    ('fiftyone_db-1.3.0-py3-none-linux-armv7l.whl', 'fiftyone-db', '1.3.0',
     REMOVE),
    ('foo-0.1-cp311-abi3-manylinux_2_36_armv7l.whl', 'foo', '0.1', RETAG),
    ('foo-0.1-cp37-cp37m-linux_armv7l.whl', 'foo', '0.1', None),
])
def test_classify(filename, package, version, expected):
    result = classify(make_row(filename, package, version))
    if expected is None:
        assert result is None
    else:
        action, reason = result
        assert action == expected
        assert filename in reason


def test_find_problems(db):
    db.get_mistagged_files.return_value = [
        make_row('foo-1.0-py3-none-any.whl', version='1.0.0'),
        make_row('foo-0.1-cp311-cp311-manylinux_2_36_armv7l.whl'),
        make_row('foo-0.1-cp311-cp311-win_amd64.whl'),
    ]
    problems = find_problems(db, 'foo')
    db.get_mistagged_files.assert_called_once_with('foo')
    assert [(p.action, p.filename) for p in problems] == [
        (RETAG, 'foo-0.1-cp311-cp311-manylinux_2_36_armv7l.whl'),
        (REMOVE, 'foo-0.1-cp311-cp311-win_amd64.whl'),
    ]


def test_report_only(db, do_import, do_rebuild, output_path, capsys):
    db.get_mistagged_files.return_value = [
        make_row('foo-0.1-cp311-cp311-manylinux_2_36_armv7l.whl'),
        make_row('opengles-0.0.1-py3-none-any.whl', package='opengl',
                 version='0.0.1', build_id=2),
    ]
    assert main(['-o', str(output_path)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith(
        'retag\tfoo\t0.1\tfoo-0.1-cp311-cp311-manylinux_2_36_armv7l.whl\t')
    assert out[1].startswith(
        'remove\topengl\t0.0.1\topengles-0.0.1-py3-none-any.whl\t')
    assert not do_import.called
    assert not do_rebuild.called
    assert not db.mark_file_deleted.called


def test_user_aborts(db, do_import, output_path):
    db.get_mistagged_files.return_value = [
        make_row('foo-0.1-cp311-cp311-manylinux_2_36_armv7l.whl')]
    with mock.patch('piwheels.terminal.yes_no_prompt', return_value=False):
        assert main(['--retag', '-o', str(output_path)]) == 2
    assert not do_import.called
    assert not db.mark_file_deleted.called


def test_retag(db, do_import, do_rebuild, output_path):
    old = 'foo-0.1-cp311-cp311-manylinux_2_36_armv7l.whl'
    put_file(output_path, 'foo', old)
    db.get_mistagged_files.return_value = [make_row(old)]
    db.get_file_dependencies.return_value = {
        'apt': ['libc6'], '': ['/opt/lib/libbar.so']}
    assert main(['--retag', '--yes', '-o', str(output_path)]) == 0
    assert do_import.call_count == 1
    config, wheels, state = do_import.call_args[0]
    assert [w.filename for w in wheels] == [
        'foo-0.1-cp311-cp311-linux_armv7l.whl']
    assert state.package == 'foo'
    assert state.version == '0.1'
    assert state.abi_tag == 'cp311'
    assert state.duration == timedelta(minutes=1)
    assert old in state.output
    assert list(state.files) == ['foo-0.1-cp311-cp311-linux_armv7l.whl']
    f = state.files['foo-0.1-cp311-cp311-linux_armv7l.whl']
    assert f.platform_tag == 'linux_armv7l'
    assert f.dependencies['apt'] == ['libc6']
    assert f.dependencies[''] == ['/opt/lib/libbar.so']
    db.mark_file_deleted.assert_called_once_with(old)
    assert do_rebuild.call_count == 1
    rebuild_config = do_rebuild.call_args[0][0]
    assert rebuild_config.part == 'BOTH'
    assert rebuild_config.package == 'foo'
    # The original on disk is left alone (piw-audit-packages deletes it)
    assert (output_path / 'simple' / 'foo' / old).exists()


def test_retag_groups_builds(db, do_import, do_rebuild, output_path):
    files = [
        ('foo-0.1-cp311-cp311-manylinux_2_36_armv7l.whl', 1),
        ('foo-0.1-cp313-cp313-manylinux_2_41_armv7l.whl', 2),
        ('foo-0.2-cp311-cp311-manylinux_2_36_armv7l.whl', 3),
    ]
    rows = []
    for filename, build_id in files:
        put_file(output_path, 'foo', filename)
        rows.append(make_row(filename, version=filename.split('-')[1],
                             build_id=build_id))
    db.get_mistagged_files.return_value = rows
    assert main(['--retag', '--yes', '-o', str(output_path)]) == 0
    assert do_import.call_count == 3
    assert db.mark_file_deleted.call_count == 3
    # One page rebuild per package, not per build
    assert do_rebuild.call_count == 1


def test_retag_limit(db, do_import, do_rebuild, output_path):
    rows = []
    for build_id, filename in enumerate([
            'foo-0.1-cp311-cp311-manylinux_2_36_armv7l.whl',
            'foo-0.2-cp311-cp311-manylinux_2_36_armv7l.whl']):
        put_file(output_path, 'foo', filename)
        rows.append(make_row(filename, version=filename.split('-')[1],
                             build_id=build_id))
    db.get_mistagged_files.return_value = rows
    assert main(['--retag', '--yes', '--limit', '1',
                 '-o', str(output_path)]) == 0
    assert do_import.call_count == 1
    assert do_rebuild.call_count == 1


def test_retag_missing_file(db, do_import, do_rebuild, output_path):
    db.get_mistagged_files.return_value = [
        make_row('foo-0.1-cp311-cp311-manylinux_2_36_armv7l.whl')]
    assert main(['--retag', '--yes', '-o', str(output_path)]) == 0
    assert not do_import.called
    assert not db.mark_file_deleted.called
    assert not do_rebuild.called


def test_retag_archived(db, do_import, do_rebuild, output_path, tmpdir):
    old = 'foo-0.1-cp311-cp311-manylinux_2_36_armv7l.whl'
    archive = Path(str(tmpdir.mkdir('archive')))
    put_file(archive, 'foo', old)
    db.get_mistagged_files.return_value = [
        make_row(old, location='https://archive1.piwheels.org/simple')]
    # Without --archive-dir it's skipped
    assert main(['--retag', '--yes', '-o', str(output_path)]) == 0
    assert not do_import.called
    # With it, it's retagged
    assert main(['--retag', '--yes', '-o', str(output_path),
                 '--archive-dir', str(archive)]) == 0
    assert do_import.call_count == 1
    db.mark_file_deleted.assert_called_once_with(old)


def test_retag_target_exists(db, do_import, do_rebuild, output_path):
    old = 'foo-0.1-cp311-cp311-manylinux_2_36_armv7l.whl'
    put_file(output_path, 'foo', old)
    db.get_mistagged_files.return_value = [make_row(old)]
    # The target exists but was deleted (e.g. the version was removed on
    # purpose); leave the original alone
    db.test_file_exists.side_effect = (
        lambda fn: fn == 'foo-0.1-cp311-cp311-linux_armv7l.whl')
    assert main(['--retag', '--yes', '-o', str(output_path)]) == 0
    assert not do_import.called
    assert not db.mark_file_deleted.called
    assert not do_rebuild.called


def test_retag_duplicate(db, do_import, do_rebuild, output_path, caplog):
    # An abi3 wheel built by two slaves with different manylinux tags; the
    # first has already been retagged, so the second is a duplicate
    old = 'foo-0.1-cp36-abi3-manylinux_2_24_armv7l.whl'
    put_file(output_path, 'foo', old)
    db.get_mistagged_files.return_value = [make_row(old)]
    db.test_file_exists.return_value = True
    db.test_file_live.side_effect = (
        lambda fn: fn == 'foo-0.1-cp36-abi3-linux_armv7l.whl')
    assert main(['--retag', '--yes', '-o', str(output_path)]) == 0
    assert not do_import.called
    db.mark_file_deleted.assert_called_once_with(old)
    assert do_rebuild.call_count == 1
    assert 'Marking {} deleted; foo-0.1-cp36-abi3-linux_armv7l.whl already ' \
        'exists'.format(old) in caplog.text
    assert 'Retagged 0 files; 1 duplicates marked deleted; 0 skipped or ' \
        'failed' in caplog.text


def test_retag_duplicate_and_retag(db, do_import, do_rebuild, output_path):
    # Two builds of the same version: one is retagged, the other's target
    # already exists
    dup = 'foo-0.1-cp36-abi3-manylinux_2_24_armv7l.whl'
    new = 'foo-0.2-cp311-cp311-manylinux_2_36_armv7l.whl'
    put_file(output_path, 'foo', dup)
    put_file(output_path, 'foo', new)
    db.get_mistagged_files.return_value = [
        make_row(dup, build_id=1), make_row(new, version='0.2', build_id=2)]
    db.test_file_live.side_effect = (
        lambda fn: fn == 'foo-0.1-cp36-abi3-linux_armv7l.whl')
    assert main(['--retag', '--yes', '-o', str(output_path)]) == 0
    assert do_import.call_count == 1
    assert db.mark_file_deleted.call_args_list == [
        mock.call(dup), mock.call(new)]
    assert do_rebuild.call_count == 1


def test_retag_corrupt(db, do_import, do_rebuild, output_path):
    old = 'foo-0.1-cp311-cp311-manylinux_2_36_armv7l.whl'
    put_file(output_path, 'foo', old, data=b'not a zip')
    db.get_mistagged_files.return_value = [make_row(old)]
    assert main(['--retag', '--yes', '-o', str(output_path)]) == 0
    assert not do_import.called
    assert not db.mark_file_deleted.called


def test_retag_import_fails(db, do_import, do_rebuild, output_path):
    files = [
        ('foo-0.1-cp311-cp311-manylinux_2_36_armv7l.whl', 1),
        ('foo-0.2-cp311-cp311-manylinux_2_36_armv7l.whl', 2),
    ]
    rows = []
    for filename, build_id in files:
        put_file(output_path, 'foo', filename)
        rows.append(make_row(filename, version=filename.split('-')[1],
                             build_id=build_id))
    db.get_mistagged_files.return_value = rows
    do_import.side_effect = [RuntimeError('invalid ABI: cp311'), None]
    assert main(['--retag', '--yes', '-o', str(output_path)]) == 0
    # The failed build's original is kept; the next build still goes ahead
    assert do_import.call_count == 2
    db.mark_file_deleted.assert_called_once_with(
        'foo-0.2-cp311-cp311-manylinux_2_36_armv7l.whl')
    assert do_rebuild.call_count == 1


def test_remove_invalid(db, do_import, do_rebuild, output_path):
    db.get_mistagged_files.return_value = [
        make_row('foo-0.1-cp311-cp311-manylinux_2_36_armv7l.whl'),
        make_row('foo-0.1-cp311-cp311-win_amd64.whl'),
        make_row('foo-0.1-cp311-cp311-linux_arm.whl'),
        make_row('opengles-0.0.1-py3-none-any.whl', package='opengl',
                 version='0.0.1', build_id=2),
    ]
    assert main(['--remove-invalid', '--yes', '-o', str(output_path)]) == 0
    assert not do_import.called
    assert [c[0][0] for c in db.mark_file_deleted.call_args_list] == [
        'foo-0.1-cp311-cp311-win_amd64.whl',
        'foo-0.1-cp311-cp311-linux_arm.whl',
        'opengles-0.0.1-py3-none-any.whl',
    ]
    assert [c[0][0].package for c in do_rebuild.call_args_list] == [
        'foo', 'opengl']
