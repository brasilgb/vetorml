# VETORML-07 — Integração operacional em Shadow Mode

**Status em 30/11/2026 — parcialmente concluída.** A integração foi implementada e testada localmente. O piloto real, a publicação do manual e a coleta de dados reais aguardam autorização e homologação operacional.

## Ambiente

A auditoria foi feita em `/opt/infra-abrasil`. O VetorML já estava na imagem `vetorml-api:0.6.0-825e03f`, com API, worker e PostgreSQL saudáveis. A API retornou 200 em `/health` e `/ready` no schema `0005_supervised_feedback`, e 401 nas rotas de classificação e decisão sem credencial. A supervisão e a geração estavam desativadas. O worker do VetorLeads, na imagem `vetorleads:main-d1fc9ed`, alcançou `vetorml-api:8000` pela rede privada. A fila Laravel usa banco e tinha zero registros pendentes na amostra. O cliente síncrono legado estava sem configuração efetiva. O ambiente de produção preservou as imagens, o banco e a rede existentes.

O volume persistente do PostgreSQL é `vetorml_pgdata`. O pool efetivo tem 5 conexões mais 5 de overflow. A API compartilha a rede privada da infraestrutura com o VetorLeads e o banco permanece na rede interna do projeto VetorML. O limite efetivo de classificação e decisão era de 300 requisições por minuto por credencial. Nenhum segredo foi registrado.

## VetorLeads

- `app/Services/VetorMl/ShadowClient.php` e `config/services.php` usam configuração exclusiva do piloto, lista explícita de tenants, Bearer, `X-Tenant-ID`, `X-Request-ID`, chave de idempotência e HTTP com 1 s para conexão e 3 s no total.
- `app/Services/Inbox/InboxIntake.php` agenda e-mail e WhatsApp recebidos após commit, usando a fila assíncrona existente. Mensagens de remetentes automáticos e de conversas já em spam ficam fora do piloto. A resposta do VetorML é usada apenas para observabilidade. A decisão fica no VetorML com intenções principal e secundárias, score, evidências, estratégia, revisão, versões e tempo.
- `app/Jobs/EvaluateVetorMlShadow.php` protege o payload com criptografia, revalida a autorização e descarta tarefas vencidas após cinco minutos. Falhas transitórias recebem até três tentativas e um período de espera por tenant. Erros de publicação da fila são registrados sem interromper a operação principal.
- `app/Services/Inbox/InboxOrganizer.php` e `app/Models/InboxAuditLog.php` registram mudanças humanas para spam, desfazer spam e restauração da lixeira na trilha existente. O evento guarda canal, conversa, operador, data e resultado observado como sinal implícito. Respostas, associação a prospect e encaminhamento também são candidatos quando houver atribuição verificável. Corrigir uma intenção exige confirmação explícita via curadoria. A correlação da ação de conversa com uma decisão individual e o envio do feedback confirmado à API ficam pendentes.
- `tests/Feature/InboxOrganizationTest.php` verifica o agendamento de e-mail e WhatsApp autorizados, bloqueio de outro tenant, ausência de chamadas HTTP no recebimento, autenticação, mascaramento de endereço e chave estável.

O piloto mascara padrões de URLs, e-mails e números, limita a amostra a mil caracteres e dispensa anexos, identificadores de remetente e histórico. O mascaramento é parcial. Antes do piloto, aprovar a finalidade, os tenants e a retenção. A proposta é expirar a entrada da fila em cinco minutos, purgar de forma controlada tarefas falhas e usar retenção inicial de 30 dias para rastros do piloto, com descarte por tenant validado antes da coleta. Uso para treinamento exige autorização separada e curadoria. A fila, os logs e os dados de avaliação devem permanecer com acesso restrito.

## Base documental

`scripts/prepare-vetorleads-manual.py` converte o JSON oficial da ajuda do VetorLeads em Markdown e produz um manifesto de origem, escopo de aplicação, revisão, publicação e SHA-256. A revisão 1.4 de 04/11/2026 contém 23 tópicos publicados. O Markdown gerado tem SHA-256 `60d500c3c1ac750cc511ef0eecb320b059edf840a905e664b9f3a09e3981cec4`.

A API de conhecimento existente recebe Markdown, TXT e PDF textual. Usar uma base privada da aplicação `vetorleads`, com `external_id=vetorleads-manual` e os campos do manifesto. Conferir checksum, versão, processamento do worker, pesquisa híbrida e desativação pela API. Reimportar o mesmo arquivo deve reutilizar a versão. A suíte existente cobre escopos, deduplicação, atualização, instruções documentais tratadas como dados e busca com abstenção. A indexação do manual específico ainda está pendente.

