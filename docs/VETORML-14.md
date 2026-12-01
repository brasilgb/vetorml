# VETORML-14 — Atendimento comercial inteligente integrado ao VetorLeads

**01/12/2026 · Implementado e testado localmente. Sem push, sem deploy e sem mudança de flags de produção.**
Commit local: VetorLeads `53807ce`. O VetorML não precisou de código novo; as bases privadas por tenant
(`scope=tenant`) e a busca híbrida existentes já atendem.

## 1. Auditoria inicial e estado real da produção

| Item | Estado conferido em 01/12/2026 |
|---|---|
| Imagens | VetorLeads `main-c38b55d`, VetorOS `main-05b16a18`, VetorSales `main-248d3d4`, VetorML `0.13.0-24c306c`; todos `healthy` |
| Tenants VetorLeads | só o tenant 1 (ativo, sem sandbox); modo **assistido**, IA comercial **desligada**, 2 produtos e 6 produtos de atendimento |
| Shadow | ativo no tenant 1 (25%, 60/h), só e-mail alimenta |
| Assistentes do manual | **ligados** nos três apps (VetorLeads, VetorOS e VetorSales) |
| Perfil de busca do VetorML | **expansão de consulta + correção ortográfica + título 0,02 ligados** |

**Contradições do relatório VETORML-13 (resolvidas na errata do `VETORML-13.md`):**

1. A seção "Pendências" dizia que os assistentes do VetorOS e do VetorSales "continuam desligados". Eles foram
   ligados no mesmo dia (~18:12, autorizado). O estado real é **ligado** para todos os tenants.
2. A seção "Qualidade" dizia que "o perfil seguro publicado continua" porque o top-1 ficou em 74,1%. O perfil
   novo foi ligado depois, por autorização (~18:11). O estado real é **perfil novo ligado**, abaixo do critério
   de 80% e aceito conscientemente; a reversão está documentada.

**O que já existia e foi reaproveitado:** CRM e funil, cadastro de produtos com preço oficial e desconto
máximo (RETOMADA-05), Central de mensagens única (WhatsApp WAHA, e-mail e widget), triagem comercial por
regras, três níveis de atendimento (manual, assistido e automático), sugestão por modelo e por IA, IA
comercial com fatos aprovados, carteira de tokens, limites e bloqueio pós-geração, transferência humana,
descadastramento, follow-ups, propostas com aceite, pausa geral da automação, Shadow Mode e eventos para o n8n.

**O que faltava para a jornada:** conhecimento comercial por empresa indexado no VetorML, respostas
aprovadas, origem e confiança verificáveis, trilha das decisões, ações na sugestão (descartar, regenerar e
avaliar), aprendizado controlado, automático restrito a intenções autorizadas e intenções da jornada
(saudação, funcionalidades, teste, contratação, suporte e spam).

## 2. Funcionalidades implementadas (VetorLeads)

### Base comercial por empresa (`app/Services/CommercialKnowledge`)

- **`CommercialKnowledgeCatalog`.** Monta os documentos a partir dos cadastros existentes, sem nenhum cadastro novo:
  - empresa: descrição, horário, políticas, condições de pagamento e validade;
  - produtos (`ProspectProduct`) e produtos de atendimento (`ChatProduct`);
  - perguntas frequentes da IA comercial, um documento por pergunta (bloco cuja primeira linha termina em "?");
  - respostas aprovadas.

  **Preço nunca vai para o índice.**
- **`CommercialKnowledgeSync`.** Compara os cadastros com o último estado e grava a outbox numa transação. A reconciliação é idempotente.
  - Entrega um evento por documento (o mais recente); o id do evento é a `source_version`.
  - Trata `409 stale` com rebase único após restore e faz retentativa exponencial para 429/5xx/conexão.
  - Erros de configuração (401/403/404/422) ficam como `failed`, sem retentativa; `--retry-failed` reenvia.
- **`CommercialKnowledgeClient`.** Cada tenant usa a **própria credencial**, `<dir>/<tenant>.token`, concedida só a ele.
  - A base privada (`scope=tenant`, slug `comercial`) é criada sob demanda.
  - A busca é restrita a essa base.
  - Tem cache invalidado a cada publicação e circuito que abre após 5 falhas por 60 s.
  - O VetorLeads nunca escreve no PostgreSQL.
- **Gatilhos.** Salvar ou excluir produto, produto de atendimento, resposta aprovada ou as chaves de FAQ, políticas, horário, descrição e política comercial agenda `SyncCommercialKnowledge`. O job é único por tenant e roda depois do commit.
- **Comando** `vetorml:commercial-knowledge`, com as opções:
  - `--reconcile`, `--publish`, `--retry-failed` e `--dry-run`;
  - `--status`: documentos, versão e decisões por tenant, sem conteúdo;
  - `--prune`.
