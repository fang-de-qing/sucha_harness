"""回收问答审计轨迹：默认只预览，保留仍被反馈流程引用的记录。"""
import argparse,json,time
from app.service import feedback_store,trace_store


def prune(days=30,apply=False):
    if days<1:raise ValueError('保留天数必须大于零')
    keep=set()
    # 索引不可解析时先失败，不误删反馈依赖。
    for f in feedback_store.ROOT.glob('*.json'):
        if f.is_symlink():raise ValueError('反馈目录包含链接，停止回收')
        row=json.loads(f.read_text(encoding='utf8'))
        keep.update([row.get('run_id'),row.get('regression_run_id')])
    root=trace_store.TRACE_DIR
    if root.is_symlink():raise ValueError('轨迹目录不可为链接')
    cutoff=time.time()-days*86400
    files=[p for p in root.glob('*.json') if not p.is_symlink() and p.is_file()
           and p.stem not in keep and p.stat().st_mtime<cutoff]
    size=sum(p.stat().st_size for p in files)
    if apply:
        for p in files:p.unlink()
    return dict(模式='执行' if apply else '仅预览',条数=len(files),字节=size,保留天数=days)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--days',type=int,default=30);p.add_argument('--apply',action='store_true')
    args=p.parse_args();print(json.dumps(prune(args.days,args.apply),ensure_ascii=False))
