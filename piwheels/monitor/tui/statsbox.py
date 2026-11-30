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

"Defines the stats boxes for the master and slaves"

from datetime import timedelta
from operator import attrgetter

from piwheels import widgets as wdg
from piwheels.format import format_size, format_timedelta


def extract(stats, attr):
    """
    Extract the named *attr* from *stats*, a sequence of :class:`MasterStats`
    or :class:`SlaveStats` instances returning a generator of ``(timestamp,
    attr)`` pairs.
    """
    value = attrgetter(attr)
    return ((s.timestamp, value(s)) for s in stats)


def invert(stats, attr, size_attr):
    """
    Similar to :func:`extract` this returns the named *attr* from *stats*, a
    sequence of :class:`MasterStats` or :class:`SlaveStats` instances. However,
    rather than returning the value of *attr* verbatim, it returns the result
    of subtracting *attr* from *size_attr*. This can be used to return usage of
    a resource from its free value, for instance.
    """
    value = attrgetter(attr)
    size = attrgetter(size_attr)
    return ((s.timestamp, size(s) - value(s)) for s in stats)


def short_size(size):
    """
    Format *size* (in bytes) compactly, but with a decimal place for values
    under 10 (in whatever unit is chosen) where rounding would lose too much
    precision, e.g. "1.5 GB" rather than "2 GB".
    """
    label = format_size(size, template='{size:.1f} {suffix}')
    number, suffix = label.split(' ')
    if float(number) >= 10:
        return format_size(size)
    return label


def free_label(*, value, max, **kwargs):
    """
    Label for a usage bar of a resource (disk, memory) whose *value* is
    the amount used and *max* the total, showing the amount free and the
    total, e.g. " 50 GB free / 1.0 TB".
    """
    return ' {} free / {}'.format(short_size(max - value), short_size(max))


def usage_bar(**kwargs):
    """
    Construct a :class:`GraphBar` showing usage of a resource, labelled with
    :func:`free_label`.
    """
    return wdg.GraphBar(minimum=0, format=free_label, **kwargs)


# The latest reading, then the actual range (or peak) of the readings, as the
# bars' fixed scales (e.g. 0-4 for load) don't say anything about the data
LOAD_FORMAT = ' {value:.1f} (max {high:.1f})'
TEMPERATURE_FORMAT = ' {value:.0f}°C ({low:.0f}-{high:.0f})'
DOWNLOADS_FORMAT = ' {value:,} (max {high:,})'
RELEASES_FORMAT = DOWNLOADS_FORMAT


def queue_label(*, value, first, **kwargs):
    """
    Label for the build queue graph: the current size and its change over
    the history shown, so it's clear whether the queue is growing or
    shrinking.
    """
    return ' {:,} ({:+,})'.format(value, value - first)


def queue_total(stats):
    """
    Returns ``(timestamp, total)`` pairs of the build queue size across all
    ABIs from *stats*, a sequence of :class:`MasterStats`.
    """
    return ((s.timestamp, sum(s.builds_pending.values())) for s in stats)


class MasterStatsBox(wdg.WidgetWrap):
    def __init__(self):
        self.board_label = wdg.Text('-')
        self.serial_label = wdg.Text('-')
        self.os_label = wdg.Text('-')
        self.load_bar = wdg.GraphBar(
            minimum=0.0, maximum=4.0, format=LOAD_FORMAT)
        self.temperature_bar = wdg.GraphBar(
            minimum=40, maximum=80, format=TEMPERATURE_FORMAT)
        self.disk_bar = usage_bar()
        self.archive_bar = usage_bar()
        self.memory_bar = usage_bar()
        self.builds_bar = wdg.RatioBar()
        self.queue_bar = wdg.RatioBar()
        self.downloads_bar = wdg.GraphBar(minimum=0, format=DOWNLOADS_FORMAT)
        self.releases_bar = wdg.GraphBar(minimum=0, format=RELEASES_FORMAT)
        # No fixed minimum: the queue's changes are small next to its size,
        # so the graph scales to the range of the readings to show them. Each
        # character is 10 minutes, so the graph covers the hours of history
        # that its label's change is measured over
        self.queue_graph = wdg.GraphBar(
            format=queue_label, delta=timedelta(minutes=10))
        self.builds_size_label = wdg.Text('-')
        self.builds_time_label = wdg.Text('-')
        self.files_count_label = wdg.Text('-')
        super().__init__(
            wdg.AttrMap(
                wdg.LineBox(
                    wdg.Columns([
                        (12, wdg.Pile([
                            wdg.Text('Board'),
                            wdg.Text('Serial #'),
                            wdg.Text('OS'),
                            wdg.Text('Build Size'),
                            wdg.Text('Build Time'),
                            wdg.Text('File Count'),
                            wdg.Text('Queue'),
                            wdg.Text(''),
                            wdg.Text(''),
                        ])),
                        wdg.Pile([
                            self.board_label,
                            self.serial_label,
                            self.os_label,
                            self.builds_size_label,
                            self.builds_time_label,
                            self.files_count_label,
                            self.queue_bar,
                            wdg.Text(''),
                            wdg.Text(''),
                        ]),
                        (12, wdg.Pile([
                            wdg.Text('Releases/hr'),
                            wdg.Text('Builds/hr'),
                            wdg.Text('Queue trend'),
                            wdg.Text('Downloads/hr'),
                            wdg.Text('Temperature'),
                            wdg.Text('Load Avg'),
                            wdg.Text('Disk'),
                            wdg.Text('Archive'),
                            wdg.Text('Memory'),
                        ])),
                        wdg.Pile([
                            self.releases_bar,
                            self.builds_bar,
                            self.queue_graph,
                            self.downloads_bar,
                            self.temperature_bar,
                            self.load_bar,
                            self.disk_bar,
                            self.archive_bar,
                            self.memory_bar,
                        ]),
                    ], dividechars=1),
                ),
                'dialog',
            )
        )

    def update(self, state):
        if state.board_info:
            self.board_label.set_text('{} ({})'.format(
                state.board_info, state.board_revision))
        else:
            self.board_label.set_text(state.board_revision)
        self.serial_label.set_text(state.board_serial)
        self.os_label.set_text('{} {}'.format(state.os_name, state.os_version))
        if not state.stats:
            self.disk_bar.update(())
            self.archive_bar.update(())
            self.memory_bar.update(())
            self.queue_bar.update({})
            self.builds_bar.update({})
            self.downloads_bar.update(())
            self.releases_bar.update(())
            self.queue_graph.update(())
            self.load_bar.update(())
            self.temperature_bar.update(())
            self.builds_size_label.set_text('-')
            self.builds_time_label.set_text('-')
            self.files_count_label.set_text('-')
        else:
            latest = state.stats[-1]
            self.disk_bar.maximum = latest.disk_size
            self.memory_bar.maximum = latest.mem_size
            self.disk_bar.update(invert(state.stats, 'disk_free', 'disk_size'))
            self.memory_bar.update(invert(state.stats, 'mem_free', 'mem_size'))
            if latest.archive_size:
                # Only the stats from while the archive was mounted
                archive_stats = [s for s in state.stats if s.archive_size]
                self.archive_bar.maximum = latest.archive_size
                self.archive_bar.update(
                    invert(archive_stats, 'archive_free', 'archive_size'))
            else:
                # No archive configured, or it isn't mounted
                self.archive_bar.update(())
            self.queue_bar.update(filter_stats(state.stats[-1].builds_pending))
            self.builds_bar.update(filter_stats(state.stats[-1].builds_last_hour))
            self.downloads_bar.update(extract(state.stats, 'downloads_last_hour'))
            # Versions PyPI released in the last hour, as recorded by
            # CloudGazer (so this drops if CloudGazer falls behind)
            self.releases_bar.update(extract(state.stats, 'new_last_hour'))
            self.queue_graph.update(queue_total(state.stats))
            self.load_bar.update(extract(state.stats, 'load_average'))
            self.temperature_bar.update(extract(state.stats, 'cpu_temp'))
            self.builds_size_label.set_text(format_size(latest.builds_size))
            self.builds_time_label.set_text(format_timedelta(latest.builds_time))
            self.files_count_label.set_text('{:,}'.format(latest.files_count))


