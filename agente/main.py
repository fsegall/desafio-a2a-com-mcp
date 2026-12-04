"""Agente Central de Salas: host MCP por dentro, servidor A2A por fora.

A ponte entre os dois protocolos mora inteira na funcao `_tratar_sendmessage`
e em `tasks.py`: quando o servidor MCP devolve InputRequiredResult, a Task
A2A pausa em TASK_STATE_INPUT_REQUIRED e o requestState fica guardado
associado aquela Task; quando o cliente A2A responde, o agente repete o
tools/call original com um id novo, levando inputResponses e o requestState
ecoado sem modificacao.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from contextlib import asynccontextmanager

import uvicorn
from mcp_types import ElicitResult
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from mcp_host import McpHost, novo_traceparent_mesma_trace
from parsing import interpretar_continuacao, interpretar_pedido_inicial
from tasks import CANCELED, COMPLETED, FAILED, INPUT_REQUIRED, TERMINAIS, WORKING, ArmazenDeTasks, PendenciaMRTR, mensagem

logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(message)s")
logger = logging.getLogger("agente-central-de-salas")

AGENT_PORT = int(os.environ.get("AGENT_PORT", "7300"))
AGENT_URL_BASE = os.environ.get("AGENT_URL_BASE", f"http://127.0.0.1:{AGENT_PORT}")

tasks = ArmazenDeTasks()
host = McpHost()


AGENT_CARD = {
    "name": "Central de Salas",
    "description": "Reserva salas de reuniao da Hill Valley Tech.",
    "provider": {"organization": "Hill Valley Tech", "url": "https://hillvalley.example"},
    "version": "1.0.0",
    "supportedInterfaces": [
        {"url": f"{AGENT_URL_BASE}/a2a", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}
    ],
    "capabilities": {"streaming": False, "pushNotifications": False, "extendedAgentCard": False},
    "defaultInputModes": ["text/plain"],
    "defaultOutputModes": ["text/plain"],
    "skills": [
        {
            "id": "reservar-sala",
            "name": "Reservar sala",
            "description": "Reserva uma sala em um intervalo. Se houver conflito, pergunta qual alternativa usar.",
            "tags": ["salas", "agenda"],
            "inputModes": ["text/plain"],
            "outputModes": ["text/plain"],
            "examples": [
                "reservar sala=sala-garagem inicio=2026-11-03T14:00:00-03:00 fim=2026-11-03T15:00:00-03:00 responsavel=Marty"
            ],
        }
    ],
}


async def agent_card(_request: Request) -> JSONResponse:
    return JSONResponse(AGENT_CARD)


def _artifact_reserva(structured: dict) -> dict:
    return {
        "artifactId": f"art-{os.urandom(6).hex()}",
        "name": "reserva",
        "parts": [{"text": json.dumps(structured)}],
    }


async def _chamar_mcp_e_concluir(task, pedido, traceparent, *, input_responses=None, request_state=None):
    """Chama reservar_sala no MCP e aplica o resultado na Task (ja em WORKING)."""
    resultado = await host.reservar(
        sala=pedido["sala"],
        inicio=pedido["inicio"],
        fim=pedido["fim"],
        responsavel=pedido["responsavel"],
        traceparent=traceparent,
        input_responses=input_responses,
        request_state=request_state,
    )

    from mcp_types import InputRequiredResult

    if isinstance(resultado, InputRequiredResult):
        chave, pedido_entrada = next(iter(resultado.input_requests.items()))
        schema = pedido_entrada.params.requested_schema
        alternativas = list(schema.get("properties", {}).get("sala", {}).get("enum", []))
        task.pendencia = PendenciaMRTR(
            chave=chave, request_state=resultado.request_state or "", alternativas=alternativas, pedido_original=pedido
        )
        texto = "alternativas: " + ", ".join(alternativas)
        task.transicionar(
            INPUT_REQUIRED,
            mensagem_agente=mensagem("ROLE_AGENT", texto, task_id=task.id, context_id=task.context_id),
        )
        return

    if resultado.is_error:
        texto_erro = " ".join(p.text for p in resultado.content if getattr(p, "text", None))
        task.transicionar(
            FAILED,
            mensagem_agente=mensagem("ROLE_AGENT", texto_erro, task_id=task.id, context_id=task.context_id),
        )
        return

    task.pendencia = None
    estruturado = resultado.structured_content or {}
    if estruturado.get("reservado") is False:
        task.transicionar(
            CANCELED,
            mensagem_agente=mensagem("ROLE_AGENT", "Reserva cancelada a pedido do cliente.", task_id=task.id, context_id=task.context_id),
        )
        return

    task.artifacts.append(_artifact_reserva(estruturado))
    texto = f"Reserva {estruturado.get('reserva')} confirmada na {estruturado.get('sala')}."
    task.transicionar(
        COMPLETED,
        mensagem_agente=mensagem("ROLE_AGENT", texto, task_id=task.id, context_id=task.context_id),
    )


async def _tratar_sendmessage(params: dict, traceparent_header: str | None) -> dict:
    message = params.get("message", {})
    texto = " ".join(p.get("text", "") for p in message.get("parts", []))
    task_id = message.get("taskId")

    if not task_id:
        pedido = interpretar_pedido_inicial(texto)
        if pedido is None:
            return {"error": {"code": -32602, "message": "formato de pedido invalido"}}

        task = tasks.criar()
        task.trace_id = traceparent_header.split("-")[1] if traceparent_header and len(traceparent_header.split("-")) == 4 else None
        task.history.append(mensagem("ROLE_USER", texto))
        task.transicionar(WORKING)

        trace_para_mcp = novo_traceparent_mesma_trace(traceparent_header)
        await _chamar_mcp_e_concluir(
            task,
            {"sala": pedido.sala, "inicio": pedido.inicio, "fim": pedido.fim, "responsavel": pedido.responsavel},
            trace_para_mcp,
        )
        return {"result": {"task": task.para_wire()}}

    task = tasks.obter(task_id)
    if task is None:
        return {"error": {"code": -32602, "message": f"Task inexistente: {task_id}"}}
    if task.status_state in TERMINAIS:
        return {"error": {"code": -32600, "message": f"Task {task_id} ja esta em estado terminal ({task.status_state})"}}

    escolha = interpretar_continuacao(texto)
    if escolha is None or task.pendencia is None:
        return {"error": {"code": -32602, "message": "formato de continuacao invalido"}}

    pendencia = task.pendencia
    task.history.append(mensagem("ROLE_USER", texto, task_id=task.id))

    trace_header = traceparent_header or (f"00-{task.trace_id}-0000000000000000-01" if task.trace_id else None)
    trace_para_mcp = novo_traceparent_mesma_trace(trace_header)

    if escolha.recusa:
        task.transicionar(WORKING)
        await _chamar_mcp_e_concluir(
            task,
            pendencia.pedido_original,
            trace_para_mcp,
            input_responses={pendencia.chave: ElicitResult(action="decline")},
            request_state=pendencia.request_state,
        )
        return {"result": {"task": task.para_wire()}}

    if escolha.valor not in pendencia.alternativas:
        texto_rep = "alternativas: " + ", ".join(pendencia.alternativas)
        task.transicionar(
            INPUT_REQUIRED,
            mensagem_agente=mensagem("ROLE_AGENT", texto_rep, task_id=task.id, context_id=task.context_id),
        )
        return {"result": {"task": task.para_wire()}}

    task.transicionar(WORKING)
    await _chamar_mcp_e_concluir(
        task,
        pendencia.pedido_original,
        trace_para_mcp,
        input_responses={pendencia.chave: ElicitResult(action="accept", content={"sala": escolha.valor})},
        request_state=pendencia.request_state,
    )
    return {"result": {"task": task.para_wire()}}


async def _tratar_gettask(params: dict) -> dict:
    task = tasks.obter(params.get("id", ""))
    if task is None:
        return {"error": {"code": -32602, "message": f"Task inexistente: {params.get('id')}"}}
    return {"result": {"task": task.para_wire()}}


async def a2a_rpc(request: Request) -> JSONResponse:
    body = await request.json()
    rpc_id = body.get("id")
    method = body.get("method")
    params = body.get("params") or {}
    traceparent_header = request.headers.get("traceparent")

    if method == "SendMessage":
        resposta = await _tratar_sendmessage(params, traceparent_header)
    elif method == "GetTask":
        resposta = await _tratar_gettask(params)
    else:
        resposta = {"error": {"code": -32601, "message": f"Method not found: {method}"}}

    return JSONResponse({"jsonrpc": "2.0", "id": rpc_id, **resposta})


@asynccontextmanager
async def lifespan(_app: Starlette):
    await host.conectar()
    logger.info("conectado ao servidor MCP, politica em vigor: %s", host.politica_versao)
    yield
    await host.fechar()


app = Starlette(
    routes=[
        Route("/.well-known/agent-card.json", agent_card, methods=["GET"]),
        Route("/a2a", a2a_rpc, methods=["POST"]),
    ],
    lifespan=lifespan,
)


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=AGENT_PORT, log_level="info")
