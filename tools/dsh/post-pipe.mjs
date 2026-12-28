import {spawn as startProcess} from 'node:child_process';
import {unlinkSync} from 'node:fs';
import {dirname, isAbsolute, resolve as resolvePath} from 'node:path';
import {TextDecoder} from 'node:util';

const maximumRequest = 32768;
const maximumReply = 524288;
const waitMs = 10000;
const scopePattern = /^[A-Za-z0-9_.-]{1,64}$/;
const nativePattern = /^[A-Za-z0-9_.:-]{1,160}$/;
const nativeField = 'native_id';
const utf8 = new TextDecoder('utf-8', {fatal: true});

const failure = reason => new Error('dsh_post_' + reason);
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);

function processEnvironment() {
  return Object.fromEntries(Object.entries(process.env).filter(([name]) =>
    /^(systemroot|windir|tmp|temp|systemdrive)$/i.test(name)));
}

export function openPostPipe({exe, home, scope, nativeId, title, seatFile}, spawn = startProcess) {
  if (typeof exe !== 'string' || !isAbsolute(exe) || !/hjpost(?:\.exe)?$/i.test(exe)
      || typeof home !== 'string' || !isAbsolute(home)
      || (seatFile !== undefined && (typeof seatFile !== 'string' || !isAbsolute(seatFile) || dirname(resolvePath(seatFile)) !== resolvePath(home)))
      || typeof scope !== 'string' || !scopePattern.test(scope)
      || typeof nativeId !== 'string' || !nativePattern.test(nativeId)
      || typeof title !== 'string' || !title || Buffer.byteLength(title) > 180
      || /[\u0000-\u001f\u007f]/u.test(title)) throw failure('configuration');

  const argv = ['--home', home, '--operator', 'gui', 'dsh-desktop', title, scope, nativeId];
  if (seatFile) argv.push(seatFile);
  const child = spawn(exe, argv, {
    cwd: dirname(exe), shell: false, windowsHide: true, env: processEnvironment(),
    stdio: ['pipe', 'pipe', 'ignore'],
  });
  const {promise: ready, resolve: accept, reject: rejectReady} = Promise.withResolvers();
  void ready.catch(() => {});
  let online = false;
  let closed = false;
  let id = 0;
  let pending;
  let buffer = Buffer.alloc(0);
  const starting = setTimeout(() => close(failure('startup_timeout')), waitMs);

  function close(error = failure('closed')) {
    if (closed) return;
    closed = true;
    clearTimeout(starting);
    rejectReady(error);
    if (pending) {
      clearTimeout(pending.timer);
      pending.reject(error);
      pending = undefined;
    }
    if (online && seatFile && error.message === 'dsh_post_closed') {
      // Let hjpost revoke the live GUI lease before the child exits.
      child.stdin.end();
      const deadline = setTimeout(() => child.kill(), 3000);
      deadline.unref();
      child.once('exit', () => clearTimeout(deadline));
    } else {
      child.stdin.destroy();
      child.stdout.destroy();
      child.kill();
    }
  }

  function onLine(bytes) {
    let frame;
    try { frame = JSON.parse(utf8.decode(bytes)); }
    catch { close(failure('invalid_reply')); return; }
    if (!object(frame) || frame.jsonrpc !== '2.0') {
      close(failure('invalid_reply'));
      return;
    }
    if (!online) {
      const value = frame.params;
      if (frame.method !== 'gui/ready' || 'id' in frame || !object(value)
          || value.platform !== 'dsh-desktop' || value.kind !== 'gui'
          || value.proof_source !== 'native_gui'
          || typeof value.thread_id !== 'string' || !nativePattern.test(value.thread_id)) {
        close(failure('invalid_ready'));
        return;
      }
      online = true;
      clearTimeout(starting);
      accept(value);
      return;
    }
    const error = frame.error;
    if (!pending || pending.id !== frame.id
        || (object(frame.result) === object(error))) {
      close(failure('unexpected_reply'));
      return;
    }
    const request = pending;
    pending = undefined;
    clearTimeout(request.timer);
    if (error) request.reject(failure('operation_refused'));
    else request.resolve(frame.result);
  }

  child.stdout.on('data', chunk => {
    if (closed) return;
    buffer = Buffer.concat([buffer, chunk]);
    let end;
    while ((end = buffer.indexOf(10)) !== -1) {
      if (end > maximumReply) { close(failure('reply_too_large')); return; }
      const frame = buffer.subarray(0, end);
      buffer = buffer.subarray(end + 1);
      onLine(frame);
      if (closed) return;
    }
    if (buffer.length > maximumReply) close(failure('reply_too_large'));
  });
  for (const resource of [child, child.stdin, child.stdout]) {
    resource.on('error', () => close(failure('io')));
  }
  child.on('exit', () => {
    if (online && seatFile) {
      try { unlinkSync(seatFile); } catch { /* Expired credentials cannot reopen a GUI lease. */ }
    }
    close(failure('exit'));
  });

  async function call(method, params) {
    if (!object(params) || nativeField in params) throw failure('native_scope');
    await ready;
    if (closed || pending) throw failure(closed ? 'closed' : 'busy');
    const requestId = ++id;
    const request = JSON.stringify({jsonrpc: '2.0', id: requestId, method, params: {
      ...params, [nativeField]: nativeId,
    }}) + '\n';
    if (Buffer.byteLength(request) > maximumRequest) throw failure('request_too_large');
    const {promise, resolve, reject} = Promise.withResolvers();
    const timer = setTimeout(() => close(failure('timeout')), waitMs);
    pending = {id: requestId, resolve, reject, timer};
    child.stdin.write(request, error => { if (error) close(failure('io')); });
    return promise;
  }

  return {
    ready, close,
    cli:seatFile && Object.freeze({executable:exe, home, seat_file:seatFile}),
    get closed() { return closed; },
    invoke: (operation, args) => call('gui/invoke', {operation, args}),
    record: params => call('gui/record', params),
  };
}
