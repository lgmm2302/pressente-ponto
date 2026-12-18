"""O conector da FPM: o resumo assinado que a FPM Central lê (18/12/2026). Ver `ppgestao/fpm.py`."""
import time
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from ppgestao import fpm
from ptrp import api as api_ptrp
from reppp import api as api_rep
from conftest import CPF_A, CPF_RESP

ADMIN = "chave-admin-de-teste"
SEGREDO = "s" * 40


@pytest.fixture
def clientes(banco, assinador, monkeypatch):
    for k, v in {"PONTO_BANCO": banco, "PONTO_NUMERO_INPI": "512026001234", "PONTO_DESENVOLVEDOR_ID": "11222333000181",
                 "PONTO_CHAVE_ADMINISTRACAO": ADMIN, "PONTO_DESENVOLVEDOR_RAZAO": "FPM Tech Solutions Ltda",
                 "PONTO_DESENVOLVEDOR_EMAIL": "contato@exemplo.com.br", "PONTO_FPM_SEGREDO": SEGREDO}.items():
        monkeypatch.setenv(k, v)
    with TestClient(api_rep.criar_app(api_rep.Config(), assinador)) as rep, \
            TestClient(api_ptrp.criar_app(api_ptrp.Config(), assinador)) as trat:
        yield rep, trat


def _assinado(comp, agora=None, segredo=SEGREDO):
    t = int(agora if agora is not None else time.time())
    return {"X-FPM-Data": str(t), "X-FPM-Assinatura": fpm.assinar(segredo, t, comp)}


def _comp_de_agora():
    return datetime.now(timezone.utc).strftime("%Y-%m")


def test_resumo_assinado_sem_dado_de_pessoa(clientes):
    rep, trat = clientes
    r = rep.post("/v1/estabelecimentos", headers={"X-Chave-Administracao": ADMIN}, json={
        "tipo_identificador": 1, "identificador": "11222333000181", "razao_social": "Colégio   Aurora Ltda",
        "cpf_responsavel": CPF_RESP, "fuso": "America/Cuiaba"})
    h = {"X-Chave-Estabelecimento": r.json()["chave"]}
    rep.post("/v1/estabelecimentos", headers={"X-Chave-Administracao": ADMIN}, json={
        "tipo_identificador": 2, "identificador": CPF_RESP, "razao_social": "Fulano de Tal",
        "cpf_responsavel": CPF_RESP, "fuso": "America/Cuiaba"})
    assert rep.post("/v1/empregados", headers=h, json={"cpf": CPF_A, "nome": "Ana", "cpf_responsavel": CPF_RESP}).status_code == 201
    assert rep.post("/v1/marcacoes", headers=h, json={"cpf": CPF_A, "coletor": 2}).status_code in (200, 201)
    comp = _comp_de_agora()
    r = trat.get("/fpm/resumo", params={"competencia": comp}, headers=_assinado(comp))
    assert r.status_code == 200, r.text
    corpo = r.json()
    assert corpo["produto"] == "presponto" and corpo["versao"] == 1 and corpo["competencia"] == comp
    assert set(corpo) == {"produto", "versao", "competencia", "clientes", "chamados_abertos"}
    nomes = {c["nome"]: c for c in corpo["clientes"]}
    assert nomes["Colégio Aurora Ltda"]["ativo"] is True
    pf = [c for c in corpo["clientes"] if c["nome"].startswith("Empregador pessoa física nº ")]
    assert len(pf) == 1 and pf[0]["ativo"] is False, "o empregador pessoa física vai sem o nome"
    assert all(set(c) == {"id", "nome", "ativo", "valor_mensal", "recebido_na_competencia"} for c in corpo["clientes"])
    assert all(c["valor_mensal"] is None and c["recebido_na_competencia"] is None for c in corpo["clientes"])
    texto = r.text
    assert CPF_A not in texto and CPF_RESP not in texto and "11222333000181" not in texto and "Fulano" not in texto


def test_assinatura_errada_velha_ou_de_outra_competencia(clientes):
    _, trat = clientes
    comp = _comp_de_agora()
    assert trat.get("/fpm/resumo", params={"competencia": comp}).status_code == 401
    assert trat.get("/fpm/resumo", params={"competencia": comp}, headers=_assinado(comp, segredo="x" * 40)).status_code == 401
    assert trat.get("/fpm/resumo", params={"competencia": comp}, headers=_assinado(comp, time.time() - fpm.JANELA_S - 60)).status_code == 401
    assert trat.get("/fpm/resumo", params={"competencia": comp}, headers=_assinado("2020-01")).status_code == 401
    assert trat.get("/fpm/resumo", params={"competencia": "2026-13"}, headers=_assinado("2026-13")).status_code == 401


def test_nasce_desligado(banco, assinador, monkeypatch):
    for k, v in {"PONTO_BANCO": banco, "PONTO_NUMERO_INPI": "512026001234", "PONTO_DESENVOLVEDOR_ID": "11222333000181",
                 "PONTO_CHAVE_ADMINISTRACAO": ADMIN}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("PONTO_FPM_SEGREDO", raising=False)
    with TestClient(api_ptrp.criar_app(api_ptrp.Config(), assinador)) as trat:
        comp = _comp_de_agora()
        assert trat.get("/fpm/resumo", params={"competencia": comp}, headers=_assinado(comp)).status_code == 404
    monkeypatch.setenv("PONTO_FPM_SEGREDO", "curto")
    with TestClient(api_ptrp.criar_app(api_ptrp.Config(), assinador)) as trat:
        assert trat.get("/fpm/resumo", params={"competencia": comp}, headers=_assinado(comp, segredo="curto")).status_code == 404


def test_o_contrato_e_o_mesmo_da_central():
    # O mesmo cálculo de `core/conector_da_fpm.assinar` no ExxenOS (contrato versão 1).
    import hashlib
    import hmac
    esperado = hmac.new(b"k" * 32, b"1800000000\n2026-12", hashlib.sha256).hexdigest()
    assert fpm.assinar("k" * 32, 1800000000, "2026-12") == esperado
    assert fpm.limites("2026-12")[1].isoformat() == "2027-01-01"
