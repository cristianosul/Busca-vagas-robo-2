"""Testes unitários do leitor seguro de páginas de vagas.

Toda comunicação HTTP e resolução DNS é simulada. Nenhum teste acessa a rede.
"""

from __future__ import annotations

import httpx
import pytest

import app.job_page_fetcher as fetcher


PUBLIC_IPS = ["93.184.216.34"]


def make_response(url: str, status: int = 200, *, headers=None, body=b""):
    request = httpx.Request("GET", url)
    return httpx.Response(status, headers=headers or {}, content=body, request=request)


@pytest.fixture(autouse=True)
def isolate_rate_limiter(monkeypatch):
    """Evita esperas e estado compartilhado entre testes."""
    monkeypatch.setattr(fetcher, "_wait_domain_slot", lambda *args, **kwargs: None)
    with fetcher._rate_lock:
        fetcher._next_domain_request.clear()
        fetcher._rate_limit_calls = 0
    with fetcher._robots_condition:
        fetcher._robots_cache.clear()
        fetcher._robots_loading.clear()
        fetcher._robots_condition.notify_all()


def install_fake_network(monkeypatch, responder):
    calls = []

    def fake_dns(host, deadline):
        return PUBLIC_IPS

    def fake_send(client, url, host, ips, deadline):
        calls.append(url)
        return responder(url, len(calls))

    monkeypatch.setattr(fetcher, "_validate_public_dns", fake_dns)
    monkeypatch.setattr(fetcher, "_send_to_validated_ips", fake_send)
    return calls


def test_rejects_non_https_and_credential_urls():
    for url in (
        "http://example.com/vaga",
        "https://user:password@example.com/vaga",
        "file:///etc/passwd",
        "",
    ):
        with pytest.raises(fetcher.JobPageFetchError):
            fetcher._check_url(url)


def test_rejects_overlong_url():
    with pytest.raises(fetcher.JobPageFetchError) as exc:
        fetcher._check_url("https://example.com/" + "a" * fetcher.MAX_URL_LENGTH)
    assert exc.value.code == "invalid_url"


def test_fetches_html_after_robots_allows(monkeypatch):
    def responder(url, call_number):
        if url.endswith("/robots.txt"):
            return make_response(
                url,
                headers={"content-type": "text/plain"},
                body=b"User-agent: *\nAllow: /\n",
            )
        return make_response(
            url,
            headers={"content-type": "text/html; charset=utf-8"},
            body="<html><h1>Vaga</h1></html>".encode(),
        )

    calls = install_fake_network(monkeypatch, responder)
    result = fetcher.fetch_job_page("https://example.com/jobs/1")

    assert result.html == "<html><h1>Vaga</h1></html>"
    assert result.status_code == 200
    assert result.final_url == "https://example.com/jobs/1"
    assert result.robots_checked is True
    assert len(calls) == 2
    assert calls[0] == "https://example.com/robots.txt"


def test_robots_disallow_blocks_page_request(monkeypatch):
    def responder(url, call_number):
        return make_response(
            url,
            headers={"content-type": "text/plain"},
            body=b"User-agent: *\nDisallow: /jobs\n",
        )

    calls = install_fake_network(monkeypatch, responder)
    with pytest.raises(fetcher.JobPageFetchError) as exc:
        fetcher.fetch_job_page("https://example.com/jobs/blocked")

    assert exc.value.code == "robots_disallowed"
    assert len(calls) == 1


def test_robots_403_blocks_access(monkeypatch):
    calls = install_fake_network(
        monkeypatch,
        lambda url, number: make_response(url, 403),
    )
    with pytest.raises(fetcher.JobPageFetchError) as exc:
        fetcher.fetch_job_page("https://example.com/job")
    assert exc.value.code == "robots_disallowed"
    assert len(calls) == 1


def test_robots_404_allows_fetch(monkeypatch):
    def responder(url, number):
        if url.endswith("robots.txt"):
            return make_response(url, 404)
        return make_response(url, headers={"content-type": "text/html"}, body=b"<p>ok</p>")

    install_fake_network(monkeypatch, responder)
    result = fetcher.fetch_job_page("https://example.com/job")
    assert result.html == "<p>ok</p>"


def test_rejects_redirect_to_unsafe_url(monkeypatch):
    def responder(url, number):
        if url.endswith("robots.txt"):
            return make_response(url, 404)
        return make_response(url, 302, headers={"location": "http://127.0.0.1/admin"})

    calls = install_fake_network(monkeypatch, responder)
    with pytest.raises(fetcher.JobPageFetchError):
        fetcher.fetch_job_page("https://example.com/job")
    assert len(calls) == 2


