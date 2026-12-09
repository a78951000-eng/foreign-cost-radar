(() => {
  "use strict";
  const plot = document.getElementById('ledgerChartPlot');
  const note = document.getElementById('ledgerChartNote');
  const picker = document.getElementById('ledgerChartDate');
  const legend = document.getElementById('ledgerChartSeries');
  const reading = document.getElementById('ledgerChartReading');
  const series = [
    ['A', 'A', '#53d3e1'], ['B', 'B', '#62a5ff'], ['C', 'C', '#68d9ab'],
    ['E', 'E', '#f6bc58'], ['F', 'F', '#ff9369'], ['G', 'G', '#ef829f'],
    ['D', '0050', '#bd94fa'], ['TAIEX', 'H 加權指數', '#e2e9f4']
  ];
  const selected = new Set(series.map(x => x[0]));
  const money = new Intl.NumberFormat('zh-TW', {maximumFractionDigits: 0});
  const rate = new Intl.NumberFormat('zh-TW', {style: 'percent', minimumFractionDigits: 2, signDisplay: 'exceptZero'});
  let data, dates = [];

  function drawReading() {
    reading.replaceChildren();
    const close = data?.closes?.[picker.value];
    if (!close) return;
    for (const [id, label, color] of series) {
      if (!selected.has(id)) continue;
      const value = close[id];
      const item = document.createElement('span');
      item.style.borderColor = color;
      item.textContent = label + ' ' + (Number.isFinite(value)
        ? money.format(value) + ' 元 (' + rate.format(value / data.capital - 1) + ')' : '待補資料');
      reading.append(item);
    }
  }

  function draw() {
    const values = series.filter(([id]) => selected.has(id)).map(([id, label, color]) => ({
      label, color,
      points: [Number.isFinite(data.baselines?.[id]) || id !== 'D' && id !== 'TAIEX' ? data.capital : null,
        ...dates.map(day => data.closes[day][id])]
    })).filter(line => line.points.slice(1).some(Number.isFinite));
    const items = values.flatMap(line => line.points.filter(Number.isFinite));
    if (!items.length) {
      plot.innerHTML = '';
      drawReading();
      return;
    }
    const lo = Math.min(...items), hi = Math.max(...items);
    const step = Math.max(1000, 10 ** Math.floor(Math.log10(Math.max(1, hi - lo) / 4)));
    const low = Math.floor(lo / step) * step;
    const high = Math.max(low + step, Math.ceil(hi / step) * step);
    const x = index => 54 + index * 371 / dates.length;
    const y = value => 193 - (value - low) / (high - low) * 174;
    const ticks = [0, 1, 2, 3, 4].map(i => low + (high - low) * i / 4);
    const guides = ticks.map(t => `<line x1="54" x2="425" y1="${y(t)}" y2="${y(t)}" class="ledger-chart-grid"/><text x="48" y="${y(t) + 4}" text-anchor="end">${(t / 10000).toFixed(1).replace(/\.0$/, '')}萬</text>`);
    const byPath = new Map();
    for (const value of values) {
      const key = JSON.stringify(value.points);
      if (!byPath.has(key)) byPath.set(key, value);
    }
    const paths = [...byPath.values()].map(({points, color}) => {
      let line = '', last;
      points.forEach((value, index) => {
        if (!Number.isFinite(value)) return;
        last = [x(index), y(value)];
        line += `${index && Number.isFinite(points[index - 1]) ? 'L' : 'M'}${last[0]} ${last[1]} `;
      });
      return `<path d="${line}" fill="none" stroke="${color}" stroke-width="2.5"/><circle cx="${last[0]}" cy="${last[1]}" r="3.6" fill="${color}"/>`;
    });
    const chosen = dates.indexOf(picker.value);
    const marker = chosen < 0 ? '' : `<line x1="${x(chosen + 1)}" x2="${x(chosen + 1)}" y1="19" y2="193" class="ledger-chart-guide"/>`;
    plot.innerHTML = guides.join('') + marker + paths.join('') +
      `<text x="54" y="218">期初開盤</text><text x="425" y="218" text-anchor="end">${dates.at(-1).slice(5).replace('-', '/')} 收盤</text>`;
    drawReading();
  }

  for (const [id, label, color] of series) {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = label;
    button.style.setProperty('--series-color', color);
    button.setAttribute('aria-pressed', 'true');
    button.addEventListener('click', () => {
      if (selected.has(id)) selected.delete(id);
      else selected.add(id);
      button.setAttribute('aria-pressed', String(selected.has(id)));
      if (dates.length) draw();
    });
    legend.append(button);
  }
  picker.addEventListener('change', draw);
  globalThis.LedgerPerformanceChart = {
    render(performance) {
      data = performance;
      dates = Object.keys(data?.closes || {}).filter(day => /^\d{4}-\d{2}-\d{2}$/.test(day)).sort();
      const previousDate = picker.value;
      picker.replaceChildren(...dates.map(day => new Option(day, day)));
      picker.disabled = !dates.length;
      picker.value = dates.includes(previousDate) ? previousDate : dates.at(-1) || '';
      plot.innerHTML = '';
      reading.replaceChildren();
      if (!dates.length) {
        note.textContent = '等待首筆已核實的收盤資產資料。';
        return;
      }
      const start = /^\d{4}-\d{2}-\d{2}$/.test(data.start) ? data.start : '—';
      note.textContent = start + ' 開盤以 ' + money.format(data.capital) + ' 元為共同起點 · 0050 與加權指數採價格報酬 · ' +
        dates.length + ' 個收盤日，重疊曲線合併顯示';
      draw();
    }
  };
})();
