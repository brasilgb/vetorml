# VETORML-08 — Homologação operacional e ativação controlada

**01/12/2026 · Parcialmente concluída.** O VetorLeads foi publicado na VPS, o manual oficial está indexado no VetorML e a integração passou na homologação com dados de teste. A autorização para processar mensagens reais segue pendente. Há zero tenants habilitados e zero credenciais ativas no VetorML.

## Versões e backups

| Componente | Estado verificado |
| --- | --- |
| VetorLeads, worker e scheduler | `vetorleads:main-6d03dee`, digest `sha256:ec9a657c556293228a6f306309827275b8a5e8a6f696803f71f1625915ed5a0e`. Inclui `699a16b`, `f1f5d77` e o controle por credencial de tenant em `6d03dee`. |
| VetorML API e worker | `vetorml-api:0.6.0-825e03f`, versão de runtime já em operação. Os commits `78d3eca` e `c376499` adicionam o preparador local do manual e documentação. |
| Bancos | MySQL 8.4 e PostgreSQL 17 com pgvector 0.8.0. Nenhuma migration executada nesta etapa. O VetorML está em `0005_supervised_feedback`. |
| Backups | `backups/vetorml08-20261201/vetorleads.sql.gz` e `vetorml.pgdump`, com hashes conferidos em `SHA256SUMS`. O diretório inclui os overrides Compose anteriores. |
| Restauração | O MySQL descartável restaurou 83 tabelas e 83 registros históricos de migration. As imagens de rollback e atual exibiram 81 migrations presentes em cada imagem e zero pendentes. No PostgreSQL descartável, a revisão, a extensão, o modelo ativo e a distância vetorial foram confirmados. |

Foram recriados apenas app, worker e scheduler do VetorLeads. O Nginx recarregou a configuração e devolveu HTTP 200 em `/login`. Os três containers do VetorLeads e os três do VetorML ficaram saudáveis. `/health` e `/ready` do VetorML retornaram 200 a partir do worker do VetorLeads. API, worker e banco do VetorML têm zero portas publicadas no host. O Compose passou em `docker compose config -q`. Os commits permanecem locais, sem push. A geração e o artefato supervisionado estão desativados. O Shadow Mode não aplica decisões, envia respostas, bloqueia contatos, apaga mensagens ou treina modelos.

## Manual oficial

A base `4` é privada da aplicação `vetorleads`. O documento `9`, versão `1`, está `ready` com 23 tópicos da revisão 1.4 de 04/11/2026, 139 fragmentos e checksum `60d500c3c1ac750cc511ef0eecb320b059edf840a905e664b9f3a09e3981cec4`. O job `16` foi concluído em 12,49 s. O manifesto registra o arquivo-fonte `gateway/vetorleads/docs/manual/vetorleads-manual.json`, a revisão e o checksum da origem. O reenvio idêntico reutilizou a versão e dispensou novo job. A versão inicial é a única versão publicada.

A pesquisa híbrida retornou evidências sobre instalação da extensão AB Prospect, cadastro de produtos e serviços e primeiro acesso e configuração da empresa. A pergunta sobre a órbita de Tritão obteve abstenção. A concessão documental foi feita ao escopo de teste `vetorml08-test`. As credenciais temporárias foram removidas.

### Contrato para publicação de outros manuais

Cada aplicação mantém a fonte oficial no próprio repositório e publica em uma base de escopo `application`. VetorOS, VetorSales, VetorSmart, VetorFlex, VetorChat e ABrasilSistemas podem adotar o contrato abaixo quando suas integrações forem autorizadas.

1. Gerar um documento e um manifesto com identificador externo estável, aplicação, escopo, título, formato, fonte, revisão, URI e SHA-256. Usar uma base de escopo `tenant` para documentação privada de cliente.
2. Enviar o arquivo e os metadados por `POST /v1/knowledge/documents` com credencial de publicação. Reusar o identificador externo para atualizar. Conteúdo idêntico reaproveita a versão. Acompanhar o job e confirmar a versão ativa antes de validar a busca.
3. Conceder leitura e busca por aplicação e tenant conforme necessidade. Registrar a versão, o job, o checksum e os resultados de consultas representativas e de abstenção.
4. Desativar um documento retirado de circulação com `DELETE /v1/knowledge/documents/{document_id}` e verificar sua ausência na busca. Revogar concessões que deixarem de ser necessárias.

