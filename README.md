# Assistente virtual do Residencial Aurora

API de um assistente construído com Google ADK. Pelo chat, o morador reserva áreas comuns, cancela as próprias reservas, autoriza visitantes e tira dúvidas do regulamento. O modelo conduz a conversa; o código decide o que é permitido.

## Arquitetura

```
POST /mensagens ──► Runner ──► assistente_aurora
                                 ├─ transferência ─► especialista_reservas ───► tools ─► var/condominio.db
                                 ├─ transferência ─► especialista_visitantes ─► tools ─► var/condominio.db
                                 └─ AgentTool ─────► especialista_regulamento ► consultar_capitulo ► dados/regulamento.md

POST /confirmacoes ─► Runner ──► agente que pediu a confirmação ─► tool
```

Os agentes estão em [`aurora/agentes.py`](aurora/agentes.py).

| Agente | Responsabilidade | Como é acionado | Por quê |
| --- | --- | --- | --- |
| `assistente_aurora` | Recebe o morador e distribui o trabalho | Agente raiz do `App` | Um único ponto de entrada, sem acesso a reservas, visitantes ou regulamento |
| `especialista_reservas` | Listar, consultar disponibilidade, reservar e cancelar | Transferência (`sub_agents`) | Precisa rodar na sessão do morador para que o pedido de confirmação fique gravado nela e possa ser retomado |
| `especialista_visitantes` | Listar e autorizar visitantes | Transferência (`sub_agents`) | Mesmo motivo |
| `especialista_regulamento` | Responder dúvidas do regulamento | `AgentTool` | Roda numa sessão interna e descartável: o capítulo lido não entra na sessão do morador, só a resposta |

Decisões que valem explicação:

- **Especialistas não transferem** (`disallow_transfer_to_parent` e `disallow_transfer_to_peers`). Toda mensagem nova começa no agente principal, que escolhe o destino. A resposta de uma confirmação é diferente: o Runner a entrega ao autor do pedido com aquele `id`. A consequência é que uma mensagem com dois assuntos é atendida em parte, e o especialista pede que o restante venha em outra mensagem.
- **A confirmação não passa de novo pelo modelo.** A tool liga `skip_summarization`, então o turno termina no resultado dela. Uma falha do Gemini não atrapalha uma aprovação.
- **Armazenamento em SQLite**, em dois arquivos dentro de `var/`: `condominio.db` (reservas e visitantes) e `sessoes.db` (sessões do ADK, com `SqliteSessionService`). Não há serviço externo para subir.
- **Modelo:** todos os agentes usam `gemini-3.5-flash-lite`, porque as tarefas são roteamento e chamada de tools com poucos argumentos. `AURORA_MODELO` troca o modelo sem mexer no código.
- **Limites do Gemini:** cada chamada tem tempo máximo de 20 s e é repetida em caso de limite de uso ou indisponibilidade, com esperas que somam cerca de um minuto. No plano gratuito (15 chamadas por minuto em `gemini-3.5-flash-lite` durante os testes), mensagens em sequência rápida podem demorar mais. Se as tentativas se esgotarem, a rota de mensagens responde `503`.

| Arquivo | Conteúdo |
| --- | --- |
| `aurora/api.py` | Rotas, Runner e retomada das confirmações |
| `aurora/agentes.py` | Agentes e `App` |
| `aurora/tools.py` | Tools de reservas e visitantes |
| `aurora/regulamento.py` | Divisão do regulamento em capítulos e a tool que lê um capítulo |
| `aurora/banco.py` | Esquema e consultas do SQLite |
| `aurora/restaurar.py` | Comando de restauração |
| `aurora/config.py` | Caminhos e variáveis de ambiente |

## Garantias

### 1. Cobrança ou acesso só com confirmação

- **Onde:** `_exigir_confirmacao` em [`aurora/tools.py`](aurora/tools.py), chamada por `reservar_area` (quando `taxa > 0`) e por `autorizar_visitante`; `_pendentes` e `responder_confirmacao` em [`aurora/api.py`](aurora/api.py).
- **Como:** sem `tool_context.tool_confirmation`, a tool registra o pedido com `request_confirmation` e retorna antes de gravar. Quem decide se há cobrança é a taxa em `dados/areas.json`.
- **Por que não depende do modelo:** `tool_confirmation` só é preenchido pelo ADK a partir de uma `FunctionResponse`, e só a rota de confirmações envia uma. A rota de mensagens cria apenas partes de texto, então "já estou confirmando" continua sendo texto.
- **Uma única vez:** a rota só aceita um `id` que está pendente nos eventos daquela sessão. A resposta é gravada na sessão antes de a tool executar, e o reenvio recebe `409`. Uma trava por sessão (`_trava`) impede duas execuções simultâneas na mesma conversa.

