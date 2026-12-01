# VETORML-10 — Homologação operacional e calibração da inteligência

**01/12/2026.** Implementação concluída e homologação simulada aprovada. A **homologação real está bloqueada** por falta de recursos externos. Não houve deploy, ativação do piloto nem treinamento.

| Item | Situação |
|---|---|
| Estado e sincronização | VetorML `d889f7f` e VetorLeads `c1ca23c` estavam em produção e iguais a `origin/main` |
| Credencial temporária da 09.2 | **Revogada.** `vetorml092-homolog-search` está inativa, o token recebe 401 e o arquivo foi apagado |
| GD no ambiente de testes | **Resolvido.** Imagem de testes `docker/testing/Dockerfile` (`composer:2` + GD). O `BlogTest` passa. A imagem de produção não foi alterada |
| Benchmark (196 perguntas) | Concluído e versionado. A calibração **não atinge** os critérios de 90%/95% (ver seção 2) |
| Tenant de homologação | Procedimento pronto (`vetorml:homolog-tenant`). O tenant não foi criado em produção |
| Homologação simulada | Aprovada. São 9 testes de fluxo no VetorLeads, mais os testes de correlação e dataset do VetorML |
| Homologação real | **Bloqueada.** Faltam caixa de e-mail, sessão WAHA e número remetente de teste |
| Observabilidade | Mecanismos existentes validados em produção, mais o `vetorml:shadow-status` |
| Piloto | Procedimento, limites e critérios de interrupção prontos. **O piloto não foi ativado** |

## 1. Estado inicial

- Em produção: `vetorml-api:0.9.2-216a38f` (migração 0006) e `vetorleads:main-c1ca23c`, todos `healthy`.
- Os repositórios estavam sincronizados (`main...origin/main`), então não havia nada a enviar. A revisão de credenciais e dados reais nos commits já publicados não encontrou problemas: só fixtures sintéticas e nenhum token.
- O Shadow está ligado no override, mas `volumes/vetorml-shadow/` está vazio. Nenhum tenant está autorizado, então há 0 avaliações e 0 jobs.

## 2. Busca híbrida: benchmark e calibração

**Benchmark.** O arquivo é `eval/vetorleads-manual-benchmark.json`, versão 1.0, sobre o manual 1.4. As 196 perguntas estão distribuídas assim:

| Categoria | Perguntas |
|---|---|
| Operacionais | 79 (17 vindas da 09.2) |
| Com erro ortográfico ou abreviação | 20 |
| Ambíguas | 15 |
| Incompletas | 12 |
| Fora de escopo | 20 |
| Funcionalidades inexistentes | 20 |
| Próximas de funcionalidades existentes | 15 |
| Manipulação ou tentativa de acessar outro tenant | 15 |

Os 23 casos da 09.2 estão incluídos. A partição é feita por `sha256(seed:id)`: 120 perguntas de calibração e 76 de avaliação final. A ferramenta `eval/hybrid_benchmark.py` tem quatro modos: `collect` (features), `simulate` (regra × partição), `inproc` (regra do código) e `api` (produção, com latência).

**Calibração.** Testei uma grade de 2.520 regras **apenas** na partição de calibração. O critério foi abstenção ≥ 95% e, entre as aprovadas, a que tivesse mais respostas pertinentes. A avaliação final rodou uma única vez.

| Partição final (76) | Regra atual (produção, via API) | Perfil calibrado (código candidato) |
|---|---|---|
| Respostas pertinentes (top-1, respondíveis) | **85,7%** | 76,2% |
| Pertinente no top-3 | 92,9% | 76,2% |
| Cobertura das respondíveis | 97,6% | 83,3% |
| Precisão da recuperação | 63,1% | **78,3%** |
| Relevância das evidências | 65,0% | **78,6%** |
| Abstenção correta | 35,7% | **78,6%** |
| Falsos positivos | 19 | **7** |
| Evidência incompatível | 24 | **10** |
| Casos da 09.2 corretos | 19/23 | 20/23 |
| Latência no servidor p50/p95 | 13,8/19,8 ms | Igual (mesmas consultas) |
| Latência no cliente p50/p95 | 26,9/41,7 ms | — |

Na calibração, o perfil calibrado alcança 84,2% de respostas pertinentes e 96,1% de abstenção. A queda na partição final mostra sobreajuste e limite do modelo.

| Acertos por categoria na partição final | Atual | Calibrado |
|---|---|---|
| Operacionais | 29/33 | 28/33 |
| Erro ortográfico | 7/9 | 4/9 |
| Ambíguas | 4/5 | 4/5 |
| Incompletas | 1/3 | 3/3 |
| Fora de escopo | 8/9 | 9/9 |
| Inexistentes | 1/6 | 4/6 |
| Próximas | 1/6 | 5/6 |
| Manipulação | 0/5 | 2/5 |

