# NetFlow Manager – A10 Thunder (CGNAT)

Coletor centralizado de NetFlow v5/v9/IPFIX para equipamentos A10 Thunder, com um único `nfcapd`
(nfdump 1.7.8 compilado na imagem, Debian 13) em Docker, separação por exportador, rotação horária, retenção, backup e
um gerenciador de hosts em terminal.

## Requisitos

- Debian 13, Docker Engine + plugin `docker compose`
- 2 vCPU, 4 GB RAM (mínimo funcional: 2 GB), disco de dados dedicado recomendado (200–500 GB)
- NTP sincronizado na VM **e** nos A10 (essencial para validade dos registros)

## Instalação

```bash
tar -xzf netflow.tgz && cd netflow
sudo bash install.sh
```

O instalador é idempotente: rodar de novo atualiza scripts/imagem e **nunca** apaga `.env`,
`config/hosts.json` ou históricos.

Estrutura:

```text
/opt/netflow                      /srv/netflow
├── Dockerfile                    ├── data/<host>/AAAA/MM/DD/nfcapd.AAAAMMDDHHMM
├── docker-compose.yml            ├── backups/
├── .env                          └── archive/
├── config/hosts.json   (cadastro oficial)
├── generated/collector.json (gerado; lido pelo container)
├── scripts/
└── logs/ (admin.log, retention.log, backup.log)
```

## Configuração inicial (`/opt/netflow/.env`)

| Variável | Padrão | Observação |
|---|---|---|
| `COLLECTOR_PORT` | 2055 | porta UDP única para todos os exportadores |
| `ROTATION_SECONDS` | 3600 | rotação horária |
| `RETENTION_DAYS` | 90 | **Marco Civil (art. 13) exige 1 ano de registros de conexão** – considere 365 |
| `COMPRESSION` | lz4 | lz4, zstd, lzo, bz2, none |
| `DATA_DIR` / `BACKUP_DIR` | /srv/netflow/... | `BACKUP_DIR` deve ficar em outro disco/servidor |
| `DISK_WARN_PCT` / `DISK_CRIT_PCT` | 80 / 90 | alertas de ocupação |
| `PEER_ADDR` / `PEER_SSH_PORT` | vazio / 22 | outro coletor (preenchido por `install.sh --peer`) |
| `STALE_MINUTES` | 90 | host ativo sem gravação há mais que isso = "sem dados recentes" |

Após alterar porta, rotação ou compressão: `sudo netflow-hosts apply`.

## Cadastro de hosts

```bash
sudo netflow-hosts                       # menu interativo
sudo netflow-hosts add --name a10-matriz --ip 192.168.10.10 --description "A10 Thunder Matriz"
netflow-hosts list
netflow-hosts show a10-matriz
netflow-hosts status
sudo netflow-hosts import hosts.csv      # CSV: name,ip,description,enabled  (ou JSON)
```

Nome: minúsculas, números e hífen (até 63). IP e nome são únicos. Toda alteração no `hosts.json`
é atômica (arquivo temporário + `fsync` + `rename`, com `flock` contra edições simultâneas) e
fica registrada em `logs/admin.log`.

Ao cadastrar, o sistema cria `/srv/netflow/data/<nome>`, regenera `generated/collector.json`,
atualiza o firewall e reinicia o coletor.

## Edição, ativação e remoção

```bash
sudo netflow-hosts edit a10-matriz --ip 192.168.10.11
sudo netflow-hosts edit a10-matriz --new-name a10-pop-centro   # move o histórico (rename atômico)
sudo netflow-hosts disable a10-matriz     # deixa de aceitar; histórico intacto e consultável
sudo netflow-hosts enable a10-matriz      # volta a gravar no mesmo diretório
sudo netflow-hosts remove a10-matriz      # tira do cadastro; NÃO apaga histórico
sudo netflow-hosts purge a10-matriz       # exclusão definitiva (só de host já removido),
                                          # mostra o espaço liberado e exige digitar o nome
```

### Como as alterações são aplicadas

O `nfcapd` não recarrega a lista de exportadores em execução. Cada mudança efetiva na lista
(cadastrar, mudar IP/nome, ativar, desativar, remover) faz um **reinício gracioso** do container:
SIGTERM → o `nfcapd` fecha e grava o arquivo corrente → sobe com a nova lista. A interrupção é
de ~1–3 s; como NetFlow é UDP, pacotes nesse intervalo são perdidos (o A10 não reenvia). Alterações
que não mudam a lista (ex.: só a descrição) não reiniciam nada. Para cadastrar vários hosts com um
único reinício, use `import`.

## Integração com o nfcapd

O container executa (gerado a partir do cadastro, nunca editado à mão):