def test_follows_valid_redirect_and_checks_destination_robots(monkeypatch):
    def responder(url, number):
        if url == "https://example.com/robots.txt":
            return make_response(url, 404)
        if url == "https://example.com/job":
            return make_response(url, 302, headers={"location": "https://jobs.example.net/opening/1"})
        if url == "https://jobs.example.net/robots.txt":
            return make_response(url, 404)
        return make_response(url, headers={"content-type": "text/html"}, body=b"<h1>Nova vaga</h1>")

    install_fake_network(monkeypatch, responder)
    result = fetcher.fetch_job_page("https://example.com/job")
    assert result.final_url == "https://jobs.example.net/opening/1"
    assert result.redirects == ("https://jobs.example.net/opening/1",)


def test_rejects_too_many_redirects(monkeypatch):
    def responder(url, number):
        if url.endswith("robots.txt"):
            return make_response(url, 404)
        return make_response(url, 302, headers={"location": f"https://example.com/job/{number}"})

    install_fake_network(monkeypatch, responder)
    with pytest.raises(fetcher.JobPageFetchError) as exc:
        fetcher.fetch_job_page("https://example.com/job")
    assert exc.value.code == "too_many_redirects"


def test_rejects_html_response_over_limit(monkeypatch):
    def responder(url, number):
        if url.endswith("robots.txt"):
            return make_response(url, 404)
        return make_response(
            url,
            headers={"content-type": "text/html", "content-length": str(fetcher.MAX_HTML_BYTES + 1)},
            body=b"x",
        )

    install_fake_network(monkeypatch, responder)
    with pytest.raises(fetcher.JobPageFetchError) as exc:
        fetcher.fetch_job_page("https://example.com/job")
    assert exc.value.code == "response_too_large"


def test_rejects_unexpected_content_type(monkeypatch):
    def responder(url, number):
        if url.endswith("robots.txt"):
            return make_response(url, 404)
        return make_response(url, headers={"content-type": "application/pdf"}, body=b"pdf")

    install_fake_network(monkeypatch, responder)
    with pytest.raises(fetcher.JobPageFetchError) as exc:
        fetcher.fetch_job_page("https://example.com/job")
    assert exc.value.code == "invalid_content_type"


def test_http_error_status_is_reported(monkeypatch):
    def responder(url, number):
        if url.endswith("robots.txt"):
            return make_response(url, 404)
        return make_response(url, 503)

    install_fake_network(monkeypatch, responder)
    with pytest.raises(fetcher.JobPageFetchError) as exc:
        fetcher.fetch_job_page("https://example.com/job")
    assert exc.value.code == "http_status"


def test_rejects_oversized_robots_file(monkeypatch):
    def responder(url, number):
        return make_response(
            url,
            headers={
                "content-type": "text/plain",
                "content-length": str(fetcher.MAX_ROBOTS_BYTES + 1),
            },
            body=b"x",
        )

    install_fake_network(monkeypatch, responder)
    with pytest.raises(fetcher.JobPageFetchError) as exc:
        fetcher.fetch_job_page("https://example.com/job")
    assert exc.value.code == "response_too_large"


def test_rejects_unexpected_robots_content_type(monkeypatch):
    def responder(url, number):
        return make_response(url, headers={"content-type": "text/html"}, body=b"<html/>")

    install_fake_network(monkeypatch, responder)
    with pytest.raises(fetcher.JobPageFetchError) as exc:
        fetcher.fetch_job_page("https://example.com/job")
    assert exc.value.code == "robots_invalid_content_type"


def test_non_utf8_charset_falls_back_to_utf8(monkeypatch):
    def responder(url, number):
        if url.endswith("robots.txt"):
            return make_response(url, 404)
        return make_response(
            url,
            headers={"content-type": "text/html; charset=unknown-charset"},
            body=b"<p>vaga</p>",
        )

    install_fake_network(monkeypatch, responder)
    result = fetcher.fetch_job_page("https://example.com/job")
    assert result.html == "<p>vaga</p>"


def test_dns_validation_failure_is_wrapped(monkeypatch):
    monkeypatch.setattr(fetcher, "_validate_public_dns", lambda *args: (_ for _ in ()).throw(ValueError("private IP")))
    with pytest.raises(fetcher.JobPageFetchError) as exc:
        fetcher._request_once(
            httpx.Client(),
            "https://example.com/job",
            fetcher.monotonic() + 10,
            max_bytes=100,
        )
    assert exc.value.code == "dns_validation_failed"


def test_dns_timeout_is_reported_separately(monkeypatch):
    monkeypatch.setattr(
        fetcher,
        "_validate_public_dns",
        lambda *args: (_ for _ in ()).throw(TimeoutError("DNS timeout")),
    )
    with pytest.raises(fetcher.JobPageFetchError) as exc:
        fetcher._request_once(
            httpx.Client(),
            "https://example.com/job",
            fetcher.monotonic() + 10,
            max_bytes=100,
        )
    assert exc.value.code == "dns_timeout"