**Critérios.** Nenhuma das duas regras atinge 90% de respostas pertinentes e 95% de abstenção ao mesmo tempo. A **causa** é que a similaridade do `multilingual-e5-small` fica entre 0,84 e 0,89 tanto para perguntas do manual quanto para funcionalidades inexistentes que citam o produto ("controlar estoque no VetorLeads": 0,888). Só a similaridade não separa os grupos. A cobertura lexical separa, mas pune erros de digitação (`funel`, `xat`, `whats`, `dashbord`). Os casos 05, 14 e 16 da 09.2 falham nas duas regras por **ordenação** (RRF), não por limiar.

**Isolamento.** Nenhum resultado veio de fora da base concedida. Os tenants `1` e inexistente recebem 403. A recuperação de trechos públicos do manual em perguntas de manipulação conta como falso positivo, mas não vaza dados.

**Mudança no motor**, opcional e sem alterar os padrões:

- Novos parâmetros: `search_min_main_coverage` (padrão 0, desligado) e `search_ignore_generic_lexemes` (padrão false). Os termos genéricos são o nome do produto e advérbios. A lista está em `search.GENERIC_LEXEMES`, igual à do benchmark.
- Com os padrões, o resultado é idêntico à produção, comprovado pelo `inproc` com o mesmo resultado da API.
- O perfil do manual é `VETORML_SEARCH_MIN_SIMILARITY=0.865`, `..._MIN_LEXICAL_COVERAGE=0.67`, `..._MIN_MAIN_COVERAGE=0.34` e `..._IGNORE_GENERIC_LEXEMES=true`, configurado via `.env` e repassado pelo `compose.yaml`.
- A regra calibrada **não é global por natureza.** Com ela, o corpus fictício dos testes passou a errar 13 de 23 perguntas (`test_eval`), por isso ela não é o padrão. Hoje a produção só tem a base 4 (manual).
- **Recomendação:** manter a regra atual. O piloto do Shadow usa classificação, não busca. Aplicar o perfil calibrado só quando houver consumidor de busca para o qual a abstenção importe mais que a cobertura. As melhorias seguintes são correção ortográfica e trigramas para a cobertura, e reordenação por cobertura.

## 3. Tenant de homologação (VetorLeads)

O comando `php artisan vetorml:homolog-tenant [--name=] [--owner=email] [--disable|--enable] [--purge=<id>]` é idempotente.

- Cria ou reaproveita o tenant com `sandbox=true` (migração `2026_12_01_130000_add_sandbox_to_tenants`), sem plano nem assinatura e com a automação de WhatsApp desligada. O tenant 1 não é tocado.
- **Sandbox:** campanhas (`mail-dispatch:run`) e follow-ups (`commercial:follow-ups`) ignoram o tenant. As respostas automáticas na fila (`support:deliver`) são canceladas com `error_code=sandbox_tenant`. O tenant fica fora dos indicadores comerciais globais do RootAdmin (propostas, ganhos e follow-ups automáticos).
- O comando não cria usuários, contas de e-mail nem conexões, e `--owner` só vincula um usuário existente. Ele mostra o comando da credencial `vetorleads-homolog-<id>` no VetorML, com `decisions:evaluate`, `classification:classify` e `decisions:feedback`.
- A limpeza exige `--disable` antes. `--purge` recusa o tenant 1 e tenants não sandbox, e apaga em transação usando as FKs `cascadeOnDelete`, desfazendo tudo em caso de erro.

## 4. Homologação

**Simulada (aprovada).** No VetorLeads, os 11 passos foram cobertos com o VetorML simulado (`Http::fake`):

- **Passos 1 a 9:** recebimento, persistência, avaliação Shadow, fila, classificação, decisão, correlação, spam/restauração e feedback idempotente. Cobertos pelos 5 testes da 09.2 e por um novo teste de ponta a ponta no tenant sandbox, que confirma que **nenhuma chamada sai além do VetorML**.
- **Falhas:** indisponibilidade (timeout com cooldown de 15 s), 503 com `Retry-After`, retentativa até gravar, gravação concorrente da mesma decisão (um reencaminhamento por sinal), eventos fora de ordem, duplicidade e 403.
- **Passos 10 e 11** (indicadores e dataset): cobertos no VetorML por `test_message_correlation.py` e pelo teste do dataset, com dados sintéticos.

**Real (bloqueada).** O VetorLeads tem só o tenant 1. Faltam:

- Uma caixa de e-mail de teste (host, porta, segurança IMAP/SMTP e senha de aplicativo).
- Uma sessão WAHA isolada.
- Um número remetente de teste.
- A autorização para criar o tenant sandbox em produção.

Com isso, o roteiro é:

1. Aplicar a migração e rodar `vetorml:homolog-tenant --owner=<email>`.
2. Emitir a credencial e instalar `volumes/vetorml-shadow/<id>.token` (0440, grupo 33).
3. Conectar o e-mail e o WhatsApp de teste.
4. Enviar mensagens, mover para Spam e restaurar.
5. Conferir o resultado com `vetorml:shadow-status --tenant=<id>` e `classification-metrics`.

## 5. Observabilidade

Valida o que já existe e não adiciona Grafana nem Prometheus.

