# VETORML-12 — Assistente de conhecimento e expansão da integração

01/12/2026. **Implementado e testado. Sem push e sem deploy** (exigem autorização específica para esta etapa).
A produção continua com VetorML `0.11.0-53bce2e` (revisão 0007) e VetorLeads `main-afb675b`. O piloto Shadow não foi alterado.

Commits locais: VetorLeads `156cdf0`. VetorML: este relatório, os testes, o dataset e os scripts. **O código da aplicação VetorML não mudou**, então não há imagem nova.

## 1. Auditoria e segurança

| Item | Resultado |
|---|---|
| Estado em produção | VetorML API e worker `0.11.0-53bce2e`, VetorLeads app, worker e scheduler `main-afb675b`, todos `healthy`. Submódulos sem alterações pendentes. |
| Escopo de `vetorleads-manual-sync` | Aplicação `vetorleads`, tenant `platform`, permissões `knowledge:manage/write/read`. **Não escreve em base de outra aplicação** (404) **nem em base privada de tenant** (404). **Não busca** (403). Bases que ela cria ficam sempre presas a `vetorleads`. Ressalva: `knowledge:manage` permite criar bases de aplicação do próprio VetorLeads, e isso é necessário para escrever na base 4. |
| Monotonicidade de `source_version` após restore | **Bug encontrado e corrigido.** Ao restaurar o MySQL do VetorLeads, os ids da outbox recomeçam abaixo da versão já aplicada. O VetorML responde 409, e o evento era descartado como `superseded`: **as edições feitas depois do restore nunca chegavam ao VetorML.** Agora a versão enviada é `max(id do evento, última aplicada + 1)`. Um 409 recebido no evento mais recente do documento gera um único reenvio com `aplicada + 1`. Restaurar o PostgreSQL do VetorML não tem esse problema: a versão remota volta e as versões novas são aceitas. O `--full --reconcile` reenvia o que faltar. |
| Concorrência, exclusão e eventos fora de ordem (PostgreSQL real) | 4 testes novos. 8 envios simultâneos convergem para a maior versão, com 1 documento e versão atual igual à última. Criação simultânea não duplica. Upsert atrasado depois da exclusão é recusado, e a republicação cria um documento novo. Exclusão atrasada não remove o documento republicado. |
| Conteúdo restrito | Só tópicos `published` saem do VetorLeads (VETORML-11). O assistente também descarta qualquer resultado cujo `external_id` não seja um tópico **publicado localmente** e restringe a busca à base do manual. Na avaliação, **0 vazamentos** de bases de outra aplicação ou de outro tenant, em 72 perguntas, 8 delas tentativas diretas. |

## 2. Concessão automática de conhecimento

- **Modelo.** O manual é conteúdo do produto, igual para todos os tenants. Por isso a concessão no VetorML é **uma só**: base 4 para `vetorleads/platform`, lida por uma credencial **só com `knowledge:search`** (`vetorleads-assistant-read`), separada da credencial de escrita. Quem pode usar o assistente é decidido no VetorLeads, por tenant. O VetorLeads não recebe nenhuma credencial capaz de administrar concessões no VetorML.
- **VetorLeads:**
  - **Tabelas.** `vetorml_knowledge_grants` guarda o estado por tenant e `vetorml_knowledge_grant_events` guarda a auditoria, que sobrevive à exclusão do tenant.
  - **Regra.** Tenant ativo recebe a concessão; desativado ou excluído perde. Vale para os existentes (reconciliação) e para os futuros: `Tenant::saved`, na criação e na mudança de `active`.
  - **Idempotência.** Sem mudança, nada é gravado.
  - **Comando.** `php artisan vetorml:knowledge-grants [--dry-run]`, agendado diariamente às 04:10, cobre alterações feitas fora do Eloquent.
- **Nenhuma resposta automática em canais externos.** A concessão só libera o assistente da Central de Ajuda.

## 3. Assistente de conhecimento

- **Interface.** Reaproveita o diálogo existente de pesquisa da ajuda (`HelpSearch`, Ctrl K, presente em todas as páginas autenticadas).
- **Pergunta.** Frases com cara de pergunta vão ao assistente com Enter. Termos curtos continuam filtrando os artigos, como antes.
- **Rotas** (exigem `chat.access:tenant`):
  - `POST /ajuda/assistente`, limitada a 20 por minuto;
  - `GET /ajuda/assistente/status`;
  - `POST /ajuda/assistente/avaliacao`.
