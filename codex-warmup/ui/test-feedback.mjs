import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createFeedback, createQuotaView, errorMessage} from './feedback.mjs';

const week={account:'A',at:1000,primary:{windowDurationMins:10080,usedPercent:42,resetsAt:5400}};
test('single week refresh stays visible through polling without replacing the scheduler reading',()=>{
  const show=createQuotaView();
  const stored={enabled:false,quota:null};
  assert.equal(show(stored,week,1000).readable_quota.secondary.remaining_percent,58);
  assert.equal(show(stored,null,1015).quota,week);
  assert.equal(stored.quota,null);
  assert.equal(show(stored,null,1121),stored);
});
test('a pre-upgrade inactive binding cannot hide a new week-only reading',()=>{
  const show=createQuotaView();
  const old={enabled:false,quota:{account:'old-format',at:200}};
  show(old,week,1000);
  assert.equal(show(old,null,1015).quota,week);
  const other={enabled:true,quota:{account:'B',at:950}};
  assert.equal(show(other,null,1016),other);
});
test('a different binding or a newer worker reading discards the UI copy',()=>{
  for(const quota of [{account:'B',at:900},{account:'A',at:1001}]){
    const show=createQuotaView();
    show({},week,1000);
    assert.equal(show({quota},null,1015).quota,quota);
    assert.equal(show({},null,1016).quota,undefined);
  }
});
test('five-hour and weekly balances have separate labels',()=>{
  const dual={...week,primary:{windowDurationMins:300,usedPercent:5,resetsAt:2000},secondary:week.primary};
  const view=createQuotaView()({},dual,1000);
  assert.equal(view.readable_quota.primary.remaining_percent,95);
  assert.equal(view.readable_quota.secondary.remaining_percent,58);
});

test('status connection errors clear after actual status recovery',()=>{
  const f=createFeedback();
  f.fail('warmup_status','fixture');
  f.success('warmup_status');
  assert.equal(f.current,null);
});
test('unrelated polls do not claim failed mutations or quota refresh succeeded',()=>{
  for(const operation of ['warmup_enable','warmup_pause','warmup_refresh','warmup_rule_save']){
    const f=createFeedback();
    f.fail(operation,'fixture',0);
    f.success('warmup_status');
    assert.equal(f.current.operation,operation);
    f.success(operation);
    assert.equal(f.current,null);
  }
});
test('only read-only quota refresh gets an automatic probe and is rate limited',()=>{
  const f=createFeedback();
  f.fail('warmup_refresh','fixture',0);
  assert.equal(f.probe(59_999),null);
  assert.equal(f.probe(60_000),'warmup_refresh');
  assert.equal(f.probe(60_001),null);
  assert.equal(f.probe(120_000),'warmup_refresh');
  f.success('warmup_refresh');
  assert.equal(f.current,null);
  assert.equal(f.probe(180_000),null);
  for(const op of ['warmup_enable','warmup_pause','warmup_rule_save','warmup_rule_set_enabled']){
    f.fail(op,'fixture',0);
    assert.equal(f.probe(999_999),null);
  }
});
test('safe error detail includes relevant method and numeric code',()=>{
  assert.equal(errorMessage({message:'刷新失败',method:'account/read',rpc_code:-32603}),
    '刷新失败 · account/read · RPC -32603');
  assert(!errorMessage({message:'fixture',method:'private-token',rpc_code:'private-token'}).includes('private'));
});
