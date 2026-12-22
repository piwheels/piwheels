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


from unittest import mock

import pytest
from datetime import datetime, timezone

from piwheels.master.cloud_gazer import CloudGazer


UTC = timezone.utc


def dt(s):
    return datetime.strptime(s, '%Y-%m-%d %H:%M:%S').replace(tzinfo=UTC)


@pytest.fixture()
def mock_description(request):
    # Descriptions not given by the events are looked up by CloudGazer
    with mock.patch(
            'piwheels.master.cloud_gazer.pypi_package_description') as desc:
        desc.return_value = None
        yield desc


@pytest.fixture()
def mock_events(request, mock_description):
    with mock.patch('piwheels.master.cloud_gazer.PyPIEvents') as pypi_events:
        pypi_events().serial = 0
        pypi_events().last_serial = None
        source = []
        def events_iter():
            for index, event in enumerate(source, start=pypi_events().serial + 1):
                pypi_events().serial = index
                pypi_events().last_serial = index
                yield event
        pypi_events().__iter__.side_effect = events_iter
        yield source


@pytest.fixture(scope='function')
def task(request, db_queue, web_queue, skip_queue, master_config):
    task = CloudGazer(master_config)
    yield task
    task.close()
    db_queue.check()


def test_init(mock_events, db_queue, task):
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {"foo"})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 1)
    task.once()
    db_queue.check()
    assert task.packages == {"foo"}
    assert task.serial == 1


def test_new_pkg(mock_events, db_queue, web_queue, task):
    assert task.skip_default == ''
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', set())
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 0)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('foo', None, dt('2018-07-11 16:43:08'), 'create', 'some description'),
    ]
    db_queue.expect('NEWPKG', ['foo', '', 'some description'])
    db_queue.send('OK', True)
    db_queue.expect('NEWPKGNAME', ['foo', 'foo', dt('2018-07-11 16:43:08')])
    db_queue.send('OK', None)
    web_queue.expect('BOTH', 'foo')
    web_queue.send('DONE')
    db_queue.expect('NEWPKGNAME', ['foo', 'foo', dt('2018-07-11 16:43:08')])
    db_queue.send('OK', None)
    db_queue.expect('SETPYPI', 1)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    assert task.packages == {"foo"}
    assert task.serial == 1


def test_dev_mode(dev_mode, mock_events, db_queue, web_queue, task):
    assert task.skip_default == 'development mode'
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', set())
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 0)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('foo', None, dt('2018-07-11 16:43:08'), 'create', 'some description'),
    ]
    db_queue.expect('NEWPKG', ['foo', 'development mode', 'some description'])
    db_queue.send('OK', True)
    db_queue.expect('NEWPKGNAME', ['foo', 'foo', dt('2018-07-11 16:43:08')])
    db_queue.send('OK', None)
    web_queue.expect('BOTH', 'foo')
    web_queue.send('DONE')
    db_queue.expect('NEWPKGNAME', ['foo', 'foo', dt('2018-07-11 16:43:08')])
    db_queue.send('OK', None)
    db_queue.expect('SETPYPI', 1)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    assert task.packages == {"foo"}
    assert task.serial == 1


def test_new_pkg_non_canon_name(mock_events, db_queue, web_queue, task):
    assert task.skip_default == ''
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', set())
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 0)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('Foo', None, dt('2018-07-11 16:43:08'), 'create', 'some description'),
    ]
    db_queue.expect('NEWPKG', ['foo', '', 'some description'])
    db_queue.send('OK', True)
    db_queue.expect('NEWPKGNAME', ['foo', 'foo', None])
    db_queue.send('OK', None)
    db_queue.expect('NEWPKGNAME', ['foo', 'Foo', dt('2018-07-11 16:43:08')])
    db_queue.send('OK', None)
    web_queue.expect('BOTH', 'foo')
    web_queue.send('DONE')
    db_queue.expect('NEWPKGNAME', ['foo', 'foo', None])
    db_queue.send('OK', None)
    db_queue.expect('NEWPKGNAME', ['foo', 'Foo', dt('2018-07-11 16:43:08')])
    db_queue.send('OK', None)
    db_queue.expect('SETPYPI', 1)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    assert task.packages == {"foo"}
    assert task.serial == 1


