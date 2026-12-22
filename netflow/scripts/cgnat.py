#!/usr/bin/env python3
"""cgnat / show - consulta rápida de CGNAT para atendimento a ofícios.

  show ip 203.0.113.10 port 25789 date 17/02/2026 hour 17:15:16
  show ip 203.0.113.10 port 25789 date 17022026 hour 17:15:16 timezone UTC
Com port, o resultado é o estado do bloco de portas no instante: busca o último evento
(alocação/liberação) antes do horário em toda a guarda, confirma pelo evento seguinte e
verifica se houve lacuna de coleta no intervalo. Resultados: ATIVA, LIVRE, NÃO CONCLUSIVO
ou NÃO ENCONTRADO.
Parâmetros (podem ser abreviados, como em equipamento de rede: po, da, ho, tim...):
  port N              porta pública (sem ela lista todos que usaram o IP na janela)
  date DD/MM/AAAA     data (também DDMMAAAA ou AAAA-MM-DD)
  hour HH:MM:SS       hora do evento
  timezone F          fuso do horário informado: UTC, -03, -0300, America/Sao_Paulo (padrão: fuso da VM)
  window D            margem antes/depois da hora (padrão 10m; ex.: 30m, 2h)
  host NOME           restringe a um equipamento (padrão: todos)
  csv ARQ             grava também o resultado em CSV
Também aceitos: porta, data, hora, fuso, janela e a forma antiga com hífen (-port, -date, -hora...).
"""
import csv
import ipaddress
import os
import re
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import nflib as L  # noqa: E402

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

FIELDS = ["tevt", "ts", "te", "tr", "evt", "xevt", "pr", "sa", "sp", "da", "dp", "xsa", "xsp",
          "pbstart", "pbend", "pbstep", "pbsize", "ra"]
# natEvent (IANA IE 230): 1 create, 2 delete, 16 port block allocation, 17 port block de-allocation
CREATE = {"1", "16", "create", "add", "ADD", "CREATE"}
DELETE = {"2", "17", "delete", "del", "DELETE", "DEL"}
EVT_NAME = {"1": "criação NAT", "2": "remoção NAT", "3": "pool esgotado", "16": "alocação de bloco",
            "17": "liberação de bloco"}
LOOKBACK = timedelta(hours=24)
# os arquivos horários são separados pelo horário de RECEBIMENTO; o horário do evento (A10) é um pouco
# anterior. Um evento das 14:59:59.9 recebido às 15:00:00.1 está no arquivo das 15h: a seleção de
# arquivos inclui esta margem depois do fim do período e o filtro fino usa o horário do evento.
FILE_MARGIN = timedelta(minutes=5)
# busca do último evento do bloco: recua em etapas até achar (None = toda a guarda)
STAGES = [timedelta(days=1), timedelta(days=7), timedelta(days=30), timedelta(days=90), None]
GAP = timedelta(seconds=int(L.ENV.get("GAP_SECONDS", "20") or 20))  # silêncio que caracteriza lacuna de coleta
CACHE_DIR = os.path.join(L.BASE, "cache", "gaps")
FMT = "csv:" + ",".join("%" + f for f in FIELDS)
LINE = "=" * 66


SYNTAX = "show ip <IP_PUBLICO> port <PORTA> date <DD/MM/AAAA> hour <HH:MM:SS> [timezone UTC]"
EXAMPLE = "show ip 203.0.113.10 port 40123 date 21/12/2026 hour 13:30:00 timezone UTC"
# palavra-chave canônica -> chave interna; apelidos (português e forma antiga com hífen são aceitos)
KEYWORDS = {"port": "port", "date": "date", "hour": "hora", "timezone": "fuso", "window": "janela",
            "host": "host", "csv": "csv"}
ALIASES = {"porta": "port", "data": "date", "hora": "hora", "fuso": "fuso", "tz": "fuso",
           "janela": "janela"}
CANON = {v: k for k, v in KEYWORDS.items()}
OPT_EX = {"port": "port 40123", "date": "date 21/12/2026  (ou 21122026)", "hora": "hour 13:30:00",
          "fuso": "timezone UTC  (ou -03, -04, America/Sao_Paulo)", "janela": "window 30m",
          "host": "host a10-cgnat01", "csv": "csv /root/oficio.csv"}


def usage(msg=None, example=None):
    if msg:
        sys.stderr.write(f"ERRO: {msg}\n")
        sys.stderr.write(f"  Exemplo: {example}\n" if example else f"  Uso:     {SYNTAX}\n  Exemplo: {EXAMPLE}\n")
        sys.stderr.write("Ajuda: show -h\n")
        sys.exit(2)
    print(__doc__.strip())
    sys.exit(0)


def keyword(raw):
    """Resolve uma palavra-chave (com ou sem hífen, abreviada como no CLI de equipamentos).

    Retorna (chave_interna|None, ambíguas)."""
    w = raw.lower().lstrip("-")
    if not w:
        return None, []
    words = {**KEYWORDS, **ALIASES}
    if w in words:
        return words[w], []
    hits = {words[k] for k in words if k.startswith(w)}
    if len(hits) == 1:
        return hits.pop(), []
    return None, sorted(CANON[h] for h in hits)


