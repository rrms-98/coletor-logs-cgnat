#!/usr/bin/env python3
"""Completar com TAB (bash) para os comandos do NetFlow Manager.

Chamado por /etc/bash_completion.d/netflow:
    complete.py <programa> <índice_da_palavra> <palavras após o programa...>
Imprime um candidato por linha. "__FILES__" pede ao bash para completar nomes de arquivo.
"""
import importlib.util
import os
import sys
from datetime import date, timedelta

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)
FILES = ["__FILES__"]


def nflib():
    import nflib as L
    return L


def registered(state=None, describe=False):
    try:
        L = nflib()
        hosts = L.load_hosts()["hosts"]
    except Exception:
        return []
    if state == "active":
        hosts = [h for h in hosts if h.get("enabled")]
    elif state == "inactive":
        hosts = [h for h in hosts if not h.get("enabled")]
    hosts = sorted(hosts, key=lambda h: h["name"])
    if describe:
        return [(h["name"], f"{h['ip']:<15} {'ATIVO' if h.get('enabled') else 'INATIVO':<8} {h.get('description', '')}")
                for h in hosts]
    return [h["name"] for h in hosts]


def data_hosts():
    try:
        L = nflib()
        return sorted({L.base_name(d) for d in L.data_dirs()})
    except Exception:
        return []


def all_hosts():
    return sorted(set(registered()) | set(data_hosts()))


def orphans():
    reg = set(registered())
    return [d for d in data_hosts() if d not in reg]


