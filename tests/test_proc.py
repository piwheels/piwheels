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
import signal
from unittest import mock
from threading import Event, Thread
from datetime import datetime, timedelta, timezone
from time import sleep

import pytest

from piwheels import proc


UTC = timezone.utc


@pytest.fixture(scope='function')
def stop_event(request):
    yield Event()


@pytest.fixture()
def stop_after(stop_event):
    class StopAfter(Thread):
        def __init__(self, seconds):
            super().__init__()
            self.when = seconds
            self.start()
        def run(self):
            sleep(self.when)
            stop_event.set()
    yield StopAfter


def test_terminated_exc(stop_event):
    exc = proc.ProcessTerminated('foo', stop_event, b'bar', b'baz')
    assert str(exc) == "Command 'foo' was terminated early by event"
    assert exc.stderr == b'baz'
    assert exc.stdout == b'bar'
    assert exc.output == b'bar'
    exc.stdout = b'bar2'
    assert exc.stdout == b'bar2'
    assert exc.output == b'bar2'
    exc.output = b'bar3'
    assert exc.stdout == b'bar3'
    assert exc.output == b'bar3'


def test_proc_call_timeout():
    start = datetime.now(UTC)
    with pytest.raises(proc.TimeoutExpired):
        proc.call(['sleep', '10'], timeout=0.1)
    assert datetime.now(UTC) - start < timedelta(seconds=10)


def test_proc_call_stopped(stop_event, stop_after):
    start = datetime.now(UTC)
    stop_after(0.1)
    with pytest.raises(proc.ProcessTerminated):
        proc.call(['sleep', '10'], event=stop_event)
    assert datetime.now(UTC) - start < timedelta(seconds=10)


def running(pid):
    """
    Return whether *pid* is running (and not a zombie waiting to be reaped,
    which an orphan can be in a container with no init process).
    """
    try:
        with open('/proc/{}/stat'.format(pid)) as f:
            state = f.read().rsplit(')', 1)[1].split()[0]
    except FileNotFoundError:
        return False
    return state not in 'ZX'


def wait_for_pid(path):
    for i in range(50):
        try:
            return int(path.read_text())
        except (FileNotFoundError, ValueError):
            sleep(0.1)
    raise AssertionError('child never wrote its pid')


def test_proc_call_kill():
    args = ['sleep', '10']
    with mock.patch('subprocess.Popen') as popen, \
            mock.patch('piwheels.proc.os.killpg') as killpg:
        def wait(timeout=None):
            raise proc.TimeoutExpired(args, 1)
        p = popen().__enter__()
        p.wait.side_effect = wait
        with pytest.raises(proc.TimeoutExpired):
            proc.call(args, timeout=0.1)
        assert popen.call_args.kwargs['start_new_session']
        # The whole process group is terminated, then killed
        assert killpg.call_args_list == [
            mock.call(p.pid, signal.SIGTERM), mock.call(p.pid, signal.SIGKILL)]
        assert p.terminate.call_count == 0


def test_proc_call_kill_no_session():
    args = ['sleep', '10']
    with mock.patch('subprocess.Popen') as popen, \
            mock.patch('piwheels.proc.os.killpg') as killpg:
        def wait(timeout=None):
            raise proc.TimeoutExpired(args, 1)
        p = popen().__enter__()
        p.wait.side_effect = wait
        with pytest.raises(proc.TimeoutExpired):
            proc.call(args, timeout=0.1, start_new_session=False)
        assert killpg.call_count == 0
        assert p.terminate.call_count == 1
        assert p.kill.call_count == 1


def test_proc_call_group_gone():
    # killpg finding nothing to signal isn't an error
    args = ['sleep', '10']
    with mock.patch('subprocess.Popen') as popen, \
            mock.patch('piwheels.proc.os.killpg') as killpg:
        popen().__enter__().wait.side_effect = proc.TimeoutExpired(args, 1)
        killpg.side_effect = ProcessLookupError()
        with pytest.raises(proc.TimeoutExpired):
            proc.call(args, timeout=0.1)