def test_connection_timeout_is_reported_separately(monkeypatch):
    monkeypatch.setattr(fetcher, "_validate_public_dns", lambda *args: PUBLIC_IPS)
    monkeypatch.setattr(
        fetcher,
        "_send_to_validated_ips",
        lambda *args: (_ for _ in ()).throw(httpx.ConnectTimeout("offline")),
    )
    with pytest.raises(fetcher.JobPageFetchError) as exc:
        fetcher._request_once(
            httpx.Client(),
            "https://example.com/job",
            fetcher.monotonic() + 10,
            max_bytes=100,
        )
    assert exc.value.code == "connection_timeout"


def test_request_failure_is_wrapped(monkeypatch):
    monkeypatch.setattr(fetcher, "_validate_public_dns", lambda *args: PUBLIC_IPS)
    monkeypatch.setattr(
        fetcher,
        "_send_to_validated_ips",
        lambda *args: (_ for _ in ()).throw(httpx.ConnectError("offline")),
    )
    with pytest.raises(fetcher.JobPageFetchError) as exc:
        fetcher._request_once(
            httpx.Client(),
            "https://example.com/job",
            fetcher.monotonic() + 10,
            max_bytes=100,
        )
    assert exc.value.code == "network_error"


def test_shared_robots_cache_reuses_policy_across_independent_calls(monkeypatch):
    """Chamadas separadas no processo compartilham a política do hostname."""
    calls = install_fake_network(
        monkeypatch,
        lambda url, number: make_response(
            url,
            headers={"content-type": "text/plain"},
            body=b"User-agent: *\nAllow: /\n",
        ),
    )
    client = httpx.Client()
    deadline = fetcher.monotonic() + 10
    try:
        first = fetcher._load_robots(
            client, "https://shared.example/jobs/1", deadline
        )
        second = fetcher._load_robots(
            client, "https://shared.example/jobs/2", deadline
        )
    finally:
        client.close()

    assert first is second
    assert len(calls) == 1


def test_shared_robots_cache_caches_not_found_response(monkeypatch):
    """A ausência de robots.txt também é cacheada para evitar consultas repetidas."""
    calls = install_fake_network(
        monkeypatch,
        lambda url, number: make_response(url, 404),
    )
    client = httpx.Client()
    deadline = fetcher.monotonic() + 10
    try:
        first = fetcher._load_robots(
            client, "https://missing-robots.example/jobs/1", deadline
        )
        second = fetcher._load_robots(
            client, "https://missing-robots.example/jobs/2", deadline
        )
    finally:
        client.close()

    assert first is None
    assert second is None
    assert len(calls) == 1


