"""Dados e regras de negocio da Central de Salas.

Deliberadamente simples: persistencia em memoria, carregada uma vez dos
arquivos JSON do starter. Nao mexer em dados/ - isso aqui so le.
"""

from __future__ import annotations

import itertools
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

DADOS_DIR = Path(__file__).resolve().parent.parent / "dados"

POLITICA_VERSAO = "2026-11-01"
JANELA_INICIO_HORA = 8
JANELA_FIM_HORA = 20
DURACAO_MAXIMA_HORAS = 2
MAX_ALTERNATIVAS = 3

ERRO_SALA = "Sala inexistente: {sala}"
ERRO_JANELA = "Fora da janela de uso: a politica permite reservas entre 08:00 e 20:00"
ERRO_DURACAO = "Duracao acima do limite: a politica permite no maximo 2 horas"
ERRO_INTERVALO = "Intervalo invalido: fim deve ser posterior a inicio"
ERRO_SEM_ALTERNATIVA = "Sem alternativas disponiveis no intervalo"


class ErroDominio(Exception):
    """Erro de execucao de regra de negocio - mensagem exata vai para o cliente."""


@dataclass
class Sala:
    id: str
    nome: str
    capacidade: int
    recursos: list[str]


@dataclass
class Reserva:
    id: str
    sala: str
    inicio: datetime
    fim: datetime
    responsavel: str


def _carregar_salas() -> list[Sala]:
    bruto = json.loads((DADOS_DIR / "salas.json").read_text(encoding="utf-8"))
    return [Sala(**s) for s in bruto]


def _parse_iso(valor: str) -> datetime:
    return datetime.fromisoformat(valor)


def _carregar_reservas() -> list[Reserva]:
    bruto = json.loads((DADOS_DIR / "reservas.json").read_text(encoding="utf-8"))
    return [
        Reserva(id=r["id"], sala=r["sala"], inicio=_parse_iso(r["inicio"]), fim=_parse_iso(r["fim"]), responsavel=r["responsavel"])
        for r in bruto
    ]


def ler_politica_markdown() -> str:
    return (DADOS_DIR / "politica-de-uso.md").read_text(encoding="utf-8")


class CentralDeSalas:
    """Estado em memoria do dominio: salas fixas + reservas mutaveis durante o processo."""

    def __init__(self) -> None:
        self.salas: dict[str, Sala] = {s.id: s for s in _carregar_salas()}
        self.reservas: list[Reserva] = _carregar_reservas()
        self._contador = itertools.count(len(self.reservas) + 1)

    def sala_existe(self, sala_id: str) -> bool:
        return sala_id in self.salas

    def validar_sala_e_janela(self, sala_id: str, inicio: datetime, fim: datetime) -> None:
        if not self.sala_existe(sala_id):
            raise ErroDominio(ERRO_SALA.format(sala=sala_id))
        if fim <= inicio:
            raise ErroDominio(ERRO_INTERVALO)
        tz = ZoneInfo("America/Sao_Paulo")
        inicio_local = inicio.astimezone(tz)
        fim_local = fim.astimezone(tz)
        fim_passa_da_janela = fim_local.hour > JANELA_FIM_HORA or (
            fim_local.hour == JANELA_FIM_HORA and (fim_local.minute > 0 or fim_local.second > 0)
        )
        if inicio_local.hour < JANELA_INICIO_HORA or fim_passa_da_janela:
            raise ErroDominio(ERRO_JANELA)
        if (fim - inicio).total_seconds() > DURACAO_MAXIMA_HORAS * 3600:
            raise ErroDominio(ERRO_DURACAO)

    def conflitos(self, sala_id: str, inicio: datetime, fim: datetime, ignorar_reserva: str | None = None) -> list[Reserva]:
        return [
            r
            for r in self.reservas
            if r.sala == sala_id and r.id != ignorar_reserva and inicio < r.fim and fim > r.inicio
        ]

    def salas_livres(self, inicio: datetime, fim: datetime, capacidade_minima: int, excluir: str) -> list[Sala]:
        livres = [
            s
            for s in self.salas.values()
            if s.id != excluir and s.capacidade >= capacidade_minima and not self.conflitos(s.id, inicio, fim)
        ]
        livres.sort(key=lambda s: (s.capacidade, s.id))
        return livres[:MAX_ALTERNATIVAS]

    def criar_reserva(self, sala_id: str, inicio: datetime, fim: datetime, responsavel: str) -> Reserva:
        reserva = Reserva(id=f"res-{next(self._contador):04d}", sala=sala_id, inicio=inicio, fim=fim, responsavel=responsavel)
        self.reservas.append(reserva)
        return reserva


def formatar_iso(dt: datetime) -> str:
    return dt.isoformat()
