import sys
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.enums import TA_CENTER
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (BaseDocTemplate, PageTemplate, Frame, Paragraph, Spacer, Table, TableStyle,
                                PageBreak, KeepTogether, Preformatted, NextPageTemplate)

OUT = sys.argv[1]
F = r"C:\Windows\Fonts"
pdfmetrics.registerFont(TTFont("Arial", F + r"\arial.ttf"))
pdfmetrics.registerFont(TTFont("Arial-B", F + r"\arialbd.ttf"))
pdfmetrics.registerFont(TTFont("Arial-I", F + r"\ariali.ttf"))
pdfmetrics.registerFont(TTFont("Mono", F + r"\consola.ttf"))
pdfmetrics.registerFont(TTFont("Mono-B", F + r"\consolab.ttf"))
from reportlab.pdfbase.pdfmetrics import registerFontFamily
registerFontFamily("Arial", normal="Arial", bold="Arial-B", italic="Arial-I", boldItalic="Arial-B")
registerFontFamily("Mono", normal="Mono", bold="Mono-B", italic="Mono", boldItalic="Mono-B")

INK = colors.HexColor("#1f2933")
ACC = colors.HexColor("#0b5394")
MUTED = colors.HexColor("#52606d")
LINE = colors.HexColor("#cbd2d9")
CODEBG = colors.HexColor("#f2f4f7")
HEADBG = colors.HexColor("#e4ecf5")
WARNBG = colors.HexColor("#fff4e5")
WARNLN = colors.HexColor("#d9822b")

S = {
    "title": ParagraphStyle("title", fontName="Arial-B", fontSize=24, leading=29, textColor=INK, spaceAfter=6),
    "subtitle": ParagraphStyle("sub", fontName="Arial", fontSize=12.5, leading=17, textColor=MUTED, spaceAfter=18),
    "h1": ParagraphStyle("h1", fontName="Arial-B", fontSize=15, leading=19, textColor=ACC, spaceBefore=6, spaceAfter=8, keepWithNext=1),
    "h2": ParagraphStyle("h2", fontName="Arial-B", fontSize=11.5, leading=15, textColor=INK, spaceBefore=10, spaceAfter=5, keepWithNext=1),
    "body": ParagraphStyle("body", fontName="Arial", fontSize=9.5, leading=13.5, textColor=INK, spaceAfter=6),
    "small": ParagraphStyle("small", fontName="Arial", fontSize=8.5, leading=11.5, textColor=MUTED, spaceAfter=4),
    "cell": ParagraphStyle("cell", fontName="Arial", fontSize=8.5, leading=11, textColor=INK),
    "cellb": ParagraphStyle("cellb", fontName="Arial-B", fontSize=8.5, leading=11, textColor=INK),
    "cellcode": ParagraphStyle("cellcode", fontName="Mono", fontSize=8.3, leading=10.8, textColor=INK),
    "bullet": ParagraphStyle("bullet", fontName="Arial", fontSize=9.5, leading=13.5, textColor=INK,
                             leftIndent=12, bulletIndent=2, spaceAfter=3),
    "code": ParagraphStyle("code", fontName="Mono", fontSize=8.3, leading=11, textColor=INK),
}


def P(t, s="body"):
    return Paragraph(t, S[s])


def C(t):
    return f'<font name="Mono">{t}</font>'


def bullets(items):
    return [Paragraph(i, S["bullet"], bulletText="•") for i in items]


def code(text):
    pre = Preformatted(text.strip("\n"), S["code"])
    t = Table([[pre]], colWidths=[174 * mm])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), CODEBG), ("BOX", (0, 0), (-1, -1), 0.5, LINE),
                           ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                           ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    return KeepTogether([t, Spacer(1, 6)])


def note(text, kind="warn"):
    bg, ln = (WARNBG, WARNLN) if kind == "warn" else (HEADBG, ACC)
    t = Table([[P(text, "body")]], colWidths=[174 * mm])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), bg), ("LINEBEFORE", (0, 0), (0, -1), 3, ln),
                           ("LEFTPADDING", (0, 0), (-1, -1), 9), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                           ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    return KeepTogether([t, Spacer(1, 8)])


