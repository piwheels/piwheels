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


from datetime import datetime, timedelta, timezone

import pytest

# The monitor's optional dependency isn't in every test environment
pytest.importorskip('urwid')

from piwheels import widgets as wdg
from piwheels.states import MasterStats
from piwheels.monitor.states import MasterState, SlaveState
from piwheels.monitor.tui.statsbox import (
    short_size, free_label, MasterStatsBox, SlaveStatsBox, LOAD_FORMAT,
    TEMPERATURE_FORMAT, DOWNLOADS_FORMAT, queue_label, queue_total,
)


UTC = timezone.utc
GB = 2**30
TB = 2**40


def render(widget, width=60):
    canvas = widget.render((width,))
    return b''.join(canvas.text).decode('utf-8')


def label(widget, width=60):
    # The bar, then the label at the end of the row
    return render(widget, width)


def readings(*values, start=datetime(2026, 1, 1, tzinfo=UTC)):
    return [
        (start + timedelta(minutes=i), value)
        for i, value in enumerate(values)
    ]


def test_short_size():
    assert short_size(0) == '0 B'
    assert short_size(512) == '512 B'
    assert short_size(1.5 * GB) == '1.5 GB'
    assert short_size(9.94 * GB) == '9.9 GB'
    assert short_size(50 * GB) == '50 GB'
    assert short_size(1 * TB) == '1.0 TB'
    assert short_size(950 * GB) == '950 GB'


def test_free_label():
    assert free_label(value=974 * GB, max=1 * TB) == ' 50 GB free / 1.0 TB'
    assert free_label(value=3 * GB, max=4 * GB) == ' 1.0 GB free / 4.0 GB'


def test_graph_bar_format_fields():
    bar = wdg.GraphBar(
        minimum=0, maximum=100,
        format=' {value} {low}-{high} ({min}-{max}) from {first}')
    bar.update(readings(20, 50, 30))
    assert label(bar).endswith(' 30 20-50 (0-100) from 20')


def test_graph_bar_format_callable():
    bar = wdg.GraphBar(minimum=0, format=lambda **kw: ' {value}/{max}'.format(**kw))
    bar.update(readings(20, 50, 30))
    assert label(bar).endswith(' 30/50')


def test_graph_bar_no_data():
    bar = wdg.GraphBar(format=LOAD_FORMAT)
    bar.update(())
    assert render(bar, 10) == '╌' * 10


def test_load_label():
    bar = wdg.GraphBar(minimum=0.0, maximum=4.0, format=LOAD_FORMAT)
    bar.update(readings(0.5, 3.25, 1.2))
    # The latest reading and the peak, not the fixed 4.0 scale
    assert label(bar).endswith(' 1.2 (max 3.2)')


def test_temperature_label():
    bar = wdg.GraphBar(minimum=40, maximum=80, format=TEMPERATURE_FORMAT)
    bar.update(readings(48.0, 61.2, 55.4))
    # The latest reading and the actual range, not the fixed 40-80 scale
    assert label(bar).endswith(' 55°C (48-61)')


def test_downloads_label():
    bar = wdg.GraphBar(minimum=0, format=DOWNLOADS_FORMAT)
    bar.update(readings(1200, 5678, 1234))
    assert label(bar).endswith(' 1,234 (max 5,678)')


def master_stats(**kwargs):
    stats = {
        'timestamp':            datetime(2026, 1, 1, tzinfo=UTC),
        'packages_built':       0,
        'builds_last_hour':     {},
        'builds_time':          timedelta(0),
        'builds_size':          0,
        'builds_pending':       {},
        'new_last_hour':        0,
        'files_count':          0,
        'downloads_last_hour':  100,
        'downloads_last_month': 0,
        'downloads_all':        0,
        'disk_size':            1 * TB,
        'disk_free':            50 * GB,
        'mem_size':             4 * GB,
        'mem_free':             1 * GB,
        'swap_size':            2 * GB,
        'swap_free':            2 * GB,
        'load_average':         1.0,
        'cpu_temp':             50.0,
    }
    stats.update(kwargs)
    return MasterStats(**stats)


