"""O agente como host MCP: descobre e chama as tools do servidor por HTTP.

Nao importa a funcao da tool direto no codigo do agente - fala com o
servidor-mcp como um cliente MCP de verdade, via Streamable HTTP.
"""

from __future__ import annotations

import os
import secrets
from contextlib import AsyncExitStack

from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp_types import CallToolResult, Implementation, InputRequiredResult, InputResponses

MCP_URL = os.environ.get("MCP_URL", "http://127.0.0.1:7301/mcp")

PROTOCOLO = "2026-07-28"


async def _elicitation_callback_nao_usado(ctx, params):
    """So existe para a sessao declarar a capability de elicitation em form mode.

    No protocolo 2026-07-28 nao ha mais requisicao servidor->cliente avulsa
    para elicitation - o servidor devolve InputRequiredResult embutido no
    resultado, e e o agente que decide pausar a Task e repetir a chamada. Essa
    callback nunca deveria ser de fato invocada nesse fluxo.
    """
    raise RuntimeError("elicitation standalone nao e esperada no protocolo 2026-07-28")


def novo_traceparent_mesma_trace(traceparent_recebido: str | None) -> str | None:
    """Preserva o trace-id do cliente A2A, troca so o span-id."""
    if not traceparent_recebido:
        return None
    partes = traceparent_recebido.split("-")
    if len(partes) != 4:
        return None
    versao, trace_id, _span_antigo, flags = partes
    return f"{versao}-{trace_id}-{secrets.token_hex(8)}-{flags}"


class McpHost:
    """Uma conexao MCP de longa duracao, reutilizada por todas as Tasks do agente."""

    def __init__(self) -> None:
        self._stack = AsyncExitStack()
        self.session: ClientSession | None = None
        self.politica_versao: str | None = None

    async def conectar(self) -> None:
        read, write = await self._stack.enter_async_context(streamable_http_client(MCP_URL))
        self.session = await self._stack.enter_async_context(
            ClientSession(
                read,
                write,
                elicitation_callback=_elicitation_callback_nao_usado,
                client_info=Implementation(name="agente-central-de-salas", version="1.0.0"),
            )
        )
        # discover(), nao initialize(): "2026-07-28" e um protocolo "modern" (envelope
        # _meta por requisicao) que so se negocia via server/discover - o handshake
        # initialize() trava no teto legado (2025-11-25) e nunca chega ao MRTR novo.
        await self.session.discover()
        # Descoberta em runtime: o agente nunca carrega uma lista fixa de tools no codigo.
        await self.session.list_tools()
        await self._ler_politica()

    async def _ler_politica(self) -> None:
        assert self.session is not None
        resultado = await self.session.read_resource("politica://uso")
        texto = resultado.contents[0].text if resultado.contents else ""
        primeira_linha = texto.splitlines()[0] if texto else ""
        self.politica_versao = primeira_linha.split(":", 1)[1].strip() if ":" in primeira_linha else None

    async def fechar(self) -> None:
        await self._stack.aclose()

    def _meta(self, traceparent: str | None) -> dict:
        return {"traceparent": traceparent} if traceparent else {}

    async def reservar(
        self,
        *,
        sala: str,
        inicio: str,
        fim: str,
        responsavel: str,
        traceparent: str | None,
        input_responses: InputResponses | None = None,
        request_state: str | None = None,
    ) -> CallToolResult | InputRequiredResult:
        assert self.session is not None
        return await self.session.call_tool(
            "reservar_sala",
            {"sala": sala, "inicio": inicio, "fim": fim, "responsavel": responsavel},
            input_responses=input_responses,
            request_state=request_state,
            meta=self._meta(traceparent),
            allow_input_required=True,
        )
