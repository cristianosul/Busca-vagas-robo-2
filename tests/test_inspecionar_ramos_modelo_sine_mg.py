import importlib.util, json
from pathlib import Path
SCRIPT=Path(__file__).parents[1]/'scripts'/'inspecionar_ramos_modelo_sine_mg.py'
spec=importlib.util.spec_from_file_location('sine_mg_branch_probe',SCRIPT); mod=importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
TARGET={'allowed_host':'wabi-brazil-south-b-primary-api.analysis.windows.net','models_path':'/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration'}
def sample():
 return {'models':[{'id':'SECRET_ID','tables':[{'name':'PRIVATE_TABLE','columns':[{'name':'Municipio'}]}]}], 'exploration':{'report':{'model':{'modelId':'SECRET_MODEL_ID','semanticModel':{'tables':[{'name':'SECRET_TABLE'}]},'secret_dynamic_map':{'private':'SECRET_VALUE'}},'name':'PRIVATE_REPORT'},'sections':[{'id':'SECRET_SECTION','visualContainers':[]}]}}
def test_only_exact_readonly_endpoint():
 good='https://wabi-brazil-south-b-primary-api.analysis.windows.net/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration?preferReadOnlySession=true'
 assert mod.allowed(good,TARGET); assert not mod.allowed(good.replace('modelsAndExploration','querydata'),TARGET); assert not mod.allowed(good.replace('preferReadOnlySession=true','preferReadOnlySession=false'),TARGET); assert not mod.allowed(good.replace('https://','http://'),TARGET)
def test_profiles_target_branches_without_values_or_keys():
 out=mod.summarize(sample()); rendered=json.dumps(out,ensure_ascii=False)
 for forbidden in ['SECRET_ID','PRIVATE_TABLE','SECRET_MODEL_ID','SECRET_TABLE','secret_dynamic_map','SECRET_VALUE','PRIVATE_REPORT','SECRET_SECTION']:
  assert forbidden not in rendered
 assert out['branches']['models']['container_type']=='array'
 assert out['branches']['exploration.report.model']['container_type']=='object'
 assert out['scalar_values_emitted'] is False and out['querydata_called'] is False
 assert out['records_read']==0 and out['publishing_enabled'] is False
def test_sensitive_branches_not_exposed():
 out=mod.summarize({'models':[{'rows':[{'private':'RECORD'}],'values':['PRIVATE']}], 'exploration':{'report':{'model':{'literal':{'value':'FILTER'}}}}})
 rendered=json.dumps(out,ensure_ascii=False)
 for secret in ['RECORD','PRIVATE','FILTER','\"literal\"','\"rows\"','\"values\"']:
  assert secret not in rendered
def test_no_post_or_database_capability():
 source=SCRIPT.read_text().lower(); assert 'client.stream(\'get\'' in source
 assert 'client.post(' not in source and 'querydata_called\':false' in source
 assert 'database_access\':false' in source and 'neon_access\':false' in source
 assert 'publishing_enabled\':false' in source
def test_bounds_are_small():
 assert mod.MAX_ITEMS==12 and mod.MAX_DEPTH==3 and mod.MAX_BYTES==1_048_576
