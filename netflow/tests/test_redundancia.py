#!/usr/bin/env python3
"""Testes da redundância (sem Docker, SSH ou nfdump reais): python3 tests/test_redundancia.py

Dois servidores A e B em pastas temporárias. O protocolo do netflow-sync roda de verdade entre processos;
o ssh é trocado por uma chamada local a 'netflow-sync serve' e o nfdump por um leitor de arquivos JSON.
"""
import contextlib
import csv
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace

SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
sys.path.insert(0, SCRIPTS)
HOUR = datetime.now().replace(minute=0, second=0, microsecond=0)
H = "a10-teste"
NAT = "203.0.113.10"


def rel(t):
    return f"{t:%Y/%m/%d}/nfcapd.{t:%Y%m%d%H%M}"


class Server:
    """Carrega os scripts com NETFLOW_BASE próprio (cada servidor tem seus módulos)."""

    def __init__(self, root, name, retention=400):
        self.base, self.data = os.path.join(root, name), os.path.join(root, name, "data")
        for d in ("config", "generated", "logs", "cache", "data", "backup"):
            os.makedirs(os.path.join(self.base, d))
        with open(os.path.join(self.base, ".env"), "w", encoding="utf-8") as f:
            f.write(f"DATA_DIR={self.data}\nBACKUP_DIR={self.base}/backup\nRETENTION_DAYS={retention}\n"
                    "DISK_CRIT_PCT=101\nPEER_ADDR=192.0.2.99\nTZ=America/Sao_Paulo\n")
        self.cmds = []
        self.L = self.load("nflib")
        self.L.require_root = lambda: None
        self.L.sync_firewall = lambda d: True
        self.L.run = self.run
        self.sync, self.hosts = self.load("netflow-sync"), self.load("netflow-hosts")
        self.query, self.cgnat = self.load("netflow-query"), self.load("cgnat")
        self.backup = self.load("backup")
        self.cgnat._NQ = self.query
        self.peer = None
        self.sync.ssh_cmd = lambda req: [sys.executable, "-c",
                                         "import os,sys,runpy; os.environ['NETFLOW_BASE']=sys.argv[1]; "
                                         "os.environ['SSH_ORIGINAL_COMMAND']=sys.argv[2]; p=sys.argv[3]; "
                                         "sys.argv=[p,'serve']; runpy.run_path(p, run_name='__main__')",
                                         self.peer.base, req, os.path.join(SCRIPTS, "netflow-sync.py")]

    def load(self, name):
        os.environ["NETFLOW_BASE"] = self.base
        if name != "nflib":
            sys.modules["nflib"] = self.L
        spec = importlib.util.spec_from_file_location(name.replace("-", "_"), os.path.join(SCRIPTS, name + ".py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m

    # nfdump falso: cada arquivo é uma lista de registros JSON
    def run(self, cmd, **kw):
        self.cmds.append(cmd)
        out = "running|2026-01-01T00:00:00|healthy" if "inspect" in cmd else ""
        if "nfdump" in cmd and "-I" not in cmd:
            if "-r" in cmd:
                h, r = cmd[cmd.index("-r") + 1][len("/data/"):].split("/", 1)
                files = [r]
            else:
                h = cmd[cmd.index("-M") + 1][len("/data/"):]
                a, _, b = cmd[cmd.index("-R") + 1].partition(":")
                files = [f for f in self.query.files_in_range(h, datetime(1971, 1, 1), datetime(2999, 1, 1))
                         if a <= f.replace(os.sep, "/") <= (b or a) or a <= f <= (b or a)]
            fmt = cmd[cmd.index("-o") + 1]
            fields = [x.strip("%") for x in fmt.split(":", 1)[1].split(",")]
            buf = io.StringIO()
            for f in files:
                with open(os.path.join(self.data, h, f), encoding="utf-8") as fh:
                    for r in map(json.loads, fh):
                        csv.writer(buf, lineterminator="\n").writerow([r.get(k, "0") for k in fields])
            out = buf.getvalue()
        return SimpleNamespace(returncode=0, stdout=out, stderr="")

    def put(self, hour, records=(), host=H, raw=None, age=3600):
        p = os.path.join(self.data, host, *rel(hour).split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(raw if raw is not None else "".join(json.dumps(r) + "\n" for r in records).encode())
        t = time.time() - age
        os.utime(p, (t, t))
        return p

    def do_sync(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = self.sync.cmd_run()
        return rc, out.getvalue()

    def copy(self, hour, host=H):
        p = os.path.join(self.data, host + "-peer", *rel(hour).split("/"))
        if not os.path.exists(p):
            return None
        with open(p, "rb") as f:
            return f.read()

    def names(self):
        return sorted(h["name"] for h in self.L.load_hosts()["hosts"])

    def age_revision(self, s=600):
        d = self.L.load_hosts()
        d["revision"]["at"] -= s
        self.L.save_hosts(d, bump=False)

    def show(self, at, port=8000):
        out = io.StringIO()
        argv, sys.argv = sys.argv, ["show", "ip", NAT, *(["port", str(port)] if port else []),
                                    "date", f"{at:%d/%m/%Y}", "hour", f"{at:%H:%M:%S}"]
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                try:
                    self.cgnat.main()
                except SystemExit as e:
                    out.write(str(e) if isinstance(e.code, str) else "")
        finally:
            sys.argv = argv
        return out.getvalue()


def ev(t, evt, sa="100.64.1.10", start=7936, delay=0.2):
    f = "%Y-%m-%d %H:%M:%S.%f"
    return {"tevt": t.strftime(f)[:-3], "tr": (t + timedelta(seconds=delay)).strftime(f)[:-3], "evt": evt, "sa": sa,
            "xsa": NAT, "pbstart": str(start), "pbend": str(start + 255), "da": "0.0.0.0", "ra": "192.0.2.1"}


def noise(t0, t1, delay=0.2):
    """Registros de outro bloco a cada 10 s: coleta contínua."""
    out, t = [], t0
    while t < t1:
        out.append(ev(t, "ADD", "100.64.9.9", 20224, delay)); t += timedelta(seconds=10)
    return out


class Base(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.a, self.b = Server(self.root, "a"), Server(self.root, "b")
        self.a.peer, self.b.peer = self.b, self.a
        self.quiet(self.a.hosts.op_add, H, "192.0.2.1", "teste")
        self.a.age_revision()

    def quiet(self, f, *a, **k):
        with contextlib.redirect_stdout(io.StringIO()):
            return f(*a, **k)


class Arquivos(Base):
    def test_copia_nos_dois_sentidos_sem_tocar_nos_proprios(self):
        t = HOUR - timedelta(hours=3)
        pa, pb = self.a.put(t, raw=b"A" * 5000), self.b.put(t, raw=b"B" * 4000)
        for s in (self.b, self.a):
            rc, out = s.do_sync()
            self.assertEqual(rc, 0, out)
        self.assertEqual(self.b.copy(t), b"A" * 5000)
        self.assertEqual(self.a.copy(t), b"B" * 4000)
        self.assertEqual((os.path.getsize(pa), os.path.getsize(pb)), (5000, 4000))
        self.assertIn(": 0 arquivo(s)", self.b.do_sync()[1])  # cópias do par não voltam nem se repetem

    def test_arquivo_que_cresceu_e_recopiado_e_menor_nao_substitui(self):
        t = HOUR - timedelta(hours=3)
        self.a.put(t, raw=b"1" * 100); self.b.do_sync()
        self.a.put(t, raw=b"1" * 900); self.b.do_sync()
        self.assertEqual(len(self.b.copy(t)), 900)
        self.a.put(t, raw=b"1" * 10)
        self.assertIn("menores", self.b.do_sync()[1])
        self.assertEqual(len(self.b.copy(t)), 900)

    def test_ignora_vencidos_recentes_e_current(self):
        old, new = HOUR - timedelta(days=401), HOUR - timedelta(hours=1)
        self.a.put(old, raw=b"x"); self.a.put(new, raw=b"x", age=2)
        open(os.path.join(self.a.data, H, "nfcapd.current.1"), "w").close()
        rc, out = self.b.do_sync()
        self.assertIn(": 0 arquivo(s)", out)

    def test_varios_lotes(self):
        self.b.sync.BATCH = 3
        for i in range(2, 12):
            self.a.put(HOUR - timedelta(hours=i), raw=os.urandom(3000 + i))
        self.assertIn(": 10 arquivo(s)", self.b.do_sync()[1])
        self.assertFalse(os.path.exists(os.path.join(self.b.data, ".sync.part")))

    def test_par_fora_do_ar_e_fuso_diferente(self):
        self.b.sync.ssh_cmd = lambda r: [sys.executable, "-c", "import sys; sys.exit('recusado')"]
        rc, out = self.b.do_sync()
        self.assertEqual(rc, 1); self.assertIn("recusado", out)
        self.assertFalse(any(c[0] == "logger" for c in self.b.cmds) and self.b.L.sync_state().get("last_ok"))
        with self.assertRaises(self.b.sync.SyncError):
            self.b.sync.check_compat({"rotation": "3600", "retention": "400", "time": time.time(),
                                      "utcoffset": self.b.sync.utc_offset() + 3600})

    def test_serve_so_aceita_pedidos_conhecidos(self):
        for req in ("cat /etc/passwd", "audit -1", "get; id", ""):
            with self.assertRaises(self.b.sync.SyncError):
                self.b.sync.call(req)
        with self.assertRaises(self.b.sync.SyncError):
            self.b.sync.download([(H, "../../config/hosts.json")])

    def test_divergencia(self):
        t = HOUR - timedelta(hours=5)
        self.b.do_sync()
        self.a.put(t, raw=b"x" * 20000)
        self.assertIn("ESTE servidor gravou menos", self.b.do_sync()[1])

    def test_auditoria(self):
        self.a.L.admin_log("um"); self.b.do_sync()
        self.a.L.admin_log("dois"); self.b.do_sync(); self.b.do_sync()
        with open(os.path.join(self.b.base, "logs", "admin-peer.log"), encoding="utf-8") as f:
            t = f.read()
        self.assertEqual((t.count("action=um "), t.count("action=dois ")), (1, 1))


class Cadastro(Base):
    def setUp(self):
        super().setUp()
        self.b.do_sync()

    def test_adocao_e_espera(self):
        self.assertEqual(self.b.names(), [H])
        self.quiet(self.a.hosts.op_add, "a10-novo", "192.0.2.2", "")
        self.b.do_sync()
        self.assertEqual(self.b.names(), [H])  # recente: espera para não reiniciar os dois juntos
        self.a.age_revision(); self.b.do_sync()
        self.assertEqual(self.b.names(), ["a10-novo", H])
        n = len(self.b.cmds); self.b.do_sync()
        self.assertFalse([c for c in self.b.cmds[n:] if "restart" in c])
        self.quiet(self.b.hosts.op_remove, "a10-novo"); self.b.age_revision(); self.a.do_sync()  # sentido inverso
        self.assertEqual(self.a.names(), [H])

    def test_conflito_nao_perde_nada_e_resolve(self):
        self.quiet(self.a.hosts.op_add, "a10-xa", "192.0.2.3", ""); self.a.age_revision()
        self.quiet(self.b.hosts.op_add, "a10-xb", "192.0.2.4", ""); self.b.age_revision()
        for s, n in ((self.a, "a10-xa"), (self.b, "a10-xb")):
            self.assertIn("CONFLITO", s.do_sync()[1]); self.assertIn(n, s.names())
        self.quiet(self.a.sync.cmd_resolve, "local"); self.a.age_revision()
        self.assertNotIn("CONFLITO", self.a.do_sync()[1])
        self.b.do_sync()
        self.assertEqual(self.b.names(), self.a.names())

    def test_conflito_resolve_par(self):
        self.quiet(self.a.hosts.op_add, "a10-xa", "192.0.2.3", "")
        self.quiet(self.b.hosts.op_add, "a10-xb", "192.0.2.4", "")
        self.quiet(self.b.sync.cmd_resolve, "par")
        self.assertEqual(self.b.names(), self.a.names())
        self.assertNotIn("CONFLITO", self.a.do_sync()[1])

    def test_renomear_nao_duplica_historico(self):
        t = HOUR - timedelta(hours=3)
        self.a.put(t, raw=b"A" * 50); self.b.put(t, raw=b"B" * 40)
        self.a.do_sync(); self.b.do_sync()
        self.quiet(self.a.hosts.op_edit, H, new_name="a10-outro")
        self.a.do_sync(); self.b.do_sync()  # B ainda não adotou
        self.a.age_revision(); self.b.do_sync(); self.a.do_sync()
        for s in (self.a, self.b):
            self.assertEqual(sorted(s.L.data_dirs()), ["a10-outro", "a10-outro-peer"])
        self.assertEqual(self.b.copy(t, "a10-outro"), b"A" * 50)

    def test_purge_nao_volta(self):
        t = HOUR - timedelta(hours=3)
        self.b.put(t, raw=b"B" * 40); self.a.do_sync()
        self.quiet(self.a.hosts.op_remove, H); self.a.age_revision(); self.b.do_sync()
        self.assertEqual(self.a.L.orphan_hosts(self.a.L.load_hosts()), [H])
        with self.assertRaises(ValueError):
            self.a.hosts.op_purge(H + "-peer", True)
        self.quiet(self.a.hosts.op_purge, H, True); self.a.do_sync()
        self.assertEqual(self.a.L.data_dirs(), [])
        self.assertEqual(self.b.L.data_dirs(), [H])

    def test_sufixo_reservado(self):
        for n in ("a10-peer", "x" * 60):
            with self.assertRaises(ValueError):
                self.a.hosts.op_add(n, "192.0.2.9", "")


class Consultas(Base):
    """Bloco alocado às :10 e liberado às :40; consulta às :30."""

    def setUp(self):
        super().setUp()
        self.t = HOUR - timedelta(hours=3)
        self.at = self.t + timedelta(minutes=30)
        self.add = ev(self.t + timedelta(minutes=10), "ADD")
        self.dele = ev(self.t + timedelta(minutes=40), "DELETE")
        self.full = noise(self.t, self.t + timedelta(hours=1)) + [self.add, self.dele]

    def later(self, recs):
        """Os mesmos eventos, recebidos em outro instante pelo segundo coletor."""
        out = []
        for r in recs:
            t = datetime.strptime(r["tr"], "%Y-%m-%d %H:%M:%S.%f") + timedelta(milliseconds=37)
            out.append({**r, "tr": t.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]})
        return out

    def test_um_servidor_continua_igual(self):
        self.a.put(self.t, self.full)
        o = self.a.show(self.at)
        self.assertIn("TRADUÇÃO ATIVA", o); self.assertNotIn("dois coletores", o)

    def test_repetidos_aparecem_uma_vez(self):
        self.a.put(self.t, self.full); self.b.put(self.t, self.later(self.full))
        self.a.do_sync()
        o = self.a.show(self.at)
        self.assertIn("TRADUÇÃO ATIVA", o); self.assertIn("dois coletores", o)
        self.assertNotIn("-peer", o)
        self.assertEqual(o.split("EVENTOS DESTE BLOCO")[1].count("100.64.1.10"), 2)
        o = self.a.show(self.at, port=None)
        self.assertNotIn("-peer", o)
        rows = self.a.query.fetch_host(H, self.t, self.t + timedelta(hours=2))
        self.assertEqual(len(rows), len(self.full))

    def test_coletor_que_ficou_fora_responde_com_a_copia(self):
        cut = self.t + timedelta(minutes=5), self.t + timedelta(minutes=35)
        lost = [r for r in self.full if not cut[0] <= datetime.strptime(r["tevt"], "%Y-%m-%d %H:%M:%S.%f") <= cut[1]]
        self.a.put(self.t, lost)
        self.assertNotIn("TRADUÇÃO ATIVA", self.a.show(self.at))
        self.b.put(self.t, self.later(self.full)); self.a.do_sync()
        o = self.a.show(self.at)
        self.assertIn("TRADUÇÃO ATIVA", o); self.assertIn("nenhuma lacuna", o)

    def test_lacuna_nos_dois_continua_nao_conclusiva(self):
        gap = [r for r in self.full if r is not self.dele and not (
            "%02d" % 15 <= r["tevt"][14:16] <= "%02d" % 20)]
        self.a.put(self.t, gap); self.b.put(self.t, self.later(gap)); self.a.do_sync()
        self.assertIn("NÃO CONCLUSIVO", self.a.show(self.at))

    def test_aviso_de_par_desatualizado(self):
        self.a.put(self.t, self.full)
        self.a.L.save_sync_state({"last_ok": time.time() - 7200})
        self.assertIn("desatualizados desde", self.a.show(self.at))

    def test_repeticao_real_no_mesmo_coletor_e_mantida(self):
        k = lambda r: r["k"]  # noqa: E731
        rows = [{"k": 1, "_col": "a"}] * 2 + [{"k": 1, "_col": "b"}] * 3 + [{"k": None, "_col": "a"}] * 2
        self.assertEqual(len(self.a.L.merge_records(rows, k)), 5)


class Backup(Base):
    def test_arquivo_que_cresceu_e_copiado_de_novo(self):
        t = HOUR - timedelta(hours=2)
        dst = os.path.join(self.a.base, "backup", "data", H, *rel(t).split("/"))
        for n in (100, 900, 50):
            self.a.put(t, raw=b"x" * n); self.quiet(self.a.backup.do_run)
        self.assertEqual(os.path.getsize(dst), 900)
        self.assertEqual(self.quiet(self.a.backup.do_verify), 0)


if __name__ == "__main__":
    unittest.main()
