#!/usr/bin/env python3
"""Backup incremental dos históricos NetFlow + configuração.

Estrutura no destino (BACKUP_DIR, pode ser um NFS/CIFS/disco externo montado):
  BACKUP_DIR/data/<host>/AAAA/MM/DD/nfcapd.YYYYMMDDHHMM   (espelho incremental, só arquivos finalizados)
  BACKUP_DIR/data/<host>/SHA256SUMS                          (hash de cada arquivo copiado)
  BACKUP_DIR/config/config-AAAAMMDD-HHMMSS.tar.gz            (hosts.json, .env, compose, generated)

- Não interfere na coleta: lê apenas arquivos finalizados, com prioridade baixa (nice/ionice via systemd).
- O backup NÃO apaga arquivos do destino quando a retenção remove da origem (retenção do backup é independente).

Uso:
  backup.py run                 executa o backup
  backup.py verify              verifica a integridade (SHA-256) do destino
  backup.py restore [--host H] [--dry-run]   restaura para DATA_DIR arquivos ausentes
  backup.py restore-config ARQUIVO.tar.gz    restaura a configuração (faz cópia da atual antes)
"""
import argparse
import hashlib
import os
import shutil
import sys
import tarfile
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import nflib as L  # noqa: E402

DEST = L.ENV["BACKUP_DIR"]
LOG = os.path.join(L.BASE, "logs", "backup.log")


def log(msg):
    line = f"{datetime.now().isoformat(timespec='seconds')} {msg}"
    print(line)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def read_sums(path):
    sums = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                parts = line.rstrip("\n").split("  ", 1)
                if len(parts) == 2:
                    sums[parts[1]] = parts[0]
    return sums


def write_sums(path, sums):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for k in sorted(sums):
            f.write(f"{sums[k]}  {k}\n")
    os.replace(tmp, path)


def do_run():
    if not os.path.isdir(DEST):
        log(f"FALHA destino inexistente: {DEST}"); return 1
    copied, errors, nbytes = 0, 0, 0
    for host in sorted(os.listdir(L.DATA_DIR)):
        src = L.host_dir(host)
        if not os.path.isdir(src):
            continue
        dst = os.path.join(DEST, "data", host)
        os.makedirs(dst, exist_ok=True)
        sums_path = os.path.join(dst, "SHA256SUMS")
        sums = read_sums(sums_path)
        for root, _, files in os.walk(src):
            for fn in sorted(files):
                if not L.FILE_RE.match(fn):
                    continue  # ignora nfcapd.current.* e .nfstat
                rel = os.path.relpath(os.path.join(root, fn), src)
                sp = os.path.join(src, rel); dp = os.path.join(dst, rel)
                try:
                    if rel in sums and os.path.exists(dp):
                        # se o coletor reinicia no meio da hora, o arquivo da hora é fechado e depois recebe o
                        # restante: a cópia feita nesse intervalo é menor e precisa ser refeita
                        a, b = os.path.getsize(sp), os.path.getsize(dp)
                        if a < b:
                            log(f"AVISO host={host} arquivo={rel}: origem menor que o backup ({a} < {b}); backup mantido")
                        if a <= b:
                            continue
                    os.makedirs(os.path.dirname(dp), exist_ok=True)
                    shutil.copy2(sp, dp + ".part")
                    hs, hd = sha256(sp), sha256(dp + ".part")
                    if hs != hd:
                        raise IOError("hash divergente após cópia")
                    os.replace(dp + ".part", dp)
                    sums[rel] = hs
                    copied += 1; nbytes += os.path.getsize(dp)
                except Exception as e:
                    errors += 1
                    log(f"ERRO host={host} arquivo={rel}: {e}")
        write_sums(sums_path, sums)
    # configuração
    cdir = os.path.join(DEST, "config"); os.makedirs(cdir, exist_ok=True)
    cfile = os.path.join(cdir, f"config-{datetime.now():%Y%m%d-%H%M%S}.tar.gz")
    with tarfile.open(cfile, "w:gz") as t:
        for rel in (".env", "docker-compose.yml", "Dockerfile", "config/hosts.json", "generated", "scripts"):
            p = os.path.join(L.BASE, rel)
            if os.path.exists(p):
                t.add(p, arcname=rel)
    status = "SUCESSO" if errors == 0 else "FALHA_PARCIAL"
    log(f"{status} backup copiados={copied} ({L.human(nbytes)}) erros={errors} config={cfile}")
    L.admin_log("backup", f"status={status} copied={copied} errors={errors}")
    return 0 if errors == 0 else 2


