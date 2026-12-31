from __future__ import annotations
import argparse, asyncio, json, os, sys
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
import httpx
ROOT=Path(__file__).resolve().parents[1]
MANIFEST=ROOT/'data'/'sine_mg_schema_targets.json'
MAX_BYTES=1_048_576
MAX_ITEMS=12
MAX_DEPTH=3
SAFE_KEYS={
 'model','models','exploration','report','sections','visualcontainers','modelmetadata','semanticmodel','datamodel','schema','metadata','tables','entities','relationships','columns','measures','partitions','name','displayname','id','type','kind','version','isHidden','hidden','storageMode','dataType','columnType','tableName','entityName','columnName','measureName','fromTable','fromColumn','toTable','toColumn','source','target','entity','alias','property','field','fields','attributes','properties','objects','items','definitions','definition','modelId','datasetId','expression','query','filterConfig','filters','slicers','pages','page','sections','visual','content','config','binding','bindings','roles','role','isActive','cardinality'
}
SENSITIVE={'rows','data','dataview','datavalue','datavalues','datatransforms','querydata','cacheddata','records','samples','sampledata','values','literal','dax','sql','mexpression','datasourcecredentials','credential','token','authorization','headers','cookie'}
def norm(x): return ''.join(c.lower() for c in str(x) if c.isalnum())
def decode(x):
 if isinstance(x,str) and len(x)<=MAX_BYTES and x.strip().startswith(('{','[')):
  try:
   y=json.loads(x)
   if isinstance(y,(dict,list)): return y
  except (ValueError,RecursionError): pass
 return x
def kind(x):
 x=decode(x)
 if isinstance(x,dict): return 'object'
 if isinstance(x,list): return 'array'
 if x is None: return 'null'
 if isinstance(x,bool): return 'boolean'
 if isinstance(x,(int,float)): return 'number'
 if isinstance(x,str): return 'json_object_string' if x.lstrip().startswith('{') else 'json_array_string' if x.lstrip().startswith('[') else 'string'
 return 'other'
def profile(x):
 x=decode(x)
 if not isinstance(x,dict): return {'container_type':kind(x)}
 known=[]; dynamic=0; types=Counter()
 for k,v in list(x.items())[:100]:
  if norm(k) in SENSITIVE: continue
  if norm(k) in {norm(s) for s in SAFE_KEYS}: known.append(str(k)[:60])
  else: dynamic+=1
  types[kind(v)]+=1
 return {'container_type':'object','known_property_names':sorted(set(known))[:80], 'unrecognized_property_count':dynamic,'child_types':dict(sorted(types.items()))}
def branch(payload,path):
 cur=payload
 for part in path:
  cur=decode(cur)
  if isinstance(part,int) and isinstance(cur,list) and part<len(cur): cur=cur[part]
  elif isinstance(part,str) and isinstance(cur,dict): cur=cur.get(part)
  else: return None
 return decode(cur)
def inspect_branch(value):
 value=decode(value)
 result={'container_type':kind(value)}
 if isinstance(value,list):
  result['item_count']=len(value)
  result['item_profiles']=[profile(v) for v in value[:MAX_ITEMS]]
 elif isinstance(value,dict):
  result['entry_count']=len(value)
  vals=list(value.values())[:MAX_ITEMS]
  result['entry_profiles']=[profile(v) for v in vals]
  result['entry_types']=dict(sorted(Counter(kind(v) for v in vals).items()))
 return result
def summarize(payload):
 models=branch(payload,['models'])
 report_model=branch(payload,['exploration','report','model'])
 report=branch(payload,['exploration','report'])
 sections=branch(payload,['exploration','sections'])
 return {
  'targeted_model_branch_inspection':True,
  'branches':{
   'models':inspect_branch(models),
   'exploration.report':profile(report),
   'exploration.report.model':inspect_branch(report_model),
   'exploration.sections':inspect_branch(sections),
  },
  'scalar_values_emitted':False,
  'dictionary_keys_emitted':False,
  'record_values_emitted':False,
  'formula_values_emitted':False,
  'querydata_called':False,'records_read':0,'row_data_read':False,
  'database_access':False,'neon_access':False,'writes_performed':False,
  'candidates_created':False,'publishing_enabled':False,
 }
def allowed(url,target):
 try:
  p=urlsplit(url)
  return p.scheme=='https' and p.hostname==target['allowed_host'] and p.port in (None,443) and p.path==target['models_path'] and p.query=='preferReadOnlySession=true' and p.username is None and p.password is None and not p.fragment
 except (KeyError,TypeError,ValueError): return False
async def run(target):
 url=target['models_endpoint']+'?preferReadOnlySession=true'
 if not allowed(url,target): raise ValueError('endpoint não autorizado')
 headers={'User-Agent':'SINE-MG-Targeted-Model-Branch-Audit/1.0','Accept':'application/json','X-PowerBI-ResourceKey':target['resource_key'],'Referer':'https://app.powerbi.com/'}
 async with httpx.AsyncClient(timeout=httpx.Timeout(30,connect=15),follow_redirects=False,headers=headers) as client:
  async with client.stream('GET',url) as response:
   if not allowed(str(response.request.url),target) or response.status_code!=200: raise RuntimeError('endpoint não retornou resposta autorizada')
   body=bytearray(); limit=min(int(target.get('max_response_bytes',MAX_BYTES)),MAX_BYTES)
   async for chunk in response.aiter_bytes():
    if len(body)+len(chunk)>limit: raise ValueError('resposta excedeu limite')
    body.extend(chunk)
 payload=json.loads(bytes(body).decode('utf-8-sig'))
 return {'request_limit':1,'request_method':'GET','http_status':200,'body_bytes_processed':len(body),**summarize(payload)}
def main():
 p=argparse.ArgumentParser(); p.add_argument('--target',required=True); args=p.parse_args()
 try:
  if os.getenv('DATABASE_URL','').strip() or os.getenv('NEON_DATABASE_URL','').strip(): raise ValueError('banco deve estar isolado')
  if os.getenv('PUBLISHING_ENABLED','false').strip().lower()!='false': raise ValueError('publicação deve estar desativada')
  manifest=json.loads(MANIFEST.read_text(encoding='utf-8')); target=manifest['targets'].get(args.target)
  if not isinstance(target,dict): raise ValueError('alvo não autorizado')
  print(json.dumps(asyncio.run(run(target)),ensure_ascii=False,indent=2)); return 0
 except Exception as exc:
  print(json.dumps({'error_type':type(exc).__name__,'error':'inspeção interrompida sem consultar dados de vagas','querydata_called':False,'records_read':0,'database_access':False,'neon_access':False,'writes_performed':False,'publishing_enabled':False},ensure_ascii=False,indent=2)); return 1
if __name__=='__main__': sys.exit(main())
