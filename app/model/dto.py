"""精简业务接口：知识类型与文档来源类型独立，生成时间必须由上传人提供。"""
from datetime import datetime
from typing import Literal
from pydantic import BaseModel,Field,ConfigDict
from app.model.limits import MAX_SOURCE_CHARS, MAX_KNOWLEDGE_CHARS
KnowledgeType=Literal['rule','progress','operation','lesson','uncategorized']
SourceType=Literal['product_doc','project_plan','meeting_note','group_chat','case']

class ChatDTO(BaseModel):
    space_id:str=Field(default='',max_length=128)      # 兼容旧前端：单选空间
    space_ids:list[str]=Field(default_factory=list,max_length=20)  # 多选空间（每空间可查范围）
    question:str=Field(min_length=1,max_length=1000)
    as_of_date:str=''
    session_id:str=Field(default='',max_length=128)
    # G3 统一续办协议：点击按钮提交 resume={interaction_id, choice_id}；
    # 不传则走旧的自由文本（question）路径，旧前端不受影响。
    resume:dict=Field(default_factory=dict)

class FeedbackDTO(BaseModel):
    run_id:str=Field(min_length=1,max_length=120)
    note:str=Field(min_length=1,max_length=2000)

class FeedbackResolutionDTO(BaseModel):
    knowledge_id:str=Field(min_length=1,max_length=64)
    regression_run_id:str=Field(min_length=1,max_length=120)

class UploadDTO(BaseModel):
    model_config=ConfigDict(extra='forbid')
    project:str=''
    space_id:str=''
    topic:str=Field(min_length=1,max_length=255)
    source_type:SourceType
    content:str=Field(min_length=1,max_length=MAX_SOURCE_CHARS)
    source_name:str=Field(min_length=1,max_length=255)
    source_id:str=Field(default='',max_length=64)
    generated_at:datetime
    knowledge_type:KnowledgeType='uncategorized'

class MemberDTO(BaseModel):
    user_id:str
    role:str=''

class ConfirmDTO(BaseModel):
    model_config=ConfigDict(extra='forbid')
    knowledge_id:str=''
    version_id:str=''
    replace_id:str=''

class ActivationDTO(BaseModel):
    model_config=ConfigDict(extra='forbid')
    active:bool
    replace_id:str=''
    reason:str=Field(default='',max_length=2000)

class ReviewDecisionDTO(BaseModel):
    model_config=ConfigDict(extra='forbid')
    approve:bool
    replace_id:str=''

class KnowledgeEditDTO(BaseModel):
    model_config=ConfigDict(extra='forbid')
    title:str=Field(min_length=1,max_length=255)
    content:str=Field(min_length=1,max_length=MAX_KNOWLEDGE_CHARS)
    type:KnowledgeType

class WithdrawDTO(BaseModel):
    space_id:str
    source_type:str=''
    source_id:str=''
    source_name:str=''
    revision_id:str=''

class DocumentTimeDTO(BaseModel):
    model_config=ConfigDict(extra='forbid')
    generated_at:datetime