def test_existing_ver(mock_events, db_queue, web_queue, task):
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {'foo'})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 0)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('foo', None, dt('2018-07-11 16:43:08'), 'create', 'some description'),
        ('foo', '0.2', dt('2018-07-11 16:43:09'), 'create', 'some description'),
    ]
    # event 1
    db_queue.expect('NEWPKGNAME', ['foo', 'foo', dt('2018-07-11 16:43:08')])
    db_queue.send('OK', None)
    # event 2
    db_queue.expect('NEWPKGNAME', ['foo', 'foo', dt('2018-07-11 16:43:09')])
    db_queue.send('OK', None)
    db_queue.expect('NEWVER', ['foo', '0.2', dt('2018-07-11 16:43:09'), 'binary only'])
    db_queue.send('OK', False)
    web_queue.expect('BOTH', 'foo')
    web_queue.send('DONE')
    db_queue.expect('SETPYPI', 2)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    assert task.packages == {"foo"}
    assert task.serial == 2


def test_new_ver(mock_events, db_queue, web_queue, task):
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {"foo"})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 2)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('bar', None, dt('2018-07-11 16:43:07'), 'create', 'some description'),
        ('bar', '1.0', dt('2018-07-11 16:43:09'), 'source', 'some description'),
    ]
    # event 1
    db_queue.expect('NEWPKG', ['bar', '', 'some description'])
    db_queue.send('OK', True)
    db_queue.expect('NEWPKGNAME', ['bar', 'bar', dt('2018-07-11 16:43:07')])
    db_queue.send('OK', None)
    db_queue.expect('NEWPKGNAME', ['bar', 'bar', dt('2018-07-11 16:43:07')])
    db_queue.send('OK', None)
    web_queue.expect('BOTH', 'bar')
    web_queue.send('DONE')
    db_queue.expect('NEWPKGNAME', ['bar', 'bar', dt('2018-07-11 16:43:09')])
    db_queue.send('OK', None)
    # event 2
    db_queue.expect('NEWVER', ['bar', '1.0', dt('2018-07-11 16:43:09'), ''])
    db_queue.send('OK', True)
    db_queue.expect('SETDESC', ['bar', 'some description'])
    db_queue.send('OK', True)
    web_queue.expect('BOTH', 'bar')
    web_queue.send('DONE')
    db_queue.expect('SETPYPI', 4)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    assert task.packages == {"foo", "bar"}
    assert task.serial == 4


def test_new_ver_invalid(mock_events, db_queue, web_queue, task):
    # Legacy (non-PEP 440) versions aren't added (#384)
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {"foo"})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 2)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('foo', '1.0 beta', dt('2018-07-11 16:43:09'), 'source', None),
    ]
    db_queue.expect('NEWPKGNAME', ['foo', 'foo', dt('2018-07-11 16:43:09')])
    db_queue.send('OK', None)
    db_queue.expect('SETPYPI', 3)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    assert task.serial == 3


def test_new_ver_non_canon_pkg_name(mock_events, db_queue, web_queue, task):
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {"foo"})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 2)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('Bar', None, dt('2018-07-11 16:43:07'), 'create', 'some description'),
        ('Bar', '1.0', dt('2018-07-11 16:43:09'), 'source', 'some description'),
    ]
    # event 1
    db_queue.expect('NEWPKG', ['bar', '', 'some description'])
    db_queue.send('OK', True)
    db_queue.expect('NEWPKGNAME', ['bar', 'bar', None])
    db_queue.send('OK', None)
    db_queue.expect('NEWPKGNAME', ['bar', 'Bar', dt('2018-07-11 16:43:07')])
    db_queue.send('OK', None)
    web_queue.expect('BOTH', 'bar')
    web_queue.send('DONE')
    db_queue.expect('NEWPKGNAME', ['bar', 'bar', None])
    db_queue.send('OK', None)
    db_queue.expect('NEWPKGNAME', ['bar', 'Bar', dt('2018-07-11 16:43:07')])
    db_queue.send('OK', None)
    # event 2
    db_queue.expect('NEWPKGNAME', ['bar', 'bar', None])
    db_queue.send('OK', None)
    db_queue.expect('NEWPKGNAME', ['bar', 'Bar', dt('2018-07-11 16:43:09')])
    db_queue.send('OK', None)
    db_queue.expect('NEWVER', ['bar', '1.0', dt('2018-07-11 16:43:09'), ''])
    db_queue.send('OK', True)
    db_queue.expect('SETDESC', ['bar', 'some description'])
    db_queue.send('OK', True)
    web_queue.expect('BOTH', 'bar')
    web_queue.send('DONE')
    db_queue.expect('SETPYPI', 4)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    assert task.packages == {"foo", "bar"}
    assert task.serial == 4


