// Adds a crosshair and tooltip to the status page's charts. The charts are
// static SVG written by the scribe; each carries its data in a data-chart
// attribute. Without this script the axes and tables still give the values.
(function () {
  'use strict';

  function formatValue(value, unit) {
    if (value === null || value === undefined) return '-';
    var text = Number.isInteger(value) ?
      value.toLocaleString('en-GB') :
      value.toLocaleString('en-GB', {maximumFractionDigits: 1});
    return text + unit;
  }

  function setup(svg) {
    var data = JSON.parse(svg.dataset.chart);
    var wrap = svg.parentNode;
    var tooltip = wrap.querySelector('.chart-tooltip');
    var crosshair = svg.querySelector('.crosshair');
    var count = data.times.length;

    function hide() {
      tooltip.hidden = true;
      crosshair.style.visibility = 'hidden';
    }

    function show(event) {
      var box = svg.getBoundingClientRect();
      var scale = box.width / data.width;
      var px = (event.clientX - box.left) / scale;
      if (px < data.left || px > data.right) { hide(); return; }
      // Snap to the nearest reading
      var index = 0;
      for (var i = 1; i < count; i++) {
        if (Math.abs(data.xs[i] - px) < Math.abs(data.xs[index] - px)) {
          index = i;
        }
      }
      var x = data.xs[index];
      crosshair.setAttribute('x1', x);
      crosshair.setAttribute('x2', x);
      crosshair.style.visibility = 'visible';

      // Built with DOM methods only, never innerHTML
      while (tooltip.firstChild) tooltip.removeChild(tooltip.firstChild);
      var time = document.createElement('div');
      time.className = 'time';
      time.textContent = data.times[index];
      tooltip.appendChild(time);
      data.series.forEach(function (series) {
        var row = document.createElement('div');
        var swatch = document.createElement('span');
        swatch.className = 'swatch';
        swatch.style.backgroundColor = series.color;
        var value = document.createElement('strong');
        value.textContent = formatValue(series.values[index], data.unit);
        row.appendChild(swatch);
        row.appendChild(value);
        if (data.series.length > 1) {
          row.appendChild(document.createTextNode(' ' + series.label));
        }
        tooltip.appendChild(row);
      });
      tooltip.hidden = false;
      var left = x * scale + 12;
      if (left + tooltip.offsetWidth > box.width) {
        left = x * scale - tooltip.offsetWidth - 12;
      }
      tooltip.style.left = left + 'px';
    }

    svg.addEventListener('pointermove', show);
    svg.addEventListener('pointerleave', hide);
  }

  document.querySelectorAll('svg.chart[data-chart]').forEach(setup);
})();
