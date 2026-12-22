#!/usr/bin/env python3
"""netflow-query - consultas nfdump por equipamento.

O nfdump roda dentro do container do coletor (docker exec), lendo /data/<host>.
Nenhum argumento do usuário passa por shell: tudo é lista de argumentos validados.

Listagens (padrão, --ip, --between, --nat-ip, --filter) são filtradas pelo horário de RECEBIMENTO no
coletor, que existe em todo registro – inclusive nos eventos NAT do A10, que não têm horário de início
de fluxo. Análises agregadas (--top-*, --protocols, --ports, --summary) usam os arquivos horários do
período (granularidade de 1 h); use --time-filter para filtrar pelo horário do fluxo (NetFlow de tráfego).
"""
import argparse
import csv
import ipaddress
import json
import os
import re
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import nflib as L  # noqa: E402

DUR_RE = re.compile(r"^(\d+)([mhd])$")
LFIELDS = ["tr", "evt", "pr", "sa", "sp", "xsa", "xsp", "pbstart", "pbend", "da", "dp", "byt", "pkt",
           "tevt", "ts", "te"]
LFMT = "csv:" + ",".join("%" + f for f in LFIELDS)
CREATE = {"1", "16", "ADD", "CREATE"}
DELETE = {"2", "17", "DELETE", "DEL"}
NULL_IP = {"0.0.0.0", "::", ""}


def parse_dur(s):
    m = DUR_RE.match(s or "")
    if not m:
        raise ValueError(f"duração inválida: {s!r}. Use número + m/h/d, ex.: 30m, 1h, 24h, 7d")
    n, u = int(m.group(1)), m.group(2)
    return timedelta(minutes=n) if u == "m" else timedelta(hours=n) if u == "h" else timedelta(days=n)


def parse_time(s):
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    raise ValueError(f"data/hora inválida: {s!r}. Use AAAA-MM-DD HH:MM[:SS] entre aspas, ex.: \"2026-12-21 08:45:10\"")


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


def data_end(hosts):
    """Fim do último arquivo finalizado (dados posteriores ainda estão na hora corrente)."""
    rot = timedelta(seconds=int(L.ENV["ROTATION_SECONDS"]))
    last = None
    for h in hosts:
        for root, _, files in os.walk(L.host_dir(h)):
            for fn in files:
                m = L.FILE_RE.match(fn)
                if m:
                    t = datetime.strptime(m.group(1), "%Y%m%d%H%M") + rot
                    last = t if last is None or t > last else last
    return last


def selection(host, start, end):
    files = files_in_range(host, start, end)
    if not files:
        return None
    return ["-M", f"/data/{host}", "-R", files[0] + (":" + files[-1] if len(files) > 1 else "")]


def nfdump_aggregate(host, start, end, extra, filt=None, time_filter=False):
    """Análises agregadas: saída do nfdump direto na tela."""
    sel = selection(host, start, end)
    if sel is None:
        print(f"Nenhum arquivo finalizado de '{host}' no período {start:%d/%m/%Y %H:%M} – {end:%d/%m/%Y %H:%M}.")
        return 1
    tw = f"{start:%Y/%m/%d.%H:%M:%S}-{end:%Y/%m/%d.%H:%M:%S}"
    cmd = ["docker", "exec", L.CONTAINER, "nfdump", *sel, *(["-t", tw] if time_filter else []), *extra]
    if filt:
        cmd.append(filt)
    if os.environ.get("NETFLOW_DEBUG"):
        print("DEBUG:", cmd, file=sys.stderr)
    sys.stdout.flush()  # o nfdump escreve direto no terminal: manter a ordem das mensagens
    return L.run(cmd, capture=False, timeout=3600).returncode


