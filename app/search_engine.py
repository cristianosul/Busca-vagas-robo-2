import ipaddress
import os
import re
from dataclasses import dataclass
from typing import Protocol, Sequence
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

MAX_QUERY_LENGTH = 300
MAX_RESULTS = 50
MAX_TITLE_LENGTH = 300
MAX_SNIPPET_LENGTH = 2000
MAX_URL_LENGTH = 2048

TAVILY_ENDPOINT = "https://api.tavily.com/search"
EXA_ENDPOINT = "https://api.exa.ai/search"
FIRECRAWL_ENDPOINT = "https://api.firecrawl.dev/v2/search"
SEARCH_TIMEOUT = 20.0
TAVILY_TIMEOUT = 15.0
TAVILY_MAX_CALLS_ENV = "TAVILY_MAX_CALLS_PER_RUN"
EXA_MAX_CALLS_ENV = "EXA_MAX_CALLS_PER_RUN"
FIRECRAWL_MAX_CALLS_ENV = "FIRECRAWL_MAX_CALLS_PER_RUN"
TAVILY_MAX_RESULTS = 20
FIRECRAWL_MAX_RESULTS = 10
DEFAULT_FALLBACK_MAX_CALLS = 20

TRACKING_PARAMETERS = {"gclid", "fbclid", "dclid", "ref", "source"}


class SearchProviderError(RuntimeError):
    """Falha operacional de um provedor de pesquisa."""


class SearchQuotaExhausted(SearchProviderError):
    """Cota, limite de chamadas ou orçamento do provedor foi atingido."""


class SearchProvidersUnavailable(SearchProviderError):
    """Nenhum provedor disponível conseguiu concluir a consulta.

    O prefixo estável permite ao worker pausar o município sem registrar uma
    falha definitiva nem consumir tentativas.
    """

    marker = "SEARCH_PROVIDERS_UNAVAILABLE:"

    def __init__(self, details: Sequence[str]):
        self.details = tuple(str(item) for item in details)
        suffix = "; ".join(self.details) or "nenhum provedor disponível"
        super().__init__(f"{self.marker} Todos os provedores de pesquisa estão indisponíveis: {suffix}")


def _validated_max_calls(value, env_name: str, default=None):
    if value is None:
        raw = os.getenv(env_name, "").strip()
        if raw:
            try:
                value = int(raw)
            except ValueError as exc:
                raise ValueError(f"{env_name} deve ser um inteiro positivo.") from exc
        else:
            value = default
    if value is not None and (
        isinstance(value, bool) or not isinstance(value, int) or value < 1
    ):
        raise ValueError(f"{env_name} deve ser um inteiro positivo.")
    return value


def _validate_query_and_limit(query: str, limit: int, maximum: int):
    if not isinstance(query, str):
        raise ValueError("A pesquisa precisa ser um texto.")
    query = " ".join(query.split())
    if not 3 <= len(query) <= MAX_QUERY_LENGTH:
        raise ValueError("Texto de pesquisa fora do limite permitido.")
    if (
        not isinstance(limit, int)
        or isinstance(limit, bool)
        or not 1 <= limit <= maximum
    ):
        raise ValueError(f"O provedor permite entre 1 e {maximum} resultados.")
    return query


