"""Interpretacao do pedido em formato fixo (sem LLM, sem linguagem natural)."""

from __future__ import annotations

import re
from dataclasses import dataclass

_RESERVAR_RE = re.compile(
    r"^reservar sala=(?P<sala>\S+) inicio=(?P<inicio>\S+) fim=(?P<fim>\S+) responsavel=(?P<responsavel>.+)$"
)
_ESCOLHA_RE = re.compile(r"^escolha=(?P<valor>.+)$")


@dataclass
class PedidoReserva:
    sala: str
    inicio: str
    fim: str
    responsavel: str


@dataclass
class Escolha:
    valor: str

    @property
    def recusa(self) -> bool:
        return self.valor == "recusar"


def interpretar_pedido_inicial(texto: str) -> PedidoReserva | None:
    m = _RESERVAR_RE.match(texto.strip())
    if not m:
        return None
    return PedidoReserva(**m.groupdict())


def interpretar_continuacao(texto: str) -> Escolha | None:
    m = _ESCOLHA_RE.match(texto.strip())
    if not m:
        return None
    return Escolha(valor=m.group("valor"))
