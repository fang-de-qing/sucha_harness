/* 主题知识浏览器：关联是发现线索，不是事实推理。 */
const ALL_WIKI_MODES=['map','library','pages','overview','network','audit','answers','maintenance','operations'];
let wikiBook=null, wikiMode=ALL_WIKI_MODES.includes(location.hash.slice(1))?location.hash.slice(1):'map', selectedPage='', graphCleanup=null;

async function wikiRequest(path,options={}){
 const response=await fetch('/api/wiki/'+encodeURIComponent(el('space').value)+path,{...options,headers:{...options.headers,'X-User-Id':el('user').value.trim()},cache:'no-store'});
 const data=await response.json();if(!response.ok)throw Object.assign(Error(data.error||data.detail||'读取失败'),{status:response.status});return data;
}
function wikiQuery(){const q=new URLSearchParams();if(el('sourceFilter').value)q.set('source_type',el('sourceFilter').value);return '?'+q}
async function load(reload=false){
 const g=++generation;if(graphCleanup)graphCleanup();wikiBook=null;el('page').replaceChildren();
 try{
  if(reload){const previous=el('space').value;el('space').replaceChildren();const r=await fetch('/api/spaces',{headers:{'X-User-Id':el('user').value.trim()},cache:'no-store'});if(!r.ok)throw Error('无法读取项目，请检查身份');const d=await r.json();if(g!==generation)return;for(const s of d.spaces)el('space').add(new Option(s.name,s.space_id));el('space').value=d.spaces.find(s=>s.space_id===previous)?.space_id||d.spaces.find(s=>s.space_type==='project')?.space_id||d.spaces[0]?.space_id||''}
  if(!el('space').value){add(el('page'),'p','没有可读项目');return}
  const d=await wikiRequest('/pages'+wikiQuery());if(g!==generation)return;wikiBook={...d,edges:d.wiki_links??d.edges};renderExplorer();
 }catch(e){if(g===generation)add(el('page'),'p',e.message)}
}
function wikiTabs(main){
 const tabs=add(main,'nav','');tabs.className='wiki-tabs';
 for(const [key,label] of [['map','知识地图'],['library','Wiki 库'],['pages','主题知识'],['overview','图谱总览'],['network','知识图谱'],['audit','来源核查'],['answers','回答专题'],...(wikiBook?.can_publish?[['maintenance','知识巡检'],['operations','操作史']]:[])]){const b=add(tabs,'button',label);b.className=wikiMode===key?'active':'';b.onclick=()=>{wikiMode=key;location.hash=key==='pages'?'':key;renderExplorer()}}
}
function renderExplorer(){
 if(graphCleanup)graphCleanup();const main=el('page');main.replaceChildren();
 if(wikiMode==='library'){renderLibrary(main);return}
 if(!wikiBook)return;
 const hero=add(main,'section','');hero.className='wiki-hero';add(hero,'small','项目知识 · 随负责人发布更新');add(hero,'h2',wikiBook.space);add(hero,'p',`${wikiBook.pages.length} 个主题 · ${new Set(wikiBook.edges.map(e=>JSON.stringify([e.src,e.rel,e.dst]))).size} 条有原文的业务关系 · ${new Set(wikiBook.pages.flatMap(p=>p.sources)).size} 份来源文档 · ${wikiBook.as_of}`);
 add(hero,'small',(wikiBook.compiler_status||'尚未发布')+' · '+(wikiBook.release_id||'无版本'));
 if(wikiBook.policy_migration_pending)add(hero,'p',wikiBook.policy_migration_pending+' 条正式证据沿用旧编译规则。日常增删不会触发全量模型调用；如需迁移，请显式编译并审核。').className='wiki-warning';
 const compile=add(hero,'button','编译 / 迁移规则草稿（负责人）');
 compile.hidden=!wikiBook.can_publish; compile.onclick=async()=>{compile.disabled=true;try{const draft=await wikiRequest('/compile',{method:'POST'});const preview=add(hero,'details','');preview.open=true;add(preview,'summary','审核编译草稿：'+draft.pages.length+' 个主题');add(preview,'p','新增：'+(draft.added||[]).join('、')+'；修改：'+(draft.changed||[]).join('、')+'；移除：'+(draft.removed||[]).join('、'));for(const p of draft.pages){add(preview,'h3',p.title);for(const c of p.claims)add(preview,'p',c.text);for(const l of p.links)add(preview,'small','关联：'+l.target+'；原文：'+l.quote)}const publish=add(preview,'button','核实无误，发布此草稿');publish.onclick=async()=>{publish.disabled=true;try{await wikiRequest('/publish',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({draft_id:draft.draft_id})});await load()}catch(e){add(preview,'p',e.message);publish.disabled=false}}}catch(e){add(hero,'p',e.message)}finally{compile.disabled=false}};
 if(wikiBook.can_publish&&wikiBook.previous_release){const undo=add(hero,'button','回滚到前一发布版（负责人）');undo.onclick=async()=>{if(!confirm('回滚整个空间？紧急撤回不会被恢复。'))return;undo.disabled=true;try{await wikiRequest('/rollback',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({release_id:wikiBook.release_id})});await load()}catch(e){add(hero,'p',e.message);undo.disabled=false}}}
 wikiTabs(main);readerChanges(main);
 if(wikiMode==='map'){renderKnowledgeMap(main);return}
 if(wikiMode==='answers'){renderSavedAnswers(main);return}
 if(wikiMode==='operations'){renderOperations(main);return}
 if(wikiMode==='maintenance'){renderMaintenance(main);return}
 if(wikiMode==='overview'){renderOverview(main);return}
 if(wikiMode==='audit'){renderImpact();return}
 if(wikiMode==='network'){renderNetwork(main);return}
 const layout=add(main,'div','');layout.className='wiki-layout';const side=add(layout,'aside','');const search=add(side,'input','');search.placeholder='搜索主题、正文…';search.setAttribute('aria-label','搜索知识主题');
 const list=add(side,'div','');const detail=add(layout,'section','');detail.className='wiki-detail';
 const visible=()=>wikiBook.pages.filter(p=>!el('sourceFilter').value||p.evidence.some(r=>r.source_type===el('sourceFilter').value));
 const drawList=()=>{list.replaceChildren();const term=search.value.trim().toLowerCase();for(const p of visible().filter(p=>(p.title+' '+p.evidence.map(r=>r.content).join(' ')).toLowerCase().includes(term))){const b=add(list,'button','');b.className='topic-card'+(selectedPage===p.id?' selected':'');add(b,'small',[...new Set(p.current.map(r=>wikiMeta.source_types?.[r.source_type]||r.source_type))].join(' / '));add(b,'strong',p.title);add(b,'small',`${p.claims.length} 条结论 · ${p.current.length} 个依据分块${p.conflict?' · 待复核冲突':''}`);b.onclick=()=>{selectedPage=p.id;drawList();showPage(p,detail)}}};
 search.oninput=drawList;const initial=visible().find(p=>p.id===selectedPage)||visible()[0];selectedPage=initial?.id||'';drawList();if(initial)showPage(initial,detail);else add(detail,'p','暂无已确认知识，请先上传并确认材料。');
}
// 仅解析阅读所需的 Markdown 子集：不执行 HTML，不从材料创建外部链接。
function readMarkdown(parent,text){
 let list=null,kind='',code=null;
 const inline=(node,line)=>{for(const token of line.split(/(\*\*[^*]+\*\*|`[^`]+`)/g)){
  if(token.startsWith('**')&&token.endsWith('**')&&token.length>4)add(node,'strong',token.slice(2,-2));
  else if(token.startsWith('`')&&token.endsWith('`')&&token.length>2)add(node,'code',token.slice(1,-1));
  else node.append(token)}};
 for(const line of text.split(/\r?\n/)){
  if(/^\s*```/.test(line)){code=code?null:add(parent,'pre','');list=null;continue}
  if(code){code.append(line+'\n');continue}
  const h=/^(#{1,6})\s+(.+)/.exec(line),item=/^\s*([-*+] |\d+\. )(.+)/.exec(line);
  if(item){const tag=/^\d/.test(item[1])?'ol':'ul';if(!list||tag!==kind){list=add(parent,tag,'');kind=tag}inline(add(list,'li',''),item[2]);continue}
  list=null;if(!line.trim())continue;
  if(h){inline(add(parent,'h'+Math.min(6,3+h[1].length),''),h[2]);continue}
  inline(add(parent,line.startsWith('> ')?'blockquote':'p',''),line.replace(/^> /,''));
 }
}
function blockText(r){return (r?.content||'').trim()||'暂无原文'}
function excerpt(text){const t=text.replace(/\s+/g,' ').trim();return t.length>42?t.slice(0,42)+'…':t}
function showPage(page,container){
 container.replaceChildren();
 const index=new Map(wikiBook.pages.map(p=>[p.id,p]));
 const lookup=new Map(wikiBook.pages.flatMap(p=>p.current.map(r=>[r.id,r])));
 const openPage=id=>{selectedPage=id;wikiMode='pages';renderExplorer()};
 const jump=(parent,label,fn)=>{const b=add(parent,'button',label);b.onclick=fn;return b};
 const rows=page.current;
 const types=[...new Set(rows.map(r=>wikiMeta.source_types?.[r.source_type]||r.source_type).filter(Boolean))];
 add(container,'small',types.join(' / ')+' · 已发布 Wiki');add(container,'h2',page.title);
 if(page.conflict)add(container,'p','存在不同规则表述，请核对原文及适用范围；不代表已确认冲突。').className='wiki-warning';
 const grid=add(container,'div','');grid.className='reader-grid';
 const body=add(grid,'section',''),rail=add(grid,'aside','');rail.className='reader-rail';
 add(body,'h3','Wiki 结论');
 const toc=add(body,'details','');add(toc,'summary','本页目录');
 const groups=new Map();
 for(const c of page.claims){const r=lookup.get(c.evidence_ids[0]);let sections=r?.section_path;
  if(typeof sections==='string'){try{sections=JSON.parse(sections)}catch{sections=[]}}
  const title=Array.isArray(sections)&&sections.length?sections.join(' / '):'当前结论';
  if(!groups.has(title))groups.set(title,[]);groups.get(title).push(c)}
 const mdText=t=>String(t).replace(/[\r\n]+/g,' ').replace(/([\\`*_{}[\]()#+.!<>|~-])/g,'\\$1');
 const md=['# '+mdText(page.title),''];
 const evidence=add(rail,'section','');add(evidence,'h3','证据原文');const proof=add(evidence,'div','');proof.setAttribute('aria-live','polite');
 let proofRequest=0;
 async function showProof(r,quote,focus=true){
  const request=++proofRequest;
  proof.replaceChildren();if(!r){add(proof,'p','当前版本没有可见原文。');return}
  add(proof,'strong',r.source);add(proof,'small','知识更新时间：'+(r.updated_at||'未记录')+' · 文档生成：'+(r.document_generated_at||'未记录'));
  if(r.start!=null)add(proof,'small','原文字符区间：['+r.start+', '+r.end+')');
  const state=add(proof,'small','正在读取切分前的文档…');
  let before='',after='',passage=r.content;
  try{const d=await wikiRequest('/evidence/'+encodeURIComponent(r.id)+'?release_id='+encodeURIComponent(wikiBook.release_id));
   if(request!==proofRequest||!proof.isConnected)return;
   before=d.before;passage=d.passage;after=d.after;state.textContent='切分前文档全文 · 高亮为当前引用';
  }catch(err){if(request!==proofRequest||!proof.isConnected)return;
   if(![404,409].includes(err.status)){state.textContent='无法读取文档，请刷新后重试。';return}
   if(err.status===404||err.message.includes('Wiki 已更新')){state.textContent=err.message;return}
   state.textContent='仅显示已发布摘录：'+err.message}
  const block=add(proof,'blockquote',''),at=quote?passage.indexOf(quote):-1;
  block.append(before);if(at<0)add(block,'mark',passage);else{block.append(passage.slice(0,at));add(block,'mark',quote);block.append(passage.slice(at+quote.length))}block.append(after);
  const mark=block.querySelector('mark');if(mark)block.scrollTop+=mark.getBoundingClientRect().top-block.getBoundingClientRect().top-block.clientHeight/3;
  if(focus){proof.tabIndex=-1;proof.focus();proof.scrollIntoView({block:'nearest'})}
 }
 for(const [title,claims] of groups){const h=add(body,'h3',title);jump(toc,title,()=>h.scrollIntoView({block:'center'}));md.push('## '+mdText(title),'');
  for(const c of claims){const para=add(body,'article','');
   const wholeSlice=c.evidence_ids.some(id=>lookup.get(id)?.content===c.text);
   readMarkdown(para,wholeSlice&&c.text.length>160?c.text.slice(0,160)+'…':c.text);
   for(const id of c.evidence_ids){const r=lookup.get(id);if(r)jump(para,'原文 · '+excerpt(blockText(r)),()=>showProof(r,c.text))}
   md.push(c.text,'','依据：'+c.evidence_ids.map(id=>mdText(blockText(lookup.get(id)))).join('、'),'');
  }
 }
 const first=page.claims[0];showProof(lookup.get(first?.evidence_ids[0]),first?.text,false);
 const raw=add(rail,'details','');add(raw,'summary','查看 Markdown 源文');add(raw,'pre',page.markdown??md.join('\n'));evidence.after(raw);
 const same=add(rail,'details','');add(same,'summary','同源参考 · 非业务关系');
 const others=wikiBook.pages.filter(p=>p.id!==page.id&&p.sources.some(id=>page.sources.includes(id)));
 if(!others.length)add(same,'p','没有其他可见主题引用同一份文档。');
 same.ontoggle=()=>{if(!same.open||same.dataset.ready)return;same.dataset.ready='1';for(const other of others){const pair=add(same,'details','');add(pair,'summary',other.title);
  for(const id of other.sources.filter(i=>page.sources.includes(i))){const cols=add(pair,'div','');cols.className='reader-pair';
   for(const p of [page,other]){const col=add(cols,'div','');add(col,'strong',p.title);
    for(const r of p.current.filter(x=>x.source_id===id)){add(col,'small',r.source);add(col,'blockquote',r.content)}}}
  jump(pair,'阅读该主题',()=>openPage(other.id))}}
 const actions=add(body,'details','');add(actions,'summary','按需生成主题整理稿');
 const result=add(actions,'div','');const synth=jump(actions,'生成 / 更新主题整理稿',async()=>{
  synth.disabled=true;try{const d=await wikiRequest('/pages/'+encodeURIComponent(page.id)+'/synthesize'+wikiQuery(),{method:'POST'});
   result.replaceChildren();for(const s of d.sections){add(result,'h3',s.title);for(const c of s.claims)add(result,'p',c.text)}}
  catch(e){result.textContent=e.message}finally{synth.disabled=false}});
}
function readerChanges(main){
 const d=wikiBook.changes;if(!d)return;
 const panel=add(main,'details','');add(panel,'summary',wikiBook.previous_release?'本次发布更新':'首次发布 · 阅读基线');
 add(panel,'p','新增结论 '+d.new_claims.length+' 条，退出当前版本 '+d.removed_claims+' 条；不再成立的业务关系 '+d.removed_edges+' 条。');
 panel.ontoggle=()=>{if(!panel.open||panel.dataset.ready)return;panel.dataset.ready='1';
 const titles=new Map(wikiBook.pages.map(p=>[p.id,p.title]));
 for(const c of d.new_claims){const b=add(panel,'button',titles.get(c.page)+'：'+c.text);b.onclick=()=>{selectedPage=c.page;wikiMode='pages';renderExplorer()}}
 for(const r of d.relations)add(panel,'p',titles.get(r.src)+' ─ '+r.rel+' → '+titles.get(r.dst)+'：新增 '+r.added+' 项依据，撤下 '+r.lost+' 项，剩余 '+r.remaining+' 项'+(r.remaining?'。':'，不再作为当前关系。'));
 };
}
function renderNetwork(main){
 const panel=add(main,'section','');add(panel,'h3','业务关系 · 当前主题的一跳邻居');
 const select=add(panel,'select','');select.setAttribute('aria-label','选择中心主题');
 for(const p of wikiBook.pages)select.add(new Option(p.title,p.id));
 if(wikiBook.pages.some(p=>p.id===selectedPage))select.value=selectedPage;
 const detail=add(panel,'div','');
 function draw(){detail.replaceChildren();const id=select.value;selectedPage=id;
 const name=i=>wikiBook.pages.find(p=>p.id===i)?.title||i;
 const edges=wikiBook.edges.filter(e=>e.src===id||e.dst===id);
 if(!edges.length)add(detail,'p','没有原文支持的业务关系。');
 for(const e of edges){
  const card=add(detail,'article',''),path=add(card,'nav','');path.className='wiki-actions';
  path.setAttribute('aria-label',name(e.src)+'，'+e.rel+'，'+name(e.dst));
  for(const [kind,value] of [['主题',e.src],['关系',e.rel],['主题',e.dst]]){
   if(kind==='关系'){add(path,'strong',' ── '+value+' → ');continue}
   const node=add(path,'button',name(value));node.disabled=value===id;
   node.onclick=()=>{select.value=value;draw()};
  }
  const proof=add(card,'details','');add(proof,'summary','查看关系原句与证据');
  add(proof,'blockquote',e.quote);
 }
 add(detail,'h3','证据追溯 · 主题 → 结论 → 分块 → 来源');
 const page=wikiBook.pages.find(p=>p.id===id);
 for(const c of page?.claims||[]){const card=add(detail,'details','');add(card,'summary',c.text);
 for(const i of c.evidence_ids){const r=page.current.find(x=>x.id===i);if(!r)continue;
 add(card,'p','来源：'+r.source);
 add(card,'small',r.start==null?'未记录字符位置':'原文字符区间：['+r.start+', '+r.end+')');add(card,'blockquote',r.content)}}
 }select.onchange=draw;draw();
}
el('user').onchange=()=>load(true);el('space').onchange=el('sourceFilter').onchange=()=>load();el('refresh').onclick=()=>load();


function renderOverview(main,groupBy='upload'){
 const panel=add(main,'section','');add(panel,'h3','图谱总览');
 const pages=wikiBook.pages,ids=new Set(pages.map(p=>p.id));
 const edges=wikiBook.edges.filter(e=>e.quote&&e.evidence_id&&ids.has(e.src)&&ids.has(e.dst));
 add(panel,'p',pages.length+' 个主题 · '+new Set(edges.map(e=>JSON.stringify([e.src,e.rel,e.dst]))).size+' 条定向关系 · '+edges.length+' 条关系引文。点击主题查看证据，拖动节点或空白处调整视图，滚轮缩放。');
 if(!wikiBook.release_id)add(panel,'small','当前服务未返回新版发布编号；不展示缺少关系原句的旧连线。');
 if(!pages.length)return;
 if(!edges.length)add(panel,'small','本空间暂无有原文支持的业务关系。可进入主题页核对证据原文。');
 const bar=add(panel,'div','');bar.className='wiki-actions';
 const grouping=add(bar,'select','');grouping.setAttribute('aria-label','主题分区方式');
 grouping.add(new Option('按上传资料类型分区','upload'));grouping.add(new Option('按章节推测业务领域','section'));grouping.value=groupBy;
 grouping.onchange=()=>{if(graphCleanup)graphCleanup();panel.remove();renderOverview(main,grouping.value)};
 const zoomOut=add(bar,'button','缩小'),zoomIn=add(bar,'button','放大'),reset=add(bar,'button','重置视图');
 const ns='http://www.w3.org/2000/svg';
 function svg(parent,tag,attrs){const n=document.createElementNS(ns,tag);for(const [k,v] of Object.entries(attrs))n.setAttribute(k,v);parent.append(n);return n}
 const paper=svg(panel,'svg',{width:'100%',height:'470',role:'group','aria-label':'当前空间主题关系图'});
 paper.style.cssText='background:#101b32;border-radius:14px;touch-action:none;user-select:none;cursor:grab';
 const defs=svg(paper,'defs',{}),marker=svg(defs,'marker',{id:'overview-arrow',viewBox:'0 0 10 10',refX:9,refY:5,markerWidth:7,markerHeight:7,orient:'auto'});
 svg(marker,'path',{d:'M0 0 L10 5 L0 10 Z',fill:'#58d9c7'});
 const layer=svg(paper,'g',{}),nodes=new Map(),lines=[];
 const linked=new Set(edges.flatMap(e=>[e.src,e.dst]));
 const ordered=[...pages].sort((a,b)=>Number(linked.has(b.id))-Number(linked.has(a.id)));
 const domains=[['预算',/预算/,'#62b5ff'],['规划',/规划|项目方案|项目计划/,'#59dec1'],['会议',/会议/,'#ffbe72'],['风险',/风险/,'#fa8fae'],['职责分工',/责任人|职责分工/,'#bc9aff'],['功能',/功能说明|产品功能/,'#84cded'],['结算',/结算/,'#dfbc73'],['执行反馈',/执行反馈/,'#ed9bb4'],['案例复盘',/历史案例|复盘/,'#abd187']];
 const types=Object.fromEntries(domains.map(([key,,color])=>[key,[key,color]]));types.uncategorized=['待归类','#a9bacf'];types.mixed=['跨领域','#afafa5'];
 const natureNames={rule:'规则',progress:'进展',lesson:'经验',operation:'操作',feedback:'反馈',uncategorized:'未分类'};
 const domainOf=text=>domains.filter(([,re])=>re.test(text)).map(([key])=>key);
 function paths(r){let path=r.section_path;if(typeof path==='string'){try{path=JSON.parse(path)}catch{return []}}return Array.isArray(path)?path:[]}
 function identify(p){
 const rows=p.current?.length?p.current:p.evidence||[];
 if(groupBy==='upload'){const keys=[...new Set(rows.map(r=>r.source_type).filter(Boolean))].sort();
 const names=keys.map(k=>wikiMeta.source_types?.[k]||k);if(!keys.length)return {key:'uncategorized',reason:'没有上传类型'};
 const key='upload:'+keys.join('+');types[key]=[names.join(' / '),domains[Math.max(0,Object.keys(wikiMeta.source_types||{}).indexOf(keys[0]))%domains.length][2]];
 return {key,reason:'上传时指定：'+names.join(' / ')}}
 const fromSections=rows.flatMap(r=>{for(const title of paths(r).slice().reverse()){const hits=domainOf(title);if(hits.length)return hits}return []});
 for(const [terms,source] of [[fromSections,'分块章节'],[domainOf(p.title),'主题标题'],[rows.flatMap(r=>domainOf(r.topic||'')),'分块标题']]){
 const hits=[...new Set(terms)];if(hits.length)return {key:hits.length===1?hits[0]:'mixed',reason:source+'：'+hits.join('、')}}
 return {key:'uncategorized',reason:'章节和标题没有明确业务标记'};
 }
 const buckets=new Map(),origins=new Map();
 for(const p of ordered){const d=identify(p);origins.set(p.id,d.reason);if(!buckets.has(d.key))buckets.set(d.key,[]);buckets.get(d.key).push(p)}
 const groups=[...buckets].sort((a,b)=>b[1].length-a[1].length);
 const pick=add(bar,'select','');pick.setAttribute('aria-label','聚焦业务领域');pick.add(new Option('全部业务领域',''));
 for(const [key,rows] of groups)pick.add(new Option((types[key]?.[0]||key)+' · '+rows.length,key));
 const nature=add(bar,'select','');nature.setAttribute('aria-label','筛选知识性质');nature.add(new Option('全部知识性质',''));for(const [key,name] of Object.entries(natureNames))nature.add(new Option(name,key));
 const find=add(bar,'input','');find.type='search';find.placeholder='查找主题标题';find.setAttribute('aria-label','查找主题标题');
 const info=add(panel,'p','悬停查看完整标题；点击圆点查看原文。'+(groupBy==='upload'?'分区取自上传资料类型，不表示业务关系。':'颜色按章节、标题归纳领域，不是数据库标签或业务关系。'));
 const w=1000,h=560,home=new Map(),labels=[];
 const cols=Math.min(3,groups.length),nr=Math.ceil(groups.length/cols),cw=w/cols,ch=h/nr;
 groups.forEach(([key,rows],j)=>{const cx=(j%cols+.5)*cw,cy=(Math.floor(j/cols)+.55)*ch;
 const color=(types[key]||types.uncategorized)[1];const label=svg(layer,'text',{x:cx,y:cy-ch*.44,'text-anchor':'middle',fill:color,'font-size':16,'font-weight':650});label.textContent=(types[key]?.[0]||key)+' · '+rows.length;labels.push([key,label]);
 rows.forEach((p,i)=>{const ang=i*2.39996,r=Math.sqrt((i+.5)/rows.length);
 home.set(p.id,{x:cx+cw*.43*r*Math.cos(ang),y:cy+ch*.35*r*Math.sin(ang),key,color,i})})});
 let x=0,y=0,k=1,drag=null,hover='';
 function emphasis(){const term=find.value.trim().toLowerCase(),type=pick.value;
 for(const [id,n] of nodes){const near=id===hover||edges.some(e=>(e.src===id&&e.dst===hover)||(e.dst===id&&e.src===hover));
 const match=(!term||n.title.toLowerCase().includes(term))&&(!type||n.key===type)&&(!nature.value||n.kinds.includes(nature.value));
 n.g.style.opacity=match?(hover&&!near?.35:1):.1;n.label.style.display=match&&(near||k>=2.5||term||(!hover&&n.i===0))?'':'none';
 n.circle.setAttribute('stroke-width',near?3:1);}
 for(const [key,label] of labels)label.style.opacity=type&&key!==type?.2:1;
 for(const [line,e] of lines)line.style.opacity=hover&&e.src!==hover&&e.dst!==hover?.12:.85;
 }
 function view(){paper.setAttribute('viewBox',[x,y,w/k,h/k].join(' '));emphasis()}
 find.oninput=()=>{hover='';emphasis();const count=[...nodes.values()].filter(n=>(!pick.value||n.key===pick.value)&&(!nature.value||n.kinds.includes(nature.value))&&n.title.toLowerCase().includes(find.value.trim().toLowerCase())).length;info.textContent='匹配 '+count+' 个主题；点击高亮圆点查看证据。'};
 nature.onchange=()=>find.oninput();
 pick.onchange=()=>{const group=groups.findIndex(([key])=>key===pick.value);k=group<0?1:Math.max(1,Math.min(cols,nr));x=group<0?0:(group%cols+.5)*cw-w/(2*k);y=group<0?0:(Math.floor(group/cols)+.5)*ch-h/(2*k);view();find.oninput()};
 function scale(f){const old=k;k=Math.min(8,Math.max(.45,k*f));x+=(w/old-w/k)/2;y+=(h/old-h/k)/2;view()}
 zoomOut.onclick=()=>scale(.8);zoomIn.onclick=()=>scale(1.25);
 for(const e of edges){const line=svg(layer,'line',{stroke:'#58d9c7','stroke-width':2,'marker-end':'url(#overview-arrow)'});svg(line,'title',{}).textContent=e.rel+'：'+e.quote;lines.push([line,e])}
 function openNode(id){selectedPage=id;wikiMode='pages';location.hash='pages';renderExplorer()}
 for(const [i,p] of ordered.entries()){
 const g=svg(layer,'g',{'data-topic':p.id,role:'button',tabindex:0,'aria-label':p.title});g.style.cursor='pointer';
 const loc=home.get(p.id),degree=edges.filter(e=>e.src===p.id||e.dst===p.id).length;
 const n={g,...loc,title:p.title,kinds:[p.category,...(p.current||[]).map(r=>r.knowledge_type)]};nodes.set(p.id,n);
 svg(g,'circle',{r:13,fill:'transparent'});n.circle=svg(g,'circle',{r:Math.min(13,6+Math.sqrt(degree)*2),fill:loc.color,stroke:'#152136'});
 n.label=svg(g,'text',{'text-anchor':'middle',y:20,fill:'white','font-size':11,stroke:'#101b32','stroke-width':3,'paint-order':'stroke','pointer-events':'none'});n.label.textContent=p.title.length>14?p.title.slice(0,13)+'…':p.title;
 g.onmouseenter=g.onfocus=()=>{hover=p.id;info.textContent=p.title+' · '+(types[loc.key]?.[0]||loc.key)+' · '+degree+' 条业务关系 · 归类依据：'+origins.get(p.id);emphasis()};
 g.onmouseleave=g.onblur=()=>{hover='';emphasis()};
 svg(g,'title',{}).textContent=p.title;g.onkeydown=e=>{if(['Enter',' '].includes(e.key)){e.preventDefault();openNode(p.id)}};
 }
 function paint(){for(const n of nodes.values())n.g.setAttribute('transform','translate('+n.x+' '+n.y+')');
 for(const [line,e] of lines){const a=nodes.get(e.src),b=nodes.get(e.dst),dx=b.x-a.x,dy=b.y-a.y,t=Math.min(.47,1/Math.max(Math.abs(dx)/10,Math.abs(dy)/10,.001));for(const [key,v] of Object.entries({x1:a.x+t*dx,y1:a.y+t*dy,x2:b.x-t*dx,y2:b.y-t*dy}))line.setAttribute(key,v)}}
 reset.onclick=()=>{x=y=0;k=1;pick.value='';nature.value='';find.value='';hover='';ordered.forEach(p=>Object.assign(nodes.get(p.id),home.get(p.id)));view();paint()};
 paper.onwheel=e=>{e.preventDefault();scale(e.deltaY<0?1.15:1/1.15)};
 paper.onpointerdown=e=>{if(e.button!==0)return;drag={id:e.target.closest('[data-topic]')?.dataset.topic,a:e.clientX,b:e.clientY,moved:false};paper.setPointerCapture(e.pointerId)};
 paper.onpointermove=e=>{if(!drag)return;const dx=e.clientX-drag.a,dy=e.clientY-drag.b;if(!drag.moved&&Math.hypot(dx,dy)<4)return;drag.moved=true;const unit=1/paper.getScreenCTM().a;
 if(drag.id){const n=nodes.get(drag.id);n.x+=dx*unit;n.y+=dy*unit;paint()}else{x-=dx*unit;y-=dy*unit;view()}drag.a=e.clientX;drag.b=e.clientY};
 paper.onpointerup=()=>{if(!drag)return;const d=drag;drag=null;if(!d.moved&&d.id)openNode(d.id)};paper.onpointercancel=()=>{drag=null};
 view();paint();
}


function sourceLabel(t){const m={rule:'规则制度',progress:'项目进展',operation:'操作说明',lesson:'历史经验',feedback:'反馈',uncategorized:'未分类'};return m[t]||t||'未分类'}
async function renderLibrary(main){
 wikiTabs(main);const box=add(main,'section','');box.className='wiki-detail';add(box,'h3','Wiki 库 · 当前空间的主题页与发布版本');
 const info=add(box,'small','加载中…');const g=generation;
 try{
  const d=await wikiRequest('/library');
  if(g!==generation||wikiMode!=='library')return;
  const version=d.release_id?'版本 '+d.release_id.slice(0,8):(d.compiler_status||'未发布');
  info.textContent=`${d.space} · ${d.page_count} 个主题页 · ${version} · ${d.as_of||''}（服务端按身份校验，仅当前空间）`;
  const search=add(box,'input','');search.type='search';search.placeholder='搜索本空间主题、结论…';
  const place=add(box,'div','');
  const draw=()=>{
   place.replaceChildren();const term=search.value.trim().toLowerCase();
   const rows=d.pages.filter(p=>!term||(p.title+' '+p.claims.map(c=>c.text).join(' ')).toLowerCase().includes(term));
   if(!rows.length){add(place,'small','当前空间没有匹配的主题');return}
   for(const p of rows){
    const card=add(place,'details','');const sum=add(card,'summary',p.title);
    sum.append(' 〔'+sourceLabel(p.category)+' · '+p.claim_count+' 结论 · '+p.evidence_count+' 条依据〕');
    for(const c of p.claims)add(card,'p',c.text);
    if(!p.claims.length)for(const r of p.current)add(card,'p',r.content);
    add(card,'small','来源：'+(p.sources.join('、')||'无')+' · '+d.space_id);
   }
  };
  search.oninput=draw;draw();
 }catch(e){if(g===generation&&wikiMode==='library')info.textContent='加载失败：'+e.message}
}

// 地图只读取服务端授权发布投影，不对待激活资料做模型归类。
function renderKnowledgeMap(main){
 const entries=wikiBook.index?.entries||wikiBook.pages.map(p=>({id:p.id,title:p.title,summary:p.claims?.[0]?.text||'',claim_count:p.claims?.length||0,evidence_count:p.current?.length||0}));
 const intro=add(main,'div','');intro.className='map-heading';
 add(intro,'h2','从主题开始，沿证据阅读');
 add(intro,'p','目录与正文来自同一发布版本；待激活资料不在此处。');
 if(wikiBook.index?.markdown)downloadWiki(intro,'导出 index.md','index.md',wikiBook.index.markdown);
 const search=add(intro,'input','');search.placeholder='搜索主题与结论摘要';search.setAttribute('aria-label','筛选知识地图');
 const grid=add(main,'div','');grid.className='knowledge-map';
 const draw=()=>{grid.replaceChildren();const term=search.value.trim().toLowerCase();
 for(const [n,e] of entries.entries()){if(!(e.title+' '+e.summary).toLowerCase().includes(term))continue;
 const card=add(grid,'button','');card.className='map-card';
 add(card,'small','主题 '+String(n+1).padStart(2,'0'));add(card,'h3',e.title);
 add(card,'p',e.summary);add(card,'small',e.claim_count+' 条结论 · '+e.evidence_count+' 条证据');
 card.onclick=()=>{selectedPage=e.id;wikiMode='pages';location.hash='pages';renderExplorer()};}
 if(!grid.children.length)add(grid,'p','暂无匹配的已发布主题。');};
 search.oninput=draw;draw();
 if(wikiBook.lint){const panel=add(main,'details','');panel.className='health-panel';add(panel,'summary','结构巡检 · '+wikiBook.lint.errors+' 个错误 · 零模型调用');
 for(const f of wikiBook.lint.findings){const p=wikiBook.pages.find(p=>p.id===f.page_id);add(panel,'p',(p?.title||'知识库')+' · '+f.code)}
 add(panel,'small','孤立主题仅为导航提示；本检查不自动裁决业务矛盾。');}
}

function downloadWiki(parent,label,name,text){
 const b=add(parent,'button',label);b.onclick=()=>{const url=URL.createObjectURL(new Blob([text],{type:'text/markdown;charset=utf-8'}));const a=document.createElement('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000)};
}
async function renderOperations(main){
 const g=generation,box=add(main,'section','');box.className='operations-panel';
 add(box,'h2','知识操作史');add(box,'p','记录真实操作与原因，不从系统轨迹猜测知识变化。旧操作未记录的原因不会补造。');
 try{const d=await wikiRequest('/operations');if(g!==generation||wikiMode!=='operations')return;
 downloadWiki(box,'导出 log.md','log.md',d.markdown);
 if(!d.items.length)add(box,'p','尚无新操作记录；旧发布版本未追补虚构日志。');
 for(const item of d.items){const card=add(box,'article','');card.className='operation-event';
 add(card,'small',item.created_at+' · '+item.operator_id);add(card,'h3',item.operation);add(card,'p',item.reason);
 const info=item.details||{};add(card,'small','新增 '+(info.added?.length||0)+' · 修改 '+(info.changed?.length||0)+' · 移除 '+(info.removed?.length||0));
 if(item.release_id)add(card,'small','发布版：'+item.release_id);
 const details=add(card,'details','');add(details,'summary','审计元数据');add(details,'pre',JSON.stringify(info,null,2));}
 }catch(e){if(g===generation&&wikiMode==='operations')add(box,'p',e.message)}
}
async function renderSavedAnswers(main){
 const g=generation,box=add(main,'section','');box.className='saved-answers';
 add(box,'h2','回答专题');add(box,'p','显式保存的回答经负责人审核后展示；专题只帮助定位原始证据，不成为新的业务依据。来源变化时自动停用。');
 try{const d=await wikiRequest('/answers');if(g!==generation||wikiMode!=='answers')return;
 if(!d.items.length)add(box,'p','暂无专题。可在工作台的正式回答下选择“沉淀为回答专题”。');
 for(const t of d.items){const card=add(box,'article','');card.className='saved-answer';
 add(card,'small',({draft:'待审核 · 不参与正式检索',published:'已审核 · 依赖原始证据',invalid:'依据失效 · 已停止使用',rejected:'已驳回'})[t.status]||t.status);
 add(card,'h3',t.title);if(t.status==='invalid')continue;
 add(card,'p','原问题：'+t.question);readMarkdown(card,t.answer);
 add(card,'small','原始证据：'+t.evidence_ids.join('、'));
 const refs=add(card,'div','');refs.className='wiki-actions';
 for(const id of t.evidence_ids){const page=wikiBook.pages.find(p=>p.current.some(r=>r.id===id));if(!page)continue;
 const jump=add(refs,'button','核对证据 '+id);jump.onclick=()=>{selectedPage=page.id;wikiMode='pages';location.hash='pages';renderExplorer()};}
 if(t.can_review)for(const [approve,label] of [[true,'核实后发布'],[false,'驳回专题']]){const btn=add(card,'button',label);btn.onclick=async()=>{
 const reason=prompt('请填写处理原因（选填）','');if(reason===null)return;btn.disabled=true;
 try{await wikiRequest('/answers/'+encodeURIComponent(t.id)+'/decision',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({approve,reason})});if(g===generation&&wikiMode==='answers')renderExplorer()}catch(e){add(card,'p',e.message);btn.disabled=false}};}
 }
 }catch(e){if(g===generation&&wikiMode==='answers')add(box,'p',e.message)}
}
function renderMaintenance(main){
 const g=generation,box=add(main,'section','');box.className='maintenance-panel';
 add(box,'h2','知识巡检');add(box,'p','检查当前正式知识的引用、覆盖、关系与导航问题；零模型调用，不自动改写业务事实。不同规则仅提示复核范围。');
 const btn=add(box,'button','运行全库结构巡检');const output=add(box,'div','');
 btn.onclick=async()=>{btn.disabled=true;output.replaceChildren();try{const d=await wikiRequest('/lint',{method:'POST'});if(g!==generation||wikiMode!=='maintenance')return;
 add(output,'h3',d.findings.length+' 个检查项 · '+d.errors+' 个结构错误');add(output,'small',d.scope+' · 发布版 '+(d.release_id||'无')+' · 模型调用 '+d.model_calls);
 if(!d.findings.length)add(output,'p','本轮未发现结构问题。');
 for(const f of d.findings){const card=add(output,'article','');const page=wikiBook.pages.find(p=>p.id===f.page_id);
 add(card,'strong',f.code);add(card,'p',(page?.title||'知识库')+' · '+({open:'待处理',acknowledged:'已确认需处理',dismissed:'已忽略'})[f.status]);
 if(f.reason)add(card,'p','处理原因：'+f.reason);
 if(page){const jump=add(card,'button','查看主题');jump.onclick=()=>{selectedPage=page.id;wikiMode='pages';location.hash='pages';renderExplorer()};}
 for(const [status,label] of [['acknowledged','确认需处理'],['dismissed','说明原因并忽略']]){const action=add(card,'button',label);action.onclick=async()=>{
 const reason=prompt('处理原因（必填）','');if(!reason?.trim())return;action.disabled=true;
 try{await wikiRequest('/lint/'+f.id+'/decision',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({status,reason})});action.textContent='已记录';add(card,'p',reason)}catch(e){add(card,'p',e.message);action.disabled=false}};}}
 }catch(e){if(g===generation&&wikiMode==='maintenance')add(output,'p',e.message)}finally{btn.disabled=false}};
}
