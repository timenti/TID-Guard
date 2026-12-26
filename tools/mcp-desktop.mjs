const expired = Symbol('read deadline');
// Stop waiting even if the transport never settles. Only for read-only calls.
// A late response cannot authorize an action or change the returned timings.
async function boundedRead(promise, ms = 8000) {
  let timer;
  const deadline = new Promise(resolve => {
    timer = setTimeout(() => resolve(expired), ms);
  });
  try {
    return await Promise.race([promise, deadline]);
  } finally {
    clearTimeout(timer);
  }
}

/**
 * Read-only inventory for an existing, authenticated NanoKVM MCP client.
 * The three reads are independent. This is not a transaction, an input
 * authorization or a substitute for revalidating focus and the session.
 */
export async function inspectDesktop(callTool, { clock = () => performance.now() } = {}) {
  const start = clock();
  const timings = {};
  async function read(name) {
    const sent = clock();
    try {
      const result = await callTool({ name, arguments: {} });
      if (!result || result.isError) return null;
      const data = result.structuredContent ??
        JSON.parse(result.content?.find(part => part.type === 'text')?.text);
      return data && typeof data === 'object' && !Array.isArray(data) ? data : null;
    } catch {
      // Transport failures may contain request headers. Do not retain them.
      return null;
    } finally {
      timings[name] = Math.round(clock() - sent);
    }
  }
  const batch = await boundedRead(Promise.all([
    read('host_power_status'), read('monitor_list'), read('pc_status')
  ]));
  const totalMs = Math.round(clock() - start);
  const stop = reason => ({ ok: false, reason, timings: {...timings}, totalMs });
  if (batch === expired) return stop('timeout');
  const [power, display, consoleState] = batch;
  if (!power || !display || !consoleState) return stop('incomplete');
  // An inventory can span a stalled tunnel. Do not pass an old revision on.
  if (!Number.isFinite(totalMs) || totalMs < 0 || totalMs > 8000) return stop('stale');
  if (power.power_led_on !== true || power.hdmi_signal !== true) return stop('no_video');
  const verified = Object.hasOwn(consoleState, 'console_verified')
    ? consoleState.console_verified : consoleState.verified;
  if (verified !== true || consoleState.console_state !== 'unlocked')
    return stop('desktop_unverified');
  const { mode, revision, monitors } = display;
  if (!Number.isInteger(mode) || mode < 1 || mode > 64 ||
      typeof revision !== 'string' || !/^[a-f0-9]{32}$/.test(revision) ||
      !Array.isArray(monitors) || monitors.filter(m => m?.id === mode).length !== 1)
    return stop('display_unverified');
  return { ok: true, monitor: mode, revision, timings, totalMs };
}

/** Call only when monitor_list advertises desktop. Never downgrade on errors. */
export async function desktopSnapshot(callTool, { clock = () => performance.now() } = {}) {
  const start = clock();
  const stop = reason => ({ ok: false, reason, totalMs: Math.round(clock() - start) });
  let result;
  try {
    result = await boundedRead(callTool({ name: 'monitor_list', arguments: {desktop: true} }));
    if (result === expired) return stop('timeout');
  } catch {
    return stop('incomplete');
  }
  const data = result?.structuredContent;
  if (!data || result.isError || data.screenshot_ok !== true ||
      data.console_verified !== true || data.console_state !== 'unlocked' ||
      data.power_led_on !== true || data.hdmi_signal !== true) return stop('desktop_unverified');
  const { mode, revision, monitors, frame } = data;
  if (!Number.isInteger(mode) || mode < 1 || mode > 64 ||
      typeof revision !== 'string' || !/^[a-f0-9]{32}$/.test(revision) ||
      !Array.isArray(monitors) || monitors.filter(m => m?.id === mode).length !== 1)
    return stop('display_unverified');
  const images = Array.isArray(result.content) ? result.content.filter(p => p?.type === 'image') : [];
  if (images.length !== 1 || images[0].mimeType !== 'image/jpeg' ||
      typeof images[0].data !== 'string' || !images[0].data ||
      typeof frame?.captureId !== 'string' || !frame.captureId ||
      !Number.isInteger(frame.width) || !Number.isInteger(frame.height) ||
      frame.width <= 0 || frame.height <= 0) return stop('frame_unverified');
  const totalMs = Math.round(clock() - start);
  if (!Number.isFinite(totalMs) || totalMs < 0 || totalMs > 8000) return stop('stale');
  return { ok:true, monitor:mode, revision, totalMs, image:images[0], frame };
}

/**
 * Connection diagnostic only, immediately after a known tunnel restart.
 * Never accepts a tool name, arguments, or access to the power buttons.
 * A delayed first response cannot replace the result of the later check.
 */
export async function checkTunnel(callTool, { delayMs = 4500, clock = () => performance.now() } = {}) {
  if (!Number.isInteger(delayMs) || delayMs < 3000 || delayMs > 8000)
    throw new RangeError('Expected a delay between 3000 and 8000 ms');
  const start = clock();
  async function check() {
    try {
      const result = await callTool({ name: 'host_power_status', arguments: {} });
      if (!result || result.isError) return false;
      const d = result.structuredContent ??
        JSON.parse(result.content?.find(part => part.type === 'text')?.text);
      return typeof d?.power_led_on === 'boolean' && typeof d?.hdmi_signal === 'boolean'
        && Number.isSafeInteger(d?.sampledAtMs) && d.sampledAtMs > 0;
    } catch {
      return false;
    }
  }
  const first = await boundedRead(check(), delayMs);
  const result = first === expired ? await boundedRead(check(), delayMs) : first;
  return { ok: result === true, reads: first === expired ? 2 : 1,
           totalMs: Math.round(clock() - start) };
}