def filter_stats(stats: dict[str, int]) -> dict[str, int]:
    """
    Filter the *stats* dict to only include ABIs with a positive count.
    """
    return {
        key: value
        for key, value in stats.items()
        if value > 0
    }


class SlaveStatsBox(wdg.WidgetWrap):
    def __init__(self):
        self.board_label = wdg.Text('-')
        self.serial_label = wdg.Text('-')
        self.python_label = wdg.Text('-')
        self.os_label = wdg.Text('-')
        self.clock_label = wdg.Text('-')
        self.load_bar = wdg.GraphBar(
            minimum=0.0, maximum=4.0, delta=timedelta(seconds=15),
            format=LOAD_FORMAT)
        self.temperature_bar = wdg.GraphBar(
            minimum=40, maximum=80, delta=timedelta(seconds=15),
            format=TEMPERATURE_FORMAT)
        self.disk_bar = usage_bar(delta=timedelta(seconds=15))
        self.memory_bar = usage_bar(delta=timedelta(seconds=15))
        super().__init__(
            wdg.AttrMap(
                wdg.LineBox(
                    wdg.Columns([
                        (11, wdg.Pile([
                            wdg.Text('Board'),
                            wdg.Text('Serial #'),
                            wdg.Text('OS'),
                            wdg.Text('Python'),
                            wdg.Text('Clock Delta'),
                        ])),
                        wdg.Pile([
                            self.board_label,
                            self.serial_label,
                            self.os_label,
                            self.python_label,
                            self.clock_label,
                        ]),
                        (11, wdg.Pile([
                            wdg.Text('Temperature'),
                            wdg.Text('Load Avg'),
                            wdg.Text('Disk'),
                            wdg.Text('Memory'),
                        ])),
                        wdg.Pile([
                            self.temperature_bar,
                            self.load_bar,
                            self.disk_bar,
                            self.memory_bar,
                        ]),
                    ], dividechars=1)
                ),
                'dialog'
            )
        )

    def update(self, state):
        if state.board_info:
            self.board_label.set_text('{} ({})'.format(
                state.board_info, state.board_revision))
        else:
            self.board_label.set_text(state.board_revision)
        self.serial_label.set_text(state.board_serial)
        self.os_label.set_text('{} {}'.format(state.os_name, state.os_version))
        self.python_label.set_text('{} (on {})'.format(
            state.py_version, state.platform))
        if not state.stats:
            self.clock_label.set_text('-')
            self.disk_bar.update(())
            self.memory_bar.update(())
            self.load_bar.update(())
            self.temperature_bar.update(())
        else:
            self.clock_label.set_text(format_timedelta(state.clock_skew))
            latest = state.stats[-1]
            self.disk_bar.maximum = latest.disk_size
            self.memory_bar.maximum = latest.mem_size
            self.disk_bar.update(invert(state.stats, 'disk_free', 'disk_size'))
            self.memory_bar.update(invert(state.stats, 'mem_free', 'mem_size'))
            self.load_bar.update(extract(state.stats, 'load_average'))
            self.temperature_bar.update(extract(state.stats, 'cpu_temp'))
