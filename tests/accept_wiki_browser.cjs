/* 浏览器验收使用隔离端口，读取真实服务，不写业务数据库。 */
const {spawn}=require('node:child_process');
const fs=require('node:fs');
const path=require('node:path');
const {chromium}=require('playwright');
(async()=>{
 const srv=spawn(path.resolve('.venv/Scripts/python.exe'),['-B','-m','uvicorn','app.controller.server:app','--host','127.0.0.1','--port','18765'],{windowsHide:true,stdio:'ignore'});
 let browser;
 try {
  for(let n=0;n<60;n++){if(srv.exitCode!==null)throw Error('验收服务未启动');try{if((await fetch('http://127.0.0.1:18765/api/meta')).ok)break}catch{}await new Promise(r=>setTimeout(r,200))}
  browser=await chromium.launch({channel:'msedge',headless:true});
  const page=await browser.newPage({viewport:{width:1200,height:800}});
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  await page.goto('http://127.0.0.1:18765/wiki');
  await page.locator('button.topic-card').first().waitFor();
  await page.locator('.reader-grid article button').first().click();
  await page.locator('.reader-rail blockquote mark').first().waitFor();
  await page.locator('.reader-rail').getByText('查看 Markdown 源文',{exact:true}).click();
  await page.locator('.reader-grid pre:visible').first().waitFor();
  await page.getByRole('button',{name:'图谱总览',exact:true}).click();
  if(await page.getByRole('button',{name:/来源路径图|原文↔分块/}).count())throw Error('旧分块可视化入口仍存在');
  await page.getByRole('button',{name:'知识图谱',exact:true}).click();
  await page.getByRole('heading',{name:/证据追溯/}).waitFor();
  const panel=page.locator('.network-panel, #page section').last();
  await panel.locator('details summary').first().click();
  await panel.locator('blockquote:visible').first().waitFor();
  await page.screenshot({path:'runs/wiki-v2-browser.png'});
  const actual={页面:'知识图谱',身份:await page.locator('#user').inputValue(),空间:await page.locator('#space').inputValue(),可见原文:await panel.locator('blockquote:visible').count()};
  // 单独注入受控关系样本，验证点击方向、查看原句和切换邻居，不冒充真实业务关系。
  await page.route('**/api/wiki/*/pages*',async route=>{
   const resp=await route.fetch(),book=await resp.json();
   const [a,b]=book.pages;
   book.edges=[{src:a.id,dst:b.id,rel:'前置步骤',quote:'测试：先复核，再发布。',evidence_id:'示例分块'}];
   book.wiki_links=book.edges;await route.fulfill({json:book});
  });
  await page.locator('#refresh').click();
  const link=page.locator('nav[aria-label]').filter({hasText:'前置步骤'}).first();
  await link.waitFor();
  await page.getByText('查看关系原句与证据',{exact:true}).first().click();
  await page.getByText('测试：先复核，再发布。',{exact:true}).waitFor();
  await link.locator('button:enabled').click();
  await link.waitFor();
  // 从实际编译器的受控跨版本产物读取，不向业务库写演示资料。
  const books=JSON.parse(require('node:child_process').execFileSync(path.resolve('.venv/Scripts/python.exe'),['-B','-m','tests.test_wiki_reader'],{encoding:'utf8'}));
  let version=1;
  await page.route('**/api/wiki/*/evidence/*',r=>{
   const id=decodeURIComponent(new URL(r.request().url()).pathname.split('/').pop());
   const row=books[version].pages.flatMap(p=>p.current).find(x=>x.id===id);
   return r.fulfill({json:{before:'测试文档开头。',passage:row.content,after:'测试文档结尾。'}});
  });
  await page.route('**/api/wiki/*/pages*',r=>r.fulfill({json:books[version]}));
  await page.goto('http://127.0.0.1:18765/wiki#pages');
  await page.reload();
  await page.locator('button.topic-card').filter({hasText:'专项预算'}).click();
  await page.locator('.reader-grid li strong').getByText('仅限本期',{exact:true}).first().waitFor();
  await page.getByRole('button',{name:/^原文 · 专项预算用于设备更新规划/}).first().click();
  await page.locator('mark').filter({hasText:'专项预算用于设备更新规划。'}).waitFor();
  await page.getByText('同源参考 · 非业务关系',{exact:true}).click();
  await page.locator('summary').getByText('设备更新规划',{exact:true}).click();
  await page.locator('.reader-pair blockquote').first().waitFor();
  await page.getByRole('button',{name:'阅读该主题',exact:true}).click();
  await page.locator('.wiki-detail h2').getByText('设备更新规划',{exact:true}).waitFor();
  for(const [v,expect] of [[2,'剩余 1 项'],[3,'不再作为当前关系']]){
   version=v;await page.locator('#refresh').click();await page.getByText('本次发布更新',{exact:true}).click();
   await page.getByText(expect,{exact:false}).first().waitFor();
  }
  const real=await browser.newPage({viewport:{width:1440,height:940}});
  real.on('pageerror',e=>errors.push(e.message));
  await real.goto('http://127.0.0.1:18765/wiki');
  await real.locator('#user').selectOption('u_zhao');
  await real.locator('#space').selectOption('space_bing');
  await real.locator('.topic-card').filter({hasText:'预算复核要求'}).click();
  await real.locator('.reader-grid article button').first().click();
  await real.locator('mark').filter({hasText:'本条记录需经项目负责人复核后归档。'}).waitFor();
  await real.getByText('切分前文档全文 · 高亮为当前引用',{exact:true}).waitFor();
  await real.screenshot({path:'runs/wiki-reader-evidence.png'});
  await real.locator('.reader-rail summary').getByText('查看 Markdown 源文',{exact:true}).click();
  await real.locator('.reader-rail pre').filter({hasText:'项目负责人复核'}).waitFor();
  await real.locator('.topic-card').filter({hasText:'项目负责人复核'}).first().click();
  await real.locator('.wiki-detail h2').getByText('项目负责人复核',{exact:true}).waitFor();
  if(errors.length)throw Error(errors.join('；'));
  fs.writeFileSync('runs/wiki-v2-browser.json',JSON.stringify({...actual,受控关系样本:'方向、引文、邻居切换通过',页面错误:errors},null,2));
  console.log('真实浏览器通过：正文、Markdown、移除分块视图、同源对读、撤下依据，以及丙空间真实复核关系。');
 }finally{if(browser)await browser.close();srv.kill()}
})().catch(e=>{console.error(e);process.exitCode=1});
