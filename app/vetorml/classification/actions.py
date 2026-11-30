"""Contrato da camada de execução de ações (fora do escopo da VETORML-03).

O VetorML classifica e decide; quem age é a aplicação consumidora (ou, no futuro, uma política explícita aprovada).
Nenhuma implementação é registrada aqui e a API nunca chama esta camada: uma classificação não exclui mensagens,
não responde e não dispara automações.
"""

from __future__ import annotations

from typing import Protocol

from vetorml.classification.decision import Decision


class ActionPolicy(Protocol):
    """Política futura que transforma uma decisão em ação sugerida. Deve ser idempotente e auditável."""

    name: str

    def suggest(self, application: str, tenant_id: str, decision: Decision) -> list[str]: ...


REGISTERED_POLICIES: tuple[ActionPolicy, ...] = ()
