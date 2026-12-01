# VETORML-18 — Atendimento comercial, contexto e atribuição

O adendo do `correio.md` define o escopo vigente. A resposta comercial autônoma a e-mails recebidos saiu do escopo. O atendimento automático do WhatsApp permanece sujeito às flags e políticas comerciais.

## 1. Sugestões comerciais por e-mail

**Implementado.** A ingestão IMAP mantém a identificação e a classificação de mensagens. O job consulta as fontes comerciais existentes e grava uma sugestão na Central para o vendedor enviar com um clique, editar ou descartar. Pedidos de atendimento humano são encaminhados à equipe. Mensagens automáticas, spam e descadastramentos ficam fora da geração de sugestões.

A resposta SMTP exige um operador autenticado e preserva a conversa, com `Message-ID`, `In-Reply-To` e `References`. O lock da conversa e a chave de idempotência protegem o envio manual contra concorrência e duplicidade. O tratamento de registros históricos com resultado SMTP incerto continua disponível. Campanhas, follow-ups e sincronização IMAP mantêm seus fluxos.

Arquivos alterados no VetorLeads no commit `854fee0`

- `app/Jobs/SuggestConversationReply.php` persiste a sugestão e encaminha o atendimento humano.
- `app/Services/CommercialKnowledge/CommercialAutoReply.php` mantém a automação das conversas de WhatsApp e do widget.
- `app/Services/Inbox/InboxThreadList.php` apresenta a sugestão de e-mail como atendimento humano.
- `app/Services/TenantSmtp.php` exige o operador no envio da resposta.
- `tests/Feature/MailInboxTest.php` verifica a exibição, as três ações, a ausência de envio na ingestão, o encadeamento SMTP e a idempotência.

## 2. Contexto comercial multicanal

**Implementado sobre os registros persistentes do MySQL.** A Central recupera a conversa relacionada quando um mesmo lead tem e-mail e WhatsApp inequívocos no tenant. O contexto inclui resumo da última interação, intenção, próxima ação e indicação de atendimento humano, e reutiliza o produto, a etapa e a proposta do CRM. A prévia do outro canal aparece no atendimento; a conversa pode ser aberta diretamente quando está na lista atual. Dúvidas e objeções ficam no histórico da conversa e nas classificações já registradas. Uma conversa de e-mail ligada a um prospect pode passar a herdar o lead em novos recebimentos após a conversão, mediante correspondência inequívoca. O contexto não cruza identidades ambíguas ou tenants.

O teste exercitou os dois sentidos na Central, com outro tenant usando o mesmo contato e com um número duplicado dentro do tenant ativo. Arquivos principais: `app/Services/Inbox/{CommercialConversationContext,InboxThreadList}.php`, `app/Models/Lead.php`, `app/Services/Mail/ProspectMatcher.php`, `app/Http/Controllers/SupportInboxController.php`, `resources/js/pages/support-inbox/index.tsx` e `tests/Feature/MailInboxTest.php`. Commit `7316faa`.

## 3. Atribuição comercial

**Implementada com a evidência disponível no CRM e nos canais.** Os indicadores de vendas fechadas incluem participação por e-mail, WhatsApp, automação, atendimento humano e respostas a campanhas de e-mail. A correlação usa o lead ou o prospect que deu origem ao lead, a resposta vinculada à campanha e os registros de envio confirmados pelo provedor. Cada oportunidade conta uma vez por indicador e pode aparecer em mais de um. O valor vem do fechamento comercial registrado por um operador. O CRM não tem um registro de recebimento financeiro associado à venda, por isso o indicador de receita recebida permanece sem valor. As mensagens WhatsApp ficam atribuídas ao canal e à participação comprovada. Campanha de WhatsApp exige um identificador de campanha vinculado à abordagem, que o fluxo atual de envio do tenant não grava.

Ao fechar uma oportunidade, quando há uma única conversa correlacionada com uma avaliação elegível, o VetorLeads envia o sinal `commercial_won` ao trace existente. A chave de evento de feedback permite reentrega sem duplicidade. O VetorML grava o sinal com isolamento por tenant e o exclui do dataset de triagem. O teste confirmou fechamento repetido, envio ao trace correto, contagem única mesmo com múltiplas interações e ausência de receita sem prova de pagamento.

Arquivos principais no VetorLeads: `app/Services/{CommercialAttribution,CommercialMetrics}.php`, `app/Http/Controllers/CommercialClosureController.php`, `app/Services/VetorMl/ShadowClient.php`, `resources/js/components/commercial-summary.tsx` e `tests/Feature/CommercialCycleTest.php`. Commit `7316faa`. No VetorML: `app/vetorml/{api/decisions,dataset}.py`, `migrations/versions/0008_commercial_feedback.py`, especificação OpenAPI e testes correspondentes. Commit `3203222`.

## 4. Homologação automatizada

As duas variantes em `tests/Feature/CommercialKnowledgeTest.php` cobrem prospect, vínculo ao CRM, abordagem, resposta recebida, classificação, preço oficial, resposta comercial, qualificação, negociação, proposta, venda, atribuição e feedback. No e-mail, uma campanha autorizada abre a conversa e o operador envia a sugestão pela Central. No WhatsApp, o webhook assinado aciona a resposta automática via WAHA simulado. Os indicadores registram participação humana no e-mail e automática no WhatsApp. A conversão de prospect para lead ocorre no início das duas variantes porque as abordagens usam o lead como destino.

Na árvore de trabalho existente, a suíte do VetorLeads teve 1.860 testes aprovados, 18.083 asserções e um teste optativo ignorado. Na revisão isolada `854fee0`, 61 testes passaram com 607 asserções. O build Vite e a checagem TypeScript passaram. Os testes de e-mail cobrem falha SMTP, mensagem automática, descadastramento, pedido de atendimento humano, lock concorrente, duplicidade e isolamento. Os cenários de falha do VetorML e do WAHA são cobertos pelos testes do VetorLeads. Na rodada anterior, 192 testes do VetorML passaram em PostgreSQL com pgvector descartável, incluindo reversão e reaplicação de migrations. O adendo não alterou o código ou as migrations do VetorML.

## Publicação e homologação real

A publicação aguarda autorização expressa do administrador. Os commits são locais. Nenhuma mensagem real foi enviada. As configurações e as bases de produção ficaram sem alterações. Imagens definitivas, backup operacional, publicação, smoke tests e a prévia e eventual correção da mensagem #19 no tenant 1 continuam vinculados à janela de publicação. A validação de entrega em caixas reais ou dispositivos exige autorização específica para mensagens reais.

A revisão do VetorLeads para publicação é `854fee0`, e a API do VetorML inclui o contrato de feedback do commit `3203222`. O adendo não acrescenta migrations. Em uma publicação autorizada, a API do VetorML precisa aceitar `commercial_won` antes da troca dos workers do VetorLeads. O rollback pode restaurar as imagens anteriores e conservar a migration aditiva de feedback. Manter as flags de resposta comercial automática desligadas nos serviços de produção e preservar a configuração vigente de Shadow Mode. O procedimento da VETORML-17 documenta backup, restauração ensaiada e prévia do comando `mail-inbox:reprocess-correlation 1 19`. Aplicar a correção somente se essa prévia confirmar o prospect #182 no tenant 1. Depois de aplicar, conferir o assunto decodificado na Central, o vínculo com o prospect e a ausência de uma conversão em lead causada pelo reprocessamento. [Procedimento de publicação da VETORML-17](VETORML-17.md)
