const expired = Symbol('read deadline');

/**
 * One private connection per reader. Never cache authorization or assume
 * unchanged on a timeout. At most one immutable JPEG in memory for 10 s.
 * The caller must discard the reader on disconnect, account or display change.
 */
export function createScreenReader(callTool, {tools = [], clock = () => performance.now()} = {}) {
  const conditional = tools.some(t => t.name === 'screenshot' &&
    t.inputSchema?.properties?.ifFrame?.type === 'string');
  let last, busy = false, disposed = false, timer;
  const drop = () => {clearTimeout(timer); last = undefined;};
  function close() {disposed = true; drop();}
  async function read() {
    if (busy || disposed) return {ok:false, reason:disposed?'closed':'busy'};
    busy = true;
    const start = clock();
    const prev = last && start >= last.at && start-last.at < 10000 ? last : null;
    drop();
    const stop = reason => ({ok:false, reason});
    try {
      const request = {name:'screenshot',arguments:prev ? {ifFrame:prev.tag} : {}};
      const reply = await boundedRead(callTool(request));
      const end = clock();
      const elapsed = end-start;
      if (disposed || reply===expired || !Number.isFinite(elapsed) || elapsed<0 || elapsed>8000)
        return stop(disposed?'closed':'timeout');
      const f = reply?.structuredContent, w = f?.transmission;
      const capture = f?.capture;
      if (reply?.isError || f?.ok!==true || typeof f.captureId!=='string' || !f.captureId ||
          f.captureId===prev?.captureId || ![f.width,f.height].every(n=>Number.isInteger(n) && n>0 && n<=4096) ||
          f.width!==f.sourceWidth || f.height!==f.sourceHeight || capture?.left!==0 || capture?.top!==0 ||
          capture.width!==f.width || capture.height!==f.height || !Number.isSafeInteger(f.size) ||
          f.size<16 || f.size>4*1024*1024) return stop('frame_unverified');
      const pictures = reply.content.filter(part=>part?.type==='image');
      const tagged = typeof w?.tag==='string' && /^[a-f0-9]{64}$/.test(w.tag);
      let data;
      if (w?.unchanged===true) {
        if (!prev || !tagged || w.tag!==prev.tag || f.width!==prev.width || f.height!==prev.height ||
            f.size!==prev.size || pictures.length) return stop('frame_unverified');
        data = prev.data;
      } else {
        if (pictures.length!==1 || pictures[0].mimeType!=='image/jpeg' ||
            typeof pictures[0].data!=='string' || pictures[0].data.length!==4*Math.ceil(f.size/3))
          return stop('frame_unverified');
        data = pictures[0].data;
      }
      if (conditional && tagged) {
        last = {at:end,tag:w.tag,data,captureId:f.captureId,width:f.width,height:f.height,size:f.size};
        timer = setTimeout(drop,10000);
        timer.unref?.();
      }
      const power = Number.isSafeInteger(w?.sampledAtMs) && w.sampledAtMs>0 &&
        typeof w.power_led_on==='boolean' && typeof w.hdmi_signal==='boolean'
        ? {power_led_on:w.power_led_on,hdmi_signal:w.hdmi_signal,sampledAtMs:w.sampledAtMs} : null;
      return {ok:true, totalMs:Math.round(elapsed), power, unchanged:w?.unchanged===true,
        frame:{width:f.width,height:f.height,captureId:f.captureId,capturedAt:f.capturedAt},
        image:{type:'image',mimeType:'image/jpeg',data}};
    } catch {return stop('transport');}
    finally {busy = false;}
  }
  return {read,close};
}

