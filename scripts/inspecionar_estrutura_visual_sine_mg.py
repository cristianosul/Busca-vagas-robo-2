from __future__ import annotations
import argparse, asyncio, json, os, sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
import httpx
ROOT=Path(__file__).resolve().parents[1]
MANIFEST=ROOT/'data'/'sine_mg_schema_targets.json'
MAX_DEPTH=8
MAX_ITEMS=25

def allowed_url(url:str,t:dict[str,Any])->bool:
    try:
        p=urlsplit(url)
        return p.scheme=='https' and p.hostname==t['allowed_host'] and p.port in (None,443) and p.path==t['models_path'] and p.query=='preferReadOnlySession=true' and p.username is None and p.password is None and not p.fragment
    except Exception:return False

def json_string(v:Any)->Any:
    if isinstance(v,str) and v.strip().startswith(('{','[')):
        try:return json.loads(v)
        except json.JSONDecodeError:return None
    return None

def shape(v:Any,depth:int=0)->Any:
    if depth>=MAX_DEPTH:return {'kind':'depth_limit'}
    if isinstance(v,dict):
        return {'kind':'object','keys':sorted(str(k) for k in list(v.keys())[:MAX_ITEMS]),'key_count':len(v)}
    if isinstance(v,list):
        first=v[0] if v else None
        return {'kind':'array','length':len(v),'first_item':shape(first,depth+1) if first is not None else None}
    if isinstance(v,str):
        parsed=json_string(v)
        if parsed is not None:return {'kind':'json_string','parsed_shape':shape(parsed,depth+1)}
        return {'kind':'string'}
    if v is None:return {'kind':'null'}
    if isinstance(v,bool):return {'kind':'boolean'}
    if isinstance(v,(int,float)):return {'kind':'number'}
    return {'kind':type(v).__name__}

def summarize(payload:Any)->dict[str,Any]:
    exp=payload.get('exploration') if isinstance(payload,dict) else None
    sections=exp.get('sections') if isinstance(exp,dict) else None
    out=[]
    if isinstance(sections,list):
        for si,sec in enumerate(sections[:10]):
            if not isinstance(sec,dict):continue
            visuals=sec.get('visualContainers')
            item={'section_index':si,'section_keys':sorted(sec.keys()),'visual_container_type':type(visuals).__name__,'visual_count':len(visuals) if isinstance(visuals,list) else 0,'visuals':[]}
            if isinstance(visuals,list):
                for vi,v in enumerate(visuals[:19]):
                    if not isinstance(v,dict):
                        item['visuals'].append({'visual_index':vi,'shape':shape(v)})
                        continue
                    fields={}
                    for k,val in v.items():
                        # Only report field names and data shapes; never scalar values.
                        fields[str(k)]=shape(val)
                    item['visuals'].append({'visual_index':vi,'keys':sorted(v.keys()),'fields':fields})
            out.append(item)
    return {'top_level_keys':sorted(payload.keys()) if isinstance(payload,dict) else [],'exploration_shape':shape(exp),'sections':out,'metadata_only':True,'scalar_values_emitted':False}

async def run(t:dict[str,Any])->dict[str,Any]:
    url=t['models_endpoint']+'?preferReadOnlySession=true'
    headers={'User-Agent':'SINE-MG-Visual-Structure-Audit/1.0','Accept':'application/json','X-PowerBI-ResourceKey':t['resource_key'],'Referer':'https://app.powerbi.com/'}
    async with httpx.AsyncClient(timeout=httpx.Timeout(30,connect=15),follow_redirects=False,headers=headers) as c:
        async with c.stream('GET',url) as r:
            status=r.status_code
            if not allowed_url(str(r.request.url),t):raise ValueError('URL fora da allowlist exata')
            if status!=200:raise RuntimeError(f'modelsAndExploration HTTP {status}')
            b=bytearray()
            async for chunk in r.aiter_bytes():
                if len(b)+len(chunk)>int(t['max_response_bytes']):raise ValueError('Resposta excedeu limite de bytes')
                b.extend(chunk)
    p=json.loads(bytes(b).decode('utf-8-sig'))
    return {'request_limit':1,'http_status':status,'body_bytes_processed':len(b),'querydata_called':False,'records_read':0,'database_access':False,'neon_access':False,'writes_performed':False,'candidates_created':False,'publishing_enabled':False,'structure':summarize(p)}

def main()->int:
    ap=argparse.ArgumentParser();ap.add_argument('--target',required=True);a=ap.parse_args()
    try:
        if os.getenv('DATABASE_URL','').strip() or os.getenv('NEON_DATABASE_URL','').strip():raise ValueError('Banco deve permanecer desconectado')
        p=json.loads(MANIFEST.read_text());t=p['targets'].get(a.target)
        if not isinstance(t,dict):raise ValueError('Alvo não autorizado')
        if not allowed_url(t['models_endpoint']+'?preferReadOnlySession=true',t):raise ValueError('Endpoint fora da allowlist')
        print(json.dumps(asyncio.run(run(t)),ensure_ascii=False,indent=2));return 0
    except Exception as e:
        print(json.dumps({'error':f'{type(e).__name__}: {str(e)[:200]}','querydata_called':False,'records_read':0,'database_access':False,'neon_access':False,'writes_performed':False,'publishing_enabled':False},ensure_ascii=False,indent=2));return 1
if __name__=='__main__':sys.exit(main())
