#!/usr/bin/env python3
"""netflow-hosts - gerenciador de exportadores NetFlow (A10 Thunder)."""
import argparse
import csv
import json
import os
import shutil
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import nflib as L  # noqa: E402

LINE = "=" * 60


def stale_limit():
    return int(L.ENV["STALE_MINUTES"]) * 60


def flow_state(h):
    if not h.get("enabled"):
        return "INATIVO", "-"
    p, m = L.last_file(L.host_dir(h["name"]))
    if not m:
        return "ATIVO", "sem dados"
    label = datetime.fromtimestamp(m).strftime("%d/%m %H:%M")
    if time.time() - m > stale_limit():
        return "ATIVO", f"{label} (sem dados recentes há {L.ago(m)})"
    return "ATIVO", label


# ------------------------------------------------------------------ operações
def op_add(name, ip, desc, enabled=True, apply=True):
    name = L.validate_new_name(name)
    ip = L.validate_ip(ip)
    desc = L.validate_desc(desc)
    with L.locked():
        data = L.load_hosts()
        if L.find_host(data, name):
            raise ValueError(f"Já existe um host com o nome '{name}'.")
        for h in data["hosts"]:
            if h["ip"] == ip:
                raise ValueError(f"O IP {ip} já está cadastrado no host '{h['name']}'.")
        h = {"name": name, "ip": ip, "description": desc, "enabled": enabled,
             "created_at": datetime.now().isoformat(timespec="seconds"),
             "updated_at": datetime.now().isoformat(timespec="seconds")}
        data["hosts"].append(h)
        L.ensure_host_dir(name)
        L.save_hosts(data)
        L.admin_log("add", f"name={name} ip={ip}")
        result = L.apply_config(data) if apply else (True, "", False)
    return h, result


def op_edit(name, new_name=None, new_ip=None, new_desc=None):
    with L.locked():
        data = L.load_hosts()
        h = L.find_host(data, name)
        if not h:
            raise ValueError(f"Host '{name}' não encontrado.")
        changes = []
        if new_ip is not None and new_ip.strip() and new_ip.strip() != h["ip"]:
            ip = L.validate_ip(new_ip)
            for o in data["hosts"]:
                if o is not h and o["ip"] == ip:
                    raise ValueError(f"O IP {ip} já está em uso pelo host '{o['name']}'.")
            changes.append(f"ip {h['ip']}->{ip}")
            h["ip"] = ip
        if new_desc is not None and new_desc.strip() != h.get("description", "") and new_desc.strip():
            h["description"] = L.validate_desc(new_desc)
            changes.append("description")
        rename = None
        if new_name is not None and new_name.strip() and new_name.strip() != name:
            nn = L.validate_new_name(new_name.strip())
            if L.find_host(data, nn):
                raise ValueError(f"Já existe um host com o nome '{nn}'.")
            if L.rename_blocked(name, nn):
                raise ValueError(f"O diretório {L.rename_blocked(name, nn)} já existe; renomeação abortada para não misturar históricos.")
            rename = nn
        if not changes and not rename:
            return h, (True, "Nada alterado.", False)
        if rename:
            # Para o coletor, move o diretório (mesmo filesystem: rename atômico, sem cópia), sobe de novo.
            with L.sync_lock() as got:
                if not got:
                    raise ValueError("Sincronização com o outro coletor em andamento; tente novamente em instantes.")
                L.compose("stop", "collector", timeout=180)
                L.rename_history(name, rename)
            L.ensure_host_dir(rename)
            h["name"] = rename
            changes.append(f"name {name}->{rename}")
        h["updated_at"] = datetime.now().isoformat(timespec="seconds")
        L.save_hosts(data)
        L.admin_log("edit", f"name={name} " + "; ".join(changes))
        result = L.apply_config(data, force=bool(rename))
    return h, result


def op_set_enabled(name, enabled):
    with L.locked():
        data = L.load_hosts()
        h = L.find_host(data, name)
        if not h:
            raise ValueError(f"Host '{name}' não encontrado.")
        if h.get("enabled") == enabled:
            return h, (True, f"Host já estava {'ATIVO' if enabled else 'INATIVO'}.", False)
        h["enabled"] = enabled
        h["updated_at"] = datetime.now().isoformat(timespec="seconds")
        if enabled:
            L.ensure_host_dir(name)
        L.save_hosts(data)
        L.admin_log("enable" if enabled else "disable", f"name={name}")
        return h, L.apply_config(data)


