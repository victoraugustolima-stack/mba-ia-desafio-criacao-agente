"""Caminhos e variáveis de ambiente."""

import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent
load_dotenv(RAIZ / ".env")

DADOS = RAIZ / "dados"
VAR = RAIZ / "var"
VAR.mkdir(exist_ok=True)

BANCO_CONDOMINIO = VAR / "condominio.db"
BANCO_SESSOES = VAR / "sessoes.db"

# Opcional: a variável vazia no .env equivale a não definida.
MODELO = os.getenv("AURORA_MODELO") or "gemini-3.5-flash-lite"