def table(header, rows, widths, code_cols=()):
    data = [[P(h, "cellb") for h in header]]
    for r in rows:
        data.append([P(c, "cellcode" if i in code_cols else "cell") for i, c in enumerate(r)])
    t = Table(data, colWidths=[w * mm for w in widths], repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), HEADBG), ("LINEBELOW", (0, 0), (-1, 0), 0.8, ACC),
        ("LINEBELOW", (0, 1), (-1, -1), 0.3, LINE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 3.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5)]))
    return [t, Spacer(1, 8)]


def on_page(c, doc):
    c.saveState()
    c.setStrokeColor(LINE); c.setLineWidth(0.5)
    c.line(18 * mm, 284 * mm, 192 * mm, 284 * mm)
    c.setFont("Arial", 8); c.setFillColor(MUTED)
    c.drawString(18 * mm, 286 * mm, "Coletor de Logs CGNAT – Guia do Operador")
    c.drawRightString(192 * mm, 286 * mm, "NetFlow Manager")
    c.line(18 * mm, 14 * mm, 192 * mm, 14 * mm)
    c.drawString(18 * mm, 10 * mm, "Uso interno – não divulgar dados de assinantes")
    c.drawRightString(192 * mm, 10 * mm, f"Página {doc.page}")
    c.restoreState()


def on_cover(c, doc):
    c.saveState()
    c.setFillColor(ACC); c.rect(0, 272 * mm, 210 * mm, 25 * mm, stroke=0, fill=1)
    c.setFillColor(colors.white); c.setFont("Arial-B", 11)
    c.drawString(18 * mm, 282 * mm, "GUIA DO OPERADOR")
    c.setFont("Arial", 8); c.setFillColor(MUTED)
    c.drawString(18 * mm, 10 * mm, "Uso interno – não divulgar dados de assinantes")
    c.restoreState()


doc = BaseDocTemplate(OUT, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=20 * mm,
                      bottomMargin=20 * mm, title="Guia do Operador – Coletor de Logs CGNAT",
                      author="Equipe de Redes", subject="Comandos do coletor de logs CGNAT (A10 Thunder)")
frame = Frame(doc.leftMargin, doc.bottomMargin, doc.width, doc.height, id="f")
cover_frame = Frame(doc.leftMargin, doc.bottomMargin, doc.width, 240 * mm, id="cf")
doc.addPageTemplates([PageTemplate("cover", [cover_frame], onPage=on_cover),
                      PageTemplate("normal", [frame], onPage=on_page)])

st = []
# ------------------------------------------------------------------ capa
st += [Spacer(1, 18 * mm), P("Coletor de Logs CGNAT", "title"),
       P("Comandos do servidor coletor e o que cada um faz – consultas de ofício, "
         "gestão dos A10 Thunder e verificação do sistema.", "subtitle")]
st += table(["Item", "Valor"], [
    ["Servidor", "Servidor coletor (Debian com Docker), instalado com " + C("install.sh")],
    ["Acesso", "SSH com seu usuário e depois " + C("su -") + " (os comandos exigem root)"],
    ["Equipamentos", "Os A10 cadastrados – veja com " + C("netflow-hosts list")],
    ["Tipo de log", "Alocação e liberação de blocos de 256 portas públicas por assinante (port-batch)"],
    ["Guarda", "Configurável (" + C("RETENTION_DAYS") + "); o Marco Civil exige no mínimo 1 ano"],
], [38, 136])
st.append(P("Conteúdo", "h2"))
st += bullets([
    "1. Primeiros passos e o TAB",
    "2. Atender um ofício: <b>show</b>",
    "3. Gerenciar equipamentos: <b>netflow-hosts</b>",
    "4. Verificar o sistema: status e diagnóstico",
    "5. Consultas avançadas: <b>netflow-query</b>",
    "6. Backup e retenção",
    "7. Problemas comuns",
    "8. Regras de uso",
])
st.append(Spacer(1, 10))
st.append(note("<b>Resumo para o dia a dia:</b> para responder um ofício use "
               + C("show ip &lt;IP&gt; port &lt;PORTA&gt; date &lt;DD/MM/AAAA&gt; hour &lt;HH:MM:SS&gt; timezone &lt;FUSO&gt;")
               + ". Para conferir se está tudo funcionando use " + C("netflow-hosts status") + ".", "info"))