## Homologação e curadoria

- VetorLeads passou em 1.796 testes e 17.442 asserções. A suíte de organização da Central passou em 15 testes e 298 asserções. Ela cobre entrada dos canais, agendamento, autorização, mascaramento, ações humanas e leitura da credencial por tenant sem reinício. A VETORML-07 registrou 164 testes do VetorML com PostgreSQL e pgvector descartáveis.
- Em um processo de homologação iniciado dentro do container publicado, uma fila SQLite descartável recebeu três jobs após commit. O worker consumiu todos e fez três chamadas autenticadas ao VetorML. Os dois jobs idênticos de e-mail compartilharam o trace `19289998-6d9a-4991-b981-b0498e730414`. O WhatsApp obteve o trace `774173ac-406f-4a2e-8d36-b90eb8ee6ba0`. A intenção foi `solicitacao_orcamento` e a estratégia `human_handoff`. Não houve encaminhamento efetivo.
- Outro ensaio no worker registrou duas decisões inconclusivas e confirmou HTTP 403 para tenant fora da concessão. A busca do manual ocorreu em chamadas próprias da API de conhecimento. Essas duas decisões escolheram esclarecimento e retornaram zero referências.
- A fila descartável com respostas simuladas comprovou tratamento de 429 com `Retry-After`, 503, falha de conexão, descarte após três tentativas e consumo após recuperação. A queda real e a recuperação de PostgreSQL foram validadas no ensaio isolado da VETORML-07. Ainda falta repetir indisponibilidade real, timeout de rede e reinício do consumidor em um ensaio completo com provedores externos de teste.
- Feedback de classificação `1` passou de `pending` a `approved` via CLI e ficou vinculado aos traces da classificação e da decisão. A operação de curadoria usa `feedback-list --status pending --application vetorleads` e `feedback-review ID --approve|--reject --reviewer OPERADOR`. Priorizar inconclusivas, correções reportadas, divergências, intenções raras e casos com impacto comercial. Não foi usada a opção de promoção a exemplo. Os sinais `folder_spam`, `folder_not_spam` e `folder_restored` permanecem em `inbox_audit_logs` com `result=implicit_signal`. A correlação de uma mudança na conversa com a decisão de uma mensagem e a confirmação em um clique pela Central seguem pendentes.

## Monitoramento

A consulta por tenant no PostgreSQL encontrou quatro decisões, duas em `vetorml08-test` e duas em `2147483647`, ambas usadas nos ensaios. Foram observadas duas intenções de orçamento, duas inconclusivas e um feedback aprovado de teste. Em produção, a amostra encontrou zero jobs Shadow pendentes, zero jobs Shadow na tabela de falhas, zero eventos implícitos desde o primeiro deploy da etapa e um documento publicado. Houve um job de ingestão concluído e zero pendentes. Com zero tenants habilitados, houve zero mensagens reais elegíveis ao Shadow Mode na amostra. As latências HTTP de 52,68 a 98,28 ms correspondem às três chamadas da fila de teste. Não há amostra real para percentis, divergências ou taxa de 429 do piloto.

| Serviço | CPU | Memória |
| --- | ---: | ---: |
| API VetorML | 0,18% | 558,1 MiB |
| Worker VetorML | 0,20% | 547,5 MiB |
| Banco VetorML | 0,05% | 48,37 MiB |
| VetorLeads | 0,01% | 42,02 MiB |
| Worker VetorLeads | 0,00% | 44,16 MiB |

