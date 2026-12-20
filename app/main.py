
import logging
import os
import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Query, Header

from app.models import (
    CandidateIn,
    SourceCreate,
    SourceStatusUpdate,
)
from app.repository import (
    init_db,
    connect,
    execute,
    save_candidate,
    list_candidates,
    save_source,
    get_source_record,
    list_sources,
    update_source_status,
    list_discovery_results,
    list_official_vacancy_listings,
)
from app.search_engine import (
    SearchEngine,
    SearchProviderError,
    TavilySearchProvider,
)
from app.municipality_scheduler import (
    init_municipality_scheduler,
    get_current_batch,
    get_national_progress,
    get_batch_progress,
    list_batch_municipalities,
    register_municipality_batch,
)
from app.national_discovery import (
    MunicipalityCatalogError,
    MAX_MUNICIPALITIES_PER_BATCH,
    NationalDiscoveryCoordinator,
    discover_career_pages,
    load_brazilian_municipalities,
    municipality_batch_count,
)


logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("busca-vagas-robo-2")


def require_source_admin(token: str | None):
    """Protege o gerenciamento administrativo."""

    expected_token = os.getenv("SOURCE_ADMIN_TOKEN", "").strip()

    if not expected_token:
        raise HTTPException(
            status_code=503,
            detail="Gerenciamento administrativo não configurado.",
        )

    if not token or not secrets.compare_digest(token, expected_token):
        raise HTTPException(
            status_code=401,
            detail="Token administrativo inválido.",
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Inicializando Busca Vagas — Robô 2")

    try:
        init_db()
        logger.info("Banco de dados inicializado com sucesso")

        init_municipality_scheduler()
        logger.info("Agendador municipal inicializado com sucesso")

    except Exception:
        logger.exception("Falha ao inicializar o banco de dados ou agendador")
        raise

    yield

    logger.info("Encerrando Busca Vagas — Robô 2")


app = FastAPI(
    title="Busca Vagas — Robô 2",
    description=(
        "Pesquisador nacional independente. "
        "Recepção e triagem em ambiente separado."
    ),
    version="0.3.0",
    lifespan=lifespan,
)


@app.get("/health")
def health():
    """Verifica se o processo da API está ativo."""

    return {
        "status": "ok",
        "service": "busca-vagas-robo-2",
        "publishing_enabled": False,
    }


@app.get("/ready")
def readiness():
    """Verifica se a API consegue acessar o banco de dados."""

    conn = None

    try:
        conn = connect()
        execute(conn, "SELECT 1").fetchone()

        return {
            "status": "ready",
            "database": "ok",
            "publishing_enabled": False,
        }

    except Exception:
        logger.exception("Verificação de disponibilidade do banco falhou")

        raise HTTPException(
            status_code=503,
            detail={
                "status": "not_ready",
                "database": "unavailable",
            },
        )

    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                logger.exception(
                    "Erro ao fechar conexão da verificação de disponibilidade"
                )


@app.post("/api/candidates")
def create_candidate(
    candidate: CandidateIn,
    x_admin_token: str | None = Header(
        default=None,
        alias="X-Admin-Token",
    ),
):
    """Registra uma oportunidade sem permitir aprovação automática indevida."""

    require_source_admin(x_admin_token)

    try:
        return save_candidate(candidate)

    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    except Exception:
        logger.exception("Erro ao registrar oportunidade")

        raise HTTPException(
            status_code=500,
            detail="Não foi possível registrar a oportunidade.",
        )


@app.get("/api/candidates")
def get_candidates(
    status: str | None = Query(
        default=None,
        pattern="^(approved|review|rejected)$",
    ),
    limit: int = Query(default=50, ge=1, le=200),
    x_admin_token: str | None = Header(
        default=None,
        alias="X-Admin-Token",
    ),
):
    require_source_admin(x_admin_token)

    try:
        return list_candidates(
            status=status,
            limit=limit,
        )

    except Exception:
        logger.exception("Erro ao consultar oportunidades")

        raise HTTPException(
            status_code=500,
            detail="Não foi possível consultar as oportunidades.",
        )


@app.post("/api/discovery/search")
def discover_web_results(
    query: str = Query(
        ...,
        min_length=3,
        max_length=300,
    ),
    limit: int = Query(
        default=10,
        ge=1,
        le=20,
    ),
    x_admin_token: str | None = Header(
        default=None,
        alias="X-Admin-Token",
    ),
):
    """Pesquisa na web sem cadastrar ou publicar oportunidades."""

    require_source_admin(x_admin_token)

    normalized_query = " ".join(query.split())

    if len(normalized_query) < 3:
        raise HTTPException(
            status_code=422,
            detail="A consulta deve conter pelo menos 3 caracteres úteis.",
        )

    try:
        engine = SearchEngine(
            providers=[TavilySearchProvider()]
        )

        results = engine.search(
            query=normalized_query,
            limit=limit,
        )

        return {
            "query": normalized_query,
            "provider": "tavily",
            "total": len(results),
            "results": [
                {
                    "title": result.title,
                    "url": result.url,
                    "snippet": result.snippet,
                    "provider": result.provider,
                }
                for result in results
            ],
            "saved": False,
            "publishing_enabled": False,
        }

    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    except RuntimeError as exc:
        message = str(exc)

        if "TAVILY_API_KEY" in message:
            status_code = 503
        elif "Limite de utilização" in message:
            status_code = 429
        elif "temporariamente indisponível" in message:
            status_code = 503
        else:
            status_code = 502

        raise HTTPException(
            status_code=status_code,
            detail=message,
        ) from exc

    except Exception:
        logger.exception("Erro inesperado na pesquisa web")

        raise HTTPException(
            status_code=500,
            detail="Não foi possível realizar a pesquisa.",
        )


def _discovery_http_status(message: str) -> int:
    """Converte falhas conhecidas do provedor em status HTTP seguros."""

    if "TAVILY_API_KEY" in message:
        return 503
    if "Limite de utilização" in message:
        return 429
    if "temporariamente indisponível" in message:
        return 503
    return 502


@app.post("/api/discovery/national")
def discover_national_sources(
    categories: list[str] | None = Query(default=None),
    limit: int = Query(default=10, ge=1, le=20),
    include_geography: bool = Query(default=False),
    x_admin_token: str | None = Header(
        default=None,
        alias="X-Admin-Token",
    ),
):
    """Pesquisa categorias nacionais e, opcionalmente, regiões e UFs.

    A operação apenas descobre resultados: não cadastra fontes,
    não cria oportunidades e não publica vagas.
    """

    require_source_admin(x_admin_token)

    try:
        coordinator = NationalDiscoveryCoordinator(
            SearchEngine(providers=[TavilySearchProvider()])
        )
        report = coordinator.search_national(
            categories=categories,
            limit_per_query=limit,
            include_geography=include_geography,
        )

        return {
            "queries": list(report.queries),
            "total_queries": len(report.queries),
            "total_results": len(report.results),
            "total_matches": len(report.matches),
            "results": [
                {
                    "title": result.title,
                    "url": result.url,
                    "snippet": result.snippet,
                    "provider": result.provider,
                }
                for result in report.results
            ],
            "matches": [
                {
                    "category": match.category,
                    "query": match.query,
                    "normalized_url": match.normalized_url,
                    "municipality": match.municipality,
                    "state": match.state,
                    "title": match.result.title,
                    "url": match.result.url,
                    "snippet": match.result.snippet,
                    "provider": match.result.provider,
                }
                for match in report.matches
            ],
            "errors": [
                {"query": error.query, "message": error.message}
                for error in report.errors
            ],
            "saved": False,
            "publishing_enabled": False,
        }

    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    except SearchProviderError as exc:
        message = str(exc)
        raise HTTPException(
            status_code=_discovery_http_status(message),
            detail=message,
        ) from exc

    except Exception:
        logger.exception("Erro inesperado na descoberta nacional")
        raise HTTPException(
            status_code=500,
            detail="Não foi possível concluir a descoberta nacional.",
        )


@app.get("/admin/discoveries")
def get_saved_discoveries(
    municipality_code: str | None = Query(
        default=None,
        min_length=7,
        max_length=7,
        pattern=r"^\d{7}$",
    ),
    state: str | None = Query(
        default=None,
        min_length=2,
        max_length=2,
        pattern=r"^[A-Za-z]{2}$",
    ),
    category: str | None = Query(
        default=None,
        min_length=2,
        max_length=80,
    ),
    limit: int = Query(default=100, ge=1, le=200),
    x_admin_token: str | None = Header(
        default=None,
        alias="X-Admin-Token",
    ),
):
    """Lista descobertas brutas salvas, sem aprovar ou publicar oportunidades."""

    require_source_admin(x_admin_token)

    try:
        results = list_discovery_results(
            municipality_code=municipality_code,
            state=state,
            category=category,
            limit=limit,
        )
        return {
            "total": len(results),
            "filters": {
                "municipality_code": municipality_code,
                "state": state.upper() if state else None,
                "category": category,
                "limit": limit,
            },
            "results": results,
            "publishing_enabled": False,
        }

    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    except Exception:
        logger.exception("Erro ao consultar descobertas salvas")
        raise HTTPException(
            status_code=500,
            detail="Não foi possível consultar as descobertas salvas.",
        )


@app.get("/admin/official-vacancy-listings")
def get_official_vacancy_listings(
    state: str | None = Query(default=None, min_length=2, max_length=2, pattern=r"^[A-Za-z]{2}$"),
    municipality_name: str | None = Query(default=None, min_length=2, max_length=150),
    status: str | None = Query(default=None, pattern=r"^(review|stale)$"),
    limit: int = Query(default=100, ge=1, le=200),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
):
    """Consulta linhas extraídas de listas oficiais sem criar candidatas."""
    require_source_admin(x_admin_token)
    try:
        results = list_official_vacancy_listings(
            state=state,
            municipality_name=municipality_name,
            status=status,
            limit=limit,
        )
        return {
            "total": len(results),
            "filters": {
                "state": state.upper() if state else None,
                "municipality_name": municipality_name,
                "status": status,
                "limit": limit,
            },
            "results": results,
            "candidate_creation": False,
            "automatic_approval": False,
            "publishing_enabled": False,
        }
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception:
        logger.exception("Erro ao consultar linhas oficiais de vagas")
        raise HTTPException(
            status_code=500,
            detail="Não foi possível consultar as listas oficiais.",
        )


@app.post("/api/discovery/company")
def discover_company_sources(
    company_name: str = Query(..., min_length=2, max_length=150),
    limit: int = Query(default=10, ge=1, le=20),
    x_admin_token: str | None = Header(
        default=None,
        alias="X-Admin-Token",
    ),
):
    """Pesquisa páginas e oportunidades associadas a uma empresa."""

    require_source_admin(x_admin_token)

    try:
        coordinator = NationalDiscoveryCoordinator(
            SearchEngine(providers=[TavilySearchProvider()])
        )
        report = coordinator.search_company(
            company_name=company_name,
            limit_per_query=limit,
        )
        return {
            "company_name": " ".join(company_name.split()),
            "queries": list(report.queries),
            "total_results": len(report.results),
            "results": [
                {
                    "title": result.title,
                    "url": result.url,
                    "snippet": result.snippet,
                    "provider": result.provider,
                }
                for result in report.results
            ],
            "matches": [
                {
                    "category": match.category,
                    "query": match.query,
                    "normalized_url": match.normalized_url,
                    "title": match.result.title,
                    "url": match.result.url,
                    "snippet": match.result.snippet,
                    "provider": match.result.provider,
                }
                for match in report.matches
            ],
            "errors": [
                {"query": error.query, "message": error.message}
                for error in report.errors
            ],
            "saved": False,
            "publishing_enabled": False,
        }

    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    except SearchProviderError as exc:
        message = str(exc)
        raise HTTPException(
            status_code=_discovery_http_status(message),
            detail=message,
        ) from exc

    except Exception:
        logger.exception("Erro inesperado na pesquisa de empresa")
        raise HTTPException(
            status_code=500,
            detail="Não foi possível pesquisar a empresa.",
        )


@app.post("/api/discovery/company/career-pages")
def inspect_company_career_pages(
    company_name: str = Query(..., min_length=2, max_length=150),
    official_site_url: str = Query(..., min_length=9, max_length=2048),
    x_admin_token: str | None = Header(
        default=None,
        alias="X-Admin-Token",
    ),
):
    """Inspeciona somente o site oficial informado para localizar carreiras."""

    require_source_admin(x_admin_token)

    try:
        candidates = discover_career_pages(
            company_name=company_name,
            official_site_url=official_site_url,
        )
        return {
            "company_name": company_name.strip(),
            "official_site_url": official_site_url,
            "total": len(candidates),
            "career_pages": [
                {
                    "company_name": candidate.company_name,
                    "page_url": candidate.page_url,
                    "link_text": candidate.link_text,
                }
                for candidate in candidates
            ],
            "saved": False,
            "publishing_enabled": False,
        }

    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc

    except Exception:
        logger.exception("Erro inesperado ao inspecionar site de empresa")
        raise HTTPException(
            status_code=502,
            detail="Não foi possível inspecionar o site informado.",
        )


@app.get("/admin/municipalities/progress")
def national_municipality_progress(
    x_admin_token: str | None = Header(
        default=None,
        alias="X-Admin-Token",
    ),
):
    # Consulta o progresso real nacional e o próximo lote a processar.
    require_source_admin(x_admin_token)
    try:
        return get_national_progress()
    except Exception:
        logger.exception("Erro ao consultar progresso nacional municipal")
        raise HTTPException(
            status_code=500,
            detail="Não foi possível consultar o progresso nacional.",
        )


@app.get("/admin/municipalities/batches/current")
def current_municipality_batch(
    x_admin_token: str | None = Header(
        default=None,
        alias="X-Admin-Token",
    ),
):
    """Consulta o lote municipal atualmente registrado."""

    require_source_admin(x_admin_token)

    try:
        return {
            "current_batch": get_current_batch(),
        }

    except Exception:
        logger.exception("Erro ao consultar lote municipal atual")

        raise HTTPException(
            status_code=500,
            detail="Não foi possível consultar o lote atual.",
        )


@app.get("/admin/municipalities/batches/{batch_index}/progress")
def municipality_batch_progress(
    batch_index: int,
    x_admin_token: str | None = Header(
        default=None,
        alias="X-Admin-Token",
    ),
):
    """Consulta o progresso de um lote municipal."""

    require_source_admin(x_admin_token)

    try:
        return get_batch_progress(batch_index)

    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    except Exception:
        logger.exception("Erro ao consultar progresso municipal")

        raise HTTPException(
            status_code=500,
            detail="Não foi possível consultar o progresso do lote.",
        )


@app.get("/admin/municipalities/batches/{batch_index}")
def get_municipality_batch(
    batch_index: int,
    status: str | None = Query(
        default=None,
        pattern="^(pending|running|completed|failed)$",
    ),
    x_admin_token: str | None = Header(
        default=None,
        alias="X-Admin-Token",
    ),
):
    """Lista os municípios registrados em um lote."""

    require_source_admin(x_admin_token)

    try:
        municipalities = list_batch_municipalities(
            batch_index=batch_index,
            status=status,
        )

        return {
            "batch_index": batch_index,
            "status_filter": status,
            "total": len(municipalities),
            "municipalities": municipalities,
        }

    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    except Exception:
        logger.exception("Erro ao listar municípios do lote")

        raise HTTPException(
            status_code=500,
            detail="Não foi possível listar os municípios.",
        )


@app.post("/admin/municipalities/batches/{batch_index}/register")
def register_municipality_batch_endpoint(
    batch_index: int,
    x_admin_token: str | None = Header(
        default=None,
        alias="X-Admin-Token",
    ),
):
    """Registra no banco os municípios do lote solicitado."""

    require_source_admin(x_admin_token)

    if (
        isinstance(batch_index, bool)
        or batch_index < 0
    ):
        raise HTTPException(
            status_code=422,
            detail="O índice do lote deve ser não negativo.",
        )

    try:
        total_batches = municipality_batch_count()

        if batch_index >= total_batches:
            raise HTTPException(
                status_code=404,
                detail="Lote municipal fora do intervalo disponível.",
            )

        municipalities = load_brazilian_municipalities()

        start = batch_index * MAX_MUNICIPALITIES_PER_BATCH
        end = start + MAX_MUNICIPALITIES_PER_BATCH

        selected_batch = municipalities[start:end]

        if not selected_batch:
            raise HTTPException(
                status_code=404,
                detail="Nenhum município encontrado para esse lote.",
            )

        progress = register_municipality_batch(
            batch_index=batch_index,
            municipalities=selected_batch,
        )

        return {
            "message": "Lote municipal registrado com sucesso.",
            "batch_index": batch_index,
            "municipalities_in_catalog": len(selected_batch),
            "progress": progress,
            "research_started": False,
            "publishing_enabled": False,
        }

    except HTTPException:
        raise

    except MunicipalityCatalogError as exc:
        logger.exception("Erro ao consultar catálogo municipal do IBGE")

        raise HTTPException(
            status_code=503,
            detail=str(exc),
        ) from exc

    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail=str(exc),
        ) from exc

    except Exception:
        logger.exception("Erro ao registrar lote municipal")

        raise HTTPException(
            status_code=500,
            detail="Não foi possível registrar o lote municipal.",
        )


