#!/usr/bin/env python3
"""Entrypoint do container: monta a linha do nfcapd a partir de /config/collector.json.

Usa somente o modo multi-exportador (-n ident,IP,dir); nunca mistura com -I.
Pacotes de IPs não cadastrados são descartados pelo nfcapd (e antes disso pelo nftables do host).
"""
import ipaddress
import json
import os
import re
import signal
import sys
import time

CFG = "/config/collector.json"
DATA = "/data"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
COMPRESS = {"lz4": "-z=lz4", "lzo": "-z=lzo", "bz2": "-z=bz2", "zstd": "-z=zstd", "none": None, "": None}


def log(msg):
    print(f"[entrypoint] {msg}", flush=True)


def load():
    with open(CFG, encoding="utf-8") as f:
        return json.load(f)


def main():
    stop = {"flag": False}
    signal.signal(signal.SIGTERM, lambda *_: stop.update(flag=True))
    while True:
        try:
            cfg = load()
        except Exception as e:
            log(f"config ilegível ({e}); aguardando...")
            cfg = None
        if cfg and cfg.get("hosts"):
            break
        log("nenhum host ativo cadastrado; aguardando (use: sudo netflow-hosts)")
        open("/tmp/waiting", "w").close()
        for _ in range(30):
            if stop["flag"]:
                sys.exit(0)
            time.sleep(1)

    args = ["nfcapd", "-p", str(int(cfg["port"])), "-t", str(int(cfg["rotation"])), "-S", "1",
            "-B", str(int(cfg.get("socket_buffer", 8388608)))]
    c = COMPRESS.get(str(cfg.get("compression", "lz4")).lower(), "-z=lz4")
    if c:
        args.append(c)
    for h in cfg["hosts"]:
        name, ip = h["name"], str(ipaddress.ip_address(h["ip"]))
        if not NAME_RE.match(name):
            log(f"nome inválido ignorado: {name!r}")
            continue
        d = os.path.join(DATA, name)
        os.makedirs(d, exist_ok=True)
        args += ["-n", f"{name},{ip},{d}"]
    if os.path.exists("/tmp/waiting"):
        os.unlink("/tmp/waiting")
    log("exec: " + " ".join(args))
    os.execvp(args[0], args)


if __name__ == "__main__":
    main()