Usar `docker stats --no-stream` para recursos, `vetorml.cli queue-status` para ingestão e as tabelas Laravel `jobs` e `failed_jobs` para profundidade e falhas dos payloads com `EvaluateVetorMlShadow`. Consultar `vetorml.decisions` por aplicação, tenant e período para intenções, inconclusivas e durações, e `vetorml.classification_feedback` para confirmação e divergências explícitas. Os avisos `vetorml.shadow.rejected`, `vetorml.shadow.timeout` e `vetorml.shadow.dropped` cobrem falhas operacionais. O evento de sucesso usa nível `INFO`; o nível geral do VetorLeads é `warning`. As contagens de elegibilidade, as divergências entre ação humana e decisão individual e os alertas em série temporal precisam de validação operacional antes do piloto.

## Ativação e desativação

A busca por nome contendo ABrasil no VetorLeads não identificou um tenant interno. Confirmar o ID e o vínculo com o responsável antes de qualquer autorização. O diretório `/opt/infra-abrasil/volumes/vetorml-shadow` é privado, vazio, ignorado pelo Git e montado somente para leitura em app, worker e scheduler. O arquivo `<tenant_id>.token` autoriza exclusivamente o tenant correspondente. A elegibilidade é conferida ao receber e ao executar o job. Alterar a credencial por tenant dispensa recriação dos containers.

1. Registrar autorização, origem, ID do tenant, finalidade, janela e retenção. Conferir que o ID pertence à própria ABrasilSistemas.
2. Em `gateway/vetorml`, usar `docker compose --env-file .env run --rm --no-deps -T migrate python -m vetorml.cli create-client NOME --application vetorleads --tenant ID --permission decisions:evaluate --permission classification:classify`. Redirecionar a saída a um arquivo temporário protegido com `umask 077`, sem imprimir a credencial. Para recuperação documental, acrescentar `knowledge:search` e conceder somente a base aprovada ao tenant com `grant-base 4 --application vetorleads --tenant ID`.
3. Preparar o arquivo dentro do diretório montado com nome temporário, dono `root`, grupo numérico `33` e modo `0440`. Renomear para `ID.token` no mesmo diretório. Conferir acesso pelo usuário `www-data` e a autorização efetiva do ID. Monitorar os primeiros traces e o fluxo comercial.
4. Para desligar, remover o marcador do tenant por renomeação atômica e desativar a credencial na API com `disable-client NOME`. Jobs pendentes revalidam a autorização. Uma chamada em curso pode terminar antes da revogação. Revogar a concessão da base com `revoke-base 4 --application vetorleads --tenant ID` se o acesso foi concedido só para o piloto.

## Rollback e pendências

Primeiro desligar o tenant pelo procedimento anterior. Para voltar à VETORML-07 publicada, usar o override em `backups/vetorml08-20261201/docker-compose.override.f1f5d77.yml` como referência para reverter os três serviços do VetorLeads. Preservar outras edições feitas no Compose desde o deploy. Para voltar ao início da etapa, a imagem `vetorleads:rollback-vetorml08` foi reconstruída do commit `d1fc9ed` e testada contra o MySQL restaurado. A imagem de execução anterior tinha ID `sha256:c2d7f748a7fb654903bb9df51a8cf97e797df0478a5f87e99d5ca55b3ecf700b` e o Docker não conseguiu atribuir uma tag a esse ID. Antes de voltar ao `d1fc9ed`, conferir que os jobs Shadow foram drenados, pois essa versão não contém a classe. Aplicar com `docker compose up -d --no-deps --no-build --wait vetorleads vetorleads-worker vetorleads-scheduler`, recarregar o Nginx e validar saúde, login, fila e prontidão. Nenhuma reversão de schema é necessária. Para reverter apenas a publicação do manual, revogar concessões e desativar o documento pela API. As restaurações existentes são insumos de recuperação de desastre.

A validação com provedores de teste em uma única execução de ponta a ponta, a correlação dos sinais humanos por mensagem e a validação dos indicadores em piloto seguem abertas. O piloto real depende da identificação e autorização expressa do tenant.