def op_remove(name):
    """Remove do cadastro. NUNCA apaga o histórico."""
    with L.locked():
        data = L.load_hosts()
        h = L.find_host(data, name)
        if not h:
            raise ValueError(f"Host '{name}' não encontrado.")
        data["hosts"].remove(h)
        L.save_hosts(data)
        L.admin_log("remove", f"name={name} ip={h['ip']} (histórico preservado)")
        return h, L.apply_config(data)


def op_purge(name, assume_yes=False):
    """Exclusão definitiva do histórico de um host que NÃO está cadastrado."""
    L.validate_name(name)
    if L.is_peer(name):
        raise ValueError(f"'{name}' é a cópia do outro coletor. Use: netflow-hosts purge {L.base_name(name)}")
    data = L.load_hosts()
    if L.find_host(data, name):
        raise ValueError(f"O host '{name}' ainda está cadastrado. Remova-o do cadastro antes (netflow-hosts remove {name}).")
    dirs = [L.host_dir(d) for d in (name, L.peer_name(name)) if os.path.isdir(L.host_dir(d))]
    if not dirs:
        raise ValueError(f"Diretório {L.host_dir(name)} não existe.")
    usage = [L.dir_usage(d) for d in dirs]
    size, count = sum(u[0] for u in usage), sum(u[1] for u in usage)
    print(f"ATENÇÃO: exclusão DEFINITIVA de {' e '.join(dirs)}\n  Arquivos: {count}\n  Espaço a liberar: {L.human(size)}")
    if not assume_yes:
        typed = input(f"Digite o nome do host ('{name}') para confirmar: ").strip()
        if typed != name:
            print("Confirmação incorreta. Nada foi apagado.")
            return False
    with L.sync_lock() as got:
        if not got:
            raise ValueError("Sincronização com o outro coletor em andamento; tente novamente em instantes.")
        if L.ENV.get("PEER_ADDR"):
            L.ignore_host(name)  # senão a próxima sincronização traria tudo de volta
        for d in dirs:
            shutil.rmtree(d)
    L.admin_log("purge", f"name={name} files={count} bytes={size}")
    print("Histórico apagado.")
    if L.ENV.get("PEER_ADDR"):
        print(f"O outro coletor ({L.ENV['PEER_ADDR']}) ainda guarda este histórico: execute o purge lá também.")
    return True


def op_import(path):
    rows = []
    if path.lower().endswith(".json"):
        with open(path, encoding="utf-8") as f:
            obj = json.load(f)
        rows = obj["hosts"] if isinstance(obj, dict) else obj
    else:
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    # valida tudo antes de gravar qualquer coisa
    data = L.load_hosts()
    names = {h["name"] for h in data["hosts"]}
    ips = {h["ip"] for h in data["hosts"]}
    parsed, errors = [], []
    for i, r in enumerate(rows, 1):
        try:
            n = L.validate_new_name((r.get("name") or "").strip())
            ip = L.validate_ip(r.get("ip") or "")
            d = L.validate_desc(r.get("description") or "")
            if n in names:
                raise ValueError(f"nome '{n}' duplicado")
            if ip in ips:
                raise ValueError(f"IP {ip} duplicado")
            names.add(n); ips.add(ip)
            en = str(r.get("enabled", "true")).strip().lower() not in ("false", "0", "no", "nao", "não")
            parsed.append((n, ip, d, en))
        except ValueError as e:
            errors.append(f"linha {i}: {e}")
    if errors:
        print("Importação cancelada, nenhum host foi gravado:")
        for e in errors:
            print("  -", e)
        return False
    for n, ip, d, en in parsed:
        op_add(n, ip, d, enabled=en, apply=False)
        print(f"  + {n} ({ip})")
    with L.locked():
        ok, msg, restarted = L.apply_config(L.load_hosts())
    print(f"{len(parsed)} host(s) importado(s). Coletor {'atualizado' if ok else 'COM FALHA: ' + msg}.")
    print("Configuração de cada A10: netflow-hosts a10-config <nome>")
    return ok


# ------------------------------------------------------------------ apresentação
def print_result(result):
    ok, msg, restarted = result
    if restarted:
        print("Coletor atualizado com sucesso." if ok else f"FALHA ao atualizar coletor: {msg}")
        if ok and L.ENV.get("PEER_ADDR"):
            print("O outro coletor recebe o cadastro em até 15 min (netflow-sync status).")
    elif msg:
        print(msg)


