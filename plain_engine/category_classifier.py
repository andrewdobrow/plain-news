"""Batch national category-fit classifier with persistent cache."""
from __future__ import annotations
import json,re
from .generation_cache import CACHE_MISS,cache_hash
from .model_response import extract_model_text
from .model_usage import GenerationStageStop
MODEL='claude-sonnet-4-5';VALID={'world','us','politics','business','tech','sports','entertainment','none'}
def _parse(t):
 raw=re.sub(r'^```(?:json)?\s*|\s*```$','',str(t or '').strip(),flags=re.I)
 try:
  from json_repair import repair_json
  return json.loads(repair_json(raw))
 except Exception:return json.loads(raw,strict=False)
def _classify_batch(client,rows,cache):
 if not rows:return {}
 key=cache_hash({'v':'plain-category-v3-compact','rows':[(r.get('title',''),r.get('link',''),r.get('published',''),cache_hash([r.get('summary'),r.get('article_text')])) for r in rows]});c=cache.get('classifications',key)
 if c is not CACHE_MISS:return {int(k):v for k,v in (c or {}).get('mapping',{}).items()}
 packet=[{'index':i,'title':r.get('title',''),'summary':str(r.get('summary') or r.get('article_text') or '')[:420],'publisher':r.get('publisher_name','')} for i,r in enumerate(rows,1)]
 prompt=f'''Classify each source story for Plain, a nationwide U.S. general-news publication. Return ONLY a JSON object mapping source index strings to arrays of category keys. Allowed: world, us, politics, business, tech, sports, entertainment, none. Multiple categories only when genuinely central. Use none for routine local incidents without national significance, promotional/listing content, opinion-only items, evergreen service material, or non-news. world=consequential non-U.S. events/diplomacy/war; us=major U.S. national/state developments; politics=U.S. government/elections/policy; business=economy/markets/companies/labor/trade; tech=technology/science/space; sports=meaningful sports news; entertainment=film/TV/music/media/culture. SOURCES:{json.dumps(packet,ensure_ascii=False)}'''
 try:
  response=client.messages.create(model=MODEL,max_tokens=1800,messages=[{'role':'user','content':prompt}]);d=_parse(extract_model_text(response));m={}
  for i in range(1,len(rows)+1):
   raw=d.get(str(i),[]) if isinstance(d,dict) else [];raw=[raw] if isinstance(raw,str) else raw;vals=[str(x).strip().lower() for x in raw if str(x).strip().lower() in VALID];m[i]=vals or ['none']
 except GenerationStageStop:raise
 except Exception:return {i:[] for i in range(1,len(rows)+1)}
 cache.put('classifications',key,{'mapping':{str(k):v for k,v in m.items()}},ttl_seconds=12*3600);return m

def classify_stories(client, rows, cache):
    """Reuse classification by exact source fingerprint, not batch membership."""
    from .generation_cache import normalize_cache_url
    out={}; missing=[]; keys={}
    for i,row in enumerate(rows,1):
        key=cache_hash({"v":"individual-classification-v1","url":normalize_cache_url(row.get("link")),
            "title":row.get("title"),"published":row.get("published"),"summary":row.get("summary"),
            "text":row.get("article_text")})
        keys[i]=key
        prior=cache.get("individual_classifications",key)
        if prior is not CACHE_MISS and isinstance(prior,list) and prior:
            out[i]=prior
        else:missing.append((i,row))
    if missing:
        mapping=_classify_batch(client,[r for _,r in missing],cache)
        for j,(i,row) in enumerate(missing,1):
            value=mapping.get(j,[])
            out[i]=value
            if value:cache.put("individual_classifications",keys[i],value,ttl_seconds=48*3600)
    return out
