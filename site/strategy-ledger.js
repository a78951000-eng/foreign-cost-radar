(() => {
  "use strict";
  const status = document.getElementById('ledgerStatus');
  const content = document.getElementById('ledgerContent');
  const number = new Intl.NumberFormat('zh-TW', {maximumFractionDigits: 3});
  const signedWhole = new Intl.NumberFormat('zh-TW', {maximumFractionDigits: 0, signDisplay:'exceptZero'});
  const pct = new Intl.NumberFormat('zh-TW', {style:'percent', minimumFractionDigits:2, signDisplay:'exceptZero'});
  const finite = value => typeof value === 'number' && Number.isFinite(value);
  const records = value => Array.isArray(value) && value.every(row => row && typeof row === 'object');
  const tradesPerPage = 10;
  function validate(data) {
    const ids = data?.accounts?.map?.(a => a?.account).sort().join('');
    if (!data || !records(data.accounts) || !['ABC', 'ABCEFG'].includes(ids) ||
        !data.accounts.every(a => finite(a.cashTwd) && a.cashTwd >= 0 && finite(a.threshold) &&
          records(a.holdings) && records(a.trades) &&
          a.holdings.every(h => typeof h.code === 'string' && Number.isInteger(h.shares) && h.shares > 0 &&
            finite(h.costIncludingFeeTwd) && h.costIncludingFeeTwd > 0))) {
      throw new Error('私人模擬帳本格式有誤。');
    }
    return data;
  }
  function add(parent, tag, text) {
    const el = document.createElement(tag);
    el.textContent = text;
    parent.append(el);
    return el;
  }
  function addAccountMetrics(summary, assets, capital, sales) {
    const total = finite(assets) ? number.format(Math.round(assets)) + ' 元' : '待補收盤資料';
    const profit = finite(assets) && finite(capital) && capital > 0 ? assets - capital : NaN;
    const rate = profit / capital;
    const color = profit > 0 ? 'up' : profit < 0 ? 'down' : '';
    const values = add(summary, 'span', '');
    values.className = 'ledger-account-values';
    const totalValue = add(values, 'strong', total);
    totalValue.className = 'ledger-account-total';
    totalValue.setAttribute('aria-label', '總資產 ' + total);
    add(values, 'span', finite(profit) ? signedWhole.format(profit) + ' 元' : '—').className = color;
    const track = add(summary, 'span', '');
    track.className = 'ledger-return';
    const bar = add(track, 'span', '');
    bar.className = 'ledger-return-track';
    bar.setAttribute('aria-hidden', 'true');
    add(bar, 'i', '').style.width = finite(rate) ? Math.max(0, Math.min(100, 100 + rate * 100)) + '%' : '0%';
    add(track, 'span', finite(rate) ? pct.format(rate) : '—').className = color;
    if (finite(sales)) {
      add(summary.querySelector('.ledger-account-label'), 'small', '賣出 ' + number.format(sales) + ' 次');
    }
    summary.parentNode.dataset.return = finite(rate) ? rate : '';
  }
  function addAccountHeading(summary, id, label) {
    add(summary, 'span', id).className = 'ledger-account-id';
    const heading = add(summary, 'span', '');
    heading.className = 'ledger-account-label';
    add(heading, 'strong', label);
  }
  function sortAccounts() {
    const mode = document.querySelector('#ledgerSort input:checked').value;
    const cards = [...content.children];
    const score = card => card.dataset.return === '' ? -Infinity : Number(card.dataset.return);
    cards.sort((a, b) => (mode === 'performance' ? score(b) - score(a) : 0) || a.dataset.account.localeCompare(b.dataset.account));
    let previous, rank = 0;
    cards.forEach((card, index) => {
      const value = score(card);
      if (value !== previous) rank = index + 1;
      previous = value;
      const badge = card.querySelector('.ledger-account-id');
      badge.textContent = mode === 'performance' && finite(value) ? rank + ' · ' + card.dataset.account : card.dataset.account;
      content.append(card);
    });
  }
  function renderHighlights() {
    const panel = document.getElementById('ledgerHighlights');
    const strategies = [...content.children].filter(x => !['D', 'H'].includes(x.dataset.account) && x.dataset.return !== '');
    const best = Math.max(...strategies.map(x => Number(x.dataset.return)));
    const top = strategies.filter(x => Number(x.dataset.return) === best);
    const label = top.map(x => x.dataset.account).join('、');
    const d = content.querySelector('[data-account="D"]');
    panel.replaceChildren();
    for (const [title, heading, value] of [
      ['最佳選股策略', label ? label + ' 帳號' : '待估值', best],
      ['0050 比較基準', 'D 帳號', d?.dataset.return ? Number(d.dataset.return) : NaN]
    ]) {
      const item = add(panel, 'div', '');
      add(item, 'span', title);
      add(item, 'strong', heading);
      add(item, 'span', finite(value) ? pct.format(value) : '—').className = value > 0 ? 'up' : value < 0 ? 'down' : '';
    }
  }
  function table(parent, headers, rows) {
    const wrap = add(parent, 'div', '');
    wrap.style.overflowX = 'auto';
    const table = add(wrap, 'table', '');
    const head = add(add(table, 'thead', ''), 'tr', '');
    headers.forEach(label => add(head, 'th', label).scope = 'col');
    const body = add(table, 'tbody', '');
    appendRows(body, rows);
    return body;
  }
  function appendRows(body, rows) {
    for (const row of rows) {
      const tr = add(body, 'tr', '');
      row.forEach(value => add(tr, 'td', value));
    }
  }
  function renderTrades(section, trades, stockLabel) {
    const history = add(section, 'details', '');
    add(history, 'summary', '成交紀錄');
    const ordered = [...trades].sort((a, b) => String(b.date ?? '').localeCompare(String(a.date ?? '')));
    const columns = ['日期','股票','方向','股數','成交價','手續費','證交稅'];
    const tradeRow = t => [t.date || '—', stockLabel(t.code), ({buy:'買進',sell:'賣出'})[t.side] || '—',
      ...[t.shares,t.priceTwd,t.feeTwd,t.taxTwd].map(value => finite(value) ? number.format(value) : '—')];
    const body = table(history, columns, ordered.slice(0, tradesPerPage).map(tradeRow));
    let shown = tradesPerPage;
    if (ordered.length <= shown) return;
    const moreRow = add(body, 'tr', '');
    const cell = add(moreRow, 'td', '');
    cell.colSpan = columns.length;
    const more = add(cell, 'button', '顯示更多');
    more.type = 'button';
    more.className = 'mini';
    more.addEventListener('click', () => {
      const firstNewRow = shown;
      moreRow.remove();
      appendRows(body, ordered.slice(shown, shown + tradesPerPage).map(tradeRow));
      shown += tradesPerPage;
      if (shown < ordered.length) body.append(moreRow);
      const firstDate = body.rows[firstNewRow].cells[0];
      firstDate.tabIndex = -1;
      firstDate.focus();
    });
  }
  function evidenceByCode(snapshots) {
    const evidence = new Map();
    for (const snapshot of snapshots) {
      for (const row of (records(snapshot?.candidates) ? snapshot.candidates : [])) {
        const date = snapshot.date || snapshot.signalDate || '';
        if (!evidence.has(row.code) || date >= evidence.get(row.code).date) {
          evidence.set(row.code, {...row, date});
        }
      }
    }
    return evidence;
  }
  function renderTaiwanIndex(parent, performance, valuationDate) {
    const capital = performance?.capital;
    const opening = performance?.baselines?.TAIEX;
    const closeValue = performance?.closes?.[valuationDate]?.TAIEX;
    const ready = [capital, opening, closeValue].every(value => finite(value) && value > 0);
    const details = add(parent, 'details', '');
    details.className = 'ledger-account';
    details.dataset.account = 'H';
    const summary = add(details, 'summary', '');
    addAccountHeading(summary, 'H', '台灣加權指數');
    addAccountMetrics(summary, ready ? closeValue : NaN, capital);
    const section = add(details, 'div', '');
    section.className = 'ledger-account-body';
    if (ready) {
      const closing = closeValue / capital * opening;
      table(section, ['標的','基準日','期初本金（元）','基準開盤（點）','估值日期','收盤（點）'],
        [['台灣加權指數', performance.start, number.format(capital), number.format(opening),
          valuationDate, number.format(closing)]]);
    } else {
      add(section, 'p', '等待同一估值日的加權指數收盤資料。');
    }
    add(section, 'p', '以策略共同起始日的指數開盤為基準，按指數價格報酬換算模擬資產。');
  }
  function render(data) {
    const evidence60 = evidenceByCode([data.rankingEvidence, ...Object.values(data.signalHistory || {}), data.nextOpeningPlan]);
    const evidence120 = evidenceByCode([...Object.values(data.signalHistory120 || {}), data.nextOpeningPlan120]);
    const fragment = document.createDocumentFragment();
    for (const account of data.accounts) {
      const long = account.costPeriod === 120;
      const evidence = long ? evidence120 : evidence60;
      const valuation = long ? data.valuation120 : data.valuation;
      const stockLabel = code => [code, evidence.get(code)?.name].filter(Boolean).join(' ');
      const accountDetails = add(fragment, 'details', '');
      accountDetails.className = 'ledger-account';
      accountDetails.dataset.account = account.account;
      const summary = add(accountDetails, 'summary', '');
      addAccountHeading(summary, account.account, number.format(account.threshold * 100) +
        '% · ' + (long ? '120' : '60') + ' 日');
      const section = add(accountDetails, 'div', '');
      section.className = 'ledger-account-body';
      const closeByCode = valuation?.closeTwdByCode || {};
      const latestTrade = account.trades.reduce((date, trade) => trade.date > date ? trade.date : date, '');
      const priced = !account.holdings.length || (valuation?.date >= latestTrade &&
        account.holdings.every(h => finite(closeByCode[h.code]) && closeByCode[h.code] > 0));
      const marketValue = priced ? account.holdings.reduce((sum, h) => sum + h.shares * closeByCode[h.code], 0) : null;
      const assets = priced ? account.cashTwd + marketValue : NaN;
      const label = add(section, 'p', '');
      addAccountMetrics(summary, assets, data.initialCapitalPerAccountTwd,
        account.trades.filter(trade => trade.side === 'sell').length);
      if (priced && account.holdings.length) {
        label.append(document.createTextNode('持股市值 ' + number.format(marketValue) + ' 元 · ' + valuation.date + ' 收盤'));
      }
      add(section, 'p', '現金 ' + number.format(account.cashTwd) + ' 元 · ' + account.holdings.length + ' 檔持股 · ' + account.trades.length + ' 筆成交');
      const signalDay = account.firstSignalDate || data.firstSignalDate;
      const executionDay = account.earliestExecutionDate || data.earliestExecutionDate;
      if (signalDay && executionDay) add(section, 'p', '起始訊號 ' + signalDay + ' · 首次可成交日 ' + executionDay);
      if (account.holdings.length) {
        table(section, ['股票','股數','持有成本（元／股）','估值股價（元／股）','外資估算成本（元／股）','差異率','外資成本日期'],
          account.holdings.map(h => {
            const foreign = evidence.get(h.code);
            const cost = h.costIncludingFeeTwd / h.shares;
            const estimate = foreign?.estimatedCostTwd;
            const marketPrice = closeByCode[h.code];
            const hasMarketPrice = valuation?.date >= latestTrade && finite(marketPrice) && marketPrice > 0;
            const hasEstimate = finite(estimate) && estimate > 0;
            return [stockLabel(h.code), number.format(h.shares), number.format(cost),
              hasMarketPrice ? number.format(marketPrice) : '—', hasEstimate ? number.format(estimate) : '—',
              hasMarketPrice && hasEstimate ? pct.format(estimate / marketPrice - 1) : '—', foreign?.date || '—'];
          }));
      }
      if (account.trades.length) renderTrades(section, account.trades, stockLabel);
    }
    const benchmark = data.accountD;
    if (benchmark && finite(benchmark.capitalTwd) && benchmark.capitalTwd > 0 &&
        finite(benchmark.entryPriceTwd) && benchmark.entryPriceTwd > 0 &&
        finite(benchmark.closeTwd) && benchmark.closeTwd > 0) {
      const accountDetails = add(fragment, 'details', '');
      accountDetails.className = 'ledger-account';
      accountDetails.dataset.account = 'D';
      const firstLong = fragment.querySelector('[data-account="E"]');
      if (firstLong) fragment.insertBefore(accountDetails, firstLong);
      const summary = add(accountDetails, 'summary', '');
      addAccountHeading(summary, 'D', '0050 基準');
      const section = add(accountDetails, 'div', '');
      section.className = 'ledger-account-body';
      const shares = benchmark.capitalTwd / benchmark.entryPriceTwd;
      const asset = shares * benchmark.closeTwd;
      addAccountMetrics(summary, asset, benchmark.capitalTwd, 0);
      add(section, 'p', '現金 0 元 · 累積報酬 ' + pct.format(asset / benchmark.capitalTwd - 1) + ' · ' + benchmark.valuationDate + ' 收盤');
      table(section, ['標的','買進日','期初本金（元）','買進價（元／股）','理論股數','估值收盤價（元／股）'],
        [['0050 元大台灣50', benchmark.entryDate, number.format(benchmark.capitalTwd),
          number.format(benchmark.entryPriceTwd), number.format(shares), number.format(benchmark.closeTwd)]]);
      add(section, 'p', '以開盤價將本金全額投入，允許小數股，採價格報酬，未扣費用。');
    }
    renderTaiwanIndex(fragment, data.performance, data.valuation?.date);
    const expanded = new Set([...content.querySelectorAll('.ledger-account[open]')].map(x => x.dataset.account));
    for (const el of fragment.querySelectorAll('.ledger-account')) el.open = expanded.has(el.dataset.account);
    content.replaceChildren(fragment);
    sortAccounts();
    renderHighlights();
    LedgerPerformanceChart.render(data.performance);
  }

  let pending;
  async function refresh() {
    if (pending) return pending;
    pending = (async () => {
      try {
        if (!await PrivateListedSync.profile()) {
          content.replaceChildren();
          document.getElementById('ledgerDashboard').classList.add('hidden');
          status.replaceChildren('請先配對私人同步。 ', Object.assign(document.createElement('a'), {
            href: '/private-sync', textContent: '管理私人同步'
          }));
          return;
        }
        const snapshot = await PrivateListedSync.strategyLedger();
        if (!snapshot) {
          status.textContent = '等待建立私人帳本。';
          return;
        }
        const data = validate(snapshot);
        render(data);
        document.getElementById('ledgerDashboard').classList.remove('hidden');
        const day = data.valuation?.date || '—';
        const gaps = data.sessionStatus?.[day];
        const longGaps = data.sessionStatus120?.[day];
        const notes = ['估值 ' + day + ' 收盤'];
        if (gaps?.missingOpeningQuotes?.length) notes.push('缺開盤價：' + gaps.missingOpeningQuotes.join('、'));
        if (gaps?.missingHoldingCosts?.length) notes.push('缺完整 60 日持股成本：' + gaps.missingHoldingCosts.join('、'));
        if (longGaps?.missingOpeningQuotes?.length) notes.push('120 日帳號缺開盤價：' + longGaps.missingOpeningQuotes.join('、'));
        if (longGaps?.missingHoldingCosts?.length) notes.push('缺完整 120 日持股成本：' + longGaps.missingHoldingCosts.join('、'));
        const suspended = [...new Set([...(gaps?.suspended || []), ...(longGaps?.suspended || [])])];
        if (suspended.length) notes.push('公告停牌：' + suspended.join('、') + '（持股按停牌前收盤價估值）');
        status.textContent = notes.join(' · ');
      } catch {
        status.textContent = '私人帳本暫時無法更新，請稍後重試。';
      }
    })();
    try { await pending; } finally { pending = null; }
  }
  const refreshVisible = () => {
    if (document.visibilityState === 'visible' && !document.getElementById('ledger').classList.contains('hidden')) refresh();
  };
  document.querySelector('[data-page="ledger"]').addEventListener('click', refresh);
  document.getElementById('ledgerRefresh').addEventListener('click', refresh);
  document.getElementById('ledgerSort').addEventListener('change', sortAccounts);
  document.addEventListener('visibilitychange', refreshVisible);
  window.addEventListener('pageshow', refreshVisible);
})();
