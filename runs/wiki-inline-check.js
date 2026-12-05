
const el=id=>document.getElementById(id);
let generation=0,wikiMeta={};
function add(parent,tag,text){const n=document.createElement(tag);n.textContent=text;parent.append(n);return n}
async function initWikiMeta(){
 try{const r=await fetch('/api/meta',{cache:'no-store'});wikiMeta=await r.json()}catch(e){wikiMeta={}}
 const us=el('user'),old=us.value;us.replaceChildren();
 // 身份数据只从 /api/meta 拿，role_hint 由后端算好；前端不硬编码身份、不猜权限。
 for(const u of (wikiMeta.demo_users||[]))us.add(new Option(u.role_hint?u.label+' · '+u.role_hint:u.label,u.user_id));
 if([...us.options].some(o=>o.value===old))us.value=old;
 const sf=el('sourceFilter'),cur=sf.value;
 for(const [v,label] of Object.entries(wikiMeta.source_types||{}))sf.add(new Option(label,v));
 if([...sf.options].some(o=>o.value===cur))sf.value=cur;
}
/* ---- 受影响主题反查（不足清单 ⑦）：撤回前先看这条来源支撑了哪些结论 ---- */
function sourceTypeOptions(){return Object.entries(wikiMeta.source_types||{})}
async function renderImpact(){
 const main=el('page');
 const box=add(main,'div','');box.id='impactBox';
 add(box,'h3','来源 → 受影响主题反查');
 const row=add(box,'div','');row.className='imp-row';
 const sel=add(row,'select','');for(const [v,label] of sourceTypeOptions())sel.add(new Option(label,v));
 sel.value='meeting_note';
 const inp=add(row,'input','');inp.placeholder='source_id 或稳定 source_name';
 const inpRev=add(row,'input','');inpRev.placeholder='或直接填写来源 ID（关系图来源节点）';
 const btn=add(row,'button','查询受影响主题');
 const out=add(box,'div','');
 btn.onclick=async()=>{
   if(!inp.value.trim() && !inpRev.value.trim()){out.textContent='请输入来源标识或 revision_id';return}
   const q=new URLSearchParams({source_type:sel.value,source_id:inp.value.trim(),source_name:inp.value.trim(),revision_id:inpRev.value.trim()});
   try{
     const r=await fetch('/api/wiki/'+encodeURIComponent(el('space').value)+'/impact?'+q,
       {headers:{'X-User-Id':el('user').value.trim()},cache:'no-store'});
     const d=await r.json();if(!r.ok)throw Error(d.error||('HTTP '+r.status));
     out.replaceChildren();
     if(!d.revisions.length){add(out,'p','该来源没有关联的知识。');return}
     add(out,'p','来源文档数：'+d.revision_count+'，涉及主题数：'+d.topic_count);
     for(const rev of d.revisions){
       add(out,'p','▸ 来源 '+rev.revision_id+'（'+(rev.active_count||0)+' 条激活知识）');
       for(const t of rev.topics){
         const range=t.active?'已激活':'未激活';
         add(out,'p','　· '+t.topic+'（'+t.version_id+'，'+t.review_status+'，'+range+'）')}}
     if(d.revisions.some(x=>x.withdrawn))add(out,'small','带【已撤回】标记的来源，其关联知识已不在手册与问答中出现。');
   }catch(e){out.textContent='查询失败：'+e.message}
 };
}

/* ---- 知识关系图（只读视图；切换身份/空间/日期随 load() 清空重建） ---- */
async function showGraph(topic){
 const g=++generation,main=el('page');main.replaceChildren();
 const head=add(main,'div','');head.className='topic-row';
 const back=add(head,'button','← 返回手册');back.onclick=()=>load();
 add(head,'h3','关系图 · '+topic);
 const box=add(main,'div','');box.id='graphBox';add(box,'p','加载中…');
 try{
   const q=new URLSearchParams({topic});
   const r=await fetch('/api/wiki/'+encodeURIComponent(el('space').value)+'/graph?'+q,
     {headers:{'X-User-Id':el('user').value.trim()},cache:'no-store'});
   const d=await r.json();if(!r.ok)throw Error(d.error||('HTTP '+r.status));
   if(g!==generation)return;
   box.replaceChildren();
   const legend=add(box,'div','节点：蓝底=主题，白底=当前激活知识，绿底=来源文档。边：收录 / 依据。');
   legend.className='g-legend';
   if(d.truncated)add(box,'p','⚠ 节点过多已截断，只显示前 '+d.nodes.length+' 个。');
   box.append(renderSvg(d.nodes,d.edges,showNodeDetail));
   const detail=add(box,'div','');detail.id='nodeDetail';
   detail.textContent='点击图中节点查看详情。';
   const txt=add(main,'div','');txt.id='graphText';
   add(txt,'h3','文字关系列表');
   for(const line of d.text)add(txt,'p',line);
 }catch(e){if(g===generation){box.replaceChildren();add(box,'p','关系图加载失败：'+e.message)}}}

