from __future__ import annotations

import json
from datetime import date
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from pathlib import Path
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from app import job_page_fetcher as fetcher
from app.job_page_fetcher import JobPageFetchError
from sine_verification_overrides import (
    MAX_DATASTORE_RECORDS,
    SETADES_HOST,
    SETADES_PACKAGE_ID,
    _datastore_api_url,
    fetch_setades_resource_via_datastore,
    install_overrides,
)

RESOURCE_URL = (
    f"https://{SETADES_HOST}/dataset/{SETADES_PACKAGE_ID}/resource/"
    "638f5cdd-b8ab-495d-990b-dbacce701ce2/download/vagas_anchieta.csv"
)


class FakeClient:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def test_datastore_url_uses_exact_resource_and_same_official_host():
    api_url = _datastore_api_url("638f5cdd-b8ab-495d-990b-dbacce701ce2")
    parsed = urlsplit(api_url)
    query = parse_qs(parsed.query)
    assert parsed.scheme == "https"
    assert parsed.hostname == SETADES_HOST
    assert parsed.path == "/api/3/action/datastore_search"
    assert query["resource_id"] == ["638f5cdd-b8ab-495d-990b-dbacce701ce2"]
    assert query["limit"] == [str(MAX_DATASTORE_RECORDS)]


def test_setades_resource_rejects_unregistered_host_before_network(monkeypatch):
    monkeypatch.setattr(fetcher, "_check_url", lambda _url: pytest.fail("não deveria consultar a rede"))
    with pytest.raises(JobPageFetchError) as error:
        fetch_setades_resource_via_datastore(RESOURCE_URL.replace("dados.es.gov.br", "storage.example.net"))
    assert error.value.code == "untrusted_setades_resource"


def test_setades_datastore_returns_csv_using_same_host_api_and_robots(monkeypatch):
    records = [{
        "VAGA": "AUXILIAR ADMINISTRATIVO",
        "CODIGO DA VAGA": "123",
        "DESCRICAO DA VAGA": "Atendimento ao público",
        "EXIGENCIA DE QUALIFICACAO": "",
        "EXIGENCIA DE ESCOLARIZACAO": "Ensino médio",
        "QUANTIDADE": 2,
        "dataAtualizacao": "2026-12-23",
        "posto": "Agência de Anchieta",
    }]
    payload = json.dumps({"success": True, "result": {"records": records, "total": 1}}).encode()
    seen = {}
    monkeypatch.setattr(fetcher, "_check_url", lambda url: urlsplit(url))
    monkeypatch.setattr(fetcher.httpx, "Client", lambda **_kwargs: FakeClient())
    def fake_robots(_client, url, _deadline):
        seen["robots_url"] = url
        return True, 1.0

    monkeypatch.setattr(fetcher, "_robots_allows", fake_robots)

    def fake_request(_client, url, _deadline, *, max_bytes, minimum_interval):
        seen["request_url"] = url
        seen["max_bytes"] = max_bytes
        seen["minimum_interval"] = minimum_interval
        pinned_ip_url = url.replace("https://dados.es.gov.br", "https://93.184.216.34")
        return 200, {"content-type": "application/json; charset=utf-8"}, payload, pinned_ip_url

    monkeypatch.setattr(fetcher, "_request_once", fake_request)
    result = fetch_setades_resource_via_datastore(RESOURCE_URL)

    assert result.final_url == RESOURCE_URL
    assert result.requested_url == RESOURCE_URL
    assert result.status_code == 200
    assert result.robots_checked is True
    assert result.redirects == ()
    assert "VAGA" in result.content.decode("utf-8-sig")
    assert "AUXILIAR ADMINISTRATIVO" in result.content.decode("utf-8-sig")
    assert urlsplit(seen["request_url"]).hostname == SETADES_HOST
    assert urlsplit(seen["request_url"]).path == "/api/3/action/datastore_search"
    assert seen["robots_url"] == seen["request_url"]


