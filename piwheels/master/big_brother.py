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
Defines the :class:`BigBrother` task; see class for more details.

.. autoclass:: BigBrother
    :members:
"""

import os
from pathlib import Path
from collections import deque
from datetime import datetime, timedelta, timezone

from .. import const, protocols, transport, tasks, info, states
from ..archive import archive_mounted
from .the_oracle import DbClient


UTC = timezone.utc
# The spacing of readings sent to TheScribe for the status page
STATUS_INTERVAL = timedelta(minutes=5)


class BigBrother(tasks.PausingTask):
    """
    This task periodically queries the database and output file-system for
    various statistics like the number of packages known to the system, the
    number built, the number of packages built in the last hour, the remaining
    file-system space, etc. These statistics are written to the internal
    "status" queue which :meth:`~.PiWheelsMaster.main_loop` uses to pass
    statistics to any listening monitors.
    """
    name = 'master.big_brother'

    def __init__(self, config):
        super().__init__(config, control_protocol=protocols.big_brother_control)
        self.paused = False
        self.init_stats = True
        self.output_path = Path(config.output_path)
        if config.archive_dir is None:
            self.archive_dir = None
        else:
            self.archive_dir = Path(config.archive_dir)
        self.history = deque(maxlen=const.MASTER_STATS_HISTORY)
        self.stats = states.MasterStats(**{
            'timestamp':             datetime.now(tz=UTC),
            'packages_built':        0,
            'builds_last_hour':      {},
            'builds_time':           timedelta(0),
            'builds_size':           0,
            'builds_pending':        {},
            'new_last_hour':         0,
            'files_count':           0,
            'downloads_last_hour':   0,
            'downloads_last_month':  0,
            'downloads_all':         0,
            'disk_size':             0,
            'disk_free':             0,
            'mem_size':              0,
            'mem_free':              0,
            'swap_size':             0,
            'swap_free':             0,
            'cpu_temp':              0.0,
            'load_average':          0.0,
        })
        stats_queue = self.socket(
            transport.PULL, protocol=protocols.big_brother)
        stats_queue.bind(config.stats_queue)
        self.register(stats_queue, self.handle_stats)
        self.status_queue = self.socket(
            transport.PUSH, protocol=protocols.monitor_stats)
        self.status_queue.hwm = 10
        self.status_queue.connect(const.INT_STATUS_QUEUE)
        self.web_queue = self.socket(
            transport.REQ, protocol=reversed(protocols.the_scribe))
        self.web_queue.connect(config.web_queue)
        # The search index query is slow, and the task can't handle anything
        # else (including quitting) while it runs, so don't run it straight
        # away on start up; the existing index is fine until the first run
        self.every(timedelta(minutes=60), self.update_search_index,
                   run_now=False)
        self.every(timedelta(seconds=60), self.update_homepage)
        # The history starts empty, so there's nothing to show straight away
        self.every(timedelta(hours=1), self.update_status_page,
                   run_now=False)
        self.every(timedelta(seconds=10), self.update_stats)
        if self.archive_dir is not None:
            # Less often than the other stats as this is a round-trip to the
            # archive server
            self.every(timedelta(seconds=60), self.update_archive_stats)
        self.db = DbClient(config, self.logger)

    def close(self):
        self.db.close()
        super().close()

    def handle_control(self, queue):
        """
        Handle incoming requests to the internal control queue.

        This just adds handling for the custom STATS verb to replay the master
        stats history.
        """
        try:
            super().handle_control(queue)
        except tasks.TaskControl as ctrl:
            if ctrl.msg == 'STATS':
                for stats in self.replay_history():
                    self.status_queue.send_msg('STATS', stats.as_message())
            else:
                raise  # pragma: no cover

    def handle_stats(self, queue):
        try:
            msg, data = queue.recv_msg()
        except IOError as e:
            self.logger.error(str(e))
        else:
            if msg == 'STATFS':
                disk_size, disk_free = data
                self.stats = self.stats._replace(
                    disk_free=disk_free, disk_size=disk_size)
            elif msg == 'STATBQ':
                self.stats = self.stats._replace(builds_pending=data)
            elif msg == 'LOGDOWNLOAD':
                self.stats = self.stats._replace(
                    downloads_all=self.stats.downloads_all + data)
            elif msg == 'HOME':
                # Forced rebuild from Mr. Chase
                self.force(self.update_search_index)
                self.force(self.update_homepage)

    def replay_history(self, recent=100, interval=timedelta(minutes=1)):
        """
        Yield the stats history to replay to a newly attached monitor: the
        last *recent* readings in full, and one reading per *interval* before
        that. Replaying hours of readings in full could overflow the queues
        to the monitor, and its graphs only plot the median of each minute
        anyway.
        """
        start_recent = len(self.history) - recent
        last = None
        for index, stats in enumerate(self.history):
            if (index >= start_recent or last is None or
                    stats.timestamp - last >= interval):
                last = stats.timestamp
                yield stats

    def update_search_index(self):
        if not self.paused:
            self.web_queue.send_msg('SEARCH', self.db.get_search_index())
            self.web_queue.recv_msg()

    def update_homepage(self):
        if not self.paused:
            if self.init_stats:
                self.init_stats = False
                self.stats = self.stats._replace(
                    **self.db.get_initial_statistics())
            self.stats = self.stats._replace(
                timestamp=datetime.now(tz=UTC), **self.db.get_statistics())
            self.web_queue.send_msg('HOME', self.stats.as_message())
            self.web_queue.recv_msg()

    def update_status_page(self):
        """
        Send the stats history to :class:`TheScribe` for the status page, at
        one reading per :data:`STATUS_INTERVAL` (plenty for its graphs, and
        keeps the message small).
        """
        if not self.paused and self.history:
            history = list(self.replay_history(
                recent=1, interval=STATUS_INTERVAL))
            self.web_queue.send_msg(
                'STATUS', [stats.as_message() for stats in history])
            self.web_queue.recv_msg()

    def update_stats(self):
        if not self.paused:
            mem_size, mem_free = info.get_mem_stats()
            swap_size, swap_free = info.get_swap_stats()
            self.stats = self.stats._replace(
                timestamp=datetime.now(tz=UTC), mem_size=mem_size,
                mem_free=mem_free, swap_size=swap_size, swap_free=swap_free,
                cpu_temp=info.get_cpu_temp(), load_average=os.getloadavg()[0])
            self.history.append(self.stats)
            self.status_queue.send_msg('STATS', self.stats.as_message())

    def update_archive_stats(self):
        """
        Record the size and free space of the archive server's disk, or zero
        for both if the archive isn't mounted.
        """
        if archive_mounted(self.archive_dir, self.output_path):
            try:
                archive_size, archive_free = info.get_disk_stats(
                    str(self.archive_dir))
            except OSError as exc:
                self.logger.warning(
                    'failed to read archive disk stats: %s', exc)
                archive_size = archive_free = 0
        else:
            archive_size = archive_free = 0
        self.stats = self.stats._replace(
            archive_size=archive_size, archive_free=archive_free)

    def replay_stats(self):
        self._ctrl('STATS')
