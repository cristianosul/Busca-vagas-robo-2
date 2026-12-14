"""Construção e fallback econômico dos buscadores do Robô 2."""

import os
from collections.abc import Sequence

from app.search_engine import (
    DEFAULT_FALLBACK_MAX_CALLS,
    MAX_QUERY_LENGTH,
    MAX_RESULTS,
    TAVILY_MAX_RESULTS,
    ExaSearchProvider,
    FirecrawlSearchProvider,
    SearchEngine,
    SearchProviderError,
    SearchProvidersUnavailable,
    SearchQuotaExhausted,
    SearchResult,
    TavilySearchProvider,
)


class FallbackSearchEngine(SearchEngine):
    """Usa um único provedor por consulta e só avança se necessário."""

    def __init__(self, providers):
        super().__init__(providers)
        self._disabled_providers: dict[str, str] = {}

    @property
    def provider_usage(self) -> dict:
        usage = super().provider_usage
        for name, reason in self._disabled_providers.items():
            if name in usage:
                usage[name]["disabled"] = True
                usage[name]["disabled_reason"] = reason
        return usage

    def search(self, query: str, limit: int = 10) -> list[SearchResult]:
        if not isinstance(query, str):
            raise ValueError("A pesquisa precisa ser um texto.")
        query = " ".join(query.split())
        if not 3 <= len(query) <= MAX_QUERY_LENGTH:
            raise ValueError("Texto de pesquisa fora do limite permitido.")
        if (
            not isinstance(limit, int)
            or isinstance(limit, bool)
            or not 1 <= limit <= MAX_RESULTS
        ):
            raise ValueError(f"O limite deve estar entre 1 e {MAX_RESULTS}.")
        if not self.providers:
            raise RuntimeError("Nenhum provedor de pesquisa foi configurado.")

        errors = []
        had_successful_empty_response = False
        available = [
            provider for provider in self.providers
            if provider.name not in self._quota_exhausted
            and provider.name not in self._disabled_providers
        ]
        if not available:
            raise SearchProvidersUnavailable(
                [f"{name}: {reason}" for name, reason in self._disabled_providers.items()]
                + [f"{name}: cota por execução esgotada" for name in sorted(self._quota_exhausted)]
            )

        # Fallback: se um serviço entrega resultados, os seguintes não são
        # chamados. Isso evita consumir créditos em chamadas redundantes.
        for provider in available:
            try:
                raw_results = provider.search(
                    query,
                    limit=min(limit, TAVILY_MAX_RESULTS),
                )
            except SearchQuotaExhausted as exc:
                self._quota_exhausted.add(provider.name)
                errors.append(f"{provider.name}: {exc}")
                continue
            except SearchProviderError as exc:
                message = str(exc)
                errors.append(f"{provider.name}: {message}")
                if "autenticação" in message.casefold() or "chave api" in message.casefold():
                    self._disabled_providers[provider.name] = message
                continue

            if not isinstance(raw_results, Sequence):
                raise TypeError("O provedor retornou resultados em formato inválido.")

            results = []
            seen_urls = set()
            for result in raw_results:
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

            if results:
                return results
            had_successful_empty_response = True

        if had_successful_empty_response:
            return []
        raise SearchProvidersUnavailable(errors)


def build_configured_search_engine(*, max_calls_per_provider: int | None = None):
    """Monta os provedores disponíveis na ordem Tavily, Exa e Firecrawl."""
    if max_calls_per_provider is None:
        max_calls_per_provider = DEFAULT_FALLBACK_MAX_CALLS
    if (
        isinstance(max_calls_per_provider, bool)
        or not isinstance(max_calls_per_provider, int)
        or max_calls_per_provider < 1
    ):
        raise ValueError("max_calls_per_provider deve ser um inteiro positivo.")

    providers = []
    if os.getenv("TAVILY_API_KEY", "").strip():
        providers.append(TavilySearchProvider(max_calls=max_calls_per_provider))
    if os.getenv("EXA_API_KEY", "").strip():
        providers.append(ExaSearchProvider(max_calls=max_calls_per_provider))
    if os.getenv("FIRECRAWL_API_KEY", "").strip():
        providers.append(FirecrawlSearchProvider(max_calls=max_calls_per_provider))

    if not providers:
        raise SearchProvidersUnavailable(
            ["configure ao menos uma chave Tavily, Exa ou Firecrawl"]
        )
    return FallbackSearchEngine(providers)
