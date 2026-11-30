"""Corpus FICTÍCIO para testes e avaliação de recuperação (nenhum dado real de cliente).

Gera documentos nos seis formatos suportados. PDF e DOCX são montados em memória, sem dependências.
"""

from __future__ import annotations

import io
import json
import zipfile
from dataclasses import dataclass
from xml.sax.saxutils import escape


@dataclass(frozen=True)
class CorpusDoc:
    key: str
    filename: str
    fmt: str
    data: bytes
    scope: str  # global | application | tenant


VETORLEADS_MD = """# Manual do VetorLeads — Funil e qualificação

## Cadastro de leads

Cada lead representa um contato interessado. O cadastro exige nome e ao menos um meio de contato: telefone,
WhatsApp ou e-mail. Leads duplicados são identificados pelo telefone normalizado e pelo e-mail em minúsculas.

## Importação por planilha

A importação aceita arquivos CSV com codificação UTF-8 e separador ponto e vírgula. Cada arquivo pode ter no
máximo 5.000 linhas. Linhas com erro são listadas em um relatório para correção, e as demais são importadas.

## Pontuação de leads

O VetorLeads atribui uma pontuação de 0 a 100 a cada lead. A pontuação considera a origem do contato, a
quantidade de interações nos últimos 30 dias e o preenchimento do perfil. Leads acima de 70 pontos são
marcados como quentes e aparecem no topo da lista do vendedor.

## Distribuição automática

A distribuição automática entrega os novos leads aos vendedores em rodízio (round-robin). Vendedores em férias
ou marcados como ausentes ficam fora do rodízio. O gestor pode definir pesos diferentes por vendedor.

## Exportação de dados

Os leads podem ser exportados em CSV ou XLSX a partir da tela de relatórios. Somente usuários com perfil de
gestor podem exportar, e cada exportação fica registrada na auditoria.
"""

VETOROS_TXT = """PROCEDIMENTO DE BACKUP E RESTAURAÇÃO DO VETOROS

1. Rotina de backup
O VetorOS realiza cópias de segurança automáticas todos os dias às 02h30, no horário de Brasília.
As cópias ficam armazenadas por 14 dias em local separado do servidor principal.

2. Restauração de dados
A restauração deve ser solicitada ao suporte técnico pelo canal oficial de atendimento.
O prazo para concluir uma restauração é de até 4 horas úteis após a confirmação do pedido.
Antes de restaurar, o sistema gera uma cópia do estado atual para permitir reverter a operação.

3. Ordens de serviço
Uma ordem de serviço passa pelos estados aberta, em diagnóstico, aguardando peça, em reparo e concluída.
O cliente recebe uma notificação por WhatsApp a cada mudança de estado, quando o canal estiver conectado.
"""

SENHAS_HTML = """<!doctype html>
<html lang="pt-BR"><head><title>Política de senhas e acesso — ABrasilSistemas</title>
<style>body{font-family:sans-serif}</style>
<script>alert('ignorar: conteúdo executável não deve ser indexado');</script></head>
<body>
<h1>Política de senhas e acesso</h1>
<p>Esta política vale para todas as aplicações da ABrasilSistemas.</p>
<h2>Requisitos de senha</h2>
<p>A senha deve ter no mínimo 12 caracteres, combinando letras maiúsculas, minúsculas, números e símbolos.
Senhas usadas nos últimos 12 meses não podem ser repetidas.</p>
<h2>Autenticação em dois fatores</h2>
<p>A verificação em duas etapas é feita com um aplicativo autenticador (TOTP). Ela é obrigatória para
administradores e opcional para os demais usuários.</p>
<h2>Bloqueio de conta</h2>
<p>Após 5 tentativas de login incorretas, a conta fica bloqueada por 15 minutos. O desbloqueio antecipado só
pode ser feito por um administrador.</p>
<h2>Redefinição de senha</h2>
<p>O link de redefinição é enviado para o e-mail cadastrado e expira em 30 minutos.</p>
<noscript>texto oculto que não deve ser indexado</noscript>
</body></html>
"""

FATURAMENTO_JSON = {
    "title": "Perguntas frequentes — Faturamento",
    "faq": [
        {"question": "Quais formas de pagamento são aceitas?",
         "answer": "As mensalidades podem ser pagas por Pix, boleto bancário ou cartão de crédito recorrente."},
        {"question": "Como obter a segunda via do boleto?",
         "answer": "A segunda via fica disponível no menu Financeiro > Faturas. O boleto pode ser reemitido com "
                   "nova data de vencimento sem custo adicional."},
        {"question": "Como cancelar a assinatura?",
         "answer": "O cancelamento deve ser solicitado com 30 dias de antecedência. Não há multa rescisória para "
                   "planos mensais."},
        {"question": "Quando a nota fiscal é emitida?",
         "answer": "A nota fiscal de serviço é emitida automaticamente até o dia 5 de cada mês e enviada por e-mail."},
        {"question": "Como funciona o reajuste?",
         "answer": "Os valores são reajustados uma vez por ano, no aniversário do contrato, pelo índice IPCA."},
    ],
}

