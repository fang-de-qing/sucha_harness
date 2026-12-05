"""仅解析证据明确标注的适用范围，不用模型推测互斥或优先级。"""
import re

DIMENSIONS=(('境内','境外'),('线上','线下'),('工作日','节假日'))


def scoped(question, rows):
    # 复合问题不能用其中一个分句的范围裁掉另一个事项。
    from app.agent.harness.coverage import question_aspects
    if question_aspects(question):
        return None
    topics={r['topic'] for r in rows if r.get('topic') and r['topic'] in question}
    if len(topics)!=1:
        return None
    topic=next(iter(topics))
    group=[r for r in rows if r['topic']==topic]
    for dimension in DIMENSIONS:
        tagged=[]
        for row in group:
            m=re.match(r'^('+ '|'.join(dimension)+r')[：:]\s*(.+)',row['content'].strip(),re.S)
            if not m or any(x in m[2] for x in dimension) or '\n' in m[2]:
                break
            tagged.append((m[1],row))
        else:
            options=[x for x in dimension if any(label==x for label,_ in tagged)]
            selected=[x for x in dimension if x in question]
            if len(selected)==1 and not re.search(r'不含|不包括|不是|不适用|除.+以外',question):
                return topic,options,[r for label,r in tagged if label==selected[0]]
            if not selected and len(options)>1:
                return topic,options,None
    return None
