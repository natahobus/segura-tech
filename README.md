# SeguraTech

**Sistema interno de gestão para corretoras de seguros**

> Projeto de Desenvolvimento II — UniSenac | Centro Universitário RS
> Campus Pelotas · Fecomércio · IFEP · Sesc · Sindicatos Empresariais
>
> **Autores:** Natã Hobus Kuhn, Gabriel Schmidt
> **Orientação:** Prof. Angelo Gonçalves da Luz, Prof. Gladimir Catarino

---

## Acesse online

O sistema está publicado em **https://segura-tech.onrender.com**. Entre com um dos [perfis de teste](#perfis-de-teste).

**Apresentação (slides no Canva):** https://canva.link/gqp1dhc0pfayied

- Hospedagem no plano gratuito do Render. Depois de 15 minutos sem uso o servidor "dorme", e o primeiro acesso leva cerca de 50 segundos.
- O disco do plano gratuito não é permanente: a cada reinício o banco volta aos dados de demonstração (`SEED_DEMO_DATA=1`).
- O assistente Segu só responde quando a variável `OPENROUTER_API_KEY` está configurada no Render.

---

## Sobre o projeto

O **SeguraTech** é um sistema web interno pensado para o dia a dia de uma **corretora de seguros**. Ele não é para o cliente final, e sim para a equipe: vendedores, analistas de emissão, agentes de sinistro e o gestor da corretora.

A ideia nasceu de um problema observado em uma corretora real: quase todo o processo ainda é feito **no papel**. Apólices ficam em caixas físicas organizadas por mês e ano, propostas são conferidas folha por folha, renovações dependem de alguém lembrar de tirar o papel da caixa, e indicações de clientes chegam por WhatsApp ou e-mail e viram anotações soltas. O resultado é perda de documentos, retrabalho, atraso em renovações e nenhuma visibilidade gerencial.

O SeguraTech centraliza esse fluxo em uma única plataforma: **apólices, propostas, emissão, renovações, indicações e sinistros**, cada um com seu processo, seu histórico e seu responsável.

## O problema, em detalhes

| Problema no processo atual | Consequência |
|---|---|
| Apólices emitidas em papel, guardadas em caixas por mês/ano | Risco de perda e demora para localizar um documento |
| Conferência manual de propostas (nome, CPF, seguradora) | Sem registro estruturado de erros, retrabalho |
| Renovações dependem do gestor retirar o papel da caixa | Esquecimentos e atrasos |
| Indicações (leads) chegam por e-mail/WhatsApp | Viram planilhas soltas, sem padronização nem visibilidade |
| Sinistros sem controle centralizado | Histórico, anexos e status espalhados entre pastas físicas e anotações à mão |
| Cliente passa os dados e documentos do sinistro ao vendedor, que repassa ao agente | Informação perdida no caminho e documentos faltando na hora de comunicar |

## Público-alvo

**Corretoras de seguros** de pequeno e médio porte que ainda usam processos manuais e físicos para gestão de apólices, renovações e clientes. É um cenário comum no setor, onde as soluções prontas do mercado são genéricas demais ou caras demais para o tamanho da operação.

## Personas

- **Carlos Mendes, Gestor.** Sócio da corretora. Distribui indicações e renovações e acompanha metas. Quer relatórios rápidos e alertas.
- **Carla Vendas, Vendedora.** Atende clientes pessoalmente e pelo WhatsApp. Cria propostas e seguros novos, coleta os dados e documentos de sinistros e quer ver tudo num só lugar.
- **Lucas, Analista de Emissão.** Confere propostas junto à seguradora. Precisa de uma fila organizada, com opção clara de aprovar (anexando a apólice) ou devolver com motivo.
- **Patrícia, Agente de Sinistro.** Recebe os sinistros enviados pelos vendedores, confere a documentação, comunica no site da seguradora e acompanha o andamento. Também abre sinistros do zero quando o cliente a procura direto.

## Módulos

