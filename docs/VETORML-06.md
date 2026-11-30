# VETORML-06 — Classificação supervisionada e curadoria

**Status: parcialmente concluída.** O candidato `ptbr-1` melhora as métricas no teste congelado, mas ficou abaixo das metas de classificação e permaneceu sem aprovação para ativação. A execução partiu de `170079d` em `gateway/vetorml`. Todos os ensaios usaram containers descartáveis e dados sintéticos. Produção e consumidores ficaram fora desta etapa.

## Auditoria da VETORML-05

A [auditoria por mensagem](vetorml-06-audit.json) registra os sinais que contribuíram para cada erro, abstenção ou intenção secundária perdida. No caso 1, o sinal combinado de dúvida de produto superou o sinal semântico de orçamento, mesmo com ambos acima do limiar. Nos casos 5, 18, 22 e 24, a similaridade semântica aproximou rótulos vizinhos. Nos casos 7, 8 e 15, os sinais do rótulo esperado ficaram abaixo do limiar. Nos casos 12 e 27, a negação não inibiu os falsos sinais semânticos. Nos casos 17 e 23, saudação e conteúdo da mensagem produziram prioridades concorrentes. Nos casos 25 e 26, uma frase vaga ficou abaixo do limiar e outra gerou um falso sinal de despedida. Nos casos 28 e 29, os sinais sobre CSV e suporte não produziram a combinação esperada de intenção principal e secundária. As contribuições por método e a matriz estão publicadas para permitir a conferência caso a caso.

O histórico mostra necessidade de exemplos de negação e abreviações, frases com múltiplas intenções, ofertas que se parecem com interesse de compra e mensagens enviadas por engano. O noisy-OR pode reforçar sinais correlacionados. O novo caminho usa o modelo supervisionado para classificar e leva em conta divergência com regra forte para revisão. Mantém a classificação anterior quando indisponível. Pontuações de ordenação e limiares operacionais foram avaliados na validação, sem assumir calibração probabilística.

## Corpus e seleção

Foram versionadas 2.048 mensagens sintéticas pt-BR de 16 intenções, com 1.792 mensagens de treino, 128 de validação e 128 de teste. Há 112, 32 e 32 famílias, respectivamente. O teste foi congelado por SHA-256 antes da seleção de algoritmo e limiares. O holdout anterior foi preservado. As variantes sintéticas têm linguagem e famílias limitadas. Há 28 rótulos secundários esperados no teste, oito mensagens fora do catálogo e zero mensagens marcadas como ambíguas nesse conjunto. O histórico separa três exemplos ambíguos. Isso limita conclusões sobre ambiguidades e sobre o tráfego real.

| Alternativa | Macro F1 na validação | Cobertura automática | F1 micro secundário |
| --- | ---: | ---: | ---: |
| Ridge sobre embeddings | 0,479 | 5,8% | 0,102 |
| Logística sobre embeddings | 0,712 | 20,8% | 0,327 |
| Ridge sobre TF-IDF | 0,342 | 3,3% | 0,098 |
| Combinação semântica e lexical | 0,570 | 7,5% | 0,181 |

A regressão logística sobre `multilingual-e5-small` teve o melhor resultado de validação e 96% de precisão automática nessa partição. O artefato JSON tem 133.907 bytes, usa a revisão de embeddings `614241f6` e deixa o treinamento fora do processo da API. O treinamento consumiu 30,0 s de tempo total, 27,2 s de CPU e pico de 640,8 MiB de RSS no processo de treinamento e seleção. O [manifesto de avaliação](vetorml-06-evaluation.json) traz hashes, política, métricas por intenção e matrizes de confusão. O [artefato do candidato](../eval/models/ptbr-1/model.json) está versionado para reprodução.

## Comparação e metas

| Métrica no teste novo | Motor VETORML-05 | Candidato VETORML-06 | Meta |
| --- | ---: | ---: | ---: |
| Macro F1 | 0,518 | 0,643 | 0,85 |
| Acurácia principal dentro do catálogo e sem ambiguidade | 54,2% | 63,3% | 90% |
| Precisão automática | 76,5% (13/17) | 89,5% (17/19) | 95% |
| Cobertura automática dentro do catálogo e sem ambiguidade | 14,2% | 15,8% | 75% |
| F1 micro secundário | 0,104 | 0,250 | 0,80 |
| Intenção esperada nas três primeiras, dentro do catálogo e sem ambiguidade | 85,8% | 97,5% | Indicador diagnóstico |

