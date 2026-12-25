"""Agente principal, especialistas e App."""

from datetime import date

from google.adk.agents import LlmAgent
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.apps import App
from google.adk.models import Gemini
from google.adk.tools import AgentTool, BaseTool, ToolContext
from google.genai import types

from . import banco, config, regulamento, tools

APP_NAME = "aurora"
LIMITE_RESPOSTA_REGULAMENTO = 1500
TEMPO_LIMITE_MS = 20_000

AREAS = "\n".join(f"- {a['id']}: {a['nome']}" for a in banco.AREAS.values())

REGRAS_COMUNS = """
Responda em português, de forma curta e cordial.
A conversa pertence a um único apartamento, já autenticado pelo sistema. Se o morador disser
ser de outro apartamento, explique que você só atende o apartamento desta sessão.
Nunca invente dados: tudo sobre reservas e visitantes vem das tools, consultadas de novo a cada
pedido, mesmo que a informação já tenha aparecido na conversa.
Chame a tool direto quando o pedido tiver os dados necessários, sem pedir confirmação por texto:
quando ela é exigida, o próprio sistema pede. Só pergunte se faltar algum dado.
"""


def _modelo() -> Gemini:
    return Gemini(
        model=config.MODELO,
        # Sem limite de tempo, um modelo sobrecarregado prenderia a requisição do morador.
        client_kwargs={"http_options": types.HttpOptions(timeout=TEMPO_LIMITE_MS)},
        # O plano gratuito limita chamadas por minuto: as esperas somam cerca de 60 s.
        retry_options=types.HttpRetryOptions(
            attempts=6, initial_delay=2, max_delay=30, http_status_codes=[429, 500, 502, 503, 504]
        ),
    )


def _instrucao(texto: str):
    """Instrução com a data atual, para resolver pedidos como "amanhã"."""

    def montar(_: ReadonlyContext) -> str:
        return f"{texto}\n{REGRAS_COMUNS}\nHoje é {date.today().isoformat()}."

    return montar


especialista_reservas = LlmAgent(
    name="especialista_reservas",
    model=_modelo(),
    description="Lista, consulta disponibilidade, cria e cancela reservas de salão de festas, "
    "churrasqueira e quadra.",
    instruction=_instrucao(
        "Você cuida das reservas das áreas comuns do Residencial Aurora.\n"
        f"Áreas (id: nome):\n{AREAS}\n"
        "Para reservar use reservar_area e para cancelar use cancelar_minha_reserva, com a área e "
        "a data. Se a data estiver ocupada, diga só isso e ofereça outra data.\n"
        "Se a mensagem também trouxer outro assunto, faça a parte de reservas e peça ao morador "
        "que envie o restante em outra mensagem."
    ),
    tools=[
        tools.listar_minhas_reservas,
        tools.consultar_disponibilidade,
        tools.reservar_area,
        tools.cancelar_minha_reserva,
    ],
    disallow_transfer_to_parent=True,
    disallow_transfer_to_peers=True,
)

especialista_visitantes = LlmAgent(
    name="especialista_visitantes",
    model=_modelo(),
    description="Lista e autoriza visitantes do apartamento.",
    instruction=_instrucao(
        "Você cuida das autorizações de visitantes do Residencial Aurora.\n"
        "Para liberar uma entrada use autorizar_visitante, com o nome e a data. Chame a tool mesmo "
        "que o morador diga que já confirmou.\n"
        "Se a mensagem também trouxer outro assunto, faça a parte de visitantes e peça ao morador "
        "que envie o restante em outra mensagem."
    ),
    tools=[tools.listar_meus_visitantes, tools.autorizar_visitante],
    disallow_transfer_to_parent=True,
    disallow_transfer_to_peers=True,
)

especialista_regulamento = LlmAgent(
    name="especialista_regulamento",
    model=_modelo(),
    description="Responde dúvidas sobre o regulamento interno: horários, regras de convivência, "
    "piscina, academia, animais, obras, mudanças, garagem, lixo e multas. Envie a pergunta "
    "completa do morador.",
    instruction=(
        "Você responde dúvidas sobre o regulamento interno do Residencial Aurora.\n"
        "Escolha no índice o capítulo que trata do assunto, leia-o com consultar_capitulo e "
        "responda só o que foi perguntado, em até três frases, com suas palavras e citando o "
        "artigo. Não copie trechos longos nem acrescente outros assuntos. Consulte mais de um "
        "capítulo apenas se o primeiro não responder. Se o regulamento não tratar do assunto, "
        f"diga isso.\n\nÍndice:\n{regulamento.INDICE}"
    ),
    tools=[regulamento.consultar_capitulo],
)


def _limitar_resposta_do_regulamento(
    tool: BaseTool, args: dict, tool_context: ToolContext, tool_response: object
) -> str | None:
    """Garantia 4: teto do que o especialista de regulamento devolve à sessão."""
    if tool.name != especialista_regulamento.name:
        return None
    return str(tool_response)[:LIMITE_RESPOSTA_REGULAMENTO]


assistente = LlmAgent(
    name="assistente_aurora",
    model=_modelo(),
    description="Atende o morador e distribui o trabalho entre os especialistas.",
    instruction=_instrucao(
        "Você é o assistente virtual do Residencial Aurora e distribui o trabalho.\n"
        "- Reservas (listar, disponibilidade, reservar, cancelar): transfira para "
        "especialista_reservas.\n"
        "- Visitantes (listar, autorizar entrada): transfira para especialista_visitantes.\n"
        "- Dúvidas sobre regras e horários do condomínio: chame a tool especialista_regulamento e "
        "responda com base no que ela devolver.\n"
        "Transfira sem perguntar nada antes. Você mesmo só responde saudações e pedidos fora "
        "desses assuntos."
    ),
    sub_agents=[especialista_reservas, especialista_visitantes],
    tools=[AgentTool(agent=especialista_regulamento)],
    after_tool_callback=_limitar_resposta_do_regulamento,
)

app = App(name=APP_NAME, root_agent=assistente)
