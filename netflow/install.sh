#!/usr/bin/env bash
# Instalador do NetFlow Manager (idempotente: nunca apaga .env, cadastros ou históricos).
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BASE=/opt/netflow

c_ok()   { echo -e "\e[32m[ OK ]\e[0m $*"; }
c_warn() { echo -e "\e[33m[AVISO]\e[0m $*"; }
c_err()  { echo -e "\e[31m[ERRO]\e[0m $*"; }

[ "$(id -u)" -eq 0 ] || { c_err "execute como root"; exit 1; }

PEER=""; PEER_USER=root; PEER_PORT=22
while [ $# -gt 0 ]; do
  case "$1" in
    --peer|--peer-user|--peer-port)
      [ -n "${2:-}" ] || { c_err "$1 precisa de um valor"; exit 1; }
      case "$1" in --peer) PEER="$2";; --peer-user) PEER_USER="$2";; --peer-port) PEER_PORT="$2";; esac
      shift 2;;
    *) echo "Uso: bash install.sh [--peer IP_DO_COLETOR_EXISTENTE [--peer-user USUARIO] [--peer-port PORTA]]"
       echo "  --peer   instala este servidor como segundo coletor (redundância), copiando a configuração do primeiro"
       exit 1;;
  esac
done

echo "== 1. Sistema operacional"
. /etc/os-release
if [ "${ID:-}" = "debian" ] && [ "${VERSION_ID:-}" = "13" ]; then c_ok "$PRETTY_NAME"
else c_warn "sistema não é Debian 13 ($PRETTY_NAME); continuando por sua conta"; fi

echo "== 2. Requisitos"
CPU=$(nproc); MEM=$(awk '/MemTotal/{print int($2/1024)}' /proc/meminfo)
[ "$CPU" -ge 2 ] && c_ok "CPU: $CPU vCPU" || c_warn "CPU: $CPU vCPU (recomendado 2+)"
[ "$MEM" -ge 3800 ] && c_ok "RAM: ${MEM} MB" || c_warn "RAM: ${MEM} MB (recomendado 4 GB)"
# armazenamento: diretório de dados (ou o ponto de montagem que o conterá)
DD=$(grep -s '^DATA_DIR=' /opt/netflow/.env | cut -d= -f2 || true); DD=${DD:-/srv/netflow/data}
P="$DD"; while [ ! -d "$P" ]; do P=$(dirname "$P"); done
FREE_GB=$(df -BG --output=avail "$P" | tail -1 | tr -dc 0-9)
MNT=$(df --output=target "$P" | tail -1)
[ "$FREE_GB" -ge 50 ] && c_ok "Armazenamento: ${FREE_GB} GB livres em $MNT" \
  || c_warn "Armazenamento: só ${FREE_GB} GB livres em $MNT (recomendado 200 GB+)"
[ "$MNT" = "/" ] && c_warn "Dados no mesmo disco do sistema (recomendado disco dedicado montado em /srv/netflow)"

echo "== 3. Docker"
if ! command -v docker >/dev/null; then
  [ "${ID:-}" = "debian" ] || { c_err "Docker não instalado. Instale o Docker Engine + plugin compose."; exit 1; }
  echo "Docker não encontrado: instalando do repositório oficial (download.docker.com)"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq && apt-get install -y -qq ca-certificates curl
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian ${VERSION_CODENAME} stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -qq
  apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
  systemctl enable -q --now docker
fi
docker compose version >/dev/null || { c_err "plugin docker compose ausente"; exit 1; }
c_ok "$(docker --version)"

echo "== 4. Dependências"
export DEBIAN_FRONTEND=noninteractive
NEED=""
for p in python3 nftables tcpdump logrotate iproute2 openssh-client openssh-server; do dpkg -s "$p" >/dev/null 2>&1 || NEED="$NEED $p"; done
if [ -n "$NEED" ]; then apt-get update -qq && apt-get install -y -qq $NEED; fi
c_ok "python3 nftables tcpdump logrotate"

