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


import json
from datetime import datetime, timedelta, timezone

import pytest
from bs4 import BeautifulSoup

from piwheels.master.charts import (
    nice_ceiling, format_number, time_chart, SERIES_COLORS, LEFT, WIDTH, RIGHT,
    LABEL_GAP)


UTC = timezone.utc


@pytest.fixture()
def times():
    start = datetime(2026, 12, 29, 8, 0, tzinfo=UTC)
    return [start + timedelta(minutes=30 * i) for i in range(13)]


def parse(svg):
    return BeautifulSoup(svg, 'html.parser').svg


@pytest.mark.parametrize('value, expected', [
    (0, (4, 1)),
    (-5, (4, 1)),
    (10, (10, 2)),
    (37, (40, 10)),
    (265, (300, 100)),
    (4400, (5000, 1000)),
    (5400, (6000, 2000)),
    (3.2, (4, 1)),
])
def test_nice_ceiling(value, expected):
    assert nice_ceiling(value) == expected


def test_nice_ceiling_covers_value():
    for value in (1, 7, 13, 99, 101, 999, 1234, 98765):
        top, step = nice_ceiling(value)
        assert top >= value
        assert 3 <= top / step <= 5


@pytest.mark.parametrize('value, expected', [
    (0, '0'),
    (950, '950'),
    (1000, '1k'),
    (9500, '9.5k'),
    (15000, '15k'),
    (2500000, '2.5M'),
    (1.5, '1.5'),
    (2.0, '2'),
])
def test_format_number(value, expected):
    assert format_number(value) == expected


def test_line_chart(times):
    svg = parse(time_chart(times, [
        ('cp311', [10] * 13, 0), ('cp313', [20] * 13, 1)]))
    lines = svg.find_all('polyline', class_='line')
    assert [line['stroke'] for line in lines] == SERIES_COLORS[:2]
    # Hourly time labels, from 08:00 to 14:00
    ticks = [t.get_text() for t in svg.find_all('text', class_='tick')]
    assert [t for t in ticks if ':' in t] == [
        '{:02d}:00'.format(h) for h in range(8, 15)]
    # Direct labels for more than one series
    assert {t.get_text() for t in svg.find_all('text', class_='end-label')} == {
        'cp311', 'cp313'}
    data = json.loads(svg['data-chart'])
    assert data['times'][0] == '08:00'
    assert data['xs'][0] == LEFT and data['xs'][-1] == WIDTH - RIGHT
    assert [s['label'] for s in data['series']] == ['cp311', 'cp313']


def test_single_series_has_no_end_label(times):
    svg = parse(time_chart(times, [('load', [1.0] * 13, 0)], maximum=4))
    assert not svg.find_all('text', class_='end-label')
    assert [t.get_text() for t in svg.find_all('text', class_='tick')
            if ':' not in t.get_text()] == ['0', '1', '2', '3', '4']


def test_stacked_chart(times):
    svg = parse(time_chart(times, [
        ('cp311', [100] * 13, 0), ('cp313', [300] * 13, 1)], stacked=True))
    areas = svg.find_all('polygon', class_='area')
    assert [a['fill'] for a in areas] == SERIES_COLORS[:2]
    # The axis fits the stacked total (400), not the largest series
    ticks = [t.get_text() for t in svg.find_all('text', class_='tick')
             if ':' not in t.get_text()]
    assert ticks[-1] == '400'


def test_chart_handles_missing_values(times):
    values = [None] * 6 + [5] * 7
    svg = parse(time_chart(times, [('a', values, 0), ('b', [None] * 13, 1)]))
    assert len(svg.find('polyline', class_='line')['points'].split()) == 7


def test_chart_uneven_times():
    start = datetime(2026, 12, 29, 8, 0, tzinfo=UTC)
    times = [start, start + timedelta(minutes=10), start + timedelta(hours=1)]
    data = json.loads(parse(time_chart(times, [('a', [1, 2, 3], 0)]))['data-chart'])
    plot_w = WIDTH - RIGHT - LEFT
    assert data['xs'] == [LEFT, round(LEFT + plot_w / 6, 1), WIDTH - RIGHT]


def test_chart_escapes_labels(times):
    svg = time_chart(times, [('<b>', [1] * 13, 0), ('"x"', [2] * 13, 1)])
    parsed = parse(svg)
    assert not parsed.find('b')
    assert json.loads(parsed['data-chart'])['series'][0]['label'] == '<b>'


def test_end_labels_kept_apart(times):
    # Series ending at nearly the same value get labels at least LABEL_GAP
    # apart, so they don't overlap
    svg = parse(time_chart(times, [
        ('cp311', [200] * 13, 0), ('cp313', [201] * 13, 1)]))
    ys = sorted(float(t['y']) for t in svg.find_all('text', class_='end-label'))
    assert ys[1] - ys[0] >= LABEL_GAP