def test_new_ver_deleted(mock_events, db_queue, web_queue, task):
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {"foo"})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 2)
    task.once()
    db_queue.check()
    mock_events[:] = [
        # bar is already deleted, so description is None
        ('bar', None, dt('2018-07-11 16:43:07'), 'create', None),
        ('bar', '1.0', dt('2018-07-11 16:43:09'), 'source', None),
    ]
    # event 1
    db_queue.expect('NEWPKG', ['bar', '', ''])
    db_queue.send('OK', True)
    db_queue.expect('NEWPKGNAME', ['bar', 'bar', dt('2018-07-11 16:43:07')])
    db_queue.send('OK', None)
    db_queue.expect('NEWPKGNAME', ['bar', 'bar', dt('2018-07-11 16:43:07')])
    db_queue.send('OK', None)
    web_queue.expect('BOTH', 'bar')
    web_queue.send('DONE')
    # event 2
    db_queue.expect('NEWPKGNAME', ['bar', 'bar', dt('2018-07-11 16:43:09')])
    db_queue.send('OK', None)
    db_queue.expect('NEWVER', ['bar', '1.0', dt('2018-07-11 16:43:09'), ''])
    db_queue.send('OK', True)
    web_queue.expect('BOTH', 'bar')
    web_queue.send('DONE')
    db_queue.expect('SETPYPI', 4)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    assert task.packages == {"foo", "bar"}
    assert task.serial == 4


def test_remove_ver(mock_events, db_queue, web_queue, skip_queue, task):
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {"foo"})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 2)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('bar', None, dt('2018-07-11 16:43:07'), 'create', 'some description'),
        ('bar', '1.0', dt('2018-07-11 16:43:09'), 'source', 'some description'),
        ('bar', '1.0', dt('2018-07-11 16:43:11'), 'remove', None),
    ]
    # event 1
    db_queue.expect('NEWPKG', ['bar', '', 'some description'])
    db_queue.send('OK', True)
    db_queue.expect('NEWPKGNAME', ['bar', 'bar', dt('2018-07-11 16:43:07')])
    db_queue.send('OK', None)
    web_queue.expect('BOTH', 'bar')
    web_queue.send('DONE')
    db_queue.expect('NEWPKGNAME', ['bar', 'bar', dt('2018-07-11 16:43:07')])
    db_queue.send('OK', None)
    # event 2
    db_queue.expect('NEWPKGNAME', ['bar', 'bar', dt('2018-07-11 16:43:09')])
    db_queue.send('OK', None)
    db_queue.expect('NEWVER', ['bar', '1.0', dt('2018-07-11 16:43:09'), ''])
    db_queue.send('OK', True)
    db_queue.expect('SETDESC', ['bar', 'some description'])
    db_queue.send('OK', True)
    web_queue.expect('BOTH', 'bar')
    web_queue.send('DONE')
    # event 3
    db_queue.expect('SKIPVER', ['bar', '1.0', 'deleted'])
    db_queue.send('OK', True)
    web_queue.expect('DELVER', ['bar', '1.0'])
    web_queue.send('DONE')
    skip_queue.expect('DELVER', ['bar', '1.0'])
    skip_queue.send('OK')
    db_queue.expect('DELVER', ['bar', '1.0'])
    db_queue.send('OK', None)
    db_queue.expect('SETPYPI', 5)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    assert task.packages == {"foo", "bar"}
    assert task.serial == 5


