/* 浏览器验收使用隔离端口，读取真实服务，不写业务数据库。 */
const {spawn}=require('node:child_process');
const path=require('node:path');
const {chromium}=require('playwright');
(async()=>{
 const srv=spawn(path.resolve('.venv/Scripts/python.exe'),['-B','-m','uvicorn','app.controller.server:app','--host','127.0.0.1','--port','18765'],{windowsHide:true,stdio:'ignore'});
 let browser;
 try {
  for(let n=0;n<60;n++){if(srv.exitCode!==null)throw Error('验收服务未启动');try{if((await fetch('http://127.0.0.1:18765/api/meta')).ok)break}catch{}await new Promise(r=>setTimeout(r,200))}
  browser=await chromium.launch({channel:'msedge',headless:true});
  const page=await browser.newPage();
  const errors=[];page.on('pageerror',e=>errors.push(e.message));
  let patchCalls=0, decisionCalls=0;
  // 受控响应：激活走直接 PATCH；删除走 POST decision。两者都不写业务库。
  await page.route('**/api/knowledge/*/activation',r=>{patchCalls++;return r.fulfill({json:{id:'V1',active:true,message:'已激活并发布'}})});
  await page.route('**/api/knowledge/*/decision',r=>{decisionCalls++;return r.fulfill({json:{id:'V1',decision:'deleted',source_deleted:false}})});
  await page.goto('http://127.0.0.1:18765/');
  await page.locator('#user').selectOption('u_zhang');
  await page.locator('#project').selectOption('proj_jia');
  await page.getByRole('button',{name:'待审核',exact:true}).click();
  const pass=page.getByRole('button',{name:'通过并激活',exact:true}).first();
  if(!(await pass.count()))throw Error('待审核页未出现「通过并激活」按钮');
  await pass.click();
  await page.getByText('已确认激活并发布，状态与 Wiki 版本一致',{exact:true}).waitFor();
  if(patchCalls!==1)throw Error('激活未走直接接口，调用次数 '+patchCalls);
  // 删除二次确认：取消不提交，确认才提交一次
  page.once('dialog',d=>d.dismiss());
  const deny=page.getByRole('button',{name:'不通过并删除',exact:true}).first();
  await deny.click();await new Promise(r=>setTimeout(r,150));
  if(decisionCalls!==0)throw Error('取消二次确认仍触发删除');
  page.once('dialog',d=>d.accept());
  await deny.click();
  await page.getByText('候选分块已删除；来源原文与其他分块保留',{exact:true}).waitFor();
  if(decisionCalls!==1)throw Error('删除未只提交一次，调用次数 '+decisionCalls);
  if(errors.length)throw Error('浏览器脚本错误：'+errors.join('；'));
  console.log('浏览器受控验收通过：直接激活、删除二次确认、取消不提交、确认仅提交一次');
 }finally{if(browser)await browser.close();srv.kill()}
})().catch(e=>{console.error(e);process.exitCode=1});