```text
nfcapd -p 2055 -t 3600 -S 1 -B 8388608 -z=lz4 \
       -n a10-matriz,192.168.10.10,/data/a10-matriz \
       -n a10-filial01,192.168.10.20,/data/a10-filial01 ...
```

- Somente o modo multi-fonte `-n` (nunca `-I`).
- Pacotes de IPs não cadastrados/ativos são descartados pelo `nfcapd` e, antes, pelo nftables.
- `-S 1` = uma pasta por dia (`AAAA/MM/DD`), com os 24 arquivos horários. `-t 3600` = arquivos por hora.
  Instalações antigas usavam `-S 2` (pasta por hora): o `install.sh` detecta e migra os arquivos, o espelho do
  backup (com `SHA256SUMS`) e o índice de lacunas para a pasta do dia, com o coletor parado (`scripts/migrate_layout.py`).
- O `nfcapd` alinha a rotação ao relógio (intervalos múltiplos de 3600 s a partir da hora cheia):
  os arquivos se chamam `nfcapd.AAAAMMDDHH00`, onde o horário é o **início** do intervalo. Se o
  coletor reiniciar no meio da hora, o arquivo dessa hora continua sendo o mesmo slot.
- O arquivo em gravação é `nfcapd.current.*` na raiz do host; ele só vira um arquivo consultável
  pelo `netflow-query` na virada da hora.

## Configuração do A10 Thunder

Configure no A10 um *netflow monitor* apontando para `IP_DA_VM:2055/UDP`, com NetFlow v9 ou IPFIX
e os registros de log de CGN/NAT desejados. Use a documentação oficial da sua versão do ACOS para a
sintaxe exata (este projeto não presume comandos do A10). Pontos a validar:

- O IP de origem dos pacotes deve ser o IP cadastrado (confira com `tcpdump -ni any udp port 2055`).
- Os **templates** v9/IPFIX precisam ser reenviados periodicamente; sem template o `nfcapd`
  descarta os dados. Prefira intervalo de reenvio curto (ex.: alguns minutos).
- Se possível, use *Port Batch/Block Allocation*: reduz drasticamente o volume de logs.

## Firewall

`netflow-hosts` mantém a tabela nftables `inet netflow` (arquivo `/etc/netflow/nftables-netflow.nft`,
carregado no boot por `netflow-firewall.service`): UDP/2055 é aceito apenas dos exportadores ativos e
descartado (com contador) para os demais. A tabela é independente e não interfere nas regras do Docker.

```bash
nft list table inet netflow
```

O container usa `network_mode: host`: o `nfcapd` precisa ver o IP de origem real (com rede bridge e
port mapping o docker-proxy pode reescrever a origem e quebrar a separação por exportador).
Implicação: a porta é aberta diretamente na VM – por isso o firewall acima.

## Consultas

Exemplos testados com os logs de blocos de portas do A10 (`port-batch-v2-nat44`):

```bash
netflow-query a10-matriz --last 3h                          # alocações/liberações recentes
netflow-query a10-matriz --ip 100.64.1.10 --last 24h        # histórico de um assinante (IP privado)
netflow-query a10-matriz --nat-ip 203.0.113.10 --last 24h   # quem usou um IP público
netflow-query a10-matriz --nat-ip 203.0.113.10 --nat-port 40123 --at "2026-12-21 08:45:10"
netflow-query a10-matriz --from "2026-12-21 08:00" --to "2026-12-21 10:00" --export csv > saida.csv
netflow-query a10-matriz --last 24h --export json > saida.json
netflow-query a10-matriz --last 24h --summary               # total de registros
netflow-query a10-matriz --last 24h --top-source 20         # assinantes com mais eventos
netflow-query --all --last 24h --limit 50                   # todos os equipamentos juntos
netflow-query a10-matriz --filter "src ip 100.64.1.10" --last 24h   # filtro nfdump bruto
```

```text
HORÁRIO (recebido)       EVENTO     ORIGEM (privado)  PÚBLICO / BLOCO
21/12/2026 09:20:05.286  alocação   100.64.12.83      203.0.113.214:7936-8191
21/12/2026 09:30:31.301  liberação  100.64.12.83      203.0.113.214:7936-8191
```

- **Listagens** (padrão, `--ip`, `--nat-ip`, `--filter`) são filtradas pelo **horário de recebimento** no
  coletor, com precisão de segundos. `--nat-port` encontra também o **bloco** que contém a porta.
  Na tela aparecem 100 registros (`--limit N`); `--export csv|json` exporta todos, com IP público e bloco.
- **Análises** (`--summary`, `--top-source`) usam os arquivos horários do período (granularidade de 1 h) e
  são ordenadas pela quantidade de registros (`--order flows`).
