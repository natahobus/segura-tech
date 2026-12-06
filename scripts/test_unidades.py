#!/usr/bin/env python3
"""Testes de unidade que não precisam do servidor rodando.

Uso:
    python scripts/test_unidades.py

Conferem a validação de CPF e a máscara de dados pessoais aplicada às
perguntas enviadas ao assistente Segu.
"""

import os
import sys
import tempfile

# Banco e uploads numa pasta temporária, para não mexer no banco de verdade
os.environ['DATA_DIR'] = tempfile.mkdtemp(prefix='seguratech-teste-')
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

import server  # noqa: E402

falhas = []


def confere(rotulo, obtido, esperado):
    if obtido != esperado:
        falhas.append(f'{rotulo}: esperado {esperado!r}, obtido {obtido!r}')


# CPF
confere('CPF válido com pontuação', server.cpf_error('529.982.247-25'), None)
confere('CPF válido só números', server.cpf_error('12345678909'), None)
confere('CPF com dígito errado', server.cpf_error('123.456.789-00'), 'CPF inválido: os dígitos verificadores não conferem.')
confere('CPF repetido', server.cpf_error('111.111.111-11'), 'CPF inválido: os dígitos verificadores não conferem.')
confere('CPF curto', server.cpf_error('123'), 'CPF inválido: informe os 11 números.')
confere('CPF opcional vazio', server.cpf_error('', required=False), None)

# Máscara de dados pessoais antes da IA
mascara = server.mascarar_dados_pessoais
confere('CPF formatado', mascara('cliente 123.456.789-09'), 'cliente [CPF]')
confere('telefone', mascara('ligar (53) 99999-1001'), 'ligar [TELEFONE]')
confere('telefone fixo com DDI', mascara('+55 53 3222-1234'), '[TELEFONE]')
confere('e-mail', mascara('mandar para joao.silva@gmail.com'), 'mandar para [E-MAIL]')
confere('pergunta comum não muda', mascara('O que é franquia?'), 'O que é franquia?')
confere('apólice e valores não mudam',
        mascara('apólice 0009821-4, franquia R$ 2.500,00, placa ABC-1234'),
        'apólice 0009821-4, franquia R$ 2.500,00, placa ABC-1234')

# Instruções da Segu: foco por perfil, regras de LGPD e guia do sistema
for perfil in ('vendedor', 'emissao', 'sinistro', 'gestor'):
    prompt = server.montar_prompt_segu({'name': 'Teste', 'role': perfil}, perfil)
    confere(f'prompt {perfil} tem o foco do perfil', server.SEGU_FOCO_POR_PERFIL[perfil] in prompt, True)
    confere(f'prompt {perfil} tem a regra de LGPD', 'LGPD' in prompt, True)
    confere(f'prompt {perfil} tem o guia do sistema', 'Enviar ao agente' in prompt, True)
    confere(f'prompt {perfil} proíbe inventar valores', 'Nunca invente' in prompt, True)

if falhas:
    print('ERRO:\n  ' + '\n  '.join(falhas), file=sys.stderr)
    raise SystemExit(1)
print('OK: validação de CPF, máscara de dados pessoais e instruções da Segu conferem.')
