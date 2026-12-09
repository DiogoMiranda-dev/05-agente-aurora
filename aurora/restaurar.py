"""Restaura reservas e visitantes ao estado de dados/*.json e apaga as sessões.

Uso: uv run python -m aurora.restaurar   (com a API parada)

Decisão: as sessões também são apagadas, porque conversas antigas citariam reservas
que deixaram de existir.
"""

from . import config, db


def main() -> None:
    for arquivo in config.ARMAZENAMENTO_DIR.glob("sessoes.db*"):
        arquivo.unlink(missing_ok=True)
    for arquivo in config.ARMAZENAMENTO_DIR.glob("condominio.db-*"):
        arquivo.unlink(missing_ok=True)
    db.restaurar()
    print("Dados restaurados ao estado inicial (reservas, visitantes e sessões).")


if __name__ == "__main__":
    main()