def test_remove_pkg(mock_events, db_queue, web_queue, skip_queue, task):
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {"foo"})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 2)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('bar', None, dt('2018-07-11 16:43:07'), 'create', 'some description'),
        ('bar', '1.0', dt('2018-07-11 16:43:09'), 'source', 'some description'),
        ('bar', None, dt('2018-07-11 16:43:11'), 'remove', None),
    ]
    # event 1
    db_queue.expect('NEWPKG', ['bar', '', 'some description'])
    db_queue.send('OK', True)
    db_queue.expect('NEWPKGNAME', ['bar', 'bar', dt('2018-07-11 16:43:07')])
    db_queue.send('OK', None)
    web_queue.expect('BOTH', 'bar')
    web_queue.send('DONE')
    db_queue.expect('NEWPKGNAME', ['bar', 'bar', dt('2018-07-11 16:43:07')])
    db_queue.send('OK', None)
    # event 2
    db_queue.expect('NEWPKGNAME', ['bar', 'bar', dt('2018-07-11 16:43:09')])
    db_queue.send('OK', None)
    db_queue.expect('NEWVER', ['bar', '1.0', dt('2018-07-11 16:43:09'), ''])
    db_queue.send('OK', True)
    db_queue.expect('SETDESC', ['bar', 'some description'])
    db_queue.send('OK', True)
    web_queue.expect('BOTH', 'bar')
    web_queue.send('DONE')
    # event 3
    db_queue.expect('SKIPPKG', ['bar', 'deleted'])
    db_queue.send('OK', True)
    web_queue.expect('DELPKG', 'bar')
    web_queue.send('DONE')
    skip_queue.expect('DELPKG', 'bar')
    skip_queue.send('OK')
    db_queue.expect('DELPKG', 'bar')
    db_queue.send('OK', None)
    db_queue.expect('SETPYPI', 5)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    assert task.packages == {"foo"}
    assert task.serial == 5


def test_remove_pkg_no_insert(mock_events, db_queue, web_queue, skip_queue, task):
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {"foo"})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 3)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('bar', None, dt('2018-07-11 16:43:09'), 'remove', None),
    ]
    db_queue.expect('SKIPPKG', ['bar', 'deleted'])
    db_queue.send('OK', True)
    web_queue.expect('DELPKG', 'bar')
    web_queue.send('DONE')
    skip_queue.expect('DELPKG', 'bar')
    skip_queue.send('OK')
    db_queue.expect('DELPKG', 'bar')
    db_queue.send('OK', None)
    db_queue.expect('SETPYPI', 4)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    assert task.packages == {"foo"}
    assert task.serial == 4


def test_remove_pkg_before_insert(mock_events, db_queue, web_queue, skip_queue,
                                  task):
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {"foo"})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 2)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('bar', None, dt('2018-07-11 16:43:08'), 'remove', None),
        ('bar', None, dt('2018-07-11 16:43:09'), 'create', 'some description'),
        ('bar', '1.0', dt('2018-07-11 16:43:09'), 'source', 'some description'),
    ]
    # event 1
    db_queue.expect('SKIPPKG', ['bar', 'deleted'])
    db_queue.send('OK', None)
    web_queue.expect('DELPKG', 'bar')
    web_queue.send('DONE')
    skip_queue.expect('DELPKG', 'bar')
    skip_queue.send('OK')
    db_queue.expect('DELPKG', 'bar')
    db_queue.send('OK', None)
    # event 2
    db_queue.expect('NEWPKG', ['bar', '', 'some description'])
    db_queue.send('OK', True)
    db_queue.expect('NEWPKGNAME', ['bar', 'bar', dt('2018-07-11 16:43:09')])
    db_queue.send('OK', None)
    web_queue.expect('BOTH', 'bar')
    web_queue.send('DONE')
    db_queue.expect('NEWPKGNAME', ['bar', 'bar', dt('2018-07-11 16:43:09')])
    db_queue.send('OK', None)
    # event 3
    db_queue.expect('NEWPKGNAME', ['bar', 'bar', dt('2018-07-11 16:43:09')])
    db_queue.send('OK', None)
    db_queue.expect('NEWVER', ['bar', '1.0', dt('2018-07-11 16:43:09'), ''])
    db_queue.send('OK', True)
    db_queue.expect('SETDESC', ['bar', 'some description'])
    db_queue.send('OK', True)
    web_queue.expect('BOTH', 'bar')
    web_queue.send('DONE')
    db_queue.expect('SETPYPI', 5)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    assert task.packages == {"foo", "bar"}
    assert task.serial == 5