def _post_json(
    endpoint: str, *, headers: dict, payload: dict, provider: str, timeout: float = SEARCH_TIMEOUT
):
    try:
        with httpx.Client(
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            response = client.post(endpoint, headers=headers, json=payload)
    except httpx.TimeoutException as exc:
        raise SearchProviderError(f"O {provider} demorou demais para responder.") from exc
    except httpx.RequestError as exc:
        raise SearchProviderError(
            f"Não foi possível conectar ao serviço {provider}."
        ) from exc

    if 300 <= response.status_code < 400:
        raise SearchProviderError(f"O {provider} retornou redirecionamento inesperado.")
    if response.status_code in (401, 403):
        raise SearchProviderError(
            f"O {provider} recusou a autenticação. Verifique a chave API."
        )
    if response.status_code in (402, 429, 432):
        raise SearchQuotaExhausted(
            f"Limite de utilização do {provider} atingido (HTTP {response.status_code})."
        )
    if response.status_code >= 500:
        raise SearchProviderError(
            f"O serviço {provider} está temporariamente indisponível."
        )
    if response.status_code >= 400:
        raise SearchProviderError(f"O {provider} retornou erro HTTP {response.status_code}.")

    try:
        data = response.json()
    except ValueError as exc:
        raise SearchProviderError(f"O {provider} retornou JSON inválido.") from exc
    if not isinstance(data, dict):
        raise SearchProviderError(f"Formato de resposta inválido do {provider}.")
    return data


def normalize_search_url(url: str) -> str:
    """Valida e normaliza uma URL HTTPS encontrada na pesquisa."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("URL de pesquisa inválida.")
    url = url.strip()
    if len(url) > MAX_URL_LENGTH:
        raise ValueError("URL de pesquisa muito longa.")
    if any(ord(char) <= 32 or ord(char) == 127 for char in url):
        raise ValueError("A URL contém caracteres inválidos.")
    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
    except ValueError as exc:
        raise ValueError("Formato de URL inválido.") from exc
    if parsed.scheme.lower() != "https":
        raise ValueError("Somente URLs HTTPS são permitidas.")
    if not hostname:
        raise ValueError("A URL precisa possuir um domínio.")
    if parsed.username or parsed.password:
        raise ValueError("A URL não pode conter credenciais.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Porta inválida na URL.") from exc
    if port not in (None, 443):
        raise ValueError("Somente a porta HTTPS padrão é permitida.")

    host = hostname.lower().rstrip(".")
    if not host or host == "localhost" or host.endswith(".localhost"):
        raise ValueError("Domínio local não permitido.")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None:
        if not address.is_global:
            raise ValueError("Endereço IP não público.")
        host = address.compressed
    else:
        try:
            ascii_host = host.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise ValueError("Domínio inválido na URL.") from exc
        if len(ascii_host) > 253:
            raise ValueError("Domínio muito longo.")
        labels = ascii_host.split(".")
        if any(
            not label
            or len(label) > 63
            or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", label)
            for label in labels
        ):
            raise ValueError("Domínio inválido na URL.")
        host = ascii_host

    query_parameters = []
    for key, value in parse_qsl(parsed.query, keep_blank_values=True):
        normalized_key = key.lower()
        if normalized_key.startswith("utm_") or normalized_key in TRACKING_PARAMETERS:
            continue
        query_parameters.append((key, value))
    normalized_query = urlencode(query_parameters)
    netloc = f"[{host}]" if ":" in host else host
    return urlunsplit(("https", netloc, parsed.path or "/", normalized_query, ""))


@dataclass(frozen=True)
class SearchResult:
    """Resultado encontrado por um provedor de pesquisa."""
    title: str
    url: str
    snippet: str = ""
    provider: str = ""

    def __post_init__(self):
        if not isinstance(self.title, str):
            raise ValueError("O título precisa ser um texto.")
        if not isinstance(self.snippet, str):
            raise ValueError("A descrição precisa ser um texto.")
        if not isinstance(self.provider, str):
            raise ValueError("O provedor precisa ser um texto.")
        title = self.title.strip()
        snippet = self.snippet.strip()
        provider = self.provider.strip()
        if not title:
            raise ValueError("O resultado precisa possuir um título.")
        if len(title) > MAX_TITLE_LENGTH:
            raise ValueError("Título do resultado muito longo.")
        if len(snippet) > MAX_SNIPPET_LENGTH:
            raise ValueError("Descrição do resultado muito longa.")
        object.__setattr__(self, "title", title)
        object.__setattr__(self, "snippet", snippet)
        object.__setattr__(self, "provider", provider)
        object.__setattr__(self, "url", normalize_search_url(self.url))


class SearchProvider(Protocol):
    name: str

    def search(self, query: str, *, limit: int) -> Sequence[SearchResult]:
        ...


class TavilySearchProvider:
    """Tavily com teto opcional por execução."""
    name = "tavily"

    def __init__(self, api_key: str | None = None, max_calls: int | None = None):
        self.api_key = (api_key if api_key is not None else os.getenv("TAVILY_API_KEY", "")).strip()
        self.max_calls = _validated_max_calls(max_calls, TAVILY_MAX_CALLS_ENV)
        self.calls_made = 0

    def search(self, query: str, *, limit: int) -> Sequence[SearchResult]:
        query = _validate_query_and_limit(query, limit, TAVILY_MAX_RESULTS)
        if not self.api_key:
            raise SearchProviderError("A chave TAVILY_API_KEY não foi configurada.")
        if self.max_calls is not None and self.calls_made >= self.max_calls:
            raise SearchQuotaExhausted("Teto de chamadas Tavily desta execução atingido.")
        payload = {
            "query": query,
            "search_depth": "basic",
            "topic": "general",
            "max_results": limit,
            "include_answer": False,
            "include_raw_content": False,
        }
        self.calls_made += 1
        data = _post_json(
            TAVILY_ENDPOINT,
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            payload=payload,
            provider="Tavily",
            timeout=TAVILY_TIMEOUT,
        )
        raw_results = data.get("results")
        if not isinstance(raw_results, list):
            raise SearchProviderError("A resposta do Tavily não contém uma lista de resultados.")
        return _parse_results(raw_results, provider=self.name, limit=limit, snippet_fields=("content", "description", "snippet"))


class ExaSearchProvider:
    """Exa Search usando o tipo Lite para reduzir o consumo de créditos."""
    name = "exa"

    def __init__(self, api_key: str | None = None, max_calls: int | None = None):
        self.api_key = (api_key if api_key is not None else os.getenv("EXA_API_KEY", "")).strip()
        self.max_calls = _validated_max_calls(
            max_calls, EXA_MAX_CALLS_ENV, DEFAULT_FALLBACK_MAX_CALLS
        )
        self.calls_made = 0

    def search(self, query: str, *, limit: int) -> Sequence[SearchResult]:
        query = _validate_query_and_limit(query, limit, MAX_RESULTS)
        if not self.api_key:
            raise SearchProviderError("A chave EXA_API_KEY não foi configurada.")
        if self.calls_made >= self.max_calls:
            raise SearchQuotaExhausted("Teto de chamadas Exa desta execução atingido.")
        self.calls_made += 1
        data = _post_json(
            EXA_ENDPOINT,
            headers={"x-api-key": self.api_key, "Content-Type": "application/json"},
            payload={
                "query": query,
                "type": "lite",
                "numResults": limit,
                "contents": {"highlights": True},
            },
            provider="Exa",
        )
        raw_results = data.get("results")
        if not isinstance(raw_results, list):
            raise SearchProviderError("A resposta do Exa não contém uma lista de resultados.")
        return _parse_results(raw_results, provider=self.name, limit=limit, snippet_fields=("highlights", "text", "summary", "snippet"))


class FirecrawlSearchProvider:
    """Firecrawl Search API v2, consultando apenas resultados web."""
    name = "firecrawl"

    def __init__(self, api_key: str | None = None, max_calls: int | None = None):
        self.api_key = (api_key if api_key is not None else os.getenv("FIRECRAWL_API_KEY", "")).strip()
        self.max_calls = _validated_max_calls(
            max_calls, FIRECRAWL_MAX_CALLS_ENV, DEFAULT_FALLBACK_MAX_CALLS
        )
        self.calls_made = 0

    def search(self, query: str, *, limit: int) -> Sequence[SearchResult]:
        query = _validate_query_and_limit(query, limit, MAX_RESULTS)
        if not self.api_key:
            raise SearchProviderError("A chave FIRECRAWL_API_KEY não foi configurada.")
        if self.calls_made >= self.max_calls:
            raise SearchQuotaExhausted("Teto de chamadas Firecrawl desta execução atingido.")
        self.calls_made += 1
        data = _post_json(
            FIRECRAWL_ENDPOINT,
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            payload={"query": query, "limit": min(limit, FIRECRAWL_MAX_RESULTS), "sources": [{"type": "web"}]},
            provider="Firecrawl",
        )
        raw_data = data.get("data", data)
        if isinstance(raw_data, dict):
            raw_results = raw_data.get("web") or raw_data.get("results") or []
        elif isinstance(raw_data, list):
            raw_results = raw_data
        else:
            raw_results = []
        if not isinstance(raw_results, list):
            raise SearchProviderError("A resposta do Firecrawl contém resultados em formato inválido.")
        return _parse_results(raw_results, provider=self.name, limit=min(limit, FIRECRAWL_MAX_RESULTS), snippet_fields=("description", "markdown", "content", "snippet", "text"))


def _parse_results(raw_results, *, provider: str, limit: int, snippet_fields):
    results = []
    for item in raw_results:
        if not isinstance(item, dict):
            continue
        title = item.get("title")
        url = item.get("url") or item.get("link")
        if not isinstance(title, str) or not isinstance(url, str):
            continue
        snippet = ""
        for field in snippet_fields:
            value = item.get(field)
            if isinstance(value, list):
                value = " ".join(str(part) for part in value if isinstance(part, str))
            if isinstance(value, str) and value.strip():
                snippet = value.strip()
                break
        try:
            result = SearchResult(
                title=title,
                url=url,
                snippet=snippet[:MAX_SNIPPET_LENGTH],
                provider=provider,
            )
        except ValueError:
            continue
        results.append(result)
        if len(results) >= limit:
            break
    return results


class SearchEngine:
    """Coordena provedores em ordem, faz fallback e remove URLs duplicadas.

    Quando Tavily é fornecido, Exa e Firecrawl são anexados automaticamente
    apenas se as respectivas chaves estiverem configuradas no ambiente.
    Provedores que esgotam a cota ficam desativados até o fim desta instância.
    """

    def __init__(
        self,
        providers: Sequence[SearchProvider],
        *,
        fallback_max_calls: int | None = None,
    ):
        if fallback_max_calls is not None and (
            isinstance(fallback_max_calls, bool)
            or not isinstance(fallback_max_calls, int)
            or fallback_max_calls < 1
        ):
            raise ValueError("fallback_max_calls deve ser um inteiro positivo.")
        configured = list(providers)
        names = {getattr(provider, "name", "") for provider in configured}
        tavily_is_present = any(isinstance(provider, TavilySearchProvider) for provider in configured)
        if tavily_is_present:
            if os.getenv("EXA_API_KEY", "").strip() and "exa" not in names:
                configured.append(ExaSearchProvider(max_calls=fallback_max_calls))
            if os.getenv("FIRECRAWL_API_KEY", "").strip() and "firecrawl" not in names:
                configured.append(FirecrawlSearchProvider(max_calls=fallback_max_calls))
        self.providers = tuple(configured)
        self._quota_exhausted: set[str] = set()

    @property
    def provider_usage(self) -> dict:
        return {
            provider.name: {
                "calls_made": getattr(provider, "calls_made", 0),
                "max_calls": getattr(provider, "max_calls", None),
                "quota_exhausted": provider.name in self._quota_exhausted,
            }
            for provider in self.providers
        }

    def search(self, query: str, limit: int = 10) -> list[SearchResult]:
        if not isinstance(query, str):
            raise ValueError("A pesquisa precisa ser um texto.")
        query = " ".join(query.split())
        if len(query) < 3:
            raise ValueError("A pesquisa precisa ter pelo menos 3 caracteres.")
        if len(query) > MAX_QUERY_LENGTH:
            raise ValueError("A pesquisa ultrapassou o limite permitido.")
        if not isinstance(limit, int) or isinstance(limit, bool):
            raise ValueError("O limite de resultados precisa ser inteiro.")
        if not 1 <= limit <= MAX_RESULTS:
            raise ValueError(f"O limite deve estar entre 1 e {MAX_RESULTS}.")
        if not self.providers:
            raise RuntimeError("Nenhum provedor de pesquisa foi configurado.")

        available = [p for p in self.providers if p.name not in self._quota_exhausted]
        if not available:
            raise SearchProvidersUnavailable(["todas as cotas por execução já foram esgotadas"])

        results = []
        seen_urls = set()
        successful_providers = 0
        errors = []

        for provider in available:
            remaining = limit - len(results)
            if remaining <= 0:
                break
            try:
                provider_results = provider.search(
                    query,
                    limit=min(remaining, TAVILY_MAX_RESULTS),
                )
            except SearchQuotaExhausted as exc:
                self._quota_exhausted.add(provider.name)
                errors.append(f"{provider.name}: {exc}")
                continue
            except SearchProviderError as exc:
                errors.append(f"{provider.name}: {exc}")
                continue

            successful_providers += 1
            for result in provider_results:
                if not isinstance(result, SearchResult):
                    raise TypeError("O provedor retornou um resultado inválido.")
                if result.url in seen_urls:
                    continue
                seen_urls.add(result.url)
                if not result.provider:
                    result = SearchResult(
                        title=result.title,
                        url=result.url,
                        snippet=result.snippet,
                        provider=provider.name,
                    )
                results.append(result)
                if len(results) >= limit:
                    break

        if successful_providers == 0:
            raise SearchProvidersUnavailable(errors)
        return results


def build_company_queries(company_name: str) -> list[str]:
    """Gera quatro consultas para carreiras corporativas e ATS conhecidos."""
    if not isinstance(company_name, str):
        raise ValueError("O nome da empresa precisa ser um texto.")
    company_name = " ".join(company_name.split())
    if len(company_name) < 2:
        raise ValueError("Informe um nome de empresa válido.")
    if len(company_name) > 150:
        raise ValueError("Nome de empresa muito longo.")
    return [
        f'"{company_name}" trabalhe conosco site oficial carreiras',
        f'"{company_name}" carreiras vagas Greenhouse Lever Ashby Gupy',
        f'"{company_name}" oportunidades de emprego SmartRecruiters Workday Jobvite',
        f'"{company_name}" página oficial de carreiras Workable Teamtailor Recruitee iCIMS',
    ]