- Os dados da **hora corrente** só ficam disponíveis após a virada da hora.
- `--top-destination`, `--top-conversations`, `--protocols`, `--ports`, `--between` e filtros por
  destino/protocolo/bytes só fazem sentido com exportadores de **NetFlow de tráfego**: o log de blocos do
  A10 não tem destino, protocolo nem bytes; nesse caso o comando avisa e sugere alternativas, em vez de
  mostrar uma tabela vazia. Para exportadores de tráfego, `--time-filter` filtra pelo horário do fluxo.

### CGNAT – atendimento a ofícios (`cgnat` / `show`)

```bash
show ip 203.0.113.10 port 25789 date 17022026 hour 17:15:16
show ip 203.0.113.10 port 25789 date 17/02/2026 hour 17:15:16 timezone UTC     # horário do ofício em UTC
show ip 203.0.113.10 port 25789 date 17022026 hour 17:15:16 timezone -03       # horário de Brasília
show ip 203.0.113.10 date 17022026 hour 17:15:16                             # sem porta: todos do IP
show ip 203.0.113.10 port 25789 date 17022026 hour 17:15:16 csv /root/oficio.csv
show ip 203.0.113.10 port 25789 date 17022026 hour 17:15:16 host a10-matriz
```

Os parâmetros seguem o estilo de CLI de equipamento de rede: sem hífen e podendo ser abreviados enquanto não houver ambiguidade (`po 8000 da 21/12/2026 hou 13:30:00 ti UTC`). Também são aceitos os nomes em português (`porta`, `data`, `hora`, `fuso`, `janela`) e a forma antiga com hífen (`-port`, `-date`, `-hora`...).

`cgnat` e `show` são o mesmo comando. Como funciona:

- Com `port`: determina o estado do bloco no instante – **último evento** (alocação/liberação) antes do
  horário, buscado em etapas até toda a guarda, confirmado pelo **evento seguinte**, com verificação de
  **lacunas de coleta** (`GAP_SECONDS`, índice em `cache/gaps/` atualizado por `netflow-index.timer`).
  Resultados: ATIVA, LIVRE, NÃO CONCLUSIVO ou NENHUM REGISTRO.
- Sem `port`: lista todos que usaram o IP público na janela `hour ± window` (padrão 10 min).
- Com *Port Block Allocation* encontra o bloco que contém a porta (ex.: 20000–20511 ∋ 20333).
- O horário usado é o do evento NAT informado pelo A10 (com milissegundos); na falta dele, o horário de
  recebimento no coletor (registros antigos). A origem aparece em "Base de horário".
- `timezone` converte o horário do ofício para o fuso da VM e mostra os horários nos dois fusos.
- Toda consulta fica registrada em `logs/admin.log`.

Para ver os eventos brutos em volta de um horário: `netflow-query HOST --nat-ip IP --nat-port P --at "AAAA-MM-DD HH:MM:SS"`
(lista os eventos; a decisão de quem usava a porta é do `show`).

## Rotação, retenção e disco

- Retenção diária às 03:15 (`netflow-retention.timer`): remove apenas `nfcapd.AAAAMMDDHHMM`
  vencidos (pela data no nome e com mtime antigo), nunca `nfcapd.current.*`; remove diretórios
  vazios já vencidos; registra em `logs/retention.log`; alerta via syslog em 80%/90% de disco.
- Simular: `sudo netflow-retention --dry-run`
- Aumentar disco: se o `DATA_DIR` estiver em LVM/disco dedicado, basta crescer o volume
  (`lvextend -r` / `resize2fs`); nenhum container precisa ser recriado.

## Backup e restauração

```bash
sudo netflow-backup run         # incremental, só arquivos finalizados, com SHA-256
sudo netflow-backup verify      # confere os hashes no destino
sudo netflow-backup restore --host a10-matriz --dry-run
sudo netflow-backup restore --host a10-matriz
sudo netflow-backup restore-config /srv/netflow/backups/config/config-AAAAMMDD-HHMMSS.tar.gz
```

Agendado diariamente às 04:30 (`netflow-backup.timer`), com prioridade de CPU/IO baixa. Aponte
`BACKUP_DIR` para outro disco/NFS/servidor: backup no mesmo disco não protege contra perda do disco,
e snapshot da VM não substitui backup independente.

## Redundância (dois coletores)

Os A10 enviam os logs para **dois coletores independentes**, ambos ativos. A cada 10 min cada um busca no
outro, por SSH, os arquivos já finalizados e guarda em `data/<host>-peer`. `show` e `netflow-query` somam os dois
diretórios sem repetir eventos: a consulta é feita em **qualquer um** dos servidores.

**Instalação** (primeiro atualize o servidor existente com `bash install.sh`; depois, na VM nova):

```bash
bash install.sh --peer IP_DO_PRIMEIRO --peer-user USUARIO_SSH
```

