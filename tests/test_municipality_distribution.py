from types import SimpleNamespace
import pytest
from app.municipality_distribution import balance_municipalities, batch_index_by_code

def m(code, name, uf):
    return SimpleNamespace(code=code, name=name, state=uf)

def test_interleaves_five_regions_and_preserves_all():
    values = [m("1200001","Acre","AC"),m("2610001","Pernambuco","PE"),m("5310001","Distrito","DF"),m("3510001","Sao Paulo","SP"),m("4310001","Rio Grande","RS"),m("1200002","Acre 2","AC")]
    result = balance_municipalities(values)
    assert [x.state for x in result[:5]] == ["AC","PE","DF","SP","RS"]
    assert {x.code for x in result} == {x.code for x in values}

def test_batch_mapping_covers_every_municipality():
    values = [m("1200001","Acre","AC"),m("2610001","Pernambuco","PE"),m("5310001","Distrito","DF"),m("3510001","Sao Paulo","SP"),m("4310001","Rio Grande","RS"),m("1200002","Acre 2","AC")]
    mapping = batch_index_by_code(values, 5)
    assert set(mapping) == {x.code for x in values}
    assert mapping["1200002"] == 1

@pytest.mark.parametrize("bad", [m("123","Cidade","RS"),m("4300001","","RS"),m("4300001","Cidade","XX"),m("1200001","Cidade","RS")])
def test_rejects_invalid_municipalities(bad):
    with pytest.raises(ValueError):
        balance_municipalities([bad])

def test_rejects_duplicate_codes():
    with pytest.raises(ValueError, match="duplicado"):
        balance_municipalities([m("4300001","A","RS"),m("4300001","B","RS")])