def test_shared_robots_cache_avoids_duplicate_concurrent_loads(monkeypatch):
    """Duas chamadas simultâneas aguardam uma única consulta por hostname."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Lock
    from time import sleep as real_sleep

    calls = []
    calls_lock = Lock()
    start = Barrier(2)

    def fake_request(client, url, deadline, *, max_bytes, minimum_interval=1.0):
        with calls_lock:
            calls.append(url)
        real_sleep(0.05)
        return 200, {"content-type": "text/plain"}, b"User-agent: *\nAllow: /\n", url

    monkeypatch.setattr(fetcher, "_request_once", fake_request)

    def load(path):
        client = httpx.Client()
        try:
            start.wait(timeout=2)
            return fetcher._load_robots(
                client, f"https://concurrent.example/{path}", fetcher.monotonic() + 5
            )
        finally:
            client.close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        first_future = executor.submit(load, "jobs/1")
        second_future = executor.submit(load, "jobs/2")
        first = first_future.result(timeout=3)
        second = second_future.result(timeout=3)

    assert first is second
    assert calls == ["https://concurrent.example/robots.txt"]


def test_fetch_job_pdf_uses_public_url_and_returns_pdf(monkeypatch):
    from urllib.parse import urlsplit
    from app import job_page_fetcher as fetcher

    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(fetcher.httpx, "Client", lambda **_kwargs: FakeClient())
    monkeypatch.setattr(fetcher, "_check_url", lambda url: urlsplit(url))
    monkeypatch.setattr(fetcher, "_robots_allows", lambda *_args: (True, 1.0))
    monkeypatch.setattr(
        fetcher,
        "_request_once",
        lambda *_args, **kwargs: (
            200,
            {"content-type": "application/pdf"},
            b"%PDF-1.4 test",
            "https://sedepe.pe.gov.br/quadro.pdf",
        ),
    )

    result = fetcher.fetch_job_pdf("https://sedepe.pe.gov.br/quadro.pdf")

    assert result.content.startswith(b"%PDF-")
    assert result.content_type == "application/pdf"
    assert result.robots_checked is True
    assert result.final_url == "https://sedepe.pe.gov.br/quadro.pdf"


def test_fetch_job_pdf_refuses_when_robots_disallows(monkeypatch):
    from urllib.parse import urlsplit
    from app import job_page_fetcher as fetcher

    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(fetcher.httpx, "Client", lambda **_kwargs: FakeClient())
    monkeypatch.setattr(fetcher, "_check_url", lambda url: urlsplit(url))
    monkeypatch.setattr(fetcher, "_robots_allows", lambda *_args: (False, 1.0))
    monkeypatch.setattr(
        fetcher,
        "_request_once",
        lambda *_args, **_kwargs: pytest.fail("não deveria baixar o PDF"),
    )

    with pytest.raises(fetcher.JobPageFetchError) as error:
        fetcher.fetch_job_pdf("https://sedepe.pe.gov.br/quadro.pdf")
    assert error.value.code == "robots_disallowed"


def test_fetch_job_pdf_rejects_html_disguised_as_pdf(monkeypatch):
    from urllib.parse import urlsplit
    from app import job_page_fetcher as fetcher

    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(fetcher.httpx, "Client", lambda **_kwargs: FakeClient())
    monkeypatch.setattr(fetcher, "_check_url", lambda url: urlsplit(url))
    monkeypatch.setattr(fetcher, "_robots_allows", lambda *_args: (True, 1.0))
    monkeypatch.setattr(
        fetcher,
        "_request_once",
        lambda *_args, **_kwargs: (
            200, {"content-type": "application/pdf"}, b"<html>not PDF</html>", "https://sedepe.pe.gov.br/quadro.pdf"
        ),
    )

    with pytest.raises(fetcher.JobPageFetchError) as error:
        fetcher.fetch_job_pdf("https://sedepe.pe.gov.br/quadro.pdf")
    assert error.value.code == "invalid_pdf"


def test_fetch_job_pdf_accepts_explicit_specialized_limit(monkeypatch):
    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    seen = {}
    monkeypatch.setattr(fetcher.httpx, "Client", lambda **_kwargs: FakeClient())
    monkeypatch.setattr(fetcher, "_check_url", lambda url: __import__("urllib.parse").parse.urlsplit(url))
    monkeypatch.setattr(fetcher, "_robots_allows", lambda *_args: (True, 1.0))

    def fake_request(*_args, **kwargs):
        seen["max_bytes"] = kwargs["max_bytes"]
        return 200, {"content-type": "application/pdf"}, b"%PDF-1.4 test", "https://sedepe.pe.gov.br/quadro.pdf"

    monkeypatch.setattr(fetcher, "_request_once", fake_request)
    fetched = fetcher.fetch_job_pdf("https://sedepe.pe.gov.br/quadro.pdf", max_bytes=15_000_000)
    assert fetched.content.startswith(b"%PDF-")
    assert seen["max_bytes"] == 15_000_000


def test_fetch_job_pdf_distinguishes_http_403_and_429(monkeypatch):
    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(fetcher.httpx, "Client", lambda **_kwargs: FakeClient())
    monkeypatch.setattr(fetcher, "_check_url", lambda url: __import__("urllib.parse").parse.urlsplit(url))
    monkeypatch.setattr(fetcher, "_robots_allows", lambda *_args: (True, 1.0))

    for status in (403, 429):
        monkeypatch.setattr(
            fetcher, "_request_once",
            lambda *_args, _status=status, **_kwargs: (
                _status, {}, b"", "https://sedepe.pe.gov.br/quadro.pdf"
            ),
        )
        with pytest.raises(fetcher.JobPageFetchError) as error:
            fetcher.fetch_job_pdf("https://sedepe.pe.gov.br/quadro.pdf")
        assert error.value.code == f"http_{status}"


def test_fetch_job_pdf_rejects_invalid_explicit_limit():
    with pytest.raises(fetcher.JobPageFetchError) as error:
        fetcher.fetch_job_pdf("https://sedepe.pe.gov.br/quadro.pdf", max_bytes=20_000_000)
    assert error.value.code == "invalid_size_limit"


def test_fetch_job_page_distinguishes_http_403_and_429(monkeypatch):
    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(fetcher.httpx, "Client", lambda **_kwargs: FakeClient())
    monkeypatch.setattr(fetcher, "_check_url", lambda url: __import__("urllib.parse").parse.urlsplit(url))
    monkeypatch.setattr(fetcher, "_robots_allows", lambda *_args: (True, 1.0))
    for status in (403, 429):
        monkeypatch.setattr(
            fetcher, "_request_once",
            lambda *_args, _status=status, **_kwargs: (
                _status, {}, b"", "https://sedepe.pe.gov.br/vagas"
            ),
        )
        with pytest.raises(fetcher.JobPageFetchError) as error:
            fetcher.fetch_job_page("https://sedepe.pe.gov.br/vagas")
        assert error.value.code == f"http_{status}"