## Testes e monitoramento

| Verificação | Resultado |
| --- | --- |
| VetorLeads, suíte em SQLite de teste | 1.795 testes e 17.436 asserções |
| VetorML, suíte com PostgreSQL e pgvector descartáveis | 164 testes em 39,27 s |
| Recuperação híbrida no corpus de teste existente | Top 3 em 32/32 consultas respondíveis, com abstenção em 6/6 consultas sem resposta e 3/32 com resposta |
| Carga HTTP isolada, 120 decisões sintéticas em cerca de 30 s | 120 respostas 200, 3,99 req/s, p50 24,66 ms, p95 34,66 ms e p99 70,46 ms |
| Recursos no teste de carga | 2,67 s de CPU da API, RSS pontual de 596,80 MiB e 1 conexão PostgreSQL aberta na amostra ao fim da carga |
| Autorização no ambiente descartável | Credencial autorizada recebeu 200. A mesma credencial para outro tenant recebeu 403 |
| Falha induzida do banco descartável | Decisão e prontidão passaram de 200 para 503 e voltaram a 200 |
| Amostra de produção, CPU e memória | API 0,20% e 527,5 MiB. Worker VetorML 0,00% e 482 MiB. Banco 5,70% e 44,68 MiB. Worker VetorLeads 0,00% e 48,39 MiB |

As 48 respostas 429 da VETORML-06 vieram da última fase de uma sequência de quatro lotes com a mesma credencial. O token bucket compartilha o limite entre classificação e decisão, com recarga ao longo do tempo. O pool chegou a dez conexões nessa fase, porém o 429 sai do limitador da credencial com `Retry-After`. A nova carga abaixo da taxa de reposição não gerou 429. Ela não mede saturação do pool nem capacidade máxima da VPS. Os limites permaneceram iguais.

Usar os eventos `vetorml.shadow.evaluated`, `vetorml.shadow.rejected`, `vetorml.shadow.timeout` e `vetorml.shadow.dropped` para volume, latência, erros, intenção e revisão. O VetorML mantém as decisões para distribuição de intenções e estratégias inconclusivas e cobertura simulada. Correlacionar feedback confirmado pelo trace antes de calcular divergência. Filas, conexões e recursos tiveram apenas verificação pontual. Ainda falta validar séries temporais e alertas em piloto real.

## Publicação, reversão e avaliação

Os commits locais são `699a16b` e `f1f5d77` no VetorLeads e `78d3eca` no VetorML. A publicação do VetorLeads e a criação de credenciais de produção ficaram pendentes. Para o piloto, manter o cliente síncrono legado desativado, configurar `VETORML_SHADOW_ENABLED`, `VETORML_SHADOW_URL`, `VETORML_SHADOW_TOKEN` e `VETORML_SHADOW_TENANTS`, com credencial restrita a `decisions:evaluate` e aos mesmos tenants autorizados. Se houver recuperação documental, habilitar `knowledge:search` com acesso apenas à base aprovada. Homologar ida e volta com dados sintéticos antes da coleta.

A primeira reversão do consumidor é desligar a flag, recarregar a configuração da aplicação e reiniciar os workers para revalidar os jobs restantes. Se for preciso reverter a imagem do VetorLeads, tratar primeiro os jobs que dependem da classe nova. Não há migration do VetorLeads nesta entrega. Para o VetorML, o backup anterior foi restaurado em PostgreSQL descartável e atualizado a `0005_supervised_feedback`. A imagem `vetorml-api:0.2.0` retornou 200 em saúde e prontidão contra esse schema. O ensaio cobre compatibilidade básica. A API de decisões só deve receber tráfego com uma versão que ofereça o contrato atual. Preservar backup e volume, desativar o consumidor antes de voltar à imagem precedente e validar saúde, worker e contratos aplicáveis antes de retomar tráfego.

Ainda não há conjunto independente de mensagens reais autorizadas. Preparar um manifesto com autorização, canal, conversa pseudonimizada, janela, tenant, rótulos confirmados e revisão humana. Separar os conjuntos por conversa, período e tenant conforme o desenho amostral. Congelar o teste e medir macro F1, precisão e recall por intenção, matriz de confusão, intenções secundárias, cobertura, falsos positivos críticos, abstenção e recuperação documental. Manter os critérios anteriores e o classificador supervisionado e a geração desativados. Nenhuma ação comercial foi executada pelo Shadow Mode e não houve push.
