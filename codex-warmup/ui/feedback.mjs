// A successful status poll is not evidence that a failed mutation succeeded.
export function createFeedback() {
  let current = null;
  let nextReadProbe = 0;
  return {
    get current() { return current; },
    fail(operation, message, now = Date.now()) {
      current = {operation, message};
      nextReadProbe = now + 60_000;
    },
    success(operation) {
      if (current?.operation === operation ||
          (current?.operation === 'connection' && operation === 'warmup_status')) current = null;
    },
    probe(now = Date.now()) {
      if (current?.operation !== 'warmup_refresh' || now < nextReadProbe) return null;
      nextReadProbe = now + 60_000;
      return 'warmup_refresh';
    },
  };
}

export function errorMessage(detail) {
  const methods = new Set(['account/read', 'account/rateLimits/read', 'model/list',
    'thread/read', 'thread/list', 'turn/list']);
  const message = typeof detail?.message === 'string' ? detail.message : '操作未完成，请查看后台诊断。';
  const parts = [message];
  if (methods.has(detail?.method)) parts.push(detail.method);
  if (Number.isInteger(detail?.rpc_code)) parts.push('RPC ' + detail.rpc_code);
  if (Number.isInteger(detail?.winerror)) parts.push('Windows ' + detail.winerror);
  return parts.join(' · ');
}
