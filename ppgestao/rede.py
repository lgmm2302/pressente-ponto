"""A rede: empresa → regionais → unidades → setores (16/12/2026).

A gestão nasceu sem estado e por estabelecimento. Uma rede de lojas precisa de
uma coisa que ninguém mais guarda: a ÁRVORE — que unidade é de qual regional,
que setor é de qual unidade, quem está lotado onde — e a soma dos números de
baixo para cima. É só isso que mora aqui (tabelas `gst_*`); marcação, escala e
espelho continuam no REP-P e no tratamento.

Regras:
  · regional fica na raiz ou dentro de outra regional; unidade, na raiz ou numa
    regional; setor, só dentro de uma unidade;
  · uma unidade pode apontar para UM estabelecimento do REP-P, e um
    estabelecimento serve a uma unidade só;
  · nó não se apaga: desativa-se (a história fica); nó com filho ativo não desativa;
  · lotação é sempre registro novo, com a data em que passa a valer — vale a
    mais recente até o dia consultado;
  · na soma, taxa NUNCA é média de taxas: soma-se o numerador e o denominador
    (uma loja de 400 pessoas pesa mais do que uma de 20).

A chave da rede (`X-Chave-Rede`) nasce no cadastro e só o hash fica no banco.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass, field
from datetime import date
from typing import Iterable, Optional

TIPOS = ("regional", "unidade", "setor")
PAIS_ACEITOS = {"regional": (None, "regional"), "unidade": (None, "regional"), "setor": ("unidade",)}

ESQUEMA = """
CREATE TABLE IF NOT EXISTS gst_redes (
    id          BIGSERIAL PRIMARY KEY,
    nome        TEXT NOT NULL,
    chave_hash  TEXT NOT NULL UNIQUE,
    criada_em   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS gst_nos (
    id                  BIGSERIAL PRIMARY KEY,
    rede_id             BIGINT NOT NULL REFERENCES gst_redes(id),
    pai_id              BIGINT REFERENCES gst_nos(id),
    tipo                TEXT NOT NULL CHECK (tipo IN ('regional', 'unidade', 'setor')),
    nome                TEXT NOT NULL,
    estabelecimento_id  BIGINT,
    criado_em           TIMESTAMPTZ NOT NULL DEFAULT now(),
    desativado_em       TIMESTAMPTZ,
    CHECK (estabelecimento_id IS NULL OR tipo = 'unidade')
);
CREATE UNIQUE INDEX IF NOT EXISTS gst_nos_estabelecimento ON gst_nos (estabelecimento_id)
    WHERE estabelecimento_id IS NOT NULL AND desativado_em IS NULL;
CREATE INDEX IF NOT EXISTS gst_nos_rede ON gst_nos (rede_id, pai_id);
CREATE TABLE IF NOT EXISTS gst_lotacoes (
    id         BIGSERIAL PRIMARY KEY,
    rede_id    BIGINT NOT NULL REFERENCES gst_redes(id),
    no_id      BIGINT NOT NULL REFERENCES gst_nos(id),
    cpf        TEXT NOT NULL,
    desde      DATE NOT NULL,
    criada_em  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS gst_lotacoes_cpf ON gst_lotacoes (rede_id, cpf, desde DESC, id DESC);
"""


class Recusado(ValueError):
    """Pedido que não vira registro. Nada foi gravado."""


def hash_da_chave(chave: str) -> str:
    return hashlib.sha256(chave.encode()).hexdigest()


def cpf_valido(cpf: str) -> bool:
    d = "".join(ch for ch in str(cpf or "") if ch.isdigit())
    if len(d) != 11 or d == d[0] * 11:
        return False
    for k in (9, 10):
        if (sum(int(d[i]) * (k + 1 - i) for i in range(k)) * 10) % 11 % 10 != int(d[k]):
            return False
    return True


# ── a soma, pura ─────────────────────────────────────────────────────────────

@dataclass
class Resumo:
    """Os números de UMA unidade (ou setor) no período — sempre contagens, nunca taxas."""
    pessoas: int = 0
    dias_previstos: int = 0
    dias_com_atraso: int = 0
    faltas: int = 0                    # dias previstos sem trabalho e sem abono
    minutos_previstos: int = 0
    minutos_trabalhados: int = 0
    minutos_extras: int = 0
    banco_a_vencer: int = 0            # minutos de crédito que vencem no horizonte pedido
    pessoas_irregulares: int = 0       # com problema legal na escala (folgas, 42 h, interjornada, dias seguidos)
    tem_proposta: bool = False         # já existe escala proposta que resolve

    def mais(self, o: "Resumo") -> "Resumo":
        return Resumo(*(getattr(self, c) + getattr(o, c) for c in CAMPOS_DE_SOMA), tem_proposta=False)


CAMPOS_DE_SOMA = ("pessoas", "dias_previstos", "dias_com_atraso", "faltas", "minutos_previstos",
                  "minutos_trabalhados", "minutos_extras", "banco_a_vencer", "pessoas_irregulares")


def _pct(a: int, b: int) -> Optional[float]:
    return round(100.0 * a / b, 1) if b > 0 else None


def taxas(r: Resumo) -> dict:
    """As taxas do nó, do numerador e do denominador somados. Sem dia previsto, a taxa é None (não «100%»)."""
    presentes = r.dias_previstos - r.faltas
    return {
        "pontualidade": _pct(presentes - r.dias_com_atraso, presentes),
        "assiduidade": _pct(presentes, r.dias_previstos),
        "absenteismo": _pct(r.faltas, r.dias_previstos),
        "cumprimento": _pct(r.minutos_trabalhados, r.minutos_previstos),
        "extras_por_pessoa": round(r.minutos_extras / r.pessoas) if r.pessoas > 0 else None,
    }


def situacao_5x2(r: Resumo) -> str:
    """Como a unidade está diante da escala 5x2: sem pessoa irregular é «adequada»; com irregular e
    escala proposta que resolve, «com_proposta»; senão, «sem_proposta»."""
    if r.pessoas_irregulares <= 0:
        return "adequada"
    return "com_proposta" if r.tem_proposta else "sem_proposta"


@dataclass
class No:
    id: int
    tipo: str
    nome: str
    pai_id: Optional[int] = None
    estabelecimento_id: Optional[int] = None
    filhos: list["No"] = field(default_factory=list)


def montar_arvore(linhas: Iterable[dict]) -> list[No]:
    """As raízes, com os filhos por ordem de nome. Nó cujo pai não veio (desativado) sobe para a raiz."""
    nos = {l["id"]: No(l["id"], l["tipo"], l["nome"], l.get("pai_id"), l.get("estabelecimento_id")) for l in linhas}
    raizes: list[No] = []
    for n in nos.values():
        pai = nos.get(n.pai_id) if n.pai_id is not None else None
        (pai.filhos if pai else raizes).append(n)
    for n in nos.values():
        n.filhos.sort(key=lambda x: (TIPOS.index(x.tipo), x.nome.casefold(), x.id))
    raizes.sort(key=lambda x: (TIPOS.index(x.tipo), x.nome.casefold(), x.id))
    return raizes


def consolidar(raizes: list[No], por_no: dict[int, Resumo]) -> dict:
    """A soma de baixo para cima. `por_no` traz o resumo de cada UNIDADE (ou de cada setor; quando a
    unidade tem resumo próprio, vale o dela e os setores não somam de novo — ninguém conta duas vezes).

    Devolve {"total": …, "nos": [árvore com resumo, taxas e a contagem de unidades por situação 5x2]}."""
    def visitar(n: No) -> tuple[dict, Resumo, dict]:
        filhos = [visitar(f) for f in n.filhos]
        contagem = {"adequada": 0, "com_proposta": 0, "sem_proposta": 0}
        if n.id in por_no and n.tipo != "regional":
            soma = por_no[n.id]
        else:
            soma = Resumo()
            for _, r, _c in filhos:
                soma = soma.mais(r)
        for _, _r, c in filhos:
            for k in contagem:
                contagem[k] += c[k]
        saida = {"id": n.id, "tipo": n.tipo, "nome": n.nome, "resumo": _campos(soma), "taxas": taxas(soma)}
        if n.tipo == "unidade":
            sit = situacao_5x2(soma)
            contagem = {k: int(k == sit) for k in contagem}
            saida["situacao_5x2"] = sit
        else:
            saida["unidades"] = dict(contagem)
        saida["filhos"] = [f for f, _, _ in filhos]
        return saida, soma, contagem

    total, contagem, nos = Resumo(), {"adequada": 0, "com_proposta": 0, "sem_proposta": 0}, []
    for raiz in raizes:
        s, r, c = visitar(raiz)
        nos.append(s)
        total = total.mais(r)
        for k in contagem:
            contagem[k] += c[k]
    return {"total": {"resumo": _campos(total), "taxas": taxas(total), "unidades": contagem}, "nos": nos}


def _campos(r: Resumo) -> dict:
    return {c: getattr(r, c) for c in CAMPOS_DE_SOMA}


# ── o banco ──────────────────────────────────────────────────────────────────

async def criar_esquema(conn) -> None:
    await conn.execute(ESQUEMA)


async def criar_rede(conn, nome: str) -> dict:
    nome = (nome or "").strip()
    if len(nome) < 2:
        raise Recusado("informe o nome da rede")
    chave = secrets.token_urlsafe(32)
    rid = await conn.fetchval("INSERT INTO gst_redes (nome, chave_hash) VALUES ($1, $2) RETURNING id", nome, hash_da_chave(chave))
    return {"id": rid, "nome": nome, "chave": chave}


async def rede_da_chave(conn, chave: str) -> Optional[int]:
    h = hash_da_chave(chave or "")
    linha = await conn.fetchrow("SELECT id, chave_hash FROM gst_redes WHERE chave_hash = $1", h)
    return linha["id"] if linha and hmac.compare_digest(linha["chave_hash"], h) else None


async def criar_no(conn, rede_id: int, *, tipo: str, nome: str, pai_id: Optional[int] = None,
                   estabelecimento_id: Optional[int] = None) -> dict:
    nome = (nome or "").strip()
    if tipo not in TIPOS:
        raise Recusado("tipo deve ser regional, unidade ou setor")
    if len(nome) < 2:
        raise Recusado("informe o nome")
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext('gst_rede'), $1::int)", int(rede_id) % 2_000_000_000)
        tipo_do_pai = None
        if pai_id is not None:
            pai = await conn.fetchrow("SELECT tipo, desativado_em FROM gst_nos WHERE id = $1 AND rede_id = $2", pai_id, rede_id)
            if pai is None or pai["desativado_em"] is not None:
                raise Recusado("o nó de cima não existe nesta rede")
            tipo_do_pai = pai["tipo"]
        if tipo_do_pai not in PAIS_ACEITOS[tipo]:
            raise Recusado({"regional": "regional fica na raiz ou dentro de outra regional",
                            "unidade": "unidade fica na raiz ou dentro de uma regional",
                            "setor": "setor fica dentro de uma unidade"}[tipo])
        if estabelecimento_id is not None:
            if tipo != "unidade":
                raise Recusado("só a unidade aponta para um estabelecimento")
            if await conn.fetchval("SELECT 1 FROM estabelecimentos WHERE id = $1", estabelecimento_id) is None:
                raise Recusado("estabelecimento desconhecido")
            if await conn.fetchval("SELECT 1 FROM gst_nos WHERE estabelecimento_id = $1 AND desativado_em IS NULL", estabelecimento_id):
                raise Recusado("este estabelecimento já pertence a uma unidade")
        if await conn.fetchval("SELECT 1 FROM gst_nos WHERE rede_id = $1 AND pai_id IS NOT DISTINCT FROM $2 AND tipo = $3"
                               " AND lower(nome) = lower($4) AND desativado_em IS NULL", rede_id, pai_id, tipo, nome):
            raise Recusado("já existe um nó com este nome neste lugar")
        nid = await conn.fetchval("INSERT INTO gst_nos (rede_id, pai_id, tipo, nome, estabelecimento_id) VALUES ($1,$2,$3,$4,$5) RETURNING id",
                                  rede_id, pai_id, tipo, nome, estabelecimento_id)
    return {"id": nid, "tipo": tipo, "nome": nome, "pai_id": pai_id, "estabelecimento_id": estabelecimento_id}


async def desativar_no(conn, rede_id: int, no_id: int) -> None:
    async with conn.transaction():
        n = await conn.fetchrow("SELECT desativado_em FROM gst_nos WHERE id = $1 AND rede_id = $2 FOR UPDATE", no_id, rede_id)
        if n is None:
            raise Recusado("nó desconhecido nesta rede")
        if n["desativado_em"] is not None:
            return
        if await conn.fetchval("SELECT 1 FROM gst_nos WHERE pai_id = $1 AND desativado_em IS NULL", no_id):
            raise Recusado("desative antes o que está dentro deste nó")
        await conn.execute("UPDATE gst_nos SET desativado_em = now() WHERE id = $1", no_id)


async def nos_ativos(conn, rede_id: int) -> list[dict]:
    return [dict(l) for l in await conn.fetch(
        "SELECT id, pai_id, tipo, nome, estabelecimento_id FROM gst_nos WHERE rede_id = $1 AND desativado_em IS NULL ORDER BY id", rede_id)]


async def lotar(conn, rede_id: int, *, cpf: str, no_id: int, desde: date) -> dict:
    d = "".join(ch for ch in str(cpf or "") if ch.isdigit())
    if not cpf_valido(d):
        raise Recusado("CPF inválido")
    n = await conn.fetchrow("SELECT tipo, desativado_em FROM gst_nos WHERE id = $1 AND rede_id = $2", no_id, rede_id)
    if n is None or n["desativado_em"] is not None:
        raise Recusado("nó desconhecido nesta rede")
    if n["tipo"] == "regional":
        raise Recusado("a pessoa é lotada numa unidade ou num setor")
    lid = await conn.fetchval("INSERT INTO gst_lotacoes (rede_id, no_id, cpf, desde) VALUES ($1,$2,$3,$4) RETURNING id", rede_id, no_id, d, desde)
    return {"id": lid, "cpf": d, "no_id": no_id, "desde": desde.isoformat()}


async def lotacoes_em(conn, rede_id: int, dia: date) -> dict[str, int]:
    """CPF → nó em que a pessoa está lotada no dia: a lotação mais recente que já vale (empate: a gravada por último)."""
    linhas = await conn.fetch(
        "SELECT DISTINCT ON (cpf) cpf, no_id FROM gst_lotacoes WHERE rede_id = $1 AND desde <= $2 ORDER BY cpf, desde DESC, id DESC",
        rede_id, dia)
    return {l["cpf"]: l["no_id"] for l in linhas}
