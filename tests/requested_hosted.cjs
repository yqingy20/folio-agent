// Read-only public acceptance probe. Give the private customer credential through an environment variable or protected file.
const fs = require('node:fs');
const assert = require('node:assert/strict');
const {randomUUID} = require('node:crypto');
const {chromium} = require('playwright');
const [phase, output] = process.argv.slice(2);
const base = process.env.FOLIO_URL;
const oid = process.env.FOLIO_SMOKE_ORDER;
const code = process.env.FOLIO_SMOKE_CODE || fs.readFileSync(process.env.FOLIO_CODE_FILE,'utf8').trim();
const report = fs.existsSync(output) ? JSON.parse(fs.readFileSync(output)) : {url:base};
const now = () => new Date().toISOString();
async function probe(){
  assert.equal(new URL(base).protocol,'https:');
  assert.match(oid,/^O\d{4}$/);
  const browser = await chromium.launch({headless:true, executablePath:process.env.CHROME_BIN});
  try {
    const page=await browser.newPage();
    const health=await page.request.get(base+'/_stcore/health');
    assert.equal(health.status(),200);assert.equal((await health.text()).trim(),'ok');
    await page.goto(base,{waitUntil:'domcontentloaded'});
    await page.getByLabel('Customer access code').waitFor();
    assert.equal(await page.getByRole('heading',{name:'Order desk',exact:true}).count(),0);
    await page.getByLabel('Customer access code').fill(code);
    await page.getByRole('button',{name:'Open my orders'}).click();
    await page.getByRole('heading',{name:'Order desk',exact:true}).waitFor();
    const text=()=>page.locator('body').innerText();
    const auditControls=async()=>{
      const body=await text();
      assert(!body.includes(code) && !/sk-or-v1-[a-z0-9_\-]{12,}|before_json|customer_credential|reset_backups|demo_logins/i.test(body));
      assert(!/Simulated customer|Offline rehearsal|Reset demo data|Interrupt the next lookup once/.test(body));
      report.public_controls_hidden=true;report.sensitive_fields_hidden=true;
    };
    await auditControls();
    report[phase+'_authenticated_utc']=now();
    if(phase==='before'){
      assert.equal(await page.getByRole('button',{name:'Confirm action',exact:true}).count(),0,'Existing pending request');
      const marker='Order check '+randomUUID().slice(0,8);
      report.marker=marker;
      const canary='qa-private@folio.example';
      const input=page.getByRole('textbox',{name:'Ask about an order…'});
      await input.fill('Track '+oid+'. '+marker+' '+canary);await input.press('Enter');
      await page.getByText('Track '+oid+'. '+marker+' [redacted]',{exact:true}).last().waitFor({timeout:110000});
      const responses=page.locator('[data-testid="stChatMessage"]');
      const latest=await responses.last().innerText();
      report.order_status_verified=new RegExp(oid+' is (unshipped|shipped|delivered|cancelled)\\.').test(latest);
      report.live_selection=(await text()).includes('Proposed task · lookup_order');
      report.lookup_trace=(await text()).includes('Scoped order found.');
      report.canary_redacted=!(await text()).includes(canary);
      assert(report.canary_redacted);
      report.live_model_lookup=report.order_status_verified && report.live_selection && report.lookup_trace;
      report.before_outcome=report.live_model_lookup?'verified status':'no verified live lookup';
    }else if(phase==='after'){
      await page.getByText('Track '+oid+'. '+report.marker+' [redacted]',{exact:true}).last().waitFor({timeout:35000});
      report.restored_prior_history=true;
      const query='What is the status of '+oid+'? Release check '+randomUUID().slice(0,8);
      const input=page.getByRole('textbox',{name:'Ask about an order…'});
      await input.fill(query);await input.press('Enter');
      await page.getByText(query,{exact:true}).last().waitFor({timeout:110000});
      const latest=await page.locator('[data-testid="stChatMessage"]').last().innerText();
      report.new_release_live_lookup=new RegExp(oid+' is (unshipped|shipped|delivered|cancelled)\\.').test(latest)
        && (await text()).includes('Proposed task · lookup_order') && (await text()).includes('Scoped order found.');
    }else if(phase==='verify'){
      await page.getByText('Track '+oid+'. '+report.marker+' [redacted]',{exact:true}).last().waitFor({timeout:35000});
      report.final_release_restored_history=true;
      report.final_release_https_health=health.status();
    }else throw Error('unknown phase');
    await auditControls();
    report[phase+'_result']='pass';
  }finally{await browser.close();}
}
probe().catch(e=>{report[phase+'_result']='fail';report[phase+'_error_type']=e.name;process.exitCode=1;})
.finally(()=>{fs.writeFileSync(output,JSON.stringify(report,null,2)+'\n');console.log(JSON.stringify(report));});
