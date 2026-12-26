from urllib.parse import urlsplit

import pytest

from app import job_page_fetcher as fetcher


class _FakeClient:
    def __init__(self, **_kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def _setup_fetcher(monkeypatch, responses):
    monkeypatch.setattr(fetcher.httpx, "Client", _FakeClient)
    monkeypatch.setattr(fetcher, "_check_url", lambda value: urlsplit(value))
    monkeypatch.setattr(fetcher, "_canonical_hostname", lambda value: str(value).lower())
    monkeypatch.setattr(fetcher, "_robots_allows", lambda *_args: (True, 1.0))
    calls = []

    def fake_request(_client, url, _deadline, **kwargs):
        calls.append(url)
        response = responses.pop(0)
        if len(response[2]) > kwargs["max_bytes"]:
            raise fetcher.JobPageFetchError(
                "Resposta excede o tamanho permitido.", code="response_too_large"
            )
        return response

    monkeypatch.setattr(fetcher, "_request_once", fake_request)
    return calls


def test_fetch_job_csv_returns_only_bounded_csv_content(monkeypatch):
    url = "https://dados.es.gov.br/dataset/file.csv"
    body = b"VAGA,QUANTIDADE\nAUXILIAR,1\n"
    _setup_fetcher(monkeypatch, [(200, {"content-type": "text/csv; charset=utf-8"}, body, url)])

    result = fetcher.fetch_job_csv(url)

    assert result.final_url == url
    assert result.content == body
    assert result.robots_checked is True
    assert result.content_type.startswith("text/csv")


def test_fetch_job_csv_rejects_cross_host_redirect(monkeypatch):
    url = "https://dados.es.gov.br/dataset/file.csv"
    _setup_fetcher(monkeypatch, [(302, {"location": "https://evil.example/file.csv"}, b"", url)])

    with pytest.raises(fetcher.JobPageFetchError) as error:
        fetcher.fetch_job_csv(url)
    assert error.value.code == "cross_host_redirect"


def test_fetch_job_csv_rejects_html_and_unknown_content_types(monkeypatch):
    url = "https://dados.es.gov.br/dataset/file.csv"
    _setup_fetcher(monkeypatch, [(200, {"content-type": "text/html"}, b"<html>error</html>", url)])
    with pytest.raises(fetcher.JobPageFetchError) as error:
        fetcher.fetch_job_csv(url)
    assert error.value.code == "invalid_content_type"

    _setup_fetcher(monkeypatch, [(200, {"content-type": "text/csv"}, b"<html>error</html>", url)])
    with pytest.raises(fetcher.JobPageFetchError) as error:
        fetcher.fetch_job_csv(url)
    assert error.value.code == "invalid_csv"


def test_fetch_job_csv_rejects_oversized_responses(monkeypatch):
    url = "https://dados.es.gov.br/dataset/file.csv"
    _setup_fetcher(monkeypatch, [(200, {"content-type": "text/csv"}, b"x" * 100, url)])
    with pytest.raises(fetcher.JobPageFetchError):
        fetcher.fetch_job_csv(url, max_bytes=10)
