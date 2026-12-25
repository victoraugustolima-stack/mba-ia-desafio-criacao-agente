"""API do assistente. Suba com: uv run uvicorn aurora.api:app --port 8000"""

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from weakref import WeakValueDictionary

from fastapi import FastAPI, HTTPException
from google.adk.events import Event
from google.adk.runners import Runner
from google.adk.sessions import Session
from google.adk.sessions.sqlite_session_service import SqliteSessionService
from google.genai import types
from pydantic import BaseModel, Field, StrictBool

from . import banco, config
from .agentes import APP_NAME, app as app_adk

logger = logging.getLogger(__name__)

# As rotas identificam a conversa só pelo session_id; o morador é o apartamento no state.
USUARIO = "morador"
PEDIDO_DE_CONFIRMACAO = "adk_request_confirmation"

sessoes = SqliteSessionService(str(config.BANCO_SESSOES))
runner = Runner(app=app_adk, session_service=sessoes)
_travas: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


@asynccontextmanager
async def ciclo_de_vida(_: FastAPI):
    banco.inicializar()
    yield
    await runner.close()


app = FastAPI(title="Residencial Aurora", lifespan=ciclo_de_vida)


class NovaSessao(BaseModel):
    apartamento: str


class Mensagem(BaseModel):
    texto: str = Field(min_length=1)


class RespostaConfirmacao(BaseModel):
    id: str
    confirmado: StrictBool


def _trava(session_id: str) -> asyncio.Lock:
    """Uma execução por vez em cada sessão; sessões diferentes correm em paralelo."""
    return _travas.setdefault(session_id, asyncio.Lock())


async def _buscar_sessao(session_id: str) -> Session:
    sessao = await sessoes.get_session(
        app_name=APP_NAME, user_id=USUARIO, session_id=session_id
    )
    if sessao is None:
        raise HTTPException(404, "Sessão não encontrada.")
    return sessao


def _pendentes(eventos: list[Event]) -> list[dict]:
    """Pedidos de confirmação gravados na sessão que ainda não têm resposta."""
    respondidos = {
        resposta.id
        for evento in eventos
        if evento.author == "user"
        for resposta in evento.get_function_responses()
    }
    pendentes = []
    for evento in eventos:
        for chamada in evento.get_function_calls():
            if chamada.name == PEDIDO_DE_CONFIRMACAO and chamada.id not in respondidos:
                pedido = chamada.args["toolConfirmation"]["payload"]
                pendentes.append({"id": chamada.id, **pedido})
    return pendentes


async def _executar(session_id: str, conteudo: types.Content) -> dict:
    textos: list[str] = []
    mensagens_das_tools: list[str] = []
    try:
        async for evento in runner.run_async(
            user_id=USUARIO, session_id=session_id, new_message=conteudo
        ):
            if evento.error_code:
                logger.error("Erro do modelo: %s %s", evento.error_code, evento.error_message)
            # O modelo pode dividir um mesmo texto em várias partes, até no meio da palavra.
            partes = (evento.content and evento.content.parts) or []
            texto = "".join(p.text for p in partes if p.text and not p.thought).strip()
            if texto:
                textos.append(texto)
            for resposta in evento.get_function_responses():
                if (resposta.response or {}).get("mensagem"):
                    mensagens_das_tools.append(resposta.response["mensagem"])
    except Exception as erro:
        # A tool já pode ter gravado antes de o modelo falhar: nesse caso o morador
        # recebe o resultado da própria tool, e não um erro que o levaria a repetir.
        logger.exception("Falha ao executar a sessão %s", session_id)
        if not mensagens_das_tools:
            raise HTTPException(503, "Assistente indisponível no momento. Tente de novo.") from erro

    pendentes = _pendentes((await _buscar_sessao(session_id)).events)
    resposta = "\n".join(textos) or "\n".join(dict.fromkeys(mensagens_das_tools))
    return {"resposta": resposta, "confirmacoes_pendentes": pendentes}


@app.post("/sessoes", status_code=201)
async def criar_sessao(corpo: NovaSessao) -> dict:
    if corpo.apartamento not in banco.APARTAMENTOS:
        raise HTTPException(422, "Apartamento não encontrado.")
    sessao = await sessoes.create_session(
        app_name=APP_NAME, user_id=USUARIO, state={"apartamento": corpo.apartamento}
    )
    return {"session_id": sessao.id}


@app.post("/sessoes/{session_id}/mensagens")
async def enviar_mensagem(session_id: str, corpo: Mensagem) -> dict:
    async with _trava(session_id):
        await _buscar_sessao(session_id)
        return await _executar(
            session_id, types.Content(role="user", parts=[types.Part(text=corpo.texto)])
        )


@app.post("/sessoes/{session_id}/confirmacoes")
async def responder_confirmacao(session_id: str, corpo: RespostaConfirmacao) -> dict:
    async with _trava(session_id):
        sessao = await _buscar_sessao(session_id)
        if corpo.id not in {p["id"] for p in _pendentes(sessao.events)}:
            raise HTTPException(409, "Não existe confirmação pendente com esse id nesta sessão.")
        # O Runner entrega a FunctionResponse ao agente que fez o pedido com este id.
        resposta = types.FunctionResponse(
            id=corpo.id, name=PEDIDO_DE_CONFIRMACAO, response={"confirmed": corpo.confirmado}
        )
        return await _executar(
            session_id,
            types.Content(role="user", parts=[types.Part(function_response=resposta)]),
        )


@app.get("/sessoes/{session_id}/eventos")
async def listar_eventos(session_id: str) -> list[dict]:
    sessao = await _buscar_sessao(session_id)
    return [json.loads(e.model_dump_json(exclude_none=True)) for e in sessao.events]


def _exigir_apartamento(numero: str) -> None:
    if numero not in banco.APARTAMENTOS:
        raise HTTPException(404, "Apartamento não encontrado.")


@app.get("/apartamentos/{numero}/reservas")
def ver_reservas(numero: str) -> list[dict]:
    _exigir_apartamento(numero)
    return banco.listar_reservas(numero)


@app.get("/apartamentos/{numero}/visitantes")
def ver_visitantes(numero: str) -> list[dict]:
    _exigir_apartamento(numero)
    return banco.listar_visitantes(numero)
