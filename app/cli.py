"""项目负责人本地激活/停用入口，不提供免审核发布或指定生效日期。"""
import argparse,json
from app.service.knowledge_db import set_activation,ConfirmError,NotFoundError
from app.service.member_service import ApiError

def main():
    parser=argparse.ArgumentParser(description='精简知识管理')
    sub=parser.add_subparsers(dest='command',required=True)
    sub.add_parser('init-db',help='初始化或迁移三表结构')
    for name in ('confirm','deactivate'):
        p=sub.add_parser(name,help='负责人激活知识' if name=='confirm' else '负责人停用知识')
        p.add_argument('--id','--version',dest='knowledge_id',required=True,help='知识 ID')
        p.add_argument('--by',required=True,help='项目负责人用户 ID')
        if name=='confirm':p.add_argument('--replace',default='',help='同时停用的同项目同标题旧知识 ID')
    args=parser.parse_args()
    if args.command=='init-db':
        from scripts.migrate import main as migrate
        migrate();return
    try:
        out=set_activation(knowledge_id=args.knowledge_id,operator_id=args.by,
                           active=args.command=='confirm',replace_id=getattr(args,'replace',''))
        print(json.dumps(out,ensure_ascii=False,indent=2))
    except (ApiError,ConfirmError,NotFoundError) as exc:
        parser.exit(1,'操作失败：'+str(exc)+'\n')

if __name__=='__main__':main()
