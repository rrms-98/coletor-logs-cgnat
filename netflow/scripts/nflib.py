"""Biblioteca comum do NetFlow Manager (somente stdlib)."""
import fcntl
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime

BASE = os.environ.get("NETFLOW_BASE", "/opt/netflow")
ENV_FILE = os.path.join(BASE, ".env")
HOSTS_FILE = os.path.join(BASE, "config", "hosts.json")
LOCK_FILE = os.path.join(BASE, "config", ".hosts.lock")
GEN_FILE = os.path.join(BASE, "generated", "collector.json")
ADMIN_LOG = os.path.join(BASE, "logs", "admin.log")
COMPOSE_FILE = os.path.join(BASE, "docker-compose.yml")
CONTAINER = "netflow-collector"

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
FILE_RE = re.compile(r"^nfcapd\.(\d{12})$")


# ---------------------------------------------------------------- env
def load_env():
    env = {
        "DATA_DIR": "/srv/netflow/data",
        "BACKUP_DIR": "/srv/netflow/backups",
        "ARCHIVE_DIR": "/srv/netflow/archive",
        "COLLECTOR_PORT": "2055",
        "ROTATION_SECONDS": "3600",
        "RETENTION_DAYS": "90",
        "COMPRESSION": "lz4",
        "DISK_WARN_PCT": "80",
        "DISK_CRIT_PCT": "90",
        "STALE_MINUTES": "90",
        "NETFLOW_UID": "10055",
    }
    if os.path.exists(ENV_FILE):
        with open(ENV_FILE, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env


ENV = load_env()
DATA_DIR = ENV["DATA_DIR"]


# ---------------------------------------------------------------- log
def admin_log(action, detail=""):
    os.makedirs(os.path.dirname(ADMIN_LOG), exist_ok=True)
    user = os.environ.get("SUDO_USER") or os.environ.get("USER") or str(os.getuid())
    line = f"{datetime.now().isoformat(timespec='seconds')} user={user} action={action} {detail}\n"
    with open(ADMIN_LOG, "a", encoding="utf-8") as f:
        f.write(line)


# ---------------------------------------------------------------- validation
def validate_name(name):
    if not name or not NAME_RE.match(name):
        raise ValueError("Nome inválido: use 1-63 caracteres minúsculos, números e hífen (ex.: a10-matriz).")
    return name


def validate_ip(ip):
    try:
        addr = ipaddress.ip_address(ip.strip())
    except ValueError:
        raise ValueError(f"Endereço IP inválido: {ip!r}")
    if addr.is_unspecified or addr.is_multicast or addr.is_loopback:
        raise ValueError(f"Endereço IP não permitido para exportador: {ip}")
    return str(addr)


def validate_desc(desc):
    desc = (desc or "").strip()
    if len(desc) > 200 or any(ord(c) < 32 for c in desc):
        raise ValueError("Descrição inválida (máx. 200 caracteres, sem caracteres de controle).")
    return desc


# ---------------------------------------------------------------- hosts.json
@contextmanager
def locked():
    os.makedirs(os.path.dirname(LOCK_FILE), exist_ok=True)
    with open(LOCK_FILE, "w") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)


def atomic_write_json(path, data, mode=0o640):
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
        dfd = os.open(d, os.O_DIRECTORY)
        os.fsync(dfd)
        os.close(dfd)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def load_hosts():
    if not os.path.exists(HOSTS_FILE):
        return {"version": 1, "hosts": []}
    with open(HOSTS_FILE, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict) or not isinstance(data.get("hosts"), list):
        raise ValueError("hosts.json com estrutura inválida")
    return data


def save_hosts(data):
    if os.path.exists(HOSTS_FILE):
        shutil.copy2(HOSTS_FILE, HOSTS_FILE + ".bak")
    atomic_write_json(HOSTS_FILE, data)


def find_host(data, name):
    for h in data["hosts"]:
        if h["name"] == name:
            return h
    return None


def host_dir(name):
    return os.path.join(DATA_DIR, name)


# ---------------------------------------------------------------- generated config
def build_collector_config(data):
    active = [{"name": h["name"], "ip": h["ip"]} for h in data["hosts"] if h.get("enabled")]
    return {
        "port": int(ENV["COLLECTOR_PORT"]),
        "rotation": int(ENV["ROTATION_SECONDS"]),
        "compression": ENV["COMPRESSION"],
        "hosts": sorted(active, key=lambda x: x["name"]),
    }


