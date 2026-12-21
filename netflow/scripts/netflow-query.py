#!/usr/bin/env python3
"""netflow-query - consultas nfdump por equipamento.

O nfdump roda dentro do container do coletor (docker exec), lendo /data/<host>.
Nenhum argumento do usuário passa por shell: tudo é lista de argumentos validados.
"""
import argparse
import ipaddress
import os
import re
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import nflib as L  # noqa: E402

DUR_RE = re.compile(r"^(\d+)([mhd])$")


def parse_dur(s):
    m = DUR_RE.match(s or "")
    if not m:
        raise ValueError(f"Duração inválida: {s!r} (use 30m, 1h, 24h, 7d)")
    n, u = int(m.group(1)), m.group(2)
    return timedelta(minutes=n) if u == "m" else timedelta(hours=n) if u == "h" else timedelta(days=n)


def parse_time(s):
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    raise ValueError(f"Data/hora inválida: {s!r} (use 'AAAA-MM-DD HH:MM[:SS]')")


def files_in_range(host, start, end):
    """Arquivos finalizados (nfcapd.YYYYMMDDHHMM) que cobrem [start, end]. Retorna caminhos relativos."""
    base = L.host_dir(host)
    rot = int(L.ENV["ROTATION_SECONDS"])
    out = []
    for root, _, files in os.walk(base):
        for fn in files:
            m = L.FILE_RE.match(fn)
            if not m:
                continue
            t0 = datetime.strptime(m.group(1), "%Y%m%d%H%M")
            if t0 + timedelta(seconds=rot) >= start and t0 <= end:
                out.append((m.group(1), os.path.relpath(os.path.join(root, fn), base)))
    out.sort()
    return [p for _, p in out]


def nfdump(host, start, end, extra, filt=None, all_files=False, time_filter=True):
    base = L.host_dir(host)
    if all_files:
        sel = ["-R", f"/data/{host}"]
    else:
        files = files_in_range(host, start, end)
        if not files:
            print(f"Nenhum arquivo finalizado de '{host}' no período {start:%d/%m/%Y %H:%M} – {end:%d/%m/%Y %H:%M}.")
            print("Obs.: o arquivo da hora corrente só fica disponível para consulta após a rotação.")
            return 1
        sel = ["-M", f"/data/{host}", "-R", files[0] + (":" + files[-1] if len(files) > 1 else "")]
    tw = f"{start:%Y/%m/%d.%H:%M:%S}-{end:%Y/%m/%d.%H:%M:%S}"
    # Registros de evento NAT não têm first/last seen: com "-t" seriam descartados. Nesses casos a
    # seleção é só pelos arquivos horários.
    cmd = ["docker", "exec", L.CONTAINER, "nfdump", *sel, *(["-t", tw] if time_filter else []), *extra]
    if filt:
        cmd.append(filt)
    if os.environ.get("NETFLOW_DEBUG"):
        print("DEBUG:", cmd, file=sys.stderr)
    r = L.run(cmd, capture=False, timeout=3600)
    return r.returncode


def ipfilter(ip):
    return str(ipaddress.ip_address(ip))