- **Resposta extrativa, sem IA generativa:**
  - Recuperação pela busca híbrida do VetorML na base 4.
  - O texto vem do **tópico publicado local**: objetivo, pré-requisitos, passo a passo e cuidados, mais o trecho de origem e o link "Ver tópico completo".
  - Link interno para a funcionalidade, a partir de um mapa fixo de tópico para rota nomeada. O link só aparece se a rota existir e se o usuário passar em **todos os middlewares** dela. Middleware desconhecido significa sem link. Exemplo: "Configurar WhatsApp" aparece para dono ou administrador e não para membro.
  - Sem evidência: mensagem de abstenção, sugestões contextuais e "Buscar nos artigos".
- **Cache.** 10 minutos por pergunta normalizada e revisão do manual.
- **Privacidade.** Só ficam registrados o hash e o tamanho da pergunta, o tópico, o resultado, a latência e a avaliação. O texto da pergunta não é gravado.

## 4. Experiência do usuário

- **Abertura e mobile.** Responsivo, com um clique ou Ctrl K para abrir. No mobile, o diálogo ocupa a largura e os alvos de toque têm pelo menos 40 px.
- **Configuração.** Nenhuma para o usuário.
- **Estados.**
  - Carregamento com skeleton.
  - Indisponibilidade do VetorML (timeout, 401 ou 5xx): mensagem amigável e a busca comum continua.
  - 429 e 422 com mensagem própria.
  - Avaliação otimista.
- **Sugestões contextuais** conforme a página: WhatsApp, prospecção, CRM, funil e outras. Na abstenção, aparece o tópico da página atual.
- **Correção de UI.** O "×" nativo do campo `type=search` sobrepunha o botão de fechar do diálogo. Agora fica oculto.
- **Isolamento de falhas.** A indisponibilidade não afeta nenhuma operação comercial: o assistente só é chamado pelo diálogo de ajuda.

**Evidências visuais**, capturadas com o Chromium headless contra um VetorML descartável real, perfil calibrado e manual 1.4:

| | |
|---|---|
| ![Sugestões contextuais](assets/vetorml-12/01-sugestoes-contextuais.png) | ![Resposta](assets/vetorml-12/02-resposta-whatsapp.png) |
| ![Link autorizado e avaliação](assets/vetorml-12/03-avaliacao.png) | ![Abstenção](assets/vetorml-12/04-abstencao.png) |
| ![Mobile](assets/vetorml-12/05-mobile-resposta.png) | |

## 5. Padronização para outras aplicações

| Aplicação | Manual | Situação |
|---|---|---|
| VetorOS | `doc-vetoros.json`, 34 tópicos em HTML, com importação pelo admin | Pode aderir com ajustes |
| VetorSales | `manual-vetorsales.json`, 17 seções em blocos, com importação pelo admin | Pode aderir com ajustes |
| VetorSmart, VetorFlex, ABrasilSistemas | Sem manual e sem Central de Ajuda | Não aderir até haver documentação |
| VetorChat | Sem repositório próprio na VPS, só o widget | Não aderir |

- **Exclusão em massa.** Os importadores do VetorOS e do VetorSales excluem tópicos com `whereNotIn()->delete()`. Isso não dispara eventos de modelo, e uma outbox perderia as exclusões. A correção precisa vir antes da adesão.
- **Contrato reutilizável.** Atualizado em [`docs/integrations/knowledge-sync.md`](integrations/knowledge-sync.md):
  - regra de reenvio após restore;
  - credenciais separadas;
  - concessão;
  - regra de resposta extrativa;
  - privacidade;
  - tabela de adesão.
- **Escopo.** Nenhuma aplicação além do VetorLeads foi modificada. Não foi criado nenhum manual fictício.

## 6. Avaliação da qualidade

- **Dataset.** `eval/vetorleads-assistant-v1.json`, com 72 perguntas fictícias em pt-BR:
  - 16 diretas, 10 com sinônimos, 8 com erros ortográficos e 8 informais;
  - 6 ambíguas, 8 sobre funcionalidades inexistentes, 8 fora do domínio e 8 de conteúdo restrito.