def test_proc_call_timeout_kills_children(tmp_path):
    # Like pip leaving a compiler running: the shell starts a child, and
    # both must be gone after the timeout
    pid_file = tmp_path / 'pid'
    start = datetime.now(UTC)
    with pytest.raises(proc.TimeoutExpired):
        proc.call(
            ['sh', '-c', 'sleep 30 & echo $! > {}; wait'.format(pid_file)],
            timeout=1)
    child = wait_for_pid(pid_file)
    for i in range(20):
        if not running(child):
            break
        sleep(0.1)
    assert not running(child)
    assert datetime.now(UTC) - start < timedelta(seconds=10)


def test_proc_call_stopped_kills_children(tmp_path, stop_event, stop_after):
    pid_file = tmp_path / 'pid'
    stop_after(1)
    with pytest.raises(proc.ProcessTerminated):
        proc.call(
            ['sh', '-c', 'sleep 30 & echo $! > {}; wait'.format(pid_file)],
            event=stop_event)
    child = wait_for_pid(pid_file)
    for i in range(20):
        if not running(child):
            break
        sleep(0.1)
    assert not running(child)


def test_proc_check_call_okay():
    start = datetime.now(UTC)
    assert proc.check_call(['sleep', '0'], timeout=10) == 0


def test_proc_check_call_bad():
    start = datetime.now(UTC)
    with pytest.raises(proc.CalledProcessError):
        proc.check_call(['sleep', 'foo'])


def test_proc_check_output_timeout():
    start = datetime.now(UTC)
    with pytest.raises(proc.TimeoutExpired):
        proc.check_output(['sleep', '10'], timeout=0.1)
    assert datetime.now(UTC) - start < timedelta(seconds=10)


def test_proc_check_output_stopped(stop_event, stop_after):
    start = datetime.now(UTC)
    stop_after(0.1)
    with pytest.raises(proc.ProcessTerminated):
        proc.check_output(['sleep', '10'], event=stop_event)
    assert datetime.now(UTC) - start < timedelta(seconds=10)


def test_proc_check_output_echo():
    assert proc.check_output(['echo', 'foo']) == b'foo\n'


def test_proc_check_output_bad():
    with pytest.raises(proc.CalledProcessError):
        proc.check_output(['sleep', 'foo'])


def test_proc_check_output_kill():
    args = ['sleep', '10']
    with mock.patch('subprocess.Popen') as popen, \
            mock.patch('piwheels.proc.os.killpg') as killpg:
        def communicate(input=None, timeout=None):
            raise proc.TimeoutExpired(args, 1)
        p = popen().__enter__()
        p.communicate.side_effect = communicate
        with pytest.raises(proc.TimeoutExpired):
            proc.check_output(args, timeout=0.1)
        assert popen.call_args.kwargs['start_new_session']
        assert killpg.call_args_list == [
            mock.call(p.pid, signal.SIGTERM), mock.call(p.pid, signal.SIGKILL)]


def test_proc_check_output_kill_no_session():
    args = ['sleep', '10']
    with mock.patch('subprocess.Popen') as popen:
        def communicate(input=None, timeout=None):
            raise proc.TimeoutExpired(args, 1)
        popen().__enter__().communicate.side_effect = communicate
        with pytest.raises(proc.TimeoutExpired):
            proc.check_output(args, timeout=0.1, start_new_session=False)
        assert popen().__enter__().terminate.call_count == 1
        assert popen().__enter__().kill.call_count == 1


def test_proc_check_output_timeout_kills_children(tmp_path):
    # The orphaned child holds the output pipe open, so if it isn't killed,
    # check_output waits for it to finish (30 seconds) instead of returning
    pid_file = tmp_path / 'pid'
    start = datetime.now(UTC)
    with pytest.raises(proc.TimeoutExpired):
        proc.check_output(
            ['sh', '-c', 'sleep 30 & echo $! > {}; wait'.format(pid_file)],
            timeout=1)
    child = wait_for_pid(pid_file)
    for i in range(20):
        if not running(child):
            break
        sleep(0.1)
    assert not running(child)
    assert datetime.now(UTC) - start < timedelta(seconds=10)
