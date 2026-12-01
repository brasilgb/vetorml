# VETORML-18 — Atendimento comercial, contexto e atribuição

O `executed.md` anterior registrava a VETORML-17. O `correio.md` local passou para a VETORML-18 e tem SHA-256 `56c1610017335c2e962d86505db8a007db27a8a7826b474365ca6ccfc4235fbb`. A versão de `correio.md` no HEAD da infraestrutura ainda tem o título VETORML-10.

## 1. Atendimento comercial por e-mail

**Implementado e testado com SMTP simulado.** A ingestão IMAP alimenta a classificação já usada pela Central. O job consulta o motor comercial existente, que usa dados oficiais do produto e conhecimento do tenant. A política exige intenção autorizada, confiança alta, automação liberada no servidor e no tenant, contato identificado, caixa de entrada sem operador e SMTP habilitado e validado. As respostas seguem na mesma conversa, com novo `Message-ID`, `In-Reply-To`, `References` e `Auto-Submitted: auto-replied`. A resposta herda produto, lista e execução de campanha quando registrados no original.

A chave de idempotência é exclusiva por mensagem recebida. Os envios manuais e automáticos compartilham o lock da conversa. A oposição no CRM, a supressão da lista, mensagens automáticas e os limites do atendimento são verificados antes do envio. Uma falha ambígua fica registrada como `uncertain`, com encaminhamento para a equipe e bloqueio de reenvio da mesma resposta. SMTP aceito registra o aceite do servidor. Pedidos de atendimento humano aparecem em andamento para a equipe.

Arquivos principais no VetorLeads: `app/Jobs/SuggestConversationReply.php`, `app/Services/CommercialKnowledge/{CommercialAutoReply,CommercialResponder}.php`, `app/Services/TenantSmtp.php`, `app/Services/Mail/MailIngestor.php` e `tests/Feature/MailInboxTest.php`. Commit `7316faa`.

## 2. Contexto comercial multicanal

**Implementado sobre os registros persistentes do MySQL.** A Central recupera a conversa relacionada quando um mesmo lead tem e-mail e WhatsApp inequívocos no tenant. O contexto inclui resumo da última interação, intenção, próxima ação e indicação de atendimento humano, e reutiliza o produto, a etapa e a proposta do CRM. A prévia do outro canal aparece no atendimento; a conversa pode ser aberta diretamente quando está na lista atual. Dúvidas e objeções ficam no histórico da conversa e nas classificações já registradas. Uma conversa de e-mail ligada a um prospect pode passar a herdar o lead em novos recebimentos após a conversão, mediante correspondência inequívoca. O contexto não cruza identidades ambíguas ou tenants.

O teste exercitou os dois sentidos na Central, com outro tenant usando o mesmo contato e com um número duplicado dentro do tenant ativo. Arquivos principais: `app/Services/Inbox/{CommercialConversationContext,InboxThreadList}.php`, `app/Models/Lead.php`, `app/Services/Mail/ProspectMatcher.php`, `app/Http/Controllers/SupportInboxController.php`, `resources/js/pages/support-inbox/index.tsx` e `tests/Feature/MailInboxTest.php`. Commit `7316faa`.

## 3. Atribuição comercial

**Implementada com a evidência disponível no CRM e nos canais.** Os indicadores de vendas fechadas incluem participação por e-mail, WhatsApp, automação, atendimento humano e respostas a campanhas de e-mail. A correlação usa o lead ou o prospect que deu origem ao lead, a resposta vinculada à campanha e os registros de envio confirmados pelo provedor. Cada oportunidade conta uma vez por indicador e pode aparecer em mais de um. O valor vem do fechamento comercial registrado por um operador. O CRM não tem um registro de recebimento financeiro associado à venda, por isso o indicador de receita recebida permanece sem valor. As mensagens WhatsApp ficam atribuídas ao canal e à participação comprovada. Campanha de WhatsApp exige um identificador de campanha vinculado à abordagem, que o fluxo atual de envio do tenant não grava.

Ao fechar uma oportunidade, quando há uma única conversa correlacionada com uma avaliação elegível, o VetorLeads envia o sinal `commercial_won` ao trace existente. A chave de evento de feedback permite reentrega sem duplicidade. O VetorML grava o sinal com isolamento por tenant e o exclui do dataset de triagem. O teste confirmou fechamento repetido, envio ao trace correto, contagem única mesmo com múltiplas interações e ausência de receita sem prova de pagamento.

Arquivos principais no VetorLeads: `app/Services/{CommercialAttribution,CommercialMetrics}.php`, `app/Http/Controllers/CommercialClosureController.php`, `app/Services/VetorMl/ShadowClient.php`, `resources/js/components/commercial-summary.tsx` e `tests/Feature/CommercialCycleTest.php`. Commit `7316faa`. No VetorML: `app/vetorml/{api/decisions,dataset}.py`, `migrations/versions/0008_commercial_feedback.py`, especificação OpenAPI e testes correspondentes. Commit `3203222`.

## 4. Homologação automatizada

As duas variantes em `tests/Feature/CommercialKnowledgeTest.php` completaram a jornada com prospect, vínculo ao CRM, abordagem, resposta recebida, classificação, preço oficial, resposta comercial, qualificação, negociação, proposta, venda, atribuição e feedback. A variante de e-mail usou uma campanha autorizada e SMTP simulado. A de WhatsApp usou os endpoints WAHA simulados e o webhook assinado. A conversão do prospect para lead ocorreu no início das duas variantes, pois essas abordagens usam o lead como destino. Os cenários de falha do VetorML e do WAHA foram cobertos separadamente pelos testes existentes. Os testes de e-mail verificaram falha SMTP, resultado incerto, mensagem automática, descadastramento, atendimento humano, lock concorrente, duplicidade e isolamento.

- Jornadas integradas de e-mail e WhatsApp: 2 testes, 37 asserções.
- VetorML: 192 testes em PostgreSQL com pgvector descartável, incluindo reversão e reaplicação de migrations.
- Frontend: build Vite e checagem TypeScript concluídos.
- VetorLeads na árvore de trabalho existente: 1.860 testes passaram, com 18.012 asserções. Um teste optativo de integração externa ficou fora desta rodada.
- VetorLeads em cópia isolada do commit `7316faa`: 87 testes de e-mail, conhecimento, automação, ciclo comercial e relatórios passaram, com 783 asserções.

## Publicação e homologação real

A publicação aguarda autorização expressa do administrador. Os commits são locais. Nenhuma mensagem real foi enviada. As configurações e as bases de produção ficaram sem alterações. Imagens definitivas, backup operacional, publicação, smoke tests e a prévia e eventual correção da mensagem #19 no tenant 1 continuam vinculados à janela de publicação. A validação de entrega em caixas reais ou dispositivos exige autorização específica para mensagens reais.

Em uma publicação autorizada, a API do VetorML precisa aceitar `commercial_won` antes da troca dos workers do VetorLeads. O rollback pode restaurar as imagens anteriores e conservar a migration aditiva de feedback. O procedimento da VETORML-17 documenta backup, restauração ensaiada e prévia do comando `mail-inbox:reprocess-correlation 1 19`. Aplicar a correção somente se essa prévia confirmar o prospect #182 no tenant 1. [Procedimento de publicação da VETORML-17](VETORML-17.md)
