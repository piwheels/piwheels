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
from pathlib import Path
from unittest import mock

import pytest

from piwheels import __version__
from piwheels.archive import main, archive_mounted, copy_file


GB = 2**30


@pytest.fixture()
def dirs(request, tmpdir):
    output = Path(str(tmpdir.mkdir('output')))
    archive = Path(str(tmpdir.mkdir('archive')))
    for name in ('foo-1.0-py3-none-any.whl', 'foo-2.0-py3-none-any.whl'):
        pkg_dir = output / 'simple' / 'foo'
        pkg_dir.mkdir(parents=True, exist_ok=True)
        (pkg_dir / name).write_bytes(b'x' * 1024)
    files_file = Path(str(tmpdir.join('files.txt')))
    files_file.write_text(
        'foo/foo-1.0-py3-none-any.whl\nfoo/foo-2.0-py3-none-any.whl\n')
    return output, archive, files_file


@pytest.fixture()
def disk_free(request):
    # Pretend the archive dir is mounted, with free space settable per path
    free = {}
    def get_disk_stats(path):
        return (1000 * GB, free.get(Path(path), 1000 * GB))
    with mock.patch('piwheels.archive.archive_mounted') as mounted, \
            mock.patch('piwheels.archive.info.get_disk_stats',
                       side_effect=get_disk_stats):
        mounted.return_value = True
        yield free


def args(dirs, *extra):
    output, archive, files_file = dirs
    return [
        '--output-path', str(output), '--archive-dir', str(archive),
        str(files_file)] + list(extra)


def test_help(capsys):
    with pytest.raises(SystemExit):
        main(['--help'])
    out, err = capsys.readouterr()
    assert out.startswith('usage:')
    assert '--min-free' in out


def test_version(capsys):
    with pytest.raises(SystemExit):
        main(['--version'])
    out, err = capsys.readouterr()
    assert out.strip() == __version__


def test_archive(dirs, disk_free):
    output, archive, files_file = dirs
    main(args(dirs))
    for name in ('foo-1.0-py3-none-any.whl', 'foo-2.0-py3-none-any.whl'):
        assert (archive / 'simple' / 'foo' / name).exists()
        # piw-archive only copies
        assert (output / 'simple' / 'foo' / name).exists()


def test_not_mounted(dirs, disk_free):
    output, archive, files_file = dirs
    with mock.patch('piwheels.archive.archive_mounted') as mounted:
        mounted.return_value = False
        with pytest.raises(RuntimeError, match='is the archive server mounted'):
            main(args(dirs))
    assert not (archive / 'simple').exists()


def test_default_min_free_archive(dirs, disk_free):
    output, archive, files_file = dirs
    disk_free[archive] = 49 * GB
    with pytest.raises(RuntimeError, match=r'minimum 50(\.0)? GB.*2 of 2'):
        main(args(dirs))
    assert not (archive / 'simple' / 'foo').exists()


def test_default_min_free_unarchive(dirs, disk_free):
    output, archive, files_file = dirs
    shutil.move(str(output / 'simple'), str(archive / 'simple'))
    disk_free[output] = 19 * GB
    with pytest.raises(RuntimeError, match=r'minimum 20(\.0)? GB.*2 of 2'):
        main(args(dirs, '--unarchive'))
    assert not (output / 'simple' / 'foo').exists()


def test_min_free_option(dirs, disk_free):
    output, archive, files_file = dirs
    disk_free[archive] = 5 * GB
    with pytest.raises(RuntimeError, match=r'minimum 10(\.0)? GB'):
        main(args(dirs, '--min-free', '10'))
    main(args(dirs, '--min-free', '4'))
    assert (archive / 'simple' / 'foo' / 'foo-2.0-py3-none-any.whl').exists()


def test_min_free_counts_file_size(dirs, disk_free):
    # Exactly the minimum is free: copying any non-empty file would dip
    # below it
    output, archive, files_file = dirs
    disk_free[archive] = 4 * GB
    with pytest.raises(RuntimeError, match='Stopping before'):
        main(args(dirs, '--min-free', '4'))


def test_copy_failure(dirs, disk_free):
    output, archive, files_file = dirs
    real_copy2 = shutil.copy2
    def copy2(src, dst, **kwargs):
        if Path(src).name == 'foo-2.0-py3-none-any.whl':
            Path(dst).write_bytes(b'partial')
            raise OSError(errno.ENOSPC, 'No space left on device')
        return real_copy2(src, dst, **kwargs)
    with mock.patch('piwheels.archive.shutil.copy2', side_effect=copy2):
        with pytest.raises(RuntimeError, match='1 of 2 files not copied'):
            main(args(dirs))
    assert (archive / 'simple' / 'foo' / 'foo-1.0-py3-none-any.whl').exists()
    assert not (
        archive / 'simple' / 'foo' / 'foo-2.0-py3-none-any.whl').exists()


def simple_dirs(tmpdir):
    src = Path(str(tmpdir.mkdir('src')))
    dst = Path(str(tmpdir.mkdir('dst')))
    (src / 'foo').mkdir()
    return src, dst


def test_copy_file(tmpdir):
    src, dst = simple_dirs(tmpdir)
    (src / 'foo' / 'foo.whl').write_bytes(b'wheel')
    (src / 'foo' / 'foo.whl.metadata').write_bytes(b'meta')
    assert copy_file(src, dst, 'foo', 'foo.whl')
    assert (dst / 'foo' / 'foo.whl').read_bytes() == b'wheel'
    assert (dst / 'foo' / 'foo.whl.metadata').read_bytes() == b'meta'
    assert sorted(p.name for p in (dst / 'foo').iterdir()) == [
        'foo.whl', 'foo.whl.metadata']