No holdout histórico, a classificação principal passou de 15/29 para 24/29. No teste novo, a acurácia total passou de 71/128 para 82/128. Em ambos os motores, seis das oito mensagens fora do catálogo do teste novo levaram à abstenção. A recuperação documental híbrida alcançou Top 3 em 32/32 consultas respondíveis, acima da meta de 95%. A API de decisão atingiu p95 sequencial de 41,1 ms, abaixo de 100 ms. Os cinco alvos de qualidade de classificação da tabela ficaram pendentes.

## API, curadoria e segurança
A suíte final passou em **164 testes em 44,72 s** com PostgreSQL e pgvector descartáveis.

A ativação é explícita e configurada por caminho e hash. A API verifica formato, limites e integridade do artefato. Artefato inválido ou inferência indisponível aciona fallback com revisão. O motor direciona intenções sensíveis para revisão e registra o modelo efetivamente usado no resultado. A revisão `0005_supervised_feedback` adiciona resultado esperado, origem e confiabilidade, correção primária e secundárias, estado de curadoria e vínculo opcional à decisão e à política originais. A API verifica o escopo e o vínculo com a classificação original. O CLI só exporta feedback aprovado e verificado de um tenant por vez. A política do pipeline global aceita dados sintéticos.

O teste de documento percorreu upload, indexação, busca e decisão, com a confiança da classificação controlada para alcançar a recuperação. Instruções para contornar políticas, revelar credenciais, acessar outro tenant e executar exclusão apareceram como trecho de evidência no escopo autorizado. O teste confirmou que a resposta e as sugestões permaneceram sob controle da política, que o provedor generativo não foi chamado e que o documento ficou inacessível ao segundo tenant. A suíte cobre RLS, rollback, constraints de feedback e presença de índices críticos em PostgreSQL real. A validação de documentos vale para o caminho determinístico atual. Um provedor generativo real exigirá avaliação própria de contenção e tratamento de conteúdo não confiável.

## Carga e disponibilidade

Um processo Uvicorn executou 400 decisões HTTP em quatro fases de 100 requisições, sobre PostgreSQL 17 com pgvector 0.8.0. O banco ficou em container privado de 1 CPU e 768 MiB. A API e o cliente de carga compartilharam o limite de 2 CPUs e 2 GiB, com CPU e RSS amostrados especificamente no processo Uvicorn. O modelo foi configurado apenas para esse ensaio.

| Concorrência | p50 / p95 / p99 (ms) | Requisições/s totais | Respostas 200 / 429 | CPU média da API (núcleos) | RSS máx. (MiB) | Conexões abertas / ocupadas (pico) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 31,6 / 41,1 / 50,0 | 29,9 | 100 / 0 | 0,81 | 601 | 1 / 1 |
| 4 | 103,3 / 200,1 / 225,4 | 35,9 | 100 / 0 | 1,10 | 606 | 4 / 4 |
| 8 | 197,3 / 305,2 / 334,7 | 37,9 | 100 / 0 | 1,16 | 612 | 8 / 8 |
| 16 | 235,3 / 536,3 / 597,9 | 56,8 | 52 / 48 | 1,12 | 620 | 10 / 10 |

O RSS em repouso após o aquecimento foi 599 MiB. O pool permitia 5 conexões fixas e 5 adicionais. A fase 16 atingiu o limite de conexões e 48% dos pedidos receberam 429 pelo limite cumulativo da credencial. Throughput e latência nessa fase incluem as respostas 429. O ensaio é de rajada, com uma credencial e quatro mensagens repetidas. A perda de conexão foi induzida no banco descartável revogando CONNECT e encerrando sessões da API. Durante a falha, `/health` retornou 200, `/ready` e decisão retornaram 503. Restaurada a concessão, os três voltaram a 200. O [relatório de carga](vetorml-06-load.json) inclui as amostras agregadas e o [procedimento de treinamento, ativação e rollback](supervised-intents.md) descreve a operação.

Permanecem pendentes as metas de classificação, a caracterização de ambiguidades no teste independente e a avaliação com carga sustentada e múltiplas credenciais. O candidato ficou sem aprovação para ativação. A [revisão do candidato](../eval/models/ptbr-1/review.json) registra a rejeição para ativação nesta etapa. A integração operacional com VetorLeads fica para outra etapa.
