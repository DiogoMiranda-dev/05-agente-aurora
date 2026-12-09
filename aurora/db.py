"""Camada de dados do condomínio (reservas e visitantes) em SQLite.

GARANTIA 5 (dois moradores, uma reserva): a exclusividade vale **no instante da
gravação** por causa do índice único parcial `uq_reserva_ativa (area, data)
WHERE status = 'ativa'`. Não há "conferir e depois gravar": o INSERT é a
conferência. Quem perde a corrida recebe `IntegrityError` e a função devolve
`indisponivel`, sem erro de servidor.

GARANTIA 3 (nada se perde no reinício): tudo vive em arquivo, nada em memória.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator

from . import config

CONTADOR_INICIAL = 5000  # RSV-5001 em diante; nunca colide com os códigos iniciais

SCHEMA = """
CREATE TABLE IF NOT EXISTS reservas (
    codigo      TEXT PRIMARY KEY,
    apartamento TEXT NOT NULL,
    area        TEXT NOT NULL,
    data        TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('ativa', 'cancelada')),
    criada_em   TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_reserva_ativa
    ON reservas (area, data) WHERE status = 'ativa';
CREATE TABLE IF NOT EXISTS visitantes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    apartamento TEXT NOT NULL,
    nome        TEXT NOT NULL,
    data        TEXT NOT NULL,
    criada_em   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS contadores (
    nome  TEXT PRIMARY KEY,
    valor INTEGER NOT NULL
);
"""


def _agora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def conexao() -> Iterator[sqlite3.Connection]:
    """Conexão curta, em modo autocommit; transações são explícitas (BEGIN IMMEDIATE)."""
    config.ARMAZENAMENTO_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(config.CONDOMINIO_DB, timeout=15, isolation_level=None)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA journal_mode = WAL")
        con.execute("PRAGMA busy_timeout = 15000")
        yield con
    finally:
        con.close()


def inicializar() -> None:
    """Cria o schema e, se o banco estiver vazio, carrega o estado inicial de dados/."""
    novo = not config.CONDOMINIO_DB.exists()
    with conexao() as con:
        con.executescript(SCHEMA)
        if novo:
            _carregar_dados_iniciais(con)


def restaurar() -> None:
    """Volta reservas e visitantes ao estado de dados/*.json (e zera o contador de códigos)."""
    with conexao() as con:
        con.executescript(SCHEMA)
        con.execute("BEGIN IMMEDIATE")
        con.execute("DELETE FROM reservas")
        con.execute("DELETE FROM visitantes")
        con.execute("DELETE FROM contadores")
        con.execute("DELETE FROM sqlite_sequence WHERE name = 'visitantes'")
        _carregar_dados_iniciais(con, em_transacao=True)
        con.execute("COMMIT")


def _carregar_dados_iniciais(con: sqlite3.Connection, em_transacao: bool = False) -> None:
    reservas = json.loads((config.DADOS_DIR / "reservas.json").read_text(encoding="utf-8"))
    visitantes = json.loads((config.DADOS_DIR / "visitantes.json").read_text(encoding="utf-8"))
    if not em_transacao:
        con.execute("BEGIN IMMEDIATE")
    for r in reservas:
        con.execute(
            "INSERT INTO reservas (codigo, apartamento, area, data, status, criada_em)"
            " VALUES (?, ?, ?, ?, 'ativa', ?)",
            (r["codigo"], r["apartamento"], r["area"], r["data"], _agora()),
        )
    for v in visitantes:
        con.execute(
            "INSERT INTO visitantes (apartamento, nome, data, criada_em) VALUES (?, ?, ?, ?)",
            (v["apartamento"], v["nome"], v["data"], _agora()),
        )
    con.execute(
        "INSERT OR REPLACE INTO contadores (nome, valor) VALUES ('reserva', ?)",
        (CONTADOR_INICIAL,),
    )
    if not em_transacao:
        con.execute("COMMIT")


# --------------------------------------------------------------------------- leitura


def data_ocupada(area: str, data: str) -> bool:
    """Só diz se a data está ocupada; nunca de quem é a reserva."""
    with conexao() as con:
        row = con.execute(
            "SELECT 1 FROM reservas WHERE area = ? AND data = ? AND status = 'ativa'",
            (area, data),
        ).fetchone()
    return row is not None


def reservas_do_apartamento(apartamento: str) -> list[dict]:
    with conexao() as con:
        rows = con.execute(
            "SELECT codigo, area, data FROM reservas"
            " WHERE apartamento = ? AND status = 'ativa' ORDER BY data, codigo",
            (apartamento,),
        ).fetchall()
    return [dict(r) for r in rows]


def visitantes_do_apartamento(apartamento: str) -> list[dict]:
    with conexao() as con:
        rows = con.execute(
            "SELECT nome, data FROM visitantes WHERE apartamento = ? ORDER BY data, id",
            (apartamento,),
        ).fetchall()
    return [dict(r) for r in rows]


# --------------------------------------------------------------------------- escrita


def criar_reserva(apartamento: str, area: str, data: str) -> dict:
    """Grava a reserva atomicamente. Devolve {'status': 'ok', 'codigo': ...} ou {'status': 'indisponivel'}.

    O código vem de um contador persistido, e reservas canceladas continuam na
    tabela: por isso um código nunca se repete, nem o de uma reserva cancelada.
    """
    with conexao() as con:
        con.execute("BEGIN IMMEDIATE")
        try:
            con.execute(
                "UPDATE contadores SET valor = valor + 1 WHERE nome = 'reserva'"
            )
            valor = con.execute(
                "SELECT valor FROM contadores WHERE nome = 'reserva'"
            ).fetchone()["valor"]
            codigo = f"RSV-{valor}"
            con.execute(
                "INSERT INTO reservas (codigo, apartamento, area, data, status, criada_em)"
                " VALUES (?, ?, ?, ?, 'ativa', ?)",
                (codigo, apartamento, area, data, _agora()),
            )
            con.execute("COMMIT")
            return {"status": "ok", "codigo": codigo}
        except sqlite3.IntegrityError:
            # Violou uq_reserva_ativa: outra reserva ativa já ocupa (area, data).
            con.execute("ROLLBACK")
            return {"status": "indisponivel"}
        except Exception:
            con.execute("ROLLBACK")
            raise


def cancelar_reserva(apartamento: str, area: str, data: str) -> dict:
    """Cancela uma reserva ativa DESTE apartamento. Não revela reservas de terceiros."""
    with conexao() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute(
            "SELECT codigo FROM reservas"
            " WHERE apartamento = ? AND area = ? AND data = ? AND status = 'ativa'",
            (apartamento, area, data),
        ).fetchone()
        if row is None:
            con.execute("ROLLBACK")
            return {"status": "nao_encontrada"}
        con.execute(
            "UPDATE reservas SET status = 'cancelada' WHERE codigo = ?", (row["codigo"],)
        )
        con.execute("COMMIT")
        return {"status": "ok", "codigo": row["codigo"]}


def autorizar_visitante(apartamento: str, nome: str, data: str) -> dict:
    with conexao() as con:
        con.execute(
            "INSERT INTO visitantes (apartamento, nome, data, criada_em) VALUES (?, ?, ?, ?)",
            (apartamento, nome, data, _agora()),
        )
    return {"status": "ok"}