- **Apólices:** cadastro, upload de PDF, busca, vigência e marcação de renovação, sem caixas físicas.
- **Seguro novo:** o vendedor monta a proposta de um cliente que não veio por indicação nem renovação e envia direto para a fila de emissão, sem depender do gestor.
- **Emissão:** fila de propostas com tela de conferência, aprovação (anexando a apólice) ou devolução com motivo.
- **Indicações e renovações:** o gestor envia ao vendedor, com status de contato e histórico.
- **Sinistros:** duas portas de entrada (vendedor e agente), com envio, devolução por pendência, comunicação à seguradora e acompanhamento.
- **Dashboard:** visão por perfil, com apólices ativas, renovações pendentes, propostas em aberto e sinistros por status e mês.
- **Segu, assistente interno:** chat em um botão no canto da tela, que responde dúvidas do corretor usando IA (OpenRouter).
- **Controle de acesso:** perfis (gestor, vendedor, emissão, sinistro) com permissões validadas no backend.
- **Notificações:** sininho no topo avisa cada perfil do que mudou no trabalho dele (proposta devolvida ou emitida, sinistro novo, pendência, indicação ou renovação recebida). A tela consulta a cada 30 segundos.
- **Alertas de prazo:** o painel "Atenção agora" mostra renovações vencendo em até 30 dias (ou já vencidas), propostas paradas há mais de 48 h na emissão, sinistros sem agente há mais de 24 h e indicações novas sem contato há 3 dias.
- **Ficha do cliente:** por CPF, reúne apólices, propostas, sinistros e o histórico do cliente, respeitando o que cada perfil pode ver.
- **Aviso de duplicidade:** ao digitar o CPF numa proposta ou sinistro novo, o sistema avisa se o cliente já tem proposta ou sinistro em aberto.
- **Usuários:** o gestor cadastra a equipe, muda o perfil, redefine senhas e desativa quem saiu; cada pessoa troca a própria senha.
- **Parcelas:** na emissão (ou depois, na tela de Apólices) registra prêmio, nº de parcelas e 1º vencimento. O sistema gera as parcelas mensais, permite marcar como paga e avisa no sininho 3 dias antes do vencimento e quando atrasa.
- **Busca global:** lupa no topo (atalho `Ctrl+K` ou `/`) que acha cliente, CPF, placa, nº da apólice ou protocolo de sinistro e leva direto à ficha, à apólice ou ao sinistro, respeitando o perfil.
- **WhatsApp:** botão ao lado do telefone (indicações, ficha, apólices e parcelas) abre a conversa com uma mensagem pronta para o contexto (indicação, apólice emitida, lembrete ou cobrança de parcela).
- **Indicadores do gestor:** tempo médio na emissão, taxa e motivos de devolução, tempo para assumir e comunicar sinistros, conversão de indicações e números por vendedor.

## Fluxo de propostas

```
Vendedor cria proposta (com PDF opcional)
        │
        ▼
   "Em elaboração"
        │  (vendedor envia)
        ▼
 "Aguardando emissão" ──────────► Emissão devolve com motivo
        │                                    │
        │ (emissão aprova e                  ▼
        │  anexa PDF da apólice)        "Devolvida"
        ▼                                    │
    "Emitida"                    (vendedor corrige e reenvia)
   (gera registro em Apólices)               │
                                             └──────► volta para "Aguardando emissão"
```

A proposta pode nascer de três lugares: uma **indicação**, uma **renovação** ou a tela **Seguro novo**. Todo evento fica registrado no histórico da proposta.

## Fluxo de sinistros

O vendedor faz o primeiro contato com o cliente e junta os dados e documentos, mas **nunca comunica na seguradora**. Quem comunica, no site da seguradora, é sempre o agente de sinistro. O cliente também pode procurar o agente direto.

```
Porta A: Vendedor                          Porta B: Agente de sinistro
   │                                              │
   ▼                                              ▼
"Rascunho" (só ele vê)                  Abre do zero ("Em andamento")
   │  (envia ao agente)                           │
   ▼                                              │
"Aguardando agente"                               │
   │  (agente assume)                             │
   ▼                                              │
"Em análise" ◄────────────────────────────────────┘
   │
   ├──► Falta documento: devolve ao vendedor com motivo ("Aguardando documentos")
   │         └── vendedor corrige, anexa e reenvia ──► volta para o agente
   │
   ▼  (agente comunica no site da seguradora e registra o número)
"Comunicado à seguradora"
   │
   ▼
Acompanhamento ──► demais status ──► "Finalizado"
```

