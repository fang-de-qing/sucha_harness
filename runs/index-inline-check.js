
const el=id=>document.getElementById(id),user=()=>el('user').value,project=()=>el('project').value;
let spaces=[],meta={},tab='chat',session=crypto.randomUUID(),editing='',viewingDocument='';
function tell(text,bad=false){el('notice').textContent=text;el('notice').className=bad?'bad':'good'}
function add(parent,tag,text){const n=document.createElement(tag);n.textContent=text;parent.append(n);return n}
function owner(){return currentSpace()?.my_role==='项目owner'}
function currentSpace(){return spaces.find(s=>(s.project_id||'general')===project())}
async function api(path,method='GET',body){const identity=user();const r=await fetch('/api/'+path,{method,headers:{'Content-Type':'application/json','X-User-Id':identity},body:body===undefined?undefined:JSON.stringify(body)});const d=await r.json();if(identity!==user())throw Error('身份已切换，请重试');if(!r.ok)throw Error(typeof d.error==='string'?d.error:JSON.stringify(d.detail||d));return d}
function handle(fn){return async ev=>{ev?.preventDefault();try{await fn(ev)}catch(e){tell(e.message,true)}}}
function options(id,values){el(id).replaceChildren();for(const [value,text] of Object.entries(values)){const o=add(el(id),'option',text);o.value=value}}
// 身份数据只从 /api/meta 拿：user_id / label / role_hint 全由后端算好，前端不硬编码、不逐个请求 /api/spaces 猜权限。
// 身份只经 X-User-Id 请求头传递，绝不写进 JSON body。
async function init(){meta=await api('meta');const sel=el('user'),old=sel.value;sel.replaceChildren();for(const u of meta.demo_users||[]){const o=add(sel,'option',u.role_hint?u.label+' · '+u.role_hint:u.label);o.value=u.user_id}if([...sel.options].some(o=>o.value===old))sel.value=old;options('sourceType',meta.source_types);options('knowledgeType',meta.knowledge_types);el('knowledgeType').value='uncategorized';options('editType',meta.knowledge_types);await loadProjects()}
async function loadProjects(){const d=await api('spaces');spaces=d.spaces;const old=project();el('project').replaceChildren();for(const s of spaces){const o=add(el('project'),'option',s.name);o.value=s.project_id||'general'}if(spaces.some(s=>(s.project_id||'general')===old))el('project').value=old;await changedProject()}
async function changedProject(){session=crypto.randomUUID();el('messages').replaceChildren();el('feedbackList').replaceChildren();el('reviewList').replaceChildren();el('knowledgeList').replaceChildren();el('documentList').replaceChildren();el('memberList').replaceChildren();const sp=currentSpace();const kind=sp?.space_type==='team_public'?'团队公共空间（通用知识）':'项目空间';el('role').textContent=spaces.length?`可读 ${spaces.length} 个空间 · 当前${kind}：${owner()?'可编辑、确认激活与停用':'可阅读和提交候选'}`:'没有可读空间';el('memberForm').classList.toggle('hide',!owner());await showTab(tab)}
async function showTab(key){tab=key;for(const n of document.querySelectorAll('body>section'))n.classList.toggle('hide',n.id!==key);if(!project())return;if(key==='knowledge')await loadKnowledge();if(key==='documents')await loadDocuments();if(key==='members')await loadMembers();if(key==='feedback')await loadFeedback();if(key==='review')await loadReview()}
for(const b of document.querySelectorAll('[data-tab]'))b.onclick=handle(()=>showTab(b.dataset.tab));
el('user').onchange=handle(async()=>{el('documentDialog').close();el('editDialog').close();await loadProjects()});el('project').onchange=handle(changedProject);
el('file').onchange=handle(async()=>{const f=el('file').files[0];if(f){if(f.size>6000000)throw Error('文档过大，请控制在 200 万字符（约 6MB）内');el('raw').value=await f.text();if(!el('docName').value)el('docName').value=f.name}});
el('uploadForm').onsubmit=handle(async()=>{if(!project())throw Error('请先选择项目');const d=await api('upload','POST',{project:project(),topic:el('title').value,source_name:el('docName').value,source_id:el('docId').value,source_type:el('sourceType').value,generated_at:el('generatedAt').value,knowledge_type:el('knowledgeType').value,content:el('raw').value});tell(d.duplicate?'来源已存在，未重复生成知识':`已保存来源 ${d.source_id}，生成 ${d.count} 条未激活知识`)});
function renderPending(box,items){
 if(!items.length)return;
 const wrap=add(box,'section','');wrap.className='pending-wrap';
 add(wrap,'strong','关键词命中的未激活记录（仅供参考，不是现行依据）');
 const field=add(wrap,'select','');field.setAttribute('aria-label','筛选时间类型');
 field.add(new Option('按知识更新时间','updated_at'));field.add(new Option('按来源文档生成时间','document_generated_at'));
 function dateInput(label){const l=add(wrap,'label',label);const n=add(l,'input','');n.type='date';return n}
 const start=dateInput('从'),end=dateInput('至');const reset=add(wrap,'button','清除日期');
 const count=add(wrap,'p',''),list=add(wrap,'div',''),prev=add(wrap,'button','上一页'),next=add(wrap,'button','下一页');let page=0;
 function draw(){
 const key=field.value;
 const rows=items.filter(i=>{const day=(i[key]||'').slice(0,10);return (!start.value||day>=start.value)&&(!end.value||(day&&day<=end.value))}).sort((a,b)=>(b[key]||'').localeCompare(a[key]||''));
 const pages=Math.max(1,Math.ceil(rows.length/20));page=Math.max(0,Math.min(page,pages-1));
 count.textContent='全部命中 '+items.length+' 条，当前筛选 '+rows.length+' 条'+(rows.length?' · 第 '+(page+1)+' / '+pages+' 页':'');
 list.replaceChildren();prev.disabled=page===0;next.disabled=page>=pages-1;
 for(const i of rows.slice(page*20,page*20+20)){const det=add(list,'details','');add(det,'summary',(i.replaced_by?'已被替换 → '+i.replaced_by:'待审核／未激活')+' · '+i.topic+' · '+(key==='updated_at'?'更新：':'文档生成：')+(i[key]||'未知'));add(det,'p',i.content);
 add(det,'small','命中词：'+i.matched_keywords.join('、')+'；文档生成时间：'+(i.document_generated_at||'未知')+'；知识更新时间：'+(i.updated_at||'未知'));
 if(i.source_id){const btn=add(det,'button','查看来源文档');btn.onclick=handle(()=>openDocument(i.source_id))}}
 }
 for(const input of [field,start,end])input.onchange=()=>{page=0;draw()};reset.onclick=()=>{start.value=end.value='';page=0;draw()};prev.onclick=()=>{page--;draw()};next.onclick=()=>{page++;draw()};draw();
}
el('askForm').onsubmit=handle(async()=>{const q=el('question').value.trim();if(!q)return;const messages=el('messages');const box=add(messages,'article','');add(box,'strong',q);const reply=add(box,'p','正在查询…');const d=await api('chat','POST',{question:q,session_id:session,space_id:currentSpace().space_id});reply.textContent=d.reply;attachFeedback(box,d,q);add(box,'small',d.backend+(d.clarify_reason?' · 需要澄清':''));for(const item of d.evidence||[]){const details=add(box,'details','');add(details,'summary',(item.id||'')+' · '+(item.topic||''));add(details,'p',item.content||'');add(details,'small','知识更新时间：'+(item.updated_at||'未知')+'；文档生成时间：'+(item.document_generated_at||'未知'));if(item.source_id){const b=add(details,'button','查看来源文档');b.onclick=handle(()=>openDocument(item.source_id))}}renderPending(box,d.pending_related||[]);el('question').value='';messages.scrollTop=messages.scrollHeight});
// 激活/取消激活：直接提交，后台编译校验后同事务切换状态与发布指针。
// 处理中按钮禁用并显示“正在更新 Wiki…”；失败一律提示状态未改变。
async function runWikiAction(id,active,replaceId,btn,refresh){
 const reason=prompt('请说明本次修改原因（选填，将记录到知识操作史）','');if(reason===null)return;
 const who=user(),space=currentSpace().space_id,label=btn.textContent;
 btn.disabled=true;btn.textContent='正在更新 Wiki…';
 tell(active?'正在确认激活并编译 Wiki，请稍候…':'正在取消激活并编译 Wiki，请稍候…');
 try{
  await api('knowledge/'+encodeURIComponent(id)+'/activation','PATCH',{active,replace_id:replaceId||'',reason});
  if(user()!==who||currentSpace().space_id!==space)throw Error('身份或空间已变化，请刷新后重试');
  tell(active?'已确认激活并发布，状态与 Wiki 版本一致':'已取消激活并发布，该分块不再是现行依据');
  await refresh();
 }catch(e){
  btn.disabled=false;btn.textContent=label;
  tell('操作失败，状态未改变：'+e.message,true);
 }
}
// 删除仅对未激活候选开放；二次确认展示标题、ID 与来源，明确不删来源原文。
async function deletePendingBlock(row,btn,refresh){
 const msg='确认删除候选分块？\n\n标题：'+row.title+'\n分块 ID：'+row.id+'\n来源：'+(row.source_locator||row.source_id||'未知')+
  '\n\n仅删除本分块，不删除来源原文和其他分块。已激活或仍被 Wiki 引用的分块无法删除。';
 if(!confirm(msg))return;
 const reason=prompt('请说明本次修改原因（选填，将记录到知识操作史）','');if(reason===null)return;
 const who=user(),space=currentSpace().space_id,label=btn.textContent;
 btn.disabled=true;btn.textContent='正在删除…';
 try{
  await api('knowledge/'+encodeURIComponent(row.id)+'/decision','POST',{approve:false});
  if(user()!==who||currentSpace().space_id!==space)throw Error('身份或空间已变化，请刷新后重试');
  tell('候选分块已删除；来源原文与其他分块保留');
  await refresh();
 }catch(e){
  btn.disabled=false;btn.textContent=label;
  tell('删除失败，状态未改变：'+e.message,true);
 }
}
async function loadKnowledge(){const pid=project(),d=await api('projects/'+encodeURIComponent(pid)+'/knowledge');if(pid!==project())return;const list=el('knowledgeList');list.replaceChildren();if(!d.items.length)add(list,'p','暂无知识，请先上传文档');for(const row of d.items){const card=add(list,'article','');add(card,'strong',row.title);const state=add(card,'span',row.active?' 已激活':(row.replaced_by?' 已被替换':' 未激活'));state.className=row.active?'pill':'pill pending';add(card,'p',row.content).className='body';add(card,'small',`${row.id} ｜ ${meta.knowledge_types[row.knowledge_type]} ｜ 更新时间 ${row.updated_at}`);const actions=add(card,'div','');const source=add(actions,'button','来源：'+row.source_locator);source.onclick=handle(()=>openDocument(row.source_id));if(owner()&&!row.active){const edit=add(actions,'button','编辑');edit.onclick=()=>{editing=row.id;el('editTitle').value=row.title;el('editContent').value=row.content;el('editType').value=row.knowledge_type;el('editDialog').showModal()}}
  if(owner()&&!row.replaced_by){const replace=add(actions,'select','');if(!row.active){add(replace,'option','独立激活，不替换旧知识').value='';for(const old of d.items.filter(x=>x.active&&x.title===row.title&&x.id!==row.id)){add(replace,'option','替换 '+old.id).value=old.id}}else replace.className='hide';const activate=add(actions,'button',row.active?'取消激活':'确认激活');activate.onclick=handle(()=>runWikiAction(row.id,!row.active,replace.value,activate,loadKnowledge));if(!row.active){const del=add(actions,'button','删除');del.onclick=handle(()=>deletePendingBlock(row,del,loadKnowledge))}}}}
