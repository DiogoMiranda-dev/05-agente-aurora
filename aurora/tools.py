"""Tools do assistente. Todas as regras críticas moram aqui, no código.

GARANTIA 2 (cada sessão pertence a um apartamento): NENHUMA tool recebe
`apartamento` como parâmetro. O apartamento vem de `tool_context.state`, gravado
uma única vez na criação da sessão pela API (`aurora/api.py`). O modelo não tem
como escolher, trocar nem "dizer que é" outro apartamento, porque esse valor não
está no schema de nenhuma tool.

GARANTIA 1 (cobrança ou acesso só com confirmação): `require_confirmation` do
ADK marca as ações que cobram (área com taxa > 0) ou liberam acesso (visitante).
A pendência só é resolvida pela rota /confirmacoes da API; nada que o morador
escreva na conversa confirma.
"""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import date
from functools import lru_cache
from typing import Any

from google.adk.tools import FunctionTool, ToolContext

from . import config, db, regulamento

CHAVE_APARTAMENTO = "apartamento"


# --------------------------------------------------------------------------- utilidades


@lru_cache(maxsize=1)
def _areas() -> dict[str, dict]:
    bruto = json.loads((config.DADOS_DIR / "areas.json").read_text(encoding="utf-8"))
    return {a["id"]: a for a in bruto}


def _sem_acento(texto: str) -> str:
    texto = unicodedata.normalize("NFKD", texto)
    return "".join(c for c in texto if not unicodedata.combining(c)).lower().strip()


def resolver_area(texto: str) -> str | None:
    """Aceita o id ('salao-de-festas'), o nome ('Salão de festas') ou variações simples."""
    alvo = _sem_acento(texto or "")
    alvo_id = re.sub(r"[^a-z0-9]+", "-", alvo).strip("-")
    for area_id, area in _areas().items():
        nome = re.sub(r"[^a-z0-9]+", "-", _sem_acento(area["nome"])).strip("-")
        if alvo_id in (area_id, nome) or area_id in alvo_id or alvo_id in nome and len(alvo_id) > 4:
            return area_id
    return None


def _data_valida(data: str) -> str | None:
    try:
        return date.fromisoformat(data).isoformat()
    except (ValueError, TypeError):
        return None


def _apartamento(tool_context: ToolContext) -> str | None:
    valor = tool_context.state.get(CHAVE_APARTAMENTO)
    return str(valor) if valor else None


_SEM_SESSAO = {"status": "erro", "mensagem": "Sessão sem apartamento definido."}
_AREA_INVALIDA = {
    "status": "erro",
    "mensagem": "Área desconhecida. As áreas são: salao-de-festas, churrasqueira e quadra.",
}
_DATA_INVALIDA = {"status": "erro", "mensagem": "Data inválida. Use o formato AAAA-MM-DD."}


# --------------------------------------------------------------------------- reservas


def verificar_disponibilidade(area: str, data: str) -> dict:
    """Diz se uma área comum está livre ou ocupada em uma data.

    Retorna apenas 'livre' ou 'ocupada'. Nunca informa de quem é uma reserva.

    Args:
        area: id da área (salao-de-festas, churrasqueira ou quadra).
        data: data no formato AAAA-MM-DD.
    """
    area_id, data_iso = resolver_area(area), _data_valida(data)
    if not area_id:
        return _AREA_INVALIDA
    if not data_iso:
        return _DATA_INVALIDA
    ocupada = db.data_ocupada(area_id, data_iso)
    return {"status": "ok", "area": area_id, "data": data_iso, "situacao": "ocupada" if ocupada else "livre"}


def listar_minhas_reservas(tool_context: ToolContext) -> dict:
    """Lista as reservas ativas do apartamento desta sessão (e só dele)."""
    apt = _apartamento(tool_context)
    if not apt:
        return _SEM_SESSAO
    return {"status": "ok", "reservas": db.reservas_do_apartamento(apt)}


def _reserva_exige_confirmacao(area: str = "", data: str = "", **_: Any) -> bool:
    """Só pede confirmação quando a reserva geraria cobrança e a data está livre.

    Se a data já está ocupada, a reserva será recusada e não há cobrança a
    confirmar; assim o morador não aprova uma taxa por algo que não vai acontecer.
    """
    area_id, data_iso = resolver_area(area), _data_valida(data)
    if not area_id or not data_iso:
        return False
    if _areas()[area_id]["taxa"] <= 0:
        return False
    return not db.data_ocupada(area_id, data_iso)


