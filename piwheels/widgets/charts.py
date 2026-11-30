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

"Defines some simple bar-chart widgets"

from math import ceil
from bisect import bisect, bisect_left
from itertools import cycle
from datetime import timedelta

import urwid as ur


class RatioBar(ur.Widget):
    """
    A variable sized 1-dimensional ratio chart plotting the differing sizes of
    ABI build queues and results. ABIs are displayed in ascending alphabetic
    order with the relative size of each section indicating the proportion of
    that ABI for the metric measured. The overall size is given in absolute
    terms to the right of the chart.
    """
    _sizing = frozenset([ur.FLOW])
    ignore_focus = True

    def __init__(self, left='┣', right='┫ ', bar='━', sep='╋'):
        super().__init__()
        self.left = left
        self.right = right
        self.bar = bar
        self.sep = sep
        self._parts = None
        self._total = None

    def rows(self, size, focus=False):
        return 1

    def update(self, stats):
        """
        Update the chart with current *stats* which is assumed to be a dict
        mapping part names to their absolute size.
        """
        self._total = sum(stats.values())
        self._parts = sorted(stats.items())
        self._invalidate()

    def render(self, size, focus=False):
        (maxcol,) = size
        if not self._total:
            return ur.SolidCanvas('╌', maxcol, 1)
        total_label = f"{self._total:,}"

        bar_len = maxcol - sum(
            len(s) for s in (self.left, self.right, total_label))
        bar_len -= len(self._parts) - 1  # separators
        if bar_len < len(self._parts):
            # Bar is too short to be useful; just display ▸▸▸
            return ur.SolidCanvas('▸', maxcol, 1)

        part_lens = [
            round(bar_len * n / self._total)
            for part, n in self._parts
        ]
        if sum(part_lens) > bar_len:
            longest_ix = part_lens.index(max(part_lens))
            part_lens[longest_ix] -= 1
        elif sum(part_lens) < bar_len:
            shortest_ix = part_lens.index(min(part_lens))
            part_lens[shortest_ix] += 1
        assert sum(part_lens) == bar_len

        bar = self.sep.join(
            '{0:{fill}^{width}}'.format(part, fill=bar_char, width=part_len)
            if len(part) + 2 <= part_len else bar_char * part_len
            for (part, count), part_len, bar_char
            in zip(self._parts, part_lens, cycle(self.bar))
        )
        s = ''.join((self.left, bar, self.right, total_label))
        text, cs = ur.apply_target_encoding(s)
        return ur.TextCanvas([text], [cs], maxcol=maxcol)


