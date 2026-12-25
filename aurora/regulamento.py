"""Leitura do regulamento por capítulo."""

import re

from . import config


def _separar_capitulos() -> dict[int, tuple[str, str]]:
    texto = (config.DADOS / "regulamento.md").read_text(encoding="utf-8")
    blocos = re.split(r"^## ", texto, flags=re.MULTILINE)[1:]
    return {
        numero: (bloco.partition("\n")[0].strip(), bloco.strip())
        for numero, bloco in enumerate(blocos, start=1)
    }


CAPITULOS = _separar_capitulos()

# Só os títulos: é o que o especialista usa para escolher o capítulo.
INDICE = "\n".join(f"{n}. {titulo}" for n, (titulo, _) in CAPITULOS.items())


def consultar_capitulo(numero: int) -> dict:
    """Lê um capítulo do regulamento interno.

    Args:
        numero: número do capítulo no índice, em algarismos arábicos.
    """
    if numero not in CAPITULOS:
        return {"status": "erro", "mensagem": "Capítulo inexistente. Use o índice."}
    return {"status": "ok", "texto": CAPITULOS[numero][1]}
