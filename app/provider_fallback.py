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
    """Usa fallback entre provedores sob um teto global compartilhado."""

    def __init__(self, providers, *, max_total_calls: int | None = None):
        if max_total_calls is not None and (
            isinstance(max_total_calls, bool)
            or not isinstance(max_total_calls, int)
            or max_total_calls < 1
        ):
            raise ValueError("max_total_calls deve ser um inteiro positivo.")
        super().__init__(providers)
        self.max_total_calls = max_total_calls
        self._total_calls_made = 0
        self._disabled_providers: dict[str, str] = {}

    @property
    def provider_usage(self) -> dict:
        usage = super().provider_usage
        for name, reason in self._disabled_providers.items():
            if name in usage:
                usage[name]["disabled"] = True
                usage[name]["disabled_reason"] = reason
        return usage

    @property
    def global_usage(self) -> dict:
        remaining = None
        exhausted = False
        if self.max_total_calls is not None:
            remaining = max(0, self.max_total_calls - self._total_calls_made)
            exhausted = remaining == 0
        return {
            "calls_made": self._total_calls_made,
            "max_calls": self.max_total_calls,
            "remaining": remaining,
            "exhausted": exhausted,
        }

    def _record_provider_call(self, provider, calls_before) -> None:
        """Conta chamadas efetuadas pelo provider, inclusive quando há erro HTTP."""
        calls_after = getattr(provider, "calls_made", None)
        if (
            isinstance(calls_before, int)
            and not isinstance(calls_before, bool)
            and isinstance(calls_after, int)
            and not isinstance(calls_after, bool)
        ):
            self._total_calls_made += max(0, calls_after - calls_before)
        else:
            # Provedores sem contador próprio são contabilizados de forma
            # conservadora: cada chamada ao método search consome uma unidade.
            self._total_calls_made += 1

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
        global_budget_blocked = False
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

        for provider in available:
            if (
                self.max_total_calls is not None
                and self._total_calls_made >= self.max_total_calls
            ):
                global_budget_blocked = True
                errors.append(
                    "limite global de chamadas dos provedores atingido "
                    f"({self.max_total_calls})"
                )
                break

            calls_before = getattr(provider, "calls_made", None)
            try:
                raw_results = provider.search(
                    query,
                    limit=min(limit, TAVILY_MAX_RESULTS),
                )
            except SearchQuotaExhausted as exc:
                self._record_provider_call(provider, calls_before)
                self._quota_exhausted.add(provider.name)
                errors.append(f"{provider.name}: {exc}")
                continue
            except SearchProviderError as exc:
                self._record_provider_call(provider, calls_before)
                message = str(exc)
                errors.append(f"{provider.name}: {message}")
                if "autenticação" in message.casefold() or "chave api" in message.casefold():
                    self._disabled_providers[provider.name] = message
                continue
            except Exception:
                self._record_provider_call(provider, calls_before)
                raise
            else:
                self._record_provider_call(provider, calls_before)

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

        if had_successful_empty_response and not global_budget_blocked:
            return []
        if global_budget_blocked:
            errors.append("a busca foi interrompida para respeitar o teto global")
        raise SearchProvidersUnavailable(errors)


def build_configured_search_engine(
    *,
    max_calls_per_provider: int | None = None,
    max_total_calls: int | None = None,
):
    """Monta Tavily → Exa → Firecrawl com limites individuais e globais opcionais."""
    if max_calls_per_provider is None:
        max_calls_per_provider = DEFAULT_FALLBACK_MAX_CALLS
    if (
        isinstance(max_calls_per_provider, bool)
        or not isinstance(max_calls_per_provider, int)
        or max_calls_per_provider < 1
    ):
        raise ValueError("max_calls_per_provider deve ser um inteiro positivo.")
    if max_total_calls is not None and (
        isinstance(max_total_calls, bool)
        or not isinstance(max_total_calls, int)
        or max_total_calls < 1
    ):
        raise ValueError("max_total_calls deve ser um inteiro positivo.")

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
    return FallbackSearchEngine(providers, max_total_calls=max_total_calls)
