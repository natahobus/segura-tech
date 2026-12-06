#!/usr/bin/env python3
"""Testes das funcionalidades do PD2: notificações, alertas de prazo, ficha do
cliente, aviso de duplicidade, remoção de anexo, usuários e indicadores.

Uso (com o servidor rodando e SEED_DEMO_DATA=1):
    python scripts/test_funcionalidades.py

Rode ANTES do test_permissoes.py, que deixa o usuário "sinistro" bloqueado
por 5 minutos no final.
"""

from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_permissoes import USERS, assert_status, request_json, upload  # noqa: E402

PDF = b'%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF'
CPF_CLIENTE = '529.982.247-25'


def login(username, password):
    status, data = request_json('POST', '/api/login', payload={'username': username, 'password': password})
    assert_status(f'login {username}', status, 200)
    return data['token']


def confere(rotulo, condicao, detalhe=''):
    if not condicao:
        raise AssertionError(f'{rotulo} {detalhe}'.strip())


def notificacoes(token):
    status, data = request_json('GET', '/api/notificacoes', token=token)
    assert_status('GET /api/notificacoes', status, 200)
    return data


def main() -> None:
    tk = {perfil: login(perfil, senha) for perfil, senha in USERS.items()}
    tv, te, ts, tg = tk['vendedor'], tk['emissao'], tk['sinistro'], tk['gestor']
    sufixo = str(int(time.time()))[-6:]

    # ── Notificações: proposta enviada -> emissão; devolvida -> vendedor ──
    base_emissao = notificacoes(te)['naoLidas']
    status, prop = request_json('POST', '/api/propostas', token=tv, payload={
        'client': f'Cliente Notif {sufixo}', 'cpf': CPF_CLIENTE, 'insurer': 'Porto Seguro', 'type': 'Automóvel'})
    assert_status('criar proposta', status, 201)
    status, _ = request_json('POST', f"/api/propostas/{prop['id']}/send", token=tv)
    assert_status('enviar proposta', status, 200)
    dados = notificacoes(te)
    confere('emissão recebeu aviso da proposta', dados['naoLidas'] == base_emissao + 1, str(dados['naoLidas']))
    confere('link da notificação aponta para a proposta', dados['itens'][0]['link'] == f"proposta:{prop['id']}")
    confere('vendedor não recebe aviso da própria ação',
            all(n['link'] != f"proposta:{prop['id']}" for n in notificacoes(tv)['itens']))

    base_vendedor = notificacoes(tv)['naoLidas']
    status, _ = request_json('POST', f"/api/propostas/{prop['id']}/reject", token=te,
                             payload={'reason': 'Erro cadastral', 'notes': 'CPF divergente'})
    assert_status('devolver proposta', status, 200)
    dados = notificacoes(tv)
    confere('vendedor recebeu aviso da devolução', dados['naoLidas'] == base_vendedor + 1)
    confere('aviso traz o motivo', 'Erro cadastral' in dados['itens'][0]['message'])

    # marcar como lida: uma e todas; não pode marcar a de outra pessoa
    nid = dados['itens'][0]['id']
    status, _ = request_json('POST', f'/api/notificacoes/{nid}/lida', token=te)
    assert_status('marcar notificação de outra pessoa', status, 404)
    status, _ = request_json('POST', f'/api/notificacoes/{nid}/lida', token=tv)
    assert_status('marcar notificação como lida', status, 200)
    confere('contador baixou', notificacoes(tv)['naoLidas'] == base_vendedor)
    request_json('POST', '/api/notificacoes/lidas', token=te)
    confere('marcar todas como lidas', notificacoes(te)['naoLidas'] == 0)

    # ── Sinistro: envio -> agente; pendência -> vendedor; anexo removível ──
    status, sin = request_json('POST', '/api/sinistros', token=tv, payload={
        'policyNumber': '0009821-4', 'client': f'Cliente Notif {sufixo}', 'cpf': CPF_CLIENTE,
        'description': 'Colisão leve', 'sinistroDate': '2026-12-01'})
    assert_status('criar sinistro', status, 201)
    status, raw = upload(f"/api/sinistros/{sin['id']}/attachments", tv, 'bo.pdf', PDF, 'B.O.')
    assert_status('anexar', status, 201)
    status, raw = upload(f"/api/sinistros/{sin['id']}/attachments", tv, 'errado.pdf', PDF, 'Outros')
    assert_status('anexar segundo', status, 201)
    status, det = request_json('GET', f"/api/sinistros/{sin['id']}", token=tv)
    errado = next(a for a in det['attachments'] if a['originalName'] == 'errado.pdf')
    status, _ = request_json('DELETE', f"/api/sinistros/{sin['id']}/attachments/{errado['id']}", token=tv)
    assert_status('vendedor remove anexo do rascunho', status, 200)
    status, det = request_json('GET', f"/api/sinistros/{sin['id']}", token=tv)
    confere('anexo removido', all(a['originalName'] != 'errado.pdf' for a in det['attachments']))
    confere('remoção registrada no histórico', any('Documento removido' in h['event'] for h in det['history']))

    base_agente = notificacoes(ts)['naoLidas']
    status, _ = request_json('POST', f"/api/sinistros/{sin['id']}/enviar", token=tv)
    assert_status('enviar sinistro', status, 200)
    confere('agente recebeu aviso do sinistro', notificacoes(ts)['naoLidas'] == base_agente + 1)

    bo = det['attachments'][0]
    status, _ = request_json('DELETE', f"/api/sinistros/{sin['id']}/attachments/{bo['id']}", token=tv)
    assert_status('vendedor não remove anexo depois de enviar', status, 403)
    status, _ = request_json('DELETE', f"/api/sinistros/{sin['id']}/attachments/{bo['id']}", token=te)
    assert_status('emissão não remove anexo', status, 403)

    request_json('POST', f"/api/sinistros/{sin['id']}/assumir", token=ts)
    base_vendedor = notificacoes(tv)['naoLidas']
    status, _ = request_json('POST', f"/api/sinistros/{sin['id']}/pendencia", token=ts, payload={'motivo': 'Falta CNH'})
    assert_status('pendência', status, 200)
    dados = notificacoes(tv)
    confere('vendedor recebeu aviso da pendência', dados['naoLidas'] == base_vendedor + 1)
    confere('aviso da pendência traz o motivo', 'Falta CNH' in dados['itens'][0]['message'])

    # ── Alertas de prazo ──
    status, alertas = request_json('GET', '/api/alertas', token=tv)
    assert_status('alertas do vendedor', status, 200)
    tipos = {a['tipo'] for a in alertas}
    confere('vendedor vê renovação vencida/vencendo', 'renovacao' in tipos, str(tipos))
    confere('vendedor vê documento pendente do sinistro',
            any(a['link'] == f"sinistro:{sin['id']}" for a in alertas))
    confere('vendedor vê proposta devolvida para corrigir',
            any(a['tipo'] == 'proposta' for a in alertas))
    status, alertas_e = request_json('GET', '/api/alertas', token=te)
    assert_status('alertas da emissão', status, 200)
    confere('emissão não vê alertas de renovação', all(a['tipo'] != 'renovacao' for a in alertas_e))
    status, alertas_g = request_json('GET', '/api/alertas', token=tg)
    confere('gestor vê renovações de todos', any(a['tipo'] == 'renovacao' for a in alertas_g))

    # ── Ficha do cliente e duplicidade ──
    cpf_digitos = CPF_CLIENTE.replace('.', '').replace('-', '')
    status, ficha = request_json('GET', f'/api/clientes/{cpf_digitos}/ficha', token=tv)
    assert_status('ficha do cliente (vendedor)', status, 200)
    confere('ficha traz propostas e sinistros', ficha['propostas'] and ficha['sinistros'])
    confere('ficha traz histórico', len(ficha['historico']) > 0)
    status, ficha_e = request_json('GET', f'/api/clientes/{cpf_digitos}/ficha', token=te)
    assert_status('ficha do cliente (emissão)', status, 200)
    confere('emissão não vê sinistros na ficha', ficha_e['sinistros'] == [])
    status, _ = request_json('GET', '/api/clientes/12345678900/ficha', token=tv)
    assert_status('ficha com CPF inválido', status, 400)
    status, abertos = request_json('GET', f'/api/clientes/{cpf_digitos}/abertos', token=tv)
    assert_status('duplicidade', status, 200)
    confere('duplicidade acha a proposta aberta', any(p['id'] == prop['id'] for p in abertos['propostas']))
    confere('duplicidade acha o sinistro aberto', any(s['id'] == sin['id'] for s in abertos['sinistros']))

    # ── Usuários ──
    novo = f'vend.{sufixo}'
    status, _ = request_json('POST', '/api/usuarios', token=tv, payload={'username': novo, 'name': 'X', 'role': 'vendedor', 'password': 'senha1234'})
    assert_status('vendedor não cria usuário', status, 403)
    status, _ = request_json('POST', '/api/usuarios', token=tg, payload={'username': novo, 'name': 'Novo Vendedor', 'role': 'vendedor', 'password': '123'})
    assert_status('senha fraca recusada', status, 400)
    status, criado = request_json('POST', '/api/usuarios', token=tg, payload={'username': novo, 'name': 'Novo Vendedor', 'role': 'vendedor', 'password': 'senha1234'})
    assert_status('gestor cria usuário', status, 201)
    status, _ = request_json('POST', '/api/usuarios', token=tg, payload={'username': novo, 'name': 'Duplicado', 'role': 'vendedor', 'password': 'senha1234'})
    assert_status('usuário duplicado recusado', status, 400)
    status, vendedores = request_json('GET', '/api/vendedores', token=tg)
    confere('novo vendedor aparece na lista', any(v['username'] == novo for v in vendedores))
    tnovo = login(novo, 'senha1234')

    status, _ = request_json('POST', '/api/me/senha', token=tnovo, payload={'current': 'errada', 'new': 'outra1234'})
    assert_status('troca de senha com senha atual errada', status, 400)
    status, _ = request_json('POST', '/api/me/senha', token=tnovo, payload={'current': 'senha1234', 'new': 'outra1234'})
    assert_status('troca da própria senha', status, 200)
    status, _ = request_json('POST', '/api/login', payload={'username': novo, 'password': 'senha1234'})
    assert_status('senha antiga não entra mais', status, 401)
    tnovo = login(novo, 'outra1234')

    status, _ = request_json('PUT', f"/api/usuarios/{criado['id']}", token=tg, payload={'active': False})
    assert_status('gestor desativa usuário', status, 200)
    status, _ = request_json('GET', '/api/me', token=tnovo)
    assert_status('sessão do usuário desativado cai', status, 401)
    status, _ = request_json('POST', '/api/login', payload={'username': novo, 'password': 'outra1234'})
    assert_status('usuário desativado não entra', status, 403)
    status, vendedores = request_json('GET', '/api/vendedores', token=tg)
    confere('desativado some da lista de vendedores', all(v['username'] != novo for v in vendedores))

    status, lista = request_json('GET', '/api/usuarios', token=tg)
    gestor_id = next(x['id'] for x in lista if x['username'] == 'gestor')
    status, _ = request_json('PUT', f'/api/usuarios/{gestor_id}', token=tg, payload={'active': False})
    assert_status('gestor não desativa a si mesmo', status, 400)

    # ── Indicadores do gestor ──
    status, ind = request_json('GET', '/api/gestor/indicadores', token=tg)
    assert_status('indicadores do gestor', status, 200)
    confere('taxa de devolução calculada', ind['emissao']['devolvidas'] >= 1 and ind['emissao']['taxaDevolucao'] is not None)
    confere('motivo mais comum aparece', any(m['motivo'] == 'Erro cadastral' for m in ind['emissao']['motivos']))
    confere('indicadores por vendedor', any(v['username'] == 'vendedor' for v in ind['porVendedor']))
    status, _ = request_json('GET', '/api/gestor/indicadores', token=tv)
    assert_status('vendedor não vê indicadores do gestor', status, 403)

    print('OK: notificações, alertas, ficha do cliente, duplicidade, anexos, usuários e indicadores conferem.')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:  # pragma: no cover
        print(f'ERRO: {exc}', file=sys.stderr)
        raise SystemExit(1)
