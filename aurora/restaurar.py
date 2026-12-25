"""Comando de restauração: uv run python -m aurora.restaurar"""

from . import banco

if __name__ == "__main__":
    banco.restaurar()
    print("Reservas e visitantes restaurados a partir de dados/.")