// For the response to a single, separately approved host_power_on. This
// helper only observes. Never repeat power or infer eligibility from HDMI.
export async function awaitStartup(callTool, powered, {clock=()=>performance.now()}={}) {
  const start=clock();
  let reads=0, first, lastSample=0;
  const stop=reason=>({ok:false, reason, reads, totalMs:Math.round(clock()-start)});
  if (powered?.isError || powered?.structuredContent?.button_pressed!==true)
    return stop('power_unconfirmed');
  // Slow Windows services may require a fourth read. Continue only on
  // explicit waiting states, within this single boot observation window.
  while (reads<6 && clock()-start<85000) {
    let response;
    const sent=clock();
    try {
      reads++;
      response=await boundedRead(callTool({name:'pc_status',arguments:{}}),26000);
    } catch {return stop('transport');}
    const elapsed=clock()-sent;
    if (response===expired || !Number.isFinite(elapsed) || elapsed<0 || elapsed>26000 ||
        clock()-start>90000)
      return stop('timeout');
    const d=response?.structuredContent;
    if (response?.isError || !d || typeof d.instance!=='string' || !/^[a-f0-9]{32}$/.test(d.instance) ||
        !Number.isSafeInteger(d.next_sequence) || d.next_sequence<1) return stop('unverified');
    if (first && (first.instance!==d.instance || first.next_sequence!==d.next_sequence))
      return stop('changed');
    first??={instance:d.instance,next_sequence:d.next_sequence};
    const v=d.video;
    if (!Number.isSafeInteger(v?.sampledAtMs) || v.sampledAtMs<=lastSample ||
        v.power_led_on!==true || v.state!=='on') return stop('signal_unverified');
    lastSample=v.sampledAtMs;
    if (d.startup==='verified' && observedPower(v,'video') &&
        d.verified===true && d.console_verified===true && d.agent_online===true &&
        ['logon','locked'].includes(d.console_state) && d.state==='ready' &&
        d.code==='v5_card_ready' && d.provisioned===true && d.unlock_available===true)
      return {ok:true, reads, totalMs:Math.round(clock()-start), status:d};
    if (d.code!=='console_state_unverified' || d.verified!==false ||
        d.unlock_available!==false || d.console_verified!==false) return stop('blocked');
    if (d.startup==='waiting_video' && v.matched===false) continue;
    if (d.startup==='waiting_console' && observedPower(v,'video')) continue;
    return stop('unverified');
  }
  return stop('not_ready');
}

// A power observation is never permission to press a button. In particular
// neither LED nor the HDMI receiver can distinguish S4 from S5.
export function observedPower(sample, target) {
  const video = target === 'video';
  return (video || target === 'off_or_asleep') &&
    sample?.matched === true && sample.state === (video ? 'on' : 'off_or_asleep') &&
    sample.power_led_on === video && sample.hdmi_signal === video &&
    Number.isSafeInteger(sample.samples) && sample.samples >= 2 &&
    Number.isSafeInteger(sample.sampledAtMs) && sample.sampledAtMs > 0 &&
    Number.isSafeInteger(sample.firstMatchMs) && sample.firstMatchMs >= 0 &&
    Number.isSafeInteger(sample.observedMs) && sample.observedMs >= sample.firstMatchMs;
}

// Consume the report of THIS action if available. Only extend a live,
// explicitly unmatched observation. Never replay a command or act on a timeout.
export async function awaitPower(callTool, target, { observation, windows = 2,
  timeoutMs = 20000, clock = () => performance.now() } = {}) {
  if (!['video', 'off_or_asleep'].includes(target) || !Number.isInteger(windows) ||
      windows < 1 || windows > 3 || !Number.isInteger(timeoutMs) ||
      timeoutMs < 100 || timeoutMs > 25000) throw new RangeError('Invalid observation');
  const start = clock();
  let reads = 0;
  const result = (ok, reason) => ({ok, reason, reads, totalMs: Math.round(clock() - start)});
  if (observedPower(observation, target)) return result(true, 'inline');
  let stamp = 0;
  while (reads < windows) {
    let response;
    const sent = clock();
    try {
      reads++;
      response = await boundedRead(callTool({name: 'host_power_status',
        arguments: {waitFor: target, timeoutMs}}), timeoutMs + 8000);
    } catch { return result(false, 'transport'); }
    const elapsed = clock() - sent;
    if (response === expired || !Number.isFinite(elapsed) || elapsed < 0 ||
        elapsed > timeoutMs + 8000) return result(false, 'timeout');
    const d = response?.structuredContent;
    if (response?.isError || !Number.isSafeInteger(d?.sampledAtMs) ||
        d.sampledAtMs <= stamp) return result(false, 'unverified');
    if (observedPower(d, target)) return result(true, 'observed');
    if (d.matched !== false || !Number.isSafeInteger(d.samples) || d.samples < 1 ||
        typeof d.power_led_on !== 'boolean' || typeof d.hdmi_signal !== 'boolean' ||
        !Number.isSafeInteger(d.observedMs) || d.observedMs < timeoutMs - 10)
      return result(false, 'unverified');
    stamp = d.sampledAtMs;
  }
  return result(false, 'not_observed');
}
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

/**
 * Observe the active Windows session while the display agent starts. The
 * operator must still inspect the returned image. A missing language indicator
 * at this point is not a reason to poll: check the layout at the input target.
 * The crop coordinates come from the already confirmed display geometry.
 */
