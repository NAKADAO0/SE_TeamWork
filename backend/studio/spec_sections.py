"""Lossless indexing of long sandbox attachments; summaries are individually resumable."""
from hashlib import sha256
import re


def index(text, limit=18000):
    offsets=[0]
    for m in re.finditer(r'^#{1,3} .+',text,re.M):
        if m.start()-offsets[-1] > limit//2:
            offsets.append(m.start())
    offsets.append(len(text))
    result=[]
    for start,end in zip(offsets,offsets[1:]):
        while start < end:
            stop=min(end,start+limit)
            if stop<end:
                line=text.rfind('\n',start,stop)
                if line>start:
                    stop=line+1
            piece=text[start:stop]
            result.append(dict(start=start,end=stop,sha256=sha256(piece.encode()).hexdigest(),
                               headings=re.findall(r'^#{1,3} (.+)',piece,re.M)))
            start=stop
    return result


def materialize(state,operation,call):
    materials=[]
    for i,item in enumerate(state.get('input_attachments',[]),1):
        text=item['text']
        if len(text)<=60000:
            materials.append(dict(id=f'attachment:{i}',label=item['name'],text=text))
            continue
        for j,part in enumerate(item['sections'],1):
            source=text[part['start']:part['end']]
            if sha256(source.encode()).hexdigest()!=part['sha256']:
                raise ValueError('原文指纹不匹配，请检查附件')
            key=f'attachment:{i}:{j}'
            document=dict(id=key,label=item['name'],text=source)
            brief=operation(f"section:{key}:{part['sha256']}",lambda:call(document))
            quotes=[e['quote'] for e in brief.get('confirmed_facts',[])]
            if not all(q in source for q in quotes) or not brief['summary'].strip():
                raise ValueError('章节摘要缺少有效证据')
            materials.append(dict(id=key,label=item['name']+' · '+str(j),
                text='\n'.join([brief['summary'],*quotes]),source_sha256=part['sha256']))
    return materials

def excerpts(state, context, role, budget=9000):
    """Retrieve original passages for the current agenda, independently of the summary."""
    from collections import Counter
    import json
    query=json.dumps({k:v for k,v in context.items() if k in (
        'agenda','topic','questions','reply_targets','assignment','stage','feedback','task')},
        ensure_ascii=False)+' '+str(role or '')
    terms=Counter(re.findall(r'[a-zA-Z0-9_-]{3,}|[一-龥]{2,6}',query.lower()))
    candidates=[]
    for i,item in enumerate(state.get('input_attachments',[]),1):
        for j,part in enumerate(item.get('sections',[]),1):
            text=item['text'][part['start']:part['end']]
            for pos in range(0,len(text),1500):
                segment=text[pos:pos+1500]
                score=sum(min(weight,3) for term,weight in terms.items() if term in segment.lower())
                if score:
                    candidates.append((score,i,j,pos,part['start']+pos,segment))
    passages=[]
    for score,i,j,pos,offset,text in sorted(candidates,key=lambda row:-row[0]):
        if len(text)>budget:
            continue
        passages.append(dict(material_id=f'attachment:{i}:{j}',offset=offset,text=text))
        budget-=len(text)
        if not budget:
            break
    return passages


def numbered_materials(materials):
    """Line references are scoped to one section, never to a different source."""
    return [
        dict(item, text=chr(10).join(f"@{i} {line}" for i, line in
                                    enumerate(item["text"].splitlines(), 1)))
        for item in materials
    ]


def resolve_reference(source, reference):
    if not reference.strip():
        raise ValueError("不能引用空行")
    match = re.fullmatch(r"@([1-9][0-9]{0,5})", reference.strip())
    if match:
        lines = source.splitlines()
        number = int(match[1])
        if number <= len(lines) and lines[number - 1].strip():
            return lines[number - 1]
        raise ValueError(f"无效引用 {reference}，请选择本材料中存在且非空的行")
    if reference in source:
        return reference
    raise ValueError("请将 quote 写成单一行号，例如 @3，禁止改写原文")
