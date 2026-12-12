/* Local browser streaming sink. No fetch(), cookies, credentials, or persistent state. */
'use strict';
const pending = new Map();
let activeDownloads = 0;
const scope = new URL(self.registration.scope);
const CHUNK_LIMIT = 1024 * 1024;
self.addEventListener('install', event => event.waitUntil(self.skipWaiting()));
self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));

self.addEventListener('message', event => {
  const data = event.data, port = event.ports?.[0];
  if (!port || !data || data.type !== 'download' || data.protocol !== 1) return;
  const origin = event.origin || (event.source?.url ? new URL(event.source.url).origin : '');
  const sourceURL = event.source?.url ? new URL(event.source.url) : null;
  const sourceBase = new URL('../', scope).pathname;
  if (origin !== scope.origin || !sourceURL || !sourceURL.pathname.startsWith(sourceBase)
      || !/^[a-f0-9]{48}$/.test(data.id) || typeof data.name !== 'string' || data.name.length > 240
      || /[\x00-\x1f\x7f/\\]/.test(data.name) || !Number.isSafeInteger(data.size) || data.size < 0
      || activeDownloads >= 4 || pending.has(data.id)) { port.postMessage({type: 'error'}); port.close(); return; }
  activeDownloads++;
  let controller, resolvePull, rejectPull, received = 0, finished = false, pulled = false, timer;
  let resolveLifetime;
  const lifetime = new Promise(resolve => { resolveLifetime = resolve; });
  const resetTimer = () => { clearTimeout(timer); timer = setTimeout(() => finish(new Error('Download stalled')), 60000); };
  function finish(error, cancelled = false) {
    if (finished) return; finished = true; activeDownloads--; clearTimeout(timer); pending.delete(data.id);
    if (error) { try { controller?.error(error); } catch (_) {} rejectPull?.(error); }
    else { controller?.close(); resolvePull?.(); }
    port.postMessage({type: cancelled ? 'cancel' : error ? 'error' : 'complete'});
    port.close(); resolveLifetime();
  }
  const stream = new ReadableStream({
    start(value) { controller = value; },
    pull() {
      if (finished) return;
      if (pulled) return;
      pulled = true; resetTimer();
      return new Promise((resolve, reject) => { resolvePull = resolve; rejectPull = reject; port.postMessage({type: 'pull'}); });
    },
    cancel() { finish(new Error('Download cancelled'), true); },
  }, {highWaterMark: 0});
  port.onmessage = ({data: message}) => {
    if (finished || !message) return;
    if (message.type === 'error') { finish(new Error('Source stream failed')); return; }
    if (!pulled) { finish(new Error('Unexpected stream data')); return; }
    if (message.type === 'chunk') {
      if (!(message.bytes instanceof ArrayBuffer) || !message.bytes.byteLength || message.bytes.byteLength > CHUNK_LIMIT
          || received + message.bytes.byteLength > data.size) { finish(new Error('Invalid chunk')); return; }
      received += message.bytes.byteLength; controller.enqueue(new Uint8Array(message.bytes));
      clearTimeout(timer); resetTimer();
      if (received === data.size) {
        // Verify EOF even when a downloader already knows Content-Length. Keep
        // this pull pending so a second browser pull cannot race the EOF check.
        port.postMessage({type: 'pull'});
      } else {
        pulled = false; resolvePull?.(); resolvePull = rejectPull = null;
      }
    } else if (message.type === 'end') {
      if (received !== data.size) finish(new Error('Truncated file')); else finish();
    } else finish(new Error('Unknown stream message'));
  };
  port.start(); resetTimer();
  pending.set(data.id, {stream, name: data.name, size: data.size, finish});
  event.waitUntil(lifetime);
  port.postMessage({type: 'ready'});
});

self.addEventListener('fetch', event => {
  const url = new URL(event.request.url);
  if (url.origin !== scope.origin || !url.pathname.startsWith(scope.pathname)) return;
  const relative = url.pathname.slice(scope.pathname.length);
  const id = relative.split('/')[0], item = pending.get(id);
  if (event.request.method !== 'GET' || url.search || !/^[a-f0-9]{48}\/.+$/.test(relative) || !item) {
    event.respondWith(new Response('Download unavailable', {status: 404, headers: {'Cache-Control': 'no-store'}})); return;
  }
  pending.delete(id); // A URL never opens the stream twice, even in the same browser.
  event.respondWith(new Response(item.stream, {headers: {
    'Content-Type': 'application/octet-stream', 'Content-Length': String(item.size),
    'Content-Disposition': "attachment; filename=download; filename*=UTF-8''" + encodeURIComponent(item.name),
    'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
    'Cross-Origin-Resource-Policy': 'same-origin', 'Content-Security-Policy': "default-src 'none'; sandbox",
  }}));
});