def parse_args(argv):
    if not argv or argv[0].lower() in ("-h", "--help", "help", "ajuda", "?"):
        usage()
    if argv[0].lower() != "ip":
        usage(f"a consulta começa com 'ip <IP_PUBLICO>' (recebido: '{argv[0]}').")
    if len(argv) < 2 or keyword(argv[1])[0]:
        usage("informe o IP público logo depois de 'ip'.")
    opts = {"ip": argv[1]}
    i = 2
    while i < len(argv):
        raw = argv[i]
        if raw in ("?", "-h", "--help"):
            usage()
        key, amb = keyword(raw)
        if key is None:
            if amb:
                usage(f"parâmetro ambíguo: '{raw}' (pode ser {' ou '.join(amb)}).")
            import difflib
            s = difflib.get_close_matches(raw.lower().lstrip("-"), list(KEYWORDS) + list(ALIASES), n=1, cutoff=0.5)
            dica = f" Você quis dizer {CANON[{**KEYWORDS, **ALIASES}[s[0]]]}?" if s else ""
            usage(f"parâmetro desconhecido: '{raw}'.{dica} Parâmetros: {', '.join(KEYWORDS)}")
        name = CANON[key]
        if key in opts:
            usage(f"o parâmetro {name} foi informado duas vezes.")
        # valor ausente: fim da linha ou a próxima palavra é outro parâmetro (exceto fuso negativo, ex.: -03)
        if i + 1 >= len(argv) or (keyword(argv[i + 1])[0] and not re.match(r"^[+-]\d", argv[i + 1])):
            usage(f"o parâmetro {name} precisa de um valor.", OPT_EX.get(key))
        opts[key] = argv[i + 1]
        i += 2
    return opts


def parse_date(s):
    s = s.strip()
    for fmt in ("%d%m%Y", "%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    raise ValueError(f"data inválida: {s!r} (use DD/MM/AAAA, ex.: 17/02/2026)")


def parse_hora(s):
    for fmt in ("%H:%M:%S", "%H:%M", "%H%M%S"):
        try:
            return datetime.strptime(s.strip(), fmt).time()
        except ValueError:
            pass
    raise ValueError(f"hora inválida: {s!r} (use HH:MM:SS)")


def parse_tz(s):
    if not s:
        return None
    s = s.strip()
    if s.upper() in ("UTC", "GMT", "Z"):
        return timezone.utc
    m = re.match(r"^(?:UTC|GMT)?([+-])(\d{1,2}):?(\d{2})?$", s, re.I)
    if m:
        delta = timedelta(hours=int(m.group(2)), minutes=int(m.group(3) or 0))
        return timezone(delta if m.group(1) == "+" else -delta)
    if ZoneInfo:
        try:
            return ZoneInfo(s)
        except Exception:
            pass
    raise ValueError(f"fuso inválido: {s!r} (ex.: UTC, -03, America/Sao_Paulo)")


def parse_dur(s):
    m = re.match(r"^(\d+)([smh])$", s or "")
    if not m:
        raise ValueError(f"janela inválida: {s!r} (ex.: 10m, 2h)")
    n = int(m.group(1))
    return timedelta(seconds=n) if m.group(2) == "s" else timedelta(minutes=n) if m.group(2) == "m" else timedelta(hours=n)


def parse_ts(s):
    s = (s or "").strip()
    if not s or s.startswith("0000") or s.startswith("1970-01-01"):
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    return None


def to_int(s):
    try:
        return int(str(s).strip())
    except (ValueError, TypeError):
        return None


_NQ = None


def nq():
    global _NQ
    if _NQ is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "nq", os.path.join(os.path.dirname(os.path.realpath(__file__)), "netflow-query.py"))
        _NQ = importlib.util.module_from_spec(spec); spec.loader.exec_module(_NQ)
    return _NQ


def query_host(host, nat_ip, start, end):
    """Retorna lista de registros (dict) do host com IP traduzido = nat_ip no período."""
    files = nq().files_in_range(host, start, end + FILE_MARGIN)
    if not files:
        return None
    # Sem "-t": registros de evento NAT não têm first/last seen (só horário do evento) e seriam descartados.
    # A seleção por período é feita pelos arquivos horários e o filtro fino de horário aqui no Python.
    sel = ["-M", f"/data/{host}", "-R", files[0] + (":" + files[-1] if len(files) > 1 else "")]
    cmd = ["docker", "exec", L.CONTAINER, "nfdump", *sel, "-q", "-o", FMT, f"src nat ip {nat_ip}"]
    r = L.run(cmd, timeout=3600)
    if r.returncode != 0:
        raise RuntimeError(f"nfdump falhou em {host}: {(r.stderr or r.stdout).strip()[:300]}")
    rows = []
    for parts in csv.reader(r.stdout.splitlines()):
        if len(parts) != len(FIELDS):
            continue
        rec = dict(zip(FIELDS, [p.strip() for p in parts]))
        if not rec["tevt"][:1].isdigit():
            continue  # cabeçalho
        rec["host"], rec["_col"] = L.base_name(host), host
        rec["_ts"] = parse_ts(rec["ts"]); rec["_te"] = parse_ts(rec["te"])
        # horário do registro: evento NAT > início do fluxo > recebimento no coletor
        rec["_t"] = parse_ts(rec["tevt"]) or rec["_ts"] or parse_ts(rec["tr"])
        rec["_time_src"] = "evento" if parse_ts(rec["tevt"]) else "fluxo" if rec["_ts"] else "recebimento"
        rec["_tr"] = parse_ts(rec["tr"])
        if rec["_t"] and start <= rec["_t"] <= end:
            rows.append(rec)
    return rows


