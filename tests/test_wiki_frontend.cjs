/* 前端函数级验收：不伪装为真实浏览器渲染或截图验收。 */
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
class Element{
 constructor(tag){this.tagName=tag;this.children=[];this.attributes={};this.value='';this.className='';this._text='';this.classList={toggle(){}};}
 set textContent(value){this._text=String(value);this.children=[];}
 get textContent(){return this._text+this.children.map(n=>typeof n==='string'?n:n.textContent).join('');}
 append(...children){this.children.push(...children);}
 replaceChildren(...children){this.children=children;this._text='';}
 setAttribute(key,value){this.attributes[key]=value;}
}
const elements=new Map();
const document={createElement:tag=>new Element(tag),getElementById:id=>{
 if(!elements.has(id))elements.set(id,new Element('div'));return elements.get(id);
},querySelectorAll:()=>[]};
function descendants(node,predicate){return node.children.flatMap(n=>typeof n==='string'?[]:[...(predicate(n)?[n]:[]),...descendants(n,predicate)]);}
function environment(){
 const ctx=vm.createContext({document,location:{hash:''},generation:0,wikiMeta:{},
  el:id=>document.getElementById(id),add(parent,tag,text){const n=document.createElement(tag);n.textContent=text;parent.append(n);return n;},
  console,Blob,URL,setTimeout,crypto:require('node:crypto').webcrypto});
 vm.runInContext(fs.readFileSync('web/wiki-explorer.js','utf8'),ctx);
 return ctx;
}
(async()=>{
 const ctx=environment(),main=new Element('main');ctx.main=main;
 vm.runInContext(`wikiBook={pages:[],edges:[],index:{markdown:'# 知识地图',entries:[
 {id:'预算',title:'预算管理',summary:'仅限设备采购',claim_count:2,evidence_count:3},
 {id:'审批',title:'审批流程',summary:'由负责人核准',claim_count:1,evidence_count:1}]}};
 renderKnowledgeMap(main);`,ctx);
 assert.equal(descendants(main,n=>n.className==='map-card').length,2,'地图必须按已发布主题展示');
 const search=descendants(main,n=>n.attributes['aria-label']==='筛选知识地图')[0];
 search.value='设备';search.oninput();
 assert.equal(descendants(main,n=>n.className==='map-card').length,1,'地图应能检索正文摘要');
 assert(main.textContent.includes('预算管理'));
 assert(!main.textContent.includes('审批流程'));
 const safe=new Element('article');ctx.safe=safe;
 ctx.markdownSample='# 测试\n<script>alert(1)</script>\n**重点**';
 vm.runInContext('readMarkdown(safe,markdownSample)',ctx);
 assert.equal(descendants(safe,n=>n.tagName==='script').length,0,'资料中的 HTML 不能执行');
 assert(safe.textContent.includes('<script>alert(1)</script>'));
 assert.equal(descendants(safe,n=>n.tagName==='strong').length,1,'应保留安全的 Markdown 强调');
 // 执行实际工作台的分组函数，不复制其业务实现。
 const work=fs.readFileSync('web/index.html','utf8').replace(/\r\n/g,'\n');
 const match=work.match(/async function loadReview\(\)\{[\s\S]*?\n\}\nel\('refreshReview'\)/);
 assert(match,'应能定位待审核列表函数');
 const fn=match[0].slice(0,match[0].lastIndexOf("\nel('refreshReview')"));
 let calls=0;
 ctx.project=()=> '甲';ctx.owner=()=>false;ctx.meta={knowledge_types:{rule:'规则制度',operation:'操作说明'},source_types:{meeting_note:'会议纪要'}};
 ctx.api=async path=>{calls++;assert.equal(decodeURIComponent(path),'projects/甲/reviews');return {candidates:[
 {id:'一',title:'规则甲',content:'待审核规则',knowledge_type:'rule',source_type:'meeting_note'},
 {id:'二',title:'规则乙',content:'另一规则',knowledge_type:'rule',source_type:'meeting_note'},
 {id:'三',title:'操作',content:'待审核流程',knowledge_type:'operation',source_type:'meeting_note'}]};};
 vm.runInContext(fn,ctx);await vm.runInContext('loadReview()',ctx);
 const list=elements.get('reviewList');
 const groups=descendants(list,n=>n.className==='candidate-group');
 assert.equal(groups.length,2,'候选须按已有知识类型分组');
 assert(groups.some(g=>g.textContent.includes('规则制度 · 2 条')));
 assert(groups.some(g=>g.textContent.includes('操作说明 · 1 条')));
 assert.equal(calls,1,'候选分类只能读取既有列表，不能发起编译请求');
 assert.equal(descendants(list,n=>n.tagName==='button').length,0,'普通成员不可出现审批按钮');
 const report={检查:['地图与摘要筛选','安全 Markdown 渲染','候选类型分组','候选零编译请求','成员无审批按钮'],结果:'通过',范围:'函数级 DOM 测试，不替代真实浏览器视觉验收'};
 fs.writeFileSync('runs/wiki-governance-frontend.json',JSON.stringify(report,null,2));
 console.log(JSON.stringify(report));
})().catch(e=>{console.error(e);process.exitCode=1;});