st += [NextPageTemplate("normal"), PageBreak()]

# ------------------------------------------------------------------ 1
st.append(P("1. Primeiros passos", "h1"))
st.append(P("Entre no servidor e vire root:"))
st.append(code("ssh usuario@IP_DO_COLETOR\nsu -"))
st.append(P("Ajuda rápida dentro do servidor:"))
st += table(["Comando", "O que faz"], [
    ["netflow-hosts help", "Lista todos os comandos de gestão, apelidos e exemplos"],
    ["show", "Sem parâmetros mostra a ajuda da consulta de ofício"],
    ["netflow-hosts &lt;comando&gt; -h", "Opções de um comando específico"],
], [60, 114], code_cols=(0,))
st.append(P("Completar com TAB", "h2"))
st.append(P("Todos os comandos completam com a tecla <b>TAB</b>. A lista aparece já no primeiro TAB, uma opção "
            "por linha, com descrição. Funciona para comandos, nomes dos A10, opções e valores "
            "(datas, fusos, janelas). Quando sobra uma única opção, o TAB completa sozinho."))
st.append(code("""root@coletor[~]# netflow-hosts <TAB>
add         (1)   Cadastrar novo host   [cadastrar]
list        (2)   Listar hosts cadastrados   [listar]
...
root@coletor[~]# show ip 203.0.113.214 <TAB>
port    porta pública
date    data (DD/MM/AAAA)
hour    hora (HH:MM:SS)
..."""))
st.append(P("Se o TAB mostrar arquivos em vez das opções, o terminal foi aberto antes de uma atualização: "
            "rode " + C(". /etc/bash_completion.d/netflow") + " ou abra um terminal novo.", "small"))

# ------------------------------------------------------------------ 2
st.append(P("2. Atender um ofício: show", "h1"))
st.append(P("Responde à pergunta <i>“quem usava o IP público X, porta Y, no dia D às H horas?”</i>. "
            "Procura em todos os A10 ao mesmo tempo. " + C("cgnat") + " é o mesmo comando que " + C("show") + "."))
st.append(code("show ip <IP_PUBLICO> port <PORTA> date <DD/MM/AAAA> hour <HH:MM:SS> [opções]"))
st += table(["Opção", "Exemplo", "Para que serve"], [
    ["ip", "ip 203.0.113.214", "IP público do ofício (obrigatório)"],
    ["port", "port 8000", "Porta pública. Sem ela, lista todos que usaram o IP no período"],
    ["date", "date 21/12/2026  ou  date 21122026", "Data (obrigatória)"],
    ["hour", "hour 13:30:00", "Hora (obrigatória)"],
    ["timezone", "timezone UTC  |  timezone -03", "Fuso do horário <b>escrito no ofício</b>. O comando converte para o "
                                         "horário do servidor (variável TZ da instalação). Use sempre."],
    ["window", "window 30m", "Margem da lista de eventos próximos e da busca sem porta (padrão 10m). Com porta, a busca já cobre toda a guarda."],
    ["host", "host a10-cgnat01", "Procurar em um só A10 (padrão: todos)"],
    ["csv", "csv /root/oficio-123.csv", "Grava o resultado completo em CSV para anexar"],
], [20, 62, 92], code_cols=(0, 1))