export async function inspectShell(callTool, crop, { clock = () => performance.now() } = {}) {
  const {x,y,w,h} = crop ?? {};
  if (![x,y,w,h].every(Number.isSafeInteger) || x < 0 || y < 0 ||
      w < 1 || h < 1 || w + x > 8192 || h + y > 8192) throw new RangeError('Invalid crop');
  const start = clock();
  const stop = reason => ({ok:false,reason,totalMs:Math.round(clock()-start)});
  let batch;
  try {
    batch = await boundedRead(Promise.all([
      callTool({name:'pc_status',arguments:{}}),
      callTool({name:'screenshot',arguments:{x,y,w,h}})
    ]));
  } catch { return stop('incomplete'); }
  if (batch === expired) return stop('timeout');
  const [status,shot] = batch;
  const desktop = status?.structuredContent, frame = shot?.structuredContent;
  if (status?.isError || desktop?.console_verified !== true ||
      desktop.console_state !== 'unlocked' || desktop.agent_online !== true)
    return stop('desktop_unverified');
  const pictures = shot?.content?.filter?.(v=>v?.type==='image') ?? [];
  if (shot?.isError || frame?.ok !== true || typeof frame.captureId !== 'string' ||
      !frame.captureId || frame.width !== w || frame.height !== h ||
      frame.capture?.left !== x || frame.capture?.top !== y ||
      frame.capture?.width !== w || frame.capture?.height !== h ||
      pictures.length !== 1 || pictures[0].mimeType !== 'image/jpeg' ||
      typeof pictures[0].data !== 'string' || !pictures[0].data) return stop('frame_unverified');
  const totalMs = Math.round(clock()-start);
  if (!Number.isFinite(totalMs) || totalMs < 0 || totalMs > 8000) return stop('stale');
  return {ok:true,totalMs,image:pictures[0],captureId:frame.captureId};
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

// Reuse the image returned by an approved operation. A missing or malformed
// result is never a reason to run the operation again.
export async function visualSequence(callTool, { tools, previous, focusVerified,
  steps, settleMs = 80, clock = () => performance.now() }) {
  const start = clock();
  const elapsed = () => Math.round(clock() - start);
  const stop = (reason, action) => ({ok:false, reason, action, replay:false, totalMs:elapsed()});
  const advertised = name => tools?.find(t => t.name === name)?.inputSchema?.properties;
  if (!Array.isArray(tools) || !advertised('hid_key_sequence')?.visual)
    return stop('unsupported','not_sent');
  const {monitor,revision,frame} = previous ?? {};
  if (previous?.ok !== true || focusVerified !== true || !Array.isArray(steps) ||
      steps.length < 1 || steps.length > 12 || !Number.isInteger(settleMs) ||
      settleMs < 0 || settleMs > 400 || !Number.isInteger(monitor) || monitor<1 || monitor>64 ||
      typeof revision !== 'string' || !/^[a-f0-9]{32}$/.test(revision) ||
      typeof frame?.captureId !== 'string' || !frame.captureId ||
      !Number.isInteger(frame.width) || !Number.isInteger(frame.height) ||
      frame.width<=0 || frame.height<=0) return stop('unverified','not_sent');
  const expected = steps.length;
  let response;
  try {
    response = await callTool({name:'hid_key_sequence', arguments:{
      steps, focus_verified:true, visual:{monitor,revision,focus_verified:true,settleMs}
    }});
  } catch { return stop('transport','uncertain'); }
  const info = response?.structuredContent;
  if (response?.isError || info?.all_completed !== true || info.shortcuts_completed !== expected)
    return stop('incomplete','uncertain');
  let shot;
  if (info.screenshot_ok === true) {
    const pictures = Array.isArray(response.content) ? response.content.filter(v=>v?.type==='image') : [];
    if (pictures.length !== 1) return stop('frame_unverified','completed');
    shot = {ok:true, monitor:info.monitor, revision:info.revision, frame:info.frame, image:pictures[0]};
  } else if (info.screenshot_ok === false && advertised('monitor_list')?.desktop) {
    // The operation is complete. Recover only the read, never the input.
    shot = await desktopSnapshot(callTool,{clock});
  } else return stop('frame_missing','completed');
  if (!shot.ok || shot.monitor !== monitor || shot.revision !== revision ||
      typeof shot.frame?.captureId !== 'string' || !shot.frame.captureId ||
      shot.frame.captureId === frame.captureId || shot.frame.width !== frame.width ||
      shot.frame.height !== frame.height || shot.image?.mimeType !== 'image/jpeg' ||
      typeof shot.image.data !== 'string' || !shot.image.data) return stop('frame_unverified','completed');
  const totalMs = elapsed();
  if (!Number.isFinite(totalMs) || totalMs<0 || totalMs>8000) return stop('stale','completed');
  return {...shot, action:'completed', inline:info.screenshot_ok, totalMs};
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
