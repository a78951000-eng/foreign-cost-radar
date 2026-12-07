const maxBytes = 16 * 1024 * 1024;
const authDigests = { read: '20d327be97b191915961190fbb92c31a51be6b7e142af9532ece709908920202', write: 'c74cbdc56a4a88387e138bda1d214e452c0bc8e9b676f4e24826655403863f00' };
const headers = { 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff' };

function response(status, message, extra = {}) {
  return new Response(message, { status, headers: { ...headers, ...extra } });
}

async function authorized(request, permission) {
  const bearer = request.headers.get('Authorization')?.match(/^Bearer ([A-Za-z0-9_-]{43})$/)?.[1];
  if (!bearer) return false;
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(bearer)));
  const expected = authDigests[permission];
  let difference = 0;
  for (let i = 0; i < digest.length; i++) difference |= digest[i] ^ parseInt(expected.slice(i * 2, i * 2 + 2), 16);
  return difference === 0;
}

async function authorizedArchive(request, secret) {
  if (!/^[A-Za-z0-9_-]{43}$/.test(secret || '')) return false;
  const candidate = request.headers.get('Authorization')?.match(/^Bearer ([A-Za-z0-9_-]{43})$/)?.[1];
  if (!candidate) return false;
  let diff = 0;
  for (let i = 0; i < secret.length; i++) diff |= secret.charCodeAt(i) ^ candidate.charCodeAt(i);
  return diff === 0;
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname !== '/api/private-listed-sync') return env.ASSETS.fetch(request);
    const kind = url.searchParams.get('dataset');
    const archive = kind === 'inventory-archive';
    const listedStage = kind === 'listed-daily-stage';
    const strategyLedger = kind === 'strategy-ledger';
    const buyAverage = kind === 'five-year-buy-average';
    const combinedAverage = kind === 'five-year-combined';
    if (kind !== null && kind !== 'inventory' && !archive && !listedStage && !strategyLedger && !buyAverage && !combinedAverage) return response(404, null);
    const group = url.searchParams.get('group');
    const meta = archive && url.searchParams.get('meta') === '1';
    if (archive && !/^(?:[0-3][0-9]|4[0-7])$/.test(group ?? '')) return response(404, null);
    const vaultKey = archive ? (Number(group) < 24 ? 'listed-inventory-archive-v1:' : 'otc-inventory-archive-v1:') + group :
      kind === 'inventory' ? 'listed-inventory-pilot-v1' :
      listedStage ? 'listed-daily-stage-v1' :
      strategyLedger ? 'strategy-ledger-v1' :
      buyAverage ? 'five-year-buy-average-v1' :
      combinedAverage ? 'five-year-combined-v1' : 'listed-history-v1';
    const method = request.method;
    if (!['GET', 'HEAD', 'PUT'].includes(method)) return response(405, 'Method not allowed', { Allow: 'GET, HEAD, PUT' });
    const origin = request.headers.get('Origin');
    if (origin && origin !== url.origin) return response(403, 'Origin denied');
    if (archive ? !await authorizedArchive(request, env.INVENTORY_ARCHIVE_TOKEN) :
        !await authorized(request, method === 'PUT' ? 'write' : 'read')) return response(401, 'Invalid pairing code');
    if (!env.PRIVATE_LISTED_SYNC) return response(503, 'Private storage unavailable');
    try {
      if (method === 'PUT') {
        const size = Number(request.headers.get('Content-Length'));
        if (!Number.isSafeInteger(size) || size < 30 || size > maxBytes) return response(413, 'Invalid encrypted snapshot size');
        const body = await request.arrayBuffer();
        if (body.byteLength !== size || new Uint8Array(body)[0] !== (archive ? 2 : 1)) return response(400, 'Invalid encrypted snapshot format');
        const progress = archive ? request.headers.get('X-Archive-Progress') : null;
        if (archive && !/^\d{4}-\d{2}-\d{2}\/[1-9]\d{0,2}$/.test(progress ?? '')) return response(400, 'Invalid archive progress');
        const expected = request.headers.get('If-Match');
        const createLedger = strategyLedger && request.headers.get('If-None-Match') === '*';
        if (expected !== null || createLedger) {
          const { value, metadata } = await env.PRIVATE_LISTED_SYNC.getWithMetadata(vaultKey, { type: 'stream' });
          await value?.cancel();
          if (createLedger ? Boolean(value) : !metadata?.revision || expected !== '"' + metadata.revision + '"') {
            return response(412, 'Private snapshot revision changed');
          }
        }
        const updated = Date.now();
        const revision = crypto.randomUUID();
        await env.PRIVATE_LISTED_SYNC.put(vaultKey, body, { metadata: { updated, revision, ...(archive ? { progress } : {}) } });
        return response(204, null, { 'X-Sync-Revision': revision, 'X-Sync-Updated': String(updated) });
      }
      const { value, metadata } = await env.PRIVATE_LISTED_SYNC.getWithMetadata(vaultKey, { type: 'stream' });
      if (!value || !metadata?.revision || !metadata?.updated) return response(404, null);
      if (meta || method === 'HEAD' || request.headers.get('If-None-Match') === '"' + metadata.revision + '"') {
        await value.cancel();
        return response(meta || method === 'HEAD' ? 200 : 304, null, {
          ETag: '"' + metadata.revision + '"', 'X-Sync-Revision': metadata.revision, 'X-Sync-Updated': String(metadata.updated),
          ...(archive ? {'X-Archive-Progress':metadata.progress} : {}),
        });
      }
      return response(200, value, {
        'Content-Type': 'application/octet-stream', ETag: '"' + metadata.revision + '"',
        'X-Sync-Revision': metadata.revision, 'X-Sync-Updated': String(metadata.updated),
      });
    } catch {
      return response(503, 'Private storage is temporarily unavailable');
    }
  },
};