st.append(P("Passo a passo", "h2"))
st += bullets([
    "<b>Veja o fuso do ofício.</b> Normalmente vem em UTC/GMT ou em horário de Brasília (-03). "
    "O servidor usa o fuso da instalação (TZ). Informe sempre com " + C("timezone") + ".",
    "<b>Rode a consulta</b> já gravando o CSV:",
])
st.append(code("show ip 203.0.113.214 port 8000 date 21/12/2026 hour 13:30:00 timezone UTC csv /root/oficio-123.csv"))
st += bullets(["<b>Leia o resultado</b>:"])
st.append(code("""IP público ....: 203.0.113.214   Porta: 8000
Data/hora .....: 21/12/2026 13:30:00 (fuso UTC)
Horário na VM .: 21/12/2026 09:30:00 (fuso do servidor; -04 neste exemplo)
------------------------------------------------------------------
RESULTADO: TRADUÇÃO ATIVA no horário informado
Equipamento ...: a10-cgnat01  (exportador 192.0.2.1)
IP privado ....: 100.64.12.83
IP público ....: 203.0.113.214   Bloco de portas: 7936-8191 (contém a porta 8000)
Início do uso .: 21/12/2026 09:20:05  (21/12/2026 13:20:05 +0000 no fuso informado)
Fim do uso ....: 21/12/2026 09:30:31  (21/12/2026 13:30:31 +0000 no fuso informado)
Evidência:
  Evento anterior: alocação de bloco em 21/12/2026 09:20:05 – IP privado 100.64.12.83
  Evento seguinte: liberação de bloco em 21/12/2026 09:30:31 – IP privado 100.64.12.83
  Pesquisado ....: 21/12/2026 09:13:32 até 21/12/2026 11:00:00  (toda a guarda disponível)
  Coleta contínua: nenhuma lacuna > 20 s entre ... e ...
Obs.: confirmado pela liberação do mesmo assinante após o horário

EVENTOS DESTE BLOCO (janela ±10m + anterior/seguinte):
21/12/2026 09:20:05  alocação de bloco   100.64.12.83   203.0.113.214:7936-8191
21/12/2026 09:30:00  >>> HORÁRIO CONSULTADO <<<
21/12/2026 09:30:31  liberação de bloco  100.64.12.83   203.0.113.214:7936-8191"""))
st.append(P("Leitura: o ofício pede 13:30:00 UTC, que é 09:30:00 no servidor. Nesse instante o bloco "
            "7936–8191 do IP 203.0.113.214 (que contém a porta 8000) estava com o assinante "
            "<b>100.64.12.83</b>, de 09:20:05 a 09:30:31.", "small"))
st.append(P("Como o comando decide: procura, em toda a guarda, o <b>último evento do bloco antes do horário</b> "
            "(alocação = estava com aquele assinante; liberação = estava livre), confere com o <b>evento seguinte</b> "
            "e verifica se houve <b>lacuna de coleta</b> no intervalo (por exemplo, coletor reiniciado). "
            "A seção “Evidência” mostra tudo isso."))
st += table(["Resultado", "Significado", "O que fazer"], [
    ["<b>TRADUÇÃO ATIVA</b>", "O bloco que contém a porta estava com o <b>IP privado</b> indicado.",
     "Responder com esse IP privado."],
    ["<b>BLOCO LIVRE</b>", "Nenhum assinante usava a porta naquele instante.",
     "Responder que não havia uso da porta no horário."],
    ["<b>NÃO CONCLUSIVO</b>", "Houve lacuna de coleta ou eventos inconsistentes no intervalo decisivo, ou a hora "
                              "ainda não foi finalizada. O motivo aparece em “Obs.” e nas lacunas.",
     "<b>Não responder</b> sem revisão. Se for a hora corrente, repetir após a virada da hora; senão, escalar."],
    ["<b>NENHUM REGISTRO ENCONTRADO</b>", "Nenhum evento do bloco em toda a guarda, ou horário fora do período "
                                          "coletado (antes do início da coleta ou além do período de guarda).",
     "Informar que não há registros."],
], [40, 82, 52])
st += bullets([
    "<b>Identifique o cliente:</b> o resultado é o <b>IP privado</b> (100.x.x.x). O cliente é encontrado no "
    "sistema de autenticação (RADIUS/PPPoE) com esse IP privado no mesmo horário.",
    "<b>Guarde as evidências:</b> o CSV e a saída do comando. Toda consulta fica registrada no log de auditoria.",
])
st.append(note("<b>Atenção:</b> (1) a <b>hora corrente</b> só pode ser consultada depois da virada da hora "
               "(dados das 14h ficam disponíveis a partir das 15h); (2) o log por blocos <b>não tem porta privada</b> – "
               "o bloco de 256 portas identifica o assinante; (3) o horário é o do <b>evento no A10</b>, com milissegundos (registros anteriores a 21/12/2026: horário de recebimento, ±1 segundo)."))

