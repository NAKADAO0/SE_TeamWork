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