def cmd_list(_=None):
    data = L.load_hosts()
    hosts = data["hosts"]
    print("\nHOSTS CADASTRADOS\n")
    wn = max([4] + [len(h["name"]) for h in hosts]) + 2
    wi = max([11] + [len(h["ip"]) for h in hosts]) + 2
    fmt = "{:<%d} {:<%d} {:<9} {}" % (wn, wi)
    print(fmt.format("NOME", "ENDEREÇO IP", "STATUS", "ÚLTIMO FLUXO"))
    print("-" * (wn + wi + 50))
    for h in sorted(hosts, key=lambda x: x["name"]):
        st, last = flow_state(h)
        print(fmt.format(h["name"], h["ip"], st, last))
    print("-" * (wn + wi + 50))
    act = sum(1 for h in hosts if h.get("enabled"))
    print(f"\nTotal de hosts: {len(hosts)}\nAtivos: {act}\nInativos: {len(hosts) - act}\n")
    orphans = L.orphan_hosts(data)
    if orphans:
        print("Históricos de hosts removidos do cadastro (preservados): " + ", ".join(sorted(orphans)) + "\n")


def last_record(name, closed_path):
    """Horário do último registro no último arquivo fechado (evento > fim do fluxo > recebimento)."""
    if not closed_path:
        return None, None
    rel = os.path.relpath(closed_path, L.host_dir(name))
    r = L.run(["docker", "exec", L.CONTAINER, "nfdump", "-r", f"/data/{name}/{rel}", "-q",
               "-o", "csv:%tevt,%te,%tr"], timeout=300)
    if r.returncode != 0:
        return None, None
    best, n = "", 0
    for line in r.stdout.splitlines():
        parts = line.split(",")
        if len(parts) != 3 or not parts[0][:1].isdigit():
            continue
        n += 1
        t = next((p for p in parts if p and not p.startswith("0000")), "")
        best = max(best, t)
    return (best[:19].replace("-", "/", 2) if best else None), n


def cmd_show(name):
    data = L.load_hosts()
    h = L.find_host(data, name)
    if not h:
        raise ValueError(f"Host '{name}' não encontrado.")
    d = L.host_dir(name)
    size, count = L.dir_usage(d)
    p, m = L.last_file(d)
    cp, cts = L.last_closed_file(d)
    st, last = flow_state(h)
    last_rec, n_rec = last_record(name, cp)
    print(f"""
{LINE}
HOST {h['name']}
{LINE}
Nome ............... {h['name']}
Endereço IP ........ {h['ip']}
Descrição .......... {h.get('description', '')}
Status ............. {st}
Data de cadastro ... {h.get('created_at', '-')}
Última alteração ... {h.get('updated_at', '-')}
Diretório .......... {d}
Último arquivo ..... {p or '-'}
Última gravação .... {datetime.fromtimestamp(m).strftime('%d/%m/%Y %H:%M:%S') + f' (há {L.ago(m)})' if m else '-'}
Último arq. fechado  {cp or '-'}
Último registro .... {last_rec or '-'}{f'  ({n_rec} registros no último arquivo fechado)' if n_rec is not None else ''}
Espaço utilizado ... {L.human(size)}
Arquivos ........... {count}
""")