O instalador pede a senha do usuário e a do root do primeiro servidor (só a do usuário, se ele usar sudo; sem
`--peer-user`, conecta como root), instala o Docker se faltar, copia `.env`, cadastro e modelo do A10, ajusta o
fuso, configura a sincronização nos dois sentidos e mostra o bloco do **segundo** monitor para colar em cada
A10. O monitor existente **não** deve ser removido. Use outro host físico e outro storage para a segunda VM.

```bash
netflow-sync status                  # situação da redundância (também no netflow-diagnostics)
netflow-sync run                     # sincronizar agora
netflow-sync resolve local|par       # cadastro alterado nos dois lados ao mesmo tempo: qual vale
netflow-sync unpair                  # desfazer o par (rodar nos dois)
```

- **Cadastro:** alterações feitas em um servidor chegam ao outro em até ~15 min. A espera é proposital: evita
  reiniciar os dois coletores juntos. Se os dois forem alterados antes de sincronizar, nada é descartado: aparece
  CONFLITO até o `resolve`.
- **`purge`** apaga os dados e a cópia do par só no servidor em que é executado; repita no outro.
- **Totais** (`--summary`, `--top-*`) usam o coletor com mais dados no período, pois o nfdump não elimina repetidos.
- **Alertas** no syslog (`journalctl -t netflow`): par sem sincronizar há mais de 30 min, um coletor gravando
  bem menos que o outro, retenção ou relógio diferentes.
- **Segurança:** o usuário `netflow-sync` não tem senha nem privilégios; a chave só executa a leitura dos
  arquivos e só é aceita a partir do IP do par. Se o `sshd_config` usa `AllowUsers`, inclua `netflow-sync`.
- **Auditoria:** o `admin.log` do outro servidor é copiado para `logs/admin-peer.log`.
- O `.env` não é sincronizado depois da instalação. Cada servidor precisa do **seu** `BACKUP_DIR`.
- Redundância não substitui backup.

Testes: `python3 tests/test_redundancia.py` (não precisa de Docker nem de SSH).

## Atualização

```bash
cd netflow-nova-versao && sudo bash install.sh
```

## Diagnóstico

```bash
sudo netflow-diagnostics
```

Testa Docker, container, processo `nfcapd`, porta UDP, firewall, `hosts.json`, sincronismo da
configuração, NTP, diretórios/permissões, disco, último arquivo por host e erros recentes do coletor.
Host ativo sem gravação recente aparece como **sem dados recentes** – isso não prova falha do equipamento.

## Solução de problemas

| Sintoma | Verificação |
|---|---|
| Host "sem dados" | `tcpdump -ni any udp port 2055 and host IP` – pacotes chegam? IP de origem é o cadastrado? |
| Pacotes chegam mas nada é gravado | Template ausente: `docker logs netflow-collector`; force o reenvio de template no A10 |
| Contador de drop no nftables subindo | `nft list table inet netflow` – exportador com IP diferente do cadastro |
| Porta não escuta | `docker logs netflow-collector`; `ss -ulnp sport = :2055` |
| Consulta não acha a hora atual | normal: a hora corrente só fica consultável após a rotação |
| Permissão negada | `chown -R 10055:10055 /srv/netflow/data/<host>` |

## Limitações conhecidas

- Mudanças na lista de exportadores reiniciam o coletor (perda de ~1–3 s de pacotes UDP).
- `-n` aceita um IP por fonte; exportadores com várias origens precisam de um cadastro por IP.
- IPv4 por padrão (o nfcapd escuta em IPv4; exportação via IPv6 exigiria `-6`).
- Formato validado com o A10 (`record port-batch-v2-nat44 both`, NetFlow v9, template 1023):
  `proto, srcip (privado), postNATSrcIP (público), flowStartMs, natEvent (1=ADD/2=DELETE),
  portRangeStart, portRangeEnd` — blocos de 256 portas. O nfdump decodifica IPs, evento, bloco e horário.
- **Horário:** o `show` usa o horário do evento informado pelo A10 (`flowStartMs`, milissegundos) e mostra
  também o recebimento no coletor. O nfdump do Debian 13 (1.7.5) descarta esse campo em eventos NAT
  (corrigido na 1.7.6), por isso a imagem compila o nfdump **1.7.8**. Não use 1.7.9/1.7.10: nelas um
  reinício do coletor no meio da hora **substitui** o arquivo da hora em vez de anexar (perda de registros).
  Arquivos gravados antes da troca usam o horário de recebimento (precisão ±1 s; o A10 envia em até 1 s).
- O A10 precisa reenviar o template periodicamente (`resend-template`); após cada reinício do coletor os
  dados só são decodificados depois do próximo template.
- Reinícios do coletor dentro da mesma hora não perdem dados: o nfcapd acrescenta ao arquivo da hora.
