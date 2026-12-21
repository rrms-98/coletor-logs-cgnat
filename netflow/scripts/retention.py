#!/usr/bin/env python3
"""Retenção: remove arquivos nfcapd finalizados mais antigos que RETENTION_DAYS.

- Só considera arquivos 'nfcapd.YYYYMMDDHHMM' (finalizados). 'nfcapd.current.*' nunca é tocado.
- A idade é calculada pelo horário no NOME do arquivo (início do intervalo) e confirmada pelo mtime.
- Remove diretórios vazios (hora/dia/mês/ano) apenas quando todo o período já venceu.
- Também verifica ocupação do disco (80% aviso / 90% crítico por padrão).
Uso: retention.py [--dry-run] [--days N]
"""
import argparse
import os
import shutil
import sys
import time
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import nflib as L  # noqa: E402

LOG = os.path.join(L.BASE, "logs", "retention.log")


def log(msg):
    line = f"{datetime.now().isoformat(timespec='seconds')} {msg}"
    print(line)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def period_end(rel):
    """'2025/01/01/00' -> fim do período representado pelo caminho; None se não for um caminho de data."""
    parts = rel.replace("\\", "/").split("/")
    if not 1 <= len(parts) <= 4 or not all(p.isdigit() for p in parts):
        return None
    try:
        y = int(parts[0])
        if len(parts) == 1:
            return datetime(y + 1, 1, 1)
        m = int(parts[1])
        if len(parts) == 2:
            return datetime(y + (m == 12), m % 12 + 1, 1)
        start = datetime(y, m, int(parts[2]))
        if len(parts) == 3:
            return start + timedelta(days=1)
        return start + timedelta(hours=int(parts[3]) + 1)
    except ValueError:
        return None


def main():
    ap = L.Parser(prog="netflow-retention", description="Apaga históricos mais antigos que a retenção",
                  hints={"--days": "--days 400"})
    ap.add_argument("--dry-run", action="store_true", help="só mostra o que seria apagado")
    ap.add_argument("--days", type=int, default=int(L.ENV["RETENTION_DAYS"]),
                    help=f"dias de retenção (padrão {L.ENV['RETENTION_DAYS']}, do .env)")
    a = ap.parse_args()
    if a.days < 1:
        sys.exit(f"ERRO: retenção inválida: {a.days} dia(s). Use um número de dias maior que zero, ex.: --days 400")
    cutoff = datetime.now() - timedelta(days=a.days)
    safety = time.time() - 2 * int(L.ENV["ROTATION_SECONDS"])  # nunca apagar nada recente
    removed, freed = 0, 0
    log(f"início retenção days={a.days} cutoff={cutoff:%Y-%m-%d %H:%M} dry_run={a.dry_run}")
    if not os.path.isdir(L.DATA_DIR):
        log("diretório de dados inexistente"); return
    for host in sorted(os.listdir(L.DATA_DIR)):
        base = L.host_dir(host)
        if not os.path.isdir(base):
            continue
        h_removed, h_freed = 0, 0
        for root, dirs, files in os.walk(base, topdown=False):
            for fn in files:
                m = L.FILE_RE.match(fn)
                if not m:
                    continue
                ts = datetime.strptime(m.group(1), "%Y%m%d%H%M")
                p = os.path.join(root, fn)
                if ts >= cutoff:
                    continue
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                if st.st_mtime > safety:
                    continue  # modificado recentemente: não remover
                if not a.dry_run:
                    os.unlink(p)
                h_removed += 1; h_freed += st.st_size
            # remove diretório vazio somente se não for a raiz do host e se o PERÍODO do caminho
            # (AAAA[/MM[/DD[/HH]]]) já terminou antes do corte. Não usa o mtime do diretório, que
            # muda quando o arquivo dentro dele é apagado.
            if root != base and not a.dry_run:
                end = period_end(os.path.relpath(root, base))
                try:
                    if end is not None and end < cutoff and not os.listdir(root):
                        os.rmdir(root)
                except OSError:
                    pass
        if h_removed:
            log(f"host={host} removidos={h_removed} liberado={L.human(h_freed)}")
        removed += h_removed; freed += h_freed
    du = shutil.disk_usage(L.DATA_DIR)
    pct = du.used * 100 / du.total
    lvl = "CRITICO" if pct >= int(L.ENV["DISK_CRIT_PCT"]) else "AVISO" if pct >= int(L.ENV["DISK_WARN_PCT"]) else "OK"
    log(f"fim retenção removidos={removed} liberado={L.human(freed)} disco={pct:.1f}% [{lvl}]")
    if lvl != "OK":
        os.system(f"logger -t netflow -p user.{'crit' if lvl == 'CRITICO' else 'warning'} "
                  f"'Disco NetFlow em {pct:.0f}% ({lvl})'")


if __name__ == "__main__":
    main()