**Tela do agente de sinistro**

- **Adicionar sinistro:** barra com os sinistros recebidos dos vendedores (com contador), mais o formulário de abertura direta. Em cada sinistro há o botão "Assumir", um resumo pronto para copiar e colar no site da seguradora, o campo do número da seguradora e a opção de devolver ao vendedor.
- **Acompanhar sinistro:** sinistros já comunicados, em abas (Aguardando documentos, Em andamento, Finalizados), separados em **Segurado** e **Terceiro**.

**Tela do vendedor:** formulário "Novo sinistro" com upload de documentos por tipo (B.O., CNH, CRLV, fotos e outros), "Salvar rascunho" ou "Enviar ao agente", e abas Devolvidos pelo agente, Rascunhos, Enviados e Finalizados. Quando o agente devolve, o motivo aparece em destaque.

## Facilidades de preenchimento

- **Autopreenchimento:** ao digitar o CPF (11 números) ou o número da apólice nos formulários de sinistro, o sistema puxa nome, telefone, seguradora e, quando houver, o veículo do último sinistro. Só preenche campos vazios. O vendedor só encontra clientes das próprias apólices.
- **Máscara e validação de CPF:** formato `000.000.000-00`, exatamente 11 números, validado também no servidor.
- **Máscara de telefone:** `(53) 99999-9999`, com ou sem DDI (`+55`), fixo ou celular.
- **Vigência automática:** ao informar o início da vigência, o fim é preenchido com um ano depois (28/10/2026 vira 28/10/2027). O campo continua editável.
- **Upload seguro:** apenas PDF, JPG e PNG, até 10 MB por arquivo, com conferência do cabeçalho do PDF.

## Casos de uso por perfil

- **Gestor:** enviar indicação ao vendedor, marcar apólice para renovação ou não renovada, anexar PDF de renovação, acompanhar indicadores e ver todos os sinistros e propostas.
- **Vendedor:** atualizar status de indicações, criar proposta e seguro novo, enviar ou reenviar para emissão, corrigir proposta devolvida, abrir sinistro e enviá-lo ao agente.
- **Analista de Emissão:** conferir dados da proposta, devolver com motivo, anexar apólice e emitir.
- **Agente de Sinistro:** assumir sinistros enviados, devolver por pendência, comunicar à seguradora, abrir sinistro direto e acompanhar até finalizar.

## Modelo de dados

Banco `database.sqlite` com 11 tabelas:

| Tabela | Finalidade |
|---|---|
| `users` | Usuários do sistema e seus perfis |
| `sessions` | Tokens de sessão ativos |
| `leads` | Indicações recebidas pelo gestor e distribuídas aos vendedores |
| `proposals` | Propostas, do rascunho até a emissão |
| `proposal_history` | Histórico de eventos de cada proposta |
| `policies` | Apólices, com PDF, vigência e status de renovação |
| `sinistros` | Sinistros, com origem (vendedor ou agente), responsável e dados da comunicação |
| `sinistro_history` | Histórico de andamento de cada sinistro |
| `sinistro_attachments` | Documentos vinculados a um sinistro |
| `notifications` | Avisos do sininho, por usuário |
| `installments` | Parcelas de cada apólice, com vencimento, valor e pagamento |

O esquema evolui por migração aditiva: no início do servidor, colunas novas são criadas com `ALTER TABLE`, sem apagar dados existentes.

## Tecnologias

| Camada | Tecnologia |
|---|---|
| Backend | Python 3 + Flask + Flask-CORS, API REST com autenticação por token de sessão |
| Banco de dados | SQLite (modo WAL) |
| Frontend | HTML5 + CSS3 + JavaScript puro, sem framework, consumindo a API via `fetch` |
| IA (Segu) | API do OpenRouter, chamada pelo backend |
| Infraestrutura | Git/GitHub, scripts `start.sh` e `start.bat` |

> O planejamento inicial previa Node.js/TypeScript + MySQL. A implementação foi para Python/Flask/SQLite por restrição do ambiente disponível para o protótipo.

## Requisitos funcionais

