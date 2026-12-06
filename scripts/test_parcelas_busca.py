#!/usr/bin/env python3
"""Testes de parcelas das apólices, busca global e telefone na proposta.

Uso (com o servidor rodando e SEED_DEMO_DATA=1):
    python scripts/test_parcelas_busca.py

Rode ANTES do test_permissoes.py, que deixa o usuário "sinistro" bloqueado
por 5 minutos no final.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_permissoes import BASE_URL, USERS, assert_status, request_json  # noqa: E402

PDF = b'%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF'
CPF_CLIENTE = '111.444.777-35'


def login(username, password):
    status, data = request_json('POST', '/api/login', payload={'username': username, 'password': password})
    assert_status(f'login {username}', status, 200)
    return data['token']


def confere(rotulo, condicao, detalhe=''):
    if not condicao:
        raise AssertionError(f'{rotulo} {detalhe}'.strip())


def multipart(path, token, campos, pdf_nome='apolice.pdf'):
    boundary = '----seguratech' + str(int(time.time() * 1000))
    partes = []
    for nome, valor in campos.items():
        partes.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{nome}"\r\n\r\n{valor}\r\n'.encode())
    partes.append((f'--{boundary}\r\nContent-Disposition: form-data; name="pdf"; filename="{pdf_nome}"\r\n'
                   'Content-Type: application/pdf\r\n\r\n').encode() + PDF + b'\r\n')
    partes.append(f'--{boundary}--\r\n'.encode())
    req = urllib.request.Request(BASE_URL.rstrip('/') + path, data=b''.join(partes), method='POST', headers={
        'Content-Type': f'multipart/form-data; boundary={boundary}', 'x-auth-token': token})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, json.loads(resp.read() or b'{}')
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b'{}')


def main() -> None:
    tk = {perfil: login(perfil, senha) for perfil, senha in USERS.items()}
    tv, te, ts, tg = tk['vendedor'], tk['emissao'], tk['sinistro'], tk['gestor']
    sufixo = str(int(time.time()))[-6:]
    cliente = f'Cliente Parcela {sufixo}'

    # ── Proposta com telefone e vigência própria ──
    status, prop = request_json('POST', '/api/propostas', token=tv, payload={
        'client': cliente, 'cpf': CPF_CLIENTE, 'insurer': 'Porto Seguro', 'type': 'Automóvel',
        'phone': '(53) 99999-0000', 'start': '2026-12-10', 'end': '2027-12-10'})
    assert_status('criar proposta com telefone', status, 201)
    confere('telefone salvo na proposta', prop.get('phone') == '(53) 99999-0000')
    status, _ = request_json('POST', '/api/propostas', token=tv, payload={
        'client': cliente, 'cpf': CPF_CLIENTE, 'insurer': 'Porto Seguro', 'type': 'Automóvel', 'phone': '123'})
    assert_status('telefone inválido é recusado', status, 400)
    request_json('POST', f"/api/propostas/{prop['id']}/send", token=tv)

    # ── Emissão com parcelamento: 1ª parcela atrasada, 2ª vencendo em 2 dias ──
    primeiro = date.today() - timedelta(days=28)
    numero = f'PAR-{sufixo}'
    status, erro = multipart(f"/api/propostas/{prop['id']}/emit", te, {
        'policyNumber': numero, 'premio': '1.000,00', 'parcelas': '13', 'primeiroVencimento': primeiro.isoformat()})
    assert_status('mais de 12 parcelas é recusado', status, 400)
    status, _ = multipart(f"/api/propostas/{prop['id']}/emit", te, {
        'policyNumber': numero, 'premio': '1.000,00', 'parcelas': '3', 'primeiroVencimento': primeiro.isoformat()})
    assert_status('emitir com parcelas', status, 200)

    status, apolices = request_json('GET', f'/api/apolices?search={numero}', token=tv)
    assert_status('buscar apólice emitida', status, 200)
    apolice = apolices[0]
    confere('vigência veio da proposta', apolice['start'] == '2026-12-10' and apolice['end'] == '2027-12-10',
            f"{apolice['start']} {apolice['end']}")
    confere('telefone foi para a apólice', apolice.get('phone') == '(53) 99999-0000')
    confere('prêmio total gravado', abs(float(apolice['premium']) - 1000) < 0.01)
    confere('lista de apólices traz resumo das parcelas', apolice.get('parcelas', {}).get('total') == 3)

    status, dados = request_json('GET', f"/api/apolices/{apolice['id']}/parcelas", token=tv)
    assert_status('ver parcelas', status, 200)
    parcelas = dados['parcelas']
    confere('3 parcelas', len(parcelas) == 3)
    confere('valores somam o prêmio', abs(sum(p['valor'] for p in parcelas) - 1000) < 0.001,
            str([p['valor'] for p in parcelas]))
    confere('última parcela absorve os centavos', parcelas[2]['valor'] == 333.34)
    confere('1ª parcela atrasada', parcelas[0]['situacao'] == 'atrasada', parcelas[0]['situacao'])
    confere('resumo conta a atrasada', dados['resumo']['atrasadas'] == 1)

    # ── Alertas e sininho ──
    status, alertas = request_json('GET', '/api/alertas', token=tv)
    confere('vendedor vê alerta de parcela atrasada',
            any(a['tipo'] == 'parcela' and a['link'] == f"parcelas:{apolice['id']}" for a in alertas))
    status, alertas_g = request_json('GET', '/api/alertas', token=tg)
    confere('gestor vê parcela atrasada', any(a['tipo'] == 'parcela' and cliente in a['titulo'] for a in alertas_g))
    time.sleep(61)  # a verificação de avisos roda no máximo 1x por minuto
    status, notif = request_json('GET', '/api/notificacoes', token=tv)
    confere('sininho do vendedor avisa a parcela atrasada',
            any(n['type'] == 'parcela' and cliente in n['title'] for n in notif['itens']))
    qtd_avisos = sum(1 for n in notif['itens'] if n['type'] == 'parcela' and cliente in n['title'])
    request_json('GET', '/api/notificacoes', token=tv)
    status, notif = request_json('GET', '/api/notificacoes', token=tv)
    confere('aviso não se repete', sum(1 for n in notif['itens'] if n['type'] == 'parcela' and cliente in n['title']) == qtd_avisos)

    # ── Pagar, desfazer e permissões ──
    pid1 = parcelas[0]['id']
    status, _ = request_json('POST', f'/api/parcelas/{pid1}/pagamento', token=ts, payload={'paga': True})
    assert_status('sinistro não mexe em parcelas', status, 403)
    status, dados = request_json('POST', f'/api/parcelas/{pid1}/pagamento', token=tv, payload={'paga': True})
    assert_status('vendedor marca parcela como paga', status, 200)
    confere('parcela paga', dados['parcelas'][0]['status'] == 'Paga' and dados['resumo']['atrasadas'] == 0)
    status, _ = request_json('POST', f"/api/apolices/{apolice['id']}/parcelas", token=tg, payload={
        'premio': '900', 'quantidade': 2, 'primeiroVencimento': date.today().isoformat()})
    assert_status('não refaz parcelamento com parcela paga', status, 400)
    status, dados = request_json('POST', f'/api/parcelas/{pid1}/pagamento', token=tv, payload={'paga': False})
    confere('desfazer pagamento', dados['parcelas'][0]['status'] == 'Pendente')
    status, dados = request_json('POST', f"/api/apolices/{apolice['id']}/parcelas", token=tg, payload={
        'premio': '900', 'quantidade': 2, 'primeiroVencimento': '2027-01-31'})
    assert_status('refazer parcelamento sem parcela paga', status, 201)
    confere('fim de mês ajustado (31/01 -> 28/02)', dados['parcelas'][1]['vencimento'] == '2027-02-28')

    # ── Ficha do cliente traz telefone e parcelas ──
    status, ficha = request_json('GET', f"/api/clientes/{CPF_CLIENTE.replace('.', '').replace('-', '')}/ficha", token=tv)
    assert_status('ficha', status, 200)
    confere('ficha com telefone', ficha['telefone'] == '(53) 99999-0000')
    confere('ficha com parcelas da apólice', any((a.get('parcelas') or {}).get('total') == 2 for a in ficha['apolices']))

    # ── Busca global ──
    status, res = request_json('GET', f'/api/busca?q={sufixo}', token=tv)
    assert_status('busca global', status, 200)
    confere('busca acha cliente pelo nome', any(c['nome'] == cliente for c in res['clientes']))
    confere('busca acha a apólice', any(a['number'] == numero for a in res['apolices']))
    status, res = request_json('GET', '/api/busca?q=11144477', token=tv)
    confere('busca por parte do CPF', any(c['cpf'] == CPF_CLIENTE for c in res['clientes']))
    status, res = request_json('GET', '/api/busca?q=a', token=tv)
    confere('termo curto não busca', not any(res.values()))
    status, res = request_json('GET', '/api/busca?q=abc1234', token=ts)
    confere('busca por placa sem traço', any(s['placa'] == 'ABC-1234' for s in res['sinistros']), str(res['sinistros']))
    status, res = request_json('GET', f'/api/busca?q={sufixo}', token=te)
    confere('emissão não vê sinistros na busca', res['sinistros'] == [])
    status, _ = request_json('GET', '/api/busca?q=teste')
    confere('busca exige login', status == 401, str(status))

    print('OK: parcelas, avisos, telefone, ficha e busca global conferem.')


if __name__ == '__main__':
    try:
        main()
    except AssertionError as exc:
        print(f'ERRO: {exc}')
        sys.exit(1)
