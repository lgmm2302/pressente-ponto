"""A rede: a árvore, as lotações e a soma por nó."""
from datetime import date

import pytest
from fastapi.testclient import TestClient

from ppgestao import rede as R
from ptrp import api as api_ptrp
from reppp import api as api_rep
from conftest import CPF_A, CPF_B, CPF_RESP

ADMIN = "chave-admin-de-teste"


def _arv():
    return R.montar_arvore([
        {"id": 1, "tipo": "regional", "nome": "Centro-Oeste", "pai_id": None},
        {"id": 2, "tipo": "unidade", "nome": "Sinop", "pai_id": 1},
        {"id": 3, "tipo": "unidade", "nome": "Cuiabá", "pai_id": 1},
        {"id": 4, "tipo": "setor", "nome": "Caixa", "pai_id": 3},
        {"id": 5, "tipo": "setor", "nome": "Vendas", "pai_id": 3},
        {"id": 6, "tipo": "unidade", "nome": "Avulsa", "pai_id": None},
    ])


def test_taxa_nunca_e_media_de_taxas():
    grande = R.Resumo(pessoas=400, dias_previstos=8000, faltas=800, dias_com_atraso=720)
    pequena = R.Resumo(pessoas=20, dias_previstos=400, faltas=0, dias_com_atraso=0)
    c = R.consolidar(_arv(), {2: pequena, 3: grande})
    reg = c["nos"][0]
    assert reg["nome"] == "Centro-Oeste" and reg["resumo"]["pessoas"] == 420
    assert reg["taxas"]["absenteismo"] == 9.5            # 800 / 8400 — a média simples daria 5,0
    assert reg["taxas"]["assiduidade"] == 90.5
    assert reg["taxas"]["pontualidade"] == round(100 * (7600 - 720) / 7600, 1)
    assert [f["nome"] for f in reg["filhos"]] == ["Cuiabá", "Sinop"]
    assert c["total"]["resumo"]["pessoas"] == 420


def test_setores_somam_na_unidade_sem_contar_duas_vezes():
    caixa, vendas = R.Resumo(pessoas=10, minutos_extras=600), R.Resumo(pessoas=30, minutos_extras=200)
    so_setores = R.consolidar(_arv(), {4: caixa, 5: vendas})
    cuiaba = so_setores["nos"][0]["filhos"][0]
    assert cuiaba["resumo"]["pessoas"] == 40 and cuiaba["taxas"]["extras_por_pessoa"] == 20
    com_a_unidade = R.consolidar(_arv(), {3: R.Resumo(pessoas=41), 4: caixa, 5: vendas})
    assert com_a_unidade["nos"][0]["filhos"][0]["resumo"]["pessoas"] == 41      # vale o da unidade
    assert com_a_unidade["total"]["resumo"]["pessoas"] == 41


def test_sem_dia_previsto_a_taxa_e_vazia_e_a_situacao_5x2():
    assert R.taxas(R.Resumo())["pontualidade"] is None and R.taxas(R.Resumo())["extras_por_pessoa"] is None
    assert R.situacao_5x2(R.Resumo(pessoas=5)) == "adequada"
    assert R.situacao_5x2(R.Resumo(pessoas=5, pessoas_irregulares=2, tem_proposta=True)) == "com_proposta"
    assert R.situacao_5x2(R.Resumo(pessoas=5, pessoas_irregulares=2)) == "sem_proposta"
    c = R.consolidar(_arv(), {2: R.Resumo(pessoas=5), 3: R.Resumo(pessoas=9, pessoas_irregulares=1, tem_proposta=True),
                              6: R.Resumo(pessoas=3, pessoas_irregulares=3)})
    assert c["nos"][0]["unidades"] == {"adequada": 1, "com_proposta": 1, "sem_proposta": 0}
    assert c["total"]["unidades"] == {"adequada": 1, "com_proposta": 1, "sem_proposta": 1}
    assert c["nos"][1]["situacao_5x2"] == "sem_proposta"


def test_cpf():
    assert R.cpf_valido(CPF_A) and not R.cpf_valido("11111111111") and not R.cpf_valido("39053344706")


@pytest.fixture
def clientes(banco, assinador, monkeypatch):
    for k, v in {"PONTO_BANCO": banco, "PONTO_NUMERO_INPI": "512026001234", "PONTO_DESENVOLVEDOR_ID": "11222333000181",
                 "PONTO_CHAVE_ADMINISTRACAO": ADMIN}.items():
        monkeypatch.setenv(k, v)
    with TestClient(api_rep.criar_app(api_rep.Config(), assinador)) as rep, \
            TestClient(api_ptrp.criar_app(api_ptrp.Config(), assinador)) as trat:
        yield rep, trat


def _rede(trat, nome="Rede Teste"):
    r = trat.post("/v1/redes", headers={"X-Chave-Administracao": ADMIN}, json={"nome": nome})
    assert r.status_code == 201, r.text
    return {"X-Chave-Rede": r.json()["chave"]}


def _no(trat, h, **corpo):
    return trat.post("/v1/rede/nos", headers=h, json=corpo)


