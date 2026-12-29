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
Defines the :class:`TheSecretary` task; see class for more details.

.. autoclass:: TheSecretary
    :members:
"""

from time import monotonic
from datetime import datetime, timedelta, timezone
from collections import deque, namedtuple

from .. import const, protocols, tasks, transport
from .the_oracle import DbClient


UTC = timezone.utc
IndexTask = namedtuple('IndexTask', ('package', 'timestamp'))


class TheSecretary(tasks.PausingTask):
    """
    This task buffers requests for the scribe, for the purpose of consolidating
    multiple consecutive (duplicate) requests.

    Requests to write the project page for a package (which is a relatively
    expensive operation in terms of database accesses) can come in thick and
    fast, particularly when a new version is being registered with lots of
    files. There's little point in writing the project page 5 times in as many
    seconds, or writing the project page, then the index and project page
    immediately afterward. This class is used to buffer requests for up to a
    minute, allowing us to eliminate many of the duplicate requests.

    The buffer is saved to the rewrites_pending table when the task stops, and
    loaded from it when the task starts. So that a master which stops without
    saving it (killed, or crashed) doesn't rewrite everything in the table
    again, packages are removed from the table once their pages are written
    (or they're dropped from the buffer). While the buffer is small, it's
    also saved every few minutes, so recent requests survive such a stop too.
    """
    name = 'master.the_secretary'

    def __init__(self, config):
        super().__init__(config)
        self.paused = False
        self.buffer = deque()
        self.commands = {}
        if config.dev_mode:
            self.timeout = timedelta(seconds=3)
        else:
            self.timeout = timedelta(minutes=1)
        # The longest handle_output may spend forwarding buffered requests
        # before returning to the task loop (so control messages, such as
        # QUIT, are still handled during a rebuild of every page)
        self.batch_time = 10
        # Packages written (or dropped) since the last update of the
        # rewrites_pending table, to be removed from it
        self.done = set()
        # The buffer is only saved periodically while it's at most this
        # long; saving replaces the whole table, which is too costly for a
        # rebuild of every page (that table is kept up to date by removing
        # packages as they're written instead)
        self.save_limit = 10000
        self.web_queue = self.socket(
            transport.REP, protocol=protocols.the_scribe)
        self.web_queue.bind(config.web_queue)
        self.register(self.web_queue, self.handle_input)
        self.output = self.socket(
            transport.REQ, protocol=reversed(protocols.the_scribe))
        self.output.connect(const.SCRIBE_QUEUE)
        self.every(timedelta(seconds=1), self.handle_output)
        self.every(timedelta(minutes=5), self.save_buffer, run_now=False)
        self.db = DbClient(config, self.logger)

    def close(self):
        # Store the internal buffer in the database (however long it is) ...
        self.logger.info('storing queued jobs')
        self.db.save_rewrites_pending([
            (package, added_at, self.commands[package])
            for package, added_at in self.buffer
        ])
        self.db.close()
        super().close()

    def once(self):
        # ... and re-load it when we next start up
        self.logger.info('loading queued jobs')
        queue = self.db.load_rewrites_pending()
        for item in queue:
            self.buffer.append(IndexTask(item.package, item.added_at))
            self.commands[item.package] = item.command

    def handle_input(self, queue):
        """
        Handle incoming write requests with buffering and de-dupe.

        Some incoming requests (currently "HOME", "SEARCH", "LOG", "DELPKG",
        "DELVER", "DELFILES", and "BOTHNOW") are passed directly through to
        :class:`TheScribe` as these are either sufficiently rare ("HOME",
        "SEARCH") that no benefit is gained by buffering them or sufficiently
        urgent ("DELPKG", "DELVER", "DELFILES", "BOTHNOW", "LOG") that they
        must be acted on immediately. The reply to these is only sent once
        :class:`TheScribe` has acted on them, so clients such as
        :class:`~.the_archivist.TheArchivist` can wait for the pages to be
        written.

        For other requests ("PROJECT" and "BOTH"), requests can come thick
        and fast in the case of multiple file registrations picked up by
        :class:`CloudGazer`. In this case, requests are buffered for a minute
        and de-duplicated; e.g. if several requests are made to re-write the
        project page for package "foo" within that period, they will be
        combined into a single request. After the minute of buffering, the
        request is passed down to :class:`TheScribe`.
        """
        try:
            msg, data = queue.recv_msg()
        except IOError as e:
            self.logger.error(str(e))
        else:
            if msg in ('HOME', 'STATUS', 'SEARCH', 'LOG', 'DELPKG', 'DELVER',
                       'DELFILES', 'BOTHNOW'):
                self.output.send_msg(msg, data)
                if msg in ('DELPKG', 'DELVER', 'DELFILES', 'BOTHNOW'):
                    # Expunge any pending updates of the package from the
                    # buffer as we're going to do them immediately
                    if msg in ('DELPKG', 'BOTHNOW'):
                        package = data
                    else:
                        package, _ = data
                    try:
                        del self.commands[package]
                    except KeyError:
                        pass
                    else:
                        self.done.add(package)
                        for index, entry in enumerate(self.buffer):
                            if entry.package == package:
                                del self.buffer[index]
                                break
                self.output.recv_msg()
            elif msg in ('PROJECT', 'BOTH'):
                package = data
                if package in self.commands:
                    if msg == 'BOTH':
                        # "Upgrade" PROJECT messages to BOTH but leave the
                        # timestamp alone
                        self.commands[package] = msg
                else:
                    self.buffer.append(IndexTask(package, datetime.now(tz=UTC)))
                    self.commands[package] = msg
            queue.send_msg('DONE')

    def handle_output(self):
        """
        Passes buffered requests downstream.

        This sub-task runs periodically to pluck things from the internal
        buffer that have reached the minute delay, and passes them downstream
        to :class:`TheScribe`. The process stops when we run out of things that
        have expired, or after :attr:`batch_time` seconds.

        A rebuild of every page buffers every package at once, so they all
        expire together and take hours to write. Between each one, requests
        already waiting on the input queue are handled, so that clients such
        as :class:`~.slave_driver.SlaveDriver` (which waits for its "LOG"
        requests to be written) aren't blocked until the rebuild finishes.
        """
        now = datetime.now(tz=UTC)
        deadline = monotonic() + self.batch_time
        while (
                not self.paused and
                self.buffer and
                (now - self.buffer[0].timestamp > self.timeout)
        ):
            package = self.buffer.popleft().package
            message = self.commands.pop(package)
            self.output.send_msg(message, package)
            self.output.recv_msg()
            self.done.add(package)
            while self.web_queue.poll(0):
                self.handle_input(self.web_queue)
            if monotonic() >= deadline:
                break
        self.flush_done()

    def flush_done(self):
        """
        Remove the packages written (or dropped from the buffer) since the
        last call from the rewrites_pending table.
        """
        if self.done:
            self.db.delete_rewrites_pending(sorted(self.done))
            self.done.clear()

    def save_buffer(self):
        """
        Save the buffer to the rewrites_pending table, if it's no longer
        than :attr:`save_limit`, so that requests made since the master
        started survive it stopping without saving the buffer.
        """
        if len(self.buffer) <= self.save_limit:
            self.db.save_rewrites_pending([
                (package, added_at, self.commands[package])
                for package, added_at in self.buffer
            ])
            # The table now matches the buffer exactly
            self.done.clear()
