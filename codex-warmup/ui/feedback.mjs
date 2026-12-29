// A refresh is read-only. A paused scheduler's old reading must not replace
// the new one on the very next status poll. Keep only a short-lived UI copy.
export function createQuotaView() {
  let preview, previousBinding;
  return (value, snapshot, now=Date.now()/1000) => {
    const saved=value.quota;
    if(snapshot) {
      preview=snapshot;
      // An unverified pre-upgrade identity may still back the paused store.
      previousBinding=saved?.account;
    }
    if(!preview) return value;
    if(!Number.isFinite(preview.at)||Math.abs(now-preview.at)>120||
       (!snapshot&&((saved?.account&&saved.account!==preview.account&&saved.account!==previousBinding)||saved?.at>=preview.at))){
      preview=undefined;
      return value;
    }
    const readable_quota={};
    for(const key of ['primary','secondary']){
      const w=preview[key];
      if(typeof w?.usedPercent==='number'&&w.resetsAt)
        readable_quota[w.windowDurationMins===10080?'secondary':key]={remaining_percent:100-w.usedPercent,resets_local:new Date(w.resetsAt*1000).toISOString()};
    }
    return {...value,quota:preview,readable_quota};
  };
}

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
