Busca Vagas — Robô 2
Pesquisador nacional independente de oportunidades e fontes de emprego no Brasil. O Robô 2 mantém banco de dados, credenciais, execução e armazenamento separados do Robô 1.
Estado do projeto
Recepção, persistência, deduplicação e triagem de descobertas: implementadas.
Descoberta nacional por categorias, regiões e unidades federativas: implementada.
Catálogo municipal oficial do IBGE (5.571 municípios) e divisão em lotes: implementados. Ter o catálogo não significa que todos os municípios já foram pesquisados.
Descoberta de páginas de carreira em domínios oficiais: implementada com validação HTTPS, DNS/IP público, limites de resposta e proteção contra redirecionamentos inseguros.
Pesquisa de conteúdo público indexado do Facebook: fonte complementar. Não acessa grupos privados, áreas autenticadas nem conteúdo protegido por login.
Extração de páginas: worker manual, limitado e separado da API.
Conversão de extrações em candidatas: worker manual de triagem; não confirma automaticamente os cinco critérios.
Pesquisa municipal contínua/agendada: não ativada.
Publicação no site Busca Vagas: desativada.
Integração com o Robô 1: não realizada.
Estrutura principal
app/
├── main.py
├── models.py
├── repository.py
├── scoring.py
├── search_engine.py
├── company_discovery.py
├── national_discovery.py
├── discovery_quality.py
├── municipality_scheduler.py
├── municipality_worker.py
├── job_page_fetcher.py
├── job_extraction.py
├── extraction_worker.py
├── candidate_verifier.py
└── candidate_triage_worker.py

