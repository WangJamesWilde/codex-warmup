async page => {
  await page.clock.install();
  await page.reload();
  const app=page.frameLocator('#app');
  await app.locator('#enabled').getByText('运行中',{exact:true}).waitFor();
  await page.evaluate(()=>{window.failNext.warmup_refresh=1;});
  await app.locator('#refresh').click();
  await app.locator('#error').getByText('RPC -32603',{exact:false}).waitFor();
  await page.clock.fastForward(15_000);
  if(!await app.locator('#error').isVisible())throw Error('Status-only success hid the failed quota query');
  await page.clock.fastForward(60_001);
  await app.locator('#error').waitFor({state:'hidden'});
  const quotaCalls=await page.evaluate(()=>calls.filter(x=>x.name==='warmup_refresh').length);
  if(quotaCalls!==2)throw Error('Read-only retry count is incorrect');
  await page.evaluate(()=>{window.failNext.warmup_pause=1;});
  await app.locator('#toggle').click();
  await app.locator('#error').waitFor({state:'visible'});
  await page.clock.fastForward(120_001);
  if(!await app.locator('#error').isVisible())throw Error('Status success concealed failed mutation');
  const pauses=await page.evaluate(()=>calls.filter(x=>x.name==='warmup_pause'));
  if(pauses.length!==1)throw Error('A mutation was replayed');
  if(pauses[0].meta?.['codex-warmup/source']!=='management_ui')throw Error('Source hint was not sent');
  await app.locator('#toggle').click();
  await app.locator('#error').waitFor({state:'hidden'});
  await app.locator('#enabled').getByText('已暂停',{exact:true}).waitFor();
  return {passed:true,quotaCalls,mutationRetries:0,realRequests:0};
}