def master_state(*stats):
    state = MasterState()
    state.board_revision = 'c03111'
    state.board_serial = '1234'
    state.os_name = 'Debian'
    state.os_version = '13'
    state.stats.extend(stats)
    return state


def test_master_stats_box():
    box = MasterStatsBox()
    box.update(master_state(
        master_stats(new_last_hour=530),
        master_stats(timestamp=datetime(2026, 1, 1, 0, 1, tzinfo=UTC),
                     new_last_hour=412,
                     archive_size=4 * TB, archive_free=300 * GB)))
    assert label(box.releases_bar).endswith(' 412 (max 530)')
    assert label(box.disk_bar).endswith(' 50 GB free / 1.0 TB')
    assert label(box.memory_bar).endswith(' 1.0 GB free / 4.0 GB')
    assert label(box.archive_bar).endswith(' 300 GB free / 4.0 TB')


def test_master_stats_box_no_archive():
    box = MasterStatsBox()
    box.update(master_state(master_stats()))
    assert render(box.archive_bar, 10) == '╌' * 10


def test_master_stats_box_no_stats():
    box = MasterStatsBox()
    box.update(master_state())
    assert render(box.releases_bar, 10) == '╌' * 10
    assert render(box.queue_graph, 10) == '╌' * 10


def test_master_state_archive_alert():
    now = datetime.now(tz=UTC)
    healthy = dict(timestamp=now, builds_last_hour={'cp311': 1},
                   disk_free=500 * GB)
    state = master_state(master_stats(**healthy))
    state.first_seen = state.last_seen = now
    assert state.state != 'alert'
    state.stats.append(master_stats(
        archive_size=4 * TB, archive_free=500 * GB, **healthy))
    assert state.state != 'alert'
    state.stats.append(master_stats(
        archive_size=4 * TB, archive_free=100 * GB, **healthy))
    assert state.state == 'alert'


def test_slave_stats_box():
    state = SlaveState(1)
    state.board_revision = 'c03111'
    state.board_serial = '1234'
    state.os_name = 'Debian'
    state.os_version = '13'
    state.py_version = '3.13'
    state.platform = 'linux_armv7l'
    timestamp = datetime(2026, 1, 1, tzinfo=UTC)
    state.update(timestamp, 'STATS', [
        timestamp, 32 * GB, int(1.5 * GB), 4 * GB, 2 * GB, 0, 0, 0.8, 60.0])
    box = SlaveStatsBox()
    box.update(state)
    assert label(box.disk_bar).endswith(' 1.5 GB free / 32 GB')
    assert label(box.memory_bar).endswith(' 2.0 GB free / 4.0 GB')


def test_queue_label():
    assert queue_label(value=12345, first=11145) == ' 12,345 (+1,200)'
    assert queue_label(value=900, first=1000) == ' 900 (-100)'
    assert queue_label(value=5, first=5) == ' 5 (+0)'


def test_queue_total():
    t = datetime(2026, 1, 1, tzinfo=UTC)
    assert list(queue_total([
        master_stats(timestamp=t, builds_pending={'cp311': 10, 'cp313': 5}),
        master_stats(timestamp=t, builds_pending={}),
    ])) == [(t, 15), (t, 0)]


def test_master_stats_box_queue_trend():
    box = MasterStatsBox()
    box.update(master_state(*(
        master_stats(timestamp=datetime(2026, 1, 1, 0, i, tzinfo=UTC),
                     builds_pending={'cp311': 1000 - i * 10, 'cp313': 500})
        for i in range(30)
    )))
    # Shrinking from 1,500 to 1,210 over the history shown
    assert label(box.queue_graph).endswith(' 1,210 (-290)')
