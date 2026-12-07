(() => {
  "use strict";
  const get = id => document.getElementById(id);
  const status = get('fiveYearStatus');
  const output = get('fiveYearRanks');
  const select = get('fiveYearCode');
  const lookup = get('fiveYearLookup');
  const refresh = get('fiveYearRefresh');
  const decimal = new Intl.NumberFormat('zh-TW', {minimumFractionDigits: 2, maximumFractionDigits: 2});
  const whole = new Intl.NumberFormat('zh-TW', {maximumFractionDigits: 0});
  const number = (value, suffix = '') => Number.isFinite(value) ? decimal.format(value) + suffix : '—';
  let stocks = new Map();

  function add(parent, tag, value = '') {
    const el = document.createElement(tag);
    el.textContent = value;
    parent.append(el);
    return el;
  }
  const coverage = stock => stock.pairedDays + ' / ' + stock.expectedDays;
  function showStock() {
    const stock = stocks.get(select.value);
    lookup.replaceChildren();
    if (!stock) return;
    add(lookup, 'strong', stock.code + ' ' + stock.name);
    add(lookup, 'p', '五年外資買進均價 ' + number(stock.average, ' 元') +
      ' · 收盤 ' + number(stock.close, ' 元') + ' · 外資持股 ' + number(stock.holdingPct, '%'));
    add(lookup, 'p', '已配對 ' + coverage(stock) + ' 日 · 最早配對 ' + stock.first +
      ' · 外資累計買進 ' + whole.format(stock.buyingShares) + ' 股' + (stock.capitalEvent ? ' · 期間有股本異動' : ''));
  }
  function table(label, rows) {
    add(output, 'h2', label).className = 'title';
    const scroll = add(output, 'div');
    scroll.className = 'scroll';
    const table = add(scroll, 'table');
    const header = add(add(table, 'thead'), 'tr');
    for (const title of ['名次', '股票', '收盤價', '買進均價', '價差率', '配對交易日']) add(header, 'th', title).scope = 'col';
    const body = add(table, 'tbody');
    rows.slice(0, 10).forEach((stock, index) => {
      const row = add(body, 'tr');
      add(row, 'td', index + 1);
      const button = add(add(row, 'td'), 'button', stock.code + ' ' + stock.name + (stock.capitalEvent ? ' †' : ''));
      button.type = 'button';
      button.className = 'mini';
      button.onclick = () => { select.value = stock.code; showStock(); select.focus(); };
      add(row, 'td', number(stock.close));
      add(row, 'td', number(stock.average));
      add(row, 'td', (stock.gap > 0 ? '+' : '') + number(stock.gap, '%'));
      add(row, 'td', coverage(stock));
    });
    if (!rows.length) add(add(body, 'tr'), 'td', '沒有符合條件的股票').colSpan = 6;
  }
  async function load() {
    refresh.disabled = true;
    try {
      if (!await PrivateListedSync.profile()) {
        status.replaceChildren('這份排行需要私人配對。 ', Object.assign(document.createElement('a'), {
          href: '/private-sync', textContent: '管理私人同步'
        }));
        return;
      }
      const data = await PrivateListedSync.fiveYearBuyAverage();
      if (!data) { status.textContent = '等待五年回補存檔產生第一份排行。'; return; }
      const ranked = data.stocks.filter(stock => Number.isFinite(stock.gap));
      status.textContent = data.start + ' ～ ' + data.asof + ' · 共同基準日 ' + data.asof +
        ' · ' + whole.format(ranked.length) + ' / ' + whole.format(data.archived) + ' 檔可比較';
      stocks = new Map(data.stocks.map(stock => [stock.code, stock]));
      const before = select.value;
      select.replaceChildren(new Option('選擇股票', ''), ...data.stocks.map(stock => new Option(stock.code + ' ' + stock.name, stock.code)));
      select.value = stocks.has(before) ? before : '';
      showStock();
      get('fiveYearQuery').hidden = false;
      output.replaceChildren();
      ranked.sort((a,b) => b.gap - a.gap || a.code.localeCompare(b.code));
      table('五年買進均價高於收盤價 Top 10', ranked.filter(stock => stock.gap > 0));
      table('五年買進均價低於收盤價 Top 10', ranked.filter(stock => stock.gap < 0).reverse());
    } catch {
      status.textContent = '私人五年結果暫時無法載入，請稍後重試。';
    } finally {
      refresh.disabled = false;
    }
  }
  select.onchange = showStock;
  refresh.onclick = load;
  if (!get('fiveYearBuyAverage').hidden) load();
})();