# ------------------------------------------------------------------ 3
st.append(PageBreak())
st.append(P("3. Gerenciar equipamentos: netflow-hosts", "h1"))
st.append(P("Sem parâmetros, " + C("netflow-hosts") + " abre o <b>menu</b>. Cada item do menu também pode ser chamado "
            "direto, pelo <b>comando</b>, por um <b>apelido</b> ou pelo <b>número</b>. Quando o nome do A10 não é "
            "informado, o comando mostra a lista para escolher."))
st += table(["Nº", "Comando", "Apelidos", "O que faz"], [
    ["1", "add", "cadastrar, adicionar, novo", "Cadastra um A10. Sem opções, pergunta nome, IP e descrição. "
                                                "No final mostra a <b>configuração para colar no A10</b>."],
    ["2", "list", "listar, ls", "Lista os A10 com IP, status e horário do último dado gravado"],
    ["3", "show", "detalhes, consultar, info", "Detalhes de um A10: diretório, último registro, espaço, arquivos"],
    ["4", "edit", "editar, alterar", "Altera nome, IP ou descrição (sem opções: pergunta campo a campo)"],
    ["5", "enable", "ativar, habilitar", "Volta a aceitar os logs do A10"],
    ["6", "disable", "desativar, desabilitar", "Para de aceitar os logs do A10 (histórico continua consultável)"],
    ["7", "remove", "remover, delete, del, rm", "Tira o A10 do cadastro. <b>Não apaga o histórico.</b>"],
    ["8", "status", "coleta, estado", "Situação da coleta: container, porta, disco, último dado por A10"],
    ["9", "storage", "armazenamento, disco", "Espaço usado por A10 e espaço livre"],
    ["10", "restart", "reiniciar", "Reinicia o coletor (pede confirmação; " + C("-y") + " para não perguntar)"],
    ["11", "diag", "diagnostico, check", "Diagnóstico completo do sistema"],
    ["12", "purge", "excluir-historico", "<b>Apaga definitivamente</b> o histórico de um A10 já removido"],
    ["13", "a10-config", "config-a10, a10", "Mostra a configuração NetFlow para colar no A10"],
    ["–", "import", "importar", "Cadastra vários A10 de um arquivo CSV/JSON"],
    ["–", "apply", "aplicar", "Regenera configuração e firewall e reinicia o coletor"],
], [9, 22, 43, 100], code_cols=(1, 2))

st.append(P("Exemplos", "h2"))
st.append(code("""netflow-hosts                                   # menu
netflow-hosts list                              # lista os A10
netflow-hosts add                               # cadastro guiado (pergunta tudo)
netflow-hosts add --name a10-pop3 --ip 10.0.0.60 --description "A10 POP 3"
netflow-hosts detalhes a10-cgnat01
netflow-hosts editar a10-pop3 --ip 10.0.0.61
netflow-hosts desativar a10-pop3                # ou: netflow-hosts 6
netflow-hosts ativar a10-pop3
netflow-hosts remover a10-pop3                  # ou: netflow-hosts delete
netflow-hosts a10 a10-pop3                      # configuração para o A10"""))

st.append(P("Cadastrar um novo A10", "h2"))
st += bullets([
    "Rode " + C("netflow-hosts add") + " e informe nome (minúsculas, números e hífen), o IP de origem do A10 "
    "(o " + C("source-address") + ") e uma descrição.",
    "Copie o bloco <b>CONFIGURAÇÃO SUGERIDA PARA O A10</b> exibido no final e cole no A10 em modo config.",
    "Depois de alguns minutos confira com " + C("netflow-hosts status") + ". Um A10 em <b>standby</b> aparece "
    "“sem dados”: é normal, ele só envia registros quando assume o tráfego.",
])
st.append(note("<b>O que reinicia o coletor:</b> cadastrar, ativar, desativar, remover, trocar IP ou nome. "
               "A coleta para por alguns segundos e volta em até 1 minuto (quando o A10 reenvia o template). "
               "Trocar só a descrição não reinicia nada. Evite alterações em sequência sem necessidade."))