def cmd_status(_=None):
    data = L.load_hosts()
    st = L.container_state()
    print(f"\n{LINE}\nSTATUS DA COLETA\n{LINE}")
    if st:
        up = "-"
        try:
            started = datetime.fromisoformat(st["started"][:19])
            from datetime import timezone
            started = started.replace(tzinfo=timezone.utc)
            up = L.ago(started.timestamp())
        except Exception:
            pass
        print(f"Container ......... {L.CONTAINER}: {st['status']} (health: {st['health']})")
        print(f"Tempo de atividade  {up}")
    else:
        print(f"Container ......... {L.CONTAINER}: NÃO ENCONTRADO")
    r = L.run(["docker", "exec", L.CONTAINER, "sh", "-c", "pgrep -a nfcapd || true"])
    print(f"Processo nfcapd ... {'em execução' if 'nfcapd' in (r.stdout or '') else 'NÃO está em execução'}")
    r = L.run(["ss", "-Hulnp", f"sport = :{L.ENV['COLLECTOR_PORT']}"])
    print(f"Porta UDP ......... {L.ENV['COLLECTOR_PORT']} ({'escutando' if r.stdout.strip() else 'NÃO escutando'})")
    hosts = data["hosts"]
    print(f"Hosts cadastrados . {len(hosts)} (ativos: {sum(1 for h in hosts if h.get('enabled'))})")
    du = shutil.disk_usage(L.DATA_DIR) if os.path.isdir(L.DATA_DIR) else None
    if du:
        pct = du.used * 100 / du.total
        lvl = "CRÍTICO" if pct >= int(L.ENV["DISK_CRIT_PCT"]) else "AVISO" if pct >= int(L.ENV["DISK_WARN_PCT"]) else "OK"
        print(f"Disco de dados .... {L.human(du.used)} usados de {L.human(du.total)} ({pct:.1f}%) livre {L.human(du.free)} [{lvl}]")
    total_files = 0
    w = max([4] + [len(h["name"]) for h in hosts]) + 2
    print(f"\n{'NOME':<{w}} {'STATUS':<9} {'ARQUIVOS':>9} {'ESPAÇO':>10}  ÚLTIMO FLUXO")
    print("-" * (w + 70))
    for h in sorted(hosts, key=lambda x: x["name"]):
        size, count = L.dir_usage(L.host_dir(h["name"]))
        total_files += count
        s, last = flow_state(h)
        print(f"{h['name']:<{w}} {s:<9} {count:>9} {L.human(size):>10}  {last}")
    print("-" * (w + 70))
    print(f"Total de arquivos: {total_files}\n")


def cmd_storage(_=None):
    print(f"\n{LINE}\nARMAZENAMENTO\n{LINE}")
    du = shutil.disk_usage(L.DATA_DIR)
    print(f"{L.DATA_DIR}: total {L.human(du.total)}, usado {L.human(du.used)} ({du.used * 100 / du.total:.1f}%), livre {L.human(du.free)}")
    print(f"Retenção configurada: {L.ENV['RETENTION_DAYS']} dias\n")
    rows = []
    for d in sorted(os.listdir(L.DATA_DIR)):
        if os.path.isdir(L.host_dir(d)):
            size, count = L.dir_usage(L.host_dir(d))
            rows.append((d, size, count))
    w = max([4] + [len(r[0]) for r in rows]) + 2
    for d, size, count in rows:
        print(f"  {d:<{w}} {L.human(size):>10}  {count:>7} arquivos{'  (cópia do outro coletor)' if L.is_peer(d) else ''}")
    print()


# ------------------------------------------------------------------ menu interativo
def ask(prompt, default=None):
    s = input(f"{prompt}{f' [{default}]' if default else ''}: ").strip()
    return s or (default or "")


def confirm(prompt):
    return ask(f"{prompt} (S/N)").lower() in ("s", "sim", "y", "yes")


def ask_valid(prompt, validator, default=None):
    """Pergunta até receber um valor válido (ENTER vazio em campo obrigatório repete a pergunta)."""
    while True:
        v = ask(prompt, default)
        try:
            return validator(v)
        except ValueError as e:
            print(f"  ERRO: {e}")


def interactive_add(name=None, ip=None, desc=None):
    print("\nCADASTRAR NOVO HOST\n")
    data = L.load_hosts()

    def v_name(n):
        n = L.validate_new_name(n.strip())
        if L.find_host(data, n):
            raise ValueError(f"Já existe um host com o nome '{n}'.")
        return n

    def v_ip(i):
        i = L.validate_ip(i)
        for h in data["hosts"]:
            if h["ip"] == i:
                raise ValueError(f"O IP {i} já está cadastrado no host '{h['name']}'.")
        return i

    name = ask_valid("Nome do equipamento (ex.: a10-matriz)", v_name, name)
    ip = ask_valid("Endereço IP do exportador (source-address do A10)", v_ip, ip)
    desc = ask_valid("Descrição", L.validate_desc, desc)
    print(f"Porta de coleta: {L.ENV['COLLECTOR_PORT']} (compartilhada por todos os hosts)")
    if not confirm("Confirmar cadastro"):
        print("Cadastro cancelado.")
        return None
    h, res = op_add(name, ip, desc)
    print(f"\nHost cadastrado com sucesso!\n\nNome: {h['name']}\nIP: {h['ip']}\n"
          f"Diretório: {L.host_dir(h['name'])}\nStatus: ATIVO")
    print_result(res)
    L.print_a10_config(h)
    return h