def do_verify():
    bad, ok = 0, 0
    base = os.path.join(DEST, "data")
    for host in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        dst = os.path.join(base, host)
        for rel, h in read_sums(os.path.join(dst, "SHA256SUMS")).items():
            p = os.path.join(dst, rel)
            if not os.path.exists(p):
                log(f"AUSENTE host={host} {rel}"); bad += 1
            elif sha256(p) != h:
                log(f"CORROMPIDO host={host} {rel}"); bad += 1
            else:
                ok += 1
    log(f"verificação: íntegros={ok} problemas={bad}")
    return 0 if bad == 0 else 2


def do_restore(host, dry):
    base = os.path.join(DEST, "data")
    hosts = [host] if host else sorted(os.listdir(base))
    n = 0
    uid = int(L.ENV["NETFLOW_UID"])
    for h in hosts:
        L.validate_name(h)
        src = os.path.join(base, h)
        sums = read_sums(os.path.join(src, "SHA256SUMS"))
        for rel, hs in sorted(sums.items()):
            dp = os.path.join(L.host_dir(h), rel)
            if os.path.exists(dp):
                continue
            sp = os.path.join(src, rel)
            if sha256(sp) != hs:
                log(f"IGNORADO (hash inválido no backup) host={h} {rel}"); continue
            print(f"restaurar {h}/{rel}")
            if not dry:
                os.makedirs(os.path.dirname(dp), exist_ok=True)
                shutil.copy2(sp, dp)
                for d in (os.path.dirname(dp), dp):
                    try:
                        os.chown(d, uid, uid)
                    except OSError:
                        pass
            n += 1
    log(f"restauração {'(simulação) ' if dry else ''}arquivos={n}")
    L.admin_log("restore", f"host={host or 'todos'} files={n} dry_run={dry}")
    return 0


def do_restore_config(tgz):
    keep = os.path.join(L.BASE, f"config-antes-restore-{datetime.now():%Y%m%d-%H%M%S}.tar.gz")
    with tarfile.open(keep, "w:gz") as t:
        for rel in (".env", "config/hosts.json"):
            p = os.path.join(L.BASE, rel)
            if os.path.exists(p):
                t.add(p, arcname=rel)
    old = L.load_hosts().get("revision") or {}
    with tarfile.open(tgz) as t:
        members = [m for m in t.getmembers() if m.name in (".env", "config/hosts.json")]
        t.extractall(L.BASE, members=members, filter="data")
    if L.ENV.get("PEER_ADDR"):  # vale como alteração nova, senão o outro coletor desfaria a restauração
        L.save_hosts(L.load_hosts(), extra_history=[*old.get("history", []), old.get("id", "")])
    log(f"configuração restaurada de {tgz} (cópia anterior: {keep}); execute: sudo netflow-hosts apply")
    L.admin_log("restore-config", f"from={tgz}")
    return 0


def main():
    L.require_root()
    hints = {"--host": "--host a10-cgnat01", "file": "netflow-backup restore-config /srv/netflow/backups/config/AAAAMMDD.tar.gz"}
    ap = L.Parser(prog="netflow-backup", description="Backup dos históricos NetFlow", hints=hints)
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="comando")
    sub.add_parser("run", help="executa o backup incremental agora", hints=hints)
    sub.add_parser("verify", help="confere a integridade das cópias (SHA-256)", hints=hints)
    r = sub.add_parser("restore", help="restaura arquivos ausentes", hints=hints)
    r.add_argument("--host", help="só este equipamento"); r.add_argument("--dry-run", action="store_true", help="só mostra")
    rc = sub.add_parser("restore-config", help="restaura a configuração de um backup", hints=hints)
    rc.add_argument("file", help="arquivo .tar.gz do backup de configuração")
    a = ap.parse_args()
    if a.cmd == "run":
        sys.exit(do_run())
    if a.cmd == "verify":
        sys.exit(do_verify())
    if a.cmd == "restore":
        sys.exit(do_restore(a.host, a.dry_run))
    if a.cmd == "restore-config":
        sys.exit(do_restore_config(a.file))


if __name__ == "__main__":
    main()
