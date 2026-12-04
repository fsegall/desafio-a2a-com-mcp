# A Ponte: um agente A2A com MCP por dentro

Entrega do desafio "A ponte: um agente A2A com MCP por dentro" (MBA Engenharia de Software com IA — curso de MCP e A2A). Dois processos Python: um servidor MCP (`servidor-mcp/`, porta 7301) expondo o domínio de reserva de salas da Hill Valley Tech, e um agente (`agente/`, porta 7300) que é simultaneamente cliente MCP daquele servidor e servidor A2A para o mundo externo.

## Como rodar

Requer Python 3.12+. A partir de um clone limpo:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e servidor-mcp -e agente
```

Gere uma chave para o `requestState` (nunca cometa esse valor — o repositório é público):

```bash
export REQUEST_STATE_SECRET=$(python3 -c "import secrets; print(secrets.token_hex(32))")
```

Suba o servidor MCP em um terminal:

```bash
cd servidor-mcp
python3 server.py
```

Em outro terminal, com o mesmo `REQUEST_STATE_SECRET` não é necessário (o agente nunca vê a chave — ele só ecoa o `requestState` opaco), suba o agente:

```bash
cd agente
python3 main.py
```

Com os dois processos de pé, rode o validador a partir da raiz do repo:

```bash
python3 validador/validar.py --agente http://localhost:7300 --mcp http://localhost:7301
```

## Onde a ponte acontece

O servidor MCP sinaliza um conflito de horário devolvendo `InputRequiredResult` em vez de completar a tool (`servidor-mcp/server.py:218`, dentro de `reservar_sala`). Do lado do agente, essa resposta chega em [agente/mcp_host.py:92-101](agente/mcp_host.py#L92-L101): `McpHost.reservar()` chama `call_tool(..., allow_input_required=True)`, o que faz a sessão devolver o `InputRequiredResult` bruto em vez de resolvê-lo sozinha.

A tradução de protocolo propriamente dita mora em [agente/main.py:93-105](agente/main.py#L93-L105), dentro de `_chamar_mcp_e_concluir`: ao receber um `InputRequiredResult`, o agente extrai a chave e o schema do único `inputRequest`, guarda o `requestState` recebido numa `PendenciaMRTR` associada à Task (`agente/tasks.py:38-44`), e transiciona a Task para `TASK_STATE_INPUT_REQUIRED` com a mensagem `alternativas: <enum>`.

O caminho de volta está em [agente/main.py:190-197](agente/main.py#L190-L197): quando o cliente A2A responde `escolha=<id>` para a mesma Task, o agente repete a chamada a `reservar_sala` — um novo id JSON-RPC, gerado pela própria sessão MCP — levando `inputResponses` com a mesma chave e o `requestState` ecoado sem modificação. O servidor MCP nunca recebe um request novo "do zero": é sempre o retry do mesmo pedido, resolvido pelo `RequestStateBoundary` da SDK a partir do que foi selado no `requestState`.

## Decisões técnicas

**Proteção do `requestState`**: delegada inteiramente ao `RequestStateSecurity` da SDK oficial `mcp` (`servidor-mcp/server.py:52-56`), configurado com a chave vinda de `REQUEST_STATE_SECRET` (nunca hardcoded) e TTL de 900s (15 minutos, dentro da janela de 5–30 minutos exigida). A SDK sela o token com AEAD (AES-256-GCM, chave derivada por HKDF) e o vincula a `(method, tool, hash dos argumentos)` — por isso adulteração de token e divergência de argumentos no retry são rejeitadas automaticamente, sem código de verificação escrito à mão neste projeto. O payload de `request_state` que a tool constrói (`"ok"`) é deliberadamente trivial: todo o estado que importa para a segurança já está no envelope assinado da SDK, não no texto que a tool vê.

**Onde mora o estado**: o servidor MCP não guarda nada em memória entre o `input_required` e o retry — a reconstrução do pedido original vem inteira do `requestState` selado, então um restart do processo nesse intervalo não quebra o fluxo. As Tasks A2A (`agente/tasks.py:77-89`, `ArmazenDeTasks`) vivem em memória do processo do agente; não há requisito de sobreviver a um restart do agente, só do servidor MCP.

**Protocolo MCP**: o agente negocia via `server/discover` (não `initialize`), porque o protocolo `2026-07-28` — o único que fala o envelope `_meta` por requisição e o `InputRequiredResult` usado pelo MRTR — só é alcançável por esse caminho; o handshake `initialize` trava na versão legada mais recente (`2025-11-25`), que não tem o tipo de resultado dual.

## Saída do validador

Execução contra os dois processos recém-iniciados, antes do push final:

```
trace-id desta execucao: 25668379f0880c30df38593a062e207c
procure esse valor no stderr do servidor MCP para conferir a propagacao do traceparent.

PASS 01 tools/list traz as tres tools
PASS 02 toda tool tem inputSchema de objeto
PASS 03 listar_salas devolve structuredContent e o mesmo JSON em texto
PASS 04 _meta sem protocolVersion devolve -32602 e HTTP 400
PASS 05 _meta sem clientCapabilities devolve -32602 e HTTP 400
PASS 06 tool inexistente e recusada, por -32602 ou por isError
PASS 07 resources/read de politica://uso devolve a politica
PASS 08 resources/read de URI inexistente devolve -32602
PASS 09 sala inexistente devolve isError com a mensagem exata
PASS 10 fora da janela devolve isError com a mensagem exata
PASS 11 duracao acima de 2h devolve isError com a mensagem exata
PASS 12 intervalo invertido devolve isError com a mensagem exata
PASS 13 conflito devolve input_required com inputRequests e requestState
PASS 14 a elicitation e form mode e oferece as alternativas na ordem certa
PASS 15 conflito sem a capability elicitation devolve -32021 e HTTP 400
PASS 16 retry com inputResponses e requestState conclui a reserva
PASS 17 requestState adulterado e rejeitado com -32602
PASS 18 argumentos adulterados no retry nao tomam efeito
PASS 19 recusa conclui sem reservar e sem isError
PASS 20 conflito sem alternativa possivel devolve isError com a mensagem exata

PASS 21 agent card responde 200 no well-known com JSON
PASS 22 o card declara a interface JSON-RPC com url e versao 1.0
PASS 23 o card declara a skill reservar-sala
PASS 24 SendMessage com sala livre conclui a Task
PASS 25 o artifact chama reserva e traz a versao da politica
PASS 26 GetTask devolve id, contextId e estado corrente
PASS 27 SendMessage com sala ocupada pausa a Task
PASS 28 a Task pausada lista as alternativas na ordem certa
PASS 29 escolha fora do enum mantem a Task pausada
PASS 30 a continuacao conclui a Task na sala escolhida
PASS 31 SendMessage em Task terminal e recusado
PASS 32 a recusa termina a Task em CANCELED
PASS 33 duas Tasks pausadas ao mesmo tempo concluem cada uma com a sua reserva
PASS 34 nenhuma resposta A2A carrega o requestState
PASS 35 sala inexistente termina a Task em FAILED com a mensagem da tool
PASS 36 o agente e deterministico: o mesmo pedido produz a mesma pausa

resumo: 36 passaram, 0 falharam, de 36 verificacoes
```
