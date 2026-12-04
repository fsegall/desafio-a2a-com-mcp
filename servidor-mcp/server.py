"""Servidor MCP da Central de Salas (Hill Valley Tech).

Streamable HTTP na porta 7301, endpoint /mcp. Tres tools (listar_salas,
consultar_disponibilidade, reservar_sala), um resource (politica://uso) e o
ciclo completo de MRTR na reserva quando ha conflito de horario.

A seguranca do requestState (assinatura, expiracao, binding contra
adulteracao de argumentos) e inteiramente responsabilidade do
RequestStateBoundary da propria SDK - este modulo so decide *quando* pausar
e qual payload de dominio reconstruir no retry.
"""

from __future__ import annotations

import logging
import os
import sys
from datetime import datetime

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.request_state import RequestStateSecurity
from mcp.shared.exceptions import MCPError
from mcp_types import (
    MISSING_REQUIRED_CLIENT_CAPABILITY,
    ClientCapabilities,
    ElicitationCapability,
    ElicitRequest,
    ElicitRequestFormParams,
    FormElicitationCapability,
    InputRequiredResult,
    MissingRequiredClientCapabilityErrorData,
)
from pydantic import BaseModel

from domain import POLITICA_VERSAO, CentralDeSalas, ErroDominio, ler_politica_markdown, formatar_iso

logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(message)s")
logger = logging.getLogger("central-de-salas")

CHAVE_ESCOLHA_SALA = "escolha_de_sala"

central = CentralDeSalas()

REQUEST_STATE_SECRET = os.environ.get("REQUEST_STATE_SECRET")
if not REQUEST_STATE_SECRET:
    raise SystemExit(
        "defina REQUEST_STATE_SECRET no ambiente (>= 32 bytes). "
        'Gere com: python3 -c "import secrets; print(secrets.token_hex(32))"'
    )

mcp = MCPServer(
    name="central-de-salas",
    version="1.0.0",
    request_state_security=RequestStateSecurity(keys=[REQUEST_STATE_SECRET], ttl=900.0),
)


async def _log_requests(ctx, call_next):
    meta = ctx.params.get("_meta") if isinstance(ctx.params, dict) else None
    traceparent = (meta or {}).get("traceparent") if meta else None
    logger.info(
        "method=%s id=%s traceparent=%s",
        ctx.method,
        getattr(ctx, "request_id", None),
        traceparent,
    )
    return await call_next(ctx)


mcp._lowlevel_server.middleware.append(_log_requests)


class SalaOut(BaseModel):
    id: str
    nome: str
    capacidade: int
    recursos: list[str]


class ListaDeSalas(BaseModel):
    salas: list[SalaOut]


class ConflitoOut(BaseModel):
    id: str
    inicio: str
    fim: str
    responsavel: str


class Disponibilidade(BaseModel):
    sala: str
    livre: bool
    conflitos: list[ConflitoOut]


class ReservaOut(BaseModel):
    reserva: str | None = None
    reservado: bool = True
    sala: str | None = None
    inicio: str | None = None
    fim: str | None = None
    responsavel: str | None = None
    politica: str | None = None
    motivo: str | None = None


@mcp.tool()
def listar_salas() -> ListaDeSalas:
    """Lista todas as salas com capacidade e recursos."""
    return ListaDeSalas(
        salas=[SalaOut(id=s.id, nome=s.nome, capacidade=s.capacidade, recursos=s.recursos) for s in central.salas.values()]
    )


@mcp.tool()
def consultar_disponibilidade(sala: str, inicio: str, fim: str) -> Disponibilidade:
    """Diz se uma sala esta livre no intervalo, e quais reservas conflitam."""
    inicio_dt, fim_dt = datetime.fromisoformat(inicio), datetime.fromisoformat(fim)
    try:
        central.validar_sala_e_janela(sala, inicio_dt, fim_dt)
    except ErroDominio as exc:
        raise ToolError(str(exc)) from exc
    conflitos = central.conflitos(sala, inicio_dt, fim_dt)
    return Disponibilidade(
        sala=sala,
        livre=not conflitos,
        conflitos=[
            ConflitoOut(id=r.id, inicio=formatar_iso(r.inicio), fim=formatar_iso(r.fim), responsavel=r.responsavel)
            for r in conflitos
        ],
    )


