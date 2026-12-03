"""
server.py - Servidor HTTP que conecta escola_jose_bento_v2.html ao banco SQLite (escola_db.py / schema.sql).

Uso:
    python server.py
    python server.py --host 127.0.0.1 --port 8000 --db escola.db
"""
from __future__ import annotations

import argparse
import json
import re
import secrets
import threading
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
import os

from escola_db import ErroNegocio, EscolaDB

BASE_DIR = Path(__file__).resolve().parent
HTML_PATH = BASE_DIR / "escola_jose_bento_v2.html"
COOKIE_SESSAO = "escola_sid"
MAX_BODY_BYTES = 1024 * 64


def _extrair_int(valor) -> int:
    if isinstance(valor, bool):
        raise ErroNegocio("Valor numérico inválido.")
    if isinstance(valor, int):
        return valor
    if isinstance(valor, str) and valor.strip().isdigit():
        return int(valor.strip())
    raise ErroNegocio("Valor numérico inválido.")


class EstadoAplicacao:
    """Mantém o caminho do banco e as sessões autenticadas em memória."""

    def __init__(self, db_path: str | Path, html_path: str | Path = HTML_PATH):
        self.db_path = str(db_path)
        self.html_path = Path(html_path)
        self._lock = threading.Lock()
        self._sessoes: dict[str, int] = {}
        with EscolaDB(self.db_path, inicializar=True) as db:
            db.semear_equipamentos_padrao()

    def abrir_db(self) -> EscolaDB:
        return EscolaDB(self.db_path, inicializar=False)

    def criar_sessao(self, usuario_id: int) -> str:
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._sessoes[token] = usuario_id
        return token

    def usuario_da_sessao(self, token: str | None) -> dict | None:
        if not token:
            return None
        with self._lock:
            uid = self._sessoes.get(token)
        if uid is None:
            return None
        with self.abrir_db() as db:
            usuario = db.usuario_por_id(uid)
        if usuario is None:
            self.encerrar_sessao(token)
        return usuario

    def encerrar_sessao(self, token: str | None) -> None:
        if not token:
            return
        with self._lock:
            self._sessoes.pop(token, None)


class EscolaHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, RequestHandlerClass, estado: EstadoAplicacao):
        self.estado = estado
        super().__init__(server_address, RequestHandlerClass)