def write_generated(data):
    """Grava a config do coletor. Retorna True se mudou."""
    new = build_collector_config(data)
    old = None
    if os.path.exists(GEN_FILE):
        try:
            with open(GEN_FILE, encoding="utf-8") as f:
                old = json.load(f)
        except Exception:
            old = None
    if old == new:
        return False
    atomic_write_json(GEN_FILE, new, mode=0o644)
    return True


# ---------------------------------------------------------------- dirs
def ensure_host_dir(name):
    d = host_dir(name)
    os.makedirs(d, exist_ok=True)
    uid = int(ENV["NETFLOW_UID"])
    try:
        os.chown(d, uid, uid)
        os.chmod(d, 0o750)
    except PermissionError:
        pass
    return d


def dir_usage(path):
    total, count = 0, 0
    if not os.path.isdir(path):
        return 0, 0
    for root, _, files in os.walk(path):
        for fn in files:
            try:
                total += os.path.getsize(os.path.join(root, fn))
                if fn.startswith("nfcapd."):
                    count += 1
            except OSError:
                pass
    return total, count


# Tamanho de arquivo sem fluxos: nfcapd.current.* vazio ~40 B; arquivo finalizado vazio ~350 B (só cabeçalho/estatística).
EMPTY_CURRENT = 64
EMPTY_CLOSED = 1024


def last_file(path):
    """Arquivo nfcapd mais recente QUE CONTÉM DADOS (finalizado ou em gravação) -> (caminho, mtime).

    O nfcapd atualiza o mtime do arquivo corrente mesmo sem fluxos; por isso exige tamanho mínimo.
    O arquivo corrente só cresce quando um bloco é gravado, então a precisão é de 'último bloco gravado'.
    """
    best = (None, 0)
    if not os.path.isdir(path):
        return best
    for root, _, files in os.walk(path):
        for fn in files:
            if fn.startswith("nfcapd."):
                p = os.path.join(root, fn)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                if st.st_size <= (EMPTY_CURRENT if fn.startswith("nfcapd.current") else EMPTY_CLOSED):
                    continue
                m = st.st_mtime
                if m > best[1]:
                    best = (p, m)
    return best


def last_closed_file(path):
    best = (None, None)
    if not os.path.isdir(path):
        return best
    for root, _, files in os.walk(path):
        for fn in files:
            m = FILE_RE.match(fn)
            if m and (best[1] is None or m.group(1) > best[1]):
                best = (os.path.join(root, fn), m.group(1))
    return best


def human(n):
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return f"{n:.1f} {u}" if u != "B" else f"{n} B"
        n /= 1024


def ago(ts):
    if not ts:
        return "-"
    s = int(time.time() - ts)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}min"
    if s < 86400:
        return f"{s // 3600}h{(s % 3600) // 60:02d}m"
    return f"{s // 86400}d{(s % 86400) // 3600}h"


# ---------------------------------------------------------------- docker
def run(cmd, check=False, capture=True, timeout=120):
    """Executa comando SEM shell (lista de argumentos)."""
    assert isinstance(cmd, list)
    return subprocess.run(cmd, check=check, text=True, timeout=timeout,
                          stdout=subprocess.PIPE if capture else None,
                          stderr=subprocess.PIPE if capture else None)


def compose(*args, **kw):
    return run(["docker", "compose", "-f", COMPOSE_FILE, "--project-directory", BASE, *args], **kw)


def container_state():
    r = run(["docker", "inspect", "-f",
             "{{.State.Status}}|{{.State.StartedAt}}|{{if .State.Health}}{{.State.Health.Status}}{{else}}-{{end}}",
             CONTAINER])
    if r.returncode != 0:
        return None
    status, started, health = r.stdout.strip().split("|")
    return {"status": status, "started": started, "health": health}


def restart_collector():
    """Reinício gracioso (SIGTERM -> nfcapd fecha o arquivo atual). Interrupção de poucos segundos."""
    st = container_state()
    if st is None:
        r = compose("up", "-d")
    else:
        r = compose("restart", "collector", timeout=180)
    ok = r.returncode == 0
    admin_log("collector-restart", f"ok={ok}")
    return ok, (r.stderr or r.stdout or "").strip()


