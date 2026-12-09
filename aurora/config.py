"""Configuração central: caminhos, nomes e variáveis de ambiente."""

import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent
load_dotenv(RAIZ / ".env")

DADOS_DIR = RAIZ / "dados"
ARMAZENAMENTO_DIR = Path(os.getenv("AURORA_ARMAZENAMENTO", RAIZ / "armazenamento"))

# Banco de domínio (reservas e visitantes) e banco de sessões do ADK ficam em
# arquivos SQLite separados: o primeiro é a fonte da verdade do condomínio, o
# segundo guarda conversas e eventos.
CONDOMINIO_DB = ARMAZENAMENTO_DIR / "condominio.db"
SESSOES_DB = ARMAZENAMENTO_DIR / "sessoes.db"

APP_NAME = "aurora"
MODELO = os.getenv("AURORA_MODELO") or "gemini-2.5-flash"
PORTA = int(os.getenv("PORT", "8000"))
