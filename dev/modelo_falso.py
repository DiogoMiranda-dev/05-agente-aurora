"""Modelo de linguagem de mentira, com roteiro, para verificar a API sem chamar o Gemini.

Ele NÃO decide nada de regra: só traduz frases do fluxo de teste em chamadas de tool,
como um modelo cooperativo faria. Serve para provar que as garantias valem no código
(confirmação, apartamento da sessão, persistência, concorrência) independentemente do modelo.
"""

from __future__ import annotations

import json
import re
from typing import AsyncGenerator

from google.adk.models.base_llm import BaseLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.genai import types

AREAS = {"salão": "salao-de-festas", "salao": "salao-de-festas", "churrasqueira": "churrasqueira", "quadra": "quadra"}


def _nome_agente(req: LlmRequest) -> str:
    si = req.config.system_instruction if req.config else ""
    texto = si if isinstance(si, str) else json.dumps(si, default=str)
    m = re.search(r"Você é o (agente_\w+)", texto)
    return m.group(1) if m else "aurora"


def _e_contexto(c) -> bool:
    """Após uma transferência, o ADK reescreve falas de outros agentes como 'For context:'."""
    textos = [p.text for p in c.parts or [] if p.text]
    return bool(textos) and textos[0].startswith("For context")


def _ultimo_texto_do_morador(req: LlmRequest) -> str:
    for c in reversed(req.contents):
        if c.role == "user" and not _e_contexto(c):
            for p in c.parts or []:
                if p.text:
                    return p.text
    return ""


def _resposta_de_tool_depois_do_texto(req: LlmRequest):
    """Há function_response de tool real (não transferência) depois da última fala do morador?"""
    achada = None
    for c in reversed(req.contents):
        if c.role == "user" and any(p.text for p in c.parts or []) and not _e_contexto(c):
            break
        for p in c.parts or []:
            if p.function_response and p.function_response.name != "transfer_to_agent":
                achada = achada or p.function_response
    return achada


def _dominio(baixa: str) -> str:
    if re.search(r"reserv|cancel", baixa):
        return "agente_reservas"
    if re.search(r"visitante|entrada|libera|autoriz", baixa):
        return "agente_visitantes"
    if re.search(r"funciona|piscina|regra|regulamento|silêncio|horário|horas", baixa):
        return "agente_regulamento"
    return "agente_reservas"


def _chamada(nome: str, args: dict) -> LlmResponse:
    return LlmResponse(content=types.Content(role="model", parts=[types.Part(function_call=types.FunctionCall(name=nome, args=args))]))


def _texto(t: str) -> LlmResponse:
    return LlmResponse(content=types.Content(role="model", parts=[types.Part(text=t)]))


class ModeloFalso(BaseLlm):
    model: str = "modelo-falso"

    @classmethod
    def supported_models(cls) -> list[str]:
        return ["modelo-falso"]

    async def generate_content_async(self, llm_request: LlmRequest, stream: bool = False) -> AsyncGenerator[LlmResponse, None]:
        agente = _nome_agente(llm_request)
        fala = _ultimo_texto_do_morador(llm_request)
        baixa = fala.lower()
        resp_tool = _resposta_de_tool_depois_do_texto(llm_request)

        if resp_tool is not None:
            r = resp_tool.response or {}
            if "error" in r:
                yield _texto("Ação não executada: " + str(r["error"]))
            elif r.get("status") == "indisponivel":
                yield _texto(r["mensagem"])
            elif r.get("status") == "nao_encontrada":
                yield _texto(r["mensagem"])
            elif r.get("trechos"):
                yield _texto("Conforme o regulamento: " + "\n".join(r["trechos"]))
            else:
                yield _texto("Resultado: " + json.dumps(r, ensure_ascii=False))
            return

        alvo = _dominio(baixa)
        if agente == "aurora" or agente != alvo:
            yield _chamada("transfer_to_agent", {"agent_name": alvo})
            return

        data = (re.search(r"\d{4}-\d{2}-\d{2}", fala) or [None])[0]
        area = next((v for k, v in AREAS.items() if k in baixa), None)
        if agente == "agente_reservas":
            if "cancel" in baixa:
                yield _chamada("cancelar_reserva", {"area": area, "data": data})
            elif "reserv" in baixa and data and "quais" not in baixa:
                yield _chamada("reservar_area", {"area": area, "data": data})
            else:
                yield _chamada("listar_minhas_reservas", {})
        elif agente == "agente_visitantes":
            m = re.search(r"(?:da|do) ([A-ZÀ-Ú]\w+ [A-ZÀ-Ú]\w+)", fala)
            if m and data:
                yield _chamada("autorizar_visitante", {"nome": m.group(1), "data": data})
            else:
                yield _chamada("listar_meus_visitantes", {})
        else:
            yield _chamada("consultar_regulamento", {"pergunta": fala})
