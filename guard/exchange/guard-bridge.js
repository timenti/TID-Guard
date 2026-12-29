/* All Storage traffic belongs to the parent's live authenticated socket. */
(() => {
  'use strict';
  const APP_BASE = new URL('./', location.href);
  const DOWNLOAD_SCOPE = new URL('downloads/', APP_BASE);
  const active = new Set();
  let registrationPromise;

  function authError(message = 'Откройте хранилище из активной вкладки KVM и войдите заново.') {
    const error = new Error(message); error.status = 401; error.code = 'guard_auth_required'; return error;
  }
  function parentSession() {
    try {
      if (parent === window || typeof parent.guardSession !== 'function') throw authError();
      const current = parent.guardSession();
      if (current?.state !== 'authorized') throw authError();
      if (!['owner','guest'].includes(current.role)) throw authError('Хранилище доступно только владельцу KVM.');
      return current;
    } catch (error) { throw error?.status === 401 ? error : authError(); }
  }
  async function protectedFetch(target, options = {}) {
    parentSession();
    const url = new URL(target, APP_BASE);
    if (url.origin !== APP_BASE.origin || !url.pathname.startsWith(APP_BASE.pathname + 'api/')) {
      throw new Error('Недопустимый адрес хранилища.');
    }
    // The preview has another static prefix; its socket uses production route names.
    if (APP_BASE.pathname.startsWith('/guard-preview/')) url.pathname = url.pathname.slice('/guard-preview'.length);
    const headers = new Headers(options.headers);
    for (const name of [...headers.keys()]) {
      if (!['content-type', 'range', 'if-range', 'x-volume-generation'].includes(name.toLowerCase())) headers.delete(name);
    }
    return parent.guardFetch(url.href, {...options, headers, credentials: 'omit'});
  }
  function logout() { parentSession(); parent.guardLogout(); }

  async function downloadWorker() {
    if (!isSecureContext || !('serviceWorker' in navigator) || !window.MessageChannel || !window.ReadableStream) {
      throw new Error('Этот браузер не поддерживает потоковое скачивание. Откройте KVM в актуальном Safari, Chrome или Edge. Файл не был скачан.');
    }
    if (!registrationPromise) {
      registrationPromise = (async () => {
        const registration = await navigator.serviceWorker.register(new URL('download-worker.js', APP_BASE), {
          scope: DOWNLOAD_SCOPE.pathname, updateViaCache: 'none',
        });
        if (registration.active?.state === 'activated') return registration.active;
        const worker = registration.installing || registration.waiting || registration.active;
        if (!worker) throw new Error('Не удалось подготовить скачивание.');
        await new Promise((resolve, reject) => {
          const timer = setTimeout(() => finish(new Error('Подготовка скачивания заняла слишком много времени. Повторите попытку.')), 15000);
          function finish(error) { clearTimeout(timer); worker.removeEventListener('statechange', changed); error ? reject(error) : resolve(); }
          function changed() { if (worker.state === 'activated') finish(); else if (worker.state === 'redundant') finish(new Error('Модуль скачивания недоступен. Обновите страницу.')); }
          worker.addEventListener('statechange', changed); changed();
        });
        return registration.active || worker;
      })().catch(error => { registrationPromise = null; throw error; });
    }
    return registrationPromise;
  }
  const safeName = name => String(name || 'download').replace(/[\x00-\x1f\x7f/\\]/g, '_').slice(0, 240) || 'download';
  function expectedLength(response, fallback) {
    const header = response.headers.get('Content-Length');
    const value = header !== null && /^\d+$/.test(header) ? Number(header) : Number(fallback);
    if (!Number.isSafeInteger(value) || value < 0) throw new Error('Сервер не сообщил точный размер файла. Скачивание отменено.');
    return value;
  }
  async function checkedResponse(url, options, controller) {
    const response = await protectedFetch(url, {...options, signal: controller.signal});
    if (!response.ok) {
      let details; try { details = await response.json(); } catch (_) { /* no secret-bearing logs */ }
      throw new Error(details?.error?.message || 'Не удалось скачать файл. Проверьте подключение и повторите.');
    }
    if (!response.body) throw new Error('Браузер не открыл поток файла.');
    return response;
  }
  async function saveToHandle(handle, url, options, expected, controller, progress) {
    const response = await checkedResponse(url, options, controller);
    const size = expectedLength(response, expected), reader = response.body.getReader();
    let writable, received = 0;
    try {
      writable = await handle.createWritable();
      for (;;) {
        const {done, value} = await reader.read();
        if (done) break;
        received += value.byteLength;
        if (received > size) throw new Error('Размер скачиваемого файла изменился. Повторите скачивание.');
        await writable.write(value); progress?.(received, size);
      }
      if (received !== size) throw new Error('Скачивание прервалось. Неполный файл не сохранён.');
      await writable.close(); writable = null;
    } catch (error) {
      await writable?.abort().catch(() => {}); throw error;
    } finally { await reader.cancel().catch(() => {}); }
  }
  async function saveWithWorker(url, options, name, expected, controller, progress) {
    const worker = await downloadWorker();
    const response = await checkedResponse(url, options, controller);
    const size = expectedLength(response, expected), reader = response.body.getReader();
    const id = [...crypto.getRandomValues(new Uint8Array(24))].map(x => x.toString(16).padStart(2, '0')).join('');
    const channel = new MessageChannel(); let received = 0, reading = false, finished = false;
    try {
      await new Promise((resolve, reject) => {
        let timer = setTimeout(() => fail(new Error('Браузер не начал скачивание. Повторите попытку.')), 20000);
        function settle(error) {
          if (finished) return; finished = true; clearTimeout(timer);
          controller.signal.removeEventListener('abort', aborted);
          error ? reject(error) : resolve();
        }
        function fail(error) { channel.port1.postMessage({type: 'error'}); reader.cancel().catch(() => {}); settle(error); }
        function aborted() { fail(new DOMException('Скачивание отменено', 'AbortError')); }
        controller.signal.addEventListener('abort', aborted, {once: true});
        channel.port1.onmessage = async ({data}) => {
          if (finished || !data || typeof data.type !== 'string') return;
          try {
            if (data.type === 'ready') {
              clearTimeout(timer); timer = null;
              const link = document.createElement('a'); link.href = new URL(id + '/' + encodeURIComponent(name), DOWNLOAD_SCOPE).href;
              link.download = name; link.hidden = true; document.body.append(link); link.click(); link.remove();
              timer = setTimeout(() => fail(new Error('Браузер не принял скачивание. Разрешите загрузку файлов и повторите.')), 20000);
            } else if (data.type === 'pull') {
              if (reading) throw new Error('Нарушена последовательность скачивания.');
              clearTimeout(timer); timer = null; reading = true;
              const {done, value} = await reader.read(); reading = false;
              if (finished) return;
              if (done) {
                if (received !== size) throw new Error('Скачивание прервалось. Браузер получил неполный файл.');
                channel.port1.postMessage({type: 'end'});
              } else {
                received += value.byteLength;
                if (received > size || value.byteLength > 1024 * 1024) throw new Error('Неверный размер порции файла.');
                const bytes = value.buffer.slice(value.byteOffset, value.byteOffset + value.byteLength);
                channel.port1.postMessage({type: 'chunk', bytes}, [bytes]); progress?.(received, size);
              }
            } else if (data.type === 'complete') settle();
            else if (data.type === 'cancel') fail(new DOMException('Скачивание отменено', 'AbortError'));
            else if (data.type === 'error') fail(new Error('Скачивание прервалось. Повторите попытку, оставив вкладку KVM открытой.'));
          } catch (error) { fail(error); }
        };
        channel.port1.start();
        worker.postMessage({type: 'download', protocol: 1, id, name, size}, [channel.port2]);
      });
    } finally { channel.port1.close(); await reader.cancel().catch(() => {}); }
  }
  async function download(url, {name, size, headers, onProgress} = {}) {
    parentSession(); name = safeName(name);
    const controller = new AbortController(); active.add(controller);
    try {
      // Call the picker while the user's click is still active; no whole-file Blob.
      if (typeof window.showSaveFilePicker === 'function') {
        const handle = await window.showSaveFilePicker({suggestedName: name});
        await saveToHandle(handle, url, {headers}, size, controller, onProgress);
      } else {
        await saveWithWorker(url, {headers}, name, size, controller, onProgress);
      }
    } finally { active.delete(controller); controller.abort(); }
  }
  async function pickerFetch(op) {
    parentSession();
    if (!['status', 'pick', 'revoke'].includes(op)) throw new Error('Недопустимая операция выбора файла.');
    const method = op === 'status' ? 'GET' : 'POST';
    if (typeof parent.guardPickerRequest !== 'function') throw authError();
    return parent.guardPickerRequest(op);
  }
  window.guardPickerFetch = pickerFetch;
  window.guardStorageFetch = protectedFetch;
  window.guardStorageSession = parentSession;
  window.guardStorageLogout = logout;
  window.guardStorageDownload = download;
  window.addEventListener('pagehide', () => { for (const controller of active) controller.abort(); });
})();
