# VETORML-04 — Motor central de decisões

VetorML 0.4.0 incorpora o motor decisório 1.0.0. A avaliação usa classificação e busca de conhecimento no mesmo processo. O resultado registra a intenção, a estratégia recomendada, o motivo, a necessidade de revisão, as versões aplicadas e o rastreamento. A aplicação consumidora valida a decisão e executa suas próprias operações.

## Resolução

1. Solicitações explícitas de atendimento humano (sinal `handoff_requested` ou intenção `atendimento_humano`), classificações sensíveis e políticas com revisão obrigatória recebem `human_handoff`.
2. A política efetiva é a primeira aplicável no tenant, depois na aplicação. Em cada escopo, a maior prioridade vence, com desempate por slug. As políticas globais correspondentes a qualquer intenção identificada acrescentam restrições cumulativas. Elas intersectam as estratégias e ações permitidas, exigem o maior limiar de confiança e podem vetar a geração.
3. Na ordem padrão, o motor tenta template aprovado, evidência de conhecimento, ação expressamente autorizada, esclarecimento, geração autorizada, encaminhamento humano e ausência de ação. Uma política pode ordenar as estratégias aplicáveis. Intenções com revisão pendente ou abaixo do limiar não liberam respostas factuais, geração ou ações. As pontuações são heurísticas.
4. Ações sugeridas precisam estar ativas no catálogo e permitidas pela política. Toda sugestão exige revisão. O catálogo admite expansão por administração do banco.

Templates usam somente as variáveis de escopo conhecidas `application`, `tenant_id`, `intent`, `channel` e `language`. Declare cada variável consumida pelo texto, por exemplo `"content":"Atendimento de ${application}","variables":["application"]`. A seleção considera idioma e intenção. A versão ativa mais recente de cada slug é elegível, com precedência de tenant, aplicação e global, nessa ordem. O cliente exibe templates, respostas e excertos como texto.

A busca usa bases autorizadas e retorna até cinco referências com evidência suficiente. Excertos literais de até 600 caracteres aparecem no campo `evidence_excerpts`. O banco de decisões guarda os identificadores das referências e recompõe os excertos sob o controle de acesso vigente. Consultas e replays de decisões com referências devolvem 404 se uma base perder acesso ou se o trecho sair da versão corrente.

## API e permissões

Envie o token Bearer e o cabeçalho `X-Tenant-ID` em todas as rotas.

| Rota | Permissões |
| --- | --- |
| `POST /v1/decisions/evaluate` | `decisions:evaluate` e `classification:classify`. Evidências requerem também `knowledge:search`. |
| `GET /v1/decisions/{trace_id}` | `decisions:read`. Decisões com evidência também exigem acesso ao conhecimento correspondente. |
| `POST /v1/decisions/{trace_id}/feedback` | `decisions:feedback`. Recebe `rating` entre `helpful`, `unhelpful`, `incorrect` e `escalation_needed`. |
| `GET /v1/decisions/policies`, `GET /v1/decisions/templates` | `decisions:manage` |
| `POST /v1/decisions/policies/{slug}`, `POST /v1/decisions/templates/{slug}` | `decisions:manage` e, para publicação no escopo de aplicação, `decisions:manage_application`. |

Para avaliar, envie `message` com `channel`, `context`, `language` e `handoff_requested` opcionais. O motor sempre usa o catálogo completo de intenções. O cabeçalho opcional `Idempotency-Key` aceita um identificador opaco de até 128 caracteres. A mesma chave e o mesmo corpo na mesma aplicação e tenant reutilizam a decisão. Um corpo diferente recebe 409. Uma transação grava classificação, decisão e uso do provedor. A chave não deve conter dados pessoais.

Para publicar políticas e templates, envie `scope` (`tenant` por padrão), `priority`, `active` e `config`. Cada publicação cria uma versão auditável. Para desativar um recurso, publique uma nova versão com `active: false`. A API só pode publicar para a aplicação autenticada e o tenant concedido. O papel migrador administra os registros globais em `vetorml.decision_policies` e `vetorml.decision_templates`, com `application_slug = ''`, `tenant_id = ''` e configuração nos mesmos formatos validados pela API. Publique a próxima versão por slug, mantendo as anteriores. As regras globais são somente leitura para a API.

## Provedor e persistência

O único provedor registrado é `simulated`, sob o contrato `GenerativeProvider`. A geração é desativada por padrão. Para exercitá-la em desenvolvimento, habilite `VETORML_GENERATIVE_ENABLED` e autorize `generative_response` e `allow_generative` na política. A execução limita concorrência, timeout e orçamento de saída. A resposta estruturada é validada contra o conjunto de referências encontradas. Com falha ou indisponibilidade, o motor continua com as estratégias restantes. O simulador recebe metadados de referências e produz uma resposta fixa. Os textos de esclarecimento, evidência e simulação são em português.

A migration `0004_decisions` cria políticas, templates, catálogo de ações, versões do motor, decisões, uso de provedor e feedback. As tabelas com dados de tenant têm RLS, e os privilégios de escrita da API são limitados a inserções. O worker não recebe privilégios novos. A decisão reutiliza a classificação existente e persiste a impressão digital da solicitação, o resultado e as referências. Mensagens, histórico, excertos e dados enviados ao simulador não são gravados no registro do provedor. As métricas registram status, estimativa de entrada e contagem declarada de saída.

## Validação desta etapa

A validação de código usa somente `tests/test_decisions_unit.py`, com dependências externas simuladas. Em homologação, executar os cenários preparados em `tests/test_decisions.py` e a ida e volta da migration em `tests/test_zz_migrations.py`. Validar também RLS e privilégios com papéis reais, replays concorrentes, revogação de bases e relevância de evidências com conteúdos anonimizados.
