(() => {
  "use strict";
  const get = id => document.getElementById(id);
  const status = get('fiveYearStatus');
  const output = get('fiveYearRanks');
  const select = get('fiveYearCode');
  const lookup = get('fiveYearLookup');
  const query = get('fiveYearQuery');
  const refresh = get('fiveYearRefresh');
  const market = get('fiveYearMarket');
  const decimal = new Intl.NumberFormat('zh-TW', {minimumFractionDigits: 2, maximumFractionDigits: 2});
  const whole = new Intl.NumberFormat('zh-TW', {maximumFractionDigits: 0});
  const number = (value, suffix = '') => Number.isFinite(value) ? decimal.format(value) + suffix : '—';
  let stocks = new Map();
  let ranking;
  let requestId = 0;

  function add(parent, tag, value = '') {
    const el = document.createElement(tag);
    el.textContent = value;
    parent.append(el);
    return el;
  }
  const coverage = stock => stock.pairedDays + ' / ' + stock.expectedDays;
  function exclusions(stock, [minimum, maximum], completeOnly) {
    const reasons = [];
    const missing = stock.expectedDays - stock.pairedDays;
    if (completeOnly && missing > 0) reasons.push('缺 ' + whole.format(missing) + ' 個交易日的成交或外資買賣配對資料');
    else if (completeOnly && stock.pairedDays !== stock.expectedDays) reasons.push('配對日數與應有交易日數不符');
    if (!Number.isFinite(stock.holdingPct)) reasons.push('缺基準日外資持股比例');
    else if (stock.holdingPct < minimum || stock.holdingPct > maximum) reasons.push('外資持股超出 ' + minimum + '%～' + maximum + '%');
    if (!Number.isFinite(stock.gap)) reasons.push('缺可比較的五年買進均價或基準日收盤價');
    return reasons;
  }
  function showStock() {
    const stock = stocks.get(select.value);
    lookup.replaceChildren();
    if (!stock || !ranking) return;
    add(lookup, 'strong', stock.code + ' ' + stock.name);
    add(lookup, 'p', '五年外資買進均價 ' + number(stock.average, ' 元') +
      ' · ' + ranking.asof + ' 收盤 ' + number(stock.close, ' 元') + ' · 外資持股 ' + number(stock.holdingPct, '%'));
    add(lookup, 'p', '已配對 ' + coverage(stock) + ' 日 · 最早配對 ' + stock.first +
      ' · 外資累計買進 ' + whole.format(stock.buyingShares) + ' 股' + (stock.capitalEvent ? ' · 期間有股本異動' : ''));
    if (stock.suspendedDays?.length) {
      add(lookup, 'p', '公告停牌日不計入應配對日：' + stock.suspendedDays.join('、'));
    }
    if (stock.splitAdjusted) {
      add(lookup, 'p', '已依公告換算為分割後股數與均價。');
      for (const split of stock.splits || []) {
        const [after, before = '1'] = split.ratio.split('/');
        add(lookup, 'p', split.date + ' 生效 · ' + before + ' 股換 ' + after + ' 股');
      }
    }
    const reasons = exclusions(stock, ranking.holdingFilter, ranking.completeOnly);
    const rank = ranking.ranks.get(stock.code);
    if (reasons.length) add(lookup, 'p', '未納入排行：' + reasons.join('、'));
    else if (stock.gap <= 0) add(lookup, 'p', '未入榜：五年買進均價未高於收盤價');
    else if (rank > 10) add(lookup, 'p', '符合排行條件，第 ' + rank + ' 名，未進 Top 10');
    else if (rank) add(lookup, 'p', '本榜第 ' + rank + ' 名');
  }
  function historyInfo(report, code) {
    const days = report.holdingFilter ? report.rankDays || {} : {};
    const current = days[report.asof];
    const prior = days[current?.previous];
    const oldRank = prior?.codes.indexOf(code) ?? -1;
    let day = report.asof, streak = 0;
    while (day && days[day]?.codes.includes(code)) {
      streak++;
      const previous = days[day].previous;
      day = previous < day ? previous : null;
    }
    return {streak, oldRank, hasPrior: Boolean(prior)};
  }
  function stats(report, rising) {
    const box = add(output, 'div');
    box.className = 'rankStats';
    const longest = rising.slice(0, 10).reduce((best, item) => {
      const days = historyInfo(report, item.code).streak;
      return days > best.days ? {days, label: item.code + ' ' + item.name} : best;
    }, {days: 0, label: '等待保存排行'});
    for (const [label, value, subtitle] of [
      ['最長連續上榜', longest.days ? longest.days + ' 日' : '—', longest.label],
      ['符合條件', whole.format(rising.length) + ' 檔', '外資均價高於市價'],
      ['最高價差', rising.length ? '+' + number(rising[0].gap, '%') : '—', '五年買進均價']
    ]) {
      const card = add(box, 'div');
      card.className = 'metric';
      add(card, 'span', label);
      add(card, 'strong', value).className = label === '最高價差' ? 'down' : '';
      add(card, 'span', subtitle);
    }
  }
  function renderTopTen(rows, report) {
    add(output, 'h2', '五年買進均價高於收盤價 Top 10').className = 'title';
    const scroll = add(output, 'div');
    scroll.className = 'scroll';
    const table = add(scroll, 'table');
    table.className = 'rankTable';
    const header = add(add(table, 'thead'), 'tr');
    for (const title of ['名次 / 股票', '收盤價', '外資均價', '價差率', '價差（元）', '期間外資買賣超（張）']) add(header, 'th', title).scope = 'col';
    const body = add(table, 'tbody');
    rows.slice(0, 10).forEach((stock, index) => {
      const row = add(body, 'tr');
      row.dataset.code = stock.code;
      if (select) {
        row.tabIndex = 0;
        row.onclick = () => { select.value = stock.code; showStock(); select.focus(); };
        row.onkeydown = event => {
          if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); row.click(); }
        };
      }
      const name = add(row, 'td');
      add(name, 'span', String(index + 1).padStart(2, '0')).className = 'rankNum' + (index < 3 ? ' lead' : '');
      add(name, 'b', stock.code + ' ' + stock.name + (stock.capitalEvent ? ' †' : ''));
      if (stock.market) add(name, 'span', ' ' + stock.market + ' ').className = 'rankHistoryHint';
      const info = historyInfo(report, stock.code);
      const hint = add(name, 'span');
      hint.className = 'rankHistoryHint';
      if (info.hasPrior) {
        const move = info.oldRank - index;
        add(hint, 'span', (info.oldRank < 0 ? '新上榜' : move === 0 ? '持平' : (move > 0 ? '↑ ' : '↓ ') + Math.abs(move)) + ' · ');
      }
      if (info.streak) add(hint, 'span', '連續 ' + info.streak + ' 日 · ');
      if (Number.isFinite(stock.holdingPct)) add(hint, 'span', '持股 ' + number(stock.holdingPct, '%')).className = 'rankHolding';
      const quote = add(add(row, 'td'), 'span');
      quote.className = 'rankCloseGroup';
      add(quote, 'span', number(stock.close)).className = 'rankPriceValue';
      const change = stock.previousClose > 0 ? stock.close - stock.previousClose : NaN;
      const style = value => value > 0 ? 'up' : value < 0 ? 'down' : 'flat';
      const signed = (value, suffix = '') => (value > 0 ? '+' : '') + number(value, suffix);
      add(quote, 'span', Number.isFinite(change) ? signed(change) + ' (' + signed(change / stock.previousClose * 100, '%') + ')' : '—')
        .className = 'rankDailyChange ' + style(change);
      add(add(row, 'td'), 'span', number(stock.average)).className = 'rankPriceValue';
      const gap = add(row, 'td', signed(stock.gap, '%'));
      gap.className = 'down';
      const track = add(gap, 'div');
      track.className = 'rankBar';
      add(track, 'i').style.width = Math.abs(stock.gap / rows[0].gap) * 100 + '%';
      add(row, 'td', number(stock.average - stock.close));
      const net = Number.isFinite(stock.netShares) ? stock.netShares / 1000 : NaN;
      const lots = new Intl.NumberFormat('zh-TW', {minimumFractionDigits: 1, maximumFractionDigits: 1, signDisplay: 'exceptZero'});
      add(row, 'td', Number.isFinite(net) ? lots.format(net) : '—').className = style(net);
    });
    if (!rows.length) add(add(body, 'tr'), 'td', '沒有符合條件的股票').colSpan = 6;
  }
  async function load() {
    const currentRequest = ++requestId;
    const combined = market.value === 'combined';
    const before = select?.value;
    stocks.clear();
    ranking = undefined;
    output.replaceChildren();
    if (query) {
      lookup.replaceChildren();
      query.hidden = true;
    }
    status.textContent = '正在讀取私人五年資料…';
    refresh.disabled = true;
    try {
      const profile = await PrivateListedSync.profile();
      if (currentRequest !== requestId) return;
      if (!profile) {
        status.replaceChildren('這份排行需要私人配對。 ', Object.assign(document.createElement('a'), {
          href: '/private-sync', textContent: '管理私人同步'
        }));
        return;
      }
      const data = await PrivateListedSync.fiveYearBuyAverage(combined);
      if (currentRequest !== requestId) return;
      if (!data) {
        status.textContent = combined ? '上櫃五年資料回補中，上市＋上櫃排行將在兩市場資料驗證後顯示。'
          : '等待五年回補存檔產生第一份排行。';
        return;
      }
      const holdingFilter = data.holdingFilter || [5, 50];
      const [minimum, maximum] = holdingFilter;
      const ranked = data.stocks.filter(stock => exclusions(stock, holdingFilter, data.completeOnly).length === 0);
      const rising = ranked.filter(stock => stock.gap > 0).sort((a, b) => b.gap - a.gap || a.code.localeCompare(b.code));
      status.textContent = data.start + ' ～ ' + data.asof + ' · 共同基準日 ' + data.asof +
        ' · 外資持股 ' + minimum + '%～' + maximum + '%（含） · ' +
        whole.format(ranked.length) + ' / ' + whole.format(data.archived) + ' 檔納入比較' +
        (data.completeOnly ? ' · 需有完整期間資料' : '') +
        (data.pendingBackfill?.length ? ' · 資料待補，暫不列入排行：' +
          data.pendingBackfill.map(stock => stock.code + ' ' + stock.name).join('、') : '');
      if (query) {
        ranking = {asof: data.asof, holdingFilter, completeOnly: data.completeOnly,
          ranks: new Map(rising.map((stock, index) => [stock.code, index + 1]))};
        stocks = new Map(data.stocks.map(stock => [stock.code, stock]));
        select.replaceChildren(new Option('選擇股票', ''), ...data.stocks.map(stock => new Option(stock.code + ' ' + stock.name, stock.code)));
        select.value = stocks.has(before) ? before : '';
        showStock();
        query.hidden = false;
      }
      stats(data, rising);
      renderTopTen(rising, data);
    } catch {
      if (currentRequest === requestId) status.textContent = '私人五年結果暫時無法載入，請稍後重試。';
    } finally {
      if (currentRequest === requestId) refresh.disabled = false;
    }
  }
  if (select) select.onchange = showStock;
  market.onchange = load;
  refresh.onclick = load;
  if (!get('fiveYearBuyAverage').hidden) load();
})();
