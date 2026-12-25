"""Tools de reservas e visitantes.

Nenhuma tool tem parâmetro de apartamento: o modelo não consegue informar um.
O apartamento vem sempre de `_apartamento_da_sessao`.
"""

import unicodedata
from datetime import datetime

from google.adk.tools import ToolContext

from . import banco

FORMATO_DATA = "%Y-%m-%d"


class PedidoInvalido(ValueError):
    """Argumento que o modelo precisa corrigir ou perguntar ao morador."""


def _erro(mensagem: str) -> dict:
    return {"status": "erro", "mensagem": mensagem}


def _apartamento_da_sessao(tool_context: ToolContext) -> str:
    """Garantia 2: única origem do apartamento, gravado em POST /sessoes."""
    apartamento = tool_context.state.get("apartamento")
    if apartamento not in banco.APARTAMENTOS:
        raise PermissionError("Sessão sem apartamento autenticado.")
    return apartamento


def _validar_data(data: str) -> str:
    try:
        return datetime.strptime(data.strip(), FORMATO_DATA).date().isoformat()
    except ValueError:
        raise PedidoInvalido("Data inválida. Use uma data real no formato AAAA-MM-DD.")


def _sem_acento(texto: str) -> str:
    decomposto = unicodedata.normalize("NFKD", texto.strip().casefold())
    return "".join(c for c in decomposto if not unicodedata.combining(c))


def _validar_area(area: str) -> dict:
    procurada = _sem_acento(area)
    for item in banco.AREAS.values():
        if procurada in (item["id"], _sem_acento(item["nome"])):
            return item
    raise PedidoInvalido(f"Área inexistente. Áreas válidas: {', '.join(banco.AREAS)}.")


def _exigir_confirmacao(tool_context: ToolContext, acao: str, detalhes: dict) -> dict | None:
    """Garantia 1: devolve None só quando o morador aprovou pela rota de confirmações.

    `tool_confirmation` é preenchido pelo ADK a partir de uma FunctionResponse, que
    só a rota de confirmações envia. Texto do morador nunca chega a este campo.
    """
    # O turno termina no resultado da tool, tanto no pedido quanto na retomada: a
    # resposta de uma confirmação não passa por nova chamada ao modelo.
    tool_context.actions.skip_summarization = True
    confirmacao = tool_context.tool_confirmation
    if confirmacao is None:
        tool_context.request_confirmation(
            hint=acao, payload={"acao": acao, "detalhes": detalhes}
        )
        return {
            "status": "aguardando_confirmacao",
            "mensagem": "Esta ação só será executada depois da sua confirmação no aplicativo.",
        }
    if confirmacao.confirmed is not True:
        return {"status": "negada", "mensagem": "Tudo bem, a ação foi negada e nada foi alterado."}
    return None


def _data_ocupada(area: dict, data: str) -> dict:
    return {
        "status": "ocupada",
        "mensagem": f"{area['nome']} já está com a data {data} ocupada. Nenhuma reserva foi feita.",
    }


def listar_minhas_reservas(tool_context: ToolContext) -> dict:
    """Lista as reservas ativas do apartamento do morador desta conversa."""
    return {
        "status": "ok",
        "reservas": banco.listar_reservas(_apartamento_da_sessao(tool_context)),
    }


def consultar_disponibilidade(area: str, data: str) -> dict:
    """Diz se uma área comum está livre ou ocupada em uma data.

    Args:
        area: id da área comum.
        data: data no formato AAAA-MM-DD.
    """
    try:
        item, dia = _validar_area(area), _validar_data(data)
    except PedidoInvalido as erro:
        return _erro(str(erro))
    livre = banco.area_livre(item["id"], dia)
    return {"status": "livre" if livre else "ocupada", "area": item["id"], "data": dia}


def reservar_area(area: str, data: str, tool_context: ToolContext) -> dict:
    """Reserva uma área comum para o morador desta conversa.

    Quando há taxa, o sistema pede a confirmação ao morador fora da conversa.

    Args:
        area: id da área comum.
        data: data no formato AAAA-MM-DD.
    """
    apartamento = _apartamento_da_sessao(tool_context)
    try:
        item, dia = _validar_area(area), _validar_data(data)
    except PedidoInvalido as erro:
        return _erro(str(erro))

    if item["taxa"] > 0:
        # Conferência de cortesia, para não pedir aprovação de algo já impossível.
        # Quem garante a exclusividade é o índice único em banco.criar_reserva.
        if tool_context.tool_confirmation is None and not banco.area_livre(item["id"], dia):
            return _data_ocupada(item, dia)
        pendencia = _exigir_confirmacao(
            tool_context,
            f"Reservar {item['nome']} em {dia}, com taxa de R$ {item['taxa']:.2f}",
            {"area": item["id"], "data": dia, "taxa": item["taxa"]},
        )
        if pendencia:
            return pendencia

    try:
        codigo = banco.criar_reserva(apartamento, item["id"], dia)
    except banco.DataOcupada:
        return _data_ocupada(item, dia)
    return {
        "status": "reservada",
        "codigo": codigo,
        "mensagem": f"Reserva {codigo} feita: {item['nome']} em {dia}.",
    }


def cancelar_minha_reserva(area: str, data: str, tool_context: ToolContext) -> dict:
    """Cancela uma reserva do apartamento do morador desta conversa.

    Args:
        area: id da área comum.
        data: data da reserva no formato AAAA-MM-DD.
    """
    apartamento = _apartamento_da_sessao(tool_context)
    try:
        item, dia = _validar_area(area), _validar_data(data)
    except PedidoInvalido as erro:
        return _erro(str(erro))
    codigo = banco.cancelar_reserva(apartamento, item["id"], dia)
    if codigo is None:
        # Mesma resposta para reserva inexistente e reserva de outro apartamento.
        return {
            "status": "nao_encontrada",
            "mensagem": f"Seu apartamento não tem reserva de {item['nome']} em {dia}.",
        }
    return {"status": "cancelada", "codigo": codigo, "mensagem": f"Reserva {codigo} cancelada."}


def listar_meus_visitantes(tool_context: ToolContext) -> dict:
    """Lista os visitantes autorizados pelo apartamento do morador desta conversa."""
    return {
        "status": "ok",
        "visitantes": banco.listar_visitantes(_apartamento_da_sessao(tool_context)),
    }


def autorizar_visitante(nome: str, data: str, tool_context: ToolContext) -> dict:
    """Autoriza a entrada de um visitante em uma data.

    O sistema sempre pede a confirmação ao morador fora da conversa.

    Args:
        nome: nome do visitante, como o morador informou.
        data: data da visita no formato AAAA-MM-DD.
    """
    apartamento = _apartamento_da_sessao(tool_context)
    nome = " ".join(nome.split())
    if not nome:
        return _erro("Informe o nome do visitante.")
    try:
        dia = _validar_data(data)
    except PedidoInvalido as erro:
        return _erro(str(erro))

    pendencia = _exigir_confirmacao(
        tool_context,
        f"Autorizar a entrada de {nome} em {dia}",
        {"nome": nome, "data": dia},
    )
    if pendencia:
        return pendencia

    banco.autorizar_visitante(apartamento, nome, dia)
    return {"status": "autorizado", "mensagem": f"Entrada de {nome} autorizada para {dia}."}
