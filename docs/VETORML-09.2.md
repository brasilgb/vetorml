# VETORML-09.2 — Resolução das pendências técnicas

**01/12/2026.** Implementação concluída e testada, com imagens candidatas prontas. Não houve push, deploy, ativação nem treinamento.

| Critério | Estado | Evidência |
|---|---|---|
| Correlação por mensagem | CONCLUÍDO | VetorLeads `c1ca23c` e VetorML `216a38f`, com 4 testes novos no VetorLeads e 1 no VetorML |
| Dataset versionado | CONCLUÍDO | `vetorml.dataset` e o comando `export-dataset`, com teste sobre dados sintéticos |
| Indicadores administrativos | CONCLUÍDO | O `classification-metrics` foi conferido por SQL independente contra os registros gravados |
| Imagens candidatas | CONCLUÍDO | `vetorml-api:0.9.2-216a38f` e `vetorleads:main-c1ca23c` |
| Commits locais | CONCLUÍDO | Um commit por repositório. Os relatórios 09 e 09.1 foram incluídos no VetorML |
| Credencial restrita e avaliação híbrida | CONCLUÍDO | Credencial `vetorml092-homolog-search` com `knowledge:search` no tenant `vetorml08-test`. As 23 perguntas passaram pela API de produção |
| Ambiente segregado completo | BLOQUEADO | Ver a seção "Integrações externas" |

## 1. Correlação por mensagem

**Causa raiz da pendência.** Antes desta etapa o job Shadow só registrava em log o `trace_id` devolvido pelo VetorML. Nada era gravado. Os sinais humanos (`InboxAuditLog`) eram gravados por conversa, sem referência a mensagem nem a decisão. Faltava o elo entre os dois lados.

Solução, sem criar outra arquitetura de feedback:

- **VetorLeads.** A tabela `vetorml_shadow_evaluations` recebe uma linha por mensagem, criada já na entrada, antes da classificação. O índice único `(tenant_id, idempotency_key)` deduplica reentregas de webhook. O job grava na linha o trace da decisão, o da classificação, a intenção, a confiança, a estratégia e a versão do motor.
- **Sinais humanos.** O `inbox_audit_logs` ganhou `vetorml_evaluation_id` e o estado de encaminhamento. Um sinal gerado antes da decisão fica `pending`. Quando a decisão é gravada, o `ShadowClient::record` o reencaminha. Se a decisão nunca chega, o sinal vira `orphaned`. Uma resposta 403 (falta `decisions:feedback`) gera `forbidden`, sem nova tentativa.
- **VetorML, migração 0006.** O `decision_feedback` passou a aceitar `signal`, `event_key` e `occurred_at`, e cada linha guarda `rating` ou `signal`, nunca os dois. A restrição `UNIQUE (application_slug, tenant_id, event_key)` garante a idempotência. Um reenvio recebe 200 com o registro original, e a mesma chave com outro sinal recebe 409. A ordem real dos sinais vem de `occurred_at`. `decisions.conversation_ref` é um HMAC opaco da conversa.
- **Isolamento.** O RLS já existente (`scoped`) continua valendo e só foi concedido `SELECT` ao papel da API para conferir replays. Os testes confirmam que outro tenant recebe 404 e que as avaliações e os sinais ficam separados.
- O encaminhamento é opcional por `VETORML_SHADOW_FEEDBACK_ENABLED`, desligado por padrão. A credencial do piloto precisará também de `decisions:feedback`.

## 2. Dataset versionado

O comando é `python -m vetorml.cli export-dataset --application vetorleads --tenant <id> --as-of <ISO com fuso> --out <dir> [--seed] [--version]`.

- Os exemplos aprovados exigem status `approved` ou `incorporated`, origem `verified`, texto enviado por opt-in e `reviewed_at <= as_of`. Os sinais implícitos vão para `implicit_signals.jsonl`, sem texto e com `kind=implicit`.
- O texto é minimizado: URLs, e-mails e sequências numéricas (telefones e documentos) são removidos, e o tamanho fica limitado a 500 caracteres.
- A deduplicação usa o texto normalizado. Rótulos conflitantes para o mesmo texto são excluídos e contados.
- As partições são `train`, `validation` e `test`, na proporção 80/10/10, calculadas por `sha256(seed:grupo)`. O grupo é a conversa, ou a própria mensagem quando a conversa é desconhecida.
- A proveniência de cada exemplo inclui feedback, trace da classificação e da decisão, versão do classificador e do supervisionado, revisão do catálogo e versão do motor.
- Os arquivos ficam em um diretório novo com modo 0600 e manifesto com SHA-256. Uma nova execução com a mesma base, o mesmo corte e a mesma semente gera bytes idênticos, o que o teste verifica.
- O teste sintético confirma minimização, deduplicação, conflito, corte temporal, isolamento entre tenants, ausência de vazamento de conversa entre partições e uso do último sinal por `occurred_at`. Não foram exportados dados reais nem houve treinamento.

## 3. Indicadores

O `classification-metrics`, já existente, ganhou contagens de revisão necessária, degradação, sinais por tipo e erros do provedor, além de `reviewed_accuracy`. Esse índice vale `null` quando não há revisões verificadas, em vez de 0% ou 100% enganosos. O teste confere cada número contra SQL direto nas tabelas e confere o escopo vazio. Não foi criado outro painel.

## 4. Homologação e API híbrida

O VetorML já tinha o tenant segregado `vetorml08-test`, com a concessão da base 4 (manual). Foi criada a credencial `vetorml092-homolog-search`, restrita a `knowledge:search` nesse tenant. O token está em `gateway/vetorml/secrets/vetorml092-homolog-search.token`, com modo 0600 e ignorado pelo Git. Para revogar: `docker compose --env-file .env run --rm --no-deps -T migrate python -m vetorml.cli disable-client vetorml092-homolog-search`.

