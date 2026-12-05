"""本机标准输入输出 MCP 适配器。由可信启动器设定 MCP_USER_ID；不接受工具参数指定身份。"""
import asyncio
import json
import os
import sys
from datetime import date, datetime
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from app.agent.harness.control import ask
from app.service.upload_service import upload_material
from app.service.member_service import ApiError
from app.model.limits import MAX_SOURCE_CHARS

class Args(BaseModel):
    model_config=ConfigDict(extra="forbid")

class Search(Args):
    space_id:str=Field(min_length=1,max_length=128)
    question:str=Field(min_length=1,max_length=1000)
    as_of_date:date|None=None

class Update(Args):
    project_id:str=Field(min_length=1,max_length=128)
    source_id:str=Field(min_length=1,max_length=64)
    source_name:str=Field(min_length=1,max_length=200)
    source_type:str
    generated_at:datetime
    topic:str=Field(min_length=1,max_length=200)
    content:str=Field(min_length=1,max_length=MAX_SOURCE_CHARS)

TOOLS={"knowledge_search":(Search,"按启动身份查询知识，不修改知识"),"knowledge_update":(Update,"提交知识候选，不能确认、撤回或自动生效")}

async def serve():
    ready=initialized=False
    user=os.environ.get("MCP_USER_ID","").strip()
    for line in sys.stdin:
        key=None
        try:
            req=json.loads(line)
            if not isinstance(req,dict) or req.get("jsonrpc")!="2.0":raise ValueError()
            key=req.get("id")
            method=req.get("method")
            params=req.get("params",{})
            def error(code,msg):
                return {"error":{"code":code,"message":msg}}
            if key is None:
                if method=="notifications/initialized" and initialized:ready=True
                continue
            if method=="initialize":
                initialized=True
                res={"result":{"protocolVersion":"2025-06-18","capabilities":{"tools":{}},"serverInfo":{"name":"team-knowledge","version":"1.0"}}}
            elif method=="ping":res={"result":{}}
            elif not ready:res=error(-32002,"请先完成初始化")
            elif method=="tools/list":
                res={"result":{"tools":[{"name":n,"description":d,"inputSchema":c.model_json_schema()} for n,(c,d) in TOOLS.items()]}}
            elif method=="tools/call" and params.get("name") in TOOLS:
                name=params["name"]
                args=TOOLS[name][0].model_validate(params.get("arguments",{}))
                try:
                    if not user: raise ApiError(401,"启动器未提供身份")
                    if name=="knowledge_search":
                        from app.config.settings import settings
                        if not settings.mysql.configured: raise ApiError(503,"业务库未配置")
                        result=await ask(args.question,user_id=user,space_id=args.space_id,as_of_date=(args.as_of_date or date.today()).isoformat())
                    else: result=upload_material(operator_id=user,**args.model_dump())
                    res={"result":{"content":[{"type":"text","text":json.dumps(result,ensure_ascii=False,default=str)}]}}
                except Exception as e:
                    res={"result":{"isError":True,"content":[{"type":"text","text":e.message if isinstance(e,ApiError) else "工具未完成，请检查依赖或权限"}]}}
            elif method=="tools/call":res=error(-32602,"未知工具")
            else:res=error(-32601,"未知方法")
        except json.JSONDecodeError:res={"error":{"code":-32700,"message":"无效 JSON"}}
        except (ValueError,TypeError,AttributeError,ValidationError):res={"error":{"code":-32602,"message":"无效请求或参数"}}
        print(json.dumps({"jsonrpc":"2.0","id":key,**res},ensure_ascii=True),flush=True)
if __name__=="__main__":asyncio.run(serve())
