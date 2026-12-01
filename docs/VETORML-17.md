# VETORML-17 — Execução parcial

O `correio.md` da raiz mudou da VETORML-16, registrada no `executed.md` anterior, para a VETORML-17. A versão em `HEAD` na raiz é a VETORML-10. O arquivo local executado tem SHA-256 `7534924e667afae9161aced4658c718c1265abc24fdddd4fe4771f51c11a18b9`.

## Correções implementadas

- O VetorLeads decodifica assuntos e nomes de remetentes com palavras MIME codificadas. A regressão cobre UTF-8, ISO-8859-1, codificação Q e Base64. A importação conserva os valores selecionados dos cabeçalhos de origem em campo de auditoria. [RFC 2047](https://www.rfc-editor.org/info/rfc2047/)
- A importação normaliza identificadores de mensagem, resposta e referências. Uma resposta com mensagem anterior conhecida pode herdar a conversa mesmo com assunto diferente ou sem `References`. O sincronizador reconhece identificadores legados com e sem delimitadores, inclusive depois de mudança no UIDVALIDITY. A triagem trata relatórios de entrega e de confirmação de leitura como automáticos e aproveita a detecção anterior de mensagens automáticas.
- A correlação procura primeiro na conversa e depois pelo endereço no tenant. O vínculo com um prospect selecionado pode existir antes da conversão. A Central exibe o nome do prospect, sinaliza correspondências ambíguas e preserva o histórico vinculado quando o usuário remove a conversa da Central.
- O comando `mail-inbox:reprocess-correlation` recebe o tenant e o ID local da mensagem. A chamada padrão apresenta o resultado calculado. `--apply` grava o vínculo e o assunto decodificado para mensagens recebidas ainda sem vínculo. O comando preserva os vínculos existentes e opera sem enviar mensagens ou acionar a triagem novamente.

O cenário da mensagem #19 e do prospect #182 foi reproduzido com registros sintéticos. Uma consulta de somente leitura no tenant 1 confirmou o assunto MIME, o cabeçalho de resposta, a ausência de vínculo com lead e a correspondência única do endereço com o prospect #182. Os registros reais ficaram sem reprocessamento.

## Evidências

| Verificação | Resultado |
| --- | --- |
| Suíte VetorLeads | 1.850 testes passaram, 17.923 asserções. O teste optativo rodou separadamente |
| Integração de conhecimento | 1 teste passou, 17 asserções. 31 documentos ativos, zero duplicados ativos, zero fragmentos fora da versão atual e zero falhas de ingestão |
| E-mail, organização da Central e listas | 78 testes passaram, 620 asserções |
| VetorML com PostgreSQL e pgvector descartáveis | 191 testes passaram |
| Imagem VetorLeads | Build Vite passou dentro do Docker. Decodificação MIME confirmada em execução sem rede |
| MySQL 8.4 descartável | Migrations aplicadas. A migration `2026_12_04_100000_add_inbound_correlation_to_mail_messages` foi revertida e reaplicada |
| Restauração MySQL | Dump compactado restaurado em segunda base descartável. As 87 migrations e as três novas colunas foram verificadas |
| VetorLeads | Commits locais `6c7f2d4` e `4f70eae` |
| VetorML | Código da imagem no checkout `cc6dbb8` |

| Imagem local | Digest do índice OCI |
| --- | --- |
| `vetorleads:vetorml17-local` | `sha256:ae9a24a87cea15cc4090a338e4f7b718f719aef3f12011f60ad6310a060cc9ef` |
| `vetorml-api:vetorml17-local` | `sha256:2b0c129538410b7aac2dd9bd83fed0bc5de5365815ad14abb80f1f1686ffa091` |

A imagem do VetorLeads foi construída com as alterações locais de rodadas anteriores já presentes no checkout. O commit `4f70eae` acrescenta apenas testes após o build. O conteúdo da imagem deve ser reconciliado com uma árvore versionada reproduzível antes da publicação.

## Pendências técnicas

- Completar o envio automático comercial por e-mail com política de atendimento, validação, idempotência, resultado SMTP incerto e auditoria. O fluxo existente de sugestões permanece disponível.
- Completar a correlação com campanha, abordagem e proposta em toda a jornada, além de contexto persistente compartilhado com WhatsApp, proteção contra abordagens concorrentes e atribuição de venda e receita confirmada.
- Completar a homologação ponta a ponta dos dois canais com falhas externas e concorrência, validar a recuperação com dados operacionais e confirmar a restauração da Central após rollback.

## Estado operacional

Nenhuma mensagem real foi enviada. Não houve push, deploy, alteração de flags ou migration de produção. O serviço ativo confirmou Shadow com amostra de 25%, limite de 60 por hora e feedback ativo. A sincronização de conhecimento e a integração comercial estavam ativas. A variável de ambiente de respostas comerciais automáticas estava ausente e a configuração da aplicação usa desligado como padrão. VetorLeads web, worker e scheduler estavam saudáveis em `vetorleads:main-53807ce`. VetorML API e worker estavam saudáveis em `vetorml-api:0.13.0-24c306c` e o PostgreSQL também estava saudável.

## Comandos para uma publicação futura

A publicação depende da conclusão das pendências e de autorização. A sequência abaixo usa os comandos a partir de `/opt/infra-abrasil`. O backup fica fora do Git e deve ser restaurado primeiro em MySQL descartável para validação.

```bash
set -euo pipefail
umask 077
backup_dir="backups/vetorml17-$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$backup_dir"
cp -p docker-compose.override.yml "$backup_dir/docker-compose.override.yml"
docker compose images vetorleads vetorleads-worker vetorleads-scheduler > "$backup_dir/images.txt"
docker compose exec -T mysql sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysqldump -uroot --no-tablespaces --single-transaction --routines --events --triggers vetorleads' | gzip > "$backup_dir/vetorleads.sql.gz"
gzip -t "$backup_dir/vetorleads.sql.gz"
sha256sum "$backup_dir/vetorleads.sql.gz" > "$backup_dir/SHA256SUMS"
sha256sum -c "$backup_dir/SHA256SUMS"
```

Após validar a restauração e obter aprovação, atualizar as três referências de imagem do VetorLeads no override, pinando a candidata aprovada. Confirmar o resultado de `docker compose config --images` antes de aplicar a migration.

```bash
docker compose stop vetorleads-worker vetorleads-scheduler vetorleads
docker compose run --rm --no-deps --entrypoint php vetorleads artisan migrate --force
docker compose up -d --no-build --pull never --no-deps vetorleads vetorleads-worker vetorleads-scheduler
docker compose ps vetorleads vetorleads-worker vetorleads-scheduler
docker compose exec -T vetorleads php artisan migrate:status
docker compose exec -T vetorleads php artisan mail-inbox:reprocess-correlation 1 19
```

Se o resultado da última chamada corresponder ao prospect aprovado, a mesma chamada com `--apply` grava a correção. Se houver necessidade de rollback, parar os três serviços, restaurar o override guardado e executar `docker compose up -d --no-build --pull never --no-deps vetorleads vetorleads-worker vetorleads-scheduler`. A nova migration é aditiva. Só remover as novas colunas ou restaurar o dump quando necessário, após preservar as gravações posteriores ao corte.

## Ações exclusivas do administrador

- [ ] Aprovar a publicação da revisão homologada e a janela de mudança.
- [ ] Confirmar recebimento ou resposta em dispositivo real, se for exigida evidência operacional do WhatsApp.
- [ ] Aprovar separadamente qualquer ativação de respostas comerciais automáticas e documentar o escopo do tenant.
