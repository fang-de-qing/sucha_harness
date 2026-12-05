"""从同一发布清单确定性生成 Markdown；产物不提供绕过权限的静态入口。"""
from hashlib import sha256
from uuid import uuid4


def _label(text):
    return str(text).replace('\n',' ').replace('\\','\\\\').replace('[','\\[').replace(']','\\]')


def documents(release):
    pages=release['pages']
    names={p['id']:sha256(p['id'].encode()).hexdigest()+'.md' for p in pages}
    docs={}
    index=['# 知识地图','','正式证据快照生成；在线读取仍需实时授权和撤回过滤。','']
    for p in pages:
        index.append('- ['+_label(p['title'])+'](./'+names[p['id']]+')')
        body=['# '+_label(p['title']),'','## 当前结论','']
        for c in p['claims']:
            body.extend([c['text'],'','依据：'+'、'.join(c['evidence_ids']),''])
        body.extend(['## 关联主题',''])
        for link in p.get('links',[]):
            if link.get('target_id') in names:
                body.extend(['- ['+_label(link['target'])+'](./'+names[link['target_id']]+')',
                             '> '+link['quote'].replace('\n','\n> '),''])
        docs[names[p['id']]]='\n'.join(body)+'\n'
    docs['index.md']='\n'.join(index)+'\n'
    docs['changes.md']='\n'.join(['# 本次知识变更','',
        '父版本：'+str(release.get('parent') or '首次发布'),
        '新增分块：'+'、'.join(release.get('added',[])),
        '修改分块：'+'、'.join(release.get('changed',[])),
        '移除分块：'+'、'.join(release.get('removed',[])),''])
    return docs


def checksums(release):
    return {name:sha256(text.encode()).hexdigest() for name,text in documents(release).items()}


def persist(release,directory):
    directory.mkdir(parents=True,exist_ok=True)
    for name,text in documents(release).items():
        path=directory/name
        if path.exists():
            if path.read_bytes()!=text.encode():raise ValueError('不可变 Markdown 产物已损坏')
            continue
        temp=directory/(uuid4().hex+'.tmp')
        try:
            temp.write_bytes(text.encode())
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