def test_copy_file_missing(tmpdir):
    src, dst = simple_dirs(tmpdir)
    assert not copy_file(src, dst, 'foo', 'foo.whl')
    assert not (dst / 'foo').exists()


def test_copy_file_replaces_existing(tmpdir):
    # Duplicates left by an interrupted run are replaced, symlinks included
    # (os.symlink can't overwrite, which used to fail the copy)
    src, dst = simple_dirs(tmpdir)
    (src / 'foo' / 'foo-armv7l.whl').write_bytes(b'wheel')
    (src / 'foo' / 'foo-armv6l.whl').symlink_to('foo-armv7l.whl')
    (src / 'foo' / 'foo-armv6l.whl.metadata').symlink_to(
        'foo-armv7l.whl.metadata')
    (dst / 'foo').mkdir()
    (dst / 'foo' / 'foo-armv7l.whl').write_bytes(b'old')
    (dst / 'foo' / 'foo-armv6l.whl').symlink_to('foo-armv7l.whl')
    (dst / 'foo' / 'foo-armv6l.whl.metadata').symlink_to('elsewhere')
    assert copy_file(src, dst, 'foo', 'foo-armv7l.whl')
    assert copy_file(src, dst, 'foo', 'foo-armv6l.whl')
    assert (dst / 'foo' / 'foo-armv7l.whl').read_bytes() == b'wheel'
    assert os.readlink(dst / 'foo' / 'foo-armv6l.whl') == 'foo-armv7l.whl'
    assert os.readlink(dst / 'foo' / 'foo-armv6l.whl.metadata') == \
        'foo-armv7l.whl.metadata'


def test_copy_file_symlink_before_target(tmpdir):
    # A symlink copied before its target (the armv6l links sort before
    # their armv7l wheels) is created without touching its timestamps:
    # over sshfs, setting those applies to the missing target and fails
    src, dst = simple_dirs(tmpdir)
    (src / 'foo' / 'foo-armv7l.whl').write_bytes(b'wheel')
    (src / 'foo' / 'foo-armv6l.whl').symlink_to('foo-armv7l.whl')
    (src / 'foo' / 'foo-armv6l.whl.metadata').symlink_to(
        'foo-armv7l.whl.metadata')
    def utime(path, *args, follow_symlinks=True, **kwargs):
        raise FileNotFoundError(errno.ENOENT, 'No such file or directory')
    # shutil only uses os.utime on a link if it's listed as supporting
    # follow_symlinks, which a mock isn't
    with mock.patch('os.utime', side_effect=utime) as m, \
            mock.patch('os.supports_follow_symlinks',
                       os.supports_follow_symlinks | {m}):
        assert copy_file(src, dst, 'foo', 'foo-armv6l.whl')
    assert os.readlink(dst / 'foo' / 'foo-armv6l.whl') == 'foo-armv7l.whl'
    assert os.readlink(dst / 'foo' / 'foo-armv6l.whl.metadata') == \
        'foo-armv7l.whl.metadata'
    assert sorted(p.name for p in (dst / 'foo').iterdir()) == [
        'foo-armv6l.whl', 'foo-armv6l.whl.metadata']


def test_copy_file_failure_keeps_existing(tmpdir):
    src, dst = simple_dirs(tmpdir)
    (src / 'foo' / 'foo.whl').write_bytes(b'wheel')
    (src / 'foo' / 'foo.whl.metadata').write_bytes(b'meta')
    (dst / 'foo').mkdir()
    (dst / 'foo' / 'foo.whl').write_bytes(b'old')
    real_copy2 = shutil.copy2
    def copy2(src, dst, **kwargs):
        if Path(src).name == 'foo.whl.metadata':
            Path(dst).write_bytes(b'partial')
            raise OSError(errno.ENOSPC, 'No space left on device')
        return real_copy2(src, dst, **kwargs)
    with mock.patch('piwheels.archive.shutil.copy2', side_effect=copy2):
        with pytest.raises(OSError):
            copy_file(src, dst, 'foo', 'foo.whl')
    # The existing copy is untouched and no temporary files are left behind
    assert [p.name for p in (dst / 'foo').iterdir()] == ['foo.whl']
    assert (dst / 'foo' / 'foo.whl').read_bytes() == b'old'


def fake_stat(devices):
    def stat(path):
        try:
            dev = devices[str(path)]
        except KeyError:
            raise FileNotFoundError(path)
        if isinstance(dev, Exception):
            raise dev
        return mock.Mock(st_dev=dev)
    return stat


@pytest.mark.parametrize('devices, expected', [
    # Archive mounted: www is on the sshfs file-system
    ({'/archive/www': 2, '/output': 1}, True),
    # Not mounted: www missing under the empty mount point
    ({'/output': 1}, False),
    # Not mounted, but something created www on the master's disk
    ({'/archive/www': 1, '/output': 1}, False),
    # sshfs died, leaving a stale mount
    ({'/archive/www': OSError(errno.ENOTCONN, 'not connected'),
      '/output': 1}, False),
])
def test_archive_mounted(devices, expected):
    with mock.patch('piwheels.archive.os.stat', side_effect=fake_stat(devices)):
        assert archive_mounted(Path('/archive/www'), Path('/output')) is expected