def main():
    p = argparse.ArgumentParser(prog="netflow-query", description="Consultas NetFlow por equipamento (nfdump)",
                                formatter_class=argparse.RawDescriptionHelpFormatter, epilog="""
exemplos:
  netflow-query a10-matriz --last 1h
  netflow-query a10-matriz --last 24h --top-source 20
  netflow-query a10-matriz --top-destination 20
  netflow-query a10-matriz --protocols
  netflow-query a10-matriz --ports
  netflow-query a10-matriz --ip 100.64.1.10
  netflow-query a10-matriz --between 100.64.1.10 8.8.8.8
  netflow-query a10-matriz --from "2026-12-21 08:00" --to "2026-12-21 10:00" --export csv > saida.csv
  netflow-query a10-matriz --nat-ip 203.0.113.147 --nat-port 40123 --at "2026-12-21 08:45:10"
  netflow-query --all --last 1h --top-source 10      (consulta global explícita)
""")
    p.add_argument("host", nargs="?")
    p.add_argument("--all", action="store_true", help="consulta global em todos os hosts")
    t = p.add_argument_group("período")
    t.add_argument("--last", default=None, help="janela até agora: 30m, 1h, 24h, 7d (padrão 1h)")
    t.add_argument("--from", dest="tfrom"); t.add_argument("--to", dest="tto")
    a = p.add_argument_group("análises")
    a.add_argument("--top-source", type=int, metavar="N"); a.add_argument("--top-destination", type=int, metavar="N")
    a.add_argument("--top-conversations", type=int, metavar="N")
    a.add_argument("--protocols", action="store_true"); a.add_argument("--ports", action="store_true")
    a.add_argument("--ip", help="fluxos de/para um IP"); a.add_argument("--between", nargs=2, metavar=("IP1", "IP2"))
    a.add_argument("--summary", action="store_true", help="volume total (bytes/pacotes/fluxos) no período")
    a.add_argument("--filter", help="filtro nfdump bruto (avançado), ex.: 'proto tcp and dst port 443'")
    n = p.add_argument_group("CGNAT (atendimento a ofícios)")
    n.add_argument("--nat-ip", help="IP público (pós-NAT)"); n.add_argument("--nat-port", type=int, help="porta pública")
    n.add_argument("--at", help="data/hora do evento informada no ofício"); n.add_argument("--window", default="10m",
                   help="margem antes/depois de --at (padrão 10m)")
    p.add_argument("--export", choices=["csv", "json"], help="formato de saída")
    p.add_argument("--limit", type=int, default=100, help="máx. de registros listados (padrão 100)")
    p.add_argument("--order", choices=["bytes", "packets", "flows"], default="bytes")
    p.add_argument("--no-time-filter", action="store_true",
                   help="não filtrar por horário do fluxo (use se só houver eventos NAT, sem first/last seen)")
    args = p.parse_args()

    try:
        data = L.load_hosts()
        known = sorted({h["name"] for h in data["hosts"]} |
                       {d for d in os.listdir(L.DATA_DIR) if os.path.isdir(L.host_dir(d))})
        if args.all:
            hosts = known
        else:
            if not args.host:
                p.error("informe o host (ou --all). Hosts: " + ", ".join(known))
            L.validate_name(args.host)
            if args.host not in known:
                raise ValueError(f"Host '{args.host}' desconhecido. Hosts: {', '.join(known)}")
            hosts = [args.host]

        now = datetime.now()
        if args.at:
            at = parse_time(args.at); w = parse_dur(args.window)
            start, end = at - w, at + w
        elif args.tfrom:
            start = parse_time(args.tfrom); end = parse_time(args.tto) if args.tto else now
        else:
            start, end = now - parse_dur(args.last or "1h"), now
        if start >= end:
            raise ValueError("Período inválido (início >= fim).")

        filt = None
        extra = []
        if args.nat_ip:
            nip = ipfilter(args.nat_ip)
            filt = f"src nat ip {nip}"
            if args.nat_port:
                if not 0 < args.nat_port < 65536:
                    raise ValueError("Porta inválida")
                filt += f" and src nat port {args.nat_port}"
            extra = ["-o", "fmt:%tevt %evt %pr %sa %sp -> %xsa %xsp %pbstart %pbend %da %dp", "-c", str(args.limit * 100)]
        elif args.ip:
            filt = f"host {ipfilter(args.ip)}"
        elif args.between:
            a1, a2 = ipfilter(args.between[0]), ipfilter(args.between[1])
            filt = f"host {a1} and host {a2}"
        if args.filter:
            if any(ch in args.filter for ch in ";`$|&<>\n"):
                raise ValueError("Caracteres não permitidos no filtro.")
            filt = f"({filt}) and ({args.filter})" if filt else args.filter

        order = args.order
        if args.top_source:
            extra = ["-s", f"srcip/{order}", "-n", str(args.top_source)]
        elif args.top_destination:
            extra = ["-s", f"dstip/{order}", "-n", str(args.top_destination)]
        elif args.top_conversations:
            extra = ["-A", "srcip,dstip", "-O", order, "-n", str(args.top_conversations)]
        elif args.protocols:
            extra = ["-s", f"proto/{order}", "-n", "50"]
        elif args.ports:
            extra = ["-s", f"srcport/{order}", "-s", f"dstport/{order}", "-n", "20"]
        elif args.summary:
            extra = ["-I"]
        elif not extra:
            extra = ["-O", "tstart", "-c", str(args.limit)]

        if args.export == "csv":
            extra += ["-o", "csv"] if "-o" not in extra else []
            if "-o" in extra and extra[extra.index("-o") + 1] != "csv":
                extra[extra.index("-o") + 1] = "csv"
        elif args.export == "json":
            if "-o" in extra:
                extra[extra.index("-o") + 1] = "json"
            else:
                extra += ["-o", "json"]

        rc = 0
        for h in hosts:
            if len(hosts) > 1 and not args.export:
                print(f"\n===== {h} =====")
            rc |= nfdump(h, start, end, extra, filt, time_filter=not args.nat_ip and not args.no_time_filter)
        L.admin_log("query", f"hosts={','.join(hosts)} period={start:%Y-%m-%dT%H:%M}/{end:%Y-%m-%dT%H:%M} filter={filt!r} extra={' '.join(extra)}")
        sys.exit(rc)
    except ValueError as e:
        sys.exit(f"ERRO: {e}")


if __name__ == "__main__":
    main()