tests/
├── test_national_discovery.py
├── test_discovery_api.py
├── test_company_discovery.py
├── test_municipality_scheduler.py
├── test_discovery_quality.py
├── test_extraction_worker.py
└── test_candidate_triage_worker.py
Instalação local
python -m venv .venv
Linux/macOS:
source .venv/bin/activate
Windows:
.venv\Scripts\activate
Instale as dependências e inicie a API:
pip install -r requirements.txt
uvicorn app.main:app --reload
Documentação interativa: http://127.0.0.1:8000/docs.
Configuração
Variáveis de ambiente:
DATABASE_URL: conexão PostgreSQL/Neon do Robô 2. Se vazia, o repositório usa SQLite local.
SOURCE_ADMIN_TOKEN: token obrigatório para endpoints administrativos e de descoberta.
TAVILY_API_KEY: chave do provedor de pesquisa web.
PUBLISHING_ENABLED: manter false; a publicação automática não faz parte desta etapa.
Não coloque chaves no código, no repositório, em issues ou em logs públicos. Envie o token administrativo pelo cabeçalho X-Admin-Token.
Endpoints de descoberta
Todos os endpoints abaixo exigem X-Admin-Token.
Pesquisa nacional
POST /api/discovery/national
Parâmetros:
categories: categoria repetível e opcional. Valores aceitos: companies, agencies, temporary_work, headhunters, ats, regional_public_sources, social_media_jobs.
limit: resultados por consulta, de 1 a 20; padrão 10.
include_geography: quando true, acrescenta consultas para as cinco regiões e 27 UFs; padrão false.
Exemplo:
POST /api/discovery/national?categories=companies&categories=ats&include_geography=true&limit=5
A resposta separa results (URLs únicas) de matches (cada ocorrência com categoria, consulta e localização), preservando a rastreabilidade. Falhas parciais aparecem em errors.
A categoria social_media_jobs pesquisa conteúdo público do Facebook indexado pelo provedor. Não representa acesso integral ao Facebook nem a grupos fechados.
Pesquisa por empresa
POST /api/discovery/company?company_name=Nome%20da%20Empresa&limit=10
Localiza páginas de carreira e oportunidades associadas à empresa. A pesquisa não cadastra automaticamente uma fonte.
Inspeção do site oficial
POST /api/discovery/company/career-pages?company_name=Nome%20da%20Empresa&official_site_url=https%3A%2F%2Fempresa.example
Inspeciona o endereço HTTPS informado e procura links de carreira dentro do domínio validado. Aplica validação DNS/IP público, limites de tempo e tamanho e controle de redirecionamentos. Não cadastra a fonte.
Pesquisa avulsa
POST /api/discovery/search?query=texto&limit=10
Executa uma consulta web individual sem persistência automática.
Consulta das descobertas municipais
GET /admin/discoveries?state=RS&category=social%3Afacebook&limit=100
Requer X-Admin-Token. Filtros opcionais: municipality_code (7 dígitos), state (sigla da UF), category e limit (1 a 200). Retorna descobertas brutas; não cria candidatas nem publica vagas.
Cobertura geográfica e scheduler municipal
O catálogo versionado em data/ibge/municipios.json contém os registros da Divisão Territorial Brasileira (DTB) 2025 do IBGE. O carregamento valida código municipal, nome, UF e campos territoriais, rejeita códigos repetidos e mantém o catálogo em cache durante a execução.
Os municípios são ordenados por UF, nome e código e divididos em lotes de até 60. O workflow manual Verificar catalogo nacional do IBGE verifica a quantidade de municípios e a presença das UFs; ele não atualiza automaticamente o arquivo versionado.
O scheduler registra e monitora lotes, mas não inicia pesquisa em segundo plano como efeito de uma requisição HTTP. O worker deve reivindicar um município por vez, renovar o heartbeat, concluir ou falhar com o lease_token e respeitar o limite de tentativas.
Execução limitada de exemplo:
python -m app.municipality_worker --batch-index 0 --max-municipalities 5
Cada município executado pelo worker unitário gera até duas chamadas de pesquisa: uma geral e uma complementar para conteúdo público indexado do Facebook (social:facebook). Dimensione lotes e frequência para controlar o consumo do provedor.
Filtro de extração e segurança
Antes de entrar na fila automática, cada descoberta passa por uma avaliação conservadora. Somente páginas HTTPS classificadas como vaga individual podem ser enfileiradas. São excluídos notícias, portais institucionais, agências, agregadores genéricos, grupos e domínios de redes sociais, vagas com localidade incompatível/ambígua e resultados com data antiga ou futura.
Quando a localidade ou a data não aparecem na descoberta, a página ainda pode ser lida para tentar extrair esses dados. Isso não confirma os campos: eles continuam pendentes de revisão.
O leitor de páginas exige HTTPS, consulta robots.txt, valida DNS/IP público, limita tempo, tamanho e redirecionamentos e respeita a regra de acesso do site. A extração é limitada e não faz requisições externas por conta própria.
Descobertas de redes sociais continuam em revisão separada e não entram na leitura automática de páginas, mesmo quando uma URL de post individual for encontrada. Conteúdo de grupos privados, áreas autenticadas ou protegidas por login não é acessado.
Pipeline manual de extração e triagem
O workflow Pipeline manual de extração e triagem — Robô 2 é acionado somente por workflow_dispatch. Não existe agendamento automático para esta etapa.
Ele executa dois passos limitados:
app.extraction_worker: enfileira apenas descobertas elegíveis, lê até a quantidade definida no workflow e salva os dados extraídos como registros intermediários. Não cria candidatas nesta etapa.
app.candidate_triage_worker: processa extrações completas e cria/atualiza candidatas para revisão humana. Títulos genéricos e empresas ausentes/confidenciais não são promovidos a candidatas.
Regra fundamental: o worker de triagem não tem verificadores positivos configurados. Cada candidata nova recebe as cinco evidências como inconclusive, pontuação zero e status review. Empresa extraída, página acessível, link encontrado, descrição ou data não são, por si sós, provas de verificação. Localidade divergente, link ausente, data ausente ou validade passada são apresentados como avisos para revisão.
Nenhum destes workers aprova ou publica vagas. O workflow exige PUBLISHING_ENABLED=false, processa lotes finitos e não é acionado por push, pull_request ou cron.
Fontes, evidências e triagem
Fontes novas permanecem desativadas por padrão. A ativação direta continua bloqueada. Descoberta não cadastra fontes automaticamente.
A pontuação continua baseada em cinco evidências obrigatórias:
Critério
Peso
Empresa verificada
25
Página original da vaga confirmada
25
Link de candidatura verificado
20
Conteúdo da oportunidade consistente
15
Data e validade verificadas
15
A aprovação exige os cinco critérios verificados. Ausência de evidência mantém a oportunidade em revisão; 100 pontos só são atribuídos quando todas as evidências obrigatórias são positivas e rastreáveis.
Testes e workflows
Suíte local:
DATABASE_URL='' python -m pytest -q
Os testes usam provedores simulados e banco SQLite isolado. Eles não comprovam disponibilidade do Tavily nem concorrência real do PostgreSQL/Neon.
Workflows disponíveis incluem suite completa, testes de integração com Neon, testes do scheduler PostgreSQL, verificação do catálogo IBGE, piloto municipal, auditoria somente leitura e o pipeline manual de extração/triagem.
O workflow manual de extração/triagem grava registros intermediários e candidatas de revisão no banco configurado. Execute-o somente após conferir o escopo e os limites de lote. Ele não limpa nem apaga registros existentes.
Fora do escopo desta etapa
Pesquisa nacional contínua/agendada e distribuição automática de todos os lotes municipais.
Verificação automática positiva dos cinco critérios.
Publicação no site Busca Vagas.
Compartilhamento de banco, credenciais ou código operacional com o Robô 1.