def test_setades_datastore_refuses_redirect_without_following(monkeypatch):
    monkeypatch.setattr(fetcher, "_check_url", lambda url: urlsplit(url))
    monkeypatch.setattr(fetcher.httpx, "Client", lambda **_kwargs: FakeClient())
    monkeypatch.setattr(fetcher, "_robots_allows", lambda *_args: (True, 1.0))
    monkeypatch.setattr(
        fetcher,
        "_request_once",
        lambda _client, url, _deadline, **_kwargs: (
            302, {"location": "https://external.example/file.csv"}, b"", url
        ),
    )
    with pytest.raises(JobPageFetchError) as error:
        fetch_setades_resource_via_datastore(RESOURCE_URL)
    assert error.value.code == "redirect_blocked"


def test_setades_datastore_refuses_partial_records(monkeypatch):
    payload = json.dumps({"success": True, "result": {"records": [{"VAGA": "AUXILIAR"}], "total": 2}}).encode()
    monkeypatch.setattr(fetcher, "_check_url", lambda url: urlsplit(url))
    monkeypatch.setattr(fetcher.httpx, "Client", lambda **_kwargs: FakeClient())
    monkeypatch.setattr(fetcher, "_robots_allows", lambda *_args: (True, 1.0))
    monkeypatch.setattr(
        fetcher,
        "_request_once",
        lambda _client, url, _deadline, **_kwargs: (
            200,
            {"content-type": "application/json"},
            payload,
            url.replace("https://dados.es.gov.br", "https://93.184.216.34"),
        ),
    )
    with pytest.raises(JobPageFetchError) as error:
        fetch_setades_resource_via_datastore(RESOURCE_URL)
    assert error.value.code == "incomplete_datastore_result"


def test_sinebahia_retries_only_dns_timeout_once():
    calls = []
    delays = []

    def original(_today, _stale_after_days):
        calls.append(len(calls) + 1)
        if len(calls) == 1:
            raise JobPageFetchError(
                "A consulta DNS excedeu o tempo limite e nenhum endereço IP pôde ser validado.",
                code="dns_validation_failed",
            )
        return {"http_status": 200}, [SimpleNamespace(status="review")]

    base = SimpleNamespace(
        _fetch_sinebahia=original,
        _fetch_setades=lambda *_args: ({}, []),
        fetch_job_csv=lambda _url: None,
    )
    install_overrides(base, sleep_fn=delays.append)
    metadata, records = base._fetch_sinebahia(date(2026, 12, 26), 14)

    assert len(calls) == 2
    assert delays == [1.0]
    assert metadata["fetch_attempts"] == 2
    assert len(records) == 1


def test_sinebahia_does_not_retry_non_dns_errors():
    calls = []

    def original(_today, _stale_after_days):
        calls.append(1)
        raise JobPageFetchError("robots disallow", code="robots_disallowed")

    base = SimpleNamespace(
        _fetch_sinebahia=original,
        _fetch_setades=lambda *_args: ({}, []),
        fetch_job_csv=lambda _url: None,
    )
    install_overrides(base, sleep_fn=lambda _delay: pytest.fail("não deveria esperar/repetir"))
    with pytest.raises(JobPageFetchError) as error:
        base._fetch_sinebahia(date(2026, 12, 26), 14)
    assert error.value.code == "robots_disallowed"
    assert len(calls) == 1


def test_sinebahia_does_not_retry_permanent_dns_validation_error():
    calls = []

    def original(_today, _stale_after_days):
        calls.append(1)
        raise JobPageFetchError("O domínio não possui endereço DNS válido.", code="dns_validation_failed")

    base = SimpleNamespace(
        _fetch_sinebahia=original,
        _fetch_setades=lambda *_args: ({}, []),
        fetch_job_csv=lambda _url: None,
    )
    install_overrides(base, sleep_fn=lambda _delay: pytest.fail("não deveria repetir domínio inválido"))
    with pytest.raises(JobPageFetchError) as error:
        base._fetch_sinebahia(date(2026, 12, 26), 14)
    assert error.value.code == "dns_validation_failed"
    assert len(calls) == 1