@app.post("/api/sources", status_code=201)
def create_source(
    source: SourceCreate,
    x_admin_token: str | None = Header(
        default=None,
        alias="X-Admin-Token",
    ),
):
    require_source_admin(x_admin_token)

    if source.enabled:
        raise HTTPException(
            status_code=403,
            detail=(
                "Uma nova fonte deve ser cadastrada desativada. "
                "A ativação depende de um processo interno de verificação."
            ),
        )

    try:
        return save_source(source)

    except ValueError as exc:
        raise HTTPException(
            status_code=409,
            detail=str(exc),
        ) from exc

    except Exception:
        logger.exception("Erro ao cadastrar fonte")

        raise HTTPException(
            status_code=500,
            detail="Não foi possível cadastrar a fonte.",
        )


@app.get("/api/sources")
def get_sources(
    enabled_only: bool = False,
    limit: int = Query(default=100, ge=1, le=500),
    x_admin_token: str | None = Header(
        default=None,
        alias="X-Admin-Token",
    ),
):
    require_source_admin(x_admin_token)

    try:
        return list_sources(
            enabled_only=enabled_only,
            limit=limit,
        )

    except Exception:
        logger.exception("Erro ao consultar fontes")

        raise HTTPException(
            status_code=500,
            detail="Não foi possível consultar as fontes.",
        )