def pick_host(data):
    if not data["hosts"]:
        print("Nenhum host cadastrado.")
        return None
    names = sorted(h["name"] for h in data["hosts"])
    for i, n in enumerate(names, 1):
        print(f"  {i} - {n}")
    s = ask("Host (número ou nome)")
    if s.isdigit() and 1 <= int(s) <= len(names):
        return names[int(s) - 1]
    return s if s in names else None


# ------------------------------------------------------------------ comandos (menu e CLI)
def need_tty(msg="informe o nome do host (modo não interativo)."):
    if not sys.stdin.isatty():
        raise ValueError(msg)


def resolve_host(name, title="Selecione o host"):
    """Nome informado -> valida; ausente -> lista e pergunta."""
    data = L.load_hosts()
    if name:
        if not L.find_host(data, name):
            raise ValueError(f"Host '{name}' não encontrado. Use: netflow-hosts list")
        return name
    need_tty()
    print(f"\n{title}:")
    n = pick_host(data)
    if not n:
        raise ValueError("Host inválido.")
    return n


def h_add(a):
    L.require_root()
    if a.name and a.ip:
        h, res = op_add(a.name, a.ip, a.description or "", enabled=not a.disabled)
        print(f"Host cadastrado: {h['name']} {h['ip']} -> {L.host_dir(h['name'])} [{'ATIVO' if h['enabled'] else 'INATIVO'}]")
        print_result(res)
        L.print_a10_config(h)
    else:
        need_tty("informe --name e --ip (modo não interativo).")
        interactive_add(a.name, a.ip, a.description)


def h_list(a):
    cmd_list()


def h_show(a):
    cmd_show(resolve_host(a.name))


def h_edit(a):
    L.require_root()
    name = resolve_host(a.name, "Host a editar")
    if a.new_name is None and a.ip is None and a.description is None:
        need_tty()
        cur = L.find_host(L.load_hosts(), name)
        print(f"\nEDITAR HOST {cur['name']} (ENTER mantém o valor atual)")
        a.new_name = ask("Nome", cur["name"])
        a.ip = ask("Endereço IP", cur["ip"])
        a.description = ask("Descrição", cur.get("description", ""))
        if a.new_name != cur["name"]:
            print("A renomeação para o coletor por alguns segundos e move o histórico para o novo diretório.")
        if not confirm("Confirmar alteração"):
            print("Nada alterado.")
            return
    old_ip = L.find_host(L.load_hosts(), name)["ip"]
    h, res = op_edit(name, a.new_name, a.ip, a.description)
    print(f"Host '{h['name']}' atualizado.")
    print_result(res)
    if h["ip"] != old_ip:
        L.print_a10_config(h)


def _set(a, enabled):
    L.require_root()
    name = resolve_host(a.name, "Host a " + ("ativar" if enabled else "desativar"))
    h, res = op_set_enabled(name, enabled)
    print(f"Host '{name}' {'ATIVADO' if enabled else 'DESATIVADO'} (histórico preservado).")
    print_result(res)


def h_enable(a):
    _set(a, True)


def h_disable(a):
    _set(a, False)


def h_remove(a):
    L.require_root()
    picked = not a.name
    name = resolve_host(a.name, "Host a remover do cadastro")
    if (picked or not a.yes) and sys.stdin.isatty():
        if not confirm(f"Remover '{name}' do cadastro? (o histórico NÃO será apagado)"):
            print("Nada alterado.")
            return
    h, res = op_remove(name)
    print(f"Host '{name}' removido do cadastro. Histórico preservado em {L.host_dir(name)}")
    print(f"Para apagar o histórico definitivamente: netflow-hosts purge {name}")
    print_result(res)


def h_status(a):
    cmd_status()


def h_storage(a):
    cmd_storage()


def h_restart(a):
    L.require_root()
    if not a.yes:
        need_tty("use --yes para confirmar o reinício em modo não interativo.")
        if not confirm("Reiniciar o coletor? (interrupção de poucos segundos na coleta)"):
            print("Nada alterado.")
            return
    ok, msg = L.restart_collector()
    print("Coletor reiniciado." if ok else f"Falha: {msg}")


