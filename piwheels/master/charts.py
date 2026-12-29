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
Renders the status page's time-series charts as inline SVG, so the page needs
no chart library and nothing external to load.

Each chart carries its data in a ``data-chart`` attribute, which
``status.js`` reads to add a crosshair and tooltip; without JavaScript, the
axes and the tables on the page still give the values.
"""

import json
import math
from datetime import timedelta
from html import escape


WIDTH = 640
HEIGHT = 200
# Plot area margins: room for y-axis labels on the left, end-of-line series
# labels on the right, and time labels below
LEFT = 48
RIGHT = 56
TOP = 10
BOTTOM = 24
# Minimum vertical gap between end-of-line labels
LABEL_GAP = 20

# Categorical slots, in fixed order: a series keeps its slot (by ABI, for
# instance) whatever else is on the chart
SERIES_COLORS = ['#257de0', '#f47230', '#00b894', '#f2a600']


def nice_ceiling(value):
    """
    Return a "nice" upper bound for an axis that will show *value*, and the
    step between its ticks, e.g. 37 becomes (40, 10). Uses 3 to 5 steps,
    whichever fits the data most closely.
    """
    if value <= 0:
        return 4, 1
    best = None
    for ticks in (5, 4, 3):
        raw = value / ticks
        magnitude = 10 ** math.floor(math.log10(raw))
        for mult in (1, 2, 2.5, 5, 10):
            step = mult * magnitude
            if step * ticks >= value:
                break
        if float(step).is_integer():
            step = int(step)
        if best is None or step * ticks < best[0]:
            best = (step * ticks, step)
    return best


def format_number(value):
    """
    Compact axis label for *value*: 1,500 becomes "1.5k". Short labels leave
    room for larger text on narrow screens.
    """
    if abs(value) >= 1_000_000:
        return '{:g}M'.format(round(value / 1_000_000, 1))
    if abs(value) >= 1000:
        return '{:g}k'.format(round(value / 1000, 1))
    if isinstance(value, float) and not value.is_integer():
        return '{:g}'.format(round(value, 1))
    return '{:,}'.format(int(value))


def time_chart(timestamps, series, *, stacked=False, minimum=None,
               maximum=None, unit=''):
    """
    Return the SVG markup for a chart of *series* over *timestamps* (a list of
    timezone-aware datetimes).

    Points are placed by their timestamps, so uneven spacing (or a gap after
    a restart) is drawn as it happened. *series* is a list of
    ``(label, values, slot)`` tuples, where *slot*
    picks the series' color from :data:`SERIES_COLORS`. With *stacked*, the
    series are drawn as stacked areas (for parts of a whole, like the queue
    by ABI); otherwise as lines. *minimum* and *maximum* fix the y-axis
    range, which otherwise starts at zero and fits the data. *unit* is
    appended to values in the tooltip.
    """
    n = len(timestamps)
    plot_w = WIDTH - LEFT - RIGHT
    plot_h = HEIGHT - TOP - BOTTOM
    if stacked:
        tops = []
        running = [0] * n
        for label, values, slot in series:
            running = [r + (v or 0) for r, v in zip(running, values)]
            tops.append(running)
        peak = max((max(t) for t in tops), default=0)
    else:
        peak = max(
            (max(v for v in values if v is not None)
             for label, values, slot in series
             if any(v is not None for v in values)),
            default=0)
    low = 0 if minimum is None else minimum
    if maximum is None:
        span, step = nice_ceiling(peak - low)
        high = low + span
    else:
        high = maximum
        step = (high - low) / 4

    start, finish = timestamps[0], timestamps[-1]
    duration = max((finish - start).total_seconds(), 1)

    def x(i):
        return LEFT + plot_w * (timestamps[i] - start).total_seconds() / duration

    def y(v):
        v = min(max(v, low), high)
        return TOP + plot_h * (1 - (v - low) / (high - low))

    parts = []
    # Gridlines and y-axis labels
    tick = low
    while tick <= high + step / 1000:
        ty = y(tick)
        parts.append(
            '<line class="grid" x1="{}" x2="{}" y1="{:.1f}" y2="{:.1f}"/>'
            .format(LEFT, WIDTH - RIGHT, ty, ty))
        parts.append(
            '<text class="tick" x="{}" y="{:.1f}" text-anchor="end" '
            'dy="0.32em">{}</text>'.format(LEFT - 6, ty, format_number(tick)))
        tick += step
    # Time labels on the hour
    hour = start.replace(minute=0, second=0, microsecond=0)
    if hour < start:
        hour += timedelta(hours=1)
    while hour <= finish:
        hx = LEFT + plot_w * (hour - start).total_seconds() / duration
        parts.append(
            '<text class="tick" x="{:.1f}" y="{}" text-anchor="middle">'
            '{:%H:%M}</text>'.format(hx, HEIGHT - 6, hour))
        hour += timedelta(hours=1)
    # Data
    if stacked:
        bottom = [0] * n
        for (label, values, slot), top in zip(series, tops):
            color = SERIES_COLORS[slot]
            upper = ' '.join(
                '{:.1f},{:.1f}'.format(x(i), y(v)) for i, v in enumerate(top))
            lower = ' '.join(
                '{:.1f},{:.1f}'.format(x(i), y(v))
                for i, v in reversed(list(enumerate(bottom))))
            parts.append(
                '<polygon class="area" fill="{}" points="{} {}"/>'
                .format(color, upper, lower))
            # A surface-coloured edge separates each band from the next
            parts.append(
                '<polyline class="band-edge" points="{}"/>'.format(upper))
            bottom = top
        ends = [(label, top[-1], slot)
                for (label, values, slot), top in zip(series, tops)]
        # Label each band at the middle of its last segment
        mids = []
        prev = 0
        for label, top_value, slot in ends:
            mids.append((label, (prev + top_value) / 2, slot))
            prev = top_value
        ends = mids
    else:
        for label, values, slot in series:
            color = SERIES_COLORS[slot]
            points = ' '.join(
                '{:.1f},{:.1f}'.format(x(i), y(v))
                for i, v in enumerate(values) if v is not None)
            parts.append(
                '<polyline class="line" stroke="{}" points="{}"/>'
                .format(color, points))
        ends = [(label, values[-1], slot) for label, values, slot in series
                if values and values[-1] is not None]
    parts.append(
        '<line class="axis" x1="{}" x2="{}" y1="{}" y2="{}"/>'
        .format(LEFT, WIDTH - RIGHT, TOP + plot_h, TOP + plot_h))
    # Direct labels at the right-hand end, nudged apart so they don't
    # collide (a single series needs none: the chart's title names it)
    if len(series) > 1:
        placed = []
        for label, value, slot in sorted(ends, key=lambda e: e[1]):
            ly = y(value)
            # Room for the larger text used on narrow screens
            if placed and placed[-1] - ly < LABEL_GAP:
                ly = placed[-1] - LABEL_GAP
            placed.append(ly)
            parts.append(
                '<text class="end-label" x="{}" y="{:.1f}" dy="0.32em">{}'
                '</text>'.format(WIDTH - RIGHT + 6, ly, escape(label)))
    # Crosshair, positioned by status.js
    parts.append(
        '<line class="crosshair" x1="0" x2="0" y1="{}" y2="{}"/>'
        .format(TOP, TOP + plot_h))
    data = {
        'left': LEFT, 'right': WIDTH - RIGHT, 'width': WIDTH,
        'xs': [round(x(i), 1) for i in range(n)],
        'times': ['{:%H:%M}'.format(ts) for ts in timestamps],
        'unit': unit,
        'series': [
            {'label': label, 'color': SERIES_COLORS[slot],
             'values': list(values)}
            for label, values, slot in series
        ],
    }
    return (
        '<svg class="chart" viewBox="0 0 {w} {h}" role="img" '
        'preserveAspectRatio="xMidYMid meet" data-chart="{data}">{body}'
        '</svg>'.format(
            w=WIDTH, h=HEIGHT, data=escape(json.dumps(data)),
            body=''.join(parts)))