def has_traffic(host, start, end):
    """True se o host tem no período algum registro com destino (NetFlow de tráfego).

    O log de blocos de portas do A10 (CGNAT) não tem destino, protocolo nem bytes."""
    sel = selection(host, start, end)
    if sel is None:
        return False
    r = L.run(["docker", "exec", L.CONTAINER, "nfdump", *sel, "-q", "-c", "1", "-o", "fmt:%da",
               "not dst ip 0.0.0.0"], timeout=600)
    if r.returncode != 0:
        return False
    for x in r.stdout.splitlines():  # o nfdump escreve "No matching flows" quando não há resultado
        try:
            if ipaddress.ip_address(x.strip()).packed.strip(b"\0"):
                return True
        except ValueError:
            continue
    return False


TRAFFIC_ONLY = {"top_destination": "--top-destination", "top_conversations": "--top-conversations",
                "protocols": "--protocols", "ports": "--ports", "between": "--between"}


def fetch(host, start, end, filt=None):
    """Registros do host no período (pelo horário de recebimento). None se não há arquivos."""
    sel = selection(host, start, end)
    if sel is None:
        return None
    cmd = ["docker", "exec", L.CONTAINER, "nfdump", *sel, "-q", "-o", LFMT]
    if filt:
        cmd.append(filt)
    if os.environ.get("NETFLOW_DEBUG"):
        print("DEBUG:", cmd, file=sys.stderr)
    r = L.run(cmd, timeout=3600)
    if r.returncode != 0:
        raise RuntimeError(f"nfdump falhou em {host}: {(r.stderr or r.stdout).strip()[:300]}")
    out = []
    for parts in csv.reader(r.stdout.splitlines()):
        if len(parts) != len(LFIELDS):
            continue
        d = dict(zip(LFIELDS, (p.strip() for p in parts)))
        try:
            t = datetime.strptime(d["tr"][:23], "%Y-%m-%d %H:%M:%S.%f")
        except ValueError:
            continue
        if start <= t <= end:
            d["_t"], d["host"], d["_col"] = t, L.base_name(host), host
            out.append(d)
    return out


def event_key(d):
    """Identidade do registro, igual nos dois coletores (o horário de recebimento difere entre eles)."""
    if not (L.valid_ts(d["tevt"]) or L.valid_ts(d["ts"])):
        return None
    return (d["host"], *(d[f] for f in LFIELDS if f != "tr"))


def fetch_host(name, start, end, filt=None):
    """Registros do equipamento somando os dois coletores, sem repetir. None se não há arquivos."""
    got = [r for r in (fetch(d, start, end, filt) for d in L.physical_dirs(name)) if r is not None]
    return L.merge_records([r for g in got for r in g], event_key) if got else None


def fullest_dir(name, start, end):
    """Para totais (o nfdump não elimina repetidos entre diretórios): o coletor com mais dados no período."""
    def size(d):
        return sum(os.path.getsize(os.path.join(L.host_dir(d), f)) for f in files_in_range(d, start, end))
    return max(L.physical_dirs(name), key=size)


def to_int(s):
    try:
        return int(s)
    except (TypeError, ValueError):
        return 0


def port_ok(d, port):
    a, b = to_int(d["pbstart"]), to_int(d["pbend"])
    return to_int(d["xsp"]) == port or (b > 0 and a <= port <= b)


def evname(d):
    pb = to_int(d["pbend"]) > 0
    if d["evt"] in CREATE:
        return "alocação" if pb else "criação NAT"
    if d["evt"] in DELETE:
        return "liberação" if pb else "remoção NAT"
    return "-" if d["evt"] in ("", "0") else d["evt"]


def public(d):
    if d["xsa"] in NULL_IP:
        return "-"
    if to_int(d["pbend"]) > 0:
        return f"{d['xsa']}:{d['pbstart']}-{d['pbend']}"
    return f"{d['xsa']}:{d['xsp']}"


