"""Gera docs/show-exemplo.png: saída do comando show com dados FICTÍCIOS (para README/LinkedIn)."""
import os
import sys
from PIL import Image, ImageDraw, ImageFont

OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "..", "docs", "show-exemplo.png")
FONT = ImageFont.truetype(r"C:\Windows\Fonts\consola.ttf", 15)
FONTB = ImageFont.truetype(r"C:\Windows\Fonts\consolab.ttf", 15)
BG, FG = (12, 12, 12), (204, 204, 204)
RED, GREEN, PINK, YEL = (231, 72, 86), (22, 198, 12), (214, 90, 140), (249, 241, 165)

PUB, PRIV, EXP = "203.0.113.26", "100.64.14.227", "192.0.2.1"
H1, H2 = "a10-cgnat01", "a10-cgnat02"
SEP = "=" * 66

# cada linha: lista de (texto, cor, negrito)
def L(*parts):
    return [(p, c, b) for p, c, b in (x if len(x) == 3 else (x[0], x[1], False) for x in parts)]

prompt = [("root", RED, True), ("@", FG), ("coletor", GREEN, True), ("[~]# ", FG)]
lines = [
    L(*prompt, (f"show ip {PUB} port 43100 date 21/12/2026 hour 09:13:40", FG)),
    L(("", FG)),
    L((SEP, FG)), L(("CONSULTA CGNAT", FG)), L((SEP, FG)),
    L(("IP público ....: ", FG), (PUB, PINK), ("   Porta: 43100", FG)),
    L(("Data/hora .....: 21/12/2026 09:13:40 (fuso da VM America/Sao_Paulo)", FG)),
    L(("Janela ........: 21/12/2026 09:03:40 até 21/12/2026 09:23:40", FG)),
    L((f"Equipamentos ..: {H1}, {H2}", FG)),
    L(("-" * 66, FG)),
    L(("", FG)),
    L(("RESULTADO: TRADUÇÃO ATIVA no horário informado", YEL, True)),
    L((f"Equipamento ...: {H1}  (exportador ", FG), (EXP, PINK), (")", FG)),
    L(("IP privado ....: ", FG), (PRIV, PINK)),
    L(("IP público ....: ", FG), (PUB, PINK), ("   Bloco de portas: 43008-43263 (contém a porta 43100)", FG)),
    L(("Início do uso .: 21/12/2026 09:13:32.418", FG)),
    L(("Fim do uso ....: 21/12/2026 09:15:39.074", FG)),
    L(("Evidência:", FG)),
    L(("  Evento anterior: alocação de bloco em 21/12/2026 09:13:32.418 [recebido 09:13:32.571] – IP privado ", FG), (PRIV, PINK), (f" ({H1})", FG)),
    L(("  Evento seguinte: liberação de bloco em 21/12/2026 09:15:39.074 [recebido 09:15:39.233] – IP privado ", FG), (PRIV, PINK), (f" ({H1})", FG)),
    L(("  Pesquisado ....: 21/12/2026 08:00:00 até 21/12/2026 11:00:00  (toda a guarda disponível)", FG)),
    L(("  Coleta contínua: nenhuma lacuna > 20 s entre 21/12/2026 09:13:32.418 e 21/12/2026 09:13:40", FG)),
    L(("Obs.: confirmado pela liberação do mesmo assinante após o horário", FG)),
    L(("Base de horário: horário do evento informado pelo A10 (milissegundos); entre colchetes, o recebimento no coletor", FG)),
    L(("", FG)),
    L(("EVENTOS DESTE BLOCO (window ±10m + anterior/seguinte):", FG)),
    L((f"{'HORÁRIO':<24} {'EVENTO':<19} {'IP PRIVADO':<16} {'PÚBLICO/BLOCO':<28} EQUIP.", FG)),
    L(("21/12/2026 09:13:32.418  alocação de bloco   ", FG), (f"{PRIV:<16}", PINK), (" ", FG), (f"{PUB}:43008-43263".ljust(28), PINK), (f" {H1}", FG)),
    L(("21/12/2026 09:13:40      >>> HORÁRIO CONSULTADO <<<", YEL, True)),
    L(("21/12/2026 09:15:39.074  liberação de bloco  ", FG), (f"{PRIV:<16}", PINK), (" ", FG), (f"{PUB}:43008-43263".ljust(28), PINK), (f" {H1}", FG)),
    L(("", FG)),
    L(*prompt, ("█", FG)),
]

cw = FONT.getbbox("M")[2]
lh = 20
W = 18 + cw * max(sum(len(t) for t, _, _ in ln) for ln in lines) + 18
H = 14 + lh * len(lines) + 10
img = Image.new("RGB", (W, H), BG)
d = ImageDraw.Draw(img)
for i, ln in enumerate(lines):
    x = 18
    for t, c, b in ln:
        d.text((x, 12 + i * lh), t, font=FONTB if b else FONT, fill=c)
        x += cw * len(t)
os.makedirs(os.path.dirname(os.path.abspath(OUT)), exist_ok=True)
img.save(OUT)
print("ok", os.path.abspath(OUT), img.size)
