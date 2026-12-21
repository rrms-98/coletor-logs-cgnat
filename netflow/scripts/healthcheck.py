#!/usr/bin/env python3
"""Healthcheck do container: OK se o nfcapd está rodando (ou aguardando o primeiro host)."""
import os
import sys

if os.path.exists("/tmp/waiting"):
    sys.exit(0)  # sem hosts ativos: estado esperado, não é falha
for pid in os.listdir("/proc"):
    if pid.isdigit():
        try:
            with open(f"/proc/{pid}/comm") as f:
                if f.read().strip() == "nfcapd":
                    sys.exit(0)
        except OSError:
            pass
print("nfcapd não está em execução")
sys.exit(1)