def hosts_module():
    spec = importlib.util.spec_from_file_location("nh", os.path.join(HERE, "netflow-hosts.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


OPT_DESC = {
    # netflow-hosts
    "--name": "nome do equipamento", "--ip": "IP do exportador (source-address do A10)",
    "--description": "descrição", "--disabled": "cadastrar inativo", "--new-name": "novo nome (move o histórico)",
    "--yes": "não pedir confirmação", "-h": "ajuda do comando",
    # show / cgnat
    "port": "porta pública", "date": "data (DD/MM/AAAA)", "hour": "hora (HH:MM:SS)",
    "timezone": "fuso do horário do ofício", "window": "margem antes/depois (padrão 10m)",
    "host": "restringir a um A10", "csv": "gravar resultado em CSV",
    # netflow-query
    "--all": "todos os equipamentos", "--last": "janela até agora (1h, 24h...)", "--from": "início AAAA-MM-DD HH:MM",
    "--to": "fim AAAA-MM-DD HH:MM", "--top-source": "top IPs de origem", "--top-destination": "top IPs de destino",
    "--top-conversations": "top conversações", "--protocols": "protocolos", "--ports": "portas",
    "--between": "tráfego entre dois IPs", "--summary": "resumo do período", "--filter": "filtro nfdump bruto",
    "--nat-ip": "IP público (pós-NAT)", "--nat-port": "porta pública", "--at": "data/hora do evento",
    "--window": "margem de --at", "--export": "csv ou json", "--limit": "máx. de registros",
    "--order": "ordenação (padrão flows)", "--time-filter": "análises: filtrar pelo horário do fluxo (NetFlow de tráfego)",
    # backup / retention
    "--host": "equipamento", "--dry-run": "só simular", "--days": "dias de retenção",
    "run": "executar backup incremental", "verify": "verificar integridade (SHA-256)",
    "restore": "restaurar arquivos ausentes", "restore-config": "restaurar configuração de um backup",
}


def unused(opts, words):
    return [(o, OPT_DESC.get(o, "")) for o in opts if o not in words]


# ------------------------------------------------------------------ netflow-hosts
def c_hosts(words, cur, prev):
    m = hosts_module()
    if len(words) == 1:
        def d(c):
            return f"{('(' + c[0] + ')') if c[0] else '':<5} {c[3]}"
        if not cur:  # TAB vazio: um comando por linha, na ordem do menu
            return [(c[1], d(c) + f"   [{c[2][0]}]") for c in m.COMMANDS] + [("help", "      Lista de comandos e exemplos")]
        out = [(c[1], d(c)) for c in m.COMMANDS]
        out += [(a, f"= {c[1]:<11} {c[3]}") for c in m.COMMANDS for a in c[2]]
        return out + [("help", "Lista de comandos"), ("ajuda", "Lista de comandos")]
    cmd = m.BY_NAME.get(words[0].lower())
    if not cmd:
        return []
    opts = {
        "add": ["--name", "--ip", "--description", "--disabled"],
        "edit": ["--new-name", "--ip", "--description"],
        "remove": ["--yes"], "purge": ["--yes"], "restart": ["--yes"],
    }.get(cmd, [])
    if prev in ("--name", "--ip", "--description", "--new-name"):
        return []
    if cur.startswith("-"):
        return unused(opts + ["-h"], words)
    positional = [w for i, w in enumerate(words[1:-1], 1)
                  if not w.startswith("-") and words[i - 1] not in ("--name", "--ip", "--description", "--new-name")]
    if positional:
        return unused(opts, words)
    if cmd in ("show", "edit", "remove", "a10-config"):
        return registered(describe=True)
    if cmd == "enable":
        return registered("inactive", True) or registered(describe=True)
    if cmd == "disable":
        return registered("active", True)
    if cmd == "purge":
        out = []
        for n in orphans():
            try:
                L = nflib()
                usage = [L.dir_usage(L.host_dir(d)) for d in L.physical_dirs(n)]
                size, count = sum(u[0] for u in usage), sum(u[1] for u in usage)
                out.append((n, f"histórico de host removido: {count} arquivos, {L.human(size)}"))
            except Exception:
                out.append(n)
        return out
    if cmd == "import":
        return FILES
    return unused(opts, words)


# ------------------------------------------------------------------ show / cgnat
SHOW_OPTS = ["port", "date", "hour", "timezone", "window", "host", "csv"]


def show_key(w):
    """Palavra-chave do show (aceita abreviação, apelidos e a forma antiga com hífen) ou None."""
    try:
        import cgnat
        k, _ = cgnat.keyword(w)
        return cgnat.CANON.get(k) if k else None
    except Exception:
        return None


def c_show(words, cur, prev):
    if len(words) == 1:
        return ["ip"]
    if prev == "ip" and len(words) == 2:
        return []
    used = {show_key(w) for i, w in enumerate(words[2:-1], 2) if (i - 2) % 2 == 0}
    p = show_key(prev) if len(words) > 3 and (len(words) - 4) % 2 == 0 else None
    if p == "host":
        reg = dict(registered(describe=True))
        return [(h, reg.get(h, "histórico de host removido")) for h in all_hosts()]
    if p == "date":
        d = date.today()
        return [d.strftime("%d/%m/%Y"), (d - timedelta(days=1)).strftime("%d/%m/%Y")]
    if p == "timezone":
        out = ["UTC", "-03", "-04", "America/Sao_Paulo"]
        try:
            tz = nflib().ENV.get("TZ", "")
            if tz and tz not in out:
                out.append(tz)  # fuso configurado no servidor
        except Exception:
            pass
        return out
    if p == "window":
        return ["5m", "10m", "30m", "1h", "2h"]
    if p == "csv":
        return FILES
    if p in ("port", "hour"):
        return []
    return [(o, OPT_DESC.get(o, "")) for o in SHOW_OPTS if o not in used]


# ------------------------------------------------------------------ netflow-query
QUERY_OPTS = ["--all", "--last", "--from", "--to", "--top-source", "--top-destination", "--top-conversations",
              "--protocols", "--ports", "--ip", "--between", "--summary", "--filter", "--nat-ip", "--nat-port",
              "--at", "--window", "--export", "--limit", "--order", "--time-filter", "-h"]


def c_query(words, cur, prev):
    vals = {"--last": ["30m", "1h", "6h", "24h", "7d"], "--window": ["5m", "10m", "30m", "1h"],
            "--export": ["csv", "json"], "--order": ["bytes", "packets", "flows"],
            "--top-source": ["10", "20", "50"], "--top-destination": ["10", "20", "50"],
            "--top-conversations": ["10", "20", "50"], "--limit": ["100", "1000"]}
    if prev in vals:
        return vals[prev]
    if prev in ("--from", "--to", "--at", "--ip", "--between", "--filter", "--nat-ip", "--nat-port"):
        return []
    if len(words) == 1 and not cur.startswith("-"):
        reg = dict(registered(describe=True))
        return [(h, reg.get(h, "histórico de host removido")) for h in all_hosts()] + [("--all", OPT_DESC["--all"])]
    return unused(QUERY_OPTS, words)


# ------------------------------------------------------------------ netflow-backup / retention
def c_backup(words, cur, prev):
    if len(words) == 1:
        return [(s, OPT_DESC[s]) for s in ("run", "verify", "restore", "restore-config")]
    sub = words[0]
    if sub == "restore":
        if prev == "--host":
            try:
                L = nflib()
                base = os.path.join(L.ENV["BACKUP_DIR"], "data")
                return sorted(os.listdir(base)) if os.path.isdir(base) else []
            except Exception:
                return []
        return unused(["--host", "--dry-run"], words)
    if sub == "restore-config" and len(words) == 2:
        try:
            L = nflib()
            d = os.path.join(L.ENV["BACKUP_DIR"], "config")
            return sorted((os.path.join(d, f) for f in os.listdir(d) if f.endswith(".tar.gz")), reverse=True)
        except Exception:
            return FILES
    return []


def c_retention(words, cur, prev):
    if prev == "--days":
        return ["90", "365", "400"]
    return unused(["--dry-run", "--days"], words)


def c_sync(words, cur, prev):
    if len(words) == 1:
        return [("run", "sincronizar agora"), ("status", "situação da redundância"),
                ("resolve", "cadastro alterado nos dois servidores"), ("unpair", "desfazer o par")]
    return ["local", "par"] if words[0] == "resolve" and len(words) == 2 else []


PROGS = {"netflow-sync": c_sync, "netflow-hosts": c_hosts, "show": c_show, "cgnat": c_show, "netflow-query": c_query,
         "netflow-backup": c_backup, "netflow-retention": c_retention}


def main():
    # complete.py <colunas_do_terminal> <programa> <índice> <palavras...>
    if len(sys.argv) < 4:
        return
    try:
        cols = max(40, int(sys.argv[1]))
    except ValueError:
        cols = 80
    prog, cword, words = os.path.basename(sys.argv[2]), int(sys.argv[3]), sys.argv[4:]
    words = words[:cword] if cword >= 1 else []
    if not words:
        words = [""]
    cur = words[-1]
    prev = words[-2] if len(words) >= 2 else ""
    fn = PROGS.get(prog)
    if not fn:
        return
    try:
        cands = fn(words, cur, prev)
    except Exception:
        return
    if cands == FILES:
        print("__FILES__")
        return
    # normaliza para (valor, descrição) e filtra pelo que já foi digitado
    items, seen = [], set()
    for c in cands:
        v, desc = (c if isinstance(c, tuple) else (c, ""))
        if v.startswith(cur) and v not in seen:
            seen.add(v)
            items.append((v, desc))
    if len(items) == 1:
        print(items[0][0])  # único candidato: insere só o valor
        return
    if not any(d for _, d in items):
        for v, _ in items:
            print(v)
        return
    # vários candidatos com descrição: uma opção por linha. Cada linha é preenchida até passar da
    # metade da largura do terminal, o que faz o bash listar em uma única coluna vertical.
    w = max(len(v) for v, _ in items) + 2
    width = cols // 2 + 1
    for v, d in items:
        line = f"{v:<{w}}{d}"
        print(line.ljust(width) if len(line) < width else line[:cols - 2])


if __name__ == "__main__":
    main()
