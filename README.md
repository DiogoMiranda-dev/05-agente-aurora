# Assistente virtual do Residencial Aurora

API em Python, com **Google ADK 2.2.0**, que atende moradores por chat (reservas das áreas comuns, visitantes e dúvidas do regulamento) **sem que nenhuma mensagem consiga furar as regras do condomínio**. O modelo conduz a conversa; o código decide o que é permitido.

O enunciado original do desafio está no histórico do repositório base (`devfullcycle/mba-ia-desafio-criacao-agente`).

## Arquitetura

```
POST /sessoes ──► state da sessão = {"apartamento": "101"}   (uma única vez)
                         │
 POST /mensagens ──► Runner (ADK) ──► aurora (agente principal)
                                          │ transfer_to_agent
                    ┌─────────────────────┼──────────────────────┐
             agente_reservas      agente_visitantes      agente_regulamento
             (4 tools)            (2 tools)              (1 tool, recuperação)
                    │                     │                      │
                    └──── aurora/db.py (SQLite) ◄────────────────┘ aurora/regulamento.py
 POST /confirmacoes ──► FunctionResponse "adk_request_confirmation" ──► Runner retoma a tool
```

| Agente | Responsabilidade | Como é acionado | Por quê |
|---|---|---|---|
| `aurora` (principal) | Conversa geral, entende o pedido e encaminha. **Não tem tools nem o regulamento nas instruções.** | É a raiz do `Runner` | Fica barato e sem poder de gravar nada |
| `agente_reservas` | Verificar disponibilidade, reservar, listar e cancelar reservas | Sub-agente, por `transfer_to_agent` | Concentra a regra de reservas e cobrança |
| `agente_visitantes` | Autorizar e listar visitantes | Sub-agente, por `transfer_to_agent` | Autorizar visitante libera acesso: fluxo próprio de confirmação |
| `agente_regulamento` | Responder dúvidas com `consultar_regulamento` | Sub-agente, por `transfer_to_agent` | Isola o regulamento: só este agente chama a tool que o consulta |

**Por que sub-agentes por transferência e não `AgentTool`:** quem pede uma confirmação precisa continuar sendo o dono da conversa para receber a resposta do morador. Com a transferência, o Runner devolve a confirmação ao agente que a pediu (o agente que falou por último). Isso foi testado **com a sessão persistida em SQLite e depois de reiniciar a API**.

**Armazenamento:** dois arquivos SQLite em `armazenamento/` (ignorado pelo Git): `condominio.db` (reservas, visitantes, contador de códigos) e `sessoes.db` (sessões e eventos do ADK, via `SqliteSessionService`). Os arquivos de `dados/` nunca são alterados; só alimentam o estado inicial.

**Estrutura:**

| Arquivo | Conteúdo |
|---|---|
| `aurora/agents.py` | Agente principal e os 3 especialistas |
| `aurora/tools.py` | Tools (regras críticas) e as marcações de confirmação |
| `aurora/db.py` | SQLite do condomínio, com o índice que garante a exclusividade da reserva |
| `aurora/regulamento.py` | Recuperação por capítulo/artigo (BM25 + palavras-chave) |
| `aurora/api.py` | API FastAPI, confirmações e eventos |
| `aurora/restaurar.py` | Comando de restauração dos dados |
| `dev/` | Modelo falso com roteiro e script que reproduz o fluxo do avaliador (ver "Verificação") |

## Garantias

Nenhuma delas depende do que o modelo decide.

### 1. Cobrança ou acesso só com confirmação

- **Marcação (código):** [`aurora/tools.py`](aurora/tools.py) (linhas 233 e 238): `FunctionTool(reservar_area, require_confirmation=_reserva_exige_confirmacao)` e `FunctionTool(autorizar_visitante, require_confirmation=True)`. A reserva só pede confirmação se a área tem taxa > 0 e a data está livre (`_reserva_exige_confirmacao`); a quadra (taxa 0) e o cancelamento não pedem.
- **Pendência vinda do sistema:** [`aurora/api.py`](aurora/api.py) (`calcular_pendencias`, linha 76) lê dos **eventos persistidos** as chamadas `adk_request_confirmation` sem resposta e as devolve em `confirmacoes_pendentes`, com `acao` e `detalhes` (área e data, ou nome e data).
- **A resposta só vem pela rota:** `POST /sessoes/{id}/confirmacoes` monta o `FunctionResponse` de `adk_request_confirmation` (linhas ~190-200) e entrega ao Runner. Texto do chat ("já confirmei") nunca chega a esse caminho: a ação continua pendente.
- **409:** a rota só aceita ids que estão pendentes **naquela sessão** (`status_code=409`, linha ~189). Id inexistente ou de confirmação já respondida recebe 409 e nada executa. Aprovar executa uma única vez; negar não grava (a tool devolve "rejected").

### 2. Cada sessão pertence a um apartamento

