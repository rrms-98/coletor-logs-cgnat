#!/usr/bin/env python3
"""Migra os arquivos do coletor da estrutura por hora (AAAA/MM/DD/HH/) para a estrutura por dia (AAAA/MM/DD/).

Chamado pelo install.sh com o coletor PARADO. Idempotente: sem arquivos na estrutura antiga, não faz nada.
  migrate_layout.py --check   sai com 10 se há algo a migrar, 0 se não
  migrate_layout.py           migra dados, espelho do backup (+ SHA256SUMS) e índice de lacunas

Só move (rename no mesmo sistema de arquivos): conteúdo, dono e data dos arquivos não mudam. Se o destino
já existir, o arquivo NÃO é movido e o caso é informado (nada é sobrescrito).
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import nflib as L  # noqa: E402

HOUR_REL = re.compile(r"^(\d{4})/(\d{2})/(\d{2})/(\d{2})/(nfcapd\.\d{12})$")


def hour_files(base):
    """[(rel_antigo, rel_novo)] dos arquivos finalizados na estrutura por hora."""
    out = []
    if not os.path.isdir(base):
        return out
    for root, _, files in os.walk(base):
        for fn in files:
            rel = os.path.relpath(os.path.join(root, fn), base).replace(os.sep, "/")
            m = HOUR_REL.match(rel)
            if m:
                out.append((rel, f"{m.group(1)}/{m.group(2)}/{m.group(3)}/{m.group(5)}"))
    return sorted(out)


def move_all(base, pairs):
    moved, conflicts = {}, []
    for old, new in pairs:
        src, dst = os.path.join(base, old), os.path.join(base, new)
        if os.path.exists(dst):
            conflicts.append(new)
            continue
        os.rename(src, dst)
        moved[old] = new
    # remove as pastas de hora que ficaram vazias
    for old in {os.path.dirname(o) for o, _ in pairs}:
        try:
            os.rmdir(os.path.join(base, old))
        except OSError:
            pass
    return moved, conflicts


def hosts_in(d):
    return sorted(h for h in os.listdir(d) if os.path.isdir(os.path.join(d, h))) if os.path.isdir(d) else []


def backup_root():
    return os.path.join(L.ENV.get("BACKUP_DIR", "/srv/netflow/backups"), "data")


def pending():
    n = sum(len(hour_files(L.host_dir(h))) for h in hosts_in(L.DATA_DIR))
    return n + sum(len(hour_files(os.path.join(backup_root(), h))) for h in hosts_in(backup_root()))


def migrate_sums(path, moved):
    if not moved or not os.path.isfile(path):
        return
    lines = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            h, _, rel = line.rstrip("\n").partition("  ")
            lines.append(f"{h}  {moved.get(rel, rel)}\n")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.writelines(lines)
    os.replace(tmp, path)


def migrate_cache(host, moved):
    path = os.path.join(L.BASE, "cache", "gaps", f"{host}.json")
    if not moved or not os.path.isfile(path):
        return
    try:
        with open(path, encoding="utf-8") as f:
            cache = json.load(f)
    except (OSError, ValueError):
        return
    L.atomic_write_json(path, {moved.get(k, k): v for k, v in cache.items()})


def main():
    if sys.argv[1:2] == ["--check"]:
        sys.exit(10 if pending() else 0)
    total, problems = 0, []
    for host in hosts_in(L.DATA_DIR):
        moved, conf = move_all(L.host_dir(host), hour_files(L.host_dir(host)))
        migrate_cache(host, moved)
        total += len(moved)
        problems += [f"dados/{host}/{c}" for c in conf]
        if moved:
            print(f"  {host}: {len(moved)} arquivo(s) movidos para a pasta do dia")
    for host in hosts_in(backup_root()):
        d = os.path.join(backup_root(), host)
        moved, conf = move_all(d, hour_files(d))
        migrate_sums(os.path.join(d, "SHA256SUMS"), moved)
        problems += [f"backup/{host}/{c}" for c in conf]
        if moved:
            print(f"  backup {host}: {len(moved)} arquivo(s) movidos (SHA256SUMS atualizado)")
    L.admin_log("migrate-layout", f"moved={total} conflicts={len(problems)}")
    if problems:
        print("ATENÇÃO: destino já existia, arquivo mantido na pasta da hora (verificar manualmente):")
        for p in problems:
            print(f"  {p}")
        sys.exit(1)


if __name__ == "__main__":
    main()