def test_api_da_rede(clientes):
    rep, trat = clientes
    assert trat.post("/v1/redes", headers={"X-Chave-Administracao": "errada"}, json={"nome": "X"}).status_code == 401
    assert trat.get("/v1/rede", headers={"X-Chave-Rede": "errada"}).status_code == 401
    h = _rede(trat)
    est = rep.post("/v1/estabelecimentos", headers={"X-Chave-Administracao": ADMIN}, json={
        "tipo_identificador": 1, "identificador": "11222333000181", "razao_social": "Loja Teste Ltda",
        "cpf_responsavel": CPF_RESP, "fuso": "America/Cuiaba"}).json()["id"]
    reg = _no(trat, h, tipo="regional", nome="Centro-Oeste").json()["id"]
    uni = _no(trat, h, tipo="unidade", nome="Cuiabá Centro", pai_id=reg, estabelecimento_id=est)
    assert uni.status_code == 201, uni.text
    uni = uni.json()["id"]
    setor = _no(trat, h, tipo="setor", nome="Frente de loja", pai_id=uni).json()["id"]
    # o que a árvore recusa
    assert _no(trat, h, tipo="setor", nome="Solto").status_code == 422                       # setor fora de unidade
    assert _no(trat, h, tipo="setor", nome="Na regional", pai_id=reg).status_code == 422
    assert _no(trat, h, tipo="unidade", nome="Dentro de unidade", pai_id=uni).status_code == 422
    assert _no(trat, h, tipo="regional", nome="Dentro de setor", pai_id=setor).status_code == 422
    assert _no(trat, h, tipo="unidade", nome="Outra", pai_id=reg, estabelecimento_id=est).status_code == 422   # estabelecimento já usado
    assert _no(trat, h, tipo="unidade", nome="Sem REP", pai_id=reg, estabelecimento_id=999999).status_code == 422
    assert _no(trat, h, tipo="setor", nome="frente de LOJA", pai_id=uni).status_code == 422   # nome repetido no mesmo lugar
    assert _no(trat, h, tipo="filial", nome="X").status_code == 422
    # outra rede não enxerga nem pendura nada aqui
    h2 = _rede(trat, "Outra Rede")
    assert trat.get("/v1/rede", headers=h2).json() == []
    assert _no(trat, h2, tipo="setor", nome="Intruso", pai_id=uni).status_code == 422
    assert trat.delete(f"/v1/rede/nos/{setor}", headers=h2).status_code == 422
    # lotações: vale a mais recente até o dia
    assert trat.post("/v1/rede/lotacoes", headers=h, json={"cpf": "123", "no_id": setor, "desde": "2026-12-01"}).status_code == 422
    assert trat.post("/v1/rede/lotacoes", headers=h, json={"cpf": CPF_A, "no_id": reg, "desde": "2026-12-01"}).status_code == 422
    assert trat.post("/v1/rede/lotacoes", headers=h2, json={"cpf": CPF_A, "no_id": setor, "desde": "2026-12-01"}).status_code == 422
    for cpf, no, desde in ((CPF_A, uni, "2026-11-01"), (CPF_A, setor, "2026-12-10"), (CPF_B, setor, "2026-12-01")):
        assert trat.post("/v1/rede/lotacoes", headers=h, json={"cpf": cpf, "no_id": no, "desde": desde}).status_code == 201
    assert trat.get("/v1/rede/lotacoes?dia=2026-12-05", headers=h).json() == {CPF_A: uni, CPF_B: setor}
    assert trat.get("/v1/rede/lotacoes?dia=2026-12-10", headers=h).json() == {CPF_A: setor, CPF_B: setor}
    assert trat.get("/v1/rede/lotacoes?dia=2026-10-01", headers=h).json() == {}
    assert trat.get("/v1/rede/lotacoes?dia=2026-12-10", headers=h2).json() == {}
    # a soma
    c = trat.post("/v1/rede/consolidar", headers=h, json={"por_no": {str(uni): {
        "pessoas": 212, "dias_previstos": 4000, "faltas": 100, "dias_com_atraso": 39, "pessoas_irregulares": 4, "tem_proposta": True}}})
    assert c.status_code == 200, c.text
    d = c.json()
    assert d["total"]["taxas"]["absenteismo"] == 2.5 and d["total"]["unidades"]["com_proposta"] == 1
    assert d["nos"][0]["filhos"][0]["situacao_5x2"] == "com_proposta"
    assert trat.post("/v1/rede/consolidar", headers=h2, json={"por_no": {str(uni): {"pessoas": 1}}}).status_code == 422
    # desativar: de dentro para fora, e a árvore deixa de mostrar
    assert trat.delete(f"/v1/rede/nos/{uni}", headers=h).status_code == 422
    assert trat.delete(f"/v1/rede/nos/{setor}", headers=h).status_code == 204
    assert trat.delete(f"/v1/rede/nos/{uni}", headers=h).status_code == 204
    arv = trat.get("/v1/rede", headers=h).json()
    assert [n["nome"] for n in arv] == ["Centro-Oeste"] and arv[0]["filhos"] == []
    # o estabelecimento fica livre para outra unidade
    assert _no(trat, h, tipo="unidade", nome="Cuiabá Nova", pai_id=reg, estabelecimento_id=est).status_code == 201


def test_a_migracao_cria_as_tabelas_da_rede_antes_das_permissoes(banco, monkeypatch):
    """`permissoes.sql` cita as tabelas gst_*: se a migração não as criar antes, a publicação para no GRANT."""
    import asyncio
    import asyncpg
    from scripts import migrar

    async def limpo():
        c = await asyncpg.connect(banco)
        try:
            await c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
        finally:
            await c.close()

    asyncio.run(limpo())
    monkeypatch.setenv("PONTO_BANCO", banco)
    asyncio.run(migrar.main())

    async def conta():
        c = await asyncpg.connect(banco)
        try:
            return await c.fetchval("SELECT count(*) FROM information_schema.tables WHERE table_name LIKE 'gst_%'")
        finally:
            await c.close()

    assert asyncio.run(conta()) == 3
