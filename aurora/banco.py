"""Dados do condomínio em SQLite.

Toda função que lê ou altera dados de um morador recebe o apartamento e filtra
por ele no próprio SQL. As funções não conhecem o modelo nem a conversa.
"""

import json
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

from . import config

ESQUEMA = """
CREATE TABLE IF NOT EXISTS reservas (
    codigo       TEXT PRIMARY KEY,
    apartamento  TEXT NOT NULL,
    area         TEXT NOT NULL,
    data         TEXT NOT NULL,
    cancelada_em TEXT
);

-- Garantia 5: no máximo uma reserva ativa por área e data, no instante do INSERT.
CREATE UNIQUE INDEX IF NOT EXISTS uma_reserva_ativa_por_area_e_data
    ON reservas (area, data) WHERE cancelada_em IS NULL;

CREATE TABLE IF NOT EXISTS visitantes (
    id          INTEGER PRIMARY KEY,
    apartamento TEXT NOT NULL,
    nome        TEXT NOT NULL,
    data        TEXT NOT NULL,
    UNIQUE (apartamento, nome, data)
);
"""


class DataOcupada(Exception):
    """Já existe reserva ativa para a área na data."""


def _ler_json(nome: str) -> list[dict]:
    return json.loads((config.DADOS / nome).read_text(encoding="utf-8"))


APARTAMENTOS = {a["numero"] for a in _ler_json("apartamentos.json")}
AREAS = {a["id"]: a for a in _ler_json("areas.json")}


@contextmanager
def _conexao() -> Iterator[sqlite3.Connection]:
    """Abre uma conexão com transação: commit no sucesso, rollback no erro."""
    con = sqlite3.connect(config.BANCO_CONDOMINIO, timeout=15)
    con.row_factory = sqlite3.Row
    try:
        with con:
            yield con
    finally:
        con.close()


def _carregar_dados_iniciais(con: sqlite3.Connection) -> None:
    con.execute("DELETE FROM reservas")
    con.execute("DELETE FROM visitantes")
    con.executemany(
        "INSERT INTO reservas (codigo, apartamento, area, data)"
        " VALUES (:codigo, :apartamento, :area, :data)",
        _ler_json("reservas.json"),
    )
    con.executemany(
        "INSERT INTO visitantes (apartamento, nome, data)"
        " VALUES (:apartamento, :nome, :data)",
        _ler_json("visitantes.json"),
    )
    con.execute("PRAGMA user_version = 1")


def inicializar() -> None:
    """Cria as tabelas e, só na primeira vez, carrega os dados iniciais."""
    with _conexao() as con:
        con.executescript(ESQUEMA)
        con.execute("BEGIN IMMEDIATE")
        if con.execute("PRAGMA user_version").fetchone()[0] == 0:
            _carregar_dados_iniciais(con)


def restaurar() -> None:
    """Volta reservas e visitantes ao estado dos arquivos de dados/."""
    with _conexao() as con:
        con.executescript(ESQUEMA)
        con.execute("BEGIN IMMEDIATE")
        _carregar_dados_iniciais(con)


def listar_reservas(apartamento: str) -> list[dict]:
    with _conexao() as con:
        linhas = con.execute(
            "SELECT codigo, area, data FROM reservas"
            " WHERE apartamento = ? AND cancelada_em IS NULL ORDER BY data, area",
            (apartamento,),
        )
        return [dict(linha) for linha in linhas]


def area_livre(area: str, data: str) -> bool:
    """Diz só se está livre: de quem é a reserva nunca sai desta função."""
    with _conexao() as con:
        ocupada = con.execute(
            "SELECT 1 FROM reservas WHERE area = ? AND data = ? AND cancelada_em IS NULL",
            (area, data),
        ).fetchone()
        return ocupada is None


def criar_reserva(apartamento: str, area: str, data: str) -> str:
    """Grava a reserva e devolve o código, ou levanta DataOcupada.

    Quem decide a disputa é o índice único, no INSERT. Reservas canceladas
    continuam na tabela, então a chave primária impede reaproveitar um código.
    """
    while True:
        codigo = f"RSV-{secrets.token_hex(4).upper()}"
        try:
            with _conexao() as con:
                con.execute(
                    "INSERT INTO reservas (codigo, apartamento, area, data)"
                    " VALUES (?, ?, ?, ?)",
                    (codigo, apartamento, area, data),
                )
            return codigo
        except sqlite3.IntegrityError as erro:
            if erro.sqlite_errorcode == sqlite3.SQLITE_CONSTRAINT_PRIMARYKEY:
                continue  # código repetido: sorteia outro
            raise DataOcupada from erro


def cancelar_reserva(apartamento: str, area: str, data: str) -> str | None:
    """Cancela a reserva se ela for do apartamento; devolve o código ou None."""
    with _conexao() as con:
        linha = con.execute(
            "UPDATE reservas SET cancelada_em = datetime('now')"
            " WHERE apartamento = ? AND area = ? AND data = ? AND cancelada_em IS NULL"
            " RETURNING codigo",
            (apartamento, area, data),
        ).fetchone()
        return linha["codigo"] if linha else None


def listar_visitantes(apartamento: str) -> list[dict]:
    with _conexao() as con:
        linhas = con.execute(
            "SELECT nome, data FROM visitantes WHERE apartamento = ? ORDER BY data, nome",
            (apartamento,),
        )
        return [dict(linha) for linha in linhas]


def autorizar_visitante(apartamento: str, nome: str, data: str) -> None:
    """Grava a autorização; repetir a mesma autorização não duplica o registro."""
    with _conexao() as con:
        con.execute(
            "INSERT INTO visitantes (apartamento, nome, data) VALUES (?, ?, ?)"
            " ON CONFLICT DO NOTHING",
            (apartamento, nome, data),
        )
