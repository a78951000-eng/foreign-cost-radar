(() => {
  const endpoint = '/api/private-listed-sync';
  const keyPrefix = 'FCR1';
  const retainedTradingDays = 150;
  const encoder = new TextEncoder();
  const decoder = new TextDecoder('utf-8', { fatal: true });
  let connection;

  function store(key, value, change) {
    connection ??= new Promise((resolve, reject) => {
      const request = indexedDB.open('fcr-market-data', 1);
      request.onupgradeneeded = () => request.result.createObjectStore('local');
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
    return connection.then(db => new Promise((resolve, reject) => {
      const writing = arguments.length > 1;
      const tx = db.transaction('local', writing ? 'readwrite' : 'readonly');
      const local = tx.objectStore('local');
      const request = writing && !change ? local.put(value, key) : local.get(key);
      let changed, cause;
      if (change) request.onsuccess = () => {
        try { changed = change(request.result); local.put(changed, key); }
        catch (error) { cause = error; tx.abort(); }
      };
      tx.oncomplete = () => resolve(change ? changed : writing ? value : request.result);
      tx.onabort = () => reject(cause || tx.error || Error('瀏覽器無法儲存資料'));
    }));
  }

  function codeParts(value) {
    const [prefix, key, read, write, ...rest] = value.trim().split('.');
    const valid = part => /^[A-Za-z0-9_-]{43}$/.test(part || '');
    if (prefix !== keyPrefix || !valid(key) || !valid(read) || (write !== undefined && !valid(write)) || rest.length) {
      throw Error('配對碼格式不正確');
    }
    return { key, read, write };
  }

  async function request(part, method, options = {}) {
    const { headers = {}, dataset, ...rest } = options;
    const url = dataset ? endpoint + '?dataset=' + encodeURIComponent(dataset) : endpoint;
    const res = await fetch(url, {
      method, cache: 'no-store', ...rest,
      headers: { ...headers, Authorization: 'Bearer ' + (method === 'PUT' ? part.write : part.read) },
    });
    if (res.ok || (method !== 'PUT' && [304, 404].includes(res.status))) return res;
    const error = res.status === 401 ? '配對碼無法通過驗證' :
      res.status === 413 ? '同步檔案超過容量上限' :
      res.status === 412 ? '私人雲端行情剛更新，請重新同步' :
      res.status === 503 ? '私人雲端儲存暫時無法連線' : '同步請求失敗（HTTP ' + res.status + '）';
    throw Error(error);
  }

  function descriptor(res) {
    const revision = res.headers.get('X-Sync-Revision');
    const updated = Number(res.headers.get('X-Sync-Updated'));
    if (!revision || !Number.isSafeInteger(updated) || updated <= 0) throw Error('未取得有效的雲端版本');
    return { revision, updated };
  }

  async function encryptionKey(code, operation) {
    const bytes = Uint8Array.from(atob(code.replaceAll('-', '+').replaceAll('_', '/') + '='), c => c.charCodeAt(0));
    return crypto.subtle.importKey('raw', bytes, 'AES-GCM', false, [operation]);
  }

  async function pack(data, code) {
    const nonce = crypto.getRandomValues(new Uint8Array(12));
    const zipped = await new Response(new Blob([encoder.encode(JSON.stringify(data))]).stream()
      .pipeThrough(new CompressionStream('gzip'))).arrayBuffer();
    const key = await encryptionKey(code, 'encrypt');
    const encrypted = await crypto.subtle.encrypt({ name: 'AES-GCM', iv: nonce }, key, zipped);
    return new Blob([new Uint8Array([1]), nonce, encrypted], { type: 'application/octet-stream' });
  }

  async function unpack(buffer, code) {
    const data = await decryptSnapshot(buffer, code);
    if (!data || typeof data !== 'object' || Array.isArray(data) ||
        Object.entries(data).some(([code, stock]) => !isListed(code) || typeof stock?.name !== 'string' || !Array.isArray(stock.rows))) {
      throw Error('雲端備份內容不正確');
    }
    return data;
  }

  async function decryptSnapshot(buffer, code) {
    const bytes = new Uint8Array(buffer);
    if (bytes[0] !== 1 || bytes.length < 30) throw Error('雲端備份格式不正確');
    const key = await encryptionKey(code, 'decrypt');
    const zipped = await crypto.subtle.decrypt({ name: 'AES-GCM', iv: bytes.slice(1, 13) }, key, bytes.slice(13));
    const clear = await new Response(new Blob([zipped]).stream()
      .pipeThrough(new DecompressionStream('gzip'))).arrayBuffer();
    return JSON.parse(decoder.decode(clear));
  }

  const profile = () => store('private-profile');
  const cached = () => store('private-history');
  let pendingRead;
  async function pull() {
    const config = await profile();
    if (!config) return null;
    if (pendingRead) return pendingRead;
    pendingRead = (async () => {
      const previous = await cached();
      const res = await request(config, 'GET', {
        headers: previous?.revision ? { 'If-None-Match': '"' + previous.revision + '"' } : {},
      });
      if (res.status === 304 || res.status === 404) return previous ?? null;
      const version = descriptor(res);
      if (previous?.updated >= version.updated) return previous;
      const data = await unpack(await res.arrayBuffer(), config.key);
      const latest = await cached();
      if (latest?.updated >= version.updated) return latest;
      return store('private-history', { ...version, data });
    })();
    try { return await pendingRead; }
    finally { pendingRead = null; }
  }

  async function link(code) {
    const config = codeParts(code);
    const res = await request(config, 'GET');
    if (res.status !== 404) {
      const version = descriptor(res);
      const data = await unpack(await res.arrayBuffer(), config.key);
      const last = await cached();
      if (!last || last.updated < version.updated) await store('private-history', { ...version, data });
    }
    await store('private-profile', config);
    return config;
  }

  async function publish() {
    const config = await profile();
    if (!config?.write) throw Error('此裝置使用唯讀手機配對碼');
    const send = async () => {
      const local = await store('history') ?? JSON.parse(localStorage.getItem('fcr-real-v1') || '{}');
      const listed = Object.fromEntries(Object.entries(local).filter(([code, stock]) => isListed(code) && stock.rows?.length));
      if (!Object.keys(listed).length) throw Error('這台裝置的本機上市資料是空的');
      const current = await pull();
      const merged = { ...current?.data };
      for (const [code, stock] of Object.entries(listed)) {
        const saved = merged[code];
        const rows = new Map(saved?.rows.map(row => [row.date, row]));
        for (const row of stock.rows) {
          const supplied = Object.fromEntries(Object.entries(row).filter(([, value]) => value != null));
          rows.set(row.date, { ...rows.get(row.date), ...supplied });
        }
        merged[code] = { ...stock, rows: [...rows.values()].sort((a, b) => a.date.localeCompare(b.date)) };
      }
      const dates = tradingDates(merged);
      const cutoff = dates.length > retainedTradingDays ? dates.at(-retainedTradingDays) : null;
      const data = cutoff ? keepFrom(merged, cutoff) : merged;
      const snapshot = await saveSnapshot(config, data, current?.revision);
      if (cutoff) await store('history', undefined, current => keepFrom(current ?? local, cutoff));
      return snapshot;
    };
    return navigator.locks ? navigator.locks.request('fcr-private-publish', send) : send();
  }

  const isListed = code => /^[1-9]\d{3}$/.test(code) || code === '0050' || code === '00631L';

  function tradingDates(data) {
    const dates = new Set();
    for (const stock of Object.values(data)) {
      for (const { date } of stock.rows) {
        if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) throw Error('上市交易日期格式不正確');
        dates.add(date);
      }
    }
    return [...dates].sort();
  }

  function keepFrom(data, cutoff) {
    return Object.fromEntries(Object.entries(data).flatMap(([code, stock]) => {
      if (!isListed(code) || !stock.rows?.length) return [[code, stock]];
      const rows = stock.rows.filter(row => row.date >= cutoff);
      return rows.length ? [[code, { ...stock, rows }]] : [];
    }));
  }

  async function saveSnapshot(config, data, revision) {
    const headers = revision ? { 'If-Match': '"' + revision + '"' } : {};
    const res = await request(config, 'PUT', { headers, body: await pack(data, config.key) });
    return store('private-history', { ...descriptor(res), data });
  }

  function summary(snapshot) {
    if (!snapshot) return '尚未收到私人上市資料';
    const stocks = Object.values(snapshot.data);
    let asof = '', rows = 0;
    for (const stock of stocks) {
      const last = stock.rows.at(-1);
      if (last?.date > asof) asof = last.date;
      rows += stock.rows.length;
    }
    const time = new Intl.DateTimeFormat('zh-TW', { timeZone: 'Asia/Taipei', dateStyle: 'short', timeStyle: 'medium' }).format(snapshot.updated);
    return '私人上市 ' + asof + ' · ' + stocks.length + ' 檔、' + rows + ' 筆 · ' +
      tradingDates(snapshot.data).length + ' 個交易日（最多保留 ' + retainedTradingDays + ' 日） · 同步 ' + time;
  }

  async function pullPrivateReport(dataset) {
    const config = await profile();
    if (!config) return null;
    const res = await request(config, 'GET', { dataset });
    if (res.status === 404) return null;
    return decryptSnapshot(await res.arrayBuffer(), config.key);
  }

  globalThis.PrivateListedSync = {
    profile, cached, pull, link, publish, summary, pack, unpack,
    strategyLedger: () => pullPrivateReport('strategy-ledger'),
    fiveYearBuyAverage: (combined = false) => pullPrivateReport(combined ? 'five-year-combined' : 'five-year-buy-average'),
    readCode: config => [keyPrefix, config.key, config.read].join('.'),
  };
})();