def h_diag(a):
    r = L.run([sys.executable, os.path.join(os.path.dirname(os.path.realpath(__file__)), "diagnostics.py")],
              capture=False, timeout=600)
    if a.cmd != "menu":
        sys.exit(r.returncode)


def h_purge(a):
    L.require_root()
    name = a.name
    if not name:
        need_tty()
        data = L.load_hosts()
        orphans = L.orphan_hosts(data)
        if not orphans:
            print("Não há históricos de hosts removidos. (Remova o host do cadastro antes de apagar o histórico.)")
            return
        print("\nHistóricos de hosts removidos do cadastro:")
        for i, n in enumerate(orphans, 1):
            usage = [L.dir_usage(L.host_dir(d)) for d in L.physical_dirs(n)]
            size, count = sum(u[0] for u in usage), sum(u[1] for u in usage)
            print(f"  {i} - {n}  ({count} arquivos, {L.human(size)})")
        s = ask("Histórico a excluir (número ou nome)")
        name = orphans[int(s) - 1] if s.isdigit() and 1 <= int(s) <= len(orphans) else s
        if name not in orphans:
            raise ValueError("Opção inválida.")
    op_purge(name, a.yes)


def h_a10(a):
    data = L.load_hosts()
    L.print_a10_config(L.find_host(data, resolve_host(a.name)))


def h_import(a):
    L.require_root()
    sys.exit(0 if op_import(a.file) else 1)


def h_apply(a):
    L.require_root()
    with L.locked():
        print_result(L.apply_config(L.load_hosts(), force=True))


# número do menu, comando, apelidos, descrição, função
COMMANDS = [
    ("1", "add", ["cadastrar", "adicionar", "novo", "new", "create"], "Cadastrar novo host", h_add),
    ("2", "list", ["listar", "ls", "hosts"], "Listar hosts cadastrados", h_list),
    ("3", "show", ["detalhes", "consultar", "info", "ver"], "Consultar detalhes de um host", h_show),
    ("4", "edit", ["editar", "alterar", "modify"], "Editar host", h_edit),
    ("5", "enable", ["ativar", "habilitar", "on"], "Ativar host", h_enable),
    ("6", "disable", ["desativar", "desabilitar", "off"], "Desativar host", h_disable),
    ("7", "remove", ["remover", "delete", "del", "rm", "excluir-host"], "Remover host (preserva histórico)", h_remove),
    ("8", "status", ["coleta", "estado"], "Consultar status da coleta", h_status),
    ("9", "storage", ["armazenamento", "disco", "df"], "Consultar armazenamento", h_storage),
    ("10", "restart", ["reiniciar", "reload"], "Reiniciar coletor NetFlow", h_restart),
    ("11", "diag", ["diagnostico", "diagnóstico", "diagnostics", "check"], "Diagnóstico do sistema", h_diag),
    ("12", "purge", ["excluir-historico", "apagar-historico", "wipe"], "Excluir definitivamente histórico de host removido", h_purge),
    ("13", "a10-config", ["config-a10", "a10", "config"], "Gerar configuração NetFlow para o A10", h_a10),
    ("", "import", ["importar"], "Importar hosts de arquivo CSV/JSON", h_import),
    ("", "apply", ["aplicar"], "Regenerar configuração/firewall e reiniciar o coletor", h_apply),
]
BY_NAME = {}
for _num, _cmd, _al, _d, _f in COMMANDS:
    for k in [_cmd, *_al] + ([_num] if _num else []):
        BY_NAME[k] = _cmd
FUNCS = {c[1]: c[4] for c in COMMANDS}


def print_help():
    print("netflow-hosts - gerenciador de exportadores NetFlow (A10 Thunder)\n")
    print("Uso: netflow-hosts                      abre o menu interativo")
    print("     netflow-hosts <comando> [opções]   executa um item direto (nome, apelido ou número do menu)\n")
    print(f"  {'Nº':>3}  {'COMANDO':<12} {'APELIDOS':<44} DESCRIÇÃO")
    for num, cmd, al, desc, _ in COMMANDS:
        print(f"  {num:>3}  {cmd:<12} {', '.join(al[:4]):<44} {desc}")
    print("""
Sem o nome do host, os comandos que precisam de um mostram a lista para escolher.

Exemplos:
  netflow-hosts add                                    (pergunta nome, IP e descrição)
  netflow-hosts add --name a10-pop2 --ip 10.0.0.60 --description "A10 POP 2"
  netflow-hosts remove a10-pop2        |  netflow-hosts delete  |  netflow-hosts 7
  netflow-hosts edit a10-pop2 --ip 10.0.0.61
  netflow-hosts disable a10-pop2       |  netflow-hosts enable a10-pop2
  netflow-hosts a10-config a10-pop2
  netflow-hosts purge a10-pop2 --yes
  netflow-hosts restart --yes
Detalhes de um comando: netflow-hosts <comando> -h""")


