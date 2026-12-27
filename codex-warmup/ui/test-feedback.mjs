import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createFeedback, errorMessage} from './feedback.mjs';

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