def test_enable_ver(mock_events, db_queue, web_queue, task):
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {"foo"})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 3)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('foo', '1.0', dt('2018-07-11 16:43:09'), 'create', 'some description'),
        ('foo', '1.0', dt('2018-07-11 16:43:11'), 'source', 'some description'),
    ]
    # event 1
    db_queue.expect('NEWPKGNAME', ['foo', 'foo', dt('2018-07-11 16:43:09')])
    db_queue.send('OK', None)
    db_queue.expect('NEWVER', ['foo', '1.0', dt('2018-07-11 16:43:09'), 'binary only'])
    db_queue.send('OK', True)
    db_queue.expect('SETDESC', ['foo', 'some description'])
    db_queue.send('OK', True)
    web_queue.expect('BOTH', 'foo')
    web_queue.send('DONE')
    # event 2
    db_queue.expect('NEWPKGNAME', ['foo', 'foo', dt('2018-07-11 16:43:11')])
    db_queue.send('OK', None)
    db_queue.expect('NEWVER', ['foo', '1.0', dt('2018-07-11 16:43:11'), ''])
    db_queue.send('OK', False)
    db_queue.expect('GETSKIP', ['foo', '1.0'])
    db_queue.send('OK', 'binary only')
    db_queue.expect('SKIPVER', ['foo', '1.0', ''])
    db_queue.send('OK', None)
    web_queue.expect('PROJECT', 'foo')
    web_queue.send('DONE')
    db_queue.expect('SETPYPI', 5)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    assert task.packages == {"foo"}
    assert task.serial == 5


def test_quarantine_pkg(mock_events, db_queue, web_queue, skip_queue, task):
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {"foo"})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 3)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('foo', None, dt('2018-07-11 16:43:11'), 'quarantine', None),
    ]
    db_queue.expect('GETPKGSKIP', 'foo')
    db_queue.send('OK', '')
    db_queue.expect('SKIPPKG', ['foo', 'quarantined on PyPI'])
    db_queue.send('OK', None)
    db_queue.expect('PKGFILES', 'foo')
    db_queue.send('OK', {'foo-0.1-py3-none-any.whl': '123456abcdef'})
    db_queue.expect('PROJDATA', 'foo')
    db_queue.send('OK', {'releases': {'0.1': {}, '0.2': {}}})
    db_queue.expect('DELBUILD', ['foo', '0.1'])
    db_queue.send('OK', None)
    db_queue.expect('DELBUILD', ['foo', '0.2'])
    db_queue.send('OK', None)
    web_queue.expect('DELFILES', ['foo', ['foo-0.1-py3-none-any.whl']])
    web_queue.send('DONE')
    skip_queue.expect('DELPKG', 'foo')
    skip_queue.send('OK')
    db_queue.expect('SETPYPI', 4)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    skip_queue.check()
    # The package itself stays, skipped, so it isn't rebuilt
    assert task.packages == {"foo"}
    assert task.serial == 4


def test_quarantine_new_pkg(mock_events, db_queue, web_queue, skip_queue,
                            task):
    # A package created and quarantined in the same batch of events
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {"foo"})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 3)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('bar', None, dt('2018-07-11 16:43:07'), 'create', 'some description'),
        ('bar', None, dt('2018-07-11 16:43:11'), 'quarantine', None),
    ]
    db_queue.expect('NEWPKG', ['bar', '', 'some description'])
    db_queue.send('OK', True)
    db_queue.expect('NEWPKGNAME', ['bar', 'bar', dt('2018-07-11 16:43:07')])
    db_queue.send('OK', None)
    web_queue.expect('BOTH', 'bar')
    web_queue.send('DONE')
    db_queue.expect('NEWPKGNAME', ['bar', 'bar', dt('2018-07-11 16:43:07')])
    db_queue.send('OK', None)
    db_queue.expect('GETPKGSKIP', 'bar')
    db_queue.send('OK', '')
    db_queue.expect('SKIPPKG', ['bar', 'quarantined on PyPI'])
    db_queue.send('OK', None)
    db_queue.expect('PKGFILES', 'bar')
    db_queue.send('OK', {})
    db_queue.expect('PROJDATA', 'bar')
    db_queue.send('OK', {'releases': {}})
    web_queue.expect('DELFILES', ['bar', []])
    web_queue.send('DONE')
    skip_queue.expect('DELPKG', 'bar')
    skip_queue.send('OK')
    db_queue.expect('SETPYPI', 5)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    skip_queue.check()
    assert task.packages == {"foo", "bar"}
    assert task.serial == 5