function renderSvg(nodes,edges,onPick){
 const byId={};nodes.forEach(n=>byId[n.id]=n);
 const versions=nodes.filter(n=>n.type==='version');
 const revisions=nodes.filter(n=>n.type==='revision');
 const W=680,rowH=64,topY=56;
 const H=topY+rowH*Math.max(versions.length,1)+rowH*(revisions.length?revisions.length:0)+30;
 const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
 svg.setAttribute('viewBox','0 0 '+W+' '+H);
 const X_TOPIC=110,X_VER=340,X_REV=570;
 const vy={};versions.forEach((n,i)=>vy[n.id]=topY+20+rowH*i);
 const ry={};revisions.forEach((n,i)=>{const first=edges.find(e=>e.dst===n.id&&e.rel==='依据');ry[n.id]=first&&vy[first.src]!==undefined?vy[first.src]:topY+20+rowH*i});
 // 先画边再画节点（线在框下）
 for(const e of edges){
   const a=byId[e.src],b=byId[e.dst];if(!a||!b)continue;
   const ax=a.type==='topic'?X_TOPIC:a.type==='version'?X_VER:X_REV;
   const bx=b.type==='topic'?X_TOPIC:b.type==='version'?X_VER:X_REV;
   const ay=a.type==='topic'?topY:a.type==='version'?vy[a.id]:ry[a.id];
   const by2=b.type==='topic'?topY:b.type==='version'?vy[b.id]:ry[b.id];
   const p=document.createElementNS('http://www.w3.org/2000/svg','path');
   p.setAttribute('class','gedge');p.setAttribute('d','M'+ax+' '+ay+' C'+((ax+bx)/2)+' '+ay+' '+((ax+bx)/2)+' '+by2+' '+bx+' '+by2);
   svg.append(p);
   const t=document.createElementNS('http://www.w3.org/2000/svg','text');
   t.setAttribute('class','gedge-label');t.setAttribute('x',(ax+bx)/2);t.setAttribute('y',(ay+by2)/2-4);
   t.setAttribute('text-anchor','middle');t.textContent=e.rel;svg.append(t);}
 // 节点详情（不足清单 ⑧）：点击节点把完整字段展示到图下方详情面板
 const node=(n,x,y,w,h,cls)=>{const g=document.createElementNS('http://www.w3.org/2000/svg','g');
   g.style.cursor='pointer';
   g.addEventListener('click',()=>onPick && onPick(n));
   const r=document.createElementNS('http://www.w3.org/2000/svg','rect');
   r.setAttribute('x',x-w/2);r.setAttribute('y',y-h/2);r.setAttribute('width',w);r.setAttribute('height',h);r.setAttribute('rx',8);
   r.setAttribute('class',cls);g.append(r);
   const t=document.createElementNS('http://www.w3.org/2000/svg','text');
   t.setAttribute('x',x);t.setAttribute('y',y+4);t.setAttribute('text-anchor','middle');t.setAttribute('font-size','12');
   t.textContent=n.label.length>16?n.label.slice(0,15)+'…':n.label;g.append(t);
   const sub=document.createElementNS('http://www.w3.org/2000/svg','text');
   sub.setAttribute('x',x);sub.setAttribute('y',y+18);sub.setAttribute('text-anchor','middle');sub.setAttribute('font-size','10');sub.setAttribute('fill','#536572');
   if(n.type==='version')sub.textContent='已激活';
   if(n.type==='revision')sub.textContent=n.revision_id;g.append(sub);svg.append(g);};
 const t0=nodes.find(n=>n.type==='topic');
 if(t0)node(t0,X_TOPIC,topY,150,44,'gnode-topic');
 versions.forEach(n=>node(n,X_VER,vy[n.id],190,44,'gnode-version g-'+n.phase));
 revisions.forEach(n=>node(n,X_REV,ry[n.id],170,44,'gnode-revision'));
 return svg;}

function showNodeDetail(n){
 const d=el('nodeDetail');if(!d)return;
 const lines=[];
 if(n.type==='topic')lines.push('主题：'+n.label,'类别：'+n.category,'空间：'+n.space_id);
 if(n.type==='version'){
   lines.push('知识：'+n.id,'主题：'+n.label,'状态：已激活','知识更新时间：'+(n.updated_at||'未知'));
   if(n.confirmed_by)lines.push('确认：'+n.confirmed_by+' @ '+(n.confirmed_at||''));
 }
 if(n.type==='revision')lines.push('来源文档：'+n.revision_id,'定位：'+n.label);
 d.textContent=lines.join('\n');
}

initWikiMeta().finally(()=>load(true))