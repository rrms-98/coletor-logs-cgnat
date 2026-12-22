# Coletor de Logs CGNAT – A10 Thunder

Coletor NetFlow v9/IPFIX para guarda dos logs de CGNAT (alocação de blocos de portas) exigida pelo
Marco Civil da Internet, com consulta rápida para atendimento a ofícios judiciais:

```bash
show ip 203.0.113.214 port 8000 date 21/12/2026 hour 13:30:00 timezone UTC
```

![Exemplo do comando show (dados fictícios)](docs/show-exemplo.png)

O comando responde **qual IP privado usava aquele IP público e porta no instante pedido**, procurando o
último evento de alocação/liberação do bloco em toda a guarda, confirmando pelo evento seguinte e
verificando se houve lacuna de coleta no intervalo.

## Recursos

- Coletor `nfcapd` (nfdump 1.7) em Docker, rotação horária, compressão LZ4, vários A10 (ativo/standby)
- Gerenciador de equipamentos `netflow-hosts` (menu, comandos e apelidos em português, TAB completion)
- Firewall nftables liberando só os exportadores cadastrados
- Retenção configurável, backup incremental com SHA-256 e restauração
- Diagnóstico completo (`netflow-diagnostics`), consultas avançadas (`netflow-query`)
- **Redundância com dois servidores**: os dois coletam ao mesmo tempo e se sincronizam (`netflow-sync`); a
  consulta em qualquer um deles soma os dados dos dois
- Configuração NetFlow do A10 gerada ao cadastrar o equipamento

## Estrutura

| Caminho | Conteúdo |
|---|---|
| `netflow/` | código: instalador, Docker, scripts, completion |
| `netflow/README.md` | documentação técnica dos comandos |
| `Guia-Operadores-CGNAT.pdf` | guia resumido para operadores |
| `tools/gerar_guia_pdf.py` | gera o guia em PDF (reportlab) |

## Instalação (Debian 13)

O instalador instala o Docker se ele não existir.

### Um servidor

```bash
wget -O cgnat.tar.gz https://github.com/rrms-98/coletor-logs-cgnat/archive/refs/heads/main.tar.gz
tar -xzf cgnat.tar.gz && cd coletor-logs-cgnat-main/netflow
sudo bash install.sh            # cria /opt/netflow, .env, timers e sobe o coletor
sudo netflow-hosts add          # cadastra o A10 e mostra a configuração para colar nele
```

### Segundo servidor (redundância)

Com o primeiro já instalado nesta versão, baixe o projeto na VM nova da mesma forma e execute:

```bash
sudo bash install.sh --peer IP_DO_PRIMEIRO --peer-user USUARIO_SSH
```

Ele copia o cadastro e a configuração do primeiro, ativa a sincronização nos dois sentidos e mostra o segundo
monitor para **acrescentar** em cada A10 (o monitor atual continua). São no máximo dois servidores por conjunto.
Detalhes em [netflow/README.md](netflow/README.md#redundância-dois-coletores).

Todos os IPs, nomes de equipamentos e assinantes nos exemplos são fictícios
(faixas de documentação 192.0.2.0/24 e 203.0.113.0/24).