def test_quarantine_unknown_pkg(mock_events, db_queue, web_queue, skip_queue,
                                task):
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {"foo"})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 3)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('bar', None, dt('2018-07-11 16:43:11'), 'quarantine', None),
    ]
    db_queue.expect('SETPYPI', 4)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    skip_queue.check()
    assert task.packages == {"foo"}
    assert task.serial == 4


def test_quarantine_skipped_pkg(mock_events, db_queue, web_queue, skip_queue,
                                task):
    # A package the maintainers have already skipped keeps its reason, but
    # its builds are still deleted
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {"foo"})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 3)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('foo', None, dt('2018-07-11 16:43:11'), 'quarantine', None),
    ]
    db_queue.expect('GETPKGSKIP', 'foo')
    db_queue.send('OK', 'malicious')
    db_queue.expect('PKGFILES', 'foo')
    db_queue.send('OK', {'foo-0.1-py3-none-any.whl': '123456abcdef'})
    db_queue.expect('PROJDATA', 'foo')
    db_queue.send('OK', {'releases': {'0.1': {}}})
    db_queue.expect('DELBUILD', ['foo', '0.1'])
    db_queue.send('OK', None)
    web_queue.expect('DELFILES', ['foo', ['foo-0.1-py3-none-any.whl']])
    web_queue.send('DONE')
    skip_queue.expect('DELPKG', 'foo')
    skip_queue.send('OK')
    db_queue.expect('SETPYPI', 4)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    skip_queue.check()
    assert task.serial == 4


def test_unquarantine_pkg(mock_events, db_queue, web_queue, task):
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {"foo"})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 3)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('foo', None, dt('2018-07-11 16:43:11'), 'unquarantine', None),
    ]
    db_queue.expect('GETPKGSKIP', 'foo')
    db_queue.send('OK', 'quarantined on PyPI')
    db_queue.expect('SKIPPKG', ['foo', ''])
    db_queue.send('OK', None)
    web_queue.expect('BOTH', 'foo')
    web_queue.send('DONE')
    db_queue.expect('SETPYPI', 4)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    assert task.serial == 4


@pytest.mark.parametrize('skip', ['', 'malicious'])
def test_unquarantine_pkg_other_skip(mock_events, db_queue, web_queue, task,
                                     skip):
    # Skips not set by the quarantine (or no skip at all) are left alone
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {"foo"})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 3)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('foo', None, dt('2018-07-11 16:43:11'), 'unquarantine', None),
    ]
    db_queue.expect('GETPKGSKIP', 'foo')
    db_queue.send('OK', skip)
    db_queue.expect('SETPYPI', 4)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    assert task.serial == 4


def test_unquarantine_unknown_pkg(mock_events, db_queue, web_queue, task):
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {"foo"})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 3)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('bar', None, dt('2018-07-11 16:43:11'), 'unquarantine', None),
    ]
    db_queue.expect('SETPYPI', 4)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    assert task.packages == {"foo"}
    assert task.serial == 4


@pytest.mark.parametrize('skip, new_skip', [
    ('', 'quarantined on PyPI'),
    # An existing skip (including binary only) keeps its reason
    ('binary only', None),
    ('malicious', None),
])
def test_quarantine_ver(mock_events, db_queue, web_queue, skip_queue, task,
                        skip, new_skip):
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {"foo"})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 3)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('foo', '0.1', dt('2018-07-11 16:43:11'), 'quarantine', None),
    ]
    db_queue.expect('GETSKIP', ['foo', '0.1'])
    db_queue.send('OK', skip)
    if new_skip is not None:
        db_queue.expect('SKIPVER', ['foo', '0.1', new_skip])
        db_queue.send('OK', None)
    db_queue.expect('VERFILES', ['foo', '0.1'])
    db_queue.send('OK', {'foo-0.1-py3-none-any.whl'})
    db_queue.expect('DELBUILD', ['foo', '0.1'])
    db_queue.send('OK', None)
    web_queue.expect('DELFILES', ['foo', ['foo-0.1-py3-none-any.whl']])
    web_queue.send('DONE')
    skip_queue.expect('DELVER', ['foo', '0.1'])
    skip_queue.send('OK')
    db_queue.expect('SETPYPI', 4)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    skip_queue.check()
    assert task.serial == 4


