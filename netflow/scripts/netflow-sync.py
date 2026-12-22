#!/usr/bin/env python3
"""netflow-sync - mantém dois coletores redundantes com os mesmos dados.

Os A10 exportam para os DOIS coletores. Cada um busca no outro, por SSH, os arquivos já finalizados e os
guarda em DATA_DIR/<host>-peer (nunca por cima dos arquivos próprios: cada lado pode ter registros que o
outro perdeu). As consultas somam os dois diretórios e eliminam os eventos repetidos.

  netflow-sync run                     sincroniza agora (o timer executa a cada 10 min)
  netflow-sync status                  situação da redundância
  netflow-sync resolve local|par       cadastro alterado nos dois lados: escolhe qual vale
  netflow-sync unpair                  desfaz o par neste servidor (não apaga dados)
Uso interno (install.sh --peer / ssh): pair, pair-accept, serve.
"""
import base64
import fcntl  # noqa: F401  (trava usada via nflib; falha cedo fora do Linux)
import hashlib
import ipaddress
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import nflib as L  # noqa: E402

PROTO = 1
USER = "netflow-sync"
HOME = "/var/lib/netflow-sync"
SCRIPT = os.path.join(L.BASE, "scripts", "netflow-sync.py")
KEY = os.path.join(L.BASE, "config", "sync_key")
KNOWN = os.path.join(L.BASE, "config", "sync_known_hosts")
PEER_LOG = os.path.join(L.BASE, "logs", "admin-peer.log")
REL_RE = re.compile(r"^\d{4}/\d{2}/\d{2}/(?:\d{2}/)?nfcapd\.(\d{12})$")
BATCH = 200
SETTLE = 30          # s: arquivo alterado há menos que isso pode ainda estar sendo gravado
HOSTS_DELAY = 180    # s: espera para aplicar cadastro vindo do par (não reiniciar os dois coletores juntos)
AUDIT_MAX = 5 << 20


class SyncError(Exception):
    pass


# ------------------------------------------------------------------ lado servidor (comando forçado do SSH)
def local_files():
    """(host, caminho relativo, tamanho, legível) dos arquivos finalizados coletados por ESTE servidor."""
    now = time.time()
    for h in L.data_dirs():
        if L.is_peer(h):
            continue
        base = L.host_dir(h)
        for root, _, files in os.walk(base):
            for fn in files:
                rel = os.path.relpath(os.path.join(root, fn), base).replace(os.sep, "/")
                if not REL_RE.match(rel):
                    continue
                p = os.path.join(root, fn)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                if now - st.st_mtime >= SETTLE:
                    yield h, rel, st.st_size, os.access(p, os.R_OK)


def utc_offset():
    return int(datetime.now().astimezone().utcoffset().total_seconds())


def serve_info(out):
    out.write(json.dumps({
        "proto": PROTO, "hostname": socket.gethostname(), "time": time.time(), "utcoffset": utc_offset(),
        "rotation": L.ENV["ROTATION_SECONDS"], "retention": L.ENV["RETENTION_DAYS"],
        "hosts": L.load_hosts()}).encode() + b"\n")


def serve_config(out):
    def text(p):
        if not os.path.exists(p):
            return ""
        with open(p, encoding="utf-8") as f:
            return f.read()
    out.write(json.dumps({"proto": PROTO, "env": text(L.ENV_FILE), "hosts": L.load_hosts(),
                          "template": text(L.A10_TEMPLATE), "pubkey": text(KEY + ".pub").strip()}).encode() + b"\n")


def serve_manifest(out):
    unreadable = 0
    for h, rel, size, ok in local_files():
        if ok:
            out.write(json.dumps([h, rel, size]).encode() + b"\n")
        else:
            unreadable += 1
    out.write(json.dumps({"end": True, "unreadable": unreadable}).encode() + b"\n")