def print_table(rows, total, multi):
    has_nat = any(d["xsa"] not in NULL_IP for d in rows)
    has_dst = any(d["da"] not in NULL_IP for d in rows)
    cols = [("HORÁRIO (recebido)", lambda d: d["_t"].strftime("%d/%m/%Y %H:%M:%S.%f")[:-3], 23)]
    if multi:
        cols.append(("EQUIPAMENTO", lambda d: d["host"], 0))
    if has_nat:
        cols.append(("EVENTO", evname, 0))
    cols.append(("ORIGEM (privado)", lambda d: d["sa"] + (f":{d['sp']}" if d["sp"] not in ("0", "") else ""), 0))
    if has_nat:
        cols.append(("PÚBLICO / BLOCO", public, 0))
    if has_dst:
        cols += [("DESTINO", lambda d: f"{d['da']}:{d['dp']}", 0), ("PROTO", lambda d: d["pr"], 0),
                 ("BYTES", lambda d: d["byt"], 0)]
    cells = [[f(d) for _, f, _ in cols] for d in rows]
    widths = [max([len(h)] + [len(c[i]) for c in cells]) for i, (h, _, _) in enumerate(cols)]
    print("  ".join(h.ljust(w) for (h, _, _), w in zip(cols, widths)))
    for c in cells:
        print("  ".join(v.ljust(w) for v, w in zip(c, widths)).rstrip())
    shown = len(rows)
    print(f"\n{total} registro(s) no período" + (f" – mostrando os {shown} primeiros (use --limit N ou --export csv)"
                                                 if shown < total else ""))


EXPORT_COLS = [("horario_recebido", lambda d: d["_t"].strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]),
               ("equipamento", lambda d: d["host"]), ("evento", evname), ("proto", lambda d: d["pr"]),
               ("ip_origem", lambda d: d["sa"]), ("porta_origem", lambda d: d["sp"]),
               ("ip_publico", lambda d: d["xsa"]), ("porta_publica", lambda d: d["xsp"]),
               ("bloco_inicio", lambda d: d["pbstart"]), ("bloco_fim", lambda d: d["pbend"]),
               ("ip_destino", lambda d: d["da"]), ("porta_destino", lambda d: d["dp"]),
               ("bytes", lambda d: d["byt"]), ("pacotes", lambda d: d["pkt"])]


def ipfilter(ip):
    try:
        return str(ipaddress.ip_address(ip))
    except ValueError:
        raise ValueError(f"IP inválido: '{ip}' (ex.: 100.64.1.10 ou 203.0.113.10).")


HINTS = {
    "--last": "--last 24h   (30m, 1h, 24h, 7d)",
    "--from": '--from "2026-12-21 08:00"',
    "--to": '--to "2026-12-21 10:00"',
    "--at": '--at "2026-12-21 08:45:10"',
    "--window": "--window 30m",
    "--ip": "--ip 100.64.1.10",
    "--nat-ip": "--nat-ip 203.0.113.10",
    "--nat-port": "--nat-port 40123",
    "--between": "--between 100.64.1.10 100.64.1.11",
    "--filter": '--filter "src ip 100.64.1.10"',
    "--top-source": "--top-source 20",
    "--top-destination": "--top-destination 20",
    "--top-conversations": "--top-conversations 20",
    "--export": "--export csv > saida.csv",
    "--limit": "--limit 500",
    "--order": "--order flows",
}