def test_quarantine_unknown_ver(mock_events, db_queue, web_queue, skip_queue,
                                task):
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {"foo"})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 3)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('foo', '0.9', dt('2018-07-11 16:43:11'), 'quarantine', None),
    ]
    db_queue.expect('GETSKIP', ['foo', '0.9'])
    db_queue.send('OK', None)
    db_queue.expect('SETPYPI', 4)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    skip_queue.check()
    assert task.serial == 4


def test_unquarantine_ver(mock_events, db_queue, web_queue, task):
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {"foo"})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 3)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('foo', '0.1', dt('2018-07-11 16:43:11'), 'unquarantine', None),
    ]
    db_queue.expect('GETSKIP', ['foo', '0.1'])
    db_queue.send('OK', 'quarantined on PyPI')
    db_queue.expect('SKIPVER', ['foo', '0.1', ''])
    db_queue.send('OK', None)
    web_queue.expect('BOTH', 'foo')
    web_queue.send('DONE')
    db_queue.expect('SETPYPI', 4)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    assert task.serial == 4


@pytest.mark.parametrize('skip', [None, '', 'binary only', 'malicious'])
def test_unquarantine_ver_other_skip(mock_events, db_queue, web_queue, task,
                                     skip):
    # Unknown versions, and skips not set by the quarantine, are left alone
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {"foo"})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 3)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('foo', '0.1', dt('2018-07-11 16:43:11'), 'unquarantine', None),
    ]
    db_queue.expect('GETSKIP', ['foo', '0.1'])
    db_queue.send('OK', skip)
    db_queue.expect('SETPYPI', 4)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    assert task.serial == 4


def test_yank_ver(mock_events, db_queue, web_queue, task):
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {"foo"})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 3)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('foo', '1.0', dt('2018-07-11 16:43:11'), 'yank', None),
    ]
    db_queue.expect('NEWPKGNAME', ['foo', 'foo', dt('2018-07-11 16:43:11')])
    db_queue.send('OK', None)
    db_queue.expect('YANKVER', ['foo', '1.0'])
    db_queue.send('OK', True)
    web_queue.expect('BOTH', 'foo')
    web_queue.send('DONE')
    db_queue.expect('SETPYPI', 4)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    assert task.packages == {"foo"}
    assert task.serial == 4


def test_unyank_ver(mock_events, db_queue, web_queue, task):
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {"foo"})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 3)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('foo', '1.0', dt('2018-07-11 16:43:11'), 'unyank', None),
    ]
    db_queue.expect('NEWPKGNAME', ['foo', 'foo', dt('2018-07-11 16:43:11')])
    db_queue.send('OK', None)
    db_queue.expect('UNYANKVER', ['foo', '1.0'])
    db_queue.send('OK', True)
    web_queue.expect('BOTH', 'foo')
    web_queue.send('DONE')
    db_queue.expect('SETPYPI', 4)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    assert task.packages == {"foo"}
    assert task.serial == 4


def test_yank_unyank_ver(mock_events, db_queue, web_queue, task):
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {"foo"})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 3)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('foo', '1.0', dt('2018-07-11 16:43:11'), 'yank', None),
        ('foo', '1.0', dt('2018-07-11 16:43:12'), 'unyank', None),
    ]
    # event 1
    db_queue.expect('NEWPKGNAME', ['foo', 'foo', dt('2018-07-11 16:43:11')])
    db_queue.send('OK', None)
    db_queue.expect('YANKVER', ['foo', '1.0'])
    db_queue.send('OK', True)
    web_queue.expect('BOTH', 'foo')
    web_queue.send('DONE')
    # event 2
    db_queue.expect('NEWPKGNAME', ['foo', 'foo', dt('2018-07-11 16:43:12')])
    db_queue.send('OK', None)
    db_queue.expect('UNYANKVER', ['foo', '1.0'])
    db_queue.send('OK', True)
    web_queue.expect('BOTH', 'foo')
    web_queue.send('DONE')
    db_queue.expect('SETPYPI', 5)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    assert task.packages == {"foo"}
    assert task.serial == 5