HINTS = {
    "--name": "--name a10-pop2   (minúsculas, números e hífen)",
    "--ip": "--ip 10.0.0.60   (IP de origem do A10, o source-address)",
    "--description": '--description "A10 POP 2"',
    "--new-name": "--new-name a10-pop2-novo",
    "file": "netflow-hosts import hosts.csv   (colunas: name,ip,description,enabled)",
}


def build_parser():
    p = L.Parser(prog="netflow-hosts", add_help=False, hints=HINTS)
    sub = p.add_subparsers(dest="cmd")
    for num, cmd, al, desc, _ in COMMANDS:
        sp = sub.add_parser(cmd, help=desc, description=desc, hints=HINTS)
        if cmd == "add":
            sp.add_argument("--name"); sp.add_argument("--ip"); sp.add_argument("--description")
            sp.add_argument("--disabled", action="store_true", help="cadastra inativo (exige --name e --ip)")
        elif cmd == "edit":
            sp.add_argument("name", nargs="?"); sp.add_argument("--new-name"); sp.add_argument("--ip")
            sp.add_argument("--description")
        elif cmd in ("show", "enable", "disable", "a10-config"):
            sp.add_argument("name", nargs="?")
        elif cmd in ("remove", "purge"):
            sp.add_argument("name", nargs="?")
            sp.add_argument("--yes", "-y", action="store_true", help="não pedir confirmação")
        elif cmd == "restart":
            sp.add_argument("--yes", "-y", action="store_true", help="não pedir confirmação")
        elif cmd == "import":
            sp.add_argument("file", help="arquivo .json ou .csv (colunas: name,ip,description,enabled)")
    return p


def menu():
    L.require_root()
    parser = build_parser()
    items = [(c[0], c[1], c[3]) for c in COMMANDS if c[0]]
    while True:
        print(f"\n{'=' * 50}\n{'NETFLOW MANAGER':^50}\n{'=' * 50}\n")
        for num, cmd, desc in items:
            print(f"  {num:>2} - {desc}")
        print(f"\n   0 - Sair\n\n{'=' * 50}")
        opt = input("Selecione uma opção: ").strip().lower()
        if opt in ("0", "q", "sair", "exit"):
            return
        cmd = BY_NAME.get(opt)
        if not cmd or cmd in ("import", "apply"):
            print("Opção inválida.")
            continue
        args = parser.parse_args([cmd])
        args.cmd = "menu"
        try:
            FUNCS[cmd](args)
        except (ValueError, OSError) as e:
            print(f"\nERRO: {e}")
        except KeyboardInterrupt:
            print("\nOperação cancelada.")
        except SystemExit:
            pass
        input("\nPressione ENTER para continuar...")


def main():
    argv = sys.argv[1:]
    if not argv:
        try:
            return menu()
        except (KeyboardInterrupt, EOFError):
            print()
            return
    first = argv[0].lower()
    if first in ("-h", "--help", "help", "ajuda", "?"):
        return print_help()
    cmd = BY_NAME.get(first)
    if not cmd:
        import difflib
        sug = difflib.get_close_matches(first, list(BY_NAME), n=3, cutoff=0.5)
        sug = list(dict.fromkeys(BY_NAME[s] for s in sug))
        sys.stderr.write(f"ERRO: comando desconhecido: '{argv[0]}'."
                         + (f" Você quis dizer {' ou '.join(sug)}?" if sug else "")
                         + "\nAjuda: netflow-hosts help   (ou TAB para ver os comandos)\n")
        sys.exit(2)
    args = build_parser().parse_args([cmd, *argv[1:]])
    try:
        FUNCS[cmd](args)
    except ValueError as e:
        sys.exit(f"ERRO: {e}")
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nOperação cancelada. Nada foi alterado.")


if __name__ == "__main__":
    main()