def serve_get(inp, out):
    for line in inp.read().splitlines():  # lê o pedido inteiro antes de responder (evita travamento mútuo)
        h, rel = json.loads(line)
        if not L.NAME_RE.match(h) or L.is_peer(h) or not REL_RE.match(rel):
            raise SyncError("pedido inválido")
        try:
            f = open(os.path.join(L.host_dir(h), rel), "rb")
        except OSError as e:
            out.write(json.dumps({"h": h, "r": rel, "err": e.strerror}).encode() + b"\n")
            continue
        with f:
            st = os.fstat(f.fileno())
            out.write(json.dumps({"h": h, "r": rel, "size": st.st_size, "mtime": st.st_mtime}).encode() + b"\n")
            sha, left = hashlib.sha256(), st.st_size
            while left:
                b = f.read(min(1 << 20, left))
                if not b:
                    raise SyncError(f"{h}/{rel} encolheu durante a leitura")
                sha.update(b); out.write(b); left -= len(b)
            out.write(sha.hexdigest().encode() + b"\n")
    out.write(b'{"end": true}\n')


def serve_audit(offset, out):
    size = os.path.getsize(L.ADMIN_LOG) if os.path.exists(L.ADMIN_LOG) else 0
    start = offset if offset <= size else 0  # o logrotate recomeçou o arquivo
    data = b""
    if size > start:
        with open(L.ADMIN_LOG, "rb") as f:
            f.seek(start)
            data = f.read(min(AUDIT_MAX, size - start))
    out.write(json.dumps({"start": start, "len": len(data)}).encode() + b"\n" + data)


def cmd_serve():
    """Somente leitura; aceita apenas os pedidos abaixo, qualquer que seja o comando enviado pelo cliente."""
    req = os.environ.get("SSH_ORIGINAL_COMMAND", "").split()
    out = sys.stdout.buffer
    try:
        if req == ["info"]:
            serve_info(out)
        elif req == ["config"]:
            serve_config(out)
        elif req == ["manifest"]:
            serve_manifest(out)
        elif req == ["get"]:
            serve_get(sys.stdin.buffer, out)
        elif len(req) == 2 and req[0] == "audit" and req[1].isdigit():
            serve_audit(int(req[1]), out)
        else:
            sys.exit("pedido não permitido")
        out.flush()
    except (SyncError, OSError, ValueError) as e:
        sys.exit(f"netflow-sync serve: {e}")


# ------------------------------------------------------------------ lado cliente
def ssh_cmd(request):
    return ["ssh", "-T", "-i", KEY, "-p", L.ENV.get("PEER_SSH_PORT") or "22",
            "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", f"UserKnownHostsFile={KNOWN}", "-o", "ConnectTimeout=10",
            "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4",
            f"{USER}@{L.ENV['PEER_ADDR']}", request]


