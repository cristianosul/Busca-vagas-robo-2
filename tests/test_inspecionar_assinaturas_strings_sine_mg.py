import importlib.util, json
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "inspecionar_assinaturas_strings_sine_mg.py"
spec = importlib.util.spec_from_file_location("sine_mg_signature_audit", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

TARGET = {
    "allowed_host": "wabi-brazil-south-b-primary-api.analysis.windows.net",
    "models_path": "/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration",
}

def test_exact_endpoint():
    u = "https://wabi-brazil-south-b-primary-api.analysis.windows.net/public/reports/87c59407-9ce3-46a1-b354-11284dbb3dab/modelsAndExploration?preferReadOnlySession=true"
    assert mod.allowed_url(u, TARGET)
    assert not mod.allowed_url(u.replace("modelsAndExploration", "querydata"), TARGET)
    assert not mod.allowed_url(u.replace("preferReadOnlySession=true", "preferReadOnlySession=false"), TARGET)
    assert not mod.allowed_url(u.replace("https://", "http://"), TARGET)
    assert not mod.allowed_url(u + "&extra=1", TARGET)
    assert not mod.allowed_url(u.replace("analysis.windows.net", "evil.example"), TARGET)

def test_base64_candidate_only():
    raw = "eyJ2YWx1ZSI6InNlY3JldCJ9"
    sig, chars, modulo = mod.classify(raw)
    assert sig["base64_standard_candidate"] == 1
    assert sum(chars.values()) == len(raw)
    assert sum(modulo.values()) == 1
    assert raw not in json.dumps({"sig": dict(sig), "chars": dict(chars)})

def test_known_surface_signatures():
    assert mod.classify("a1b2c3d4" * 8)[0]["hex_candidate"] == 1
    assert mod.classify("%7B%22x%22%3A1%7D" * 3)[0]["percent_encoded_candidate"] == 1
    assert mod.classify('{"private":"hidden"}')[0]["json_object_prefix"] == 1
    assert mod.classify("https://private.invalid/x")[0]["url_like"] == 1
    assert mod.classify("\\x1f\\x8b" + "A" * 20)[0].get("gzip_signature", 0) == 0

def test_structural_strings_not_emitted_or_decoded():
    secret = "eyJwYXNzd29yZCI6InNlbnNpdGl2ZSJ9"
    payload = {"exploration":{"sections":[{"visualContainers":[{
        "config":secret, "content":'{"private":"do-not-show"}'
    }]}]}}
    result = mod.summarize(payload)
    assert result["visual_count_inspected"] == 1
    assert result["visuals"][0]["structural_strings_inspected"] == 2
    assert result["visuals"][0]["format_signature_counts"]["base64_standard_candidate"] == 1
    rendered = json.dumps(result)
    assert secret not in rendered and "do-not-show" not in rendered
    assert result["strings_decoded"] is False
    assert result["json_content_parsed_inside_visuals"] is False

def test_sensitive_branches_skipped():
    hidden = "DO_NOT_READ_PRIVATE_ROW_VALUE"
    payload = {"exploration":{"sections":[{"visualContainers":[{
        "config":"safe", "filters":[{"value":hidden}],
        "queryData":'{"records":[{"value":"' + hidden + '"}]}',
        "dataTransforms":{"Rows":[hidden]}, "literal":hidden
    }]}]}}
    result = mod.summarize(payload)
    assert hidden not in json.dumps(result)
    assert result["visuals"][0]["sensitive_branches_skipped"] >= 4
    assert result["querydata_called"] is False
    assert result["records_read"] == 0

def test_embedded_outer_page_json():
    payload = {"exploration":json.dumps({"explorationContent":json.dumps({
        "explorationDocument":{"pages":[{"visualContainers":json.dumps([{"config":"abc123"}])}]}
    })})}
    result = mod.summarize(payload)
    assert result["visual_count_inspected"] == 1
    assert result["structural_strings_inspected"] == 1

def test_only_structural_keys_profiled():
    payload = {"exploration":{"sections":[{"visualContainers":[{
        "config":"STRUCTURAL_STRING", "title":"DO_NOT_INSPECT_TITLE",
        "id":"DO_NOT_INSPECT_ID", "customUnknown":"DO_NOT_INSPECT_CUSTOM"
    }]}]}}
    result = mod.summarize(payload)
    assert result["structural_strings_inspected"] == 1
    rendered = json.dumps(result)
    for s in ("STRUCTURAL_STRING","DO_NOT_INSPECT_TITLE","DO_NOT_INSPECT_ID","DO_NOT_INSPECT_CUSTOM"):
        assert s not in rendered

def test_limits_and_safety_flags():
    payload = {"exploration":{"sections":[{"visualContainers":[
        {"config":[{"config":"x"*10} for _ in range(300)]}
        for _ in range(mod.MAX_VISUALS + 5)
    ]}]}}
    result = mod.summarize(payload)
    assert result["visual_count_inspected"] == mod.MAX_VISUALS
    assert result["visuals"][0]["structural_strings_inspected"] <= mod.MAX_STRINGS
    assert result["visuals"][0]["string_limit_reached"] is True
    assert result["querydata_called"] is False and result["records_read"] == 0
    assert result["database_access"] is False and result["neon_access"] is False
    assert result["writes_performed"] is False and result["publishing_enabled"] is False
    assert result["raw_strings_emitted"] is False and result["scalar_values_emitted"] is False

def test_depth_and_length_buckets():
    deep = {"config":"opaque"}
    for _ in range(mod.MAX_DEPTH + 20): deep = {"node":deep}
    inspected = mod.inspect(deep, 0)
    assert inspected["maximum_depth_reached"] <= mod.MAX_DEPTH
    assert [mod.bucket(x) for x in (0, 25, 100, 1000, 5000, 70000)] == [
        "0","1-32","33-256","257-4096","4097-65536","65537+"
    ]

def test_whitespace_signature():
    sig, chars, _ = mod.classify("   ")
    assert sig["empty_or_whitespace"] == 1
    assert chars["whitespace"] == 3