def apply_config(data, force=False):
    changed = write_generated(data)
    sync_firewall(data)
    if changed or force:
        return restart_collector() + (True,)
    return True, "Configuração do coletor inalterada.", False


# ---------------------------------------------------------------- firewall (nftables)
NFT_FILE = "/etc/netflow/nftables-netflow.nft"


def sync_firewall(data):
    """Permite UDP na porta do coletor somente para exportadores ativos."""
    if not shutil.which("nft"):
        return False
    port = int(ENV["COLLECTOR_PORT"])
    v4 = [h["ip"] for h in data["hosts"] if h.get("enabled") and ":" not in h["ip"]]
    v6 = [h["ip"] for h in data["hosts"] if h.get("enabled") and ":" in h["ip"]]
    e4 = "elements = { " + ", ".join(v4) + " }" if v4 else ""
    e6 = "elements = { " + ", ".join(v6) + " }" if v6 else ""
    rules = f"""table inet netflow
delete table inet netflow
table inet netflow {{
  set exporters4 {{ type ipv4_addr; {e4} }}
  set exporters6 {{ type ipv6_addr; {e6} }}
  chain input {{
    type filter hook input priority -10; policy accept;
    udp dport {port} ip saddr @exporters4 accept
    udp dport {port} ip6 saddr @exporters6 accept
    udp dport {port} counter drop
  }}
}}
"""
    os.makedirs(os.path.dirname(NFT_FILE), exist_ok=True)
    with open(NFT_FILE + ".tmp", "w") as f:
        f.write(rules)
    r = run(["nft", "-c", "-f", NFT_FILE + ".tmp"])
    if r.returncode != 0:
        print(f"AVISO: regra de firewall inválida, não aplicada: {r.stderr.strip()}", file=sys.stderr)
        return False
    os.replace(NFT_FILE + ".tmp", NFT_FILE)
    r = run(["nft", "-f", NFT_FILE])
    return r.returncode == 0


# ---------------------------------------------------------------- configuração sugerida do A10
A10_TEMPLATE = os.path.join(BASE, "config", "a10-netflow.template")


def collector_addr_for(exporter_ip):
    """IP da VM visto pelo exportador: COLLECTOR_ADDR do .env ou origem da rota até o exportador."""
    if ENV.get("COLLECTOR_ADDR"):
        return ENV["COLLECTOR_ADDR"]
    r = run(["ip", "-o", "route", "get", exporter_ip])
    m = re.search(r"\bsrc\s+(\S+)", r.stdout or "")
    return m.group(1) if m else "<IP_DA_VM>"


def a10_config(host):
    if os.path.exists(A10_TEMPLATE):
        with open(A10_TEMPLATE, encoding="utf-8") as f:
            tpl = f.read()
    else:
        tpl = ("netflow monitor {{MONITOR}}\n  record port-batch-v2-nat44 both\n"
               "  destination {{COLLECTOR_IP}} {{PORT}}\n  source-address ip {{SOURCE_IP}}\n  {{RESEND_TEMPLATE}}\n")
    resend = ENV.get("A10_RESEND_TEMPLATE", "").strip()
    values = {
        "MONITOR": ENV.get("A10_MONITOR_NAME") or "COLETOR-NETFLOW",
        "COLLECTOR_IP": collector_addr_for(host["ip"]),
        "PORT": ENV["COLLECTOR_PORT"],
        "SOURCE_IP": host["ip"],
        "NAME": host["name"],
        "RESEND_TEMPLATE": resend or "! (adicione aqui a linha de reenvio de template - ver A10_RESEND_TEMPLATE no .env)",
    }
    for k, v in values.items():
        tpl = tpl.replace("{{" + k + "}}", v)
    return tpl.rstrip() + "\n"


def print_a10_config(host):
    bar = "-" * 66
    print(f"\nCONFIGURAÇÃO SUGERIDA PARA O A10 '{host['name']}' (copiar e colar no modo config):")
    print(bar)
    print(a10_config(host), end="")
    print(bar)
    print(f"Confira: o 'source-address' precisa ser {host['ip']} (o IP cadastrado) e o A10 precisa\n"
          f"alcançar {collector_addr_for(host['ip'])} na porta UDP {ENV['COLLECTOR_PORT']}.")
    print(f"Modelo editável: {A10_TEMPLATE}")


def require_root():
    if os.geteuid() != 0:
        sys.exit("Este comando precisa ser executado como root (use: sudo ...).")