el('editForm').onsubmit=handle(async()=>{await api('knowledge/'+encodeURIComponent(editing),'PUT',{title:el('editTitle').value,content:el('editContent').value,type:el('editType').value});el('editDialog').close();tell('已更新知识，需负责人重新确认激活');await loadKnowledge()});el('cancelEdit').onclick=()=>el('editDialog').close();
async function loadDocuments(){const pid=project(),d=await api('projects/'+encodeURIComponent(pid)+'/documents');if(pid!==project())return;const list=el('documentList');list.replaceChildren();for(const row of d.items){const card=add(list,'article','');add(card,'strong',row.name);add(card,'p',`${row.source_id} ｜ ${meta.source_types[row.source_type]} ｜ 文档生成时间：${row.generated_at||'未知（待补充）'}`);const view=add(card,'button','查看原文');view.onclick=handle(()=>openDocument(row.source_id));if(owner()){const disable=add(card,'button','停用该来源的所有知识');disable.onclick=handle(async()=>{await api('knowledge/withdraw','POST',{space_id:currentSpace().space_id,source_id:row.source_id});tell('已停用该来源的知识，原文保留');await loadDocuments()})}}if(!d.items.length)add(list,'p','暂无来源文档')}
async function openDocument(id){const d=await api('documents/'+encodeURIComponent(id));viewingDocument=id;el('documentTitle').textContent=d.name;el('documentMeta').textContent=`来源 ID：${d.source_id} ｜ ${meta.source_types[d.source_type]} ｜ 文档生成时间：${d.generated_at||'未知'}`;el('documentContent').textContent=d.content===null?'历史原文缺失，未伪造文档内容。':d.content;el('documentTimeForm').classList.toggle('hide',!owner());el('correctGeneratedAt').value=d.generated_at?d.generated_at.replace(' ','T'):'';if(!el('documentDialog').open)el('documentDialog').showModal()}
el('documentTimeForm').onsubmit=handle(async()=>{await api('documents/'+encodeURIComponent(viewingDocument),'PATCH',{generated_at:el('correctGeneratedAt').value});tell('已保存核实后的文档生成时间');await openDocument(viewingDocument);if(tab==='documents')await loadDocuments()});el('closeDocument').onclick=()=>el('documentDialog').close();
async function loadMembers(){const pid=project(),d=await api('projects/'+encodeURIComponent(pid)+'/members');if(pid!==project())return;const list=el('memberList');list.replaceChildren();for(const m of d.members){const p=add(list,'p',m.user_id+' · '+(m.role==='owner'?'负责人':'成员'));if(owner()){const b=add(p,'button','移除');b.onclick=handle(async()=>{await api('projects/'+encodeURIComponent(pid)+'/members','DELETE',{user_id:m.user_id});await loadProjects();await loadMembers()})}}}
el('memberForm').onsubmit=handle(async()=>{await api('projects/'+encodeURIComponent(project())+'/members','POST',{user_id:el('memberUser').value,role:el('memberRole').value});tell('成员已保存');await loadMembers()});el('refreshKnowledge').onclick=handle(loadKnowledge);el('refreshDocuments').onclick=handle(loadDocuments);handle(init)();
function attachFeedback(box,d,q){
 const run=(d.trace_path||'').split(/[\\/]/).pop()?.replace(/\.json$/,'');
 if(!run)return;
 add(box,'small','运行编号：'+run);
 if(d.publication_status?.route==='answer'){const save=add(box,'button','沉淀为回答专题');const saveSpace=d.space_id;save.onclick=handle(async()=>{if(currentSpace()?.space_id!==saveSpace)throw Error('请切回原空间后保存');const title=prompt('专题标题',q.slice(0,255));if(!title)return;save.disabled=true;try{await api('wiki/'+encodeURIComponent(saveSpace)+'/answers','POST',{run_id:run,title});tell('已保存专题草稿，负责人审核后展示；不会生成新的业务证据')}finally{save.disabled=false}});}
 const details=add(box,'details','');add(details,'summary','反馈这条回答');
 const form=add(details,'form','');
 const label=add(form,'label','问题说明及新依据（反馈不会自动发布知识）');
 const note=add(label,'textarea','');note.required=true;note.maxLength=2000;
 const submit=add(form,'button','提交反馈');submit.type='submit';
 form.onsubmit=handle(async()=>{if(!note.value.trim())throw Error('请填写反馈说明');submit.disabled=true;try{const f=await api('feedback','POST',{run_id:run,note:note.value.trim()});add(details,'p','已提交，反馈编号：'+f.id);form.remove();tell('反馈已保存，状态待审核；内容已作为“反馈”类型进入知识内容页待负责人审核')}finally{submit.disabled=false}});
}
async function loadFeedback(){
 const pid=project(),d=await api('projects/'+encodeURIComponent(pid)+'/feedback');if(pid!==project())return;
 const list=el('feedbackList');list.replaceChildren();
 if(!d.items.length)add(list,'p','当前没有可见反馈');
 for(const f of d.items){
  const card=add(list,'article','');const done=f.status==='resolved'||f.status==='rejected';
  const state=add(card,'strong',f.status==='resolved'?'回归通过':f.status==='rejected'?'已驳回':f.status==='awaiting_regression'?'已发布，待回归':'待审核');state.className=done?'pill':'pill pending';
  add(card,'p',f.question);add(card,'p',f.note);
  add(card,'small','提交人：'+f.user_id+' ｜ '+f.created_at+' ｜ 反馈编号：'+f.id);
  const kType=f.knowledge_type?((meta.knowledge_types||{})[f.knowledge_type]||f.knowledge_type):'未标注';
  const sType=f.source_type?((meta.source_types||{})[f.source_type]||f.source_type):'未标明';
  add(card,'p','信息类型：'+kType+' ｜ 数据来源：'+sType);
  add(card,'p','原运行：'+f.run_id+'；原证据：'+(f.evidence_ids||[]).join('、'));
  if(f.source_id)add(card,'small','关联候选知识：'+(f.knowledge_ids||[]).join('、'));
  if(f.ingest_error)add(card,'small','候选知识写入失败（反馈已保留）：'+f.ingest_error);
  if(f.regression_reply){add(card,'p','原题复测：'+f.regression_reply);add(card,'small','回归运行：'+f.regression_run_id)}
  if(f.status==='awaiting_regression'){
   if(f.user_id===user()){const retry=add(card,'button','一键回归原问题');retry.onclick=handle(async()=>{retry.disabled=true;try{const r=await api('feedback/'+f.id+'/regress','POST',{});tell(r.passed?'回归通过，反馈已关闭':'未通过回归，反馈保持待处理',!r.passed);await loadFeedback()}finally{retry.disabled=false}})}
   else add(card,'p','等待原提交成员一键复问，发布不等于反馈已解决');
   continue;
  }
  if(f.status==='resolved'){add(card,'p','处理人：'+(f.resolved_by||f.reviewed_by||'')+'；通过的知识：'+(f.knowledge_id||(f.knowledge_ids||[]).join('、')));continue}
  if(f.status==='rejected'){add(card,'p','驳回人：'+(f.rejected_by||'')+'；候选知识已删除');continue}
  if(!owner()){add(card,'small','你无权审核反馈（仅项目负责人可操作）');continue}
  const ids=(f.knowledge_ids||[]).slice();
  if(!ids.length){add(card,'small','该反馈未生成候选知识，无法一键审核');continue}
  const bar=add(card,'div','');
  const prepare=add(bar,'button','先核实正文、类型与替换范围');
  prepare.onclick=handle(async()=>{await showTab('knowledge');tell('请找到候选知识 '+ids.join('、')+'，核实正文并选择规则、操作等实际类型；反馈标签本身不能作为制度依据')});
  const pass=add(bar,'button','通过并激活');
  pass.onclick=handle(()=>runWikiAction(ids[0],true,'',pass,loadFeedback));
  const deny=add(bar,'button','不通过并删除');
  deny.onclick=handle(()=>deletePendingBlock({id:ids[0],title:'反馈候选 '+ids[0],source_id:f.source_id},deny,loadFeedback));
 }
}
el('refreshFeedback').onclick=handle(loadFeedback);
async function loadReview(){
 const pid=project(),d=await api('projects/'+encodeURIComponent(pid)+'/reviews');if(pid!==project())return;
 const list=el('reviewList');list.replaceChildren();
 const items=d.candidates||[];
 if(!items.length)add(list,'p','当前没有待审核候选');
 const grouped=new Map();
 for(const row of items){const key=row.knowledge_type||'uncategorized';if(!grouped.has(key))grouped.set(key,[]);grouped.get(key).push(row)}
 add(list,'p','按已有知识类型展示 · 不调用 Wiki 模型 · 未审核内容不是现行依据').className='muted';
 for(const [type,rows] of grouped){
 const group=add(list,'details','');group.open=rows.length<=5;group.className='candidate-group';add(group,'summary',(meta.knowledge_types[type]||type)+' · '+rows.length+' 条');
 for(const row of rows){
  const card=add(group,'article','');add(card,'strong',row.title);
  const sType=meta.source_types[row.source_type]||row.source_type||'未标明';
  const kType=meta.knowledge_types[row.knowledge_type]||row.knowledge_type||'未标注';
  add(card,'p',row.content).className='body';
  add(card,'small',`${row.id} ｜ ${sType} ｜ ${kType} ｜ 生成时间 ${row.generated_at||'未知'} ｜ 入库 ${row.updated_at}`);
  if(!owner()){add(card,'small','你无权审核（仅项目负责人可操作）');continue}
  const bar=add(card,'div','');
  const prepare=add(bar,'button','先核实正文、类型与替换范围');
  prepare.onclick=handle(async()=>{await showTab('knowledge');tell('请找到候选知识 '+row.id+'，核实正文并选择规则、操作等实际类型；反馈标签本身不能作为制度依据')});
  const pass=add(bar,'button','通过并激活');
  pass.onclick=handle(()=>runWikiAction(row.id,true,'',pass,loadReview));
  const deny=add(bar,'button','不通过并删除');
  deny.onclick=handle(()=>deletePendingBlock(row,deny,loadReview));
 }
}
}
el('refreshReview').onclick=handle(loadReview);