def main():
    p = L.Parser(prog="netflow-query", description="Consultas NetFlow por equipamento (nfdump)", hints=HINTS,
                                formatter_class=argparse.RawDescriptionHelpFormatter, epilog="""
exemplos (logs de CGNAT do A10):
  netflow-query a10-matriz --last 3h                         últimos registros (alocações/liberações)
  netflow-query a10-matriz --ip 100.64.1.10 --last 24h       histórico de um assinante
  netflow-query a10-matriz --nat-ip 203.0.113.10 --last 24h  quem usou um IP público
  netflow-query a10-matriz --nat-ip 203.0.113.10 --nat-port 40123 --at "2026-12-21 08:45:10"
  netflow-query a10-matriz --from "2026-12-21 08:00" --to "2026-12-21 10:00" --export csv > saida.csv
  netflow-query a10-matriz --last 24h --summary              total de registros
  netflow-query a10-matriz --last 24h --top-source 20        assinantes com mais eventos
  netflow-query --all --last 24h --top-source 10             todos os equipamentos
Para ofícios use o comando show (estado do bloco, lacunas de coleta).
--top-destination, --top-conversations, --protocols, --ports e --between só fazem sentido com
exportadores de NetFlow de tráfego (o log de blocos do A10 não tem destino, protocolo nem bytes).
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
    a.add_argument("--ip", help="registros de/para um IP (ex.: IP privado do assinante)")
    a.add_argument("--between", nargs=2, metavar=("IP1", "IP2"))
    a.add_argument("--summary", action="store_true", help="totais do período")
    a.add_argument("--filter", help="filtro nfdump bruto (avançado), ex.: 'src ip 100.64.1.10'")
    n = p.add_argument_group("CGNAT")
    n.add_argument("--nat-ip", help="IP público (pós-NAT)")
    n.add_argument("--nat-port", type=int, help="porta pública (acha também o bloco que a contém)")
    n.add_argument("--at", help="data/hora de referência"); n.add_argument("--window", default="10m",
                   help="margem antes/depois de --at (padrão 10m)")
    p.add_argument("--export", choices=["csv", "json"], help="formato de saída (listagens)")
    p.add_argument("--limit", type=int, default=None, help="máx. de registros na tela (padrão 100; exportação: todos)")
    p.add_argument("--order", choices=["flows", "bytes", "packets"], default="flows",
                   help="ordenação das análises (padrão flows = quantidade de registros)")
    p.add_argument("--time-filter", action="store_true",
                   help="análises: filtrar pelo horário do fluxo (NetFlow de tráfego; descarta eventos NAT)")
    p.add_argument("--no-time-filter", action="store_true", help=argparse.SUPPRESS)  # compatibilidade
    args = p.parse_args()

    try:
        data = L.load_hosts()
        known = L.logical_hosts(data)
        if args.all:
            hosts = known
        else:
            if not args.host:
                p.error("informe o equipamento ou --all. Equipamentos: " + ", ".join(known))
            L.validate_name(args.host)
            if args.host not in known:
                raise ValueError(f"equipamento desconhecido: '{args.host}'.{L._suggest(args.host, known)} Equipamentos: {', '.join(known)}")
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
            raise ValueError(f"período inválido: o início ({start:%d/%m/%Y %H:%M}) deve ser antes do fim ({end:%d/%m/%Y %H:%M}).")

        filt = None
        if args.nat_ip:
            filt = f"src nat ip {ipfilter(args.nat_ip)}"
        elif args.ip:
            filt = f"host {ipfilter(args.ip)}"
        elif args.between:
            filt = f"host {ipfilter(args.between[0])} and host {ipfilter(args.between[1])}"
        if args.nat_port is not None and not 0 < args.nat_port < 65536:
            raise ValueError(f"porta inválida: {args.nat_port} (use 1 a 65535).")
        if args.filter:
            if any(ch in args.filter for ch in ";`$|&<>\n"):
                raise ValueError("caracteres não permitidos no filtro (; ` $ | & < >).")
            filt = f"({filt}) and ({args.filter})" if filt else args.filter

        o = args.order
        agg = None
        if args.top_source:
            agg = ["-s", f"srcip/{o}", "-n", str(args.top_source)]
        elif args.top_destination:
            agg = ["-s", f"dstip/{o}", "-n", str(args.top_destination)]
        elif args.top_conversations:
            agg = ["-A", "srcip,dstip", "-O", o, "-n", str(args.top_conversations)]
        elif args.protocols:
            agg = ["-s", f"proto/{o}", "-n", "50"]
        elif args.ports:
            agg = ["-s", f"srcport/{o}", "-s", f"dstport/{o}", "-n", "20"]
        elif args.summary:
            agg = ["-I"]

        # análises de tráfego não se aplicam ao log de blocos de portas do CGNAT
        used = [flag for attr, flag in TRAFFIC_ONLY.items() if getattr(args, attr)]
        if used:
            traffic = [h for h in hosts if any(has_traffic(d, start, end) for d in L.physical_dirs(h))]
            if not traffic:
                print(f"{used[0]} não se aplica a {', '.join(hosts)}: no período os registros são eventos de "
                      "alocação/liberação de blocos de portas do CGNAT,\nque não têm destino, protocolo, "
                      "portas de destino nem bytes.\n\nAlternativas:\n"
                      "  netflow-query HOST --last 24h --top-source 20     assinantes com mais eventos\n"
                      "  netflow-query HOST --ip <IP_PRIVADO> --last 24h   histórico de um assinante\n"
                      "  show ip <IP_PUBLICO> port <PORTA> date <DD/MM/AAAA> hour <HH:MM:SS>   ofícios")
                sys.exit(2)
            skipped = [h for h in hosts if h not in traffic]
            if skipped:
                print(f"Ignorados (só eventos de CGNAT, sem dados de tráfego): {', '.join(skipped)}")
            hosts = traffic

        last = data_end([d for h in hosts for d in L.physical_dirs(h)])
        late = L.sync_warning()
        if late:
            print(f"AVISO: {late}.", file=sys.stderr)
        rc = 0
        if agg is not None:
            if not args.time_filter and not args.summary:
                print(f"Período por arquivos horários: {start:%d/%m/%Y %H}h – {end:%d/%m/%Y %H}h "
                      "(registros de CGNAT não têm horário de fluxo)\n")
            for h in hosts:
                if len(hosts) > 1:
                    print(f"\n===== {h} =====")
                d = fullest_dir(h, start, end)
                if len(L.physical_dirs(h)) > 1:
                    print(f"(totais do coletor com mais dados no período: {'o outro' if L.is_peer(d) else 'este'} servidor)")
                rc |= nfdump_aggregate(d, start, end, agg, filt, time_filter=args.time_filter)
        else:
            rows, nofiles = [], []
            for h in hosts:
                got = fetch_host(h, start, end, filt)
                if got is None:
                    nofiles.append(h)
                else:
                    rows += got
            if args.nat_port is not None:
                rows = [d for d in rows if port_ok(d, args.nat_port)]
            rows.sort(key=lambda d: d["_t"])
            total = len(rows)
            limit = args.limit if args.limit is not None else (None if args.export else 100)
            shown = rows[:limit] if limit else rows
            if args.export == "csv":
                wr = csv.writer(sys.stdout)
                wr.writerow([c for c, _ in EXPORT_COLS])
                for d in shown:
                    wr.writerow([f(d) for _, f in EXPORT_COLS])
            elif args.export == "json":
                json.dump([{c: f(d) for c, f in EXPORT_COLS} for d in shown], sys.stdout, ensure_ascii=False, indent=1)
                print()
            elif not rows:
                print(f"Nenhum registro de {', '.join(hosts)} entre {start:%d/%m/%Y %H:%M:%S} e {end:%d/%m/%Y %H:%M:%S}.")
                if args.nat_port is not None:
                    print("Para atender ofícios use: show ip <IP> port <PORTA> date <DD/MM/AAAA> hour <HH:MM:SS>")
                rc = 1
            else:
                print_table(shown, total, len(hosts) > 1)
            if not args.export:
                if nofiles and len(nofiles) == len(hosts):
                    print("Nenhum arquivo finalizado no período.")
                if last and end > last:
                    print(f"Obs.: registros após {last:%d/%m/%Y %H:%M} ainda estão na hora corrente "
                          "e ficam disponíveis após a virada da hora.")
        L.admin_log("query", f"hosts={','.join(hosts)} period={start:%Y-%m-%dT%H:%M}/{end:%Y-%m-%dT%H:%M} "
                             f"filter={filt!r} nat_port={args.nat_port} agg={' '.join(agg or [])}")
        sys.exit(rc)
    except (ValueError, RuntimeError) as e:
        sys.exit(f"ERRO: {e}")


if __name__ == "__main__":
    main()
