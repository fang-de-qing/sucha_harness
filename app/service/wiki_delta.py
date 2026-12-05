"""不可变 Wiki 发布差分；旧完整 JSON 仍可读，每 32 版落一个完整检查点。"""
from copy import deepcopy
import json
from app.service.wiki_manifest import digest

INTERVAL=32


def _shape(book):
    obj=dict(book)
    obj['page_order']=[p['id'] for p in book['pages']]
    obj['pages']={p['id']:p for p in book['pages']}
    return obj


def _unshape(obj):
    pages=obj['pages']
    obj['pages']=[pages[i] for i in obj.pop('page_order')]
    return obj


def _diff(a,b,path,ops):
    if a==b:return
    if isinstance(a,dict) and isinstance(b,dict):
        for k in sorted(a.keys()-b.keys()):ops.append(['remove',path+[k]])
        for k in sorted(b):
            if k not in a:ops.append(['set',path+[k],b[k]])
            else:_diff(a[k],b[k],path+[k],ops)
    elif isinstance(a,list) and isinstance(b,list):
        i=0
        while i<min(len(a),len(b)) and a[i]==b[i]:i+=1
        j=0
        while j<min(len(a),len(b))-i and a[-1-j]==b[-1-j]:j+=1
        ops.append(['splice',path,i,len(a)-i-j,b[i:len(b)-j]])
    else:ops.append(['set',path,b])


def encode(base,book):
    depth=base.get('_delta_depth',0)+1 if base else 0
    if not base or depth>=INTERVAL:return dict(book,_delta_depth=0)
    old=_shape(base);old.pop('_delta_depth',None)
    ops=[];_diff(old,_shape(book),[],ops)
    patch=dict(format='wiki-delta-1',parent=base['draft_id'],depth=depth,ops=ops,checksum=digest(book))
    if len(json.dumps(patch,ensure_ascii=False))>=len(json.dumps(book,ensure_ascii=False)):
        return dict(book,_delta_depth=0)
    return patch


def decode(base,patch):
    if not base or base['draft_id']!=patch['parent'] or patch['depth']!=base.get('_delta_depth',0)+1:
        raise ValueError('Wiki 差分父版错误')
    data=deepcopy(_shape(base));data.pop('_delta_depth',None)
    for op,path,*args in patch['ops']:
        parent=data
        for k in path[:-1]:parent=parent[k]
        k=path[-1]
        if op=='set':parent[k]=args[0]
        elif op=='remove':del parent[k]
        elif op=='splice':
            start,count,insert=args;parent[k][start:start+count]=insert
        else:raise ValueError('未知的 Wiki 差分指令')
    result=_unshape(data)
    if digest(result)!=patch['checksum']:raise ValueError('Wiki 差分完整性校验失败')
    result['_delta_depth']=patch['depth']
    return result
