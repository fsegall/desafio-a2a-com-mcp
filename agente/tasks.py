"""Estado das Tasks A2A em memoria, e a ponte com o MRTR do MCP.

O agente nao decide regra de negocio de sala - so traduz protocolo: o
input_required do MCP vira TASK_STATE_INPUT_REQUIRED aqui, e o requestState
fica guardado associado a Task (nunca exposto numa resposta A2A).
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from typing import Any

SUBMITTED = "TASK_STATE_SUBMITTED"
WORKING = "TASK_STATE_WORKING"
INPUT_REQUIRED = "TASK_STATE_INPUT_REQUIRED"
COMPLETED = "TASK_STATE_COMPLETED"
FAILED = "TASK_STATE_FAILED"
CANCELED = "TASK_STATE_CANCELED"

TERMINAIS = {COMPLETED, FAILED, CANCELED}


def novo_id(prefixo: str) -> str:
    return f"{prefixo}-{secrets.token_hex(6)}"


def mensagem(role: str, texto: str, *, task_id: str | None = None, context_id: str | None = None) -> dict[str, Any]:
    msg: dict[str, Any] = {"messageId": novo_id("msg"), "role": role, "parts": [{"text": texto}]}
    if task_id:
        msg["taskId"] = task_id
    if context_id:
        msg["contextId"] = context_id
    return msg


@dataclass
class PendenciaMRTR:
    """O que o agente precisa lembrar entre o input_required e o retry."""

    chave: str
    request_state: str
    alternativas: list[str]
    pedido_original: dict[str, str]  # sala/inicio/fim/responsavel - reenviados identicos no retry


@dataclass
class Task:
    id: str
    context_id: str
    status_state: str = SUBMITTED
    status_message: dict[str, Any] | None = None
    history: list[dict[str, Any]] = field(default_factory=list)
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    pendencia: PendenciaMRTR | None = None
    trace_id: str | None = None

    def para_wire(self) -> dict[str, Any]:
        status: dict[str, Any] = {"state": self.status_state}
        if self.status_message is not None:
            status["message"] = self.status_message
        return {
            "id": self.id,
            "contextId": self.context_id,
            "status": status,
            "history": self.history,
            "artifacts": self.artifacts,
        }

    def transicionar(self, estado: str, *, mensagem_agente: dict[str, Any] | None = None) -> None:
        self.status_state = estado
        self.status_message = mensagem_agente
        if mensagem_agente is not None:
            self.history.append(mensagem_agente)


class ArmazenDeTasks:
    """Guarda as Tasks da execucao do processo - nao sobrevive a restart, e nao precisa."""

    def __init__(self) -> None:
        self._tasks: dict[str, Task] = {}

    def criar(self) -> Task:
        task = Task(id=novo_id("task"), context_id=novo_id("ctx"))
        self._tasks[task.id] = task
        return task

    def obter(self, task_id: str) -> Task | None:
        return self._tasks.get(task_id)