VETORSALES_PAGES = [
    ["Guia do VetorSales - Aplicativo de vendas externas",
     "Sincronização offline",
     "O aplicativo funciona sem internet. Pedidos feitos offline ficam guardados no aparelho e são",
     "enviados automaticamente quando a conexão volta. A sincronização completa ocorre a cada 15 minutos.",
     "",
     "Catálogo de produtos",
     "O catálogo mostra preço, estoque e fotos. A tabela de preços é atualizada pelo escritório e chega",
     "ao vendedor na próxima sincronização."],
    ["Check-in por GPS",
     "Ao chegar ao cliente, o vendedor faz check-in. O registro guarda a localização GPS e o horário,",
     "e só é aceito a até 200 metros do endereço cadastrado do cliente.",
     "",
     "Metas de vendas",
     "As metas mensais são definidas pelo gestor por vendedor e por categoria de produto. O painel",
     "mostra o percentual atingido e a projeção até o fim do mês."],
]

VETORCHAT_DOCX = [
    ("Title", "Manual de atendimento por WhatsApp no VetorChat"),
    ("Heading1", "Conectar o WhatsApp"),
    (None, "Em Configurações, escolha Mensagens WhatsApp e clique em Conectar. Leia o QR Code com o celular "
           "da empresa em até 60 segundos. Se o código expirar, gere um novo."),
    ("Heading1", "Transferir conversa"),
    (None, "Um atendente pode transferir a conversa para outro atendente ou para um setor. O histórico completo "
           "acompanha a conversa transferida."),
    ("Heading1", "Atendimento fora do horário"),
    (None, "Fora do horário comercial configurado, o cliente recebe uma mensagem automática informando o horário de "
           "retorno. As conversas ficam na fila para o primeiro atendente disponível."),
    ("Heading1", "Mensagens rápidas"),
    (None, "Mensagens rápidas são respostas prontas acionadas digitando barra seguida do atalho, por exemplo /preco."),
]

CLINICA_MD = """# Procedimentos internos — Clínica Fictícia Aurora

## Horário de funcionamento

A clínica atende de segunda a sexta, das 8h às 19h, e aos sábados das 8h às 12h.

## Tabela de consultas

A consulta de avaliação custa R$ 180,00 e o retorno em até 20 dias é gratuito.
"""


def make_pdf(pages: list[list[str]], title: str) -> bytes:
    """PDF mínimo com camada de texto (Helvetica, WinAnsiEncoding)."""

    def esc(s: str) -> bytes:
        return s.encode("cp1252").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")

    objects: list[bytes] = []
    n_pages = len(pages)
    # 1 catálogo, 2 páginas, 3 fonte, 4 info, depois (página, conteúdo) por página
    kids = " ".join(f"{5 + 2 * i} 0 R" for i in range(n_pages))
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {n_pages} >>".encode())
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    objects.append(b"<< /Title (" + esc(title) + b") >>")
    for i, lines in enumerate(pages):
        stream = b"BT /F1 11 Tf 50 790 Td 15 TL\n"
        for line in lines:
            stream += b"(" + esc(line) + b") Tj T*\n"
        stream += b"ET"
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> "
            f"/Contents {6 + 2 * i} 0 R >>".encode()
        )
        objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for num, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{num} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info 4 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


def make_docx(paragraphs: list[tuple[str | None, str]]) -> bytes:
    body = []
    for style, text in paragraphs:
        ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
        body.append(f"<w:p>{ppr}<w:r><w:t xml:space=\"preserve\">{escape(text)}</w:t></w:r></w:p>")
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{''.join(body)}</w:body></w:document>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>'
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
        'officeDocument" Target="word/document.xml"/></Relationships>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/document.xml", document)
    return buf.getvalue()


def build() -> list[CorpusDoc]:
    return [
        CorpusDoc("vetorleads", "manual-vetorleads.md", "markdown", VETORLEADS_MD.encode(), "application"),
        CorpusDoc("vetoros", "backup-vetoros.txt", "txt", VETOROS_TXT.encode(), "application"),
        CorpusDoc("senhas", "politica-senhas.html", "html", SENHAS_HTML.encode(), "global"),
        CorpusDoc("faturamento", "faq-faturamento.json", "json",
                  json.dumps(FATURAMENTO_JSON, ensure_ascii=False).encode(), "global"),
        CorpusDoc("vetorsales", "guia-vetorsales.pdf", "pdf",
                  make_pdf(VETORSALES_PAGES, "Guia do VetorSales"), "application"),
        CorpusDoc("vetorchat", "atendimento-whatsapp.docx", "docx", make_docx(VETORCHAT_DOCX), "application"),
        CorpusDoc("clinica", "procedimentos-clinica.md", "markdown", CLINICA_MD.encode(), "tenant"),
    ]
