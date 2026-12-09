"""App da API com o modelo falso (somente para verificação local, sem chave)."""

from aurora.api import criar_app
from dev.modelo_falso import ModeloFalso

app = criar_app(ModeloFalso())
