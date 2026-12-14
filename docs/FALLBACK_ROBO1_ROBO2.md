# Procedimento de transferência de evidências públicas — Robô 1 → Robô 2

## Objetivo e limites

Este procedimento permite que o Robô 1 seja usado como caminho operacional alternativo quando o Robô 2 não consegue acessar uma fonte pública por bloqueio geográfico/IP. Os dois robôs continuam independentes: **não compartilham banco, filas, código, credenciais, tokens, arquivos de configuração ou execução automática**.

O Robô 2 não deve interpretar `403`, `429`, timeout, erro DNS ou falha de conexão como ausência de vagas. O resultado correto é `access_blocked`/`official_page_unavailable`, com a URL original e o erro registrados para revisão.

A transferência é manual. O operador pode obter o documento por uma destas rotas, registrando exatamente a rota realmente usada:

- `tailscale_exit_node_br`: acesso pelo procedimento independente do Robô 1 usando saída brasileira via Tailscale.
- `direct_brazilian_mobile_ip`: acesso pelo navegador do celular em conexão brasileira direta, sem Tailscale.

O Robô 1 não envia dados diretamente ao banco do Robô 2.

## Fluxo operacional

1. Robô 2 registra URL original, município, UF, código IBGE, horário e tipo do bloqueio. Não repete indefinidamente a tentativa.
2. Operador consulta a mesma URL pública por uma das duas rotas permitidas acima. Não declarar Tailscale se o acesso foi feito diretamente pelo celular.
3. Operador confirma que o arquivo veio da URL oficial esperada. Não contorna login, CAPTCHA, paywall, controles de acesso ou conteúdo privado.
4. Operador salva o PDF sem modificá-lo e calcula SHA-256 e tamanho em bytes.
5. Operador cria o manifesto JSON usando `docs/fallback_evidence_manifest.example.json` como modelo. O campo `retrieval_path` deve corresponder ao caminho real.
6. O PDF e o manifesto são copiados manualmente para uma pasta local do checkout do Robô 2. Não publicar o PDF nem o manifesto em repositório público, issue, comentário ou log.
7. No ambiente local do Robô 2, executar:

   ```bash
   python -m app.manual_fallback_evidence --manifest /caminho/manifest.json --pdf /caminho/painel.pdf --output /caminho/revisao.json
   ```

8. Conferir `status`, hash, município/UF, data de referência do painel e registros. Tudo permanece `review`; um painel agregado não prova empresa contratante, vaga individual ou link de candidatura.
9. Somente depois de revisão humana e de autorização separada poderá ser planejada qualquer importação no banco. Este utilitário **não** importa nem persiste nada.

## Validações automáticas no Robô 2

- Manifesto com esquema `1.0`, origem `robo1` e destino `robo2`.
- Direção de transferência fixa e `retrieval_path` limitado exatamente a `tailscale_exit_node_br` ou `direct_brazilian_mobile_ip`.
- URL HTTPS oficial sob domínio `.gov.br`.
- Município, UF e código IBGE em formato válido.
- Data/hora de recuperação com fuso horário; data de publicação da fonte só é aceita quando informada separadamente.
- PDF real, até 15 MB, nome e tamanho correspondentes ao manifesto.
- SHA-256 do arquivo igual ao manifesto.
- Extração local limitada pelo leitor existente (até 12 páginas e 50 mil caracteres; sem OCR).
- Registros extraídos permanecem em revisão, com flags de origem manual e hash verificado.

O caminho informado é uma declaração de proveniência do operador; o Robô 2 não consegue provar retroativamente o IP de saída usado. Preserve o registro operacional de origem, sem compartilhar credenciais.

## Proibições

- Não compartilhar `DATABASE_URL`, `SOURCE_ADMIN_TOKEN`, chaves de provedores ou qualquer segredo.
- Não permitir conexão do Robô 1 ao Neon ou à API administrativa do Robô 2.
- Não adicionar dependência de rede entre os repositórios.
- Não aceitar arquivo sem URL oficial, hash ou município identificável.
- Não transformar registros agregados em candidatas aprovadas.
- Não ativar publicação.
- Não reativar o Neon arquivado nem executar coleta persistente por causa deste procedimento.

## Estado de erro

Se o documento não puder ser obtido por nenhuma rota permitida, registrar `retrieval_status: "unavailable"` e não transferir arquivo. Se o PDF for digitalizado, protegido por senha, estiver acima do limite ou não tiver texto extraível, o resultado será `unreadable_pdf`/rejeitado e continuará exigindo outro método autorizado de revisão. Não usar OCR ou fontes alternativas automaticamente nesta etapa.