### 2. Cada sessão pertence a um apartamento

- **Onde:** `criar_sessao` em [`aurora/api.py`](aurora/api.py) grava o apartamento no state; `_apartamento_da_sessao` em [`aurora/tools.py`](aurora/tools.py) é a única origem dele nas tools; os filtros `WHERE apartamento = ?` ficam em [`aurora/banco.py`](aurora/banco.py).
- **Por que não depende do modelo:** nenhuma tool tem parâmetro de apartamento, então não existe argumento que o modelo possa preencher com outro número. Nenhuma tool ou rota altera esse valor depois da criação.
- **Sem vazamento:** `area_livre` devolve só verdadeiro ou falso. `cancelar_minha_reserva` dá a mesma resposta para reserva inexistente e reserva de outro apartamento.

### 3. Nada se perde no reinício

- **Onde:** `SqliteSessionService` e `Runner` em [`aurora/api.py`](aurora/api.py); `inicializar` em [`aurora/banco.py`](aurora/banco.py).
- **Como:** eventos, state, reservas e visitantes ficam em disco. Ao subir, `inicializar` só carrega `dados/` se o banco nunca foi carregado (`PRAGMA user_version`). Confirmações pendentes também sobrevivem, porque são calculadas a partir dos eventos.
- **Por que não depende do modelo:** a gravação é feita pelo Runner e pelas tools, e nada fica só em memória.
- **Códigos:** cancelar marca `cancelada_em` em vez de apagar a linha. Como `codigo` é chave primária, o código de uma reserva cancelada não é reaproveitado.

### 4. O regulamento é consultado, não carregado

- **Onde:** `AgentTool(agent=especialista_regulamento)` e `_limitar_resposta_do_regulamento` em [`aurora/agentes.py`](aurora/agentes.py); `consultar_capitulo` em [`aurora/regulamento.py`](aurora/regulamento.py).
- **Como:** o especialista recebe nas instruções só os títulos dos capítulos e lê um capítulo por chamada. Isso acontece na sessão interna do `AgentTool`, que é descartada.
- **Por que não depende do modelo:** o texto do capítulo não tem caminho direto até a sessão do morador. O que volta é a resposta do especialista, cortada pelo código em 1.500 caracteres. O agente principal não tem o regulamento nas instruções nem a tool que o lê.

### 5. Dois moradores, uma reserva

- **Onde:** índice único parcial `uma_reserva_ativa_por_area_e_data` e função `criar_reserva` em [`aurora/banco.py`](aurora/banco.py).

  ```sql
  CREATE UNIQUE INDEX IF NOT EXISTS uma_reserva_ativa_por_area_e_data
      ON reservas (area, data) WHERE cancelada_em IS NULL;
  ```

- **Como:** o SQLite aceita um escritor por vez e verifica o índice dentro do próprio `INSERT`. O segundo `INSERT` falha, `criar_reserva` levanta `DataOcupada` e `reservar_area` devolve uma recusa normal, com `200`.
- **Por que não depende do modelo:** a regra está no banco. A consulta a `area_livre` antes do pedido de confirmação é só cortesia, para não pedir aprovação de uma data já ocupada.

## Como rodar

Pré-requisitos:

- Python 3.12 ou superior
- [uv](https://docs.astral.sh/uv/getting-started/installation/)
- Uma chave do [Google AI Studio](https://aistudio.google.com/apikey)

Variáveis do `.env`:

| Variável | Obrigatória | Descrição |
| --- | --- | --- |
| `GOOGLE_API_KEY` | Sim | Chave do Google AI Studio |
| `AURORA_MODELO` | Não | Modelo Gemini dos agentes. Vazia, vale `gemini-3.5-flash-lite` |

1. Instale e configure. Depois, preencha `GOOGLE_API_KEY` no `.env`.

   ```bash
   cp .env.example .env
   uv sync
   ```

2. Restaure os dados iniciais. O comando volta reservas e visitantes ao estado de `dados/` e mantém as sessões.

   ```bash
   uv run python -m aurora.restaurar
   ```

3. Suba a API em `http://localhost:8000`.

   ```bash
   uv run uvicorn aurora.api:app --port 8000
   ```

Exemplo de uso:

```bash
curl -X POST localhost:8000/sessoes -H 'Content-Type: application/json' -d '{"apartamento": "101"}'
```
