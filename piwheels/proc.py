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
import subprocess
from datetime import datetime, timedelta, timezone


UTC = timezone.utc
PIPE = subprocess.PIPE
DEVNULL = subprocess.DEVNULL
SubprocessError = subprocess.SubprocessError
CalledProcessError = subprocess.CalledProcessError
TimeoutExpired = subprocess.TimeoutExpired


class ProcessTerminated(SubprocessError):
    def __init__(self, cmd, event, output=None, stderr=None):
        self.cmd = cmd
        self.event = event
        self.output = output
        self.stderr = stderr

    def __str__(self):
        return ("Command '%s' was terminated early by event" % self.cmd)

    @property
    def stdout(self):
        return self.output

    @stdout.setter
    def stdout(self, value):
        self.output = value


def _test_term(args, start, timeout, event):
    # NOTE: This convenience function expects to be called from an exception
    # handler for the TimeoutExpired exception which it will re-raise if a
    # timeout has really occurred
    if timeout is not None and datetime.now(UTC) - start > timeout:
        raise
    elif event is not None and event.wait(0):
        raise ProcessTerminated(args, event)


def _signal(p, sig, group):
    """
    Send *sig* to the process *p* and, if *group* is true (*p* was started in
    its own session, so it leads its own process group), to every process in
    that group.

    Signalling only *p* would leave its children running: when pip is
    stopped, the compilers, cargo, and build backends it started carry on
    (and keep using memory and CPU) after it exits.
    """
    if group:
        try:
            os.killpg(p.pid, sig)
        except ProcessLookupError:
            # Every process in the group has already exited
            pass
    elif sig == signal.SIGTERM:
        p.terminate()
    else:
        p.kill()


def call(args, *posargs, event=None, timeout=None, **kwargs):
    """
    A version of :func:`subprocess.call` which watches *event* for early
    termination, and stops the process (and any children it started) if
    *timeout* seconds pass first.
    """
    if timeout is not None:
        timeout = timedelta(seconds=timeout)
    # A new session by default, so the process can be stopped along with
    # all of its children
    group = kwargs.setdefault('start_new_session', True)
    with subprocess.Popen(args, *posargs, **kwargs) as p:
        start = datetime.now(UTC)
        while True:
            try:
                try:
                    return p.wait(1)
                except subprocess.TimeoutExpired:
                    _test_term(args, start, timeout, event)
            except:
                _signal(p, signal.SIGTERM, group)
                try:
                    p.wait(10)
                except subprocess.TimeoutExpired:
                    pass
                # Kill anything left, including children which outlived p
                _signal(p, signal.SIGKILL, group)
                p.wait()
                raise


def check_call(args, *posargs, **kwargs):
    """
    A version of :func:`subprocess.check_call` which watches *event* for early
    termination.
    """
    rc = call(args, *posargs, **kwargs)
    if rc != 0:
        raise subprocess.CalledProcessError(rc, args)
    return 0


def check_output(args, *posargs, event=None, timeout=None, **kwargs):
    """
    A version of :func:`subprocess.check_output` which watches *event* for
    early termination.
    """
    if timeout is not None:
        timeout = timedelta(seconds=timeout)
    group = kwargs.setdefault('start_new_session', True)
    with subprocess.Popen(
            args, *posargs, stdout=subprocess.PIPE, **kwargs) as p:

        def stop_nicely():
            _signal(p, signal.SIGTERM, group)
            try:
                out, err = p.communicate(timeout=1)
            except subprocess.TimeoutExpired:
                _signal(p, signal.SIGKILL, group)
                out, err = p.communicate()
            else:
                # Kill anything left, including children which outlived p
                _signal(p, signal.SIGKILL, group)
            return out, err

        start = datetime.now(UTC)
        while True:
            try:
                try:
                    out, err = p.communicate(timeout=1)
                except subprocess.TimeoutExpired:
                    _test_term(args, start, timeout, event)
                else:
                    break
            except subprocess.TimeoutExpired:
                out, err = stop_nicely()
                raise subprocess.TimeoutExpired(
                    p.args, timeout.total_seconds(), output=out)
            except:
                stop_nicely()
                raise
        if p.returncode != 0:
            raise subprocess.CalledProcessError(
                p.returncode, p.args, output=out)
    return out