| ID | Descrição |
|---|---|
| RF01 | Autenticação por usuário e senha, com token de sessão e controle de acesso por perfil |
| RF02 | Gestão de indicações: o gestor envia ao vendedor e o vendedor atualiza o status |
| RF03 | Gestão de apólices: consulta, upload de PDF e marcação de status (Renovar, Renovação solicitada, Não renovada, Emitida) |
| RF04 | Renovação avulsa pelo gestor, com PDF, telefone, vigência e vendedor de destino |
| RF05 | Emissão: proposta com PDF, fila "Aguardando emissão", aprovação (anexa apólice) ou devolução com motivo |
| RF06 | Correção e reenvio de propostas devolvidas, com histórico |
| RF07 | Seguro novo: o vendedor cria proposta avulsa e envia direto à emissão |
| RF08 | Sinistros com duas portas de entrada (vendedor e agente), envio, assunção, pendência com motivo e comunicação à seguradora |
| RF09 | Acompanhamento de sinistros separado por segurado e terceiro, com anexos e histórico |
| RF10 | Autopreenchimento de dados do cliente por CPF ou número da apólice |
| RF11 | Dashboard com indicadores por perfil |
| RF12 | Assistente Segu para dúvidas do corretor |
| RF13 | Controle de parcelas da apólice, com marcação de pagamento e avisos de vencimento e atraso |
| RF14 | Busca global por nome, CPF, placa, nº da apólice ou protocolo |
| RF15 | Contato pelo WhatsApp com mensagem pronta conforme o contexto |

## Requisitos não funcionais

Os mesmos do artigo, cada um com a evidência que comprova o atendimento.

| ID | Requisito | Como é comprovado |
|---|---|---|
| RNF01 | **Segurança:** senhas com hash PBKDF2-SHA256; sessão com token opaco de 7 dias; após 5 senhas erradas em 5 minutos o login fica bloqueado (HTTP 429), inclusive para a senha correta; permissões validadas no backend (403/404) | `scripts/test_permissoes.py` |
| RNF02 | **Upload seguro:** só PDF, JPG e PNG, até 10 MB, com conferência do cabeçalho do PDF | `scripts/test_permissoes.py` |
| RNF03 | **Usabilidade:** interface responsiva, máscaras de CPF e telefone, fim da vigência calculado automaticamente | Telas no celular e nos formulários (figura no artigo) |
| RNF04 | **Manutenibilidade:** API testável de forma automatizada; o banco evolui por migração aditiva, sem perder dados | `scripts/test_permissoes.py`, `scripts/test_unidades.py` e a migração em `init_db()` |
| RNF05 | **Portabilidade:** roda em diferentes sistemas operacionais só com Python e as bibliotecas de `requirements.txt`, sem banco externo | Executa no Windows (`start.bat`) e no Linux do Render |

## Estrutura do projeto

```
seguratech/
├── server.py                  # API Flask (rotas, regras de negócio, banco)
├── requirements.txt           # Dependências Python
├── database.sqlite            # Banco local (gerado na execução, fora do Git)
├── API_TESTS.sh               # Roteiro de testes da API (curl)
├── start.sh / start.bat       # Sobem o ambiente (Linux/Mac e Windows)
├── .env.example               # Modelo das variáveis de ambiente
├── public/
│   ├── login.html / login.js  # Tela de login
│   ├── index.html             # Aplicação principal
│   ├── app.js                 # Lógica das telas e chamadas à API
│   └── styles.css             # Estilos
├── scripts/
│   ├── test_permissoes.py     # Testes da API com o servidor rodando
│   ├── test_unidades.py       # Testes de CPF e da máscara de dados do Segu
│   ├── test_funcionalidades.py # Notificações, alertas, ficha, usuários e indicadores
│   ├── test_parcelas_busca.py  # Parcelas, avisos de vencimento, telefone e busca global
│   └── limpar_dados.py        # Limpa dados de teste (com backup)
└── uploads/                   # Arquivos enviados (fora do Git)
    ├── propostas/
    ├── policies/
    └── sinistros/
```

## Como executar localmente

**Pré-requisito:** Python 3.8 ou superior.

```bash
# 1. Clone o repositório
git clone https://github.com/natahobus/segura-tech.git
cd segura-tech

# 2. Crie o arquivo de ambiente a partir do exemplo
copy .env.example .env        # no Linux/Mac: cp .env.example .env

# 3. Instale as dependências
pip install -r requirements.txt

# 4. Rode o servidor
python server.py
```

