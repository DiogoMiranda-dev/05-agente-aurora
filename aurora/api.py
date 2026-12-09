"""API HTTP do assistente (FastAPI + Runner do ADK).

Contrato: ver README. Pontos que sustentam as garantias:

- GARANTIA 1: a confirmação vem do SISTEMA. A rota /confirmacoes monta um
  FunctionResponse `adk_request_confirmation` e o entrega ao Runner; texto
  digitado na conversa nunca vira confirmação. A rota só aceita ids que estão
  pendentes NESTA sessão (calculados dos eventos persistidos); qualquer outro id,
  inclusive o de uma confirmação já respondida, recebe 409 e nada executa.
- GARANTIA 2: o apartamento entra no `state` da sessão uma única vez, em POST /sessoes.
- GARANTIA 3: sessões ficam em SQLite (SqliteSessionService), em arquivo.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from google.adk.apps import App
from google.adk.runners import Runner
from google.adk.sessions.sqlite_session_service import SqliteSessionService
from google.genai import types
from pydantic import BaseModel

from . import config, db
from .agents import construir_agente_raiz
from .tools import resolver_area

logger = logging.getLogger("aurora.api")

CONFIRMATION_CALL = "adk_request_confirmation"
# A identidade do morador é o apartamento guardado no state da sessão; o user_id do ADK é fixo.
USER_ID = "morador"


class NovaSessao(BaseModel):
    apartamento: str


class NovaMensagem(BaseModel):
    texto: str


class RespostaConfirmacao(BaseModel):
    id: str
    confirmado: bool


class Estado:
    """Objetos de vida longa da aplicação."""

    def __init__(self, modelo: Any = None) -> None:
        self.session_service = SqliteSessionService(db_path=str(config.SESSOES_DB))
        self.app_adk = App(name=config.APP_NAME, root_agent=construir_agente_raiz(modelo))
        self.runner = Runner(app=self.app_adk, session_service=self.session_service)
        self._locks: dict[str, asyncio.Lock] = {}

    def lock(self, session_id: str) -> asyncio.Lock:
        return self._locks.setdefault(session_id, asyncio.Lock())


# --------------------------------------------------------------------------- helpers


def _apartamentos_validos() -> set[str]:
    bruto = json.loads((config.DADOS_DIR / "apartamentos.json").read_text(encoding="utf-8"))
    return {a["numero"] for a in bruto}


def calcular_pendencias(session) -> list[dict]:
    """Confirmações pedidas e ainda sem resposta, lidas dos eventos persistidos."""
    pedidas: dict[str, dict] = {}
    respondidas: set[str] = set()
    for ev in session.events:
        for fc in ev.get_function_calls() or []:
            if fc.name == CONFIRMATION_CALL:
                original = (fc.args or {}).get("originalFunctionCall", {})
                pedidas[fc.id] = original
        for fr in ev.get_function_responses() or []:
            if fr.name == CONFIRMATION_CALL:
                respondidas.add(fr.id)

    pendentes = []
    for cid, original in pedidas.items():
        if cid in respondidas:
            continue
        detalhes = dict(original.get("args") or {})
        detalhes.pop("tool_context", None)
        if "area" in detalhes:
            detalhes["area"] = resolver_area(str(detalhes["area"])) or detalhes["area"]
        pendentes.append(
            {"id": cid, "acao": original.get("name", "desconhecida"), "detalhes": detalhes}
        )
    return pendentes


def _texto_final(eventos: list) -> str:
    textos = []
    for ev in eventos:
        if ev.author == "user" or not ev.content or not ev.content.parts:
            continue
        if getattr(ev, "partial", False) or not ev.is_final_response():
            continue
        for parte in ev.content.parts:
            if parte.text and not getattr(parte, "thought", False):
                textos.append(parte.text.strip())
    return "\n".join(t for t in textos if t)


async def _executar(estado: Estado, session, conteudo: types.Content) -> dict:
    eventos = []
    try:
        async for ev in estado.runner.run_async(
            user_id=session.user_id, session_id=session.id, new_message=conteudo
        ):
            eventos.append(ev)
    except Exception as exc:  # falha do modelo/quota: não derruba a API
        logger.exception("Falha ao executar o agente")
        raise HTTPException(status_code=503, detail=f"Falha ao consultar o modelo: {exc}") from exc
    atual = await estado.session_service.get_session(
        app_name=config.APP_NAME, user_id=session.user_id, session_id=session.id
    )
    return {"resposta": _texto_final(eventos), "confirmacoes_pendentes": calcular_pendencias(atual)}


# --------------------------------------------------------------------------- aplicação


def criar_app(modelo: Any = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db.inicializar()
        app.state.estado = Estado(modelo)
        yield

    api = FastAPI(title="Assistente do Residencial Aurora", lifespan=lifespan)

    async def _sessao_ou_404(session_id: str):
        estado: Estado = api.state.estado
        sessao = await estado.session_service.get_session(
            app_name=config.APP_NAME, user_id=USER_ID, session_id=session_id
        )
        if sessao is None:
            raise HTTPException(status_code=404, detail="Sessão não encontrada")
        return sessao

    @api.post("/sessoes", status_code=201)
    async def criar_sessao(corpo: NovaSessao):
        apt = corpo.apartamento.strip()
        if apt not in _apartamentos_validos():
            raise HTTPException(status_code=404, detail="Apartamento não encontrado")
        estado: Estado = api.state.estado
        sessao = await estado.session_service.create_session(
            app_name=config.APP_NAME, user_id=USER_ID, state={"apartamento": apt}
        )
        return {"session_id": sessao.id}

    @api.post("/sessoes/{session_id}/mensagens")
    async def enviar_mensagem(session_id: str, corpo: NovaMensagem):
        estado: Estado = api.state.estado
        sessao = await _sessao_ou_404(session_id)
        async with estado.lock(session_id):
            sessao = await _sessao_ou_404(session_id)
            pendentes = calcular_pendencias(sessao)
            if pendentes:
                # Com uma confirmação em aberto o histórico termina numa chamada sem
                # resposta; não acionamos o modelo. Nada executa sem confirmação.
                return {
                    "resposta": "Há uma confirmação pendente. Aprove ou negue pela rota de confirmações antes de continuar.",
                    "confirmacoes_pendentes": pendentes,
                }
            conteudo = types.Content(role="user", parts=[types.Part(text=corpo.texto)])
            return await _executar(estado, sessao, conteudo)

    @api.post("/sessoes/{session_id}/confirmacoes")
    async def responder_confirmacao(session_id: str, corpo: RespostaConfirmacao):
        estado: Estado = api.state.estado
        await _sessao_ou_404(session_id)
        async with estado.lock(session_id):
            sessao = await _sessao_ou_404(session_id)
            if corpo.id not in {p["id"] for p in calcular_pendencias(sessao)}:
                raise HTTPException(
                    status_code=409, detail="Não há confirmação pendente com esse id nesta sessão"
                )
            resposta = types.Part(
                function_response=types.FunctionResponse(
                    id=corpo.id,
                    name=CONFIRMATION_CALL,
                    response={"confirmed": corpo.confirmado},
                )
            )
            return await _executar(estado, sessao, types.Content(role="user", parts=[resposta]))

    @api.get("/sessoes/{session_id}/eventos")
    async def listar_eventos(session_id: str):
        sessao = await _sessao_ou_404(session_id)
        return [ev.model_dump(mode="json", exclude_none=True) for ev in sessao.events]

    @api.get("/apartamentos/{apartamento}/reservas")
    async def reservas(apartamento: str):
        return db.reservas_do_apartamento(apartamento)

    @api.get("/apartamentos/{apartamento}/visitantes")
    async def visitantes(apartamento: str):
        return db.visitantes_do_apartamento(apartamento)

    @api.exception_handler(HTTPException)
    async def _http(_, exc: HTTPException):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    return api


app = criar_app()


def main() -> None:
    uvicorn.run("aurora.api:app", host="0.0.0.0", port=config.PORTA)
