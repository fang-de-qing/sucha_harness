"""阅读视图比较两个已经过权限、来源过滤的投影，不返回历史原文。"""
from collections import defaultdict
import re
from hashlib import sha256
from os import replace
from uuid import uuid4


def markdown_view(book, directory, *, read_files=False):
    """按可见发布投影导出页面；图只使用生成的跨页链接，不解析不可信摘录造边。"""
    pages={p['id']:p for p in book['pages']}
    names={i:sha256(i.encode()).hexdigest()+'.md' for i in pages}
    destinations={v:k for k,v in names.items()}
    outgoing=defaultdict(list)
    for edge in book['edges']:
        outgoing[edge['src']].append(edge)
    graph=[]
    docs={}
    fact_ends={}
    for pid,p in pages.items():
        text=['# '+p['title'],'','## 当前结论','']
        for c in p['claims']:
            text.extend([c['text'],''])
        if read_files:
            fact_ends[pid]=len('\n'.join(text).replace('\r\n','\n'))
        text.extend(['## 关联 Wiki 页面',''])
        for e in outgoing[pid]:
            target=e['dst']
            label=pages[target]['title'].replace('\\','\\\\').replace('[','\\[').replace(']','\\]').replace('\n',' ')
            destination=names[target]
            link=f"[{label}](./{destination})"
            text.extend([f"- {e['rel']} → {link}",'> '+e['quote'].replace('\n','\n> '),''])
            graph.append(dict(e,dst=destinations[destination]))
        text.extend(['## 来源文档',''])
        text.extend('- '+v for v in dict.fromkeys(r.get('source') or r.get('source_id','') for r in p['current']))
        docs[pid]='\n'.join(text)+'\n'
    # 同一可见视图内相对链接可直接解析；不同来源过滤条件不覆盖彼此。
    signature=sha256()
    for pid in sorted(docs):
        signature.update(names[pid].encode()+sha256(docs[pid].encode()).digest())
    # 地图与主题使用同一授权投影，不从历史版本拼接目录。
    def label(value):
        return str(value).replace('\\', '\\\\').replace('[', '\\[').replace(']', '\\]').replace('\n', ' ')
    index = ['# 知识地图', '', '仅包含当前可见的已发布主题。', '']
    entries = []
    for pid, p in pages.items():
        summary = p['claims'][0]['text'][:100] if p['claims'] else ''
        index.append('- [' + label(p['title']) + '](./' + names[pid] + ')')
        entries.append(dict(id=pid, title=p['title'], path=names[pid], summary=summary,
                            claim_count=len(p['claims']), evidence_count=len(p['current'])))
    index_text = '\n'.join(index) + '\n'
    signature.update(index_text.encode())
    book['index'] = dict(markdown=index_text, entries=entries)
    dest=directory/signature.hexdigest()
    dest.mkdir(parents=True,exist_ok=True)
    index_path = dest / 'index.md'
    if not index_path.exists():
        temp = dest / (uuid4().hex + '.tmp')
        temp.write_text(index_text, encoding='utf-8')
        replace(temp, index_path)
    if index_path.read_text(encoding='utf-8') != index_text:
        raise ValueError('知识地图校验失败')
    for pid,content in docs.items():
        path=dest/names[pid]
        if not path.exists():
            tmp=dest/(uuid4().hex+'.tmp')
            try:
                tmp.write_bytes(content.encode('utf-8'))
                replace(tmp,path)
            finally:
                tmp.unlink(missing_ok=True)
        if read_files:
            # 不枚举历史文件；只接受本次授权投影导出的完整字节。
            raw=path.read_bytes()
            if raw not in (content.encode('utf-8'), content.replace('\n','\r\n').encode('utf-8')):
                raise ValueError('已发布 Markdown 校验失败')
            pages[pid]['markdown']=raw.decode('utf-8').replace('\r\n','\n')
            pages[pid]['markdown_facts_end']=fact_ends[pid]
        else:
            pages[pid]['markdown']=content
    book['wiki_links']=graph


def project_archive_steps(pages, edges):
    """旧基线没有链接时也能读已发布的明确流程句；不靠标题共现或同源补业务边。"""
    titles = defaultdict(list)
    for p in pages:
        titles[p['title']].append(p['id'])
    known = {(e['src'], e['dst'], e['evidence_id'], e['rel']) for e in edges}
    for p in pages:
        rows = {r['id']: r for r in p['current']}
        for c in p['claims']:
            for line in c['text'].splitlines():
                quote = line.strip()
                match = re.fullmatch(r'(?:补充条款：)?本条记录需经([^，；。！？：]{2,32}复核)后归档。', quote)
                if not match or len(titles[match[1]]) != 1:
                    continue
                target = titles[match[1]][0]
                if target == p['id']:
                    continue
                for i in c['evidence_ids']:
                    r = rows[i]
                    # 限定为独立原文行，不把诸如“以下条款已失效：……”截成有效规则。
                    if not any(v.strip() in (quote, '补充条款：'+quote) for v in r['content'].splitlines()):
                        continue
                    key = (p['id'], target, i, '归档前需完成')
                    if key not in known:
                        edges.append(dict(src=p['id'], dst=target, rel=key[-1], evidence_id=i,
                                          quote=quote, weight=1, sources=[r['source_id']], origin='已发布原句'))
                        known.add(key)


def changes(before, after):
    def claims(book):
        return {(p['id'], c['text']) for p in book['pages'] for c in p['claims']}

    def edges(book):
        result = defaultdict(set)
        for e in book['edges']:
            result[e['src'], e['rel'], e['dst']].add(e['evidence_id'])
        return result

    old, new = claims(before), claims(after)
    prior, current = edges(before), edges(after)
    pages = {p['id']: p['title'] for p in after['pages']}
    # 消失的主题只计数，不把历史标题或结论正文重新暴露给读者。
    relations = []
    for key in sorted(prior.keys() | current.keys()):
        a, b = prior.get(key, set()), current.get(key, set())
        if a != b and key[0] in pages and key[2] in pages:
            relations.append(dict(src=key[0], rel=key[1], dst=key[2],
                                  added=len(b-a), lost=len(a-b), remaining=len(b)))
    return dict(new_claims=[dict(page=p, text=t) for p,t in sorted(new-old)],
                removed_claims=len(old-new), removed_edges=len(prior.keys()-current.keys()),
                relations=relations)