def event_key(r):
    """Identidade do evento, igual nos dois coletores (não usa o horário de recebimento)."""
    if r["_time_src"] == "recebimento":
        return None
    return (r["host"], *(r[f] for f in FIELDS if f not in ("tr", "ra")))


def analyse(matches, at):
    """Agrupa por tradução e decide qual cobre o horário 'at'.

    Retorna lista de dicts {key, start, end, covering, recs} ordenada do mais provável ao menos provável.
    """
    groups = {}
    for r in matches:
        key = (r["host"], r["sa"], r["sp"], r["xsa"], r["xsp"], r["pbstart"], r["pbend"])
        groups.setdefault(key, []).append(r)
    out = []
    for key, recs in groups.items():
        recs.sort(key=lambda x: x["_t"])
        creates = [x for x in recs if x["evt"] in CREATE and x["_t"] <= at]
        sessions = [x for x in recs if x["_ts"] and x["_te"]]
        cand = None
        for s in sessions:  # registro de sessão com início e fim
            if s["_ts"] <= at <= s["_te"]:
                cand = {"start": s["_ts"], "end": s["_te"], "covering": True}
        if not cand and creates:
            c = creates[-1]
            dels = [x for x in recs if x["evt"] in DELETE and x["_t"] >= c["_t"]]
            end = dels[0]["_t"] if dels else None
            cand = {"start": c["_t"], "end": end, "covering": end is None or end >= at}
        if not cand:
            t = min(recs, key=lambda x: abs((x["_t"] - at).total_seconds()))
            cand = {"start": t["_t"], "end": None, "covering": False}
        cand.update(key=key, recs=recs, ref=recs[0])
        out.append(cand)
    out.sort(key=lambda g: (not g["covering"], abs((at - g["start"]).total_seconds())))
    return out


def port_match(rec, port):
    if port is None:
        return True, "-"
    xsp = to_int(rec["xsp"])
    if xsp == port:
        return True, "porta exata"
    pbs, pbe = to_int(rec["pbstart"]), to_int(rec["pbend"])
    if pbs and pbe and pbs <= port <= pbe:
        step = to_int(rec["pbstep"]) or 1
        if step <= 1 or (port - pbs) % step == 0:
            return True, f"bloco {pbs}-{pbe}"
    return False, ""


# ---------------------------------------------------------------------------------------------
# Estado do bloco num instante: último evento antes + próximo evento depois + lacunas de coleta
# ---------------------------------------------------------------------------------------------
def is_event(r):
    return r["evt"] in CREATE or r["evt"] in DELETE


def data_bounds(hosts):
    """(primeiro, último) instante coberto pelos arquivos finalizados de todos os hosts."""
    rot = timedelta(seconds=int(L.ENV["ROTATION_SECONDS"]))
    lo = hi = None
    for h in hosts:
        base = L.host_dir(h)
        for root, _, files in os.walk(base):
            for fn in files:
                m = L.FILE_RE.match(fn)
                if m:
                    t0 = datetime.strptime(m.group(1), "%Y%m%d%H%M")
                    lo = t0 if lo is None or t0 < lo else lo
                    hi = t0 + rot if hi is None or t0 + rot > hi else hi
    return lo, hi


def block_events(hosts, nat_ip, port, s, e):
    """Eventos de alocação/liberação do bloco que contém a porta, de todos os hosts (cluster ativo/standby)."""
    out = []
    for h in hosts:
        for r in query_host(h, nat_ip, s, e) or []:
            if is_event(r) and port_match(r, port)[0]:
                out.append(r)
    return L.merge_records(out, event_key)


def last_before(hosts, nat_ip, port, at, floor):
    """Último evento do bloco com horário <= at, recuando em etapas. Retorna (evento|None, início_pesquisado)."""
    hi = at
    for st in STAGES:
        lo = floor if st is None else max(floor, at - st)
        if lo < hi:
            recs = [r for r in block_events(hosts, nat_ip, port, lo, hi) if r["_t"] <= at]
            if recs:
                return max(recs, key=lambda r: (r["_t"], r["evt"] in CREATE)), lo
            hi = lo
        if lo <= floor:
            break
    return None, floor


def first_after(hosts, nat_ip, port, at, ceil):
    """Primeiro evento do bloco com horário > at, avançando em etapas. Retorna (evento|None, fim_pesquisado)."""
    lo = at
    for st in STAGES:
        hi = ceil if st is None else min(ceil, at + st)
        if hi > lo:
            recs = [r for r in block_events(hosts, nat_ip, port, lo, hi) if r["_t"] > at]
            if recs:
                return min(recs, key=lambda r: (r["_t"], r["evt"] in CREATE)), hi
            lo = hi
        if hi >= ceil:
            break
    return None, ceil


