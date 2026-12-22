#!/usr/bin/env python3
"""netflow-diagnostics - verificação completa do coletor NetFlow."""
import json
import os
import shutil
import stat
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import nflib as L  # noqa: E402

RES = {"OK": 0, "AVISO": 0, "FALHA": 0}


def check(label, level, detail=""):
    RES[level] += 1
    mark = {"OK": "[ OK  ]", "AVISO": "[AVISO]", "FALHA": "[FALHA]"}[level]
    print(f"{mark} {label}{': ' + detail if detail else ''}")


def main():
    print(f"\nDIAGNÓSTICO NETFLOW - {datetime.now():%d/%m/%Y %H:%M:%S}\n" + "-" * 70)

    r = L.run(["docker", "info", "--format", "{{.ServerVersion}}"])
    check("Docker em funcionamento", "OK" if r.returncode == 0 else "FALHA", (r.stdout or r.stderr).strip())

    st = L.container_state()
    if st and st["status"] == "running":
        check("Container ativo", "OK" if st["health"] in ("healthy", "-", "starting") else "AVISO",
              f"{L.CONTAINER} health={st['health']}")
    else:
        check("Container ativo", "FALHA", "não encontrado" if not st else st["status"])

    r = L.run(["docker", "exec", L.CONTAINER, "pgrep", "-a", "nfcapd"])
    if r.returncode == 0:
        check("Processo nfcapd", "OK", r.stdout.strip()[:150] + ("..." if len(r.stdout.strip()) > 150 else ""))
    else:
        r2 = L.run(["docker", "exec", L.CONTAINER, "test", "-e", "/tmp/waiting"])
        check("Processo nfcapd", "AVISO" if r2.returncode == 0 else "FALHA",
              "aguardando cadastro de host ativo" if r2.returncode == 0 else "não está em execução")

    port = L.ENV["COLLECTOR_PORT"]
    r = L.run(["ss", "-Hulnp", f"sport = :{port}"])
    out = r.stdout.strip()
    if out and "nfcapd" in out:
        check(f"Porta UDP {port}", "OK", "escutando (nfcapd)")
    elif out:
        check(f"Porta UDP {port}", "FALHA", "ocupada por outro processo: " + out[:100])
    else:
        check(f"Porta UDP {port}", "FALHA", "ninguém escutando")

    r = L.run(["nft", "list", "table", "inet", "netflow"]) if shutil.which("nft") else None
    check("Firewall (nftables) restringindo exportadores", "OK" if r and r.returncode == 0 else "AVISO",
          "tabela inet netflow carregada" if r and r.returncode == 0 else "regra não carregada")

    try:
        data = L.load_hosts()
        names = [h["name"] for h in data["hosts"]]
        ips = [h["ip"] for h in data["hosts"]]
        bad = [h["name"] for h in data["hosts"] if not L.NAME_RE.match(h.get("name", ""))]
        if len(set(names)) != len(names) or len(set(ips)) != len(ips) or bad:
            check("Integridade do hosts.json", "FALHA", "duplicidade ou nome inválido")
        else:
            check("Integridade do hosts.json", "OK", f"{len(names)} host(s)")
    except Exception as e:
        check("Integridade do hosts.json", "FALHA", str(e)); data = {"hosts": []}

    try:
        with open(L.GEN_FILE) as f:
            gen = json.load(f)
        exp = L.build_collector_config(data)
        check("Configuração do coletor sincronizada", "OK" if gen == exp else "AVISO",
              "" if gen == exp else "execute: sudo netflow-hosts apply")
    except Exception as e:
        check("Configuração do coletor sincronizada", "FALHA", str(e))

    r = L.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"])
    check("Relógio sincronizado (NTP)", "OK" if r.stdout.strip() == "yes" else "FALHA",
          "essencial para validade dos registros" if r.stdout.strip() != "yes" else "")

    uid = int(L.ENV["NETFLOW_UID"])
    for h in data["hosts"]:
        d = L.host_dir(h["name"])
        if not os.path.isdir(d):
            check(f"Diretório {h['name']}", "FALHA", f"{d} inexistente"); continue
        s = os.stat(d)
        if s.st_uid != uid:
            check(f"Permissões {h['name']}", "FALHA", f"dono uid={s.st_uid}, esperado {uid}")
        elif stat.S_IMODE(s.st_mode) & 0o007:
            check(f"Permissões {h['name']}", "AVISO", "diretório acessível a outros usuários")
        else:
            check(f"Diretório/permissões {h['name']}", "OK", d)

    du = shutil.disk_usage(L.DATA_DIR)
    pct = du.used * 100 / du.total
    lvl = "FALHA" if pct >= int(L.ENV["DISK_CRIT_PCT"]) else "AVISO" if pct >= int(L.ENV["DISK_WARN_PCT"]) else "OK"
    check("Capacidade de armazenamento", lvl, f"{pct:.1f}% usado, livre {L.human(du.free)}")

    limit = int(L.ENV["STALE_MINUTES"]) * 60
    for h in data["hosts"]:
        if not h.get("enabled"):
            continue
        p, m = L.last_file(L.host_dir(h["name"]))
        if not m:
            check(f"Dados de {h['name']} ({h['ip']})", "AVISO", "sem registros gravados até agora (standby?)")
        elif time.time() - m > limit:
            check(f"Dados de {h['name']} ({h['ip']})", "AVISO", f"sem dados recentes há {L.ago(m)} (não indica falha comprovada do equipamento)")
        else:
            check(f"Dados de {h['name']} ({h['ip']})", "OK", f"última gravação há {L.ago(m)}: {os.path.relpath(p, L.DATA_DIR)}")

    if L.ENV.get("PEER_ADDR"):
        sy = L.sync_state()
        late = L.sync_warning(sy)
        check(f"Redundância com {L.ENV['PEER_ADDR']}", "FALHA" if late else "AVISO" if sy.get("error") else "OK",
              late or sy.get("error") or f"sincronizado há {L.ago(sy.get('last_ok'))}")
        for w in sy.get("warnings", []):
            check("Redundância", "AVISO", w)

    r = L.run(["docker", "logs", "--since", "24h", L.CONTAINER])
    lines = (r.stdout + r.stderr).splitlines()
    stats = [l for l in lines if l.startswith("Ident:")]
    errs = [l for l in lines if not l.startswith("Ident:")
            and any(k in l.lower() for k in ("error", "fail", "erro", "skip", "unknown", "no template", "warn"))]
    check("Erros recentes do coletor (24h)", "OK" if not errs else "AVISO", f"{len(errs)} linha(s)")
    for l in errs[-10:]:
        print("        " + l[:160])
    # estatística do último arquivo fechado por host (o nfcapd registra a cada rotação/encerramento)
    last = {}
    for l in stats:
        ident = l.split("'")[1] if "'" in l else "?"
        last[ident] = l
    active = {h["name"] for h in data["hosts"] if h.get("enabled")}
    for ident, l in sorted(last.items()):
        if ident not in active:
            continue  # nome antigo (renomeado/removido) ainda presente no log do container
        flows = l.split("Flows:")[1].split(",")[0].strip() if "Flows:" in l else "?"
        if flows == "0":
            check(f"Última rotação de {ident}", "AVISO",
                  "nenhum registro gravado – normal para A10 em standby (só envia templates); "
                  "se o equipamento está ativo, verifique tcpdump e o reenvio de template")
        else:
            check(f"Última rotação de {ident}", "OK", f"{flows} registros gravados")

    print("-" * 70 + f"\nResultado: {RES['OK']} OK, {RES['AVISO']} aviso(s), {RES['FALHA']} falha(s)\n")
    sys.exit(1 if RES["FALHA"] else 0)


if __name__ == "__main__":
    main()
