"""Testes do banco da Gestão Escolar. Rode com:  python -m unittest -v test_escola_db"""
import os
import sqlite3
import tempfile
import threading
import unittest

from escola_db import EscolaDB, ErroNegocio, hash_senha, verificar_senha

DIA = "2099-01-15"
SENHA = "senha-forte-123"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.caminho = os.path.join(self.tmp.name, "teste.db")
        self.db = EscolaDB(self.caminho)
        self.db.semear_equipamentos_padrao()
        self.admin = self.db.criar_administrador("Diretora", "admin@escola.local", SENHA)
        self.prof = self.db.cadastrar_usuario("Maria Souza", "maria@escola.com", "Professor", SENHA)
        self.prof2 = self.db.cadastrar_usuario("João Lima", "joao@escola.com", "Coordenador", SENHA)
        self.pc = self.db.equipamento_id("Computadores")
        self.proj = self.db.equipamento_id("Data show")
        self.som = self.db.equipamento_id("Caixas de som")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def reservar(self, eq=None, qtd=1, ini="10:00", fim="11:00", dia=DIA, user=None):
        return self.db.criar_reserva(user or self.prof, eq or self.proj, qtd, dia, ini, fim, "Aula de Ciências")


class TestEsquema(Base):
    def test_tabelas_e_triggers(self):
        nomes = {r[0] for r in self.db.con.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','trigger')")}
        for esperado in ("usuarios", "equipamentos", "reservas",
                         "trg_reservas_validar", "trg_equipamentos_quantidade"):
            self.assertIn(esperado, nomes)

    def test_seed_igual_ao_html_e_idempotente(self):
        itens = {e["nome"]: e["quantidade"] for e in self.db.listar_equipamentos()}
        self.assertEqual(itens, {"Computadores": 12, "Tablets": 20, "Data show": 4, "Caixas de som": 3})
        self.assertEqual(self.db.semear_equipamentos_padrao(), 0)
        self.assertEqual(len(self.db.listar_equipamentos()), 4)

    def test_integridade(self):
        self.assertEqual(self.db.con.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(self.db.con.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(self.db.con.execute("PRAGMA foreign_keys").fetchone()[0], 1)


class TestUsuarios(Base):
    def test_login_ok_e_papel(self):
        u = self.db.autenticar("  MARIA@escola.com ", SENHA)
        self.assertEqual((u["nome"], u["papel"]), ("Maria Souza", "Professor"))
        self.assertEqual(self.db.autenticar("admin@escola.local", SENHA)["papel"], "Administrador")

    def test_login_invalido(self):
        self.assertIsNone(self.db.autenticar("maria@escola.com", "errada123"))
        self.assertIsNone(self.db.autenticar("naoexiste@escola.com", SENHA))

    def test_senha_nao_fica_em_texto_puro(self):
        h = self.db.con.execute("SELECT senha_hash FROM usuarios WHERE id=?", (self.prof,)).fetchone()[0]
        self.assertNotIn(SENHA, h)
        self.assertTrue(h.startswith("scrypt$"))
        self.assertTrue(verificar_senha(SENHA, h))
        self.assertNotEqual(hash_senha(SENHA), hash_senha(SENHA))  # salt aleatório

    def test_email_duplicado_ignora_maiusculas(self):
        with self.assertRaisesRegex(ErroNegocio, "já possui cadastro"):
            self.db.cadastrar_usuario("Outra", "MARIA@Escola.com", "Professor", SENHA)

    def test_validacoes_de_cadastro(self):
        with self.assertRaisesRegex(ErroNegocio, "mínimo 8"):
            self.db.cadastrar_usuario("A", "a@escola.com", "Professor", "curta")
        with self.assertRaisesRegex(ErroNegocio, "E-mail inválido"):
            self.db.cadastrar_usuario("A", "sem-arroba", "Professor", SENHA)
        with self.assertRaisesRegex(ErroNegocio, "nome"):
            self.db.cadastrar_usuario("   ", "b@escola.com", "Professor", SENHA)

    def test_redefinir_senha(self):
        self.db.redefinir_senha("ADMIN@escola.local", "nova-senha-456")
        self.assertIsNone(self.db.autenticar("admin@escola.local", SENHA))
        self.assertEqual(self.db.autenticar("admin@escola.local", "nova-senha-456")["papel"], "Administrador")
        with self.assertRaisesRegex(ErroNegocio, "mínimo 8"):
            self.db.redefinir_senha("admin@escola.local", "curta")
        with self.assertRaisesRegex(ErroNegocio, "não encontrado"):
            self.db.redefinir_senha("ninguem@escola.local", "nova-senha-456")

    def test_cadastro_publico_nao_cria_administrador(self):
        with self.assertRaisesRegex(ErroNegocio, "apenas para professores"):
            self.db.cadastrar_usuario("Hacker", "h@escola.com", "Administrador", SENHA)


class TestReservas(Base):
    def test_reserva_reduz_disponibilidade(self):
        self.assertEqual(self.db.disponibilidade(self.proj, DIA, "10:00", "11:00"), 4)
        self.reservar(qtd=3)
        self.assertEqual(self.db.disponibilidade(self.proj, DIA, "10:00", "11:00"), 1)

    def test_nao_permite_passar_do_estoque(self):
        self.reservar(qtd=3)
        with self.assertRaisesRegex(ErroNegocio, "Restam 1 unidade"):
            self.reservar(qtd=2, user=self.prof2)
        self.reservar(qtd=1, user=self.prof2)  # a última unidade pode
        with self.assertRaisesRegex(ErroNegocio, "Restam 0"):
            self.reservar(qtd=1)

    def test_horarios_que_se_encostam_nao_conflitam(self):
        self.reservar(qtd=4, ini="10:00", fim="11:00")
        self.reservar(qtd=4, ini="11:00", fim="12:00")
        self.reservar(qtd=4, ini="09:00", fim="10:00")

    def test_sobreposicao_parcial_conflita(self):
        self.reservar(qtd=4, ini="10:00", fim="11:00")
        for ini, fim in (("10:30", "11:30"), ("09:30", "10:15"), ("09:00", "12:00"), ("10:15", "10:45")):
            with self.assertRaises(ErroNegocio, msg=f"{ini}-{fim}"):
                self.reservar(qtd=1, ini=ini, fim=fim)

    def test_datas_diferentes_sao_independentes(self):
        self.reservar(qtd=4)
        self.reservar(qtd=4, dia="2099-01-16")

    def test_entradas_invalidas(self):
        casos = [
            dict(qtd=0), dict(qtd=-1), dict(qtd=1.5), dict(qtd=True),
            dict(ini="11:00", fim="10:00"), dict(ini="10:00", fim="10:00"),
            dict(ini="25:00", fim="26:00"), dict(ini="10h", fim="11h"),
            dict(dia="2099-02-30"), dict(dia="15/01/2099"),
        ]
        for c in casos:
            with self.assertRaises(ErroNegocio, msg=str(c)):
                self.reservar(**c)
        with self.assertRaisesRegex(ErroNegocio, "finalidade"):
            self.db.criar_reserva(self.prof, self.proj, 1, DIA, "10:00", "11:00", "  ")
        with self.assertRaisesRegex(ErroNegocio, "Usuário"):
            self.db.criar_reserva(9999, self.proj, 1, DIA, "10:00", "11:00", "x")
        with self.assertRaisesRegex(ErroNegocio, "inexistente"):
            self.db.criar_reserva(self.prof, 9999, 1, DIA, "10:00", "11:00", "x")
        self.assertEqual(self.db.listar_reservas(), [])  # nada vazou para o banco

    def test_nao_permite_data_passada(self):
        with self.assertRaisesRegex(ErroNegocio, "passado"):
            self.db.criar_reserva(self.prof, self.proj, 1, "2026-11-24", "10:00", "11:00", "x", hoje="2026-11-25")
        self.db.criar_reserva(self.prof, self.proj, 1, "2026-11-25", "10:00", "11:00", "x", hoje="2026-11-25")

    def test_equipamento_desativado_nao_reserva(self):
        self.db.alternar_ativo(self.admin, self.proj)
        with self.assertRaisesRegex(ErroNegocio, "desativado"):
            self.reservar()

    def test_cancelamento_libera_unidades(self):
        r = self.reservar(qtd=4)
        with self.assertRaises(ErroNegocio):
            self.reservar(qtd=1, user=self.prof2)
        self.db.cancelar_reserva(self.prof, r)
        self.assertEqual(self.db.disponibilidade(self.proj, DIA, "10:00", "11:00"), 4)
        self.reservar(qtd=4, user=self.prof2)

    def test_permissao_de_cancelamento(self):
        r = self.reservar()
        with self.assertRaisesRegex(ErroNegocio, "suas próprias"):
            self.db.cancelar_reserva(self.prof2, r)
        self.db.cancelar_reserva(self.admin, r)  # admin pode
        with self.assertRaisesRegex(ErroNegocio, "já foi cancelada"):
            self.db.cancelar_reserva(self.admin, r)

    def test_listagem_mais_recente_primeiro_com_nomes(self):
        a = self.reservar(eq=self.pc, qtd=2)
        b = self.reservar(eq=self.proj, qtd=1, user=self.prof2)
        lista = self.db.listar_reservas()
        self.assertEqual([x["id"] for x in lista], [b, a])
        self.assertEqual((lista[0]["equipamento"], lista[0]["solicitante"]), ("Data show", "João Lima"))
        self.assertEqual(len(self.db.listar_reservas(limite=1)), 1)
        self.assertEqual([x["id"] for x in self.db.listar_reservas(usuario_id=self.prof)], [a])


class TestEstoque(Base):
    def test_somente_admin_altera_inventario(self):
        with self.assertRaisesRegex(ErroNegocio, "Somente o administrador"):
            self.db.adicionar_equipamento(self.prof, "Lousa digital", 1)
        with self.assertRaisesRegex(ErroNegocio, "Somente o administrador"):
            self.db.editar_quantidade(self.prof, self.pc, 5)
        with self.assertRaisesRegex(ErroNegocio, "Somente o administrador"):
            self.db.alternar_ativo(self.prof, self.pc)
        self.assertEqual(self.db.con.execute("SELECT quantidade FROM equipamentos WHERE id=?",
                                             (self.pc,)).fetchone()[0], 12)

    def test_adicionar_e_nome_duplicado(self):
        novo = self.db.adicionar_equipamento(self.admin, "Câmera", 2)
        self.assertGreater(novo, 0)
        for nome in ("câmera", "CÂMERA", "  Câmera ", "tablets", "DATA SHOW"):
            with self.assertRaisesRegex(ErroNegocio, "já está cadastrado", msg=nome):
                self.db.adicionar_equipamento(self.admin, nome, 1)

    def test_quantidade_invalida(self):
        for q in (-1, 2.5, "3", None, True):
            with self.assertRaises(ErroNegocio, msg=repr(q)):
                self.db.editar_quantidade(self.admin, self.pc, q)
        self.db.editar_quantidade(self.admin, self.pc, 0)  # zero é permitido

    def test_nao_reduz_abaixo_de_uma_reserva(self):
        self.reservar(qtd=3)
        with self.assertRaisesRegex(ErroNegocio, "menor que a quantidade"):
            self.db.editar_quantidade(self.admin, self.proj, 2)
        self.db.editar_quantidade(self.admin, self.proj, 3)
        self.db.editar_quantidade(self.admin, self.proj, 10)

    def test_alternar_ativo(self):
        self.assertFalse(self.db.alternar_ativo(self.admin, self.som))
        self.assertNotIn("Caixas de som", [e["nome"] for e in self.db.listar_equipamentos(apenas_ativos=True)])
        self.assertTrue(self.db.alternar_ativo(self.admin, self.som))


class TestMovimentacao(Base):
    def test_fluxo_completo(self):
        r = self.reservar()
        self.db.registrar_retirada(r)
        self.db.registrar_devolucao(r)
        linha = self.db.listar_reservas()[0]
        self.assertTrue(linha["retirada_em"] and linha["devolucao_em"])

    def test_devolucao_exige_retirada(self):
        r = self.reservar()
        with self.assertRaisesRegex(ErroNegocio, "retirada antes"):
            self.db.registrar_devolucao(r)

    def test_nao_duplica_registros(self):
        r = self.reservar()
        self.db.registrar_retirada(r)
        with self.assertRaisesRegex(ErroNegocio, "já foi registrada"):
            self.db.registrar_retirada(r)
        self.db.registrar_devolucao(r)
        with self.assertRaisesRegex(ErroNegocio, "já foi registrada"):
            self.db.registrar_devolucao(r)

    def test_cancelada_e_retirada_bloqueiam(self):
        r = self.reservar()
        self.db.registrar_retirada(r)
        with self.assertRaisesRegex(ErroNegocio, "retirada registrada"):
            self.db.cancelar_reserva(self.prof, r)
        c = self.reservar(qtd=1, ini="14:00", fim="15:00")
        self.db.cancelar_reserva(self.prof, c)
        with self.assertRaisesRegex(ErroNegocio, "cancelada"):
            self.db.registrar_retirada(c)

    def test_reserva_inexistente(self):
        with self.assertRaisesRegex(ErroNegocio, "não encontrada"):
            self.db.registrar_retirada(12345)


class TestGarantiasDoBanco(Base):
    """Mesmo escrevendo SQL direto (sem passar pelo Python), o banco se protege."""

    def ins(self, eq=None, qtd=1, ini="10:00", fim="11:00", dia=DIA, usr=None, extra=""):
        return self.db.con.execute(
            "INSERT INTO reservas (equipamento_id, usuario_id, quantidade, data, inicio, fim, finalidade"
            f"{extra.split('|')[0]}) VALUES (?,?,?,?,?,?,'x'{extra.split('|')[1] if extra else ''})",
            (eq or self.proj, usr or self.prof, qtd, dia, ini, fim))

    def test_trigger_bloqueia_overbooking(self):
        self.ins(qtd=4)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "indisponível"):
            self.ins(qtd=1, ini="10:30", fim="10:45")
        self.ins(qtd=4, ini="11:00", fim="12:00")  # horário livre passa

    def test_trigger_bloqueia_equipamento_inativo(self):
        self.db.alternar_ativo(self.admin, self.proj)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "desativado"):
            self.ins()

    def test_trigger_bloqueia_reduzir_estoque_por_sql(self):
        self.ins(qtd=3)
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.con.execute("UPDATE equipamentos SET quantidade=2 WHERE id=?", (self.proj,))

    def test_checks_de_formato(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.ins(ini="25:00", fim="26:00")
        with self.assertRaises(sqlite3.IntegrityError):
            self.ins(ini="11:00", fim="10:00")
        for ini, fim in (("23:00", "24:00"), ("9:00", "10:00"), ("ab:cd", "10:00")):
            with self.assertRaises(sqlite3.IntegrityError, msg=f"{ini}-{fim}"):
                self.ins(ini=ini, fim=fim)
        for dia in ("2099-13-45", "2099-02-30", "2099-1-5", "amanhã"):
            with self.assertRaises(sqlite3.IntegrityError, msg=dia):
                self.ins(dia=dia)
        self.ins(ini="23:00", fim="23:59")  # limite válido continua passando
        with self.assertRaises(sqlite3.IntegrityError):
            self.ins(dia="2099-13-45")
        with self.assertRaises(sqlite3.IntegrityError):
            self.ins(qtd=0)
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.con.execute("INSERT INTO usuarios (nome,email,papel,senha_hash) VALUES ('x','y@z.com','Aluno','h')")
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.con.execute("INSERT INTO equipamentos (nome,quantidade) VALUES ('Y',-3)")

    def test_devolucao_sem_retirada_por_sql(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.ins(extra=",devolucao_em|,'2099-01-15T10:00:00'")

    def test_chaves_estrangeiras_protegem_historico(self):
        self.reservar()
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.con.execute("DELETE FROM usuarios WHERE id=?", (self.prof,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.con.execute("DELETE FROM equipamentos WHERE id=?", (self.proj,))

    def test_rollback_nao_deixa_lixo(self):
        with self.assertRaises(ErroNegocio):
            self.reservar(qtd=99)
        self.assertEqual(self.db.con.execute("SELECT COUNT(*) FROM reservas").fetchone()[0], 0)
        self.assertFalse(self.db.con.in_transaction)


class TestConcorrenciaEPersistencia(Base):
    def test_corrida_de_reservas_nunca_estoura_o_estoque(self):
        """8 pessoas tentam, ao mesmo tempo, reservar 2 dos 4 data shows no mesmo horário."""
        resultados, barreira = [], threading.Barrier(8)

        def tentar(i):
            db = EscolaDB(self.caminho)
            try:
                barreira.wait()
                db.criar_reserva(self.prof, self.proj, 2, DIA, "08:00", "09:00", f"turma {i}")
                resultados.append("ok")
            except ErroNegocio:
                resultados.append("negada")
            except Exception as e:  # qualquer outro erro é falha do teste
                resultados.append(f"ERRO {e!r}")
            finally:
                db.close()

        ts = [threading.Thread(target=tentar, args=(i,)) for i in range(8)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sorted(resultados), ["negada"] * 6 + ["ok"] * 2, resultados)
        self.assertEqual(self.db.disponibilidade(self.proj, DIA, "08:00", "09:00"), 0)

    def test_dados_persistem_apos_reabrir(self):
        self.reservar(qtd=2)
        self.db.close()
        self.db = EscolaDB(self.caminho)
        self.assertEqual(len(self.db.listar_reservas()), 1)
        self.assertEqual(self.db.disponibilidade(self.proj, DIA, "10:00", "11:00"), 2)
        self.assertIsNotNone(self.db.autenticar("maria@escola.com", SENHA))

    def test_estatisticas_da_visao_geral(self):
        self.reservar(eq=self.pc, qtd=5)
        r = self.reservar(eq=self.proj, qtd=1, ini="08:00", fim="09:00")
        self.db.cancelar_reserva(self.prof, r)
        est = self.db.estatisticas(DIA)
        self.assertEqual(est["livres"], {"Computadores": 7, "Tablets": 20, "Data show": 4, "Caixas de som": 3})
        self.assertEqual((est["total_reservas"], est["reservas_ativas"]), (2, 1))
        self.assertEqual(self.db.estatisticas("2099-02-01")["livres"]["Computadores"], 12)


if __name__ == "__main__":
    unittest.main(verbosity=2)