class TrendBar(ur.Widget):
    """
    A variable sized 1-dimensional bar-chart plotting the 1-minute median of a
    metric against its 5-minute median (to indicate direction of movement)
    within a scale either fixed or calculated from the minimum and maximum of
    the data given.
    """
    _sizing = frozenset([ur.FLOW])
    ignore_focus = True

    def __init__(self, minimum=None, maximum=None, format=str, left=' ┣',
                 right='┫ ', back=' ', fore='━', rising='▸', falling='┅',
                 current='•', show_current=False,
                 recent_period=timedelta(minutes=1),
                 history_period=timedelta(minutes=5),
                 label_width=5):
        if not (len(back) == len(fore) == len(rising) == len(falling) == len(current)):
            raise ValueError('back, fore, rising, falling, and current must '
                             'have equal length')
        super().__init__()
        self.minimum = minimum
        self.maximum = maximum
        self.left = left
        self.right = right
        self.back = back
        self.fore = fore
        self.rising = rising
        self.falling = falling
        self.current = current
        self.show_current = show_current
        self.recent_period = recent_period
        self.history_period = history_period
        self.label_width = label_width
        self._format = format
        self._minimum = None
        self._maximum = None
        self._history = None
        self._recent = None
        self._latest = None

    def rows(self, size, focus=False):
        return 1

    def update(self, stats):
        """
        Update the graph with current *stats* which is assumed to be a list
        of (timestamp, reading) tuples in ascending timestamp order.
        """
        if stats:
            # Calculate the overall minimum and maximum of all available stats,
            # then the median of the history range (e.g. last 5 minutes) and
            # the median of the recent range (e.g. last minute)
            timestamps, readings = zip(*stats)
            self._latest = readings[-1]
            values = sorted(readings)
            self._low = values[0]
            self._high = values[-1]
            self._value = readings[-1]
            self._minimum = values[0]  if self.minimum is None else self.minimum
            self._maximum = values[-1] if self.maximum is None else self.maximum
            assert self._maximum >= self._minimum
            values = sorted(
                readings[bisect(timestamps, timestamps[-1] - self.history_period):])
            # Okay, the median_high really ... good enough
            self._history = values[len(values) // 2]
            values = sorted(
                readings[bisect(timestamps, timestamps[-1] - self.recent_period):])
            self._recent = values[len(values) // 2]
        else:
            self._minimum = self._maximum = self._history = self._recent = None
        self._invalidate()

    def render(self, size, focus=False):
        clamp = lambda _min, _max, v: min(_max, max(_min, v))

        (maxcol,) = size
        if self._recent is None:
            # No data; display nothing
            return ur.SolidCanvas('╌', maxcol, 1)
        min_label = '{label:>{width}}'.format(
            label=self._format(self._minimum), width=self.label_width)
        max_label = '{label:<{width}}'.format(
            label=self._format(self._maximum), width=self.label_width)

        bar_range = self._maximum - self._minimum
        if not bar_range:
            # Minimum and maximum are equal; display nothing
            return ur.SolidCanvas('╌', maxcol, 1)

        while True:
            bar_len = maxcol - sum(
                len(s) for s in (min_label, self.left, self.right, max_label))
            bar_len //= len(self.back)
            if bar_len > 4:
                break
            else:
                # Bar is too short to be useful; if the minimum and maximum are
                # trivial attempt to eliminate their labels and if this isn't
                # enough just display >>>>
                if self._minimum == 0:
                    if min_label != '':
                        min_label = ''
                        continue
                    elif self._maximum in (1, 100) and max_label != '':
                        max_label = ''
                        continue
                return ur.SolidCanvas('▸', maxcol, 1)

        pre_len = clamp(0, bar_len, round(bar_len * (
            (min(self._recent, self._history) - self._minimum) / bar_range)))
        post_len = clamp(0, bar_len, round(bar_len * (
            (self._maximum - max(self._recent, self._history)) / bar_range)))
        trend_len = bar_len - (pre_len + post_len)
        while trend_len < 0:
            # Can happen by rounding; knock 1 off the first largest value.
            trend_len += 1
            if pre_len >= post_len:
                pre_len -= 1
            else:
                post_len -= 1

        s = ''.join((
            self.fore * pre_len,
            (
                self.falling if self._recent < self._history else
                self.rising if self._recent > self._history else
                self.fore) * trend_len,
            self.back * post_len,
        ))
        if self.show_current:
            latest_pos = clamp(0, bar_len - 1, round(bar_len * (
                (self._latest - self._minimum) / bar_range)))
            s = s[:latest_pos] + self.current + s[latest_pos + 1:]
        s = ''.join((min_label, self.left, s, self.right, max_label))
        text, cs = ur.apply_target_encoding(s)
        return ur.TextCanvas([text], [cs], maxcol=maxcol)


class GraphBar(ur.Widget):
    """
    A right-to-left scrolling historical bar-chart plotting the median of each
    minute of a metric using unicode chars.

    The label after the bar is produced by *format*, which is either a
    :meth:`str.format` template or a callable accepting keyword arguments.
    Both receive *min* and *max* (the scale of the bar, which is the range of
    the readings unless *minimum* or *maximum* were given), *low* and *high*
    (the actual range of the readings), *first* (the oldest reading) and
    *value* (the latest reading).
    """
    _sizing = frozenset([ur.FLOW])
    ignore_focus = True

    # Upper bound on the number of history bins computed by update(). Without
    # this, a single bogus or out-of-sync timestamp in *stats* (e.g. a slave
    # reporting a clock far in the past or future) can make
    # ceil((timestamps[-1] - timestamps[0]) / delta) enormous, causing update()
    # to iterate for a very long time and freeze the UI. Rendering only ever
    # uses the most recent portion of the history (bounded by the terminal
    # width), so bins beyond this cap would never be displayed anyway.
    max_bins = 1000

    def __init__(self, minimum=None, maximum=None, format=' {min}-{max}',
                 delta=timedelta(minutes=1), chars=' ▁▂▃▄▅▆▇█', bar_align='<'):
        super().__init__()
        self.minimum = minimum
        self.maximum = maximum
        self.delta = delta
        self.chars = chars
        self.bar_align = bar_align
        self._format = format
        self._minimum = None
        self._maximum = None
        self._low = None
        self._high = None
        self._first = None
        self._value = None
        self._history = None

    def rows(self, size, focus=False):
        return 1

    def update(self, stats):
        """
        Update the graph with current *stats* which is assumed to be a list
        of (timestamp, reading) tuples in ascending timestamp order.
        """
        if stats:
            # Calculate the overall minimum and maximum of all available stats,
            # then the median over the deltas of the history range
            timestamps, readings = zip(*stats)
            values = sorted(readings)
            self._low = values[0]
            self._high = values[-1]
            self._first = readings[0]
            self._value = readings[-1]
            self._minimum = values[0]  if self.minimum is None else self.minimum
            self._maximum = values[-1] if self.maximum is None else self.maximum
            assert self._maximum >= self._minimum
            finish = len(timestamps) - 1
            value = readings[finish]
            history = []
            bins = min(
                ceil((timestamps[-1] - timestamps[0]) / self.delta),
                self.max_bins)
            for i in range(bins):
                start = bisect_left(timestamps, timestamps[-1] - i * self.delta)
                values = sorted(readings[start:finish])
                if values:
                    value = values[len(values) // 2]
                history.append(value)
                finish = start
            self._history = history
        else:
            self._minimum = self._maximum = self._history = None
            self._low = self._high = self._first = self._value = None
        self._invalidate()

    def render(self, size, focus=False):
        (maxcol,) = size
        if self._history is None:
            # No data; display nothing
            return ur.SolidCanvas('╌', maxcol, 1)
        if self._minimum == self._maximum:
            # Minimum and maximum are equal; display nothing
            return ur.SolidCanvas('╌', maxcol, 1)

        fields = dict(
            min=self._minimum, max=self._maximum, low=self._low,
            high=self._high, first=self._first, value=self._value)
        if isinstance(self._format, str):
            label = self._format.format(**fields)
        else:
            label = self._format(**fields)
        bar_len = maxcol - len(label)
        if bar_len < 4:
            # Bar is too short to be useful; just display ▸▸▸
            return ur.SolidCanvas('▸', maxcol, 1)

        step = (self._maximum - self._minimum) / len(self.chars)
        bar_ranges = [
            self._minimum + (i * step)
            for i in range(len(self.chars))
        ]
        bar = ''.join(
            self.chars[min(len(self.chars) - 1, bisect_left(bar_ranges, value))]
            for value in reversed(self._history[:bar_len])
        )
        s = '{bar:{bar_align}{bar_len}s}{label}'.format(
            bar=bar, bar_align=self.bar_align, bar_len=bar_len, label=label)
        text, cs = ur.apply_target_encoding(s)
        return ur.TextCanvas([text], [cs], maxcol=maxcol)