@app.get("/api/sources/{source_id}")
def get_source(
    source_id: str,
    x_admin_token: str | None = Header(
        default=None,
        alias="X-Admin-Token",
    ),
):
    require_source_admin(x_admin_token)

    try:
        source = get_source_record(source_id)

        if not source:
            raise HTTPException(
                status_code=404,
                detail="Fonte não encontrada.",
            )

        return source

    except HTTPException:
        raise

    except Exception:
        logger.exception("Erro ao consultar fonte")

        raise HTTPException(
            status_code=500,
            detail="Não foi possível consultar a fonte.",
        )


@app.patch("/api/sources/{source_id}")
def change_source_status(
    source_id: str,
    update: SourceStatusUpdate,
    x_admin_token: str | None = Header(
        default=None,
        alias="X-Admin-Token",
    ),
):
    require_source_admin(x_admin_token)

    try:
        if update.enabled:
            source = get_source_record(source_id)

            if not source:
                raise HTTPException(
                    status_code=404,
                    detail="Fonte não encontrada.",
                )

            raise HTTPException(
                status_code=403,
                detail=(
                    "A ativação direta de fontes está bloqueada. "
                    "É necessária uma verificação interna antes da ativação."
                ),
            )

        source = update_source_status(
            source_id,
            update.enabled,
        )

        if not source:
            raise HTTPException(
                status_code=404,
                detail="Fonte não encontrada.",
            )

        return source

    except HTTPException:
        raise

    except Exception:
        logger.exception("Erro ao atualizar fonte")

        raise HTTPException(
            status_code=500,
            detail="Não foi possível atualizar a fonte.",
        )


@app.get("/")
def root():
    return {
        "name": "Busca Vagas — Robô 2",
        "stage": "estrutura de triagem",
        "message": (
            "Pesquisa nacional e publicação externa "
            "ainda desativadas."
        ),
        "publishing_enabled": False,
    }
    