st.append(note("<b>remove × purge:</b> " + C("remove") + "/" + C("delete") + " só tira do cadastro e "
               "<b>preserva os logs</b>. " + C("purge") + " apaga os logs para sempre, pede para digitar o nome "
               "e só funciona para A10 já removido. Os logs têm guarda obrigatória: "
               "<b>não use purge sem autorização</b>."))

# ------------------------------------------------------------------ 4
st.append(P("4. Verificar o sistema", "h1"))
st += table(["Comando", "O que faz"], [
    ["netflow-hosts status", "Visão geral: container, processo coletor, porta 2055, disco e último dado de cada A10"],
    ["netflow-hosts list", "Lista rápida dos A10 e último dado gravado"],
    ["netflow-diagnostics", "Checklist completo: Docker, coletor, porta, firewall, cadastro, relógio (NTP), "
                            "permissões, disco, dados por A10, erros recentes. Termina com OK / avisos / falhas."],
    ["netflow-hosts storage", "Espaço usado por A10 e retenção configurada"],
    ["docker logs --tail 50 netflow-collector", "Últimas mensagens do coletor"],
    ["tcpdump -ni &lt;interface&gt; udp port 2055 -c 20", "Confere se os pacotes dos A10 estão chegando ao servidor"],
], [70, 104], code_cols=(0,))
st.append(P("Como ler os avisos", "h2"))
st += table(["Aviso", "O que significa / o que fazer"], [
    ["sem dados recentes há X", "Nada gravado no período. <b>Não prova falha do A10</b>. Confira com tcpdump se os "
                                "pacotes chegam."],
    ["nenhum registro gravado – normal para A10 em standby", "Esperado para o A10 de standby. Se for o principal, "
                                                             "verifique tcpdump e a configuração do A10."],
    ["Disco 80% (aviso) / 90% (crítico)", "Avise o responsável pela VM para ampliar o disco."],
    ["Relógio sincronizado (NTP): FALHA", "Grave: os horários dos logs perdem validade. Acione o responsável."],
], [62, 112])
st.append(P("Observação: o “último dado” de cada A10 é atualizado quando o coletor grava em disco "
            "(na virada da hora ou quando o buffer enche), por isso pode parecer “parado” por até uma hora.", "small"))

# ------------------------------------------------------------------ 5
st.append(P("5. Consultas avançadas: netflow-query", "h1"))
st.append(P("Para necessidades que o " + C("show") + " não cobre. Os logs dos A10 trazem só alocação/liberação "
            "de blocos (sem destino nem bytes), então as análises de tráfego (top IPs, protocolos) não se aplicam."))
st += table(["Comando", "O que faz"], [
    ["netflow-query &lt;A10&gt; --ip 100.64.12.83 --last 24h",
     "Histórico de um <b>assinante</b> (IP privado): todos os blocos que recebeu"],
    ["netflow-query &lt;A10&gt; --nat-ip 203.0.113.214 --at \"2026-12-21 09:30:00\"",
     "Registros brutos de um IP público em volta de um horário"],
    ["netflow-query &lt;A10&gt; --from \"2026-12-21 08:00\" --to \"2026-12-21 10:00\" --export csv &gt; saida.csv",
     "Exporta um período em CSV"],
    ["netflow-query --all --last 24h --top-source 10", "Assinantes com mais eventos, em todos os A10"],
], [104, 70], code_cols=(0,))
st.append(P("Listar registros brutos de um arquivo (ex.: 21/12/2026 às 09h):", "body"))
st.append(code("""docker exec netflow-collector nfdump \\
  -r /data/a10-cgnat01/2026/12/21/09/nfcapd.202612210900 \\
  -q -o 'csv:%tr,%evt,%sa,%xsa,%pbstart,%pbend' | sort | head -30
# colunas: data/hora, evento (1=alocação 2=liberação), IP privado, IP público, início e fim do bloco"""))

