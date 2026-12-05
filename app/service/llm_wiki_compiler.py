"""LLM Wiki 编译试验：原始证据不变，派生页面带引用、指纹及显式链接。"""
import hashlib
import json
from pathlib import Path
from uuid import uuid4
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from app.capability.llm import complete, model_role
from app.agent.harness.skills.prompts import parse_llm_json, PromptParseError

class Claim(BaseModel):
    model_config=ConfigDict(extra='forbid')
    text:str=Field(min_length=1)
    evidence_ids:list[str]=Field(min_length=1)

class Link(BaseModel):
    model_config=ConfigDict(extra='forbid')
    target:str
    predicate:Literal['适用于','用于','前置步骤','例外于','由其审批','引用流程','原文引用']='原文引用'
    evidence_id:str
    quote:str=Field(min_length=1)

class Page(BaseModel):
    model_config=ConfigDict(extra='forbid')
    title:str=Field(min_length=1)
    claims:list[Claim]=Field(min_length=1)
    links:list[Link]=Field(default_factory=list)

class Book(BaseModel):
    model_config=ConfigDict(extra='forbid')
    pages:list[Page]=Field(min_length=1,max_length=30)

from app.service.wiki_governance import load_policy, operation, require_capability, validate_output

# 兼容已有调用方；实际编译每次读取并固定规则快照。
PROMPT = load_policy()['prompt']

async def _compile_book(space_id, evidence, directory, cost, cached=None, prompt=None):
    """隔离输出，暂不自动发布或接管现有问答。"""
    rows=[r for r in evidence if r.get('space_id')==space_id and r.get('active')]
    if cached is not None:
        book=Book.model_validate(cached).model_dump()
    elif not rows:
        book={'pages':[]}
    else:
        # 只对结构错误重试一次，不修补JSON或绕过证据校验。
        for attempt in range(2):
            cost["model_calls"]+=1
            cost["model_input_rows"]+=len(rows)
            with model_role("compile"):
                raw=await complete(prompt or PROMPT,json.dumps(rows,ensure_ascii=False))
            try:
                book=parse_llm_json(raw,Book).model_dump()
                break
            except PromptParseError:
                if attempt:raise
    lookup={r['id']:r for r in rows}
    titles=[p['title'] for p in book['pages']]
    if len(set(titles))!=len(titles):raise ValueError('主题标题重复')
    covered=set()
    for page in book['pages']:
        own={i for claim in page['claims'] for i in claim['evidence_ids']}
        for link in page['links']:
            if link['target'] not in set(titles)-{page['title']}:raise ValueError('链接目标无效')
            source=lookup.get(link['evidence_id'])
            if link['evidence_id'] not in own or not source or link['quote'] not in source['content']:
                raise ValueError('关系没有原文依据')
        for claim in page['claims']:
            for kid in claim['evidence_ids']:
                if kid not in lookup or claim['text'] not in lookup[kid]['content']:
                    raise ValueError('引用越界或正文并非来源摘录')
                covered.add(kid)
    if covered!=set(lookup):raise ValueError('编译漏掉输入证据')
    fingerprint=hashlib.sha256(json.dumps(rows,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    result=dict(space_id=space_id,fingerprint=fingerprint,**book,status='试验草稿，未发布')
    target=Path(directory);target.mkdir(parents=True,exist_ok=True)
    temp=target/(uuid4().hex+'.tmp');temp.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8');temp.replace(target/'book.json')
    return result


async def compile_book(space_id, evidence, directory):
    """校验失败允许一次整批重编译，仍失败则保留旧页面。"""
    from app.config.settings import settings
    from app.service.wiki_manifest import digest
    # 哈希与发给模型的输入完全一致；不把重复激活的操作时间当作正文变化。
    rows=[{k:v for k,v in r.items() if k not in ('updated_at','created_at','confirmed_at')} for r in evidence]
    spec=operation('ingest')
    require_capability(spec,'llm_compile')
    policy=load_policy()
    prompt=policy["prompt"]
    cost=dict(model_calls=0,model_input_rows=0,cache_hits=0)
    directory=Path(directory)
    cache=None
    if len(rows)==1 and directory.parent.parent.name=='jobs':
        key=digest(['事实摘录-v1',space_id,policy['compile_digest'],prompt,Book.model_json_schema(),settings.llm.base_url,
                    settings.llm.model,settings.llm.temperature,rows])
        cache=directory.parent.parent.parent/'fact-cache'/(key+'.json')
        if cache.exists():
            try:
                data=json.loads(cache.read_text(encoding='utf-8'))
                if digest([key,data['book']])!=data['checksum']:raise ValueError('缓存校验失败')
                result=await _compile_book(space_id,rows,directory,cost,data['book'],prompt)
                cost['cache_hits']=1
                return validate_output(spec,dict(result,compile_cost=cost))
            except (ValueError,KeyError,TypeError):
                pass
    for attempt in range(2):
        try:
            result=await _compile_book(space_id,rows,directory,cost,prompt=prompt)
            if cache:
                book={'pages':result['pages']}
                cache.parent.mkdir(parents=True,exist_ok=True)
                tmp=cache.with_suffix('.'+uuid4().hex+'.tmp')
                tmp.write_text(json.dumps(dict(book=book,checksum=digest([key,book])),ensure_ascii=False),encoding='utf-8')
                tmp.replace(cache)
            return validate_output(spec,dict(result,compile_cost=cost))
        except ValueError:
            if attempt:raise