def load_cache(host):
    import json
    try:
        with open(os.path.join(CACHE_DIR, f"{host}.json"), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_cache(host, cache):
    try:
        os.makedirs(CACHE_DIR, mode=0o750, exist_ok=True)
        L.atomic_write_json(os.path.join(CACHE_DIR, f"{host}.json"), cache)
    except OSError:
        pass


def file_presence(host, rel, cache):
    """Primeiro/último registro, silêncios internos > GAP e falhas de sequência de um arquivo.

    Usa o índice (cache) quando o arquivo não mudou; senão lê o arquivo e atualiza o índice em memória.
    Retorna (info, mudou)."""
    st = os.stat(os.path.join(L.host_dir(host), rel))
    c = cache.get(rel)
    if c and c.get("size") == st.st_size and c.get("mtime") == int(st.st_mtime) and c.get("gap") == GAP.seconds:
        return c, False
    cpath_in = f"/data/{host}/{rel}"
    r = L.run(["docker", "exec", L.CONTAINER, "nfdump", "-r", cpath_in, "-q", "-o", "fmt:%tr"], timeout=600)
    if r.returncode != 0:
        raise RuntimeError(f"não foi possível ler {host}/{rel} para verificar lacunas: {(r.stderr or '').strip()[:200]}")
    times = sorted(t for t in (parse_ts(x) for x in r.stdout.splitlines()) if t)
    ri = L.run(["docker", "exec", L.CONTAINER, "nfdump", "-r", cpath_in, "-I"], timeout=120)
    m = re.search(r"Sequence failures:\s*(\d+)", ri.stdout or "")
    gaps = [[a.isoformat(), b.isoformat()] for a, b in zip(times, times[1:]) if b - a > GAP]
    c = {"size": st.st_size, "mtime": int(st.st_mtime), "gap": GAP.seconds, "count": len(times),
         "first": times[0].isoformat() if times else None, "last": times[-1].isoformat() if times else None,
         "gaps": gaps, "seqfail": int(m.group(1)) if m else 0}
    cache[rel] = c
    return c, True


def build_index(hosts):
    """Indexa (presença/lacunas) todos os arquivos finalizados ainda não indexados; remove entradas de arquivos apagados."""
    total = 0
    for h in hosts:
        cache = load_cache(h)
        rels = set(nq().files_in_range(h, datetime(1970, 1, 2), datetime(2999, 1, 1)))
        changed = False
        for rel in list(cache):
            if rel not in rels:
                del cache[rel]; changed = True
        for rel in sorted(rels):
            _, ch = file_presence(h, rel, cache)
            if ch:
                changed = True; total += 1
                if total % 50 == 0:
                    save_cache(h, cache)
        if changed:
            save_cache(h, cache)
    return total


def coverage_check(hosts, a, b):
    """Verifica a coleta em [a, b] somando todos os hosts. Retorna (lacunas[(ini, fim)], falhas_de_sequência)."""
    if b <= a:
        return [], 0
    segs, seqfail = [], 0
    for h in hosts:
        cache, changed = load_cache(h), False
        infos = []
        for rel in nq().files_in_range(h, a, b):
            c, ch = file_presence(h, rel, cache)
            changed |= ch
            infos.append(c)
        if changed:
            save_cache(h, cache)
        for c in infos:
            seqfail += c.get("seqfail", 0)
            if not c.get("first"):
                continue
            pts = [datetime.fromisoformat(c["first"])]
            for g in c["gaps"]:
                pts += [datetime.fromisoformat(g[0]), datetime.fromisoformat(g[1])]
            pts.append(datetime.fromisoformat(c["last"]))
            segs += [(pts[i], pts[i + 1]) for i in range(0, len(pts), 2)]
    segs.sort()
    gaps, cur = [], a
    for s, e in segs:
        if e < cur:
            continue
        if s - cur > GAP and s > a:
            gaps.append((cur, min(s, b)))
        cur = max(cur, e)
        if cur >= b:
            break
    if b - cur > GAP:
        gaps.append((cur, b))
    return [(x, y) for x, y in gaps if x < b and y > a], seqfail


def block_state(hosts, nat_ip, port, at, window):
    """Decide quem usava o bloco (IP público + porta) no instante 'at'. Retorna dict com o veredito e a evidência."""
    floor, ceil = data_bounds(hosts)
    # início real dos dados: primeiro registro gravado (arquivos iniciais podem estar vazios, sem template)
    firsts = [datetime.fromisoformat(c["first"]) for h in hosts for c in load_cache(h).values() if c.get("first")]
    if firsts and floor is not None:
        floor = max(floor, min(firsts))
    res = {"floor": floor, "ceil": ceil, "prev": None, "next": None, "session": None, "gaps": [], "seqfail": 0,
           "notes": [], "status": "NAO_ENCONTRADO", "sub": None, "holder": None, "start": None, "end": None,
           "searched": (floor, ceil), "checked": None}
    if floor is None:
        res["notes"].append("não há dados coletados")
        return res
    # 1) registros de sessão (início e fim da conexão, ex.: IPFIX por conexão) cobrindo o instante
    for h in hosts:
        for r in query_host(h, nat_ip, at - window, at + window) or []:
            if r["_ts"] and r["_te"] and r["_ts"] <= at <= r["_te"] and port_match(r, port)[0]:
                res.update(status="ATIVA", sub=r, holder=r, start=r["_ts"], end=r["_te"], session=r)
                return res
    # 2) eventos de alocação/liberação do bloco
    prev, lo = last_before(hosts, nat_ip, port, at, floor)
    nxt, hi = first_after(hosts, nat_ip, port, at, ceil)
    res.update(prev=prev, next=nxt, searched=(lo, hi))
    if at < floor:
        res["notes"].append(f"o horário é anterior ao início dos dados disponíveis ({floor:%d/%m/%Y %H:%M})")
        return res
    if at > ceil:
        res["notes"].append(f"o horário é posterior ao último arquivo finalizado ({ceil:%d/%m/%Y %H:%M}); "
                            "a hora corrente só pode ser consultada após a virada da hora")
        res["status"] = "NAO_CONCLUSIVO"
        return res

    def check(a, b):
        res["checked"] = (a, b)
        res["gaps"], res["seqfail"] = coverage_check(hosts, a, b)

    if prev is not None and prev["evt"] in CREATE:
        res.update(sub=prev, holder=prev, start=prev["_t"])
        check(prev["_t"], at)
        if nxt is not None and nxt["evt"] in DELETE and nxt["sa"] == prev["sa"]:
            res["end"] = nxt["_t"]
            res["notes"].append("confirmado pela liberação do mesmo assinante após o horário")
            if res["gaps"]:
                # alocação antes e liberação depois pelo mesmo IP privado: outra história exigiria perder
                # vários eventos do mesmo bloco dentro das lacunas
                res["notes"].append("há lacuna de coleta no intervalo, mas a alocação anterior e a liberação "
                                    "seguinte são do mesmo assinante")
                res["status"] = "ATIVA"
                return res
        elif nxt is None:
            res["notes"].append(f"sem liberação registrada até o último dado coletado ({ceil:%d/%m/%Y %H:%M}): bloco ainda em uso")
        elif nxt["evt"] in DELETE:
            res["notes"].append(f"INCONSISTÊNCIA: a liberação seguinte é de outro IP privado ({nxt['sa']})")
            res["status"] = "NAO_CONCLUSIVO"
            return res
        else:
            res["notes"].append("o evento seguinte é uma nova alocação sem liberação registrada antes dela "
                                "(possível perda de evento depois do horário)")
            if nxt["sa"] != prev["sa"]:
                res["end"] = None
        res["status"] = "NAO_CONCLUSIVO" if res["gaps"] else "ATIVA"
    elif prev is not None:  # último evento antes do horário é uma liberação
        res.update(sub=prev)
        check(prev["_t"], at)
        if nxt is not None and nxt["evt"] in DELETE:
            res["notes"].append("INCONSISTÊNCIA: duas liberações seguidas sem alocação registrada entre elas "
                                "(possível perda de evento)")
            res["status"] = "NAO_CONCLUSIVO"
            return res
        res["status"] = "NAO_CONCLUSIVO" if res["gaps"] else "LIVRE"
    elif nxt is not None and nxt["evt"] in DELETE:  # alocação anterior ao início dos dados
        res.update(sub=nxt, holder=nxt, start=None, end=nxt["_t"])
        res["notes"].append(f"alocação anterior ao início dos registros ({floor:%d/%m/%Y %H:%M}); "
                            "deduzida pela liberação após o horário")
        check(at, nxt["_t"])
        res["status"] = "NAO_CONCLUSIVO" if res["gaps"] else "ATIVA"
    elif nxt is not None:  # só existe alocação depois
        res.update(sub=None, end=None)
        res["notes"].append(f"o bloco só foi alocado depois do horário, em {nxt['_t']:%d/%m/%Y %H:%M:%S}")
        check(floor, nxt["_t"])
        res["status"] = "NAO_CONCLUSIVO" if res["gaps"] else "LIVRE"
    return res


STATUS_TXT = {
    "ATIVA": "TRADUÇÃO ATIVA no horário informado",
    "LIVRE": "BLOCO LIVRE no horário informado (nenhum assinante usava esta porta)",
    "NAO_CONCLUSIVO": "NÃO CONCLUSIVO – revisar antes de responder",
    "NAO_ENCONTRADO": "NENHUM REGISTRO ENCONTRADO",
}


def evname(r):
    pb = to_int(r.get("pbend"))
    if r["evt"] in CREATE:
        return "alocação de bloco" if pb else "criação NAT"
    if r["evt"] in DELETE:
        return "liberação de bloco" if pb else "remoção NAT"
    return EVT_NAME.get(r["evt"], "evento " + r["evt"])


def report_block(o, hosts, nat_ip, port, at, w, tz_in, tz_vm):
    """Consulta com porta: estado do bloco no instante (último evento antes, próximo depois, lacunas)."""
    st = block_state(hosts, nat_ip, port, at, w)
    status, sub = st["status"], st["sub"]
    D = lambda d: fmt_dt(d, tz_in, tz_vm)  # noqa: E731
    S = lambda d: fmt_ms(d) if d else "-"  # noqa: E731

    def ev(r, vazio):
        if r is None:
            return vazio
        rec = ""
        if r["_time_src"] == "evento" and r.get("_tr"):
            rec = f" [recebido {r['_tr']:%H:%M:%S.%f}"[:-3] + "]"
        return f"{evname(r)} em {S(r['_t'])}{rec} – IP privado {r['sa']} ({r['host']})"

    print(f"\nRESULTADO: {STATUS_TXT[status]}")
    holder = st["holder"]
    if holder is not None:
        r0 = holder
        print(f"Equipamento ...: {r0['host']}  (exportador {r0['ra']})")
        print(f"IP privado ....: {r0['sa']}" + (f"   Porta privada: {r0['sp']}" if r0['sp'] not in ('0', '') else ""))
        if to_int(r0["pbend"]):
            print(f"IP público ....: {r0['xsa']}   Bloco de portas: {r0['pbstart']}-{r0['pbend']} (contém a porta {port})")
        else:
            print(f"IP/porta púb. .: {r0['xsa']}:{r0['xsp']}")
        if r0["da"] not in ("0.0.0.0", "::", ""):
            print(f"Destino .......: {r0['da']}:{r0['dp']}   Proto: {r0['pr']}")
        print(f"Início do uso .: {D(st['start']) if st['start'] else 'anterior ao início dos registros'}")
        print(f"Fim do uso ....: {D(st['end']) if st['end'] else 'sem liberação registrada até ' + S(st['ceil'])}")
    elif status == "LIVRE" and st["prev"] is not None:
        p = st["prev"]
        print(f"Último uso ....: IP privado {p['sa']} ({p['host']}), liberado em {D(p['_t'])}")
    print("Evidência:")
    lo, hi = st["searched"]
    print(f"  Evento anterior: {ev(st['prev'], 'nenhum no período pesquisado')}")
    print(f"  Evento seguinte: {ev(st['next'], 'nenhum no período pesquisado')}")
    if st["session"] is not None:
        print("  Registro de sessão cobrindo o horário (início e fim da conexão)")
    if lo and hi:
        print(f"  Pesquisado ....: {S(lo)} até {S(hi)}"
              + ("  (toda a guarda disponível)" if st['floor'] and lo <= st['floor'] else ""))
    if st["checked"]:
        a, b = st["checked"]
        if st["gaps"]:
            print(f"  Lacunas de coleta entre {S(a)} e {S(b)} (sem registros por mais de {GAP.seconds} s):")
            for x, y in st["gaps"][:10]:
                print(f"     {S(x)} até {S(y)}  ({int((y - x).total_seconds())} s)")
            if len(st["gaps"]) > 10:
                print(f"     ... e mais {len(st['gaps']) - 10}")
        else:
            print(f"  Coleta contínua: nenhuma lacuna > {GAP.seconds} s entre {S(a)} e {S(b)}")
        if st["seqfail"]:
            print(f"  Atenção: {st['seqfail']} falha(s) de sequência NetFlow nos arquivos desse intervalo "
                  "(perda de pacotes ou reinício do coletor)"
                  + (" – soma dos dois coletores; só falta registro se os dois perderam" if any(map(L.is_peer, hosts)) else ""))
    for n in st["notes"]:
        print(f"Obs.: {n}")
    ref = sub or st["prev"] or st["next"]
    if ref is not None:
        if ref["_time_src"] == "evento":
            print("Base de horário: horário do evento informado pelo A10 (milissegundos); "
                  "entre colchetes, o recebimento no coletor")
        else:
            print(f"Base de horário: {ref['_time_src']} (relógio do {'A10' if ref['_time_src'] != 'recebimento' else 'coletor'}"
                  + ("; registro anterior à atualização do coletor, precisão ±1 s)" if ref['_time_src'] == 'recebimento' else ")"))

    # eventos do bloco na janela informada (contexto)
    start, end = at - w, at + w
    near = {id(r): r for r in block_events(hosts, nat_ip, port, start, end)}
    for r in (st["prev"], st["next"]):
        if r is not None:
            near.setdefault(id(r), r)
    evs = sorted(near.values(), key=lambda r: r["_t"])
    uniq, seen = [], set()
    for r in evs:
        k = (r["host"], r["_t"], r["evt"], r["sa"], r["xsa"], r["pbstart"], r["xsp"])
        if k not in seen:
            seen.add(k); uniq.append(r)
    if uniq:
        print(f"\nEVENTOS DESTE BLOCO (window ±{o.get('janela', '10m')} + anterior/seguinte):")
        print(f"{'HORÁRIO':<24} {'EVENTO':<19} {'IP PRIVADO':<16} {'PÚBLICO/BLOCO':<28} EQUIP.")
        marked = False
        for r in uniq[:40]:
            if not marked and r["_t"] > at:
                print(f"{S(at):<24} >>> HORÁRIO CONSULTADO <<<")
                marked = True
            pub = f"{r['xsa']}:{r['pbstart']}-{r['pbend']}" if to_int(r["pbend"]) else f"{r['xsa']}:{r['xsp']}"
            print(f"{S(r['_t']):<24} {evname(r):<19} {r['sa']:<16} {pub:<28} {r['host']}")
        if not marked:
            print(f"{S(at):<24} >>> HORÁRIO CONSULTADO <<<")

    if o.get("csv"):
        with open(o["csv"], "w", newline="", encoding="utf-8") as f:
            wr = csv.writer(f)
            wr.writerow(["consulta_ip", "consulta_porta", "consulta_horario_vm", "resultado", "ip_privado_resultado",
                         "inicio_uso", "fim_uso", "lacunas"])
            wr.writerow([nat_ip, port, at.strftime("%Y-%m-%d %H:%M:%S"), status,
                         holder["sa"] if holder is not None else "",
                         S(st["start"]), S(st["end"]),
                         "; ".join(f"{S(x)} a {S(y)}" for x, y in st["gaps"]) or "nenhuma"])
            wr.writerow([])
            wr.writerow(["equipamento", "horario_registro", "base_horario", "horario_recebimento", "evento", "ip_privado",
                         "porta_privada", "ip_publico", "porta_publica", "bloco_inicio", "bloco_fim", "exportador"])
            for r in uniq:
                wr.writerow([r["host"], r["_t"].strftime("%Y-%m-%d %H:%M:%S.%f")[:-3], r["_time_src"],
                             r["_tr"].strftime("%Y-%m-%d %H:%M:%S.%f")[:-3] if r.get("_tr") else "", evname(r),
                             r["sa"], r["sp"], r["xsa"], r["xsp"], r["pbstart"], r["pbend"], r["ra"]])
        print(f"\nCSV gravado em: {o['csv']}")

    L.admin_log("cgnat-lookup", f"ip={nat_ip} port={port} at={at:%Y-%m-%dT%H:%M:%S} status={status} "
                                f"holder={holder['sa'] if holder is not None else '-'} gaps={len(st['gaps'])}")
    print()
    return {"ATIVA": 0, "LIVRE": 0, "NAO_ENCONTRADO": 1, "NAO_CONCLUSIVO": 3}[status]


def fmt_ms(dt):
    """DD/MM/AAAA HH:MM:SS, com milissegundos quando o registro os tem (horário do evento no A10)."""
    s = dt.strftime("%d/%m/%Y %H:%M:%S")
    return s + f".{dt.microsecond // 1000:03d}" if dt.microsecond else s


def fmt_dt(dt, tz_in, tz_vm):
    if not dt:
        return "-"
    loc = dt.replace(tzinfo=tz_vm)
    s = fmt_ms(dt)
    if tz_in and tz_in is not tz_vm:
        s += f"  ({fmt_ms(loc.astimezone(tz_in))} {loc.astimezone(tz_in):%z} no fuso informado)"
    return s


def all_hosts():
    """Diretórios de dados de todos os equipamentos (inclui as cópias do outro coletor)."""
    return [d for h in L.logical_hosts(L.load_hosts()) for d in L.physical_dirs(h)]


def main():
    if sys.argv[1:2] == ["--index"]:  # usado pelo timer netflow-index (de hora em hora)
        n = build_index(all_hosts())
        print(f"índice de lacunas atualizado: {n} arquivo(s) novo(s)")
        return
    try:
        o = parse_args(sys.argv[1:])
        try:
            nat_ip = str(ipaddress.ip_address(o["ip"]))
        except ValueError:
            raise ValueError(f"IP público inválido: {o['ip']!r} (ex.: 203.0.113.10)")
        port = None
        if o.get("port"):
            port = to_int(o["port"])
            if port is None or not 0 < port < 65536:
                raise ValueError(f"porta inválida: {o['port']} (use 1 a 65535)")
        if "date" not in o or "hora" not in o:
            usage("faltando " + " e ".join(x for x, k in (("date", "date"), ("hour", "hora")) if k not in o) + ".")
        local_naive = datetime.combine(parse_date(o["date"]), parse_hora(o["hora"]))
        tz_vm = ZoneInfo(L.ENV.get("TZ", "America/Sao_Paulo")) if ZoneInfo else None
        tz_in = parse_tz(o.get("fuso"))
        if tz_in:
            at = local_naive.replace(tzinfo=tz_in).astimezone(tz_vm).replace(tzinfo=None)
        else:
            at = local_naive
        w = parse_dur(o.get("janela", "10m"))
        start, end = at - w, at + w

        known = L.logical_hosts(L.load_hosts())
        if o.get("host"):
            L.validate_name(o["host"])
            if o["host"] not in known:
                raise ValueError(f"host desconhecido: {o['host']} (hosts: {', '.join(known)})")
            hosts = L.physical_dirs(o["host"])
        else:
            hosts = all_hosts()
        names = list(dict.fromkeys(map(L.base_name, hosts)))

        print(f"\n{LINE}\nCONSULTA CGNAT\n{LINE}")
        print(f"IP público ....: {nat_ip}" + (f"   Porta: {port}" if port else "   Porta: (todas)"))
        print(f"Data/hora .....: {local_naive:%d/%m/%Y %H:%M:%S} "
              f"({'fuso ' + o['fuso'] if tz_in else 'fuso da VM ' + L.ENV.get('TZ', '')})")
        if tz_in:
            print(f"Horário na VM .: {at:%d/%m/%Y %H:%M:%S} ({L.ENV.get('TZ', '')})")
        print(f"Janela ........: {start:%d/%m/%Y %H:%M:%S} até {end:%d/%m/%Y %H:%M:%S}")
        print(f"Equipamentos ..: {', '.join(names)}"
              + (" (dados dos dois coletores)" if any(map(L.is_peer, hosts)) else "") + f"\n{'-' * 66}")
        late = L.sync_warning()
        if late:
            print(f"AVISO: {late}; o resultado pode não incluir registros que só ele tem.")

        if port is not None:
            # com porta: estado do bloco no instante (último evento antes, seguinte depois, lacunas de coleta)
            sys.exit(report_block(o, hosts, nat_ip, port, at, w, tz_in, tz_vm))

        def collect(s, e):
            found, nofiles = [], []
            for h in hosts:
                rows = query_host(h, nat_ip, s, e)
                if rows is None:
                    nofiles.append(h)
                    continue
                for r in rows:
                    ok, how = port_match(r, port)
                    if ok:
                        r["_how"] = how
                        found.append(r)
            return L.merge_records(found, event_key), nofiles

        matches, no_files = collect(start, end)
        groups = analyse(matches, at) if matches else []
        extended = False
        if not any(g["covering"] for g in groups):
            # tradução pode ter sido criada bem antes (ex.: bloco de portas alocado há horas): busca até 24h antes
            m2, nf2 = collect(at - LOOKBACK, end)
            if m2:
                g2 = analyse(m2, at)
                if any(g["covering"] for g in g2) or not groups:
                    matches, groups, no_files, extended = m2, g2, nf2, True

        if no_files and not matches:
            print(f"Sem arquivos no período para: {', '.join(dict.fromkeys(map(L.base_name, no_files)))}")

        if not matches:
            print("\nNENHUM REGISTRO ENCONTRADO para os parâmetros informados.")
            if len(no_files) == len(hosts):
                print("Obs.: não há dados coletados nesse período (anterior à coleta, removido pela retenção,\n"
                      "      ou hora corrente ainda não finalizada).")
            else:
                print("Obs.: busca feita na janela informada e nas 24h anteriores.")
            L.admin_log("cgnat-lookup", f"ip={nat_ip} port={port} at={at:%Y-%m-%dT%H:%M:%S} result=0")
            print()
            sys.exit(1)

        best = groups[0]
        r0 = best["ref"]
        pb = f"{r0['pbstart']}-{r0['pbend']}" if to_int(r0["pbend"]) else ""
        print(f"\nRESULTADO MAIS PROVÁVEL: "
              f"{'tradução ATIVA no horário informado' if best['covering'] else 'nenhuma tradução cobre o horário exato; registro mais próximo'}"
              + (" (encontrada nas 24h anteriores)" if extended else ""))
        print(f"Equipamento ...: {r0['host']}  (exportador {r0['ra']})")
        print(f"IP privado ....: {r0['sa']}" + (f"   Porta privada: {r0['sp']}" if r0['sp'] not in ('0', '') else ""))
        if pb:
            print(f"IP público ....: {r0['xsa']}   Bloco de portas: {pb}" + (f" (contém a porta {port})" if port else ""))
        else:
            print(f"IP/porta púb. .: {r0['xsa']}:{r0['xsp']}")
        if r0["da"] not in ("0.0.0.0", "::", ""):
            print(f"Destino .......: {r0['da']}:{r0['dp']}   Proto: {r0['pr']}")
        print(f"Início ........: {fmt_dt(best['start'], tz_in, tz_vm)}")
        print(f"Fim ...........: {fmt_dt(best['end'], tz_in, tz_vm) if best['end'] else '(sem evento de encerramento até o fim da busca)'}")
        print(f"Registros .....: " + "; ".join(
            f"{EVT_NAME.get(x['evt'], 'evento ' + x['evt'])} {x['_t']:%d/%m %H:%M:%S}" for x in best["recs"][:6]))
        print(f"Base de horário: {r0['_time_src']} (relógio do {'A10' if r0['_time_src'] != 'recebimento' else 'coletor'})")

        if len(groups) > 1:
            print(f"\nOUTRAS TRADUÇÕES NO PERÍODO ({len(groups) - 1}):")
            print(f"{'INÍCIO':<17} {'FIM':<17} {'ATIVA?':<7} {'IP PRIVADO:PORTA':<24} {'PÚBLICO:PORTA/BLOCO':<28} EQUIP.")
            for g in groups[1:51]:
                r = g["ref"]
                pub = f"{r['xsa']}:{r['pbstart']}-{r['pbend']}" if to_int(r["pbend"]) else f"{r['xsa']}:{r['xsp']}"
                print(f"{g['start']:%d/%m %H:%M:%S}    {(g['end'].strftime('%d/%m %H:%M:%S') if g['end'] else '-'):<17} "
                      f"{'sim' if g['covering'] else 'não':<7} {r['sa'] + ':' + r['sp']:<24} {pub:<28} {r['host']}")
            if len(groups) > 51:
                print(f"... e mais {len(groups) - 51}. Use csv para a lista completa ou reduza window.")

        if o.get("csv"):
            with open(o["csv"], "w", newline="", encoding="utf-8") as f:
                wr = csv.writer(f)
                wr.writerow(["equipamento", "horario_registro", "base_horario", "evento", "inicio_fluxo", "fim_fluxo",
                             "proto", "ip_privado", "porta_privada", "ip_publico", "porta_publica",
                             "bloco_inicio", "bloco_fim", "destino", "porta_destino", "exportador"])
                for r in sorted(matches, key=lambda x: x["_t"]):
                    wr.writerow([r["host"], r["_t"].strftime("%Y-%m-%d %H:%M:%S.%f")[:-3], r["_time_src"],
                                 EVT_NAME.get(r["evt"], r["evt"]), r["ts"], r["te"], r["pr"], r["sa"], r["sp"],
                                 r["xsa"], r["xsp"], r["pbstart"], r["pbend"], r["da"], r["dp"], r["ra"]])
            print(f"\nCSV gravado em: {o['csv']}")

        L.admin_log("cgnat-lookup", f"ip={nat_ip} port={port} at={at:%Y-%m-%dT%H:%M:%S} result={len(groups)} "
                                    f"best={r0['host']}:{r0['sa']}:{r0['sp']} covering={best['covering']}")
        print()
    except (ValueError, RuntimeError) as e:
        sys.exit(f"ERRO: {e}")


if __name__ == "__main__":
    main()