# ------------------------------------------------------------------ 6
st.append(P("6. Backup e retenção", "h1"))
st.append(P("Rodam sozinhos todos os dias: <b>retenção às 03:15</b> (apaga logs mais antigos que o período de guarda) e "
            "<b>backup às 04:30</b> (cópia incremental com verificação SHA-256). Comandos manuais:"))
st += table(["Comando", "O que faz"], [
    ["netflow-backup run", "Executa o backup agora"],
    ["netflow-backup verify", "Confere a integridade de todas as cópias (detecta arquivo corrompido)"],
    ["netflow-backup restore --host &lt;A10&gt; --dry-run", "Mostra o que seria restaurado, sem alterar nada"],
    ["netflow-backup restore --host &lt;A10&gt;", "Restaura arquivos que estiverem faltando"],
    ["netflow-retention --dry-run", "Simula a retenção (mostra o que seria apagado)"],
    ["systemctl list-timers 'netflow-*'", "Quando foi e quando será a próxima retenção e o próximo backup"],
], [80, 94], code_cols=(0,))
st.append(P("Restauração de configuração e alterações no " + C("/opt/netflow/.env") +
            " são tarefas do administrador – ver DOCUMENTACAO.md.", "small"))

# ------------------------------------------------------------------ 7
st.append(P("7. Problemas comuns", "h1"))
st += table(["Sintoma", "Causa provável", "O que fazer"], [
    ["show dá NÃO CONCLUSIVO para hoje", "Hora corrente ainda não fechada", "Aguardar a virada da hora e repetir"],
    ["Horário com 1 h de diferença", "Fuso do ofício", "Usar " + C("timezone") + " com o fuso do ofício"],
    ["A10 “sem dados” e é o principal", "Pacotes não chegam ou sem template", C("tcpdump -ni &lt;interface&gt; udp port 2055") +
     "; conferir destino, source-address e resend-template no A10"],
    ["Pacotes chegam de outro IP", "source-address do A10 mudou", C("netflow-hosts editar &lt;A10&gt; --ip &lt;novo&gt;")],
    ["Diagnóstico com FALHA na porta 2055", "Coletor parado", C("netflow-hosts reiniciar") + "; se persistir, acionar o administrador"],
    ["TAB mostra arquivos", "Terminal antigo", C(". /etc/bash_completion.d/netflow") + " ou novo terminal"],
    ["Comando desconhecido", "Erro de digitação", "O sistema sugere o comando certo; ou " + C("netflow-hosts help")],
], [48, 50, 76])

# ------------------------------------------------------------------ 8
st.append(P("8. Regras de uso", "h1"))
st += bullets([
    "Os logs identificam assinantes: <b>dados sigilosos</b>. Consulte só para atender ofícios ou demandas autorizadas; "
    "toda consulta fica registrada (usuário, data, IP, porta) em " + C("/opt/netflow/logs/admin.log") + ".",
    "<b>Nunca</b> use " + C("purge") + " sem autorização: há obrigação legal de guarda por 1 ano.",
    "Responda ofícios só com resultado “TRADUÇÃO ATIVA” ou “BLOCO LIVRE”. Resultado “NÃO CONCLUSIVO”: "
    "escale antes de responder.",
    "Sempre informe o " + C("timezone") + " do ofício e anexe o CSV gerado.",
    "Alterações de cadastro interrompem a coleta por alguns segundos: faça só quando necessário.",
    "Não edite arquivos em " + C("/opt/netflow") + " nem em " + C("/srv/netflow") + " à mão.",
])
st.append(Spacer(1, 10))
st.append(P("Referência rápida", "h2"))
st.append(code("""show ip <IP> port <PORTA> date <DD/MM/AAAA> hour <HH:MM:SS> timezone <FUSO> csv /root/oficio.csv
netflow-hosts status          netflow-hosts list          netflow-diagnostics
netflow-hosts add             netflow-hosts a10 <A10>     netflow-hosts help"""))

doc.build(st)
print("ok", OUT)

