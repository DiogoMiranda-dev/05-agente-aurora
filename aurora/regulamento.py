"""Consulta ao regulamento por recuperação, sem nunca carregá-lo inteiro.

GARANTIA 4 (o regulamento é consultado, não carregado): o texto completo fica
só neste módulo. A tool devolve apenas os artigos mais relevantes **de um único
capítulo**, então nenhum evento da sessão contém trechos de capítulos que tratam
de outros assuntos. O agente principal não recebe regulamento nas instruções.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

from . import config

_STOPWORDS = {
    "a", "o", "as", "os", "um", "uma", "de", "do", "da", "dos", "das", "em", "no", "na",
    "nos", "nas", "por", "para", "pra", "com", "sem", "que", "e", "ou", "se", "ao", "aos",
    "qual", "quais", "como", "quando", "onde", "ate", "pode", "posso", "podem", "tem", "ha",
    "eh", "sao", "ser", "estar", "sobre", "meu", "minha", "seu", "sua", "isso", "esse", "essa",
    "ter", "fazer", "hora", "horas",  # "que horas" aparece em quase toda pergunta de horário
}


def _normalizar(texto: str) -> str:
    texto = unicodedata.normalize("NFKD", texto)
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return texto.lower()


def _tokens(texto: str) -> list[str]:
    saida = []
    for t in re.findall(r"[a-z0-9]+", _normalizar(texto)):
        if t in _STOPWORDS or len(t) < 2:
            continue
        if len(t) > 4 and t.endswith("es"):
            t = t[:-2]
        elif len(t) > 3 and t.endswith("s"):
            t = t[:-1]
        saida.append(t)
    return saida


# Vocabulário de moradores que não aparece literalmente no texto do regulamento.
# É metadado de indexação (cada capítulo "responde" a estas palavras); não é conteúdo
# do regulamento e nunca vai para a conversa.
PALAVRAS_CHAVE = {
    "Capítulo I": "disposicoes gerais condominio definicao aplicacao",
    "Capítulo II": "direitos deveres morador condomino proibido vedado fachada elevador cota",
    "Capítulo III": "silencio barulho ruido som musica festa vizinho sossego convivencia horario",
    "Capítulo IV": "piscina nadar banho natacao deck exame dermatologico",
    "Capítulo V": "academia brinquedoteca playground crianca ginastica musculacao",
    "Capítulo VI": "salao festas churrasqueira quadra reserva reservar area lazer esporte futebol taxa",
    "Capítulo VII": "portaria seguranca visitante visita convidado entrada porteiro autorizacao acesso",
    "Capítulo VIII": "animal animais cachorro cao gato pet passeio coleira bicho",
    "Capítulo IX": "mudanca mudar caminhao movel transporte carreto",
    "Capítulo X": "obra reforma pintura marcenaria entulho reparo",
    "Capítulo XI": "garagem veiculo carro moto vaga estacionamento bicicleta",
    "Capítulo XII": "lixo coleta reciclagem residuo descarte vidro papel",
    "Capítulo XIII": "infracao multa penalidade advertencia punicao notificacao",
    "Capítulo XIV": "disposicoes finais vigencia alteracao assembleia omissos",
}


def _palavras_chave(capitulo: str) -> list[str]:
    for prefixo, palavras in PALAVRAS_CHAVE.items():
        if capitulo.startswith(prefixo + ":"):
            return _tokens(palavras)
    return []


@dataclass(frozen=True)
class Artigo:
    capitulo: str
    numero: str
    texto: str
    tokens: tuple[str, ...]


@lru_cache(maxsize=1)
def _indice() -> tuple[list[Artigo], dict[str, float], float]:
    bruto = (config.DADOS_DIR / "regulamento.md").read_text(encoding="utf-8")
    artigos: list[Artigo] = []
    capitulo = ""
    atual: list[str] = []
    numero = ""

    def fechar() -> None:
        nonlocal atual, numero
        if atual and capitulo:
            texto = "\n".join(atual).strip()
            # O título do capítulo entra na indexação: "Capítulo IV: Piscina" ajuda
            # perguntas que citam o assunto sem repetir palavras do artigo.
            toks = tuple(_tokens(texto))
            artigos.append(Artigo(capitulo, numero, texto, toks))
        atual, numero = [], ""

    for linha in bruto.splitlines():
        if linha.startswith("## "):
            fechar()
            capitulo = linha[3:].strip()
        elif re.match(r"^\*\*Art\.", linha):
            fechar()
            m = re.match(r"^\*\*Art\.\s*([0-9]+)", linha)
            numero = m.group(1) if m else ""
            atual = [linha]
        elif atual:
            atual.append(linha)
    fechar()

    n = len(artigos)
    df: dict[str, int] = {}
    for a in artigos:
        for t in set(a.tokens):
            df[t] = df.get(t, 0) + 1
    idf = {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}
    medio = sum(len(a.tokens) for a in artigos) / max(n, 1)
    return artigos, idf, medio


def _bm25(consulta: list[str], artigo: Artigo, idf: dict[str, float], medio: float) -> float:
    k1, b = 1.5, 0.75
    tamanho = len(artigo.tokens)
    pontos = 0.0
    for t in set(consulta):
        f = artigo.tokens.count(t)
        if f == 0:
            continue
        pontos += idf.get(t, 0.0) * (f * (k1 + 1)) / (f + k1 * (1 - b + b * tamanho / medio))
    return pontos


def _termos_do_capitulo(capitulo: str) -> set[str]:
    return set(_tokens(capitulo)) | set(_palavras_chave(capitulo))


def buscar(pergunta: str, max_artigos: int = 3) -> dict:
    """Devolve os artigos mais relevantes do capítulo mais relevante (e só dele).

    Duas etapas: (1) escolhe o capítulo pelo cruzamento da pergunta com o título e
    as palavras-chave dele, somado ao melhor artigo por BM25; (2) dentro do
    capítulo escolhido, devolve os artigos de maior BM25.
    """
    artigos, idf, medio = _indice()
    consulta = _tokens(pergunta)
    if not consulta:
        return {"encontrado": False, "mensagem": "Pergunta sem termos para consultar o regulamento."}

    pontos_artigo = [(_bm25(consulta, a, idf, medio), a) for a in artigos]
    capitulos = {a.capitulo for a in artigos}
    pontuacao: dict[str, float] = {}
    for cap in capitulos:
        termos = _termos_do_capitulo(cap)
        acertos = sum(1 for t in set(consulta) if t in termos)
        melhor_artigo = max((p for p, a in pontos_artigo if a.capitulo == cap), default=0.0)
        pontuacao[cap] = 6.0 * acertos + melhor_artigo
    capitulo = max(pontuacao, key=lambda c: pontuacao[c])
    if pontuacao[capitulo] <= 0:
        return {"encontrado": False, "mensagem": "Não encontrei esse assunto no regulamento."}

    do_capitulo = sorted(
        ((p, a) for p, a in pontos_artigo if a.capitulo == capitulo), key=lambda x: -x[0]
    )
    melhor = do_capitulo[0][0]
    if melhor > 0:
        escolhidos = [a for p, a in do_capitulo if p >= 0.5 * melhor][:max_artigos]
    else:
        escolhidos = [a for _, a in do_capitulo[:2]]
    return {
        "encontrado": True,
        "capitulo": capitulo,
        "trechos": [a.texto for a in escolhidos],
    }
