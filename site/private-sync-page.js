const element = id => document.getElementById(id);
const sync = PrivateListedSync;

async function update(snapshot) {
  const config = await sync.profile();
  element('role').textContent = config ? config.write ? '已配對 · 可從這台電腦發布' : '已配對 · 唯讀裝置' : '尚未配對';
  element('push').hidden = !config?.write;
  element('show').hidden = !config?.write;
  element('pull').hidden = !config;
  const cached = snapshot ?? await sync.cached();
  element('openRanking').hidden = !config || !cached;
  element('syncStatus').textContent = config ? sync.summary(cached) : '';
}

function handle(button, action) {
  return async event => {
    event?.preventDefault();
    if (button.disabled) return;
    button.disabled = true;
    element('syncStatus').textContent = '處理中…';
    try { await update(await action()); }
    catch (error) { element('syncStatus').textContent = error.message; }
    finally { button.disabled = false; }
  };
}

element('pair').addEventListener('submit', handle(element('pair').querySelector('button'), async () => {
  const file = element('keyFile').files[0];
  const code = file ? await file.text() : element('code').value;
  await sync.link(code);
  element('pair').reset();
  element('readCode').value = '';
  element('readPanel').hidden = true;
  return sync.pull();
}));
element('push').onclick = handle(element('push'), () => sync.publish());
element('pull').onclick = handle(element('pull'), () => sync.pull());
element('show').onclick = async () => {
  const config = await sync.profile();
  if (!config?.write) return;
  element('readCode').value = sync.readCode(config);
  element('readPanel').hidden = false;
  element('readCode').select();
};
async function start() {
  await update();
  if (await sync.profile()) await update(await sync.pull());
}
start().catch(error => element('syncStatus').textContent = error.message);