echo "== 5. Estrutura de diretórios"
mkdir -p "$BASE"/{config,scripts,logs,generated}
cp -f "$SRC"/Dockerfile "$SRC"/docker-compose.yml "$SRC"/env.example "$BASE"/
[ -f "$SRC/README.md" ] && cp -f "$SRC/README.md" "$BASE/"
cp -f "$SRC"/scripts/*.py "$BASE"/scripts/
chmod 755 "$BASE"/scripts/*.py

if [ -n "$PEER" ]; then
  echo "== Par: configuração do coletor $PEER"
  /usr/bin/python3 "$BASE/scripts/netflow-sync.py" pair "$PEER" --user "$PEER_USER" --port "$PEER_PORT"
fi

echo "== 6. Arquivo .env"
if [ ! -f "$BASE/.env" ]; then
  cp "$BASE/env.example" "$BASE/.env"
  HOST_TZ=$(timedatectl show -p Timezone --value 2>/dev/null || echo America/Sao_Paulo)
  sed -i "s|^TZ=.*|TZ=${HOST_TZ}|" "$BASE/.env"
  c_ok ".env criado (TZ=${HOST_TZ})"
else
  # acrescenta variáveis novas do modelo que ainda não existem no .env (sem alterar as existentes)
  ADDED=""
  while IFS= read -r line; do
    case "$line" in ''|'#'*) continue;; esac
    k="${line%%=*}"
    grep -q "^${k}=" "$BASE/.env" || { echo "$line" >> "$BASE/.env"; ADDED="$ADDED $k"; }
  done < "$BASE/env.example"
  c_ok ".env existente preservado${ADDED:+ (novas variáveis:$ADDED)}"
fi
[ -f "$BASE/config/a10-netflow.template" ] || cp "$SRC/a10-netflow.template" "$BASE/config/a10-netflow.template"
chmod 640 "$BASE/.env"
set -a; . "$BASE/.env"; set +a
chgrp "$NETFLOW_UID" "$BASE/.env"   # leitura pelo usuário da sincronização (o .env não guarda senhas)
mkdir -p "$DATA_DIR" "$BACKUP_DIR" "$ARCHIVE_DIR"
chown "$NETFLOW_UID:$NETFLOW_UID" "$DATA_DIR"; chmod 750 "$DATA_DIR"
for d in "$DATA_DIR"/*/; do [ -d "$d" ] && chown -R "$NETFLOW_UID:$NETFLOW_UID" "$d"; done
chmod 700 "$BACKUP_DIR"
c_ok "dados em $DATA_DIR (uid $NETFLOW_UID)"

echo "== 7. Configuração inicial"
[ -f "$BASE/config/hosts.json" ] || { echo '{"version": 1, "hosts": []}' > "$BASE/config/hosts.json"; c_ok "hosts.json criado"; }
chgrp "$NETFLOW_UID" "$BASE/config/hosts.json"; chmod 640 "$BASE/config/hosts.json"
python3 - <<'EOF'
import sys; sys.path.insert(0, "/opt/netflow/scripts")
import nflib as L
d = L.load_hosts()
for h in d["hosts"]:
    L.ensure_host_dir(h["name"])
L.write_generated(d) or True
L.sync_firewall(d)
EOF
c_ok "configuração do coletor e firewall gerados"

# buffer de socket UDP maior (picos de exportação)
cat > /etc/sysctl.d/90-netflow.conf <<EOF
net.core.rmem_max=16777216
net.core.rmem_default=8388608
EOF
sysctl -q --system >/dev/null || true

echo "== 8/9. Imagem e coletor"
cd "$BASE"
docker compose build -q
# estrutura de pastas por dia (AAAA/MM/DD): migra arquivos antigos por hora (AAAA/MM/DD/HH) com o coletor parado
MIG=0; python3 "$BASE/scripts/migrate_layout.py" --check || MIG=$?
[ "$MIG" -ne 0 ] && [ "$MIG" -ne 10 ] && { c_err "falha ao verificar a estrutura de pastas (código $MIG)"; exit 1; }
if [ "$MIG" -eq 10 ]; then
  c_warn "arquivos na estrutura antiga por hora: parando o coletor para migrar para a pasta do dia"
  docker compose stop -t 30
  python3 "$BASE/scripts/migrate_layout.py" || c_warn "migração com pendências (veja acima)"
  c_ok "arquivos migrados para AAAA/MM/DD"
fi
docker compose up -d
c_ok "coletor iniciado"

echo "== 10-12. Comandos"
for c in hosts:netflow-hosts.py query:netflow-query.py diagnostics:diagnostics.py backup:backup.py retention:retention.py sync:netflow-sync.py; do
  n="${c%%:*}"; f="${c#*:}"
  cat > "/usr/local/bin/netflow-$n" <<EOF
#!/bin/sh
exec /usr/bin/python3 $BASE/scripts/$f "\$@"
EOF
  chmod 755 "/usr/local/bin/netflow-$n"
done
for n in cgnat show; do
  if [ "$n" = show ] && command -v show >/dev/null && [ "$(command -v show)" != /usr/local/bin/show ]; then
    c_warn "já existe um comando 'show' ($(command -v show)); apelido não instalado, use 'cgnat'"; continue
  fi
  cat > "/usr/local/bin/$n" <<EOF
#!/bin/sh
exec /usr/bin/python3 $BASE/scripts/cgnat.py "\$@"
EOF
  chmod 755 "/usr/local/bin/$n"
done
c_ok "netflow-hosts, netflow-query, netflow-diagnostics, netflow-backup, netflow-retention, netflow-sync, cgnat, show"

echo "== Completar com TAB"
install -D -m 644 "$SRC/netflow-completion.bash" /etc/bash_completion.d/netflow
if ! grep -q 'netflow-completion' /etc/bash.bashrc; then
  cat >> /etc/bash.bashrc <<'EOF'