def _tem_elicitation_form(ctx: Context) -> bool:
    caps: ClientCapabilities | None = ctx.client_capabilities
    return bool(caps and caps.elicitation and caps.elicitation.form is not None)


def _erro_capability_faltando() -> MCPError:
    # MCPError, nao ToolError: -32021 e erro de protocolo (JSON-RPC error), nunca isError.
    return MCPError(
        code=MISSING_REQUIRED_CLIENT_CAPABILITY,
        message=f"Client did not declare the form elicitation capability required by resolver '__main__:{CHAVE_ESCOLHA_SALA}'",
        data=MissingRequiredClientCapabilityErrorData(
            required_capabilities=ClientCapabilities(elicitation=ElicitationCapability(form=FormElicitationCapability()))
        ).model_dump(mode="json", by_alias=True),
    )


@mcp.tool()
async def reservar_sala(
    sala: str, inicio: str, fim: str, responsavel: str, ctx: Context
) -> ReservaOut | InputRequiredResult:
    """Reserva uma sala. Se o intervalo estiver ocupado, pergunta qual alternativa usar."""
    inicio_dt, fim_dt = datetime.fromisoformat(inicio), datetime.fromisoformat(fim)
    try:
        central.validar_sala_e_janela(sala, inicio_dt, fim_dt)
    except ErroDominio as exc:
        raise ToolError(str(exc)) from exc

    # Retry: o binding do RequestStateBoundary ja garantiu que os argumentos
    # (sala/inicio/fim/responsavel) sao byte-a-byte os mesmos da chamada que
    # gerou este requestState - nao ha nada "adulteravel" a reconstruir aqui.
    if ctx.request_state is not None:
        resposta = (ctx.input_responses or {}).get(CHAVE_ESCOLHA_SALA)
        if resposta is None:
            raise ToolError("resposta de entrada ausente para a escolha de sala")
        if resposta.action in ("decline", "cancel"):
            return ReservaOut(reservado=False, motivo="recusado")
        sala_escolhida = resposta.content["sala"] if resposta.content else None
        if not sala_escolhida or not central.sala_existe(sala_escolhida):
            raise ToolError(f"Sala inexistente: {sala_escolhida}")
        reserva = central.criar_reserva(sala_escolhida, inicio_dt, fim_dt, responsavel)
        return ReservaOut(
            reserva=reserva.id,
            reservado=True,
            sala=reserva.sala,
            inicio=formatar_iso(reserva.inicio),
            fim=formatar_iso(reserva.fim),
            responsavel=reserva.responsavel,
            politica=POLITICA_VERSAO,
        )

    conflitos = central.conflitos(sala, inicio_dt, fim_dt)
    if not conflitos:
        reserva = central.criar_reserva(sala, inicio_dt, fim_dt, responsavel)
        return ReservaOut(
            reserva=reserva.id,
            reservado=True,
            sala=reserva.sala,
            inicio=formatar_iso(reserva.inicio),
            fim=formatar_iso(reserva.fim),
            responsavel=reserva.responsavel,
            politica=POLITICA_VERSAO,
        )

    alternativas = central.salas_livres(inicio_dt, fim_dt, central.salas[sala].capacidade, excluir=sala)
    if not alternativas:
        raise ToolError("Sem alternativas disponiveis no intervalo")

    if not _tem_elicitation_form(ctx):
        raise _erro_capability_faltando()

    schema = {
        "type": "object",
        "properties": {
            "sala": {
                "type": "string",
                "title": "Sala",
                "description": "Sala alternativa escolhida",
                "enum": [s.id for s in alternativas],
            }
        },
        "required": ["sala"],
    }
    return InputRequiredResult(
        input_requests={
            CHAVE_ESCOLHA_SALA: ElicitRequest(
                params=ElicitRequestFormParams(
                    message="A sala pedida esta ocupada nesse intervalo. Escolha uma alternativa.",
                    requested_schema=schema,
                )
            )
        },
        request_state="ok",
    )


@mcp.resource("politica://uso", mime_type="text/markdown")
def politica_de_uso() -> str:
    """Politica de uso das salas."""
    return ler_politica_markdown()


if __name__ == "__main__":
    mcp.run(transport="streamable-http", host="0.0.0.0", port=7301)
