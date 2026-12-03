/** Inspect a complete product served by the release preview with its real headers. */
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import {createRequire} from 'node:module';

const options = Object.fromEntries(process.argv.slice(2).reduce((pairs, arg, i, args) =>
  i % 2 === 0 ? [...pairs, [arg.replace(/^--/, ''), args[i+1]]] : pairs, []));
for (const key of ['url', 'site', 'playwright-module', 'axe-script', 'browser-root', 'output']) assert(options[key], `Missing --${key}`);
const output=path.resolve(options.output), site=path.resolve(options.site);
await fs.mkdir(output,{recursive:false});
process.env.PLAYWRIGHT_BROWSERS_PATH=path.resolve(options['browser-root']);
const {chromium}=createRequire(import.meta.url)(path.resolve(options['playwright-module']));
const origin=new URL(options.url);
assert(['127.0.0.1','localhost','[::1]'].includes(origin.hostname),'Preview must be loopback');
const base=origin.href.endsWith('/') ? origin.href : origin.href+'/';
const checks=[], errors=[], external=[], screenshots=[];
const record=(name,details={})=>checks.push({name,status:'PASS',...details});
const json=async file=>JSON.parse(await fs.readFile(file,'utf8'));
let browser, failure;
const layout=async page=>{
  const state=await page.evaluate(()=>({width:innerWidth,scroll:document.documentElement.scrollWidth,
    overflow:[...document.querySelectorAll('main *,header *,footer *')].filter(el=>{
      const rect=el.getBoundingClientRect();
      return rect.width>0 && rect.height>0 && !el.classList.contains('skip-link') && (rect.left < -1 || rect.right > innerWidth+1);
    }).map(el=>el.tagName+'.'+el.className).slice(0,8)}));
  assert(state.scroll<=state.width,JSON.stringify(state));
  assert.deepEqual(state.overflow,[],JSON.stringify(state));
};
try{
  browser=await chromium.launch({headless:true});
  const context=await browser.newContext({viewport:{width:1440,height:1000},reducedMotion:'reduce'});
  // Diagnostic script is injected by automation; it is never part of the site.
  await context.addInitScript({path:path.resolve(options['axe-script'])});
  await context.route('**/*',route=>{
    if(route.request().url().startsWith(base))return route.continue();
    external.push(route.request().url());return route.abort();
  });
  const page=await context.newPage();
  page.on('pageerror',error=>errors.push(String(error)));
  page.on('console',message=>{if(message.type()==='error')errors.push(message.text());});
  const response=await page.goto(base,{waitUntil:'networkidle'});
  assert.equal(response.status(),200);
  const headers=response.headers();
  assert(headers['content-security-policy']?.includes("script-src 'self'"));
  assert(!headers['content-security-policy'].includes('unsafe-inline'));
  assert.equal(headers['x-content-type-options'],'nosniff');
  record('normal_release_preview_headers',{csp:headers['content-security-policy']});
  const names=(await fs.readdir(site)).filter(name=>name.endsWith('.html')).sort();
  for(const name of names){
    const result=await context.request.get(new URL(name,base).href);
    assert.equal(result.status(),200,name);
    assert.deepEqual(await result.body(),await fs.readFile(path.join(site,name)),name);
  }
  record('every_static_route_direct_loads_exact_packaged_bytes',{pages:names.length});
  const rootCount=await page.locator('[data-fixture-id]').count();
  assert(rootCount>0);
  const expectsNoLogos=options['expect-no-logos']==='true';
  const registeredLogos=await page.locator('.crest img').count();
  if(expectsNoLogos)assert.equal(registeredLogos,0,'Fictional no-logo rehearsal must have no registered images');
  else assert(registeredLogos>0,'The accepted product must include registered club/league images');
  const firstName=await page.locator('[data-home-name]').first().textContent();
  await page.locator('[data-search]').fill(firstName);
  assert(await page.locator('[data-filter-item]:visible').count()>=1);
  await page.locator('[data-search]').fill('No such football club zyx987');
  assert.equal(await page.locator('[data-filter-item]:visible').count(),0);
  assert(await page.locator('[data-empty]').isVisible());
  await page.locator('[data-reset]').click();
  assert.equal(await page.locator('[data-filter-item]:visible').count(),rootCount);
  assert.equal(await page.locator(':focus').getAttribute('data-search'),'');
  await page.locator('select[data-status]').selectOption('completed');
  assert.equal(await page.locator('[data-filter-item]:visible:not([data-status="completed"])').count(),0);
  await page.locator('[data-reset]').click();
  record('team_status_empty_reset_and_unchanged_underlying_population',{fixtures:rootCount});
  await page.goto(base,{waitUntil:'networkidle'});
  await page.keyboard.press('Tab');
  assert.equal(await page.locator(':focus').getAttribute('class'),'skip-link');
  await page.keyboard.press('Enter');
  assert.equal(await page.locator(':focus').getAttribute('id'),'content');
  for(let i=0;i<60;i++){
    await page.keyboard.press('Tab');
    if(await page.locator(':focus').evaluate(el=>el.tagName==='SUMMARY' && el.parentElement.classList.contains('prediction')))break;
  }
  assert.equal(await page.locator(':focus').evaluate(el=>el.tagName),'SUMMARY');
  assert(await page.locator(':focus').evaluate(el=>el.parentElement.classList.contains('prediction')));
  await page.keyboard.press('Enter');
  assert(await page.locator(':focus').evaluate(el=>el.parentElement.open));
  await page.keyboard.press('Space');
  assert.equal(await page.locator(':focus').evaluate(el=>el.parentElement.open),false);
  record('keyboard_skip_link_native_disclosure_enter_space');
  const fixtureName=names.find(name=>name.startsWith('match-'));
  const reviewRoutes=['index.html','archive.html','record.html','method.html',fixtureName,'404.html'];
  const configuration=options.configuration ? await json(path.resolve(options.configuration)) : null;
  const configurationRoot=options.configuration ? path.dirname(path.resolve(options.configuration)) : null;
  let cohortSlate;
  for(const entry of configuration?.sources.filter(source=>source.kind==='cohort') || []){
    const events=await json(path.resolve(configurationRoot,entry.input));
    for(const event of events.filter(event=>event.kind==='issue')){
      if(!cohortSlate || event.payload.fixtures.length>cohortSlate.fixtures)cohortSlate={
        fixtures:event.payload.fixtures.length,
        route:`slate-${event.payload.slate_id.replace(':','-')}.html`
      };
    }
  }
  const extraSlate=options['review-slate'] || cohortSlate?.route;
  if(extraSlate){
    assert(names.includes(extraSlate),'Requested whole-slate review route must be packaged');
    if(!reviewRoutes.includes(extraSlate))reviewRoutes.push(extraSlate);
  }
  for(const width of [1440,768,390,320]){
    await page.setViewportSize({width,height:1000});
    for(const name of reviewRoutes){
      await page.goto(new URL(name,base).href,{waitUntil:'networkidle'});
      await page.evaluate(()=>document.fonts.ready);
      await page.locator('.crest img').evaluateAll(images=>images.forEach(img=>{img.loading='eager';}));
      await page.waitForFunction(()=>[...document.querySelectorAll('.crest img')].every(img=>img.complete));
      if(!expectsNoLogos)assert.equal(await page.locator('.crest img').evaluateAll(images=>images.filter(img=>img.naturalWidth===0).length),0,'Registered logos must load');
      await layout(page);
      if(name==='index.html'){
        const first=await page.locator('[data-fixture-id]').first().boundingBox();
        const limit=520;
        assert(first.y<=limit,`First fixture starts at ${first.y}px for ${width}px viewport`);
        record('first_fixture_is_immediately_reachable',{width,top:first.y});
        const screenshot=`${width}-default-index.html.png`;
        await page.screenshot({path:path.join(output,screenshot),fullPage:true});
        screenshots.push(screenshot);
      }
      await page.locator('details').evaluateAll(nodes=>nodes.forEach(node=>{node.open=true;}));
      await layout(page);
      const axe=await page.evaluate(async()=>await globalThis.axe.run(document,{runOnly:{type:'tag',values:['wcag2a','wcag2aa','wcag21a','wcag21aa','wcag22aa']}}));
      const receipt={width,route:name,violations:axe.violations,incomplete:axe.incomplete};
      await fs.writeFile(path.join(output,`accessibility-${width}-${name}.json`),JSON.stringify(receipt,null,2));
      assert.equal(axe.violations.length,0,JSON.stringify({width,name,violations:axe.violations.map(v=>({id:v.id,targets:v.nodes.map(n=>n.target)}))}));
      const screenshot=`${width}-${name}.png`;
      await page.screenshot({path:path.join(output,screenshot),fullPage:true});
      screenshots.push(screenshot);
    }
  }
  record('responsive_open_disclosures_and_axe_wcag22aa',{widths:[320,390,768,1440],routes:reviewRoutes.length});
  await page.setViewportSize({width:640,height:1000});
  await page.goto(base,{waitUntil:'networkidle'});
  // A 1280px layout at 200% zoom has a 640 CSS-pixel viewport.
  await layout(page);
  record('two_hundred_percent_zoom_equivalent_reflow',{physicalWidth:1280,cssWidth:640,limit:'CSS viewport equivalence; physical browser zoom and touch hardware not exercised'});
  await page.goto(new URL('archive.html',base).href,{waitUntil:'networkidle'});
  if(await page.locator('select[data-season] option').count()>2){
    await page.locator('select[data-season]').selectOption({index:1});
    assert(await page.locator('[data-filter-item]:visible').count()>0);
    await page.locator('[data-reset]').click();
  }
  record('archive_season_filter_and_reset');
  if(configuration){
    let originalCount=0;
    for(const entry of configuration.sources.filter(source=>['issued','cohort'].includes(source.kind))){
      const events=await json(path.resolve(configurationRoot,entry.kind==='issued' ? entry.record : entry.input));
      for(const issue of events.filter(event=>event.kind==='issue').map(event=>event.payload)){
      for(const fixture of issue.fixtures){
        const selected=issue.forecasts.find(row=>row.fixture_id===fixture.fixture_id && row.model==='team_strength_poisson');
        const name=`match-${fixture.season}-${fixture.home}--${fixture.away}.html`;
        await page.goto(new URL(name,base).href,{waitUntil:'domcontentloaded'});
        const article=page.locator(`[data-fixture-id="${fixture.fixture_id}"]`);
        assert.equal(await article.count(),1);
        const values=await article.locator('[data-outcome]').evaluateAll(nodes=>nodes.map(node=>Number(node.dataset.probability)));
        assert.deepEqual(values,selected.probabilities);
        const scores=await article.locator('[data-score-rank]').evaluateAll(nodes=>nodes.map(node=>({score:node.querySelector('strong').textContent,probability:Number(node.dataset.probability)})));
        assert.deepEqual(scores,selected.scorelines.map(score=>({score:`${score.home_goals}–${score.away_goals}`,probability:score.probability})));
        assert((await article.textContent()).includes('Issued'));
        assert(await page.locator(`time[datetime="${issue.issued_at_utc}"]`).count()>=1);
        originalCount++;
      }
      }
    }
    record('all_original_selected_values_ranks_and_issue_times',{fixtures:originalCount});
  }
  const noscript=await browser.newContext({javaScriptEnabled:false,viewport:{width:390,height:900}});
  const fallback=await noscript.newPage();
  await fallback.goto(base,{waitUntil:'networkidle'});
  assert.equal(await fallback.locator('[data-fixture-id]').count(),rootCount);
  assert.equal(await fallback.locator('[data-filters]:visible').count(),0);
  await fallback.locator('details.prediction summary').first().click();
  assert(await fallback.locator('details.prediction').first().evaluate(node=>node.open));
  assert.equal(await fallback.locator('details.prediction').first().locator('[data-outcome]').count(),3);
  await layout(fallback);
  await noscript.close();
  record('javascript_disabled_saved_content_and_native_disclosure');
  if(expectsNoLogos){
    await page.goto(base,{waitUntil:'networkidle'});
    assert(await page.locator('.crest-unavailable').count()>0);
    assert.equal(await page.locator('[data-home-name]').count(),rootCount);
    assert.equal(await page.locator('[data-away-name]').count(),rootCount);
    record('fictional_unregistered_logo_backplates_keep_names',{limit:'No image-failure claim: this explicit fictional rehearsal has no registered images'});
  }else{
  const broken=await browser.newContext({viewport:{width:390,height:900}});
  await broken.route('**/logos/*',route=>route.abort());
  const missing=await broken.newPage();
  await missing.goto(base,{waitUntil:'networkidle'});
  await missing.locator('.crest img').evaluateAll(images=>images.forEach(img=>{img.loading='eager';}));
  await missing.waitForFunction(()=>[...document.querySelectorAll('.crest img')].every(img=>img.hidden));
  assert(await missing.locator('.crest-unavailable').count()>0);
  assert.equal(await missing.locator('[data-home-name]').count(),rootCount);
  assert.equal(await missing.locator('[data-away-name]').count(),rootCount);
  assert.equal(await missing.locator('.crest img:visible').count(),0);
  await layout(missing);
  await missing.screenshot({path:path.join(output,'390-missing-logos.png'),fullPage:true});
  screenshots.push('390-missing-logos.png');
  await broken.close();
  record('missing_logo_backplates_keep_names_and_layout');
  }
  assert.deepEqual(errors,[]);
  assert.deepEqual(external,[]);
  record('no_unexpected_browser_errors_or_external_requests');
  await context.close();
}catch(error){failure=String(error?.stack||error);}
finally{
  const version=browser?.version();
  await browser?.close();
  await fs.writeFile(path.join(output,'browser-report.json'),JSON.stringify({status:failure?'FAIL':'PASS',browser:version,checks,screenshots,errors,external,failure,
    limits:['Chromium only','No physical touch device or screen reader','Automated accessibility complements manual inspection','200% reflow checked by CSS viewport equivalence; physical browser zoom not exercised']},null,2));
}
if(failure)throw new Error(failure);
console.log(`PASS: ${checks.length} browser checks; ${screenshots.length} screenshots; Chromium ${browser.version()}`);
