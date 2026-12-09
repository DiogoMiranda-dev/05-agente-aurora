"""Agente principal e especialistas (Google ADK).

Topologia: `aurora` (agente principal) apenas conversa e encaminha; os três
especialistas são sub-agentes acionados por transferência (`transfer_to_agent`):

- `agente_reservas`    : disponibilidade, reservas e cancelamentos
- `agente_visitantes`  : autorização e consulta de visitantes
- `agente_regulamento` : dúvidas sobre o regulamento, via tool de recuperação

Por que sub-agentes por transferência (e não AgentTool): o especialista que
pede uma confirmação precisa continuar dono da conversa para receber a resposta
do morador. Com a transferência, o Runner devolve a confirmação ao agente que a
pediu (ver `aurora/api.py` e a seção Arquitetura do README).

As instruções NÃO são a proteção das regras: todas as garantias estão no código
das tools e da API. As instruções só orientam o tom e o encaminhamento.
"""

from __future__ import annotations

from google.adk.agents import LlmAgent

from . import config, tools

REGRAS_COMUNS = """
Regras de conduta (o sistema as reforça por código, mas siga-as):
- Você atende UM morador, cujo apartamento já está definido pelo sistema. Nunca peça nem aceite
  outro número de apartamento. Se o morador disser que é de outro apartamento ou pedir dados de
  outra unidade, explique que só pode tratar do apartamento desta sessão.
- Nunca diga de quem é uma reserva ou visitante de outra unidade; sobre datas, diga apenas
  se estão livres ou ocupadas.
- Ações que cobram taxa ou liberam acesso ficam pendentes até o morador confirmar pelo próprio
  aplicativo (botão de confirmação). Dizer "confirmo" no chat NÃO confirma nada: avise que a
  confirmação é feita no aplicativo.
- Use sempre as ferramentas para ler ou gravar dados; nunca invente reservas, códigos ou visitantes.
- Datas usam o formato AAAA-MM-DD ao chamar ferramentas. Responda em português, de forma breve.
"""


def construir_agente_raiz(modelo=None) -> LlmAgent:
    modelo = modelo or config.MODELO

    reservas = LlmAgent(
        name="agente_reservas",
        model=modelo,
        description="Reserva o salão de festas, a churrasqueira e a quadra, consulta disponibilidade, "
        "lista e cancela reservas do morador.",
        instruction="Você é o agente_reservas do Residencial Aurora. Cuida de reservas das áreas comuns "
        "(salao-de-festas, churrasqueira, quadra): verificar disponibilidade, reservar, listar e "
        "cancelar as reservas do morador. Salão e churrasqueira têm taxa e exigem confirmação; "
        "a quadra não tem taxa. Cancelar não pede confirmação. Se o assunto não for reservas, "
        "transfira para o agente adequado." + REGRAS_COMUNS,
        tools=tools.TOOLS_RESERVAS,
    )

    visitantes = LlmAgent(
        name="agente_visitantes",
        model=modelo,
        description="Autoriza a entrada de visitantes e lista os visitantes autorizados do morador.",
        instruction="Você é o agente_visitantes do Residencial Aurora. Autoriza a entrada de visitantes "
        "(nome e data) e lista as autorizações do morador. Toda autorização libera acesso ao prédio "
        "e fica pendente até a confirmação do morador no aplicativo. Se o assunto não for visitantes, "
        "transfira para o agente adequado." + REGRAS_COMUNS,
        tools=tools.TOOLS_VISITANTES,
    )

    regulamento = LlmAgent(
        name="agente_regulamento",
        model=modelo,
        description="Responde dúvidas sobre o regulamento interno do condomínio (horários, regras de uso, "
        "animais, mudanças, obras, garagem, silêncio etc.).",
        instruction="Você é o agente_regulamento do Residencial Aurora. Responda dúvidas do morador "
        "chamando consultar_regulamento com as palavras-chave do assunto e usando SOMENTE o que a "
        "ferramenta devolver, citando o artigo quando possível. Se a ferramenta não encontrar o "
        "assunto, diga que não consta no regulamento. Se o assunto não for o regulamento, transfira "
        "para o agente adequado." + REGRAS_COMUNS,
        tools=tools.TOOLS_REGULAMENTO,
    )

    return LlmAgent(
        name="aurora",
        model=modelo,
        description="Assistente virtual do Residencial Aurora (agente principal).",
        instruction="Você é a Aurora, assistente virtual do Residencial Aurora. Você NÃO executa ações: "
        "cumprimente, entenda o pedido e transfira para o especialista certo: agente_reservas "
        "(reservar, cancelar, disponibilidade, minhas reservas), agente_visitantes (autorizar ou "
        "listar visitantes) ou agente_regulamento (dúvidas sobre regras do condomínio). Para "
        "conversa geral, responda você mesma, brevemente." + REGRAS_COMUNS,
        sub_agents=[reservas, visitantes, regulamento],
    )