def call(request, timeout=300):
    try:
        r = subprocess.run(ssh_cmd(request), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise SyncError(f"tempo esgotado falando com {L.ENV['PEER_ADDR']} ({request})")
    if r.returncode != 0:
        err = r.stderr.decode("utf-8", "replace").strip().splitlines()
        raise SyncError(f"falha ao falar com {L.ENV['PEER_ADDR']} ({request}): {err[-1] if err else r.returncode}")
    return r.stdout


def call_json(request):
    data = json.loads(call(request))
    if data.get("proto") != PROTO:
        raise SyncError("versões diferentes do netflow-sync nos dois servidores: atualize os dois")
    return data


def check_compat(info):
    if str(info["rotation"]) != str(L.ENV["ROTATION_SECONDS"]):
        raise SyncError("ROTATION_SECONDS diferente entre os dois servidores")
    if info["utcoffset"] != utc_offset():
        raise SyncError("fuso horário diferente entre os dois servidores (os nomes dos arquivos usam a hora local)")
    warns = []
    skew = abs(info["time"] - time.time())
    if skew > 10:
        warns.append(f"relógios com diferença de {skew:.0f} s entre os servidores (verificar NTP)")
    if str(info["retention"]) != str(L.ENV["RETENTION_DAYS"]):
        warns.append(f"RETENTION_DAYS diferente: {L.ENV['RETENTION_DAYS']} aqui, {info['retention']} no outro")
    return warns


# ------------------------------------------------------------------ cadastro (hosts.json)
def rev(data):
    r = data.get("revision") or {}
    return r.get("id", ""), list(r.get("history", [])), float(r.get("at", 0))


def compare_hosts(local, peer):
    """'same' | 'local' (o nosso é mais novo) | 'peer' | 'merge' (iguais, revisões diferentes) | 'conflict'."""
    def canon(d):
        return sorted(d["hosts"], key=lambda h: h["name"])
    (a, ha, _), (b, hb, _) = rev(local), rev(peer)
    equal = canon(local) == canon(peer)
    if a == b:
        if equal:
            return "same"
        # mesma revisão com conteúdo diferente: edição manual ou instalação ainda vazia
        return "peer" if not local["hosts"] else "local" if not peer["hosts"] else "conflict"
    if a in hb:
        return "peer"
    if b in ha:
        return "local"
    return "merge" if equal else "conflict"


def validate_peer_hosts(data):
    if not isinstance(data, dict) or not isinstance(data.get("hosts"), list):
        raise SyncError("cadastro do outro servidor com estrutura inválida")
    names, ips = set(), set()
    for h in data["hosts"]:
        try:
            L.validate_name(h["name"]); L.validate_desc(h.get("description"))
            ip = L.validate_ip(h["ip"])
        except (KeyError, ValueError, TypeError) as e:
            raise SyncError(f"cadastro do outro servidor inválido: {e}")
        if h["name"] in names or ip in ips:
            raise SyncError(f"cadastro do outro servidor com duplicidade: {h['name']}")
        names.add(h["name"]); ips.add(ip)


def find_renames(local, peer):
    """[(antigo, novo)]: mesmo equipamento (data de cadastro + IP) com outro nome no par."""
    ln, pn = {h["name"] for h in local["hosts"]}, {h["name"] for h in peer["hosts"]}
    new = {(h.get("created_at"), h["ip"]): h["name"] for h in peer["hosts"] if h["name"] not in ln}
    out = []
    for h in local["hosts"]:
        n = new.get((h.get("created_at"), h["ip"]))
        if h["name"] not in pn and n:
            out.append((h["name"], n))
    return out


def adopt(local, peer):
    """Passa a usar o cadastro do par (chamar com L.locked() e com a trava da sincronização)."""
    renames = [(o, n) for o, n in find_renames(local, peer) if not L.rename_blocked(o, n)]
    if renames:
        L.compose("stop", "collector", timeout=180)
        for o, n in renames:
            L.rename_history(o, n)
    L.save_hosts(peer, bump=False)
    for h in peer["hosts"]:
        L.ensure_host_dir(h["name"])
    ok, msg, _ = L.apply_config(peer, force=bool(renames))
    L.admin_log("sync-hosts", f"adotado cadastro do par rev={rev(peer)[0][:8]} "
                              f"hosts={len(peer['hosts'])} renomeados={renames} ok={ok}")
    if not ok:
        raise SyncError(f"cadastro recebido, mas o coletor não reiniciou: {msg}")


def sync_hosts(peer):
    """Retorna (em_sincronia, aviso|None)."""
    validate_peer_hosts(peer)
    with L.locked():
        local = L.load_hosts()
        c = compare_hosts(local, peer)
        if c == "same":
            return True, None
        if c == "local":
            return False, None  # o outro lado busca o nosso na próxima execução dele
        if c == "conflict":
            return False, ("CONFLITO: o cadastro de hosts foi alterado nos dois servidores. Compare com "
                           "'netflow-hosts list' em cada um e execute 'netflow-sync resolve local' ou 'resolve par'")
        if c == "merge":
            (a, ha, ta), (b, hb, tb) = rev(local), rev(peer)
            local["revision"] = {"id": max(a, b), "at": max(ta, tb), "history": sorted({*ha, *hb, a, b})}
            L.save_hosts(local, bump=False)
            return True, None
        if time.time() - rev(peer)[2] < HOSTS_DELAY:
            return False, None  # alteração recente: o coletor do par pode estar reiniciando agora
        adopt(local, peer)
        print("cadastro de hosts atualizado a partir do outro servidor")
        return True, None


# ------------------------------------------------------------------ arquivos
def fetch_manifest():
    lines = call("manifest", timeout=900).splitlines()
    end = json.loads(lines[-1]) if lines else {}
    if not isinstance(end, dict) or not end.get("end"):
        raise SyncError("lista de arquivos incompleta")
    out = {}
    for line in lines[:-1]:
        h, rel, size = json.loads(line)
        if L.NAME_RE.match(h) and not L.is_peer(h) and REL_RE.match(rel):
            out[(h, rel)] = int(size)
    return out, end.get("unreadable", 0)


def file_time(rel):
    return datetime.strptime(REL_RE.match(rel).group(1), "%Y%m%d%H%M")


def plan(manifest, in_sync):
    """Arquivos a copiar. Critério = tamanho: o nfcapd só acrescenta, então cópia menor está desatualizada."""
    registered = {h["name"] for h in L.load_hosts()["hosts"]}
    ignored = L.load_ignored(registered)
    cutoff = datetime.now() - timedelta(days=int(L.ENV["RETENTION_DAYS"]))
    want, smaller, longnames = [], 0, set()
    for (h, rel), size in sorted(manifest.items(), key=lambda x: x[0][1], reverse=True):  # recentes primeiro
        if h in ignored or file_time(rel) < cutoff:
            continue
        if len(h) > L.MAX_NEW_NAME:
            longnames.add(h); continue
        d = L.host_dir(L.peer_name(h))
        # cadastro divergente (ex.: renomeação em andamento): não criar diretório para nome desconhecido
        if not (in_sync or h in registered or os.path.isdir(d)):
            continue
        try:
            have = os.path.getsize(os.path.join(d, rel))
        except OSError:
            have = -1
        if have < size:
            want.append((h, rel))
        elif have > size:
            smaller += 1
    warns = []
    if smaller:
        warns.append(f"{smaller} arquivo(s) menores no outro servidor do que a cópia daqui (cópia mantida; verificar disco de lá)")
    if longnames:
        warns.append(f"nome longo demais para sincronizar (máx. {L.MAX_NEW_NAME}): {', '.join(sorted(longnames))}")
    return want, warns


def read_exact(f, n, sink, sha):
    while n:
        b = f.read(min(1 << 20, n))
        if not b:
            raise SyncError("conexão interrompida durante a cópia")
        sink.write(b); sha.update(b); n -= len(b)


def chown(path):
    uid = int(L.ENV["NETFLOW_UID"])
    os.chown(path, uid, uid)


def make_dirs(host, rel):
    """Cria DATA_DIR/<host>/AAAA/MM/DD com o dono do container."""
    d = L.ensure_host_dir(host)
    for part in rel.split("/")[:-1]:
        d = os.path.join(d, part)
        if not os.path.isdir(d):
            os.mkdir(d, 0o750); chown(d)
    return d


def download(batch):
    """Copia um lote. Cada arquivo só entra no lugar depois de completo e com o SHA-256 conferido."""
    tmp = os.path.join(L.DATA_DIR, ".sync.part")  # arquivo na raiz: não é visto como host nem pelo nfdump
    wanted, copied, nbytes, errors = set(batch), 0, 0, []
    with tempfile.TemporaryFile() as req, tempfile.TemporaryFile() as err:
        req.write("".join(json.dumps(b) + "\n" for b in batch).encode()); req.seek(0)
        p = subprocess.Popen(ssh_cmd("get"), stdin=req, stdout=subprocess.PIPE, stderr=err)
        try:
            while True:
                line = p.stdout.readline()
                if not line:
                    p.wait(); err.seek(0)
                    raise SyncError("cópia interrompida: " + err.read().decode("utf-8", "replace").strip()[-200:])
                hd = json.loads(line)
                if hd.get("end"):
                    break
                key = (hd["h"], hd["r"])
                if key not in wanted:
                    raise SyncError("o outro servidor enviou um arquivo não solicitado")
                wanted.discard(key)
                if hd.get("err"):
                    errors.append(f"{key[0]}/{key[1]}: {hd['err']}"); continue
                sha = hashlib.sha256()
                with open(tmp, "wb") as f:
                    read_exact(p.stdout, hd["size"], f, sha)
                    f.flush(); os.fsync(f.fileno())
                if p.stdout.readline().strip().decode() != sha.hexdigest():
                    raise SyncError(f"SHA-256 divergente em {key[0]}/{key[1]}")
                dst = os.path.join(make_dirs(L.peer_name(key[0]), key[1]), os.path.basename(key[1]))
                chown(tmp); os.chmod(tmp, 0o640); os.utime(tmp, (hd["mtime"], hd["mtime"]))
                os.replace(tmp, dst)
                copied += 1; nbytes += hd["size"]
            p.wait()
        finally:
            if p.poll() is None:
                p.kill(); p.wait()
            p.stdout.close()
            if os.path.exists(tmp):
                os.unlink(tmp)
    return copied, nbytes, errors


def check_disk():
    du = shutil.disk_usage(L.DATA_DIR)
    if du.used * 100 / du.total >= int(L.ENV["DISK_CRIT_PCT"]):
        raise SyncError("disco acima do limite crítico: cópia suspensa para não prejudicar a coleta")


def divergence(manifest, paired_at):
    """Horas fechadas das últimas 24 h em que só um coletor gravou, ou um gravou bem menos que o outro."""
    rot = timedelta(seconds=int(L.ENV["ROTATION_SECONDS"]))
    now = datetime.now()
    lo = max(now - timedelta(hours=24), datetime.fromtimestamp(paired_at or 0))
    hi = now - rot - timedelta(minutes=10)
    mine = {(h, rel): size for h, rel, size, _ in local_files() if lo <= file_time(rel) <= hi}
    here, there = {}, {}
    for h in (x["name"] for x in L.load_hosts()["hosts"] if x.get("enabled")):
        for key in {k for k in (*mine, *manifest) if k[0] == h and lo <= file_time(k[1]) <= hi}:
            a, b = mine.get(key, 0), manifest.get(key, 0)
            if max(a, b) > 8192 and min(a, b) < max(a, b) / 2:
                side = here if a < b else there
                side[h] = side.get(h, 0) + 1
    out = [f"{h}: ESTE servidor gravou menos registros que o outro em {n} hora(s) das últimas 24 h" for h, n in sorted(here.items())]
    return out + [f"{h}: o OUTRO servidor gravou menos registros em {n} hora(s) das últimas 24 h" for h, n in sorted(there.items())]


def sync_audit(st):
    raw = call(f"audit {int(st.get('audit_offset', 0))}")
    head, _, data = raw.partition(b"\n")
    hd = json.loads(head)
    if len(data) != hd["len"]:
        raise SyncError("log de auditoria incompleto")
    if data:
        with open(PEER_LOG, "ab") as f:
            f.write(data)
    st["audit_offset"] = hd["start"] + hd["len"]


def alert(st, problems):
    """Syslog: na primeira ocorrência, quando o texto muda e depois a cada hora."""
    now, text = time.time(), " | ".join(problems)
    if not problems:
        st.pop("alert", None)
        return
    last = st.get("alert") or {}
    if last.get("text") != text or now - last.get("at", 0) > 3600:
        L.run(["logger", "-t", "netflow", "-p", "user.warning", f"Redundância: {text}"[:900]])
        st["alert"] = {"text": text, "at": now}


def cmd_run():
    L.require_root()
    if not L.ENV.get("PEER_ADDR"):
        print("Este coletor não tem par configurado (install.sh --peer IP).")
        return 0
    with L.sync_lock() as got:
        if not got:
            print("Já existe uma sincronização em andamento.")
            return 0
        st = L.sync_state()
        st["last_try"] = time.time()
        warns, copied, nbytes = [], 0, 0
        try:
            info = call_json("info")
            st["peer_hostname"] = info["hostname"]
            warns += check_compat(info)
            in_sync, w = sync_hosts(info["hosts"])
            if w:
                warns.append(w)
            manifest, unreadable = fetch_manifest()
            if unreadable:
                warns.append(f"{unreadable} arquivo(s) sem permissão de leitura no outro servidor")
            want, w = plan(manifest, in_sync)
            warns += w
            for i in range(0, len(want), BATCH):
                check_disk()
                c, n, errs = download(want[i:i + BATCH])
                copied += c; nbytes += n
                warns += errs[:5]
                if len(want) > BATCH:
                    print(f"  {copied}/{len(want)} arquivos")
            if in_sync:
                warns += divergence(manifest, st.get("paired_at"))
            sync_audit(st)
            st["last_ok"], st["error"] = time.time(), None
        except (SyncError, OSError, ValueError, KeyError, TypeError) as e:
            st["error"] = str(e) or type(e).__name__
        st["warnings"] = warns
        # falha isolada (ex.: o outro reiniciando) só vira alerta depois de 30 min sem sucesso
        late = L.sync_warning(st)
        alert(st, ([late + (f" ({st['error']})" if st["error"] else "")] if late else []) + warns)
        L.save_sync_state(st)
    for w in warns:
        print(f"AVISO: {w}")
    if st["error"]:
        print(f"FALHA: {st['error']}")
        return 1
    print(f"Sincronizado com {st['peer_hostname']} ({L.ENV['PEER_ADDR']}): {copied} arquivo(s), {L.human(nbytes)}")
    return 0


def cmd_status():
    if not L.ENV.get("PEER_ADDR"):
        print("Redundância: não configurada (instale o segundo servidor com install.sh --peer IP_DESTE).")
        return 0
    st = L.sync_state()
    print(f"\nREDUNDÂNCIA\n{'=' * 60}")
    print(f"Outro coletor ..... {st.get('peer_hostname', '-')} ({L.ENV['PEER_ADDR']})")
    print(f"Última sincronia .. {'há ' + L.ago(st['last_ok']) if st.get('last_ok') else 'nunca'}")
    print(f"Última tentativa .. {'há ' + L.ago(st['last_try']) if st.get('last_try') else 'nunca'}")
    for d in L.data_dirs():
        if L.is_peer(d):
            size, n = L.dir_usage(L.host_dir(d))
            print(f"Cópia de {L.base_name(d)}: {n} arquivos, {L.human(size)}")
    if st.get("error"):
        print(f"FALHA: {st['error']}")
    for w in st.get("warnings", []):
        print(f"AVISO: {w}")
    late = L.sync_warning(st)
    if late:
        print(f"AVISO: {late}")
    print("Situação .......... " + ("COM PROBLEMAS" if st.get("error") or st.get("warnings") or late else "OK") + "\n")
    return 1 if st.get("error") or late else 0


def cmd_resolve(which):
    L.require_root()
    with L.sync_lock() as got:
        if not got:
            sys.exit("ERRO: sincronização em andamento, tente novamente em instantes.")
        peer = call_json("info")["hosts"]
        validate_peer_hosts(peer)
        with L.locked():
            local = L.load_hosts()
            if compare_hosts(local, peer) != "conflict":
                print("Não há conflito de cadastro.")
                return 0
            if which == "local":
                b, hb, _ = rev(peer)
                L.save_hosts(local, extra_history=[*hb, b])
                L.admin_log("sync-resolve", "mantido o cadastro local")
                print("Mantido o cadastro deste servidor. O outro o adota em alguns minutos.")
            else:
                adopt(local, peer)
                print("Adotado o cadastro do outro servidor (o anterior está em config/hosts.json.bak).")
    return 0


# ------------------------------------------------------------------ pareamento
def sh(cmd, **kw):
    r = L.run(cmd, **kw)
    if r.returncode != 0:
        raise SyncError(f"{' '.join(cmd[:2])}: {(r.stderr or r.stdout or '').strip()[:300]}")
    return (r.stdout or "").strip()


def write_file(path, text, mode, gid=0):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".tmp-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.chown(tmp, 0, gid); os.chmod(tmp, mode)
    os.replace(tmp, path)


def env_with(text, values):
    """Texto do .env com as variáveis trocadas (ou acrescentadas)."""
    lines, left = text.splitlines(), dict(values)
    for i, line in enumerate(lines):
        k = line.split("=", 1)[0].strip()
        if "=" in line and k in values:
            lines[i] = f"{k}={values[k]}"
            left.pop(k, None)
    return "\n".join(lines + [f"{k}={v}" for k, v in left.items()]) + "\n"


def set_env(values, text=None):
    if text is None:
        with open(L.ENV_FILE, encoding="utf-8") as f:
            text = f.read()
    write_file(L.ENV_FILE, env_with(text, values), 0o640, int(L.ENV["NETFLOW_UID"]))
    L.ENV.update(L.load_env())


def ensure_key():
    os.makedirs(os.path.dirname(KEY), exist_ok=True)
    if not os.path.exists(KEY):
        sh(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", f"netflow-sync@{socket.gethostname()}", "-f", KEY])
    with open(KEY + ".pub", encoding="utf-8") as f:
        return f.read().strip()


def valid_pubkey(k):
    if not re.match(r"^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp\d+) [A-Za-z0-9+/=]+( [\w@.-]*)?$", k):
        raise SyncError("chave pública inválida")
    return k


def authorize(pubkey, addr):
    """Usuário sem privilégios (grupo dos dados) que só consegue executar 'netflow-sync serve'."""
    gid = L.ENV["NETFLOW_UID"]
    if L.run(["getent", "group", gid]).returncode != 0:
        sh(["groupadd", "-g", gid, "netflow-data"])
    if L.run(["getent", "passwd", USER]).returncode != 0:
        sh(["useradd", "-r", "-g", gid, "-d", HOME, "-M", "-s", "/bin/sh", USER])
        sh(["usermod", "-p", "*", USER])  # sem senha válida, mas a conta aceita chave
    for d in (HOME, os.path.join(HOME, ".ssh")):  # o sshd recusa a chave se a pasta aceitar escrita do grupo (umask 002)
        os.makedirs(d, exist_ok=True)
        os.chown(d, 0, 0); os.chmod(d, 0o755)
    line = f'restrict,from="{addr}",command="/usr/bin/python3 {SCRIPT} serve" {valid_pubkey(pubkey)}\n'
    write_file(os.path.join(HOME, ".ssh", "authorized_keys"), line, 0o644)
    for p in (L.ENV_FILE, L.HOSTS_FILE):  # lidos pelo serve
        if os.path.exists(p):
            os.chown(p, 0, int(gid)); os.chmod(p, 0o640)


def mark_paired():
    with L.sync_lock(wait=True):
        st = L.sync_state()
        st.update(paired_at=time.time(), last_ok=None, error=None, warnings=[], audit_offset=0)
        L.save_sync_state(st)


def own_ip(peer):
    m = re.search(r"\bsrc\s+(\S+)", sh(["ip", "-o", "route", "get", peer]))
    if not m:
        raise SyncError(f"sem rota até {peer}")
    return m.group(1)


def sshd_port():
    r = L.run(["sshd", "-T"])
    m = re.search(r"^port (\d+)$", r.stdout or "", re.M)
    return m.group(1) if m else "22"


def cmd_pair(addr, user, port):
    """No servidor NOVO: autoriza os dois lados e traz a configuração do servidor existente."""
    L.require_root()
    addr = L.validate_ip(addr)
    if not re.match(r"^[a-z_][a-z0-9_.-]*$", user) or not port.isdigit():
        raise SyncError("usuário ou porta SSH inválidos")
    pub, me = ensure_key(), own_ip(addr)
    if me == addr:
        raise SyncError("o IP informado é o deste próprio servidor")
    with open("/etc/ssh/ssh_host_ed25519_key.pub", encoding="utf-8") as f:
        hostkey = " ".join(f.read().split()[:2])
    blob = base64.b64encode(json.dumps({"proto": PROTO, "addr": me, "port": sshd_port(), "pubkey": pub,
                                        "hostkey": hostkey}).encode()).decode()
    c = f"/usr/bin/python3 {SCRIPT} pair-accept {blob}"
    remote = (f"if [ \"$(id -u)\" = 0 ]; then {c}; elif id -nG | grep -qw sudo; then sudo {c}; "
              f"else echo 'Senha do ROOT do outro servidor:'; su -c '{c}'; fi")
    print(f"Conectando em {addr} como {user}. Confira a impressão digital da chave na primeira conexão.")
    r = subprocess.run(["ssh", "-t", "-p", port, "-o", "StrictHostKeyChecking=ask",
                        "-o", f"UserKnownHostsFile={KNOWN}", f"{user}@{addr}", "sh -c " + shlex.quote(remote)])
    if r.returncode != 0:
        raise SyncError(f"não foi possível autorizar este servidor em {addr}. O outro servidor já foi atualizado "
                        "com esta versão (bash install.sh)? A senha está correta?")
    L.ENV.update(PEER_ADDR=addr, PEER_SSH_PORT=port)
    cfg = call_json("config")
    values = {"PEER_ADDR": addr, "PEER_SSH_PORT": port}
    if os.path.exists(L.ENV_FILE):
        print(".env já existia neste servidor: mantido (só o par foi configurado)")
        set_env(values)
    else:
        L.ENV.update(NETFLOW_UID=parse_env(cfg["env"]).get("NETFLOW_UID", "10055"))
        mon = parse_env(cfg["env"]).get("A10_MONITOR_NAME") or "COLETOR-NETFLOW"
        # nome próprio: com o mesmo nome, colar a configuração no A10 mudaria o monitor que envia ao outro coletor
        set_env({**values, "A10_MONITOR_NAME": mon + "-2", "COLLECTOR_ADDR": ""}, cfg["env"])
        print(f".env copiado (retenção {L.ENV['RETENTION_DAYS']} dias, monitor {mon}-2)")
        if L.ENV["BACKUP_DIR"] != "/srv/netflow/backups":
            print(f"AVISO: BACKUP_DIR={L.ENV['BACKUP_DIR']} veio do outro servidor. Os dois NÃO podem gravar na mesma "
                  "pasta: ajuste no .env")
    tz = L.ENV.get("TZ")
    if tz and L.run(["timedatectl", "show", "-p", "Timezone", "--value"]).stdout.strip() != tz:
        sh(["timedatectl", "set-timezone", tz])
        print(f"fuso do servidor ajustado para {tz}")
    if not L.load_hosts()["hosts"]:
        validate_peer_hosts(cfg["hosts"])
        L.save_hosts(cfg["hosts"], bump=False)
        print(f"cadastro copiado: {len(cfg['hosts']['hosts'])} equipamento(s)")
    if cfg["template"] and not os.path.exists(L.A10_TEMPLATE):
        write_file(L.A10_TEMPLATE, cfg["template"], 0o644)
    authorize(cfg["pubkey"], addr)
    mark_paired()
    L.admin_log("sync-pair", f"peer={addr}")
    print("Par configurado.")


def parse_env(text):
    return {k.strip(): v.strip().strip("\"'") for k, _, v in (ln.partition("=") for ln in text.splitlines())
            if v and not k.lstrip().startswith("#")}


def cmd_pair_accept(blob):
    """No servidor EXISTENTE, chamado pelo novo: autoriza o par e ativa a sincronização."""
    L.require_root()
    d = json.loads(base64.b64decode(blob, validate=True))
    if d["proto"] != PROTO:
        raise SyncError("versões diferentes do netflow-sync nos dois servidores: atualize os dois")
    addr, port = str(ipaddress.ip_address(d["addr"])), str(int(d["port"]))
    old = L.ENV.get("PEER_ADDR")
    if old and old != addr:
        print(f"AVISO: o par anterior ({old}) foi substituído por {addr}")
    ensure_key()
    authorize(d["pubkey"], addr)
    name = addr if port == "22" and ":" not in addr else f"[{addr}]:{port}"
    write_file(KNOWN, f"{name} {valid_pubkey(d['hostkey'])}\n", 0o600)
    set_env({"PEER_ADDR": addr, "PEER_SSH_PORT": port})
    mark_paired()
    sh(["systemctl", "enable", "-q", "--now", "netflow-sync.timer"])
    L.admin_log("sync-pair-accept", f"peer={addr}")
    print(f"Servidor {addr} autorizado.")


def cmd_unpair():
    L.require_root()
    L.run(["systemctl", "disable", "--now", "netflow-sync.timer"])
    ak = os.path.join(HOME, ".ssh", "authorized_keys")
    if os.path.exists(ak):
        os.unlink(ak)
    set_env({"PEER_ADDR": ""})
    L.admin_log("sync-unpair")
    print("Par desfeito neste servidor (faça o mesmo no outro). As cópias já recebidas continuam consultáveis.")


def main():
    os.environ["PATH"] = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"  # su sem '-' não traz os sbin
    if sys.argv[1:] == ["serve"]:
        return cmd_serve()
    ap = L.Parser(prog="netflow-sync", description="Redundância entre dois coletores")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="comando")
    sub.add_parser("run", help="sincroniza agora com o outro coletor")
    sub.add_parser("status", help="situação da redundância")
    r = sub.add_parser("resolve", help="resolve cadastro alterado nos dois servidores")
    r.add_argument("which", choices=["local", "par"], help="qual cadastro vale")
    sub.add_parser("unpair", help="desfaz o par neste servidor (não apaga dados)")
    p = sub.add_parser("pair", help="(install.sh) configura o par no servidor novo")
    p.add_argument("addr"); p.add_argument("--user", default="root"); p.add_argument("--port", default="22")
    p = sub.add_parser("pair-accept", help="(interno) aceita o par")
    p.add_argument("blob")
    a = ap.parse_args()
    try:
        if a.cmd == "run":
            sys.exit(cmd_run())
        if a.cmd == "status":
            sys.exit(cmd_status())
        if a.cmd == "resolve":
            sys.exit(cmd_resolve(a.which))
        if a.cmd == "unpair":
            return cmd_unpair()
        if a.cmd == "pair":
            return cmd_pair(a.addr, a.user, a.port)
        return cmd_pair_accept(a.blob)
    except (SyncError, ValueError) as e:
        sys.exit(f"ERRO: {e}")


if __name__ == "__main__":
    main()
