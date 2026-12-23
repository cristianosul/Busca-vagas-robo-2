import importlib.util
from pathlib import Path
p=Path(__file__).parents[1]/'scripts'/'inspecionar_estrutura_visual_sine_mg.py'
s=importlib.util.spec_from_file_location('audit',p);m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
def test_allowlist_exact():
 t={'allowed_host':'example.com','models_path':'/public/models'}
 assert m.allowed_url('https://example.com/public/models?preferReadOnlySession=true',t)
 assert not m.allowed_url('https://example.com.evil/public/models?preferReadOnlySession=true',t)
 assert not m.allowed_url('https://example.com/public/models?x=1',t)
def test_shape_reports_keys_not_values():
 x=m.shape({'secret':'do-not-print','config':'{"visualType":"table"}','items':[{'Entity':'jobs'}]})
 assert 'secret' in x['keys']
 assert 'do-not-print' not in str(x)
def test_summarize_visual_count_and_no_scalars():
 p={'exploration':{'sections':[{'displayName':'Vagas','visualContainers':[{'config':'{"visualType":"table"}','query':{'x':1}}]}]}}
 x=m.summarize(p)
 assert x['sections'][0]['visual_count']==1
 assert x['scalar_values_emitted'] is False
def test_querydata_not_in_scope():
 src=p.read_text()
 assert '/querydata' not in src.lower()
 assert 'client.post(' not in src.lower()

def test_nested_definition_shape_recurses_without_values():
 x=m.shape({'explorationContent':{'visuals':[{'config':'{"query":{"table":"secret_table"}}'}]}})
 assert 'children' in x
 assert 'secret_table' not in str(x)