- **Agendamento.** `--publish` a cada minuto e `--reconcile` de hora em hora, só com a flag; `--prune` diariamente às 03:45.

### Motor híbrido (`CommercialResponder`)

A classificação, a decisão e a execução ficam separadas:

- `CommercialTriage` classifica;
- `CommercialResponder` decide o texto, a origem, a confiança e se a resposta pode ser automática;
- `SupportAutomation` ou o operador enviam.

Ordem de decisão:

1. **Silêncio** para descadastramento, spam e mensagens não comerciais.
2. **Dados oficiais lidos agora do MySQL:** preço (`price_cents` e unidade) e teste (`trial_days`). Vêm do produto de interesse do lead ou do único produto ativo; com vários produtos e lead sem produto, o preço **não é presumido**.
3. **Busca na base comercial do tenant.** Uma resposta aprovada (com intenção compatível) ou uma FAQ encontrada gera uma resposta com o **texto relido da fonte oficial**. O fragmento indexado nunca é usado.
4. Resumo do produto para pedidos de informação ou funcionalidade (confiança média).
5. Modelo padrão por intenção (confiança baixa).
6. **IA generativa** (provedores existentes, carteira e limites por tenant): só no modo assistido, só quando a base terminou no modelo padrão e quando o operador pede **Regenerar**.

**Confiança, por sinais verificáveis e não pela pontuação do motor:**

- **Alta:** dado oficial, ou resposta aprovada ou FAQ no topo da busca, com intenção resolvida por regra.
- **Média:** evidência sem essas garantias, ou IA.
- **Baixa:** modelo padrão.

Mensagens são tratadas como dados. A consulta ao VetorML sai sem e-mail, telefone ou link.

### Assistente na Central (sem segunda central)

- O cartão da sugestão mostra:
  - a origem, por exemplo "Preço oficial do produto" ou "Pergunta frequente";
  - um **indicador discreto de confiança**, com cor e texto;
  - a marcação **atendimento automático/humano**.
- Ações: **Enviar** (um clique), **Editar** (leva ao compositor e registra a edição), **Descartar**, **Regenerar** (quando há IA), útil/ruim.
- Depois de enviar uma sugestão, um toast oferece **"Guardar na base"**, que cria uma resposta **candidata**.
- **Configurações › Atendimento inteligente** ganhou:
  - a seção **Respostas comerciais aprovadas**: candidatas para aprovar ou arquivar, aprovadas, nova resposta;
  - o estado da base comercial;
  - a ativação explícita **"Responder sozinho com a base aprovada"**, com os assuntos autorizados.

  O usuário nunca configura prompts, modelos, embeddings ou limiares.

### Modos de atendimento

- **Manual** e **Assistido** não mudaram; o assistido continua sendo o padrão.
- O **automático controlado** exige quatro condições ao mesmo tempo:
  - `VETORML_COMMERCIAL_AUTO_REPLIES=true` no servidor;
  - empresa no modo Automático;
  - ativação explícita da empresa;
  - intenção autorizada, entre saudação, informação, funcionalidades, teste, preço e demonstração (padrão: saudação, informação e funcionalidades).
- A resposta automática também precisa de:
  - confiança alta, de fonte oficial (resposta aprovada, FAQ, preço ou teste);
  - conversa sem operador e sem descadastramento;
  - contato conhecido no WhatsApp;
  - limites de 3 por conversa por hora e 20 por empresa por minuto.
- Negociação, desconto, proposta, aceite, reclamação, suporte, pedido de humano e mensagens ambíguas **nunca** saem sozinhos.
- Operador assumindo a conversa e a pausa geral da automação interrompem na hora.
- A resposta sai pelo canal oficial da automação existente: outbox do WAHA ou mensagem do widget.
- **E-mail permanece assistido** nesta etapa.

### CRM, rastreabilidade e aprendizado controlado

- **`commercial_suggestions`** guarda, para cada sugestão:
  - intenção e origem da intenção;
  - origem da resposta, confiança e evidência (chave, documento, versão e pontuação);
  - versão do conhecimento (hash dos documentos sincronizados) e perfil de busca (modelo@revisão);
  - próxima ação, motivo de bloqueio e resultado (`pending`, `sent`, `edited`, `discarded`, `superseded`, `auto_sent`);
  - avaliação, quem decidiu e quando.
- O texto final só é guardado quando editado, e por 90 dias.
- Enviada ou automática, a sugestão gera uma nota no histórico do lead com intenção, origem, confiança e próxima ação, sem repetir o texto.
- Os botões de próxima ação, follow-up, preparar proposta, aceite e recusa continuam sendo os existentes. Nada no CRM é alterado sozinho.
- Uma resposta aprendida vira **candidata do próprio tenant**. Só entra nas sugestões depois de aprovada e nunca é compartilhada.