class EscolaHandler(BaseHTTPRequestHandler):
    server_version = "EscolaGestaoHTTP/1.0"

    @property
    def estado(self) -> EstadoAplicacao:
        return self.server.estado  # type: ignore[attr-defined]

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        # Mantém log conciso sem poluir saída de testes
        return

    # -------------------------------------------------------------- utilitários
    def _cors_headers(self) -> None:
        origin = self.headers.get("Origin")
        if origin and (
            origin == "null"
            or origin.startswith("http://127.0.0.1")
            or origin.startswith("http://localhost")
        ):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Credentials", "true")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, OPTIONS")

    def _enviar_json(self, status: int, dados: dict, extra_headers: list[tuple[str, str]] | None = None) -> None:
        corpo = json.dumps(dados, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(corpo)))
        for k, v in extra_headers or []:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(corpo)

    def _enviar_html(self) -> None:
        if not self.estado.html_path.exists():
            self._enviar_json(404, {"erro": "Arquivo HTML não encontrado."})
            return
        corpo = self.estado.html_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def _ler_json(self) -> dict:
        try:
            tamanho = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ErroNegocio("Cabeçalho Content-Length inválido.") from exc
        if tamanho < 0 or tamanho > MAX_BODY_BYTES:
            raise ErroNegocio("Corpo da requisição muito grande.")
        bruto = self.rfile.read(tamanho) if tamanho > 0 else b"{}"
        try:
            dados = json.loads(bruto.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ErroNegocio("JSON inválido.") from exc
        if not isinstance(dados, dict):
            raise ErroNegocio("Corpo JSON deve ser um objeto.")
        return dados

    def _token_atual(self) -> str | None:
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            return auth[7:].strip() or None
        raw_cookie = self.headers.get("Cookie", "")
        if raw_cookie:
            jar = cookies.SimpleCookie()
            try:
                jar.load(raw_cookie)
                if COOKIE_SESSAO in jar:
                    return jar[COOKIE_SESSAO].value or None
            except cookies.CookieError:
                return None
        return None

    def _exigir_usuario(self) -> dict | None:
        usuario = self.estado.usuario_da_sessao(self._token_atual())
        if usuario is None:
            self._enviar_json(401, {"erro": "Sessão expirada ou não autenticada."})
            return None
        return usuario

    def _tratar_erro_negocio(self, exc: ErroNegocio) -> None:
        msg = str(exc)
        status = 403 if msg.startswith(("Somente o administrador", "Você só pode")) else 400
        self._enviar_json(status, {"erro": msg})

    # -------------------------------------------------------------- roteamento
    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self._cors_headers()
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path

        if path in ("/", "/escola_jose_bento_v2.html"):
            self._enviar_html()
            return

        if path == "/api/saude":
            self._enviar_json(200, {"ok": True})
            return

        if path == "/api/sessao":
            usuario = self._exigir_usuario()
            if usuario is not None:
                self._enviar_json(200, {"usuario": usuario})
            return

        usuario = self._exigir_usuario()
        if usuario is None:
            return

        try:
            with self.estado.abrir_db() as db:
                if path == "/api/painel":
                    qs = parse_qs(parsed.query)
                    data = qs.get("data", [None])[0]
                    self._enviar_json(
                        200,
                        {
                            "usuario": usuario,
                            "estatisticas": db.estatisticas(data),
                            "equipamentos": db.listar_equipamentos(),
                            "reservas": db.listar_reservas(),
                        },
                    )
                    return

                if path == "/api/equipamentos":
                    qs = parse_qs(parsed.query)
                    apenas_ativos = qs.get("ativos", ["0"])[0] in ("1", "true", "sim")
                    self._enviar_json(200, {"equipamentos": db.listar_equipamentos(apenas_ativos=apenas_ativos)})
                    return

                if path == "/api/reservas":
                    self._enviar_json(200, {"reservas": db.listar_reservas()})
                    return

                if path == "/api/estatisticas":
                    qs = parse_qs(parsed.query)
                    data = qs.get("data", [None])[0]
                    self._enviar_json(200, db.estatisticas(data))
                    return

                if path == "/api/disponibilidade":
                    qs = parse_qs(parsed.query)
                    eq_id = _extrair_int(qs.get("equipamento_id", [None])[0])
                    data = qs.get("data", [""])[0]
                    inicio = qs.get("inicio", [""])[0]
                    fim = qs.get("fim", [""])[0]
                    livres = db.disponibilidade(eq_id, data, inicio, fim)
                    self._enviar_json(200, {"livres": max(0, livres)})
                    return
        except ErroNegocio as exc:
            self._tratar_erro_negocio(exc)
            return

        self._enviar_json(404, {"erro": "Rota não encontrada."})

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path

        try:
            if path == "/api/login":
                dados = self._ler_json()
                with self.estado.abrir_db() as db:
                    usuario = db.autenticar(dados.get("email"), dados.get("senha"))
                if usuario is None:
                    self._enviar_json(401, {"erro": "E-mail ou senha incorretos."})
                    return
                token = self.estado.criar_sessao(usuario["id"])
                cookie_header = f"{COOKIE_SESSAO}={token}; HttpOnly; SameSite=Lax; Path=/"
                self._enviar_json(200, {"usuario": usuario, "token": token}, [("Set-Cookie", cookie_header)])
                return

            if path == "/api/cadastro":
                dados = self._ler_json()
                with self.estado.abrir_db() as db:
                    uid = db.cadastrar_usuario(
                        dados.get("nome"),
                        dados.get("email"),
                        dados.get("papel"),
                        dados.get("senha"),
                    )
                self._enviar_json(
                    201,
                    {"id": uid, "mensagem": "Cadastro criado no banco. Agora entre com seu e-mail e senha."},
                )
                return

            if path == "/api/logout":
                self.estado.encerrar_sessao(self._token_atual())
                cookie_header = f"{COOKIE_SESSAO}=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0"
                self._enviar_json(200, {"ok": True}, [("Set-Cookie", cookie_header)])
                return

            usuario = self._exigir_usuario()
            if usuario is None:
                return

            if path == "/api/equipamentos":
                dados = self._ler_json()
                with self.estado.abrir_db() as db:
                    eq_id = db.adicionar_equipamento(
                        usuario["id"],
                        dados.get("nome"),
                        dados.get("quantidade"),
                        dados.get("icone") or "📦",
                    )
                self._enviar_json(201, {"id": eq_id})
                return

            m = re.fullmatch(r"/api/equipamentos/(\d+)/alternar", path)
            if m:
                eq_id = int(m.group(1))
                with self.estado.abrir_db() as db:
                    ativo = db.alternar_ativo(usuario["id"], eq_id)
                self._enviar_json(200, {"ativo": ativo})
                return

            if path == "/api/reservas":
                dados = self._ler_json()
                eq_id = _extrair_int(dados.get("equipamento_id"))
                with self.estado.abrir_db() as db:
                    res_id = db.criar_reserva(
                        usuario["id"],
                        eq_id,
                        dados.get("quantidade"),
                        dados.get("data"),
                        dados.get("inicio"),
                        dados.get("fim"),
                        dados.get("finalidade"),
                    )
                self._enviar_json(201, {"id": res_id, "mensagem": "Reserva confirmada!"})
                return

            m = re.fullmatch(r"/api/reservas/(\d+)/cancelar", path)
            if m:
                res_id = int(m.group(1))
                with self.estado.abrir_db() as db:
                    db.cancelar_reserva(usuario["id"], res_id)
                self._enviar_json(200, {"ok": True})
                return

            m = re.fullmatch(r"/api/reservas/(\d+)/retirada", path)
            if m:
                res_id = int(m.group(1))
                with self.estado.abrir_db() as db:
                    db.registrar_retirada(res_id)
                self._enviar_json(200, {"ok": True})
                return

            m = re.fullmatch(r"/api/reservas/(\d+)/devolucao", path)
            if m:
                res_id = int(m.group(1))
                with self.estado.abrir_db() as db:
                    db.registrar_devolucao(res_id)
                self._enviar_json(200, {"ok": True})
                return
        except ErroNegocio as exc:
            self._tratar_erro_negocio(exc)
            return

        self._enviar_json(404, {"erro": "Rota não encontrada."})

    def do_PATCH(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        usuario = self._exigir_usuario()
        if usuario is None:
            return

        try:
            m = re.fullmatch(r"/api/equipamentos/(\d+)/quantidade", path)
            if m:
                eq_id = int(m.group(1))
                dados = self._ler_json()
                with self.estado.abrir_db() as db:
                    db.editar_quantidade(usuario["id"], eq_id, dados.get("quantidade"))
                self._enviar_json(200, {"ok": True})
                return
        except ErroNegocio as exc:
            self._tratar_erro_negocio(exc)
            return

        self._enviar_json(404, {"erro": "Rota não encontrada."})


def criar_servidor(
    db_path: str | Path = BASE_DIR / "escola.db",
    host: str = "127.0.0.1",
    port: int = 8000,
    html_path: str | Path = HTML_PATH,
) -> EscolaHTTPServer:
    estado = EstadoAplicacao(db_path=db_path, html_path=html_path)
    return EscolaHTTPServer((host, port), EscolaHandler, estado)


def main() -> None:
    parser = argparse.ArgumentParser(description="Servidor web da Gestão Escolar")
    parser.add_argument("--host", default="0.0.0.0", help="Endereço de escuta (padrão: 127.0.0.1)")
    parser.add_argument(
        "--port", type=int, default=int(os.environ.get("PORT", 8000))
    )
    parser.add_argument("--db", default=str(BASE_DIR / "escola.db"), help="Caminho do banco SQLite")
    args = parser.parse_args()

    srv = criar_servidor(db_path=args.db, host=args.host, port=args.port)
    host_real, port_real = srv.server_address
    print(f"Servidor da Gestão Escolar ativo em http://{host_real}:{port_real}")
    print(f"Banco SQLite: {Path(args.db).resolve()}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nServidor encerrado.")
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