# netflow-completion: completar com TAB dos comandos do NetFlow Manager
[ -n "${BASH_VERSION:-}" ] && [ -r /etc/bash_completion.d/netflow ] && . /etc/bash_completion.d/netflow
EOF
fi
c_ok "TAB habilitado (abra um novo terminal ou: . /etc/bash_completion.d/netflow)"

echo "== systemd (firewall no boot, retenção e backup diários)"
cat > /etc/systemd/system/netflow-firewall.service <<EOF
[Unit]
Description=NetFlow - restringe porta UDP do coletor aos exportadores cadastrados
After=network-pre.target
Before=docker.service

[Service]
Type=oneshot
ExecStart=/bin/sh -c 'test -f /etc/netflow/nftables-netflow.nft && /usr/sbin/nft -f /etc/netflow/nftables-netflow.nft || true'
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF
cat > /etc/systemd/system/netflow-retention.service <<EOF
[Unit]
Description=NetFlow - retenção de arquivos
[Service]
Type=oneshot
Nice=10
IOSchedulingClass=idle
ExecStart=/usr/bin/python3 $BASE/scripts/retention.py
EOF
cat > /etc/systemd/system/netflow-retention.timer <<EOF
[Unit]
Description=NetFlow - retenção diária
[Timer]
OnCalendar=*-*-* 03:15:00
Persistent=true
[Install]
WantedBy=timers.target
EOF
cat > /etc/systemd/system/netflow-backup.service <<EOF
[Unit]
Description=NetFlow - backup incremental
[Service]
Type=oneshot
Nice=15
IOSchedulingClass=idle
ExecStart=/usr/bin/python3 $BASE/scripts/backup.py run
EOF
cat > /etc/systemd/system/netflow-backup.timer <<EOF
[Unit]
Description=NetFlow - backup diário
[Timer]
OnCalendar=*-*-* 04:30:00
Persistent=true
[Install]
WantedBy=timers.target
EOF
cat > /etc/systemd/system/netflow-index.service <<EOF
[Unit]
Description=NetFlow - índice de lacunas de coleta (usado pelo show)
After=docker.service
[Service]
Type=oneshot
Nice=15
IOSchedulingClass=idle
ExecStart=/usr/bin/python3 $BASE/scripts/cgnat.py --index
EOF
cat > /etc/systemd/system/netflow-index.timer <<EOF
[Unit]
Description=NetFlow - indexa os arquivos fechados a cada hora
[Timer]
OnCalendar=*-*-* *:03:00
Persistent=true
[Install]
WantedBy=timers.target
EOF
cat > /etc/systemd/system/netflow-sync.service <<EOF
[Unit]
Description=NetFlow - sincroniza com o outro coletor
After=network-online.target docker.service
Wants=network-online.target
[Service]
Type=oneshot
Nice=10
ExecStart=/usr/bin/python3 $BASE/scripts/netflow-sync.py run
EOF
cat > /etc/systemd/system/netflow-sync.timer <<EOF
[Unit]
Description=NetFlow - sincronização entre os coletores a cada 10 min
[Timer]
OnCalendar=*-*-* *:01/10:00
Persistent=true
[Install]
WantedBy=timers.target
EOF
cat > /etc/logrotate.d/netflow <<EOF
$BASE/logs/*.log {
  monthly
  rotate 24
  compress
  missingok
  notifempty
}
EOF
systemctl daemon-reload
systemctl enable -q --now netflow-firewall.service netflow-retention.timer netflow-backup.timer netflow-index.timer
c_ok "timers: retenção 03:15, backup 04:30, índice de lacunas a cada hora (:03)"
/usr/bin/python3 "$BASE/scripts/cgnat.py" --index >/dev/null 2>&1 || c_warn "índice de lacunas não pôde ser gerado agora (o timer tenta de novo)"

if [ -n "${PEER_ADDR:-}" ]; then
  echo "== Redundância com $PEER_ADDR"
  systemctl enable -q --now netflow-sync.timer
  /usr/bin/python3 "$BASE/scripts/netflow-sync.py" run || c_warn "primeira sincronização com pendências (o timer tenta de novo a cada 10 min)"
fi

echo "== 13. Validação"
sleep 5
/usr/local/bin/netflow-diagnostics || true

cat <<EOF

Instalação concluída.
  sudo netflow-hosts                 menu interativo
  netflow-hosts list | status        listagem / status
  netflow-query <host> --last 1h     consultas
  sudo netflow-diagnostics           diagnóstico
  Documentação: $BASE/README.md
EOF

if [ -n "$PEER" ]; then
  cat <<EOF

SEGUNDO COLETOR INSTALADO. Falta só o A10: em cada equipamento, ACRESCENTE o monitor abaixo
(não remova o atual, que envia para $PEER).
EOF
  python3 - <<'EOF'
import sys; sys.path.insert(0, "/opt/netflow/scripts")
import nflib as L
for h in L.load_hosts()["hosts"]:
    if h.get("enabled"):
        L.print_a10_config(h)
EOF
fi