Abra `http://localhost:3000` no navegador.

### Variáveis de ambiente (`.env`)

| Variável | Para que serve |
|---|---|
| `PORT` | Porta do servidor (padrão 3000) |
| `OPENROUTER_API_KEY` | Chave da API usada pelo assistente Segu |
| `OPENROUTER_MODEL` | Modelo de IA do Segu |
| `APP_URL` | Endereço da aplicação |
| `DATA_DIR` | Pasta do banco (`database.sqlite`) e dos arquivos enviados (`uploads/`). Vazio = pasta do projeto |
| `SEED_DEMO_DATA` | Com valor `1`, cria apólices, indicações, propostas e sinistros de exemplo em um banco vazio. Sem isso, o banco nasce só com os 4 usuários |

O arquivo `.env` guarda segredos e **não deve ser enviado ao Git**; o `.gitignore` já o protege.

### Perfis de teste

| Usuário | Senha | Perfil |
|---|---|---|
| `vendedor` | `vendas123` | Vendedor |
| `emissao` | `emissao123` | Emissão |
| `sinistro` | `sinistro123` | Agente de sinistro |
| `gestor` | `gestor123` | Gestor |

Na tela de login, as teclas `v`, `e`, `s` e `g` preenchem o usuário e a senha do perfil correspondente. **Troque essas senhas antes de qualquer uso real.**

### Roteiros para testar

- **Emissão:** como vendedor, crie uma proposta (ou use Seguro novo) e envie; como emissão, aprove ou devolva; acompanhe o histórico.
- **Sinistro:** como vendedor, crie um rascunho e envie ao agente; como agente, assuma, devolva por pendência ou comunique; depois confira o sinistro em Acompanhar.

### Publicar no Render

1. **New → Web Service**, conectando este repositório (branch `main`, Language **Python 3**).
2. Build command: `pip install -r requirements.txt`
3. Start command: `gunicorn server:app --workers 1 --threads 4 --bind 0.0.0.0:$PORT`
4. Variáveis: `SEED_DEMO_DATA=1`, `OPENROUTER_MODEL` e, para o Segu, `OPENROUTER_API_KEY`.

Use **um único worker**: o SQLite e o controle de tentativas de login ficam no próprio processo.

**Para os dados não sumirem a cada reinício** (o disco do plano gratuito é apagado), anexe um *Persistent Disk* (planos pagos) montado em `/var/data` e defina `DATA_DIR=/var/data`.

### Limpar os dados de teste

Com o servidor parado:

```bash
python scripts/limpar_dados.py
```

O script mostra o que será apagado, pede que você digite `LIMPAR`, salva um backup do banco e mantém os usuários. Os arquivos `database_backup_*.sqlite` não devem ir para o Git.

### Testes automatizados

```bash
# Sem servidor: CPF e máscara de dados pessoais do Segu
python scripts/test_unidades.py

# Com o servidor rodando em http://localhost:3000 (e SEED_DEMO_DATA=1)
python scripts/test_funcionalidades.py   # notificações, alertas, ficha, usuários, indicadores
python scripts/test_parcelas_busca.py    # parcelas, avisos, telefone, busca global (leva ~1 min)
python scripts/test_permissoes.py        # permissões e segurança (rode por último)
```

O último teste do `test_permissoes.py` confere que, durante o bloqueio, nem a senha correta entra. Por isso o usuário `sinistro` fica bloqueado por 5 minutos depois da execução; reinicie o servidor para liberar antes.

## Perfis de acesso

- **`vendedor`:** cria propostas e seguros novos, atualiza indicações, gerencia renovações e abre sinistros até enviá-los ao agente. Vê só o que é seu.
- **`emissao`:** confere, aprova ou devolve propostas e anexa as apólices emitidas. Não acessa sinistros.
- **`sinistro`:** recebe, assume, devolve, comunica e acompanha sinistros. Não vê rascunhos de vendedor.
- **`gestor`:** acesso de leitura a todas as áreas, cria indicações e renovações avulsas e vê os indicadores.

## Principais rotas da API