def test_description_looked_up_for_new_version(
        mock_events, mock_description, db_queue, web_queue, task):
    # Events don't carry descriptions (they're only looked up when needed)
    mock_description.return_value = 'looked up'
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {'foo'})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 0)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('foo', '0.1', dt('2018-07-11 16:43:08'), 'source', None),
        ('foo', '0.2', dt('2018-07-11 16:43:09'), 'source', None),
    ]
    # event 1: an existing version; no need for the description
    db_queue.expect('NEWPKGNAME', ['foo', 'foo', dt('2018-07-11 16:43:08')])
    db_queue.send('OK', None)
    db_queue.expect('NEWVER', ['foo', '0.1', dt('2018-07-11 16:43:08'), ''])
    db_queue.send('OK', False)
    db_queue.expect('GETSKIP', ['foo', '0.1'])
    db_queue.send('OK', '')
    web_queue.expect('BOTH', 'foo')
    web_queue.send('DONE')
    # event 2: a new version; the description is looked up
    db_queue.expect('NEWPKGNAME', ['foo', 'foo', dt('2018-07-11 16:43:09')])
    db_queue.send('OK', None)
    db_queue.expect('NEWVER', ['foo', '0.2', dt('2018-07-11 16:43:09'), ''])
    db_queue.send('OK', True)
    db_queue.expect('SETDESC', ['foo', 'looked up'])
    db_queue.send('OK', None)
    web_queue.expect('BOTH', 'foo')
    web_queue.send('DONE')
    db_queue.expect('SETPYPI', 2)
    db_queue.send('OK', None)
    task.poll(0)
    db_queue.check()
    web_queue.check()
    mock_description.assert_called_once_with('foo', pypi_url=mock.ANY)


def test_quit_between_events(mock_events, db_queue, web_queue, task):
    # Asked to quit part way through a batch, the task stops after the
    # current event, recording the serial it reached
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {'foo'})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 0)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('foo', None, dt('2018-07-11 16:43:08'), 'create', 'some description'),
        ('foo', None, dt('2018-07-11 16:43:09'), 'create', 'some description'),
        ('foo', None, dt('2018-07-11 16:43:10'), 'create', 'some description'),
    ]
    real_handle = task.handle_event
    def handle_event(*args):
        real_handle(*args)
        task.quitting = True
    db_queue.expect('NEWPKGNAME', ['foo', 'foo', dt('2018-07-11 16:43:08')])
    db_queue.send('OK', None)
    # Event 1 (serial 1) was processed, so reading resumes at serial 2
    db_queue.expect('SETPYPI', 2)
    db_queue.send('OK', None)
    with mock.patch.object(task, 'handle_event', side_effect=handle_event):
        task.read_pypi()
    db_queue.check()
    assert task.serial == 2


def test_save_serial_during_batch(mock_events, db_queue, web_queue, task):
    # The serial reached is recorded periodically during a batch, not only
    # at the end, so a master killed part way through doesn't start again
    # from the beginning of the batch
    task.save_interval = 0
    db_queue.expect('ALLPKGS')
    db_queue.send('OK', {'foo'})
    db_queue.expect('GETPYPI')
    db_queue.send('OK', 0)
    task.once()
    db_queue.check()
    mock_events[:] = [
        ('foo', None, dt('2018-07-11 16:43:08'), 'create', 'some description'),
        ('foo', None, dt('2018-07-11 16:43:09'), 'create', 'some description'),
    ]
    db_queue.expect('NEWPKGNAME', ['foo', 'foo', dt('2018-07-11 16:43:08')])
    db_queue.send('OK', None)
    db_queue.expect('SETPYPI', 2)
    db_queue.send('OK', None)
    db_queue.expect('NEWPKGNAME', ['foo', 'foo', dt('2018-07-11 16:43:09')])
    db_queue.send('OK', None)
    db_queue.expect('SETPYPI', 3)
    db_queue.send('OK', None)
    task.read_pypi()
    db_queue.check()
    assert task.serial == 3