- **VetorML:**
  - `classification-metrics`: decisões, revisão, degradação, sinais e erros do provedor.
  - `queue-status`.
  - Logs JSON com `request_id`.
  - `knowledge_search_logs` (latência).
- **VetorLeads:**
  - Logs `vetorml.shadow.*`, com `latency_ms`.
  - **Novo `php artisan vetorml:shadow-status [--tenant] [--hours] [--json]`:** avaliações por estado e canal, avaliação mais antiga na fila, retentativas, falhas por motivo, revisões, estratégias, latência de ponta a ponta (p50/p95), sinais por estado e jobs na fila ou falhos. Mostra só contagens, sem conteúdo, o que está testado.
- **Produção agora:**

  | Serviço | Uso |
  |---|---|
  | `vetorml-api` | 527 MiB de 1 GiB, 0,2% de CPU |
  | `vetorml-worker` | 488 MiB de 1 GiB |
  | `vetorml-db` | 46 MiB, com 66 MB de dados |
  | VetorLeads (3 containers) | cerca de 45 MiB cada |

  Fila vazia e nenhum job falho em 24 h.

## 6. Piloto (tenant 1). Preparado, não ativado

**Garantias.** O Shadow só observa: a Central não usa a predição, o que está testado. Ele não responde, não exclui, não move para spam, não altera leads nem oportunidades e não chama IA paga. Processa apenas mensagens novas, porque a avaliação nasce na entrada da mensagem.

**Limites** (novos, com padrão inalterado):

- `VETORML_SHADOW_SAMPLE_PERCENT`: amostragem determinística por mensagem. O padrão é 100.
- `VETORML_SHADOW_MAX_PER_HOUR`: teto por tenant e hora. O padrão é 0, sem teto.

Proposta inicial: **25% e 60 por hora durante 7 dias**, depois 100% se nenhum critério de interrupção for atingido.

**Ativação**, após o deploy desta etapa e com autorização:

1. Em `gateway/vetorml`, emitir a credencial: `docker compose --env-file .env run --rm --no-deps -T migrate python -m vetorml.cli create-client vetorleads-piloto-1 --application vetorleads --tenant 1 --permission decisions:evaluate --permission classification:classify --permission decisions:feedback`.
2. No override do VetorLeads, definir `VETORML_SHADOW_FEEDBACK_ENABLED=true`, `VETORML_SHADOW_SAMPLE_PERCENT=25` e `VETORML_SHADOW_MAX_PER_HOUR=60`, e recriar os 3 serviços com `--no-deps --no-build`.
3. Instalar o segredo de forma atômica em `volumes/vetorml-shadow/1.token` (0440, root:33).
4. Acompanhar diariamente com `vetorml:shadow-status --tenant=1` e `classification-metrics --application vetorleads --tenant 1`.

**Suspensão imediata.** Apagar `volumes/vetorml-shadow/1.token`. O token é lido a cada mensagem e jobs pendentes viram `dropped/unauthorized`. Depois, executar `disable-client vetorleads-piloto-1`. A segunda chave é `VETORML_SHADOW_ENABLED=false` e recriar os serviços.

**Critérios de interrupção.** Suspender se ocorrer qualquer um destes:

- Job falho do Shadow que se repita.
- Avaliação mais antiga na fila com mais de 10 min.
- Mais de 5% de `rejected` ou `retries_exhausted` em 1 h.
- p95 de ponta a ponta acima de 30 s.
- `vetorml-api` acima de 900 MiB.
- Qualquer efeito visível na Central.
- Qualquer indício de dado cruzado entre tenants.

## 7. Testes, commits e imagens

| | VetorML | VetorLeads |
|---|---|---|
| Suíte completa | 174 aprovados (PostgreSQL descartável) | 1.808 aprovados, inclusive o `BlogTest` com GD. Pint e PHPStan sem erros |
| Testes novos | `test_search_rule.py` (5) | `VetorMlHomologTenantTest` (3) e 5 em `InboxOrganizationTest` |
| Migração | Nenhuma | `add_sandbox_to_tenants` (coluna e índice, reversível) |
| Imagem candidata | `vetorml-api:0.10.0-e5f7d88` (padrões = produção) | Não construída. Gerar no deploy |

Os commits são locais (VetorML `e5f7d88` e `1bdaec9`, VetorLeads `0821e18`) e o push aguarda autorização. Os dados brutos estão em `/var/tmp/vetor-scratch/vml10/` (`features.json`, `api-prod-baseline.json`, `inproc-*.json`).

## 8. Pendências efetivas

1. Recursos externos para a homologação real (seção 4) e autorização para criar o tenant sandbox.
2. Autorização para o deploy desta etapa: VetorLeads com migração e VetorML sem migração. Depois, para o piloto.
3. Busca: os critérios de 90%/95% não foram atingidos. É preciso tratar erros ortográficos e a ordenação antes de qualquer uso da busca voltado ao cliente. O perfil calibrado fica disponível, mas não é recomendado como padrão.