| Método | Rota | Descrição |
|---|---|---|
| `POST` | `/api/login` | Autenticação e geração de token |
| `GET` | `/api/overview` | Indicadores do dashboard |
| `GET/POST` | `/api/leads` | Listagem e criação de indicações |
| `GET/POST` | `/api/propostas` | Listagem e criação de propostas |
| `PUT` | `/api/propostas/<id>` | Correção de proposta |
| `POST` | `/api/propostas/<id>/send` | Envio para emissão |
| `POST` | `/api/propostas/<id>/emit` | Aprovação e emissão da apólice |
| `POST` | `/api/propostas/<id>/reject` | Devolução com motivo |
| `GET` | `/api/apolices` | Listagem e busca de apólices |
| `GET` | `/api/clientes/buscar` | Dados do cliente por CPF ou número da apólice |
| `POST` | `/api/apolices/<id>/upload` | Upload do PDF da apólice |
| `POST` | `/api/renovacoes` | Renovação avulsa |
| `GET/POST` | `/api/sinistros` | Listagem e criação de sinistros |
| `PUT` | `/api/sinistros/<id>` | Edição dos dados do sinistro |
| `POST` | `/api/sinistros/<id>/enviar` | Vendedor envia ao agente |
| `POST` | `/api/sinistros/<id>/assumir` | Agente assume |
| `POST` | `/api/sinistros/<id>/pendencia` | Agente devolve com motivo |
| `POST` | `/api/sinistros/<id>/comunicar` | Agente registra a comunicação e o número da seguradora |
| `PUT` | `/api/sinistros/<id>/status` | Atualização de status |
| `PUT` | `/api/sinistros/<id>/finalize` | Finalização |
| `POST` | `/api/chat` | Pergunta ao assistente Segu |
| `GET` | `/api/notificacoes` | Notificações do usuário e total de não lidas |
| `POST` | `/api/notificacoes/<id>/lida` · `/api/notificacoes/lidas` | Marca uma ou todas como lidas |
| `GET` | `/api/alertas` | Prazos estourados ou próximos, conforme o perfil |
| `GET` | `/api/clientes/<cpf>/ficha` | Ficha do cliente |
| `GET` | `/api/clientes/<cpf>/abertos` | Propostas e sinistros em aberto (aviso de duplicidade) |
| `DELETE` | `/api/sinistros/<id>/attachments/<aid>` | Remove anexo enviado por engano |
| `GET/POST` | `/api/usuarios` | Lista e cadastra usuários (gestor) |
| `PUT` | `/api/usuarios/<id>` | Altera nome, perfil ou situação (gestor) |
| `POST` | `/api/usuarios/<id>/senha` | Redefine a senha de um usuário (gestor) |
| `POST` | `/api/me/senha` | Troca a própria senha |
| `GET` | `/api/gestor/indicadores` | Indicadores de desempenho (gestor) |
| `GET/POST` | `/api/apolices/<id>/parcelas` | Consulta ou registra o parcelamento da apólice |
| `POST` | `/api/parcelas/<id>/pagamento` | Marca a parcela como paga ou desfaz |
| `GET` | `/api/busca?q=` | Busca global por cliente, CPF, placa, apólice ou protocolo |

Roteiro completo de testes em `API_TESTS.sh`.

## Estado atual e próximos passos

Este é um **protótipo funcional** do Projeto de Desenvolvimento II.

Proteção de dados no assistente Segu: antes de a pergunta ir para a IA, o servidor troca CPF, telefone e e-mail por marcadores (`[CPF]`, `[TELEFONE]`, `[E-MAIL]`). O modelo também não tem acesso ao banco: recebe só o nome e o perfil de quem pergunta, a pergunta e as últimas 20 mensagens.

Pontos mapeados para evoluir:

- Ajustar o contador do menu "Sinistros" para contar só os que aguardam comunicação.
- Enviar as notificações também por e-mail ou WhatsApp.
- Migrar de SQLite para um banco cliente-servidor (PostgreSQL ou MySQL).
- Trocar as senhas de teste e rever a configuração antes de qualquer uso em produção.

## Licença

Projeto acadêmico desenvolvido para a disciplina de Projeto de Desenvolvimento II — UniSenac.
