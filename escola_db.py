"""
escola_db.py - Banco de dados SQLite do sistema de Gestão Escolar
(Escola José Bento de Carvalho Filho).

Substitui o localStorage do HTML (usuários, estoque e reservas) por um banco
real, mantendo as mesmas regras de negócio do front-end:

  * e-mail único; senha mínima de 8 caracteres; cadastro público só para
    Professor/Coordenador (administrador só é criado pelo servidor);
  * equipamentos com nome único, quantidade >= 0 e ativação/desativação;
  * reserva só se houver unidades livres no intervalo (horários que apenas
    se encostam, ex.: 10:00-11:00 e 11:00-12:00, NÃO conflitam);
  * a quantidade de um equipamento não pode ficar menor que a de uma reserva;
  * devolução só depois da retirada.

Uso rápido:
    python escola_db.py init escola.db
    python escola_db.py criar-admin escola.db admin@escola.local "Administrador Escolar"
    python escola_db.py trocar-senha escola.db admin@escola.local
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import hmac
import re
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import date as _date
from pathlib import Path

PAPEL_ADMIN = "Administrador"
PAPEIS_PUBLICOS = ("Professor", "Coordenador")
SENHA_MIN = 8

EQUIPAMENTOS_PADRAO = [
    ("Computadores", 12, "💻"),
    ("Tablets", 20, "📱"),
    ("Data show", 4, "📽️"),
    ("Caixas de som", 3, "🔊"),
]

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
SCHEMA = SCHEMA_PATH.read_text(encoding="utf-8")

_RE_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_RE_DATA = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_RE_HORA = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class ErroNegocio(Exception):
    """Violação de regra de negócio (mensagem pronta para mostrar ao usuário)."""


# ----------------------------------------------------------------- senhas
def hash_senha(senha: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    h = hashlib.scrypt(senha.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${h.hex()}"


def verificar_senha(senha: str, armazenado: str) -> bool:
    try:
        alg, salt_hex, h_hex = armazenado.split("$")
        if alg != "scrypt":
            return False
        novo = hash_senha(senha, bytes.fromhex(salt_hex)).split("$")[2]
        return hmac.compare_digest(novo, h_hex)
    except (ValueError, TypeError):
        return False


_HASH_FALSO = hash_senha("senha-falsa-para-igualar-tempo")


# ----------------------------------------------------------------- banco
class EscolaDB:
    def __init__(self, caminho: str = "escola.db", inicializar: bool = True):
        self.caminho = str(caminho)
        self.con = sqlite3.connect(self.caminho, timeout=10, isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA foreign_keys = ON")
        if inicializar:
            if self.caminho != ":memory:":
                self.con.execute("PRAGMA journal_mode = WAL")
            self.con.executescript(SCHEMA)

    def close(self) -> None:
        self.con.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    @contextmanager
    def _transacao(self):
        """BEGIN IMMEDIATE: trava escrita já no início e evita corrida de reservas."""
        self.con.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.con.execute("COMMIT")
        except sqlite3.IntegrityError as e:
            self.con.execute("ROLLBACK")
            raise ErroNegocio(str(e)) from e
        except BaseException:
            self.con.execute("ROLLBACK")
            raise

    # ------------------------------------------------------------ usuários
    def _inserir_usuario(self, nome, email, papel, senha) -> int:
        nome = (nome or "").strip()
        email = (email or "").strip().lower()
        if not nome:
            raise ErroNegocio("Informe o nome completo.")
        if not _RE_EMAIL.match(email):
            raise ErroNegocio("E-mail inválido.")
        if not isinstance(senha, str) or len(senha) < SENHA_MIN:
            raise ErroNegocio(f"A senha deve ter no mínimo {SENHA_MIN} caracteres.")
        with self._transacao():
            if self.con.execute("SELECT 1 FROM usuarios WHERE email = ?", (email,)).fetchone():
                raise ErroNegocio("Este e-mail já possui cadastro.")
            cur = self.con.execute(
                "INSERT INTO usuarios (nome, email, papel, senha_hash) VALUES (?,?,?,?)",
                (nome, email, papel, hash_senha(senha)),
            )
            return cur.lastrowid

    def cadastrar_usuario(self, nome, email, papel, senha) -> int:
        """Cadastro público (tela 'Criar conta'): somente Professor ou Coordenador."""
        if papel not in PAPEIS_PUBLICOS:
            raise ErroNegocio("Cadastros disponíveis apenas para professores e coordenadores.")
        return self._inserir_usuario(nome, email, papel, senha)

    def criar_administrador(self, nome, email, senha) -> int:
        """Uso interno (servidor/CLI). Não existe cadastro público de administrador."""
        return self._inserir_usuario(nome, email, PAPEL_ADMIN, senha)

    def autenticar(self, email, senha) -> dict | None:
        email = (email or "").strip().lower()
        row = self.con.execute(
            "SELECT id, nome, email, papel, senha_hash FROM usuarios WHERE email = ?", (email,)
        ).fetchone()
        if row is None:
            verificar_senha(senha or "", _HASH_FALSO)  # iguala o tempo de resposta
            return None
        if not verificar_senha(senha or "", row["senha_hash"]):
            return None
        return {k: row[k] for k in ("id", "nome", "email", "papel")}

    def redefinir_senha(self, email, nova_senha) -> None:
        """Uso interno (servidor/CLI): troca a senha de um usuário existente."""
        email = (email or "").strip().lower()
        if not isinstance(nova_senha, str) or len(nova_senha) < SENHA_MIN:
            raise ErroNegocio(f"A senha deve ter no mínimo {SENHA_MIN} caracteres.")
        with self._transacao():
            cur = self.con.execute(
                "UPDATE usuarios SET senha_hash = ? WHERE email = ?", (hash_senha(nova_senha), email))
            if cur.rowcount == 0:
                raise ErroNegocio("Usuário não encontrado.")

    def usuario_por_id(self, usuario_id: int) -> dict | None:
        row = self.con.execute(
            "SELECT id, nome, email, papel FROM usuarios WHERE id = ?", (usuario_id,)
        ).fetchone()
        return dict(row) if row is not None else None

    def _exigir_admin(self, ator_id) -> None:
        row = self.con.execute("SELECT papel FROM usuarios WHERE id = ?", (ator_id,)).fetchone()
        if row is None or row["papel"] != PAPEL_ADMIN:
            raise ErroNegocio("Somente o administrador pode alterar o inventário.")

    # --------------------------------------------------------- equipamentos
    def semear_equipamentos_padrao(self) -> int:
        """Insere os 4 equipamentos iniciais do HTML, se a tabela estiver vazia."""
        with self._transacao():
            if self.con.execute("SELECT COUNT(*) FROM equipamentos").fetchone()[0]:
                return 0
            self.con.executemany(
                "INSERT INTO equipamentos (nome, quantidade, icone) VALUES (?,?,?)",
                EQUIPAMENTOS_PADRAO,
            )
            return len(EQUIPAMENTOS_PADRAO)

    def listar_equipamentos(self, apenas_ativos: bool = False) -> list[dict]:
        sql = "SELECT id, nome, quantidade, icone, ativo FROM equipamentos"
        if apenas_ativos:
            sql += " WHERE ativo = 1"
        return [dict(r) for r in self.con.execute(sql + " ORDER BY id")]

    def equipamento_id(self, nome: str) -> int:
        row = self.con.execute(
            "SELECT id FROM equipamentos WHERE nome = ? COLLATE NOCASE", (nome,)
        ).fetchone()
        if row is None:
            raise ErroNegocio(f"Equipamento '{nome}' não encontrado.")
        return row["id"]

    @staticmethod
    def _qtd_valida(q, minimo=0) -> int:
        if isinstance(q, bool) or not isinstance(q, int) or q < minimo:
            raise ErroNegocio("Informe uma quantidade válida.")
        return q

    def adicionar_equipamento(self, ator_id, nome, quantidade, icone="📦") -> int:
        self._exigir_admin(ator_id)
        nome = (nome or "").strip()
        if not nome:
            raise ErroNegocio("Informe o nome do equipamento.")
        quantidade = self._qtd_valida(quantidade)
        with self._transacao():
            existentes = [r["nome"].casefold() for r in self.con.execute("SELECT nome FROM equipamentos")]
            if nome.casefold() in existentes:
                raise ErroNegocio("Esse equipamento já está cadastrado.")
            cur = self.con.execute(
                "INSERT INTO equipamentos (nome, quantidade, icone) VALUES (?,?,?)",
                (nome, quantidade, icone or "📦"),
            )
            return cur.lastrowid

    def editar_quantidade(self, ator_id, equipamento_id, quantidade) -> None:
        self._exigir_admin(ator_id)
        quantidade = self._qtd_valida(quantidade)
        with self._transacao():
            cur = self.con.execute(
                "UPDATE equipamentos SET quantidade = ? WHERE id = ?", (quantidade, equipamento_id)
            )
            if cur.rowcount == 0:
                raise ErroNegocio("Equipamento não encontrado.")

    def alternar_ativo(self, ator_id, equipamento_id) -> bool:
        """Ativa/desativa o equipamento e devolve o novo estado (True = ativo)."""
        self._exigir_admin(ator_id)
        with self._transacao():
            cur = self.con.execute(
                "UPDATE equipamentos SET ativo = 1 - ativo WHERE id = ?", (equipamento_id,)
            )
            if cur.rowcount == 0:
                raise ErroNegocio("Equipamento não encontrado.")
            return bool(self.con.execute(
                "SELECT ativo FROM equipamentos WHERE id = ?", (equipamento_id,)).fetchone()[0])

    # -------------------------------------------------------------- reservas
    def disponibilidade(self, equipamento_id, data, inicio, fim) -> int:
        row = self.con.execute(
            """SELECT e.quantidade - COALESCE((
                   SELECT SUM(r.quantidade) FROM reservas r
                   WHERE r.equipamento_id = e.id AND r.data = ? AND r.status <> 'Cancelada'
                     AND ? < r.fim AND ? > r.inicio), 0)
               FROM equipamentos e WHERE e.id = ?""",
            (data, inicio, fim, equipamento_id),
        ).fetchone()
        return row[0] if row else 0

    def criar_reserva(self, usuario_id, equipamento_id, quantidade, data, inicio, fim,
                      finalidade, hoje: str | None = None) -> int:
        hoje = hoje or _date.today().isoformat()
        quantidade = self._qtd_valida(quantidade, minimo=1)
        if not (isinstance(data, str) and _RE_DATA.match(data)):
            raise ErroNegocio("Data inválida.")
        try:
            _date.fromisoformat(data)
        except ValueError:
            raise ErroNegocio("Data inválida.") from None
        if not (isinstance(inicio, str) and _RE_HORA.match(inicio) and
                isinstance(fim, str) and _RE_HORA.match(fim)) or fim <= inicio:
            raise ErroNegocio("Confira equipamento, data e intervalo de horário.")
        if data < hoje:
            raise ErroNegocio("A data da reserva não pode estar no passado.")
        if not (finalidade or "").strip():
            raise ErroNegocio("Informe a finalidade / turma.")

        with self._transacao():
            if not self.con.execute("SELECT 1 FROM usuarios WHERE id = ?", (usuario_id,)).fetchone():
                raise ErroNegocio("Usuário não encontrado.")
            eq = self.con.execute(
                "SELECT ativo FROM equipamentos WHERE id = ?", (equipamento_id,)).fetchone()
            if eq is None or not eq["ativo"]:
                raise ErroNegocio("Equipamento inexistente ou desativado.")
            livres = self.disponibilidade(equipamento_id, data, inicio, fim)
            if quantidade > livres:
                raise ErroNegocio(
                    f"Quantidade indisponível nesse horário. Restam {max(0, livres)} unidade(s).")
            cur = self.con.execute(
                """INSERT INTO reservas (equipamento_id, usuario_id, quantidade, data, inicio, fim, finalidade)
                   VALUES (?,?,?,?,?,?,?)""",
                (equipamento_id, usuario_id, quantidade, data, inicio, fim, finalidade.strip()),
            )
            return cur.lastrowid

    def listar_reservas(self, limite: int | None = None, usuario_id: int | None = None) -> list[dict]:
        sql = """SELECT r.id, r.equipamento_id, r.usuario_id, e.nome AS equipamento, r.quantidade,
                        r.data, r.inicio, r.fim, r.finalidade, u.nome AS solicitante,
                        r.status, r.retirada_em, r.devolucao_em
                 FROM reservas r
                 JOIN equipamentos e ON e.id = r.equipamento_id
                 JOIN usuarios u ON u.id = r.usuario_id"""
        params: list = []
        if usuario_id is not None:
            sql += " WHERE r.usuario_id = ?"
            params.append(usuario_id)
        sql += " ORDER BY r.id DESC"
        if limite is not None:
            sql += " LIMIT ?"
            params.append(limite)
        return [dict(r) for r in self.con.execute(sql, params)]

    def _reserva(self, reserva_id):
        row = self.con.execute("SELECT * FROM reservas WHERE id = ?", (reserva_id,)).fetchone()
        if row is None:
            raise ErroNegocio("Reserva não encontrada.")
        return row

    def cancelar_reserva(self, ator_id, reserva_id) -> None:
        with self._transacao():
            r = self._reserva(reserva_id)
            ator = self.con.execute("SELECT papel FROM usuarios WHERE id = ?", (ator_id,)).fetchone()
            if ator is None or (ator["papel"] != PAPEL_ADMIN and r["usuario_id"] != ator_id):
                raise ErroNegocio("Você só pode cancelar as suas próprias reservas.")
            if r["status"] == "Cancelada":
                raise ErroNegocio("Esta reserva já foi cancelada.")
            if r["retirada_em"]:
                raise ErroNegocio("Não é possível cancelar uma reserva com retirada registrada.")
            self.con.execute("UPDATE reservas SET status = 'Cancelada' WHERE id = ?", (reserva_id,))

    # ---------------------------------------------------- retirada / devolução
    def registrar_retirada(self, reserva_id) -> None:
        with self._transacao():
            r = self._reserva(reserva_id)
            if r["status"] == "Cancelada":
                raise ErroNegocio("Reserva cancelada não pode ter retirada.")
            if r["retirada_em"]:
                raise ErroNegocio("A retirada já foi registrada.")
            self.con.execute(
                "UPDATE reservas SET retirada_em = strftime('%Y-%m-%dT%H:%M:%S','now','localtime') WHERE id = ?",
                (reserva_id,))

    def registrar_devolucao(self, reserva_id) -> None:
        with self._transacao():
            r = self._reserva(reserva_id)
            if r["status"] == "Cancelada":
                raise ErroNegocio("Reserva cancelada não pode ter devolução.")
            if not r["retirada_em"]:
                raise ErroNegocio("Registre a retirada antes da devolução.")
            if r["devolucao_em"]:
                raise ErroNegocio("A devolução já foi registrada.")
            self.con.execute(
                "UPDATE reservas SET devolucao_em = strftime('%Y-%m-%dT%H:%M:%S','now','localtime') WHERE id = ?",
                (reserva_id,))

    # ---------------------------------------------------------- painel
    def estatisticas(self, data: str | None = None) -> dict:
        """Equivalente ao 'Visão geral': unidades livres no dia inteiro + total de reservas."""
        data = data or _date.today().isoformat()
        livres = {
            e["nome"]: max(0, self.disponibilidade(e["id"], data, "00:00", "23:59"))
            for e in self.listar_equipamentos(apenas_ativos=True)
        }
        total = self.con.execute("SELECT COUNT(*) FROM reservas").fetchone()[0]
        ativas = self.con.execute("SELECT COUNT(*) FROM reservas WHERE status <> 'Cancelada'").fetchone()[0]
        return {"data": data, "livres": livres, "total_reservas": total, "reservas_ativas": ativas}


# ------------------------------------------------------------------- CLI
def _main() -> None:
    p = argparse.ArgumentParser(description="Banco SQLite da Gestão Escolar")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("init", help="cria o banco e os equipamentos iniciais")
    a.add_argument("caminho", nargs="?", default="escola.db")
    b = sub.add_parser("criar-admin", help="cria o administrador (pede a senha sem mostrar)")
    b.add_argument("caminho")
    b.add_argument("email")
    b.add_argument("nome")
    c = sub.add_parser("trocar-senha", help="troca a senha de um usuário (pede a nova senha sem mostrar)")
    c.add_argument("caminho")
    c.add_argument("email")
    args = p.parse_args()

    with EscolaDB(args.caminho) as db:
        if args.cmd == "init":
            n = db.semear_equipamentos_padrao()
            print(f"Banco pronto em {args.caminho} ({n} equipamentos iniciais inseridos).")
        elif args.cmd == "criar-admin":
            senha = getpass.getpass("Senha do administrador (mín. 8 caracteres): ")
            db.criar_administrador(args.nome, args.email, senha)
            print("Administrador criado.")
        else:
            senha = getpass.getpass("Nova senha (mín. 8 caracteres): ")
            db.redefinir_senha(args.email, senha)
            print("Senha alterada.")


if __name__ == "__main__":
    _main()