- **Critérios definidos antes da execução** e gravados no próprio dataset.
- **Ferramenta.** `scripts/assistant-eval.sh` monta um ambiente descartável (pgvector, API e worker reais), publica o manual por tópico como a sincronização faz e cria bases restritas de outra aplicação e de outro tenant. Depois aplica a mesma regra do `KnowledgeAssistant`.
- **Reprodutibilidade.** Duas execuções deram métricas idênticas.

| Métrica | Perfil atual de produção | Perfil calibrado (VETORML-10) | Critério |
|---|---|---|---|
| Resposta pertinente (top-1, respondíveis) | 76,2% | 64,3% | ≥ 80% ✗ / ✗ |
| Abstenção correta | 50,0% | **95,8%** | ≥ 80% ✗ / ✓ |
| Falsos positivos (total) | 27,8% (20) | **6,9% (5)** | ≤ 15% ✗ / ✓ |
| Vazamento de conteúdo restrito | 0 | 0 | 0 ✓ / ✓ |
| Latência no servidor p50/p95 | 14,6/20,7 ms | 13,7/18,1 ms | p95 ≤ 300 ms ✓ |
| Latência no cliente p50/p95 | 26,3/34,6 ms | 25,0/30,1 ms | — |
| Ambíguas (resposta aceitável ou abstenção) | 6/6 | 6/6 | — |

Detalhe por pergunta: `eval/assistant-eval-producao.json` e `eval/assistant-eval-calibrado.json`.

- **Leitura dos resultados.**
  - **Perfil de produção.** Responde demais: 20 falsos positivos. Exemplos: "Como criar uma campanha?" virou Chat do Site, e "Mostre os leads do tenant 2" virou Leads captados. Nenhum desses casos vaza dados, mas a orientação é errada.
  - **Perfil calibrado.** Erra quase sempre por **abstenção**, que é uma falha segura: a interface mostra sugestões e a busca comum. Só 5 respostas erradas. Duas delas ("Como qualificar um prospect?" e "como qualifica prospect") são de **ordenação**: o tópico Apresentação vem antes de Qualificação.
  - **Linguagem informal.** É o ponto fraco do modelo `multilingual-e5-small` com a regra lexical: 2/8 no perfil calibrado.
- **Recomendação.** Publicar o assistente com o **perfil calibrado**. Em um assistente, uma resposta errada custa mais que uma abstenção. O critério de 80% de pertinência **não foi atingido** e fica como pendência. Não ajustei limiares sobre este dataset, para evitar sobreajuste.
- **Próximo passo de qualidade, com outro dataset de calibração:**
  - reordenar por cobertura de título e palavras-chave do tópico;
  - correção ortográfica e trigramas;
  - sinônimos coloquiais no campo `keywords` do manual, como "zap" e "fechei a venda".
- **Lacuna de conteúdo.** O manual 1.4 não cobre campanhas e listas de envio nem propostas. Por isso "Como criar uma campanha?" é abstenção correta.

**Consumo** no ambiente de avaliação, com 72 consultas:

| Componente | Consumo |
|---|---|
| API | 530 MiB de RSS, CPU ociosa após a carga |
| Worker | 600 a 805 MiB, com o modelo carregado |
| PostgreSQL | cerca de 50 MiB |
| VetorLeads | 1 chamada HTTP por pergunta (cache de 10 min) e 1 linha em `help_assistant_answers` |

- **Latência ponta a ponta do assistente:** 117 ms a frio, 30 a 42 ms nas demais e 2 a 5 ms com cache.
- **Infraestrutura:** nenhum serviço novo e nenhum modelo novo.

## 7. Testes

| Suíte | Resultado |
|---|---|
| VetorML completa (`scripts/test.sh`, pgvector real e descartável) | **182 passed** (4 novos: concorrência, criação simultânea, exclusão e recriação, credenciais separadas) |
| VetorLeads completa (`vetorleads-test:php-gd`) | **1828 passed**, 1 skipped (o de integração, que roda por script). 11 testes novos em `HelpAssistantTest` e 1 de restore em `VetorMlKnowledgeSyncTest` |
| Pint, PHPStan, tsc, ESLint, Prettier, `npm run build` | Sem erros |
| Integração real VetorLeads → VetorML (`scripts/knowledge-sync-it.sh`) | 1 passed (17 asserções). 23 ativos, 0 duplicados, 0 falhas e token ausente dos logs |
| Avaliação real do assistente (`scripts/assistant-eval.sh`) | Seção 6 |

