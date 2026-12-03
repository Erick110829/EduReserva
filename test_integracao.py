"""Testes de integração ponta a ponta: HTML + server.py + escola_db.py + schema.sql."""
import http.cookiejar
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from escola_db import EscolaDB
from server import criar_servidor

DIA = "2099-05-20"
SENHA = "senha-segura-999"


class ClienteHTTP:
    """Cliente HTTP simples com suporte automático a cookies."""

    def __init__(self, base_url: str):
        self.base_url = base_url
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def request(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict | str]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"} if body is not None else {}
        req = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=5) as resp:
                raw = resp.read().decode("utf-8")
                ctype = resp.headers.get("Content-Type", "")
                return resp.status, (json.loads(raw) if "application/json" in ctype else raw)
        except urllib.error.HTTPError as err:
            with err:
                raw = err.read().decode("utf-8")
            try:
                return err.code, json.loads(raw)
            except json.JSONDecodeError:
                return err.code, raw


class TestIntegracaoCompleta(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "teste_integracao.db")
        with EscolaDB(self.db_path) as db:
            db.semear_equipamentos_padrao()
            db.criar_administrador("Diretora", "admin@escola.local", SENHA)

        self.srv = criar_servidor(db_path=self.db_path, host="127.0.0.1", port=0)
        host, port = self.srv.server_address
        self.base_url = f"http://{host}:{port}"
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(timeout=2)
        self.tmp.cleanup()

    def test_html_servido_e_conectado_a_api(self):
        c = ClienteHTTP(self.base_url)
        status, html = c.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("Gestão Escolar | José Bento de Carvalho Filho", html)
        self.assertIn("/api/login", html)
        self.assertIn("/api/reservas", html)
        self.assertNotIn("ADMIN_DEMO_PASSWORD", html)
        self.assertNotIn("localStorage", html)

    def test_fluxo_completo_professor_e_admin(self):
        prof = ClienteHTTP(self.base_url)
        admin = ClienteHTTP(self.base_url)

        # Sem sessão não acessa o painel
        st, _ = prof.request("GET", "/api/painel")
        self.assertEqual(st, 401)

        # Cadastro público só aceita Professor/Coordenador
        st, erro = prof.request("POST", "/api/cadastro", {
            "nome": "Hacker", "email": "hack@escola.com", "papel": "Administrador", "senha": SENHA,
        })
        self.assertEqual(st, 400)
        self.assertIn("apenas para professores", erro["erro"])

        # Cadastro e login de professor
        st, resp = prof.request("POST", "/api/cadastro", {
            "nome": "Maria Souza", "email": "maria@escola.com", "papel": "Professor", "senha": SENHA,
        })
        self.assertEqual(st, 201)

        st, login = prof.request("POST", "/api/login", {"email": "maria@escola.com", "senha": SENHA})
        self.assertEqual(st, 200)
        self.assertEqual(login["usuario"]["papel"], "Professor")

        # Sessão persiste pelo cookie
        st, sessao = prof.request("GET", "/api/sessao")
        self.assertEqual(st, 200)
        self.assertEqual(sessao["usuario"]["nome"], "Maria Souza")

        # Painel retorna equipamentos do schema.sql
        st, painel = prof.request("GET", f"/api/painel?data={DIA}")
        self.assertEqual(st, 200)
        self.assertEqual(len(painel["equipamentos"]), 4)
        proj = next(e for e in painel["equipamentos"] if e["nome"] == "Data show")

        # Professor não pode alterar estoque
        st, erro = prof.request("POST", "/api/equipamentos", {"nome": "Microfone", "quantidade": 2})
        self.assertEqual(st, 403)

        # Professor cria reserva
        st, res = prof.request("POST", "/api/reservas", {
            "equipamento_id": proj["id"],
            "quantidade": 2,
            "data": DIA,
            "inicio": "10:00",
            "fim": "11:00",
            "finalidade": "Aula 8º A",
        })
        self.assertEqual(st, 201)
        reserva_id = res["id"]

        # Conflito de horário acima do estoque é rejeitado
        st, erro = prof.request("POST", "/api/reservas", {
            "equipamento_id": proj["id"],
            "quantidade": 3,
            "data": DIA,
            "inicio": "10:30",
            "fim": "11:30",
            "finalidade": "Aula 9º B",
        })
        self.assertEqual(st, 400)
        self.assertIn("Restam 2", erro["erro"])

        # Devolução antes da retirada falha
        st, erro = prof.request("POST", f"/api/reservas/{reserva_id}/devolucao", {})
        self.assertEqual(st, 400)

        # Retirada e devolução funcionam em ordem
        st, _ = prof.request("POST", f"/api/reservas/{reserva_id}/retirada", {})
        self.assertEqual(st, 200)
        st, _ = prof.request("POST", f"/api/reservas/{reserva_id}/devolucao", {})
        self.assertEqual(st, 200)

        # Não permite cancelar após retirada
        st, erro = prof.request("POST", f"/api/reservas/{reserva_id}/cancelar", {})
        self.assertEqual(st, 400)

        # Admin loga e gerencia estoque
        st, _ = admin.request("POST", "/api/login", {"email": "admin@escola.local", "senha": SENHA})
        self.assertEqual(st, 200)

        st, novo = admin.request("POST", "/api/equipamentos", {"nome": "Microfone", "quantidade": 5})
        self.assertEqual(st, 201)

        st, _ = admin.request("PATCH", f"/api/equipamentos/{novo['id']}/quantidade", {"quantidade": 7})
        self.assertEqual(st, 200)

        st, alt = admin.request("POST", f"/api/equipamentos/{novo['id']}/alternar", {})
        self.assertEqual(st, 200)
        self.assertFalse(alt["ativo"])

        # Nova reserva do professor e cancelamento
        st, res2 = prof.request("POST", "/api/reservas", {
            "equipamento_id": proj["id"],
            "quantidade": 1,
            "data": DIA,
            "inicio": "14:00",
            "fim": "15:00",
            "finalidade": "Reunião",
        })
        self.assertEqual(st, 201)
        st, _ = prof.request("POST", f"/api/reservas/{res2['id']}/cancelar", {})
        self.assertEqual(st, 200)

        # Logout encerra a sessão
        st, _ = prof.request("POST", "/api/logout", {})
        self.assertEqual(st, 200)
        st, _ = prof.request("GET", "/api/sessao")
        self.assertEqual(st, 401)

        # Verifica que tudo persistiu no SQLite
        with EscolaDB(self.db_path) as db:
            reservas = db.listar_reservas()
            self.assertEqual(len(reservas), 2)
            self.assertEqual(reservas[0]["status"], "Cancelada")
            self.assertTrue(reservas[1]["retirada_em"] and reservas[1]["devolucao_em"])
            eqs = {e["nome"]: e for e in db.listar_equipamentos()}
            self.assertEqual(eqs["Microfone"]["quantidade"], 7)
            self.assertEqual(eqs["Microfone"]["ativo"], 0)

    def test_schema_sql_existe_e_carregado(self):
        schema_file = Path(__file__).with_name("schema.sql")
        self.assertTrue(schema_file.exists())
        conteudo = schema_file.read_text(encoding="utf-8")
        self.assertIn("CREATE TABLE IF NOT EXISTS reservas", conteudo)


if __name__ == "__main__":
    unittest.main(verbosity=2)
