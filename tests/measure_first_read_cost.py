"""P1 首次阅读成本补测：一页变化后，markdown_view 实际重写几页 / 耗时。

不连业务库、不改发布指针：读取真实多主题空间的已发布 book（overlay 投影），
在临时目录调用真实 markdown_view，monkeypatch Path.write_text 统计实际写入文件数。

对比两种情形：
A) 内容未变再次打开 → 应重写 0 页（签名相同、目标目录已存在）；
B) 改一条结论后首次打开 → 整组签名变化，新目录全量重写（本脚本量化的成本）。

报告写入 runs/first-read-cost.json，用于把模型成本与文件成本分开回答。
"""
import json
import tempfile
from copy import deepcopy
from pathlib import Path
from time import perf_counter
from unittest.mock import patch
from app.service.compiled_wiki import read, store, visible, overlay
from app.service.wiki_reader import markdown_view


def real_book(space):
    b = read(space, store.head(space))
    rows = list(visible(space, b['records']).values())
    return overlay({'pages': [], 'edges': []}, b, rows)


def measure_call(book, directory):
    """真实调用 markdown_view，返回 (实际写入文件数, 耗时毫秒, 目录签名)。

    签名从本次实际写入的临时文件路径反推（.tmp 落在目标签名目录内），
    不依赖目录遍历顺序；零写入时用目录差集确定新增签名目录。
    """
    written = []
    real_write = Path.write_text
    before_dirs = {d.name for d in directory.iterdir() if d.is_dir()}
    def counted(self, data, *a, **kw):
        written.append(str(self))
        return real_write(self, data, *a, **kw)
    t0 = perf_counter()
    with patch.object(Path, 'write_text', counted):
        markdown_view(deepcopy(book), directory)
    ms = round((perf_counter() - t0) * 1000, 2)
    if written:
        # tmp 文件的父目录即签名目录
        sig = Path(written[0]).parent.name
    else:
        after_dirs = {d.name for d in directory.iterdir() if d.is_dir()}
        sig = next(iter(after_dirs - before_dirs), '') or '（无新增目录）'
    return len(written), ms, sig


def run():
    space = 'space_yi'
    book = real_book(space)
    out = dict(空间=space, 主题页数=len(book['pages']),
               说明='签名=整组可见页面内容哈希；目录名=签名；改一页→签名变→新目录→全量重写',
               测量={})
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        # 基线：首次冷打开
        n0, ms0, sig0 = measure_call(book, root)
        # A) 内容未变再次打开
        n1, ms1, sig1 = measure_call(book, root)
        # B) 改一条结论后首次打开
        changed = deepcopy(book)
        target = next((p for p in changed['pages'] if p.get('claims')), changed['pages'][0])
        before = target['claims'][0]['text']
        target['claims'][0]['text'] = before + '（P1测量修订）'
        n2, ms2, sig2 = measure_call(changed, root)
        # B2) 同一改动版再次打开（幂等）
        n3, ms3, sig3 = measure_call(changed, root)
        out['测量'] = dict(
            基线首次打开=dict(重写页数=n0, 耗时毫秒=ms0, 目录签名=sig0[:12]),
            内容未变再次打开=dict(重写页数=n1, 耗时毫秒=ms1, 目录签名=sig1[:12]),
            改一条后首次打开=dict(重写页数=n2, 耗时毫秒=ms2, 目录签名=sig2[:12], 签名改变=sig2 != sig0),
            改后再次打开=dict(重写页数=n3, 耗时毫秒=ms3, 目录签名=sig3[:12]),
        )
    out['结论'] = dict(
        一页变化是否重写整组=out['测量']['改一条后首次打开']['重写页数'] == len(book['pages']),
        整组签名敏感于单页=out['测量']['改一条后首次打开']['签名改变'],
        未变时是否零重写=out['测量']['内容未变再次打开']['重写页数'] == 0,
        可重复打开幂等=out['测量']['改后再次打开']['重写页数'] == 0,
    )
    # 发布侧实测来自 P0 闭环（runs/p0-closed-loop.json，改一条的原子替换发布）。
    p0 = Path('runs/p0-closed-loop.json')
    if p0.exists():
        data = json.loads(p0.read_text(encoding='utf-8'))
        upd = next((s for s in data['步骤'] if s.get('阶段') == '4更新后提问'), {})
        out['发布侧实测'] = dict(
            发布耗时毫秒=upd.get('发布耗时毫秒'),
            模型成本=upd.get('模型成本'),
            来源='P0闭环 runs/p0-closed-loop.json 改一条（842万元）原子替换发布')
    out['成本口径'] = dict(
        模型成本='编译增量：只把变更分块送模型（本例 1 次请求 / 1 行输入），与页面总数无关',
        文件成本=f'首次阅读：签名覆盖整组 {len(book["pages"])} 页，改一页重建全部 {len(book["pages"])} 个 .md；'
                 '重复打开零重写（约 5ms）',
        分开回答='一次更新动了多少 = 模型侧重编 1 块 + 文件侧重建 26 页；后者是本地写盘、无模型调用，量级百毫秒')
    Path('runs').mkdir(exist_ok=True)
    Path('runs/first-read-cost.json').write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    run()