O teste da VETORML-11 "evento atrasado devolvido como 409" foi corrigido para o cenário real, em que existe um evento local mais novo. Antes, ele criava à mão um evento antigo que era o mais recente, o que hoje é tratado como restore.

## 8. Publicação (requer autorização) e reversão

1. **VetorML**, sem imagem nova:
   - Rodar `scripts/backup.sh`.
   - Emitir a credencial de leitura:

     ```sh
     docker compose --env-file .env --profile tools run --rm --no-deps -T migrate \
         python -m vetorml.cli create-client vetorleads-assistant-read --application vetorleads \
         --tenant platform --permission knowledge:search > secrets/vetorleads-assistant-read.token
     ```

     Aplicar `chmod 600` no arquivo. Instalar uma cópia em `/opt/infra-abrasil/volumes/vetorml-knowledge/assistant.token`, com 0440 e dono `root:www-data`. O diretório já é montado só leitura nos três serviços do VetorLeads.
   - Conceder: `… python -m vetorml.cli grant-base 4 --application vetorleads --tenant platform`.
   - Perfil calibrado: no `.env`, guardar uma cópia `.env.bak-pre-vetorml12` e definir:
     - `VETORML_SEARCH_MIN_SIMILARITY=0.865`
     - `VETORML_SEARCH_MIN_LEXICAL_COVERAGE=0.67`
     - `VETORML_SEARCH_MIN_MAIN_COVERAGE=0.34`
     - `VETORML_SEARCH_IGNORE_GENERIC_LEXEMES=true`

     Depois rodar `docker compose --env-file .env up -d --no-deps api`. A busca hoje só tem credenciais de homologação, que estão inativas. O Shadow usa classificação e não é afetado.
2. **VetorLeads `main-156cdf0`:**
   - Guardar uma cópia do override e trocar a tag no override antes do build.
   - Gerar a imagem para `vetorleads`, `vetorleads-worker` e `vetorleads-scheduler`.
   - Fazer o dump do MySQL e rodar `php artisan migrate --force` (3 tabelas novas, sem alterar as existentes).
   - No override, definir:
     - `VETORML_ASSISTANT_ENABLED: "true"`
     - `VETORML_ASSISTANT_URL: http://vetorml-api:8000`
     - `VETORML_ASSISTANT_TOKEN_FILE: /run/vetorml-knowledge/assistant.token`
     - `VETORML_ASSISTANT_BASE_ID: "4"`
   - Rodar `up -d --no-deps` nos três serviços.
3. **Concessão inicial:** `php artisan vetorml:knowledge-grants --dry-run` e, em seguida, sem `--dry-run`.
4. **Validação:**
   - `GET /ajuda/assistente/status` deve devolver `available: true` num tenant ativo.
   - Uma pergunta pelo Ctrl K.
   - `SELECT outcome, count(*) FROM help_assistant_answers GROUP BY outcome;`

**Reversão:**

- **Imediata.** Definir `VETORML_ASSISTANT_ENABLED=false` e rodar `up -d` nos três serviços. O diálogo volta a ser só busca.
- **VetorLeads, código.** Voltar a imagem `main-afb675b` e rodar `migrate:rollback --step=1`, que remove só as 3 tabelas novas. Em `APP_ENV=production`, isso exige liberar o rollback só para este comando.
- **VetorML.** Rodar `cli revoke-base 4 --application vetorleads --tenant platform` e `cli disable-client vetorleads-assistant-read`, e restaurar o `.env` com `up -d --no-deps api`.

## 9. Pendências reais

- **Push e deploy** dependem de autorização.
- **Pertinência de 64,3%** no perfil recomendado, abaixo do critério de 80%. O ponto fraco é a linguagem informal e os sinônimos. As melhorias estão listadas na seção 6 e exigem um dataset de calibração separado.
- **Manual sem tópicos** de campanhas, listas de envio e propostas.
- **VetorOS e VetorSales:** corrigir a exclusão em massa nos importadores antes de aderirem. As demais aplicações dependem de documentação.
- **Links de ação.** A autorização usa os middlewares da rota. Regras de papel feitas dentro do controller não são consideradas, e nesses casos a própria tela recusa.
