# VETORML-05 — Homologação do núcleo

**Status** — parcialmente concluída. Referência inicial `97f7759` (VETORML-04). A homologação usou PostgreSQL 17 e pgvector 0.8.0 descartáveis, com os papéis do projeto, credenciais temporárias, sem portas publicadas e com somente loopback entre os containers de teste. Usou-se a imagem local de testes com o código, migrations e corpus desta revisão montados para leitura. Antes dos testes, a VPS tinha 9,9 GiB de memória disponível e 138 GB livres no sistema de arquivos. O PostgreSQL recebeu limite de 1 CPU e 768 MiB e a suíte recebeu 2 CPUs e 2 GiB.

## Evidências de testes

- Instalação desde banco vazio, ida e volta de `0004_decisions` e retorno das revisões anteriores até `0001_foundation`. A checagem de readiness fez uma operação vetorial real. A suíte também verificou embeddings de dimensão 384 e a rejeição de um vetor incompatível.
- Autenticação, escopos, RLS, conhecimento global concedido e bases privadas cobertos pelas suítes de autenticação e conhecimento. O papel da API tem `rolsuper=false` e `rolbypassrls=false`. Com pool de uma conexão, uma decisão foi visível apenas no escopo de origem, inclusive após trocar aplicação, tenant e voltar a uma sessão sem escopo.
- Idempotência de decisões com duas requisições simultâneas e conflito de payload com a mesma chave. Publicação concorrente de quatro versões de política e template. Consulta por trace e vínculo de feedback.
- Falha simulada antes do commit deixou as contagens de classificação e decisão intactas. Reenvio com a mesma chave gravou uma linha de cada.
- Testes existentes cobrem indisponibilidade de readiness, fallback e timeout do provedor simulado. O limite de 64 KiB para o corpo de decisões devolve 413.
- Os dois testes de contrato desatualizados na suíte inicial foram corrigidos para conferir a revisão vigente e as rotas atuais.

## Classificação e recuperação

O corpus [intent-holdout.json](../eval/intent-holdout.json) reúne 29 mensagens sintéticas pt-BR, incluindo abreviações, negação, erros de digitação, ambiguidade e intenções múltiplas. As métricas usam apenas a intenção principal, com a presença da secundária anotada em dois casos. O catálogo, limiares e modelo ficaram congelados durante a avaliação. Consulte a [matriz de confusão e métricas por intenção](vetorml-05-evaluation.json). Precisão e recall são indefinidos quando o denominador é zero. A taxa de falsos positivos é calculada por intenção sobre as amostras das demais classes. Considerou-se inconclusiva a decisão de esclarecimento ou sem ação.

O motor acertou 15 de 29 intenções principais (51,7%). Houve 14 decisões inconclusivas e 21 sinalizadas para revisão. Nenhuma das duas intenções secundárias esperadas apareceu. Spam teve 3/3 acertos, enquanto mensagem enviada por engano teve 0/3. Negação apareceu entre os erros envolvendo cancelamento. O corpus tem poucos exemplos por grupo, rótulos sintéticos e cobertura parcial do catálogo. Serve como linha de base. Uma calibração futura requer amostras distintas e revisão dos rótulos.

Na recuperação híbrida, a primeira posição foi relevante em 28 de 32 consultas e as três primeiras continham a evidência esperada em 32 de 32. Três consultas respondíveis ficaram abaixo do limiar de evidência e as seis consultas sem resposta esperada foram corretamente marcadas sem evidência. O teste inclui também os modos vetorial e textual no relatório JSON.

## Desempenho e operação

A latência ficou em 34,60 ms no p50, 45,56 ms no p95 e 48,37 ms no p99. O processo consumiu 0,857 s de CPU na amostra e atingiu 792,3 MiB de RSS na suíte. Na busca híbrida, p50 de 15,6 ms e p95 de 23,2 ms.

A latência sequencial da API de decisões incluiu classificação, persistência e o cliente de teste no mesmo processo. O p99 de 29 requisições é sensível a aquecimento e casos extremos. CPU é tempo de processo consumido durante essas chamadas, excluindo o PostgreSQL. O pico de memória é o máximo acumulado do processo de testes, com modelo e demais testes já executados. Os tempos de recuperação medem a etapa de busca informada pela API.

Os eventos de decisão registram trace, duração por etapa, fallback, revisão e consumo do provedor. O log de acesso usa o padrão da rota. Mensagem, trecho de evidência, tenant e nome do cliente ficam fora desses eventos de acesso e decisão. A contagem operacional pode ser derivada dos eventos de decisão concluída e dos status HTTP de acesso. CPU e memória podem ser coletadas pelos mecanismos Docker existentes.

## Pendências e integração

O [contrato Laravel](integrations/vetorleads.md) descreve shadow mode, escopos, indisponibilidade e feedback. A qualidade observada pede validação em shadow mode com amostra representativa antes de qualquer uso decisório. Permanecem pendentes a medição sustentada sob carga, a validação da coleta no monitoramento da VPS, a cobertura exaustiva de constraints e índices e um cenário integrado que injete instruções em documentos e verifique seu efeito até a resposta final. O motor atual usa referências e um provedor simulado, desabilitado por padrão. A curadoria supervisionada precisa de campos normalizados para resultado esperado e confiabilidade da origem.

Validação restrita ao ambiente descartável. Nenhuma alteração na aplicação VetorLeads ou implantação em produção.
