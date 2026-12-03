-- Schema SQLite do sistema de Gestão Escolar (Escola José Bento de Carvalho Filho)

CREATE TABLE IF NOT EXISTS usuarios (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    nome       TEXT NOT NULL CHECK (length(trim(nome)) > 0),
    email      TEXT NOT NULL UNIQUE COLLATE NOCASE CHECK (email LIKE '%_@_%._%'),
    papel      TEXT NOT NULL CHECK (papel IN ('Administrador','Professor','Coordenador')),
    senha_hash TEXT NOT NULL,
    criado_em  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S','now','localtime'))
);

CREATE TABLE IF NOT EXISTS equipamentos (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    nome       TEXT NOT NULL UNIQUE COLLATE NOCASE CHECK (length(trim(nome)) > 0),
    quantidade INTEGER NOT NULL CHECK (quantidade >= 0),
    icone      TEXT NOT NULL DEFAULT '📦',
    ativo      INTEGER NOT NULL DEFAULT 1 CHECK (ativo IN (0,1)),
    criado_em  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S','now','localtime'))
);

CREATE TABLE IF NOT EXISTS reservas (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    equipamento_id INTEGER NOT NULL REFERENCES equipamentos(id) ON DELETE RESTRICT,
    usuario_id     INTEGER NOT NULL REFERENCES usuarios(id)     ON DELETE RESTRICT,
    quantidade     INTEGER NOT NULL CHECK (quantidade >= 1),
    -- "IS" (e não "="): data/hora inválida vira NULL, e CHECK com NULL passaria.
    data           TEXT NOT NULL CHECK (date(data) IS data),
    inicio         TEXT NOT NULL CHECK (strftime('%H:%M', inicio) IS inicio AND inicio < '24:00'),
    fim            TEXT NOT NULL CHECK (strftime('%H:%M', fim) IS fim AND fim < '24:00'),
    finalidade     TEXT NOT NULL CHECK (length(trim(finalidade)) > 0),
    status         TEXT NOT NULL DEFAULT 'Confirmada' CHECK (status IN ('Confirmada','Cancelada')),
    retirada_em    TEXT,
    devolucao_em   TEXT,
    criado_em      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S','now','localtime')),
    CHECK (fim > inicio),
    CHECK (devolucao_em IS NULL OR retirada_em IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS idx_reservas_equip_data ON reservas (equipamento_id, data, status);
CREATE INDEX IF NOT EXISTS idx_reservas_usuario    ON reservas (usuario_id);

-- Última linha de defesa: vale mesmo para quem escrever SQL direto no banco.
CREATE TRIGGER IF NOT EXISTS trg_reservas_validar BEFORE INSERT ON reservas
BEGIN
    SELECT RAISE(ABORT, 'Equipamento inexistente ou desativado')
    WHERE NOT EXISTS (SELECT 1 FROM equipamentos WHERE id = NEW.equipamento_id AND ativo = 1);

    SELECT RAISE(ABORT, 'Quantidade indisponível nesse horário')
    WHERE NEW.status <> 'Cancelada'
      AND (SELECT quantidade FROM equipamentos WHERE id = NEW.equipamento_id)
          - COALESCE((SELECT SUM(r.quantidade) FROM reservas r
                      WHERE r.equipamento_id = NEW.equipamento_id
                        AND r.data = NEW.data
                        AND r.status <> 'Cancelada'
                        AND NEW.inicio < r.fim AND NEW.fim > r.inicio), 0)
          < NEW.quantidade;
END;

CREATE TRIGGER IF NOT EXISTS trg_equipamentos_quantidade BEFORE UPDATE OF quantidade ON equipamentos
BEGIN
    SELECT RAISE(ABORT, 'A quantidade não pode ser menor que a quantidade já reservada em um agendamento')
    WHERE NEW.quantidade < COALESCE((SELECT MAX(quantidade) FROM reservas
                                     WHERE equipamento_id = NEW.id AND status <> 'Cancelada'), 0);
END;