As 23 perguntas passaram pela API de produção (0.6.0), com latência entre 11 e 32 ms. Os dados brutos estão em `/var/tmp/vetor-scratch/vml092/hybrid_eval.jsonl`.

- **Perguntas operacionais (1 a 17):** todas retornaram evidência. Em 12 a evidência é pertinente: 1, 2, 3, 4, 6, 7, 9, 10, 11, 12, 13 e 17. Em 4 é parcial: 5, 8, 15 e 16. A pergunta 14 recebeu um trecho inadequado (papéis da empresa). Em relação à avaliação lexical, as perguntas 2, 3, 4, 8, 9 e 10 melhoraram.
- **Perguntas sem resposta determinada (18 a 23):** as perguntas 18, 20, 21 e 23 tiveram abstenção correta. Houve dois falsos positivos:
  - **Pergunta 19, "Como ajusto isso?"** **Causa:** a pergunta tem um único termo útil (`ajust`), o que dá cobertura lexical de 1,0 com qualquer trecho que o contenha. Com similaridade de 0,838, ela passava pelo atalho "similaridade ≥ 0,83 e cobertura ≥ 0,34". **Correção no candidato:** o atalho agora exige ao menos dois termos úteis (`lexical_support`). Os limiares globais não mudaram. Com esses valores, a pergunta resulta em abstenção, e a suíte de avaliação continua aprovada.
  - **Pergunta 22, "Como gerar folha de pagamento no VetorLeads?"** **Em aberto.** A similaridade foi de 0,882, acima do limiar vetorial principal de 0,86, com cobertura de 0,25. O nome do produto aproxima o vetor do manual. Corrigir isso exige calibrar com um conjunto de perguntas fora de escopo que citem o produto, e não ajustar o limiar por um exemplo isolado. Recurso necessário: de 20 a 30 perguntas fora de escopo revisadas.

## 5. Integrações externas

Situação levantada em produção, somente por leitura: o VetorLeads tem apenas o tenant 1, institucional e com ativação proibida. A conexão WhatsApp desse tenant está em estado `failed`, e há uma conexão IMAP.

O ensaio de ponta a ponta continua **bloqueado** pelos recursos abaixo:

| Recurso | Situação |
|---|---|
| Tenant segregado no VetorLeads | Inexistente. Precisa ser criado pelo cadastro normal, por quem opera, com conta de teste. O identificador deve ser informado para a credencial `vetorleads-homolog-<id>` no VetorML |
| Conta de e-mail de teste | Ausente. É preciso uma caixa dedicada com host, porta e segurança IMAP/SMTP e senha de aplicativo |
| Sessão WAHA isolada | Ausente. A sessão é criada pelo próprio fluxo de conexão do tenant de teste, sem reaproveitar a do tenant 1 |
| Número remetente de teste | Ausente. É preciso um número de WhatsApp real, fora da base comercial |

Com esses recursos, o roteiro é: criar o tenant, conectar e-mail e WhatsApp, emitir a credencial com `decisions:evaluate`, `classification:classify` e `decisions:feedback` (procedimento da VETORML-09.1), instalar `<id>.token` e ligar `VETORML_SHADOW_FEEDBACK_ENABLED`. Depois, enviar mensagens pelo número de teste, mover a conversa para Spam e Lixeira e conferir `vetorml_shadow_evaluations` e `decision_feedback`.

## 6. Imagens, migrações e reversão

| Item | VetorML | VetorLeads |
|---|---|---|
| Commit | `216a38f` | `c1ca23c` |
| Imagem | `vetorml-api:0.9.2-216a38f` (`34a05698…`) | `vetorleads:main-c1ca23c` (`7d6d603d…`) |
| Suíte completa | 169 testes aprovados (PostgreSQL descartável) | 1.799 testes aprovados. Uma falha ambiental conhecida: `BlogTest` precisa de GD, que falta na imagem `composer:2`. PHPStan sem erros |
| Migração em cópia da produção | `0005 → 0006 → 0005 → 0006`, sem erros | MySQL 8.4 com dump atual: `migrate → rollback → migrate`, sem erros |
| Healthcheck e prontidão | `healthy` em cerca de 6 s, `/ready` na revisão `0006_message_correlation`, 525 MiB | `php-fpm -t` ok |
| Imagem de reversão | `vetorml-api:0.6.0-825e03f` | `vetorleads:main-6d03dee` |

**Ordem do deploy.** Publicar primeiro o VetorML, porque o VetorLeads novo envia `conversation_ref`, que o VetorML 0.6 rejeitaria. Com o Shadow desligado, nenhuma chamada sai do VetorLeads.

1. Gerar um backup: `scripts/backup.sh`.
2. Em `gateway/vetorml`, ajustar `VETORML_TAG=0.9.2-216a38f` no `.env` e executar `docker compose --env-file .env run --rm migrate` e depois `docker compose --env-file .env up -d --no-deps --no-build --wait api worker`.
3. Na raiz, apontar as três entradas do override para `vetorleads:main-c1ca23c` e executar `docker compose up -d --no-deps --no-build --wait vetorleads vetorleads-worker vetorleads-scheduler`, seguido de `docker compose exec vetorleads php artisan migrate --force`.

**Reversão.** Voltar as tags anteriores. No VetorML, executar `alembic downgrade 0005_supervised_feedback` antes de trocar a imagem. No VetorLeads, `migrate:rollback --step=1`, que remove apenas a tabela e as colunas novas. Em `production` o Laravel bloqueia esse comando, então ele deve rodar com `-e APP_ENV=local` apenas nessa execução, como no ensaio.