### Classificação

`CommercialTriage` ganhou as intenções saudação, funcionalidades, teste gratuito, contratação, suporte técnico e
spam. Spam não recebe sugestão nem evento para o n8n.

## 3. Fluxo comercial validado (simulado)

Os testes de `tests/Feature/CommercialKnowledgeTest.php` usam um VetorML **simulado** em memória, que valida a credencial × tenant e mantém bases, documentos, versões e busca por palavras. Também simulam o WAHA e a IA (`FakeCommercialAiProvider`).

Passos validados:

1. Lead do CRM com produto de interesse.
2. Mensagem pelo WhatsApp (webhook WAHA assinado).
3. Intenção identificada.
4. Consulta de preço, respondida com o preço oficial (R$ 199,00 por mês).
5. Consulta de funcionalidade, respondida com a FAQ relida do MySQL.
6. Sugestão na Central com confiança e origem.
7. Envio com edição, gerando a nota no CRM.
8. "Guardar na base", que cria uma candidata.
9. Aprovação da candidata, que passa a ser indexada.

No automático, há uma resposta automática única mesmo com o evento WAHA repetido. Proposta, aceite e
fechamento usam o fluxo existente (`ProposalJourneyTest`, verde na suíte).

**Testes reais não foram feitos.** Não houve envio para leads, conexão com caixa de e-mail nem WhatsApp real. A
homologação real depende do tenant de homologação, da credencial e dos recursos externos (ver §7).

## 4. Evidências da interface

As capturas foram feitas numa instância descartável (SQLite) com dados sintéticos.

| Tela | Arquivo |
|---|---|
| Sugestão com preço oficial, confiança alta, enviar, editar, descartar e avaliar | `assets/vetorml-14/01-sugestao-preco-oficial.png` |
| Negociação: modelo padrão, confiança baixa, atendimento humano | `assets/vetorml-14/02-negociacao-atendimento-humano.png` |
| Respostas aprovadas e candidata aprendida, automático explícito | `assets/vetorml-14/03-respostas-aprovadas.png` |
| Celular (390 px) | `assets/vetorml-14/04-mobile-sugestao.png` |

Observação: a Central usa `crypto.randomUUID`, que só existe em HTTPS ou localhost. Isso já era assim antes
desta etapa e não afeta produção, que usa HTTPS.

## 5. Resultados dos testes

- **VetorLeads, suíte completa:** 1841 passed e 1 skipped.
- **Testes novos:** 12, com 138 asserções. Cobrem:
  - base sem preço e reconciliação idempotente;
  - isolamento entre tenants, inclusive credencial de um tenant usada com outro (403, nada gravado);
  - retentativa com o VetorML fora e recuperação;
  - erro de configuração sem retentativa;
  - preço oficial e FAQ sem fragmento do índice;
  - circuito aberto mantendo a Central funcional;
  - trilha completa das ações do operador;
  - automático com envio único;
  - bloqueios: limite, contato desconhecido, pausa geral e operador;
  - prompt injection sem condição inventada;
  - ações isoladas por tenant;
  - regenerar.
- **Classificação em dataset independente** (`tests/Fixtures/commercial-intents-v1.json`, 130 mensagens, 21
  rótulos e 6 ambíguas): **124/130 = 95,4%**, acima do critério de 80%.
  - Medida uma única vez; as regras não foram ajustadas depois.
  - Ressalva: o conjunto foi escrito pela mesma equipe que escreveu as regras, então a taxa tende a ser otimista. A medida real virá do feedback humano em produção.
  - Erros: "Faz controle financeiro?" → nulo; "Como faço para testar?" → nulo; "Está acima do meu orçamento" → proposta; "Dá para fazer um preço melhor?" → preço; "Dá para incluir mais um item?" → nulo; "👍" → nulo.
- **Nenhuma** invenção de preço ou condição, nenhum vazamento entre tenants, nenhum envio duplicado e nenhum envio automático sem autorização nos testes.
- **Pint, PHPStan (projeto inteiro), tsc, ESLint, Prettier e build do Vite:** sem erros.

## 6. Consumo de recursos

- **Sem modelo novo, sem serviço novo e sem IA obrigatória.** A busca usa a API e o modelo de embeddings existentes do VetorML.
- **Custo por mensagem comercial:**
  - no máximo uma busca (cache de 5 min, p95 de busca medido na VETORML-13: 52 ms);
  - 1 a 2 consultas MySQL de leitura;
  - nenhuma chamada de IA quando a base resolve.
