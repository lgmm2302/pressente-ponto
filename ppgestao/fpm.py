"""O CONECTOR DA FPM — o resumo que a FPM Central lê do PresPonto (18/12/2026).

A FPM Central (o painel da FPM Tech Solutions, dona do PresPonto) não entra neste banco: ela LÊ um
resumo assinado, uma vez por competência. É o «conector padrão» dos produtos da FPM, versão 1 —
o mesmo contrato do Redalis, do Primeiro Quem e do PresSign (no ExxenOS: `core/conector_da_fpm.py`).

    GET /fpm/resumo?competencia=AAAA-MM
    X-FPM-Data:       segundos desde 1970
    X-FPM-Assinatura: hex(HMAC-SHA256(segredo, "{data}\\n{competencia}"))

Resposta:

    {"produto": "presponto", "versao": 1, "competencia": "2026-12",
     "clientes": [{"id": "7", "nome": "Loja Teste Ltda", "ativo": true,
                   "valor_mensal": null, "recebido_na_competencia": null}],
     "chamados_abertos": null}

  · CLIENTE é o estabelecimento. ATIVO = bateu ponto na competência (está usando).
  · O PresPonto não cobra: valor e recebido vão null («não sei»), nunca zero. Chamados também.
  · LGPD: nada de CPF, CNPJ, empregado, hash ou chave. Empregador pessoa física (CPF) vai SEM o
    nome — «Empregador pessoa física nº 7» —, porque o nome dele é dado de pessoa.

NASCE DESLIGADO: sem `PONTO_FPM_SEGREDO` (32 caracteres ou mais) a rota responde 404. A assinatura
vale por `JANELA_S` segundos (um pedido velho não é aceito de novo).
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import time
from datetime import date
from typing import Any, Awaitable, Callable, Dict, List, Optional

from fastapi import APIRouter, Header, HTTPException, Query

PRODUTO = "presponto"
VERSAO_DO_CONTRATO = 1
VARIAVEL = "PONTO_FPM_SEGREDO"
SEGREDO_MIN = 32
JANELA_S = 300
_COMPETENCIA = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def segredo(ambiente: Optional[Dict[str, str]] = None) -> Optional[str]:
    amb = os.environ if ambiente is None else ambiente
    s = str(amb.get(VARIAVEL) or "").strip()
    return s if len(s) >= SEGREDO_MIN else None


def assinar(segredo_: str, data: int, competencia: str) -> str:
    return hmac.new(segredo_.encode(), f"{int(data)}\n{competencia}".encode(), hashlib.sha256).hexdigest()


def assinatura_vale(segredo_: str, data: Any, competencia: str, assinatura: Any, agora: int) -> bool:
    try:
        d = int(str(data))
    except (TypeError, ValueError):
        return False
    if abs(agora - d) > JANELA_S or not _COMPETENCIA.match(str(competencia or "")):
        return False
    return hmac.compare_digest(assinar(segredo_, d, competencia), str(assinatura or ""))


def limites(competencia: str):
    a, m = int(competencia[:4]), int(competencia[5:7])
    return date(a, m, 1), date(a + (m == 12), 1 if m == 12 else m + 1, 1)


def resumo(competencia: str, estabelecimentos: List[Dict[str, Any]], usaram: set) -> Dict[str, Any]:
    """`estabelecimentos`: [{id, tipo_identificador, razao_social}]. `usaram`: ids que bateram ponto no mês."""
    clientes = []
    for e in estabelecimentos:
        nome = e["razao_social"] if e["tipo_identificador"] == 1 else f"Empregador pessoa física nº {e['id']}"
        clientes.append({"id": str(e["id"]), "nome": " ".join(str(nome).split())[:160], "ativo": e["id"] in usaram,
                         "valor_mensal": None, "recebido_na_competencia": None})
    return {"produto": PRODUTO, "versao": VERSAO_DO_CONTRATO, "competencia": competencia, "clientes": clientes,
            "chamados_abertos": None}


def roteador(conexao: Callable[[], Any], relogio: Callable[[], float] = time.time,
             ambiente: Optional[Dict[str, str]] = None) -> APIRouter:
    """`conexao`: a dependência do app que entrega uma conexão asyncpg."""
    from fastapi import Depends

    r = APIRouter()

    @r.get("/fpm/resumo")
    async def resumo_da_fpm(competencia: str = Query(..., max_length=7),
                            x_fpm_data: Optional[str] = Header(None), x_fpm_assinatura: Optional[str] = Header(None),
                            conn=Depends(conexao)):
        s = segredo(ambiente)
        if s is None:
            raise HTTPException(404, "Not Found")
        if not assinatura_vale(s, x_fpm_data, competencia, x_fpm_assinatura, int(relogio())):
            raise HTTPException(401, "assinatura da FPM inválida ou vencida")
        de, ate = limites(competencia)
        ests = [dict(x) for x in await conn.fetch(
            "SELECT id, tipo_identificador, razao_social FROM estabelecimentos WHERE criado_em < $1 ORDER BY id",
            _inicio_do_dia(ate))]
        usaram = {x["estabelecimento_id"] for x in await conn.fetch(
            "SELECT DISTINCT estabelecimento_id FROM registros WHERE tipo = 7 AND gravado_em >= $1 AND gravado_em < $2",
            _inicio_do_dia(de), _inicio_do_dia(ate))}
        return resumo(competencia, ests, usaram)

    return r


def _inicio_do_dia(d: date):
    from datetime import datetime, timezone
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
