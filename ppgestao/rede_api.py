"""A API da rede — a árvore e a soma, para o painel do PresPonto.

    POST   /v1/redes                 (X-Chave-Administracao)  cria a rede; a chave aparece só aqui
    GET    /v1/rede                  a árvore ativa
    POST   /v1/rede/nos              cria regional, unidade ou setor
    DELETE /v1/rede/nos/{id}         desativa (a história fica)
    POST   /v1/rede/lotacoes         lota uma pessoa numa unidade ou setor, a partir de uma data
    GET    /v1/rede/lotacoes?dia=    quem está onde no dia
    POST   /v1/rede/consolidar       recebe o resumo de cada unidade e devolve a soma por nó

As rotas de /v1/rede pedem `X-Chave-Rede`. Uma rede nunca enxerga o nó de outra.
"""
from __future__ import annotations

import hmac
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from . import rede as R


class NovaRede(BaseModel):
    nome: str


class NovoNo(BaseModel):
    tipo: str
    nome: str
    pai_id: Optional[int] = None
    estabelecimento_id: Optional[int] = None


class NovaLotacao(BaseModel):
    cpf: str
    no_id: int
    desde: date


class ResumoIn(BaseModel):
    pessoas: int = Field(0, ge=0)
    dias_previstos: int = Field(0, ge=0)
    dias_com_atraso: int = Field(0, ge=0)
    faltas: int = Field(0, ge=0)
    minutos_previstos: int = Field(0, ge=0)
    minutos_trabalhados: int = Field(0, ge=0)
    minutos_extras: int = Field(0, ge=0)
    banco_a_vencer: int = Field(0, ge=0)
    pessoas_irregulares: int = Field(0, ge=0)
    tem_proposta: bool = False


class Consolidacao(BaseModel):
    por_no: dict[int, ResumoIn]


def roteador(conexao, chave_admin: str) -> APIRouter:
    r = APIRouter()

    def administracao(x_chave_administracao: str = Header(...)) -> None:
        if not chave_admin or not hmac.compare_digest(x_chave_administracao, chave_admin):
            raise HTTPException(401, "chave de administração inválida")

    async def rede(x_chave_rede: str = Header(...), conn=Depends(conexao)) -> int:
        rid = await R.rede_da_chave(conn, x_chave_rede)
        if rid is None:
            raise HTTPException(401, "chave da rede inválida")
        return rid

    async def faz(coro):
        try:
            return await coro
        except R.Recusado as e:
            raise HTTPException(422, str(e))

    @r.post("/v1/redes", dependencies=[Depends(administracao)], status_code=201)
    async def criar_rede(b: NovaRede, conn=Depends(conexao)):
        return await faz(R.criar_rede(conn, b.nome))

    @r.get("/v1/rede")
    async def arvore(rid: int = Depends(rede), conn=Depends(conexao)):
        return R.consolidar(R.montar_arvore(await R.nos_ativos(conn, rid)), {})["nos"]

    @r.post("/v1/rede/nos", status_code=201)
    async def criar_no(b: NovoNo, rid: int = Depends(rede), conn=Depends(conexao)):
        return await faz(R.criar_no(conn, rid, tipo=b.tipo, nome=b.nome, pai_id=b.pai_id, estabelecimento_id=b.estabelecimento_id))

    @r.delete("/v1/rede/nos/{no_id}", status_code=204)
    async def desativar_no(no_id: int, rid: int = Depends(rede), conn=Depends(conexao)):
        await faz(R.desativar_no(conn, rid, no_id))

    @r.post("/v1/rede/lotacoes", status_code=201)
    async def lotar(b: NovaLotacao, rid: int = Depends(rede), conn=Depends(conexao)):
        return await faz(R.lotar(conn, rid, cpf=b.cpf, no_id=b.no_id, desde=b.desde))

    @r.get("/v1/rede/lotacoes")
    async def lotacoes(dia: date, rid: int = Depends(rede), conn=Depends(conexao)):
        return await R.lotacoes_em(conn, rid, dia)

    @r.post("/v1/rede/consolidar")
    async def consolidar(b: Consolidacao, rid: int = Depends(rede), conn=Depends(conexao)):
        nos = await R.nos_ativos(conn, rid)
        conhecidos = {n["id"] for n in nos}
        fora = sorted(set(b.por_no) - conhecidos)
        if fora:
            raise HTTPException(422, f"nó desconhecido nesta rede: {fora[0]}")
        return R.consolidar(R.montar_arvore(nos), {k: R.Resumo(**v.model_dump()) for k, v in b.por_no.items()})

    return r
