#!/usr/bin/env python3
"""Envia registros NetFlow v9 sintéticos de eventos NAT (CGNAT) para testar coleta e consulta.

Uso: send_nat_v9.py HOST PORTA
Cenário (T = agora - 2 min):
  A) 100.64.10.99:1111  -> 203.0.113.10:25789  criada T-28min, removida T-18min  (reuso antigo da porta)
  B) 100.64.10.20:51234 -> 203.0.113.10:25789  criada T-3min,  removida T+1min   (ATIVA em T)
  C) 100.64.10.30:40000 -> 203.0.113.10:30000  criada T-2min,  sem remoção
  D) 100.64.10.40 bloco 203.0.113.11:20000-20511 alocado T-48min (evento 16), sem liberação
Horário do evento no elemento 323 (observationTimeMilliseconds), como fazem os logs de NAT.
"""
import ipaddress
import socket
import struct
import sys
import time

host, port = sys.argv[1], int(sys.argv[2])
now = int(time.time())
T = (now - 120) * 1000
MIN = 60000

T1 = [(8, 4), (7, 2), (12, 4), (11, 2), (4, 1), (225, 4), (227, 2), (230, 1), (323, 8)]
T2 = [(8, 4), (225, 4), (361, 2), (362, 2), (363, 2), (364, 2), (230, 1), (323, 8)]


def ip(s):
    return ipaddress.IPv4Address(s).packed


def tpl(tid, fields):
    return struct.pack(">HH", tid, len(fields)) + b"".join(struct.pack(">HH", t, l) for t, l in fields)


def fset(sid, body):
    pad = (4 - (len(body) + 4) % 4) % 4
    return struct.pack(">HH", sid, 4 + len(body) + pad) + body + b"\0" * pad


def nat(src, sp, dst, dp, xsrc, xsp, evt, t):
    return ip(src) + struct.pack(">H", sp) + ip(dst) + struct.pack(">H", dp) + b"\x06" + \
        ip(xsrc) + struct.pack(">H", xsp) + bytes([evt]) + struct.pack(">Q", t)


def pba(src, xsrc, start, end, evt, t):
    return ip(src) + ip(xsrc) + struct.pack(">HHHH", start, end, 1, end - start + 1) + bytes([evt]) + struct.pack(">Q", t)


tset = struct.pack(">HH", 0, 4 + len(tpl(256, T1)) + len(tpl(257, T2))) + tpl(256, T1) + tpl(257, T2)
recs = b"".join([
    nat("100.64.10.99", 1111, "9.9.9.9", 443, "203.0.113.10", 25789, 1, T - 28 * MIN),
    nat("100.64.10.99", 1111, "9.9.9.9", 443, "203.0.113.10", 25789, 2, T - 18 * MIN),
    nat("100.64.10.20", 51234, "8.8.8.8", 443, "203.0.113.10", 25789, 1, T - 3 * MIN),
    nat("100.64.10.20", 51234, "8.8.8.8", 443, "203.0.113.10", 25789, 2, T + 1 * MIN),
    nat("100.64.10.30", 40000, "1.1.1.1", 80, "203.0.113.10", 30000, 1, T - 2 * MIN),
])
blk = pba("100.64.10.40", "203.0.113.11", 20000, 20511, 16, T - 48 * MIN)
hdr = struct.pack(">HHIIII", 9, 7, 1000000, now, 1, 99)
socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(hdr + tset + fset(256, recs) + fset(257, blk), (host, port))
print("enviado")