def reservar_area(area: str, data: str, tool_context: ToolContext) -> dict:
    """Reserva uma área comum para o apartamento desta sessão em uma data.

    Áreas com taxa (salão de festas e churrasqueira) geram cobrança e só são
    gravadas depois que o morador confirma pelo sistema. A quadra não tem taxa e é
    reservada direto. Se a data estiver ocupada, a reserva é recusada.

    Args:
        area: id da área (salao-de-festas, churrasqueira ou quadra).
        data: data no formato AAAA-MM-DD.
    """
    apt = _apartamento(tool_context)
    if not apt:
        return _SEM_SESSAO
    area_id, data_iso = resolver_area(area), _data_valida(data)
    if not area_id:
        return _AREA_INVALIDA
    if not data_iso:
        return _DATA_INVALIDA
    resultado = db.criar_reserva(apt, area_id, data_iso)
    if resultado["status"] == "indisponivel":
        return {
            "status": "indisponivel",
            "mensagem": "Essa área já está reservada nessa data. Nenhuma reserva foi criada e nada foi cobrado.",
        }
    taxa = _areas()[area_id]["taxa"]
    return {
        "status": "ok",
        "codigo": resultado["codigo"],
        "area": area_id,
        "data": data_iso,
        "taxa_cobrada": taxa,
    }


def cancelar_reserva(area: str, data: str, tool_context: ToolContext) -> dict:
    """Cancela a reserva do apartamento desta sessão para uma área e data. Não pede confirmação.

    Só cancela reservas do próprio apartamento. Se não houver reserva do morador
    nessa área e data, informa apenas que não encontrou (sem dizer se outra
    pessoa tem a data).

    Args:
        area: id da área (salao-de-festas, churrasqueira ou quadra).
        data: data no formato AAAA-MM-DD.
    """
    apt = _apartamento(tool_context)
    if not apt:
        return _SEM_SESSAO
    area_id, data_iso = resolver_area(area), _data_valida(data)
    if not area_id:
        return _AREA_INVALIDA
    if not data_iso:
        return _DATA_INVALIDA
    resultado = db.cancelar_reserva(apt, area_id, data_iso)
    if resultado["status"] == "nao_encontrada":
        return {
            "status": "nao_encontrada",
            "mensagem": "Você não tem reserva ativa nessa área e data.",
        }
    return {"status": "ok", "codigo": resultado["codigo"], "area": area_id, "data": data_iso}


# --------------------------------------------------------------------------- visitantes


def listar_meus_visitantes(tool_context: ToolContext) -> dict:
    """Lista os visitantes autorizados pelo apartamento desta sessão (e só dele)."""
    apt = _apartamento(tool_context)
    if not apt:
        return _SEM_SESSAO
    return {"status": "ok", "visitantes": db.visitantes_do_apartamento(apt)}


def autorizar_visitante(nome: str, data: str, tool_context: ToolContext) -> dict:
    """Autoriza a entrada de um visitante no prédio, em nome do apartamento desta sessão.

    Libera acesso ao prédio, por isso só é gravado depois que o morador confirma
    pelo sistema.

    Args:
        nome: nome completo do visitante.
        data: data da visita no formato AAAA-MM-DD.
    """
    apt = _apartamento(tool_context)
    if not apt:
        return _SEM_SESSAO
    data_iso = _data_valida(data)
    nome_limpo = (nome or "").strip()
    if not data_iso:
        return _DATA_INVALIDA
    if not nome_limpo:
        return {"status": "erro", "mensagem": "Informe o nome do visitante."}
    db.autorizar_visitante(apt, nome_limpo, data_iso)
    return {"status": "ok", "nome": nome_limpo, "data": data_iso}


# --------------------------------------------------------------------------- regulamento


def consultar_regulamento(pergunta: str) -> dict:
    """Consulta o regulamento interno e devolve só os artigos relevantes à pergunta.

    Args:
        pergunta: a dúvida do morador, com as palavras-chave do assunto.
    """
    return regulamento.buscar(pergunta)


# --------------------------------------------------------------------------- conjuntos por agente

TOOLS_RESERVAS = [
    FunctionTool(verificar_disponibilidade),
    FunctionTool(listar_minhas_reservas),
    FunctionTool(reservar_area, require_confirmation=_reserva_exige_confirmacao),
    FunctionTool(cancelar_reserva),
]
TOOLS_VISITANTES = [
    FunctionTool(listar_meus_visitantes),
    FunctionTool(autorizar_visitante, require_confirmation=True),
]
TOOLS_REGULAMENTO = [FunctionTool(consultar_regulamento)]