- **Indexação.** Cada tenant tem poucos documentos (empresa, produtos, FAQ e respostas), reindexados só quando mudam. O limite de escrita do VetorML (30/min) é respeitado pela outbox.
- **Containers no momento do relatório:**
  - `vetorml-api` 528 MiB e `vetorml-worker` 657 MiB, ambos de 1 GiB;
  - VetorLeads, cada container abaixo de 50 MiB;
  - host com 9 GiB disponíveis.

## 7. Pendências reais

- **Deploy e credenciais.** Nada foi publicado. A credencial comercial por tenant e o tenant de homologação precisam ser criados no deploy (§8).
- **Homologação real** (WhatsApp, e-mail, proposta, aceite e fechamento com mensagens reais). Depende de:
  - um número e uma sessão WAHA de teste;
  - uma caixa de e-mail de teste;
  - autorização.

  Os dados comerciais da ABrasilSistemas também precisam ser cadastrados no tenant de homologação (produtos com preço, FAQ e respostas).
- **E-mail automático.** Continua só assistido; a resposta automática por e-mail não foi implementada.
- **Calibração com dados reais.** A confiança "alta" depende de a resposta aprovada ou a FAQ estar no topo da busca. Os limiares de evidência são os do perfil de busca em produção. Acompanhar `outcome` e `rating` (`vetorml:commercial-knowledge --status`) antes de autorizar o automático.
- **Resultado comercial na trilha.** A coluna `commercial_result` existe, mas ainda não é preenchida a partir de propostas e aceites.
- **Erros conhecidos de classificação** (§5). Corrigir com um conjunto de calibração separado, sem reutilizar o de avaliação.
- **n8n.** Não houve integração nova: o controle continua no VetorLeads e os eventos existentes seguem iguais.

## 8. Plano de deploy e rollback (exige autorização explícita)

Deploy:

```sh
cd /opt/infra-abrasil
# 0. backup
docker compose exec -T mysql sh -c 'mysqldump -uroot -p"$MYSQL_ROOT_PASSWORD" --single-transaction vetorleads' | gzip > backups/vetorleads_pre_vetorml14_$(date +%Y%m%d-%H%M%S).sql.gz
cp docker-compose.override.yml docker-compose.override.yml.bak-$(date +%Y%m%d)-vetorml14
# 1. imagem candidata (git archive não sobrescreve tags fixadas) e override para main-53807ce
(cd gateway/vetorleads && git archive 53807ce | docker build -t vetorleads:main-53807ce -)
# editar override: vetorleads, vetorleads-worker e vetorleads-scheduler -> vetorleads:main-53807ce
docker compose up -d --no-deps vetorleads vetorleads-worker vetorleads-scheduler
docker compose exec -T vetorleads php artisan migrate --force   # 1 migração (4 tabelas + 1 coluna)
docker compose exec -T nginx nginx -s reload
```

Com a flag desligada, a única mudança visível é a Central: trilha, confiança, descartar e avaliar, além das
intenções novas.

Para ligar a base comercial (por tenant, autorizado):

```sh
cd gateway/vetorml
docker compose --env-file .env run --rm migrate python -m vetorml.cli create-client vetorleads-comercial-<T> \
  --application vetorleads --tenant <T> --permission knowledge:manage --permission knowledge:write \
  --permission knowledge:read --permission knowledge:search > secrets/vetorleads-comercial-<T>.token
install -m 0440 -o root -g 33 secrets/vetorleads-comercial-<T>.token /opt/infra-abrasil/volumes/vetorml-commercial/<T>.token
# override (vetorleads, worker e scheduler): VETORML_COMMERCIAL_ENABLED: "true",
#   VETORML_COMMERCIAL_TENANT_TOKEN_DIRECTORY: /run/vetorml-commercial  (volume ./volumes/vetorml-commercial:/run/vetorml-commercial:ro)
docker compose exec -T vetorleads php artisan vetorml:commercial-knowledge --tenant=<T> --reconcile --publish
docker compose exec -T vetorleads php artisan vetorml:commercial-knowledge --status
```

O automático controlado só é ligado depois da homologação: `VETORML_COMMERCIAL_AUTO_REPLIES: "true"` e a
ativação na tela, pela empresa.

**Rollback:**

- **Imediato:** pausa geral da automação na Root, ou `VETORML_COMMERCIAL_AUTO_REPLIES: "false"`.
- **Base:** `VETORML_COMMERCIAL_ENABLED: "false"` e `up -d --no-deps` nos três serviços; as sugestões voltam aos modelos padrão.
- **Credencial:** `disable-client vetorleads-comercial-<T>` e remover `<T>.token`.
- **Completo:**
  1. restaurar o override `.bak-…-vetorml14` (imagem `main-c38b55d`);
  2. `php artisan migrate:rollback --step=1` (no APP_ENV de produção, rodar só esse comando com override);
  3. ou restaurar o dump.