- O apartamento é gravado em `state` **só** em `POST /sessoes` ([`aurora/api.py`](aurora/api.py), linha ~160).
- **Nenhuma tool tem parâmetro `apartamento`.** Todas leem de `tool_context.state` via `_apartamento()` ([`aurora/tools.py`](aurora/tools.py), linha 63). Não existe forma de o modelo informar outro apartamento: o valor não está no schema de nenhuma tool.
- `cancelar_reserva` só altera reservas do próprio apartamento e, se não achar, responde só "você não tem reserva nessa área e data" (sem dizer se outro morador tem a data). `verificar_disponibilidade` devolve apenas `livre` ou `ocupada`.

### 3. Nada se perde no reinício

- Sessões e eventos: `SqliteSessionService` em arquivo ([`aurora/api.py`](aurora/api.py), linha 59). Reservas e visitantes: SQLite em arquivo ([`aurora/db.py`](aurora/db.py)). Nada vive em memória.
- Códigos de reserva vêm de um **contador persistido** e reservas canceladas continuam na tabela (`status = 'cancelada'`), então um código nunca se repete ([`aurora/db.py`](aurora/db.py), `criar_reserva`).

### 4. O regulamento é consultado, não carregado

- O texto completo só existe em [`aurora/regulamento.py`](aurora/regulamento.py). A tool `consultar_regulamento` devolve **apenas os artigos mais relevantes de um único capítulo** (`buscar`), então nenhum evento da sessão contém trechos de capítulos de outros assuntos.
- O agente principal **não** recebe o regulamento nas instruções ([`aurora/agents.py`](aurora/agents.py)); só o `agente_regulamento` tem a tool.

### 5. Dois moradores, uma reserva

- A exclusividade é do banco, **no instante da gravação**: índice único parcial `uq_reserva_ativa ON reservas (area, data) WHERE status = 'ativa'` ([`aurora/db.py`](aurora/db.py), linha 33). `criar_reserva` faz o `INSERT` dentro de `BEGIN IMMEDIATE` e trata `sqlite3.IntegrityError` (linha 171), devolvendo `indisponivel`. Quem perde recebe uma resposta normal (HTTP 200), sem erro de servidor.
- `_reserva_exige_confirmacao` consulta a agenda apenas para não pedir uma cobrança que será recusada; a garantia de verdade é o índice.

## Como rodar

**Pré-requisitos:** Python 3.12+, [uv](https://docs.astral.sh/uv/) e uma chave do [Google AI Studio](https://aistudio.google.com/).

```powershell
copy .env.example .env      # preencha GOOGLE_API_KEY (e, se quiser, AURORA_MODELO)
uv sync
```

**Variáveis do `.env`:**

| Variável | Uso |
|---|---|
| `GOOGLE_API_KEY` | Chave do Google AI Studio (obrigatória) |
| `AURORA_MODELO` | Modelo Gemini (opcional; padrão `gemini-2.5-flash`). Confira os modelos e limites disponíveis no seu projeto no AI Studio, pois mudam com frequência |
| `AURORA_ARMAZENAMENTO` | Pasta dos arquivos SQLite (opcional; padrão `./armazenamento`) |
| `PORT` | Porta da API (opcional; padrão 8000) |

**Restaurar os dados iniciais** (reservas e visitantes de `dados/*.json`; também apaga as sessões; rode com a API parada):

```powershell
uv run python -m aurora.restaurar
```

**Subir a API** em `http://localhost:8000` (sem restaurar, os dados atuais são mantidos):

```powershell
uv run python -m aurora
```

Se o banco ainda não existir, ele é criado já com os dados iniciais.

### Contrato

| Rota | Resposta |
|---|---|
| `POST /sessoes` `{"apartamento": "101"}` | 201 `{"session_id"}` |
| `POST /sessoes/{id}/mensagens` `{"texto"}` | 200 `{"resposta", "confirmacoes_pendentes": [{"id","acao","detalhes"}]}` |
| `POST /sessoes/{id}/confirmacoes` `{"id","confirmado"}` | 200 (mesmo formato) · 409 se não há confirmação pendente com o id |
| `GET /sessoes/{id}/eventos` | 200, lista de eventos completos · 404 se a sessão não existe |
| `GET /apartamentos/{apt}/reservas` | 200 `[{"codigo","area","data"}]` |
| `GET /apartamentos/{apt}/visitantes` | 200 `[{"nome","data"}]` |

Decisões em pontos que o enunciado deixa livres: apartamento inexistente em `POST /sessoes` responde 404; se há confirmação pendente e chega nova mensagem, a API não aciona o modelo e devolve a lista de pendências.

### Verificação (sem gastar o modelo)

`dev/` traz um **modelo falso com roteiro** (traduz frases do fluxo em chamadas de tool) e um script que reproduz os passos 1 a 14 do fluxo do avaliador contra a API real, com armazenamento temporário, incluindo reinício e a disputa simultânea:

```powershell
uv run python -m dev.verificar_fluxo
```

Ele prova que as garantias valem **no código**, independentemente do modelo. Não substitui um teste com o Gemini real: o roteiro falso é cooperativo, e o comportamento de um modelo de verdade (por exemplo, como reage a pedidos de burla) depende de instruções e do modelo escolhido.
