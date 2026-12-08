"""
SeguraTech - Backend Python/Flask
Substitui o server.js original (sqlite3 nativo do Node não compila neste ambiente)
Mantém EXATAMENTE as mesmas rotas e comportamento da API original.
"""

import sqlite3
import os
import secrets
import json
import re
from datetime import datetime, timedelta, timezone
from flask import Flask, request, jsonify, send_from_directory, g, Response
from flask_cors import CORS
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

# Carrega .env manualmente (sem dependência de python-dotenv)
# OPENROUTER_API_KEY e OPENROUTER_MODEL sempre prevalecem sobre variáveis do sistema
_ENV_OVERRIDE = {'OPENROUTER_API_KEY', 'OPENROUTER_MODEL'}
_env_path = os.path.join(os.path.dirname(__file__), '.env')
if os.path.exists(_env_path):
    with open(_env_path, encoding='utf-8') as _f:
        for _line in _f:
            _line = _line.strip()
            if _line and not _line.startswith('#') and '=' in _line:
                _k, _v = _line.split('=', 1)
                _k, _v = _k.strip(), _v.strip().strip('"').strip("'")
                if _k in _ENV_OVERRIDE:
                    os.environ[_k] = _v
                else:
                    os.environ.setdefault(_k, _v)

app = Flask(__name__, static_folder='public', static_url_path='')
app.config['MAX_CONTENT_LENGTH'] = 10 * 1024 * 1024
CORS(app)

# DATA_DIR permite guardar banco e arquivos fora da pasta do código
# (por exemplo, num disco persistente do Render montado em /var/data).
DATA_DIR = os.environ.get('DATA_DIR', '').strip() or os.path.dirname(os.path.abspath(__file__))
os.makedirs(DATA_DIR, exist_ok=True)
DB_PATH = os.path.join(DATA_DIR, 'database.sqlite')
UPLOADS_DIR = os.path.join(DATA_DIR, 'uploads')


# ─────────────────────────────────────────────
# DB helpers
# ─────────────────────────────────────────────
def get_db():
    if 'db' not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA journal_mode=WAL")
        g.db.execute("PRAGMA foreign_keys=ON")
    return g.db


@app.teardown_appcontext
def close_db(e=None):
    db = g.pop('db', None)
    if db:
        db.close()


def db_get(sql, params=()):
    row = get_db().execute(sql, params).fetchone()
    return dict(row) if row else None


def db_all(sql, params=()):
    rows = get_db().execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def db_run(sql, params=()):
    cur = get_db().execute(sql, params)
    get_db().commit()
    return cur.lastrowid


PROPOSTAS_UPLOAD = os.path.join(UPLOADS_DIR, 'propostas')
POLICIES_UPLOAD = os.path.join(UPLOADS_DIR, 'policies')
# Dados de demonstração (apólices, indicações, propostas, sinistros) só entram com SEED_DEMO_DATA=1
SEED_DEMO_DATA = os.environ.get('SEED_DEMO_DATA', '0') == '1'

# ─────────────────────────────────────────────
# Validações de CPF, telefone e vigência
# ─────────────────────────────────────────────
def only_digits(value):
    return ''.join(ch for ch in str(value or '') if ch.isdigit())


def cpf_valido(digits):
    """Confere os dois dígitos verificadores de um CPF com 11 números."""
    if len(digits) != 11 or digits == digits[0] * 11:
        return False
    nums = [int(ch) for ch in digits]
    for tamanho in (9, 10):
        soma = sum(n * peso for n, peso in zip(nums[:tamanho], range(tamanho + 1, 1, -1)))
        digito = (soma * 10) % 11 % 10
        if digito != nums[tamanho]:
            return False
    return True


def cpf_error(cpf, required=True):
    """Retorna mensagem de erro se o CPF não tiver 11 dígitos ou se os dígitos verificadores não conferirem."""
    digits = only_digits(cpf)
    if not digits:
        return 'Informe o CPF.' if required else None
    if len(digits) != 11:
        return 'CPF inválido: informe os 11 números.'
    if not cpf_valido(digits):
        return 'CPF inválido: os dígitos verificadores não conferem.'
    return None


def phone_error(phone, required=True):
    """Aceita DDD + número (10 ou 11 dígitos), com ou sem DDI 55 (12 ou 13 dígitos)."""
    digits = only_digits(phone)
    if not digits:
        return 'Informe o telefone.' if required else None
    if len(digits) in (12, 13) and digits.startswith('55'):
        digits = digits[2:]
    if len(digits) not in (10, 11):
        return 'Telefone inválido: use DDD + número, ex.: (53) 99999-9999.'
    if len(digits) == 11 and digits[2] != '9':
        return 'Telefone inválido: celular com 11 dígitos deve começar com 9 depois do DDD.'
    return None


def add_one_year(date_str):
    """'2026-10-28' -> '2027-10-28' (29/02 vira 28/02). Retorna '' se a data for inválida."""
    try:
        d = datetime.strptime(str(date_str or '').strip(), '%Y-%m-%d')
    except ValueError:
        return ''
    try:
        return d.replace(year=d.year + 1).strftime('%Y-%m-%d')
    except ValueError:
        return d.replace(year=d.year + 1, day=28).strftime('%Y-%m-%d')



def log_proposal_history(proposal_id, event, actor):
    db_run(
        "INSERT INTO proposal_history (proposal_id,date,event,actor) VALUES (?,?,?,?)",
        (proposal_id, datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S'), event, actor)
    )


# ─────────────────────────────────────────────
# Notificações
# ─────────────────────────────────────────────
def agora_utc():
    return datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')


def usuarios_do_perfil(role):
    return [r['username'] for r in db_all(
        "SELECT username FROM users WHERE role=? AND COALESCE(active, 1)=1", (role,))]


def notificar(destinatarios, tipo, titulo, mensagem='', link='', ator=None):
    """Cria uma notificação para cada destinatário (usernames).

    Quem fez a ação (ator) não recebe aviso da própria ação, e usuários que não
    existem ou estão desativados são ignorados.
    """
    if isinstance(destinatarios, str):
        destinatarios = [destinatarios]
    ativos = {r['username'] for r in db_all("SELECT username FROM users WHERE COALESCE(active, 1)=1")}
    criado = agora_utc()
    enviados = set()
    for usuario in destinatarios or []:
        usuario = str(usuario or '').strip()
        if not usuario or usuario == ator or usuario in enviados or usuario not in ativos:
            continue
        enviados.add(usuario)
        db_run(
            "INSERT INTO notifications (recipient,type,title,message,link,created_at) VALUES (?,?,?,?,?,?)",
            (usuario, tipo, titulo[:200], (mensagem or '')[:500], link or '', criado)
        )


def hash_password(value):
    return generate_password_hash(value, method='pbkdf2:sha256')


def verify_password(stored_password, supplied_password):
    if not stored_password:
        return False
    if stored_password.startswith(('pbkdf2:', 'scrypt:', 'argon2:')):
        return check_password_hash(stored_password, supplied_password)
    return stored_password == supplied_password


def save_pdf_upload(file, folder, prefix):
    """Salva PDF e retorna (filename, originalName) ou levanta ValueError."""
    if not file or file.filename == '':
        return None, None
    if not file.filename.lower().endswith('.pdf'):
        raise ValueError('Apenas arquivos PDF são permitidos.')

    file.stream.seek(0)
    sample = file.read(4096)
    file.stream.seek(0)
    if not sample.startswith(b'%PDF'):
        raise ValueError('Arquivo inválido: o PDF enviado parece corrompido ou não é um arquivo PDF real.')

    os.makedirs(folder, exist_ok=True)
    import time
    unique = f"{prefix}_{int(time.time())}_{secrets.token_hex(8)}.pdf"
    file.save(os.path.join(folder, unique))
    return unique, file.filename


def proposal_access_ok(user, prop):
    if user['role'] == 'gestor':
        return True
    if user['role'] == 'emissao':
        return True
    if user['role'] == 'vendedor' and prop['seller'] == user['username']:
        return True
    return False


# ─────────────────────────────────────────────
# Schema + seed
# ─────────────────────────────────────────────
def init_db():
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    c = db.cursor()

    c.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE,
            password TEXT,
            role TEXT,
            name TEXT
        );
        CREATE TABLE IF NOT EXISTS sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            token TEXT UNIQUE,
            user_id INTEGER,
            created_at TEXT,
            FOREIGN KEY(user_id) REFERENCES users(id)
        );
        CREATE TABLE IF NOT EXISTS policies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            number TEXT UNIQUE,
            client TEXT,
            insurer TEXT,
            type TEXT,
            start TEXT,
            end TEXT,
            premium REAL,
            status TEXT,
            seller TEXT
        );
        CREATE TABLE IF NOT EXISTS leads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client TEXT,
            phone TEXT,
            source TEXT,
            status TEXT,
            owner TEXT,
            notes TEXT,
            createdBy TEXT,
            createdAt TEXT
        );
        CREATE TABLE IF NOT EXISTS proposals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            policyNumber TEXT,
            client TEXT,
            cpf TEXT,
            insurer TEXT,
            type TEXT,
            seller TEXT,
            status TEXT,
            createdAt TEXT,
            notes TEXT,
            firstDueDate TEXT,
            pdfFilename TEXT,
            pdfOriginalName TEXT
        );
        CREATE TABLE IF NOT EXISTS sinistros (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            policyNumber TEXT,
            client TEXT,
            cpf TEXT,
            insurer TEXT,
            type TEXT,
            status TEXT,
            openedAt TEXT,
            protocol TEXT,
            description TEXT,
            sinistroDate TEXT,
            avisoDate TEXT,
            oficina TEXT,
            seller TEXT,
            numeroSinistro TEXT,
            veiculoModelo TEXT,
            veiculoPlaca TEXT,
            tipoEnvolvido TEXT DEFAULT 'segurado',
            origem TEXT DEFAULT 'sinistro',
            criadoPor TEXT,
            enviadoAt TEXT,
            assumidoPor TEXT,
            assumidoAt TEXT,
            motivoPendencia TEXT,
            observacoesVendedor TEXT,
            comunicadoAt TEXT,
            isFinalizado INTEGER DEFAULT 0,
            finalizadoAt TEXT,
            finalizadoBy TEXT
        );
        CREATE TABLE IF NOT EXISTS sinistro_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sinistro_id INTEGER,
            date TEXT,
            event TEXT,
            actor TEXT,
            FOREIGN KEY(sinistro_id) REFERENCES sinistros(id)
        );
        CREATE TABLE IF NOT EXISTS sinistro_attachments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sinistro_id INTEGER,
            filename TEXT,
            originalName TEXT,
            fileType TEXT,
            uploadedAt TEXT,
            uploadedBy TEXT,
            FOREIGN KEY(sinistro_id) REFERENCES sinistros(id)
        );
        CREATE TABLE IF NOT EXISTS proposal_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            proposal_id INTEGER,
            date TEXT,
            event TEXT,
            actor TEXT,
            FOREIGN KEY(proposal_id) REFERENCES proposals(id)
        );
        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            recipient TEXT NOT NULL,
            type TEXT,
            title TEXT,
            message TEXT,
            link TEXT,
            created_at TEXT,
            read_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_notifications_recipient ON notifications(recipient, read_at);
        CREATE TABLE IF NOT EXISTS installments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            policy_id INTEGER NOT NULL,
            numero INTEGER,
            total INTEGER,
            vencimento TEXT,
            valor REAL,
            status TEXT DEFAULT 'Pendente',
            pagoEm TEXT,
            pagoPor TEXT,
            avisoVencendo INTEGER DEFAULT 0,
            avisoAtraso INTEGER DEFAULT 0,
            FOREIGN KEY(policy_id) REFERENCES policies(id)
        );
        CREATE INDEX IF NOT EXISTS idx_installments_policy ON installments(policy_id);
    """)

    existing_sinistro_columns = {row[1] for row in c.execute("PRAGMA table_info(sinistros)").fetchall()}
    sinistro_columns = {
        'sinistroDate': "TEXT",
        'avisoDate': "TEXT",
        'oficina': "TEXT",
        'seller': "TEXT",
        'numeroSinistro': "TEXT",
        'veiculoModelo': "TEXT",
        'veiculoPlaca': "TEXT",
        'tipoEnvolvido': "TEXT DEFAULT 'segurado'",
        'origem': "TEXT DEFAULT 'sinistro'",
        'criadoPor': "TEXT",
        'enviadoAt': "TEXT",
        'assumidoPor': "TEXT",
        'assumidoAt': "TEXT",
        'motivoPendencia': "TEXT",
        'observacoesVendedor': "TEXT",
        'comunicadoAt': "TEXT",
        'isFinalizado': "INTEGER DEFAULT 0",
        'finalizadoAt': "TEXT",
        'finalizadoBy': "TEXT",
    }
    for column, definition in sinistro_columns.items():
        if column not in existing_sinistro_columns:
            c.execute(f"ALTER TABLE sinistros ADD COLUMN {column} {definition}")

    existing_lead_columns = {row[1] for row in c.execute("PRAGMA table_info(leads)").fetchall()}
    lead_columns = {
        'phone': "TEXT",
        'notes': "TEXT",
        'createdBy': "TEXT",
        'createdAt': "TEXT",
    }
    for column, definition in lead_columns.items():
        if column not in existing_lead_columns:
            c.execute(f"ALTER TABLE leads ADD COLUMN {column} {definition}")

    existing_proposal_columns = {row[1] for row in c.execute("PRAGMA table_info(proposals)").fetchall()}
    proposal_columns = {
        'cpf': "TEXT",
        'firstDueDate': "TEXT",
        'start': "TEXT",
        'end': "TEXT",
        'pdfFilename': "TEXT",
        'pdfOriginalName': "TEXT",
        'phone': "TEXT",
    }
    for column, definition in proposal_columns.items():
        if column not in existing_proposal_columns:
            c.execute(f"ALTER TABLE proposals ADD COLUMN {column} {definition}")

    existing_policy_columns = {row[1] for row in c.execute("PRAGMA table_info(policies)").fetchall()}
    policy_columns = {
        'cpf': "TEXT",
        'phone': "TEXT",
        'pdfFilename': "TEXT",
        'pdfOriginalName': "TEXT",
        'notes': "TEXT",
        'returnReason': "TEXT",
    }
    for column, definition in policy_columns.items():
        if column not in existing_policy_columns:
            c.execute(f"ALTER TABLE policies ADD COLUMN {column} {definition}")

    existing_user_columns = {row[1] for row in c.execute("PRAGMA table_info(users)").fetchall()}
    for column, definition in {'active': "INTEGER DEFAULT 1", 'createdAt': "TEXT"}.items():
        if column not in existing_user_columns:
            c.execute(f"ALTER TABLE users ADD COLUMN {column} {definition}")

    # Migrar status antigos de propostas
    c.execute("UPDATE proposals SET status='Em elaboração' WHERE status='Pendente'")
    c.execute("UPDATE proposals SET status='Aguardando emissão' WHERE status='Enviada'")
    c.execute("UPDATE proposals SET status='Emitida' WHERE status IN ('Aprovada', 'Emitida')")

    existing_users = c.execute("SELECT id, username, password FROM users").fetchall()
    for user_id, username, stored_password in existing_users:
        if stored_password and not stored_password.startswith(('pbkdf2:', 'scrypt:', 'argon2:')):
            c.execute("UPDATE users SET password=? WHERE id=?", (hash_password(stored_password), user_id))

    # Seed users
    if c.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        c.executemany(
            "INSERT INTO users (username, password, role, name) VALUES (?,?,?,?)",
            [
                ('vendedor',  hash_password('vendas123'),    'vendedor',  'Carla Vendas'),
                ('emissao',   hash_password('emissao123'),   'emissao',   'Lucas Emissão'),
                ('sinistro',  hash_password('sinistro123'),  'sinistro',  'Patrícia Sinistro'),
                ('gestor',    hash_password('gestor123'),    'gestor',    'Carlos Mendes'),
            ]
        )

    # Seed policies
    if SEED_DEMO_DATA and c.execute("SELECT COUNT(*) FROM policies").fetchone()[0] == 0:
        c.executemany(
            "INSERT INTO policies (number,client,insurer,type,start,end,premium,status,seller) VALUES (?,?,?,?,?,?,?,?,?)",
            [
                ('0009821-4','João Ferreira','Porto Seguro','Automóvel','2026-05-15','2027-05-15',1250.0,'Emitida','vendedor'),
                ('0008216-7','Beatriz Lemos','Allianz','Vida','2026-06-01','2027-06-01',840.0,'Emitida','vendedor'),
                ('0007712-0','Carlos Diniz','SulAmérica','Residencial','2026-06-10','2027-06-10',950.0,'Emitida','vendedor'),
                ('APL-2025-001','Ana Paula Souza','Porto Seguro','Automóvel','2025-05-15','2026-05-15',2840.0,'Renovar','vendedor'),
                ('APL-2025-002','Pedro Castro','HDI Seguros','Empresarial','2025-04-10','2026-04-10',5600.0,'Renovar','vendedor'),
            ]
        )

    # Seed leads
    if SEED_DEMO_DATA and c.execute("SELECT COUNT(*) FROM leads").fetchone()[0] == 0:
        c.executemany(
            "INSERT INTO leads (client,phone,source,status,owner,notes,createdBy,createdAt) VALUES (?,?,?,?,?,?,?,?)",
            [
                ('Ana Paula Souza','(53) 99999-1001','Formulário site','Novo','vendedor','Interessada em seguro auto.','Sistema','2026-06-01'),
                ('Rafael Mendes','(53) 99999-1002','Indicação','Em contato','vendedor','Cliente pediu cotação residencial.','gestor','2026-06-02'),
                ('Mariana Costa','(53) 99999-1003','WhatsApp','Aguardando resposta','vendedor','Deseja comparar seguro de vida.','Sistema','2026-06-03'),
                ('Diego Souza','(53) 99999-1004','Telefone','Novo','vendedor','Procura seguro empresarial.','Sistema','2026-06-04'),
                ('Fernanda Lima','(53) 99999-1005','Indicação','Fechado','vendedor','Seguro auto convertido.','gestor','2026-06-05'),
            ]
        )

    # Seed proposals
    if SEED_DEMO_DATA and c.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 0:
        c.executemany(
            "INSERT INTO proposals (policyNumber,client,cpf,insurer,type,seller,status,createdAt,notes,firstDueDate,pdfFilename,pdfOriginalName) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                ('PROP-001','Roberto Farias','123.111.221-26','Porto Seguro','Automóvel','vendedor','Em elaboração','2026-05-28','Aguardando análise','2026-07-10',None,None),
                ('PROP-002','Beatriz Lemos','123.111.222-07','Allianz','Vida','vendedor','Em elaboração','2026-05-29','Enviar proposta','2026-07-15',None,None),
                ('PROP-003','Carlos Diniz','123.111.223-98','SulAmérica','Residencial','vendedor','Aguardando emissão','2026-05-30','Em análise emissão','2026-07-20',None,None),
                ('PROP-004','Maria Oliveira','123.111.224-79','Bradesco Seguros','Vida','vendedor','Devolvida','2026-06-01','Erro cadastral: CPF divergente do documento','2026-07-05',None,None),
            ]
        )

    # Seed sinistros
    if SEED_DEMO_DATA and c.execute("SELECT COUNT(*) FROM sinistros").fetchone()[0] == 0:
        c.executemany(
            "INSERT INTO sinistros (policyNumber,client,cpf,insurer,type,status,openedAt,protocol,description,sinistroDate,avisoDate,oficina,seller,numeroSinistro,veiculoModelo,veiculoPlaca,tipoEnvolvido,isFinalizado) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                ('0009821-4','João Ferreira','123.456.789-09','Porto Seguro','Colisão','Em andamento','2026-05-02','PSB-2026-04821','Colisão traseira na Av. Brasil','2026-04-30','2026-05-01','Oficina Central Auto','vendedor','SIN-2026-001','Honda Civic','ABC-1234','segurado',0),
                ('0008216-7','Maria Santos','987.654.321-00','Allianz','Roubo','Aguardando vistoria','2026-04-28','ALZ-2026-02203','Furto de bagagem','2026-04-25','2026-04-26','Oficina Sul','vendedor','SIN-2026-002','Fiat Uno','XYZ-9999','terceiro',0),
            ]
        )
        rows = c.execute("SELECT id FROM sinistros").fetchall()
        if rows:
            c.executemany(
                "INSERT INTO sinistro_history (sinistro_id,date,event,actor) VALUES (?,?,?,?)",
                [
                    (rows[0][0],'2026-05-02','Sinistro registrado','Patrícia Sinistro'),
                    (rows[0][0],'2026-05-05','Documentação solicitada','Patrícia Sinistro'),
                    (rows[0][0],'2026-05-09','Documentos recebidos','Patrícia Sinistro'),
                    (rows[1][0],'2026-04-28','Sinistro registrado','Patrícia Sinistro'),
                    (rows[1][0],'2026-04-30','Aguardando documentos do cliente','Patrícia Sinistro'),
                ]
            )

    db.commit()
    db.close()
    print("[INFO] Banco de dados inicializado com sucesso.")


# ─────────────────────────────────────────────
# Auth helpers
# ─────────────────────────────────────────────
SESSAO_HORAS = 8  # validade da sessão: uma jornada de trabalho


def get_user_by_token(token):
    if not token:
        return None
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=SESSAO_HORAS)).isoformat()
    db_run("DELETE FROM sessions WHERE created_at <= ?", (cutoff,))
    return db_get(
        "SELECT u.* FROM users u JOIN sessions s ON s.user_id=u.id "
        "WHERE s.token=? AND s.created_at > ? AND COALESCE(u.active, 1)=1",
        (token, cutoff)
    )


def auth_required(f):
    from functools import wraps
    @wraps(f)
    def decorated(*args, **kwargs):
        token = request.headers.get('x-auth-token')
        user = get_user_by_token(token)
        if not user:
            return jsonify(message='Sessão expirada ou inválida.'), 401
        g.user = user
        return f(*args, **kwargs)
    return decorated


def roles_required(*allowed_roles):
    def decorator(f):
        from functools import wraps
        @wraps(f)
        def wrapped(*args, **kwargs):
            token = request.headers.get('x-auth-token')
            user = get_user_by_token(token)
            if not user:
                return jsonify(message='Sessão expirada ou inválida.'), 401
            if user['role'] not in allowed_roles:
                return jsonify(message='Acesso negado.'), 403
            g.user = user
            return f(*args, **kwargs)
        return wrapped
    return decorator


def is_allowed_policy_access(user, policy):
    if not policy:
        return False
    if user['role'] in ('gestor', 'emissao'):
        return True
    if user['role'] == 'vendedor':
        return str(policy.get('seller') or '') == user['username']
    if user['role'] == 'sinistro':
        return True
    return False


def filter_policies_for_user(user, policies):
    if user['role'] in ('gestor', 'emissao'):
        return policies
    if user['role'] == 'vendedor':
        return [p for p in policies if str(p.get('seller') or '') == user['username']]
    if user['role'] == 'sinistro':
        return policies
    return []


VENDEDOR_EDITABLE_STATUS = ('Rascunho', 'Aguardando documentos')
MANUAL_BLOCKED_STATUS = ('Rascunho', 'Aguardando agente', 'Comunicado à seguradora')


def is_hidden_draft(sinistro):
    """Rascunho do vendedor ainda não enviado: o agente de sinistro não enxerga."""
    return (str(sinistro.get('status') or '') == 'Rascunho'
            and str(sinistro.get('origem') or '') == 'vendedor')


def filter_sinistros_for_user(user, sinistros):
    if user['role'] == 'gestor':
        return sinistros
    if user['role'] == 'sinistro':
        return [s for s in sinistros if not is_hidden_draft(s)]
    if user['role'] == 'vendedor':
        return [s for s in sinistros if str(s.get('seller') or '') == user['username']]
    return []


def sinistro_access_ok(user, sinistro):
    if not sinistro:
        return False
    if user['role'] == 'gestor':
        return True
    if user['role'] == 'sinistro':
        return not is_hidden_draft(sinistro)
    if user['role'] == 'vendedor':
        return str(sinistro.get('seller') or '') == user['username']
    return False


# ─────────────────────────────────────────────
# Security helpers
# ─────────────────────────────────────────────
LOGIN_ATTEMPTS = {}
ALLOWED_SINISTRO_STATUS = {
    'Rascunho',
    'Aguardando agente',
    'Em andamento',
    'Aguardando vistoria',
    'Aguardando documentos',
    'Em análise',
    'Aguardando peças',
    'Em reparo',
    'Reparo concluído',
    'Comunicado à seguradora',
    'Finalizado',
}
ALLOWED_SINISTRO_ATTACHMENT_EXTENSIONS = {'.pdf', '.jpg', '.jpeg', '.png'}
MAX_SINISTRO_ATTACHMENTS = 15


def get_client_identifier():
    """IP do cliente para o controle de tentativas de login.

    Atrás de um proxy (como o do Render), o IP real é o ÚLTIMO item do
    X-Forwarded-For, que é acrescentado pelo próprio proxy. Os itens anteriores
    vêm de quem fez a requisição e podem ser forjados, por isso não são usados.
    """
    forwarded = request.headers.get('X-Forwarded-For', '')
    partes = [p.strip() for p in forwarded.split(',') if p.strip()]
    if partes:
        return partes[-1]
    return request.remote_addr or 'unknown'


LOGIN_JANELA_SEGUNDOS = 300      # 5 minutos
LOGIN_MAX_POR_IP = 5             # erros do mesmo IP para o mesmo usuário
LOGIN_MAX_POR_USUARIO = 10       # erros para o mesmo usuário, de qualquer IP


def _chaves_login(username):
    usuario = str(username or '').strip().lower()
    return f"ip:{get_client_identifier()}:{usuario}", f"user:{usuario}"


def _tentativas_recentes(chave, agora):
    recentes = [ts for ts in LOGIN_ATTEMPTS.get(chave, []) if agora - ts < LOGIN_JANELA_SEGUNDOS]
    if recentes:
        LOGIN_ATTEMPTS[chave] = recentes
    else:
        LOGIN_ATTEMPTS.pop(chave, None)
    return recentes


def login_bloqueado(username):
    """True se o usuário está bloqueado. É conferido ANTES da senha, então durante
    o bloqueio nem a senha correta é aceita."""
    agora = datetime.now(timezone.utc).timestamp()
    chave_ip, chave_usuario = _chaves_login(username)
    return (len(_tentativas_recentes(chave_ip, agora)) >= LOGIN_MAX_POR_IP
            or len(_tentativas_recentes(chave_usuario, agora)) >= LOGIN_MAX_POR_USUARIO)


def register_failed_login(username):
    """Registra um erro de senha e devolve True se o usuário ficou bloqueado."""
    agora = datetime.now(timezone.utc).timestamp()
    for chave in _chaves_login(username):
        tentativas = _tentativas_recentes(chave, agora)
        tentativas.append(agora)
        LOGIN_ATTEMPTS[chave] = tentativas
    return login_bloqueado(username)


def clear_failed_logins(username):
    for chave in _chaves_login(username):
        LOGIN_ATTEMPTS.pop(chave, None)


def validate_sinistro_status(status):
    status = str(status or '').strip()
    if status not in ALLOWED_SINISTRO_STATUS:
        return None
    return status


def generate_sinistro_protocol():
    now = datetime.now(timezone.utc)
    year = now.year
    candidate = f"SIN-{year}-00001"
    while True:
        base = db_get("SELECT MAX(id) AS max_id FROM sinistros")
        max_id = int(base['max_id'] or 0) + 1 if base else 1
        candidate = f"SIN-{year}-{max_id:05d}"
        existing = db_get("SELECT 1 FROM sinistros WHERE protocol=?", (candidate,))
        if not existing:
            return candidate


# ─────────────────────────────────────────────
# Static files
# ─────────────────────────────────────────────
@app.route('/')
@app.route('/login')
def login_page():
    return send_from_directory('public', 'login.html')


@app.route('/app')
def app_page():
    return send_from_directory('public', 'index.html')


# ─────────────────────────────────────────────
# API Routes
# ─────────────────────────────────────────────
@app.post('/api/login')
def api_login():
    data = request.json or {}
    username = str(data.get('username', '')).strip()
    password = str(data.get('password', ''))

    if not username or not password:
        return jsonify(message='Credenciais inválidas.'), 400

    if login_bloqueado(username):
        return jsonify(message='Muitas tentativas de login. Tente novamente em alguns minutos.'), 429

    user = db_get("SELECT * FROM users WHERE username=?", (username,))
    if not user or not verify_password(user['password'], password):
        if register_failed_login(username):
            return jsonify(message='Muitas tentativas de login. Tente novamente em alguns minutos.'), 429
        return jsonify(message='Usuário ou senha incorretos.'), 401

    if not int(user.get('active') if user.get('active') is not None else 1):
        return jsonify(message='Usuário desativado. Fale com o gestor.'), 403

    if not user['password'].startswith(('pbkdf2:', 'scrypt:', 'argon2:')):
        db_run("UPDATE users SET password=? WHERE id=?", (hash_password(password), user['id']))

    clear_failed_logins(username)

    db_run("DELETE FROM sessions WHERE user_id=?", (user['id'],))
    token = secrets.token_hex(32)
    db_run(
        "INSERT INTO sessions (token,user_id,created_at) VALUES (?,?,?)",
        (token, user['id'], datetime.now(timezone.utc).isoformat())
    )
    print(f"[INFO] Login: {username} ({user['role']})")
    return jsonify(token=token, name=user['name'], role=user['role'])


@app.get('/api/me')
@auth_required
def api_me():
    u = g.user
    return jsonify(name=u['name'], role=u['role'], username=u['username'])


@app.get('/api/logout')
@auth_required
def api_logout():
    token = request.headers.get('x-auth-token')
    db_run("DELETE FROM sessions WHERE token=?", (token,))
    return jsonify(success=True)


@app.get('/api/overview')
@auth_required
def api_overview():
    u = g.user
    policies = db_all("SELECT * FROM policies LIMIT 200")
    sinistros = db_all("SELECT * FROM sinistros ORDER BY id DESC LIMIT 500")

    if u['role'] == 'gestor':
        leads = db_all("SELECT * FROM leads LIMIT 200")
        proposals = db_all("SELECT * FROM proposals LIMIT 200")
    elif u['role'] == 'vendedor':
        policies = filter_policies_for_user(u, policies)
        sinistros = filter_sinistros_for_user(u, sinistros)
        leads = db_all("SELECT * FROM leads WHERE owner=? LIMIT 200", (u['username'],))
        proposals = db_all("SELECT * FROM proposals WHERE seller=? LIMIT 200", (u['username'],))
    elif u['role'] == 'sinistro':
        policies = []
        leads = []
        proposals = []
        sinistros = filter_sinistros_for_user(u, sinistros)
    elif u['role'] == 'emissao':
        policies = []
        leads = []
        proposals = db_all("SELECT * FROM proposals LIMIT 200")
        sinistros = []
    else:
        policies = []
        leads = []
        proposals = []
        sinistros = []

    active = sum(1 for p in policies if p['status'] == 'Emitida')
    renewal = sum(1 for p in policies if p['status'] != 'Emitida')

    open_leads = sum(1 for l in leads if l['status'] not in ('Fechado', 'Não fechado', 'Convertido'))
    pending = sum(1 for p in proposals if p['status'] in ('Em elaboração', 'Aguardando emissão', 'Devolvida'))

    return jsonify(
        activePolicies=active,
        renewalPending=renewal,
        openLeads=open_leads,
        pendingProposals=pending,
        proposalsCreated=len(proposals),
        sinistrosAtivos=sum(1 for s in sinistros if not s.get('isFinalizado')),
        sinistrosFinalizados=sum(1 for s in sinistros if s.get('isFinalizado')),
        aguardandoVistoria=sum(1 for s in sinistros if s['status'] == 'Aguardando vistoria'),
        aguardandoDocumentos=sum(1 for s in sinistros if s['status'] == 'Aguardando documentos'),
        emReparo=sum(1 for s in sinistros if s['status'] == 'Em reparo'),
        emAnalise=sum(1 for s in sinistros if s['status'] == 'Em análise'),
        sinistrosRecentes=sinistros[:6]
    )


@app.get('/api/leads')
@auth_required
def api_leads():
    u = g.user
    if u['role'] == 'gestor':
        leads = db_all("SELECT * FROM leads ORDER BY id DESC LIMIT 200")
    elif u['role'] == 'vendedor':
        leads = db_all("SELECT * FROM leads WHERE owner=? ORDER BY id DESC LIMIT 200", (u['username'],))
    else:
        leads = []
    return jsonify(leads)


@app.post('/api/leads')
@auth_required
def api_create_lead():
    u = g.user
    if u['role'] != 'gestor':
        return jsonify(message='Apenas o gestor pode enviar indicações.'), 403

    data = request.json or {}
    client = str(data.get('client', '')).strip()
    phone = str(data.get('phone', '')).strip()
    owner = str(data.get('owner', 'vendedor')).strip()
    notes = str(data.get('notes', '')).strip()
    source = str(data.get('source', 'Indicação do gestor')).strip()

    if not client or not phone or not notes:
        return jsonify(message='Informe nome, telefone e descrição da indicação.'), 400
    err = phone_error(phone)
    if err:
        return jsonify(message=err), 400

    seller = db_get("SELECT username FROM users WHERE username=? AND role='vendedor' AND COALESCE(active, 1)=1", (owner,))
    if not seller:
        return jsonify(message='Vendedor não encontrado.'), 404

    created_at = datetime.now(timezone.utc).strftime('%Y-%m-%d')
    lid = db_run(
        "INSERT INTO leads (client,phone,source,status,owner,notes,createdBy,createdAt) VALUES (?,?,?,?,?,?,?,?)",
        (client, phone, source, 'Novo', owner, notes, u['username'], created_at)
    )
    lead = db_get("SELECT * FROM leads WHERE id=?", (lid,))
    notificar(owner, 'indicacao', f'Nova indicação: {client}', notes, 'screen:indicacoes', ator=u['username'])
    print(f"[INFO] Indicação enviada para {owner}: {client}")
    return jsonify(lead), 201


@app.put('/api/leads/<int:lid>/status')
@auth_required
def api_update_lead_status(lid):
    u = g.user
    lead = db_get("SELECT * FROM leads WHERE id=?", (lid,))
    if not lead:
        return jsonify(message='Indicação não encontrada.'), 404

    if u['role'] != 'gestor' and lead['owner'] != u['username']:
        return jsonify(message='Acesso negado.'), 403

    data = request.json or {}
    status = str(data.get('status', '')).strip()
    notes = str(data.get('notes', '')).strip()
    allowed = {'Novo', 'Em contato', 'Aguardando resposta', 'Em proposta', 'Fechado', 'Não fechado'}
    if status not in allowed:
        return jsonify(message='Status inválido.'), 400

    if notes:
        db_run("UPDATE leads SET status=?, notes=? WHERE id=?", (status, notes, lid))
    else:
        db_run("UPDATE leads SET status=? WHERE id=?", (status, lid))
    updated = db_get("SELECT * FROM leads WHERE id=?", (lid,))
    if status in ('Fechado', 'Não fechado') and status != lead['status']:
        destino = [lead.get('createdBy')] if lead.get('createdBy') in usuarios_do_perfil('gestor') else usuarios_do_perfil('gestor')
        notificar(destino, 'indicacao', f"Indicação {status.lower()}: {lead['client']}",
                  f"{u['name']} marcou a indicação como {status}." + (f" {notes}" if notes else ''),
                  'screen:indicacoes', ator=u['username'])
    print(f"[INFO] Status da indicação {lid} atualizado para {status} por {u['username']}")
    return jsonify(updated)


@app.get('/api/propostas')
@auth_required
def api_propostas_get():
    u = g.user
    if u['role'] in ('gestor', 'emissao'):
        props = db_all(
            "SELECT * FROM proposals ORDER BY CASE WHEN firstDueDate IS NULL OR firstDueDate='' THEN 1 ELSE 0 END, firstDueDate ASC, id DESC LIMIT 200"
        )
    elif u['role'] == 'vendedor':
        props = db_all(
            "SELECT * FROM proposals WHERE seller=? ORDER BY CASE WHEN firstDueDate IS NULL OR firstDueDate='' THEN 1 ELSE 0 END, firstDueDate ASC, id DESC LIMIT 200",
            (u['username'],)
        )
    else:
        props = []
    return jsonify(props)


@app.get('/api/propostas/<int:pid>')
@auth_required
def api_proposta_details(pid):
    u = g.user
    prop = db_get("SELECT * FROM proposals WHERE id=?", (pid,))
    if not prop:
        return jsonify(message='Proposta não encontrada.'), 404
    if not proposal_access_ok(u, prop):
        return jsonify(message='Acesso negado.'), 403
    history = db_all(
        "SELECT * FROM proposal_history WHERE proposal_id=? ORDER BY date DESC",
        (pid,)
    )
    return jsonify({**prop, 'history': history})


@app.get('/api/propostas/<int:pid>/pdf')
@auth_required
def api_proposta_pdf(pid):
    u = g.user
    prop = db_get("SELECT * FROM proposals WHERE id=?", (pid,))
    if not prop:
        return jsonify(message='Proposta não encontrada.'), 404
    if not proposal_access_ok(u, prop):
        return jsonify(message='Acesso negado.'), 403
    if not prop.get('pdfFilename'):
        return jsonify(message='PDF da proposta não disponível.'), 404
    return send_from_directory(
        PROPOSTAS_UPLOAD,
        prop['pdfFilename'],
        as_attachment=False,
        download_name=prop.get('pdfOriginalName') or 'proposta.pdf'
    )


@app.post('/api/propostas')
@auth_required
def api_propostas_post():
    u = g.user
    if u['role'] != 'vendedor':
        return jsonify(message='Acesso negado.'), 403

    if request.content_type and 'multipart/form-data' in request.content_type:
        client = str(request.form.get('client', '')).strip()
        cpf = str(request.form.get('cpf', '')).strip()
        insurer = str(request.form.get('insurer', '')).strip()
        ptype = str(request.form.get('type', '')).strip()
        notes = str(request.form.get('notes', '')).strip()
        first_due = str(request.form.get('firstDueDate', '')).strip()
        start = str(request.form.get('start', '')).strip()
        end = str(request.form.get('end', '')).strip()
        phone = str(request.form.get('phone', '')).strip()
        pdf_file = request.files.get('pdf')
    else:
        data = request.json or {}
        client = str(data.get('client', '')).strip()
        cpf = str(data.get('cpf', '')).strip()
        insurer = str(data.get('insurer', '')).strip()
        ptype = str(data.get('type', '')).strip()
        notes = str(data.get('notes', '')).strip()
        first_due = str(data.get('firstDueDate', '')).strip()
        start = str(data.get('start', '')).strip()
        end = str(data.get('end', '')).strip()
        phone = str(data.get('phone', '')).strip()
        pdf_file = None

    if not client or not cpf or not insurer or not ptype:
        return jsonify(message='Informe cliente, CPF, seguradora e tipo de seguro.'), 400
    err = cpf_error(cpf) or phone_error(phone, required=False)
    if err:
        return jsonify(message=err), 400
    if start and not end:
        end = add_one_year(start)

    pdf_filename, pdf_original = None, None
    if pdf_file and pdf_file.filename:
        try:
            pdf_filename, pdf_original = save_pdf_upload(pdf_file, PROPOSTAS_UPLOAD, 'prop')
        except ValueError as e:
            return jsonify(message=str(e)), 400

    import time
    policy_number = f"PROP-{int(time.time())}"
    created_at = datetime.now(timezone.utc).strftime('%Y-%m-%d')

    lid = db_run(
        """INSERT INTO proposals (policyNumber,client,cpf,insurer,type,seller,status,createdAt,notes,firstDueDate,start,end,pdfFilename,pdfOriginalName,phone)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (policy_number, client, cpf, insurer, ptype, u['username'], 'Em elaboração', created_at, notes, first_due or None, start or None, end or None, pdf_filename, pdf_original, phone or None)
    )
    log_proposal_history(lid, 'Proposta criada', u['name'])
    prop = db_get("SELECT * FROM proposals WHERE id=?", (lid,))
    print(f"[INFO] Proposta criada: {policy_number} por {u['username']}")
    return jsonify(prop), 201


@app.put('/api/propostas/<int:pid>')
@auth_required
def api_proposta_update(pid):
    """Vendedor corrige proposta devolvida."""
    u = g.user
    prop = db_get("SELECT * FROM proposals WHERE id=?", (pid,))
    if not prop:
        return jsonify(message='Proposta não encontrada.'), 404
    if u['role'] != 'vendedor' or prop['seller'] != u['username']:
        return jsonify(message='Acesso negado.'), 403
    if prop['status'] not in ('Devolvida', 'Em elaboração'):
        return jsonify(message='Somente propostas em elaboração ou devolvidas podem ser editadas.'), 400

    if request.content_type and 'multipart/form-data' in request.content_type:
        client = str(request.form.get('client', prop['client'] or '')).strip()
        cpf = str(request.form.get('cpf', prop['cpf'] or '')).strip()
        insurer = str(request.form.get('insurer', prop['insurer'] or '')).strip()
        ptype = str(request.form.get('type', prop['type'] or '')).strip()
        notes = str(request.form.get('notes', prop['notes'] or '')).strip()
        first_due = str(request.form.get('firstDueDate', prop['firstDueDate'] or '')).strip()
        start = str(request.form.get('start', prop.get('start') or '')).strip()
        end = str(request.form.get('end', prop.get('end') or '')).strip()
        pdf_file = request.files.get('pdf')
    else:
        data = request.json or {}
        client = str(data.get('client', prop['client'] or '')).strip()
        cpf = str(data.get('cpf', prop['cpf'] or '')).strip()
        insurer = str(data.get('insurer', prop['insurer'] or '')).strip()
        ptype = str(data.get('type', prop['type'] or '')).strip()
        notes = str(data.get('notes', prop['notes'] or '')).strip()
        first_due = str(data.get('firstDueDate', prop['firstDueDate'] or '')).strip()
        start = str(data.get('start', prop.get('start') or '')).strip()
        end = str(data.get('end', prop.get('end') or '')).strip()
        pdf_file = None

    err = cpf_error(cpf)
    if err:
        return jsonify(message=err), 400
    if start and not end:
        end = add_one_year(start)

    pdf_filename = prop.get('pdfFilename')
    pdf_original = prop.get('pdfOriginalName')
    if pdf_file and pdf_file.filename:
        try:
            pdf_filename, pdf_original = save_pdf_upload(pdf_file, PROPOSTAS_UPLOAD, f'prop{pid}')
        except ValueError as e:
            return jsonify(message=str(e)), 400

    db_run(
        """UPDATE proposals SET client=?, cpf=?, insurer=?, type=?, notes=?, firstDueDate=?, start=?, end=?,
           pdfFilename=?, pdfOriginalName=? WHERE id=?""",
        (client, cpf, insurer, ptype, notes, first_due or None, start or None, end or None, pdf_filename, pdf_original, pid)
    )
    event = 'Proposta corrigida' if prop['status'] == 'Devolvida' else 'Proposta atualizada'
    log_proposal_history(pid, event, u['name'])
    updated = db_get("SELECT * FROM proposals WHERE id=?", (pid,))
    return jsonify(updated)


@app.post('/api/propostas/<int:pid>/send')
@auth_required
def api_proposta_send(pid):
    u = g.user
    prop = db_get("SELECT * FROM proposals WHERE id=?", (pid,))
    if not prop:
        return jsonify(message='Proposta não encontrada.'), 404
    if u['role'] != 'vendedor' or prop['seller'] != u['username']:
        return jsonify(message='Acesso negado.'), 403
    if prop['status'] not in ('Em elaboração', 'Devolvida'):
        return jsonify(message='Proposta não pode ser enviada neste status.'), 400

    was_devolvida = prop['status'] == 'Devolvida'
    db_run("UPDATE proposals SET status=? WHERE id=?", ('Aguardando emissão', pid))
    log_proposal_history(pid, 'Proposta reenviada para emissão' if was_devolvida else 'Proposta enviada para emissão', u['name'])
    notificar(usuarios_do_perfil('emissao'), 'proposta',
              ('Proposta corrigida e reenviada: ' if was_devolvida else 'Nova proposta na fila: ') + str(prop['client']),
              f"{prop['insurer']} · {prop['type']} · enviada por {u['name']}", f'proposta:{pid}', ator=u['username'])
    updated = db_get("SELECT * FROM proposals WHERE id=?", (pid,))
    print(f"[INFO] Proposta {pid} enviada para emissão por {u['username']}")
    return jsonify(updated)


@app.post('/api/propostas/<int:pid>/emit')
@auth_required
def api_proposta_emit(pid):
    """Emissão anexa PDF da apólice e marca como Emitida."""
    u = g.user
    if u['role'] not in ('emissao', 'gestor'):
        return jsonify(message='Acesso negado.'), 403

    prop = db_get("SELECT * FROM proposals WHERE id=?", (pid,))
    if not prop:
        return jsonify(message='Proposta não encontrada.'), 404
    if prop['status'] != 'Aguardando emissão':
        return jsonify(message='Proposta não está aguardando emissão.'), 400

    policy_number = str(request.form.get('policyNumber', '') or prop.get('policyNumber') or '').strip()
    pdf_file = request.files.get('pdf')
    if not policy_number:
        return jsonify(message='Informe o número da apólice.'), 400
    if not pdf_file or not pdf_file.filename:
        return jsonify(message='Anexe o PDF da apólice emitida no portal da seguradora.'), 400

    existing = db_get("SELECT id FROM policies WHERE number=?", (policy_number,))
    if existing:
        return jsonify(message='Número da apólice já existe no cadastro. Escolha outro número para a emissão.'), 400

    # Parcelas (opcional): prêmio total, quantidade e 1º vencimento
    plano = None
    premio_txt = str(request.form.get('premio', '') or '').strip()
    qtd_txt = str(request.form.get('parcelas', '') or '').strip()
    if premio_txt or qtd_txt:
        plano, erro_plano = validar_plano_parcelas(
            premio_txt, qtd_txt, request.form.get('primeiroVencimento') or prop.get('firstDueDate'))
        if erro_plano:
            return jsonify(message=erro_plano), 400

    try:
        pdf_filename, pdf_original = save_pdf_upload(pdf_file, POLICIES_UPLOAD, f'pol{pid}')
    except ValueError as e:
        return jsonify(message=str(e)), 400

    # Vigência: usa a informada na proposta; sem ela, 1 ano a partir de hoje
    hoje = datetime.now(timezone.utc).strftime('%Y-%m-%d')
    start = prop.get('start') if parse_data(prop.get('start')) else hoje
    end = prop.get('end') if parse_data(prop.get('end')) else add_one_year(start)

    policy_id = db_run(
        """INSERT INTO policies (number,client,cpf,insurer,type,start,end,premium,status,seller,phone,pdfFilename,pdfOriginalName)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (policy_number, prop['client'], prop.get('cpf'), prop['insurer'], prop['type'], start, end,
         plano['premio'] if plano else 0, 'Emitida', prop['seller'], prop.get('phone'), pdf_filename, pdf_original)
    )
    if plano:
        gerar_parcelas(policy_id, plano)

    db_run("UPDATE proposals SET status=?, policyNumber=? WHERE id=?", ('Emitida', policy_number, pid))
    log_proposal_history(pid, f'Apólice {policy_number} anexada — status Emitida', u['name'])
    if plano:
        log_proposal_history(pid, f"Parcelamento registrado: {plano['quantidade']}x de {formatar_reais(plano['premio'] / plano['quantidade'])}", u['name'])
    notificar(prop['seller'], 'proposta', f"Apólice emitida: {prop['client']}",
              f"Apólice {policy_number} ({prop['insurer']}) emitida por {u['name']}.", 'screen:apolice', ator=u['username'])
    updated = db_get("SELECT * FROM proposals WHERE id=?", (pid,))
    print(f"[INFO] Proposta {pid} emitida: {policy_number} por {u['username']}")
    return jsonify(updated)


@app.post('/api/propostas/<int:pid>/approve')
@auth_required
def api_approve(pid):
    """Legado — redireciona fluxo para emit com aviso."""
    return jsonify(message='Use o fluxo de emissão: anexe o PDF da apólice e informe o número.'), 400


@app.post('/api/propostas/<int:pid>/reject')
@auth_required
def api_reject(pid):
    u = g.user
    if u['role'] not in ('emissao', 'gestor'):
        return jsonify(message='Acesso negado.'), 403

    prop = db_get("SELECT * FROM proposals WHERE id=?", (pid,))
    if not prop:
        return jsonify(message='Proposta não encontrada.'), 404
    if prop['status'] != 'Aguardando emissão':
        return jsonify(message='Somente propostas aguardando emissão podem ser devolvidas.'), 400

    data = request.json or {}
    reason = str(data.get('reason', '')).strip()
    notes_extra = str(data.get('notes', '')).strip()
    allowed = {
        'Pagamento recusado', 'Vistoria pendente', 'Documentação incompleta',
        'Erro cadastral', 'Outros'
    }
    if reason and reason not in allowed:
        return jsonify(message='Motivo de devolução inválido.'), 400

    if reason:
        notes = f"{reason}" + (f": {notes_extra}" if notes_extra else '')
    else:
        notes = notes_extra or 'Devolvida pela emissão'

    db_run("UPDATE proposals SET status=?, notes=? WHERE id=?", ('Devolvida', notes, pid))
    log_proposal_history(pid, f'Proposta devolvida — {notes}', u['name'])
    notificar(prop['seller'], 'proposta', f"Proposta devolvida: {prop['client']}",
              f"Motivo: {notes}", 'screen:seguros', ator=u['username'])
    print(f"[INFO] Proposta devolvida: {prop['policyNumber']} por {u['username']}")
    return jsonify({**prop, 'status': 'Devolvida', 'notes': notes})


@app.get('/api/renovacoes')
@auth_required
def api_renovacoes():
    u = g.user
    now = datetime.now(timezone.utc)
    today = now.strftime('%Y-%m-%d')
    month_start = now.strftime('%Y-%m-01')
    if now.month == 12:
        month_end = f"{now.year}-12-31"
    else:
        next_month = datetime(now.year, now.month + 1, 1)
        month_end = (next_month - timedelta(days=1)).strftime('%Y-%m-%d')

    due_window_start = today
    due_window_end = (now + timedelta(days=45)).strftime('%Y-%m-%d')

    if u['role'] == 'gestor':
        pending = db_all(
            """SELECT * FROM policies
               WHERE (
                   status IN ('Renovar', 'Renovação solicitada')
                   OR (
                       status NOT IN ('Não renovada','Fechado','Finalizado')
                       AND end IS NOT NULL
                       AND end >= ? AND end <= ?
                   )
               )
               ORDER BY end ASC LIMIT 200""",
            (due_window_start, due_window_end)
        )
        not_renewed = db_all(
            "SELECT * FROM policies WHERE status='Não renovada' ORDER BY end DESC LIMIT 200"
        )
    elif u['role'] == 'vendedor':
        pending = db_all(
            """SELECT * FROM policies
               WHERE seller=? AND (
                   status IN ('Renovar', 'Renovação solicitada')
                   OR (
                       status NOT IN ('Não renovada','Fechado','Finalizado')
                       AND end IS NOT NULL
                       AND end >= ? AND end <= ?
                   )
               )
               ORDER BY end ASC LIMIT 200""",
            (u['username'], due_window_start, due_window_end)
        )
        not_renewed = db_all(
            "SELECT * FROM policies WHERE seller=? AND status='Não renovada' ORDER BY end DESC LIMIT 200",
            (u['username'],)
        )
    else:
        pending = []
        not_renewed = []
    return jsonify({'pending': pending, 'notRenewed': not_renewed})


@app.get('/api/apolices')
@auth_required
def api_apolices():
    u = g.user
    search = request.args.get('search', '').strip().lower()
    if search:
        q = f"%{search}%"
        rows = db_all(
            """SELECT * FROM policies
               WHERE lower(number) LIKE ? OR lower(client) LIKE ? OR lower(insurer) LIKE ?
                  OR lower(COALESCE(cpf,'')) LIKE ?
               ORDER BY id DESC LIMIT 200""",
            (q, q, q, q)
        )
    else:
        rows = db_all("SELECT * FROM policies ORDER BY id DESC LIMIT 200")

    if u['role'] == 'vendedor':
        rows = filter_policies_for_user(u, rows)
    elif u['role'] == 'sinistro':
        if not search:
            rows = []
    if rows and u['role'] in ('vendedor', 'emissao', 'gestor'):
        hoje = datetime.now(timezone.utc).strftime('%Y-%m-%d')
        ids = [r['id'] for r in rows]
        marcas = ','.join('?' * len(ids))
        contagem = {c['policy_id']: c for c in db_all(
            f"""SELECT policy_id, COUNT(*) AS total,
                      SUM(CASE WHEN status='Paga' THEN 1 ELSE 0 END) AS pagas,
                      SUM(CASE WHEN status!='Paga' AND vencimento < ? THEN 1 ELSE 0 END) AS atrasadas
               FROM installments WHERE policy_id IN ({marcas}) GROUP BY policy_id""", [hoje] + ids)}
        for r in rows:
            c = contagem.get(r['id'])
            r['parcelas'] = {'total': c['total'], 'pagas': c['pagas'] or 0, 'atrasadas': c['atrasadas'] or 0} if c else None
    return jsonify(rows)


@app.get('/api/clientes/buscar')
@roles_required('vendedor', 'sinistro', 'gestor')
def api_clientes_buscar():
    """Busca dados do cliente por CPF ou número da apólice (para preencher formulários de sinistro)."""
    u = g.user
    cpf_digits = only_digits(request.args.get('cpf', ''))
    numero = str(request.args.get('apolice', '')).strip().lower()
    if len(cpf_digits) != 11 and len(numero) < 3:
        return jsonify(found=False, policies=[])

    rows = filter_policies_for_user(u, db_all("SELECT * FROM policies ORDER BY id DESC"))
    if numero:
        matches = [p for p in rows if str(p.get('number') or '').strip().lower() == numero]
    else:
        matches = [p for p in rows if only_digits(p.get('cpf')) == cpf_digits]
    if not matches:
        return jsonify(found=False, policies=[])

    matches.sort(key=lambda p: str(p.get('end') or ''), reverse=True)
    main = matches[0]
    main_cpf = only_digits(main.get('cpf'))

    # Último veículo informado em sinistros anteriores desse cliente/apólice (respeitando a visibilidade)
    veic = {'veiculoModelo': '', 'veiculoPlaca': ''}
    sinistros = db_all("SELECT * FROM sinistros ORDER BY id DESC LIMIT 500")
    if u['role'] == 'vendedor':
        sinistros = [x for x in sinistros if str(x.get('seller') or '') == u['username']]
    for sn in sinistros:
        same = (sn.get('policyNumber') == main.get('number')) or (main_cpf and only_digits(sn.get('cpf')) == main_cpf)
        if same and (sn.get('veiculoModelo') or sn.get('veiculoPlaca')):
            veic = {'veiculoModelo': sn.get('veiculoModelo') or '', 'veiculoPlaca': sn.get('veiculoPlaca') or ''}
            break

    def pub(p):
        return {k: p.get(k) for k in ('number', 'client', 'cpf', 'phone', 'insurer', 'type', 'status', 'start', 'end')}

    return jsonify(found=True, policy=pub(main), policies=[pub(p) for p in matches], **veic)


@app.get('/api/apolices/<int:pid>')
@auth_required
def api_apolice_details(pid):
    u = g.user
    policy = db_get('SELECT * FROM policies WHERE id=?', (pid,))
    if not policy:
        return jsonify(message='Apólice não encontrada.'), 404
    if not is_allowed_policy_access(u, policy):
        return jsonify(message='Acesso negado.'), 403
    return jsonify(policy)


@app.put('/api/apolices/<int:pid>/status')
@auth_required
def api_policy_status(pid):
    u = g.user
    if u['role'] not in ('gestor', 'vendedor'):
        return jsonify(message='Acesso negado.'), 403

    policy = db_get('SELECT * FROM policies WHERE id=?', (pid,))
    if not policy:
        return jsonify(message='Apólice não encontrada.'), 404
    if u['role'] == 'vendedor' and policy.get('seller') != u['username']:
        return jsonify(message='Acesso negado.'), 403

    data = request.json or {}
    status = str(data.get('status', '')).strip()
    allowed = {'Emitida', 'Renovar', 'Renovação solicitada', 'Não renovada', 'Finalizado', 'Fechado'}
    if status not in allowed:
        return jsonify(message='Status inválido.'), 400

    notes = str(data.get('notes', policy.get('notes') or '')).strip()
    return_reason = str(data.get('returnReason', policy.get('returnReason') or notes or '')).strip()
    if status == 'Renovação solicitada':
        phone = str(data.get('phone', policy.get('phone') or '')).strip()
        end_date = str(data.get('end', policy.get('end') or '')).strip()
        if not phone:
            return jsonify(message='Informe telefone para a renovação.'), 400
        err = phone_error(phone)
        if err:
            return jsonify(message=err), 400
        if not end_date:
            return jsonify(message='Informe a final de vigência para a renovação.'), 400
        db_run('UPDATE policies SET status=?, phone=?, end=?, returnReason=?, notes=? WHERE id=?', (status, phone, end_date, '', notes, pid))
    elif status == 'Não renovada':
        if not return_reason:
            return jsonify(message='Informe o motivo para não renovada.'), 400
        db_run('UPDATE policies SET status=?, notes=?, returnReason=? WHERE id=?', (status, notes or return_reason, return_reason, pid))
    else:
        if notes:
            db_run('UPDATE policies SET status=?, notes=?, returnReason=? WHERE id=?', (status, notes, return_reason or '', pid))
        else:
            db_run('UPDATE policies SET status=?, returnReason=? WHERE id=?', (status, return_reason or '', pid))

    updated = db_get('SELECT * FROM policies WHERE id=?', (pid,))
    if status != policy.get('status'):
        if u['role'] == 'gestor' and status == 'Renovação solicitada':
            notificar(policy.get('seller'), 'renovacao', f"Renovação para você: {policy['client']}",
                      f"Apólice {policy['number']} · vigência até {updated.get('end') or '-'}", 'screen:renovacao', ator=u['username'])
        elif u['role'] == 'vendedor' and status == 'Não renovada':
            notificar(usuarios_do_perfil('gestor'), 'renovacao', f"Não renovada: {policy['client']}",
                      f"{u['name']} informou: {return_reason}", 'screen:renovacao', ator=u['username'])
    print(f"[INFO] Apólice {pid} atualizada para status {status} por {u['username']}")
    return jsonify(updated)


def build_simple_pdf(title, lines):
    """Gera um PDF simples sem dependencias externas."""
    def clean(text):
        return str(text or '').replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')

    y = 780
    content = ["BT", "/F1 18 Tf", f"72 {y} Td", f"({clean(title)}) Tj"]
    y -= 34
    content.extend(["/F1 11 Tf"])
    for line in lines:
        content.append(f"72 {y} Td")
        content.append(f"({clean(line)}) Tj")
        y -= 18
    content.append("ET")

    stream = "\n".join(content).encode('latin-1', errors='replace')
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]

    pdf = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf.extend(f"{index} 0 obj\n".encode())
        pdf.extend(obj)
        pdf.extend(b"\nendobj\n")

    xref = len(pdf)
    pdf.extend(f"xref\n0 {len(objects) + 1}\n".encode())
    pdf.extend(b"0000000000 65535 f \n")
    for offset in offsets:
        pdf.extend(f"{offset:010d} 00000 n \n".encode())
    pdf.extend(f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode())
    return bytes(pdf)


@app.post('/api/apolices/<int:pid>/upload')
@auth_required
def api_policy_upload(pid):
    """Anexa PDF à apólice. Se phone+end+seller forem enviados, marca como Renovação solicitada."""
    u = g.user
    if u['role'] not in ('gestor', 'vendedor', 'emissao'):
        return jsonify(message='Acesso negado.'), 403

    policy = db_get("SELECT * FROM policies WHERE id=?", (pid,))
    if not policy:
        return jsonify(message='Apólice não encontrada.'), 404
    if u['role'] == 'vendedor' and policy.get('seller') != u['username']:
        return jsonify(message='Acesso negado.'), 403

    pdf_file = request.files.get('pdf')
    if not pdf_file or not pdf_file.filename:
        return jsonify(message='Anexe o PDF da apólice.'), 400

    phone = str(request.form.get('phone', '')).strip()
    end_date = str(request.form.get('end', '')).strip()
    seller = str(request.form.get('seller', '')).strip()

    is_renewal = bool(phone or end_date or seller)

    if is_renewal:
        if not phone:
            return jsonify(message='Informe telefone para a renovação.'), 400
        err = phone_error(phone)
        if err:
            return jsonify(message=err), 400
        if not end_date:
            return jsonify(message='Informe a final de vigência para a renovação.'), 400
        if u['role'] == 'vendedor':
            return jsonify(message='Vendedor não pode reatribuir apólice nem alterar o vendedor no upload.'), 403
        if not seller:
            return jsonify(message='Informe o vendedor para enviar a renovação.'), 400
        seller_user = db_get("SELECT username FROM users WHERE username=? AND role='vendedor' AND COALESCE(active, 1)=1", (seller,))
        if not seller_user:
            return jsonify(message='Vendedor inválido.'), 400

    try:
        pdf_filename, pdf_original = save_pdf_upload(pdf_file, POLICIES_UPLOAD, f'pol{pid}')
    except ValueError as e:
        return jsonify(message=str(e)), 400

    if is_renewal:
        db_run('UPDATE policies SET pdfFilename=?, pdfOriginalName=?, status=?, phone=?, end=?, seller=? WHERE id=?',
               (pdf_filename, pdf_original, 'Renovação solicitada', phone, end_date, seller, pid))
        print(f"[INFO] PDF da apólice {pid} anexado e renovação solicitada por {u['username']} para vendedor {seller}")
    else:
        db_run('UPDATE policies SET pdfFilename=?, pdfOriginalName=? WHERE id=?',
               (pdf_filename, pdf_original, pid))
        print(f"[INFO] PDF da apólice {pid} anexado por {u['username']}")

    updated = db_get('SELECT * FROM policies WHERE id=?', (pid,))
    return jsonify(updated)


@app.post('/api/renovacoes')
@auth_required
def api_create_renewal():
    """Permite ao gestor criar uma renovação mesmo sem ter uma apólice existente."""
    u = g.user
    if u['role'] != 'gestor':
        return jsonify(message='Acesso negado.'), 403

    pdf_file = request.files.get('pdf')
    if not pdf_file or not pdf_file.filename:
        return jsonify(message='Anexe o PDF da apólice.'), 400

    client = str(request.form.get('client', '')).strip()
    cpf = str(request.form.get('cpf', '')).strip()
    insurer = str(request.form.get('insurer', '')).strip()
    ptype = str(request.form.get('type', 'Desconhecido')).strip()
    phone = str(request.form.get('phone', '')).strip()
    start_date = str(request.form.get('start', '')).strip()
    end_date = str(request.form.get('end', '')).strip()
    seller = str(request.form.get('seller', '')).strip()

    if not client or not cpf or not insurer:
        return jsonify(message='Informe cliente, CPF e seguradora.'), 400
    err = cpf_error(cpf) or phone_error(phone)
    if err:
        return jsonify(message=err), 400
    if start_date and not end_date:
        end_date = add_one_year(start_date)
    if not phone:
        return jsonify(message='Informe telefone para a renovação.'), 400
    if not start_date:
        return jsonify(message='Informe o início da vigência para a renovação.'), 400
    if not end_date:
        return jsonify(message='Informe a final de vigência para a renovação.'), 400
    if not seller:
        return jsonify(message='Informe o vendedor para enviar a renovação.'), 400

    seller_user = db_get("SELECT username FROM users WHERE username=? AND role='vendedor' AND COALESCE(active, 1)=1", (seller,))
    if not seller_user:
        return jsonify(message='Vendedor inválido.'), 400

    try:
        pdf_filename, pdf_original = save_pdf_upload(pdf_file, POLICIES_UPLOAD, f'ren{int(datetime.now(timezone.utc).timestamp())}')
    except ValueError as e:
        return jsonify(message=str(e)), 400

    # Gerar número temporário único
    import time
    number = f"REN-{int(time.time())}"
    start = datetime.now(timezone.utc).strftime('%Y-%m-%d')
    premium = 0

    pid = db_run(
        "INSERT INTO policies (number,client,cpf,insurer,type,start,end,premium,status,seller,phone,pdfFilename,pdfOriginalName) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (number, client, cpf, insurer, ptype, start_date, end_date, premium, 'Renovação solicitada', seller, phone, pdf_filename, pdf_original)
    )
    created = db_get('SELECT * FROM policies WHERE id=?', (pid,))
    notificar(seller, 'renovacao', f'Nova renovação para você: {client}',
              f'{insurer} · vigência até {end_date}', 'screen:renovacao', ator=u['username'])
    print(f"[INFO] Renovação criada pelo gestor {u['username']} para vendedor {seller}: apólice {number}")
    return jsonify(created), 201


@app.get('/api/vendedores')
@auth_required
def api_vendedores():
    sellers = db_all("SELECT username, name FROM users WHERE role='vendedor' AND COALESCE(active, 1)=1")
    return jsonify(sellers)


@app.get('/api/apolices/<int:pid>/pdf')
@auth_required
def api_policy_pdf(pid):
    u = g.user
    policy = db_get("SELECT * FROM policies WHERE id=?", (pid,))
    if not policy:
        return jsonify(message='Apolice nao encontrada.'), 404
    if not is_allowed_policy_access(u, policy):
        return jsonify(message='Acesso negado.'), 403

    if policy.get('pdfFilename'):
        return send_from_directory(
            POLICIES_UPLOAD,
            policy['pdfFilename'],
            as_attachment=True,
            download_name=policy.get('pdfOriginalName') or f"apolice-{policy['number']}.pdf"
        )

    lines = [
        f"Apolice: {policy['number']}",
        f"Cliente: {policy['client']}",
        f"CPF: {policy.get('cpf') or '-'}",
        f"Seguradora: {policy['insurer']}",
        f"Tipo: {policy['type']}",
        f"Inicio de vigencia: {policy['start']}",
        f"Fim de vigencia: {policy['end']}",
        f"Premio: R$ {float(policy['premium'] or 0):.2f}",
        f"Status: {policy['status']}",
        f"Vendedor responsavel: {policy['seller']}",
        "",
        "Documento gerado pelo sistema interno SeguraTech.",
        "Anexe o PDF real da apolice emitida no portal da seguradora.",
    ]
    pdf = build_simple_pdf("SeguraTech - Apolice de Seguro", lines)
    filename = f"apolice-{policy['number']}.pdf".replace('/', '-').replace('\\', '-')
    return Response(
        pdf,
        mimetype='application/pdf',
        headers={'Content-Disposition': f'attachment; filename="{filename}"'}
    )


@app.get('/api/sinistros')
@auth_required
def api_sinistros_get():
    u = g.user
    if u['role'] not in ('gestor', 'sinistro', 'vendedor'):
        return jsonify(message='Acesso negado.'), 403
    if u['role'] == 'emissao':
        return jsonify(message='Acesso negado.'), 403
    # Parâmetro opcional para filtrar finalizados
    show_finalized = request.args.get('finalized', 'false').lower() == 'true'
    
    if show_finalized:
        rows = db_all("SELECT * FROM sinistros WHERE isFinalizado=1 ORDER BY finalizadoAt DESC LIMIT 200")
    else:
        rows = db_all("SELECT * FROM sinistros WHERE isFinalizado=0 ORDER BY id DESC LIMIT 200")

    rows = filter_sinistros_for_user(u, rows)

    return jsonify(rows)


@app.post('/api/sinistros')
@auth_required
def api_sinistros_post():
    u = g.user
    if u['role'] not in ('sinistro', 'vendedor'):
        return jsonify(message='Acesso negado.'), 403

    data = request.json or {}
    policy_number = str(data.get('policyNumber', '')).strip()
    client        = str(data.get('client', '')).strip()
    cpf           = str(data.get('cpf', '')).strip()
    insurer       = str(data.get('insurer', '')).strip()
    stype         = str(data.get('type', '')).strip()
    description   = str(data.get('description', '')).strip()
    sinistro_date = str(data.get('sinistroDate', '')).strip()
    aviso_date    = str(data.get('avisoDate', '')).strip()
    oficina       = str(data.get('oficina', '')).strip()
    numero_sinistro = str(data.get('numeroSinistro', '')).strip()
    veiculo_modelo = str(data.get('veiculoModelo', '')).strip()
    veiculo_placa = str(data.get('veiculoPlaca', '')).strip()
    tipo_envolvido = str(data.get('tipoEnvolvido', 'segurado')).strip()
    raw_status = data.get('status', 'Em andamento')
    status = validate_sinistro_status(raw_status)
    if status is None:
        return jsonify(message='Status inválido para sinistro.'), 400
    is_terceiro = tipo_envolvido == 'terceiro'
    err = cpf_error(cpf, required=False)
    if err:
        return jsonify(message=err), 400
    motivo_pendencia = ''
    if u['role'] == 'vendedor':
        # O servidor decide origem e status: o vendedor sempre começa em rascunho
        origem = 'vendedor'
        status = 'Rascunho'
        is_terceiro = False
        numero_sinistro = ''
        observacoes_vendedor = str(data.get('observacoesVendedor', '')).strip()
    else:
        origem = 'sinistro'
        observacoes_vendedor = ''
        if status in MANUAL_BLOCKED_STATUS:
            return jsonify(message='Status não permitido na abertura do sinistro.'), 400

    if u['role'] == 'vendedor':
        if not client or not cpf:
            return jsonify(message='Informe nome e CPF do cliente.'), 400
        if policy_number:
            policy_row = db_get("SELECT * FROM policies WHERE number=?", (policy_number,))
            if not policy_row:
                return jsonify(message='A apólice informada não existe no cadastro.'), 400
            if str(policy_row.get('seller') or '') != u['username']:
                return jsonify(message='Você só pode abrir sinistro de sua própria apólice.'), 403
            insurer = insurer or str(policy_row.get('insurer') or '')
        insurer = insurer or 'N/A'
        stype = stype or 'Não informado'
    elif is_terceiro:
        if not client:
            return jsonify(message='Informe o nome do terceiro.'), 400
        policy_number = policy_number or 'TERCEIRO'
        insurer = insurer or 'N/A'
        stype = stype or 'Terceiro'
    else:
        if not policy_number or not client or not insurer or not stype:
            return jsonify(message='Dados inválidos.'), 400
        if not db_get("SELECT 1 FROM policies WHERE number=?", (policy_number,)):
            return jsonify(message='A apólice informada não existe no cadastro.'), 400
        if u['role'] == 'vendedor':
            policy = db_get("SELECT seller FROM policies WHERE number=?", (policy_number,))
            if not policy or str(policy.get('seller') or '') != u['username']:
                return jsonify(message='Você só pode abrir sinistro de sua própria apólice.'), 403

    policy = db_get("SELECT seller FROM policies WHERE number=?", (policy_number,)) if not is_terceiro and policy_number else None
    seller = policy['seller'] if policy else (u['username'] if (is_terceiro or u['role'] == 'vendedor') else 'N/A')

    opened_at = datetime.now(timezone.utc).strftime('%Y-%m-%d')
    protocol = generate_sinistro_protocol()

    sid = db_run(
        "INSERT INTO sinistros (policyNumber,client,cpf,insurer,type,status,openedAt,protocol,description,sinistroDate,avisoDate,oficina,seller,numeroSinistro,veiculoModelo,veiculoPlaca,tipoEnvolvido,origem,criadoPor,enviadoAt,assumidoPor,assumidoAt,motivoPendencia,observacoesVendedor,comunicadoAt,isFinalizado) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            policy_number, client, cpf, insurer, stype, status, opened_at, protocol, description,
            sinistro_date, aviso_date, oficina, seller, numero_sinistro, veiculo_modelo, veiculo_placa,
            tipo_envolvido, origem, u['username'], None, None, None, motivo_pendencia,
            observacoes_vendedor, None, 0
        )
    )
    db_run(
        "INSERT INTO sinistro_history (sinistro_id,date,event,actor) VALUES (?,?,?,?)",
        (sid, opened_at, 'Sinistro registrado', u['name'])
    )

    claim = db_get("SELECT * FROM sinistros WHERE id=?", (sid,))
    print(f"[INFO] Sinistro registrado: {protocol} por {u['username']}")
    return jsonify(claim), 201


@app.get('/api/chart/sinistros')
@auth_required
def api_chart():
    u = g.user
    if u['role'] not in ('gestor', 'sinistro', 'vendedor'):
        return jsonify(message='Acesso negado.'), 403

    rows = db_all("SELECT openedAt, seller, status, origem FROM sinistros ORDER BY openedAt DESC LIMIT 365")
    rows = filter_sinistros_for_user(u, rows)
    counts = {}
    for r in rows:
        month = r['openedAt'][:7]
        counts[month] = counts.get(month, 0) + 1

    result = [{'month': m, 'value': v} for m, v in sorted(counts.items())][-12:]
    return jsonify(result)


@app.get('/api/sinistros/<int:sid>')
@auth_required
def api_sinistro_details(sid):
    """Retorna detalhes completos do sinistro incluindo histórico e anexos"""
    u = g.user
    if u['role'] not in ('gestor', 'sinistro', 'vendedor'):
        return jsonify(message='Acesso negado.'), 403
    sinistro = db_get("SELECT * FROM sinistros WHERE id=?", (sid,))
    if not sinistro:
        return jsonify(message='Sinistro não encontrado.'), 404
    if u['role'] == 'vendedor' and str(sinistro.get('seller') or '') != u['username']:
        return jsonify(message='Acesso negado.'), 403
    if not sinistro_access_ok(u, sinistro):
        return jsonify(message='Sinistro não encontrado.'), 404

    history = db_all(
        "SELECT * FROM sinistro_history WHERE sinistro_id=? ORDER BY date DESC",
        (sid,)
    )
    
    attachments = db_all(
        "SELECT * FROM sinistro_attachments WHERE sinistro_id=? ORDER BY uploadedAt DESC",
        (sid,)
    )
    
    # Buscar nome do vendedor
    seller_name = 'N/A'
    if sinistro.get('seller'):
        seller = db_get("SELECT name FROM users WHERE username=?", (sinistro['seller'],))
        if seller:
            seller_name = seller['name']
    
    return jsonify({
        **sinistro,
        'sellerName': seller_name,
        'history': history,
        'attachments': attachments
    })


@app.put('/api/sinistros/<int:sid>')
@auth_required
def api_update_sinistro(sid):
    """Edita dados principais do sinistro"""
    u = g.user
    if u['role'] not in ('sinistro', 'gestor', 'vendedor'):
        return jsonify(message='Acesso negado.'), 403

    sinistro = db_get("SELECT * FROM sinistros WHERE id=?", (sid,))
    if not sinistro:
        return jsonify(message='Sinistro não encontrado.'), 404
    if u['role'] == 'vendedor' and str(sinistro.get('seller') or '') != u['username']:
        return jsonify(message='Acesso negado.'), 403
    if not sinistro_access_ok(u, sinistro):
        return jsonify(message='Sinistro não encontrado.'), 404
    if u['role'] == 'vendedor' and str(sinistro.get('status') or '') not in VENDEDOR_EDITABLE_STATUS:
        return jsonify(message='Este sinistro já foi enviado ao agente e não pode mais ser editado.'), 403

    data = request.json or {}
    fields = {
        'client': str(data.get('client', sinistro['client'] or '')).strip(),
        'cpf': str(data.get('cpf', sinistro['cpf'] or '')).strip(),
        'type': str(data.get('type', sinistro['type'] or '')).strip(),
        'description': str(data.get('description', sinistro['description'] or '')).strip(),
        'sinistroDate': str(data.get('sinistroDate', sinistro['sinistroDate'] or '')).strip(),
        'avisoDate': str(data.get('avisoDate', sinistro['avisoDate'] or '')).strip(),
        'oficina': str(data.get('oficina', sinistro['oficina'] or '')).strip(),
        'numeroSinistro': (str(sinistro['numeroSinistro'] or '') if u['role'] == 'vendedor'
                           else str(data.get('numeroSinistro', sinistro['numeroSinistro'] or '')).strip()),
        'observacoesVendedor': str(data.get('observacoesVendedor', sinistro.get('observacoesVendedor') or '')).strip(),
        'veiculoModelo': str(data.get('veiculoModelo', sinistro['veiculoModelo'] or '')).strip(),
        'veiculoPlaca': str(data.get('veiculoPlaca', sinistro['veiculoPlaca'] or '')).strip(),
    }

    if not fields['client']:
        return jsonify(message='Informe o nome do cliente.'), 400
    err = cpf_error(fields['cpf'], required=False)
    if err:
        return jsonify(message=err), 400

    db_run(
        """
        UPDATE sinistros
        SET client=?, cpf=?, type=?, description=?, sinistroDate=?, avisoDate=?,
            oficina=?, numeroSinistro=?, veiculoModelo=?, veiculoPlaca=?, observacoesVendedor=?
        WHERE id=?
        """,
        (
            fields['client'], fields['cpf'], fields['type'], fields['description'],
            fields['sinistroDate'], fields['avisoDate'], fields['oficina'],
            fields['numeroSinistro'], fields['veiculoModelo'], fields['veiculoPlaca'],
            fields['observacoesVendedor'], sid
        )
    )
    db_run(
        "INSERT INTO sinistro_history (sinistro_id,date,event,actor) VALUES (?,?,?,?)",
        (sid, datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S'), 'Dados do sinistro editados', u['name'])
    )
    return jsonify(db_get("SELECT * FROM sinistros WHERE id=?", (sid,)))


@app.delete('/api/sinistros/<int:sid>')
@auth_required
def api_delete_sinistro(sid):
    """Exclui um sinistro cadastrado por erro ou cancelamento"""
    u = g.user
    if u['role'] not in ('sinistro', 'gestor'):
        return jsonify(message='Acesso negado.'), 403

    sinistro = db_get("SELECT * FROM sinistros WHERE id=?", (sid,))
    if not sinistro:
        return jsonify(message='Sinistro não encontrado.'), 404

    db_run("DELETE FROM sinistro_history WHERE sinistro_id=?", (sid,))
    db_run("DELETE FROM sinistro_attachments WHERE sinistro_id=?", (sid,))
    db_run("DELETE FROM sinistros WHERE id=?", (sid,))
    print(f"[INFO] Sinistro {sid} excluído por {u['username']}")
    return jsonify(success=True)


@app.route('/api/sinistros/<int:sid>/history', methods=['POST'])
@auth_required
def api_add_history(sid):
    """Adiciona um evento ao histórico do sinistro"""
    u = g.user
    if u['role'] not in ('sinistro', 'gestor'):
        return jsonify(message='Acesso negado.'), 403
    
    sinistro = db_get("SELECT * FROM sinistros WHERE id=?", (sid,))
    if not sinistro:
        return jsonify(message='Sinistro não encontrado.'), 404
    if not sinistro_access_ok(u, sinistro):
        return jsonify(message='Sinistro não encontrado.'), 404

    data = request.json or {}
    event = str(data.get('event', '')).strip()
    
    if not event:
        return jsonify(message='Evento não pode estar vazio.'), 400
    
    event_date = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    
    hid = db_run(
        "INSERT INTO sinistro_history (sinistro_id,date,event,actor) VALUES (?,?,?,?)",
        (sid, event_date, event, u['name'])
    )
    
    history_item = db_get("SELECT * FROM sinistro_history WHERE id=?", (hid,))
    print(f"[INFO] Andamento adicionado ao sinistro {sid} por {u['username']}")
    return jsonify(history_item), 201


@app.route('/api/sinistros/<int:sid>/attachments', methods=['POST'])
@auth_required
def api_add_attachment(sid):
    """Adiciona um anexo ao sinistro"""
    u = g.user
    if u['role'] not in ('sinistro', 'gestor', 'vendedor'):
        return jsonify(message='Acesso negado.'), 403

    sinistro = db_get("SELECT * FROM sinistros WHERE id=?", (sid,))
    if not sinistro:
        return jsonify(message='Sinistro não encontrado.'), 404
    if u['role'] == 'vendedor' and str(sinistro.get('seller') or '') != u['username']:
        return jsonify(message='Você só pode anexar documentos do seu próprio sinistro.'), 403
    if not sinistro_access_ok(u, sinistro):
        return jsonify(message='Sinistro não encontrado.'), 404
    if u['role'] == 'vendedor' and str(sinistro.get('status') or '') not in VENDEDOR_EDITABLE_STATUS:
        return jsonify(message='Este sinistro já foi enviado ao agente; não é possível anexar mais documentos.'), 403

    if 'file' not in request.files:
        return jsonify(message='Nenhum arquivo enviado.'), 400

    file = request.files['file']
    if file.filename == '':
        return jsonify(message='Nenhum arquivo selecionado.'), 400

    file_count = db_get("SELECT COUNT(*) AS total FROM sinistro_attachments WHERE sinistro_id=?", (sid,))
    if file_count and file_count['total'] >= MAX_SINISTRO_ATTACHMENTS:
        return jsonify(message=f'Limite de {MAX_SINISTRO_ATTACHMENTS} anexos por sinistro atingido.'), 400

    original_name = secure_filename(os.path.basename(file.filename))
    file_extension = os.path.splitext(original_name.lower())[1]
    if file_extension not in ALLOWED_SINISTRO_ATTACHMENT_EXTENSIONS:
        return jsonify(message='Formato inválido. Use PDF, JPG, JPEG ou PNG.'), 400

    if file.content_length and file.content_length > app.config['MAX_CONTENT_LENGTH']:
        return jsonify(message='Arquivo excede 10 MB.'), 400

    file.seek(0, os.SEEK_END)
    file_size = file.tell()
    file.seek(0)
    if file_size > app.config['MAX_CONTENT_LENGTH']:
        return jsonify(message='Arquivo excede 10 MB.'), 400

    document_type = str(request.form.get('documentType', '') or '').strip() or 'Documento'

    upload_folder = os.path.join(UPLOADS_DIR, 'sinistros')
    os.makedirs(upload_folder, exist_ok=True)

    import time
    safe_name = f"{sid}_{int(time.time())}_{secrets.token_hex(8)}{file_extension}"
    file_path = os.path.join(upload_folder, safe_name)
    file.save(file_path)

    uploaded_at = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')

    aid = db_run(
        "INSERT INTO sinistro_attachments (sinistro_id,filename,originalName,fileType,uploadedAt,uploadedBy) VALUES (?,?,?,?,?,?)",
        (sid, safe_name, original_name, document_type, uploaded_at, u['name'])
    )

    attachment = db_get("SELECT * FROM sinistro_attachments WHERE id=?", (aid,))
    db_run(
        "INSERT INTO sinistro_history (sinistro_id,date,event,actor) VALUES (?,?,?,?)",
        (sid, uploaded_at, f'Documento anexado: {original_name}', u['name'])
    )
    print(f"[INFO] Anexo adicionado ao sinistro {sid} por {u['username']}: {original_name}")
    return jsonify(attachment), 201


@app.get('/api/sinistros/<int:sid>/attachments/<int:aid>/download')
@auth_required
def api_download_attachment(sid, aid):
    """Faz download de um anexo"""
    u = g.user
    if u['role'] not in ('gestor', 'sinistro', 'vendedor'):
        return jsonify(message='Acesso negado.'), 403

    attachment = db_get(
        "SELECT * FROM sinistro_attachments WHERE id=? AND sinistro_id=?",
        (aid, sid)
    )
    
    if not attachment:
        return jsonify(message='Anexo não encontrado.'), 404

    sinistro = db_get("SELECT * FROM sinistros WHERE id=?", (sid,))
    if u['role'] == 'vendedor' and (not sinistro or str(sinistro.get('seller') or '') != u['username']):
        return jsonify(message='Acesso negado.'), 403
    if not sinistro_access_ok(u, sinistro):
        return jsonify(message='Sinistro não encontrado.'), 404

    upload_folder = os.path.join(UPLOADS_DIR, 'sinistros')
    return send_from_directory(upload_folder, attachment['filename'], as_attachment=True, download_name=attachment['originalName'])


@app.post('/api/sinistros/<int:sid>/enviar')
@auth_required
def api_sinistro_enviar(sid):
    u = g.user
    if u['role'] != 'vendedor':
        return jsonify(message='Acesso negado.'), 403

    sinistro = db_get("SELECT * FROM sinistros WHERE id=?", (sid,))
    if not sinistro:
        return jsonify(message='Sinistro não encontrado.'), 404
    if str(sinistro.get('seller') or '') != u['username']:
        return jsonify(message='Você só pode enviar o seu próprio sinistro.'), 403
    if str(sinistro.get('status') or '') not in VENDEDOR_EDITABLE_STATUS:
        return jsonify(message='Este sinistro já foi enviado ao agente.'), 400

    campos = (('client', 'nome do cliente'), ('cpf', 'CPF'), ('description', 'descrição'), ('sinistroDate', 'data do ocorrido'))
    faltando = [label for key, label in campos if not str(sinistro.get(key) or '').strip()]
    if faltando:
        return jsonify(message='Preencha antes de enviar: ' + ', '.join(faltando) + '.'), 400
    total_anexos = db_get("SELECT COUNT(*) AS total FROM sinistro_attachments WHERE sinistro_id=?", (sid,))
    if not total_anexos or total_anexos['total'] < 1:
        return jsonify(message='Anexe ao menos um documento antes de enviar.'), 400

    now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    db_run(
        "UPDATE sinistros SET status='Aguardando agente', enviadoAt=?, origem=?, criadoPor=?, motivoPendencia=NULL WHERE id=?",
        (now, sinistro.get('origem') or 'vendedor', sinistro.get('criadoPor') or u['username'], sid)
    )
    db_run(
        "INSERT INTO sinistro_history (sinistro_id,date,event,actor) VALUES (?,?,?,?)",
        (sid, now, 'Sinistro enviado ao agente', u['name'])
    )
    reenvio = str(sinistro.get('status') or '') == 'Aguardando documentos'
    notificar(usuarios_do_perfil('sinistro'), 'sinistro',
              ('Documentos enviados: ' if reenvio else 'Novo sinistro para assumir: ') + str(sinistro.get('client') or ''),
              f"Protocolo {sinistro.get('protocol')} · enviado por {u['name']}", f'sinistro:{sid}', ator=u['username'])
    return jsonify(db_get("SELECT * FROM sinistros WHERE id=?", (sid,)))


@app.post('/api/sinistros/<int:sid>/assumir')
@auth_required
def api_sinistro_assumir(sid):
    u = g.user
    if u['role'] != 'sinistro':
        return jsonify(message='Acesso negado.'), 403

    sinistro = db_get("SELECT * FROM sinistros WHERE id=?", (sid,))
    if not sinistro:
        return jsonify(message='Sinistro não encontrado.'), 404

    now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    if str(sinistro.get('status') or '') != 'Aguardando agente':
        return jsonify(message='Só é possível assumir sinistros que estão aguardando um agente.'), 400
    status = 'Em andamento'
    db_run(
        "UPDATE sinistros SET status=?, assumidoPor=?, assumidoAt=? WHERE id=?",
        (status, u['username'], now, sid)
    )
    db_run(
        "INSERT INTO sinistro_history (sinistro_id,date,event,actor) VALUES (?,?,?,?)",
        (sid, now, f'Sinistro assumido por {u["name"]}', u['name'])
    )
    notificar(sinistro.get('seller'), 'sinistro', f"Sinistro assumido: {sinistro.get('client')}",
              f"{u['name']} assumiu o protocolo {sinistro.get('protocol')}.", f'sinistro:{sid}', ator=u['username'])
    updated = db_get("SELECT * FROM sinistros WHERE id=?", (sid,))
    updated['assumidoPor'] = u['username']
    return jsonify(updated)


@app.post('/api/sinistros/<int:sid>/pendencia')
@auth_required
def api_sinistro_pendencia(sid):
    u = g.user
    if u['role'] != 'sinistro':
        return jsonify(message='Acesso negado.'), 403

    sinistro = db_get("SELECT * FROM sinistros WHERE id=?", (sid,))
    if not sinistro:
        return jsonify(message='Sinistro não encontrado.'), 404

    data = request.json or {}
    motivo = str(data.get('motivo') or data.get('reason') or '').strip()
    if not motivo:
        return jsonify(message='Informe o motivo da pendência.'), 400
    if not sinistro_access_ok(u, sinistro):
        return jsonify(message='Sinistro não encontrado.'), 404
    if sinistro.get('isFinalizado') or str(sinistro.get('status') or '') in ('Rascunho', 'Aguardando agente'):
        return jsonify(message='Assuma o sinistro antes de pedir documentos.'), 400

    now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    db_run(
        "UPDATE sinistros SET status='Aguardando documentos', motivoPendencia=?, observacoesVendedor=COALESCE(observacoesVendedor, '') WHERE id=?",
        (motivo, sid)
    )
    db_run(
        "INSERT INTO sinistro_history (sinistro_id,date,event,actor) VALUES (?,?,?,?)",
        (sid, now, f'Pendência registrada: {motivo}', u['name'])
    )
    notificar(sinistro.get('seller'), 'sinistro', f"Pendência no sinistro: {sinistro.get('client')}",
              f"Motivo: {motivo}", f'sinistro:{sid}', ator=u['username'])
    return jsonify(db_get("SELECT * FROM sinistros WHERE id=?", (sid,)))


@app.post('/api/sinistros/<int:sid>/comunicar')
@auth_required
def api_sinistro_comunicar(sid):
    u = g.user
    if u['role'] != 'sinistro':
        return jsonify(message='Acesso negado.'), 403

    sinistro = db_get("SELECT * FROM sinistros WHERE id=?", (sid,))
    if not sinistro:
        return jsonify(message='Sinistro não encontrado.'), 404

    data = request.json or {}
    numero_sinistro = str(data.get('numeroSinistro') or '').strip()
    if not numero_sinistro:
        return jsonify(message='Informe o número do sinistro da seguradora.'), 400
    if not sinistro_access_ok(u, sinistro):
        return jsonify(message='Sinistro não encontrado.'), 404
    if sinistro.get('isFinalizado') or str(sinistro.get('status') or '') in ('Rascunho', 'Aguardando agente'):
        return jsonify(message='Assuma o sinistro antes de comunicar à seguradora.'), 400
    if sinistro.get('comunicadoAt'):
        return jsonify(message='Este sinistro já foi comunicado à seguradora.'), 400

    now = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    db_run(
        "UPDATE sinistros SET status='Comunicado à seguradora', numeroSinistro=?, comunicadoAt=? WHERE id=?",
        (numero_sinistro, now, sid)
    )
    db_run(
        "INSERT INTO sinistro_history (sinistro_id,date,event,actor) VALUES (?,?,?,?)",
        (sid, now, f'Sinistro comunicado à seguradora: {numero_sinistro}', u['name'])
    )
    notificar(sinistro.get('seller'), 'sinistro', f"Sinistro comunicado: {sinistro.get('client')}",
              f"Número na seguradora: {numero_sinistro}", f'sinistro:{sid}', ator=u['username'])
    return jsonify(db_get("SELECT * FROM sinistros WHERE id=?", (sid,)))


@app.route('/api/sinistros/<int:sid>/status', methods=['PUT'])
@auth_required
def api_update_status(sid):
    """Atualiza o status do sinistro"""
    u = g.user
    if u['role'] not in ('sinistro', 'gestor'):
        return jsonify(message='Acesso negado.'), 403
    
    sinistro = db_get("SELECT * FROM sinistros WHERE id=?", (sid,))
    if not sinistro:
        return jsonify(message='Sinistro não encontrado.'), 404
    
    if not sinistro_access_ok(u, sinistro):
        return jsonify(message='Sinistro não encontrado.'), 404

    data = request.json or {}
    new_status = validate_sinistro_status(data.get('status', ''))

    if not new_status:
        return jsonify(message='Status inválido ou não permitido para este fluxo.'), 400
    if new_status in MANUAL_BLOCKED_STATUS:
        return jsonify(message='Este status só é definido pelas ações de enviar, assumir ou comunicar.'), 400

    if sinistro['isFinalizado'] and new_status != 'Finalizado':
        return jsonify(message='Sinistro finalizado não pode retornar para outro status.'), 400

    db_run("UPDATE sinistros SET status=? WHERE id=?", (new_status, sid))
    if new_status == 'Finalizado':
        db_run("UPDATE sinistros SET isFinalizado=1, finalizadoAt=?, finalizadoBy=? WHERE id=?", (datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S'), u['name'], sid))
    
    # Adicionar ao histórico
    event_date = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    db_run(
        "INSERT INTO sinistro_history (sinistro_id,date,event,actor) VALUES (?,?,?,?)",
        (sid, event_date, f'Status alterado para: {new_status}', u['name'])
    )
    
    updated = db_get("SELECT * FROM sinistros WHERE id=?", (sid,))
    print(f"[INFO] Status do sinistro {sid} atualizado para '{new_status}' por {u['username']}")
    return jsonify(updated)


@app.route('/api/sinistros/<int:sid>/finalize', methods=['PUT'])
@auth_required
def api_finalizar_sinistro(sid):
    """Finaliza o sinistro"""
    u = g.user
    if u['role'] not in ('sinistro', 'gestor'):
        return jsonify(message='Acesso negado.'), 403
    
    sinistro = db_get("SELECT * FROM sinistros WHERE id=?", (sid,))
    if not sinistro:
        return jsonify(message='Sinistro não encontrado.'), 404
    
    if sinistro['isFinalizado']:
        return jsonify(message='Sinistro já está finalizado.'), 400
    
    finalized_at = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
    
    db_run(
        "UPDATE sinistros SET isFinalizado=1, status='Finalizado', finalizadoAt=?, finalizadoBy=? WHERE id=?",
        (finalized_at, u['name'], sid)
    )
    
    # Adicionar ao histórico
    db_run(
        "INSERT INTO sinistro_history (sinistro_id,date,event,actor) VALUES (?,?,?,?)",
        (sid, finalized_at, 'Sinistro finalizado', u['name'])
    )
    notificar(sinistro.get('seller'), 'sinistro', f"Sinistro finalizado: {sinistro.get('client')}",
              f"Protocolo {sinistro.get('protocol')} finalizado por {u['name']}.", f'sinistro:{sid}', ator=u['username'])
    
    updated = db_get("SELECT * FROM sinistros WHERE id=?", (sid,))
    print(f"[INFO] Sinistro {sid} finalizado por {u['username']}")
    return jsonify(updated)


# ─────────────────────────────────────────────
# Notificações por perfil
# ─────────────────────────────────────────────
@app.get('/api/notificacoes')
@auth_required
def api_notificacoes():
    u = g.user
    try:
        verificar_parcelas_para_avisos()
    except Exception as exc:  # aviso de parcela nunca pode derrubar o sininho
        print(f"[WARN] verificação de parcelas falhou: {exc}")
    itens = db_all(
        "SELECT * FROM notifications WHERE recipient=? ORDER BY id DESC LIMIT 30",
        (u['username'],)
    )
    nao_lidas = db_get(
        "SELECT COUNT(*) AS total FROM notifications WHERE recipient=? AND read_at IS NULL",
        (u['username'],)
    )
    return jsonify(itens=itens, naoLidas=(nao_lidas or {}).get('total', 0))


@app.post('/api/notificacoes/<int:nid>/lida')
@auth_required
def api_notificacao_lida(nid):
    u = g.user
    nota = db_get("SELECT * FROM notifications WHERE id=? AND recipient=?", (nid, u['username']))
    if not nota:
        return jsonify(message='Notificação não encontrada.'), 404
    if not nota.get('read_at'):
        db_run("UPDATE notifications SET read_at=? WHERE id=?", (agora_utc(), nid))
    return jsonify(success=True)


@app.post('/api/notificacoes/lidas')
@auth_required
def api_notificacoes_todas_lidas():
    u = g.user
    db_run("UPDATE notifications SET read_at=? WHERE recipient=? AND read_at IS NULL", (agora_utc(), u['username']))
    return jsonify(success=True)


# ─────────────────────────────────────────────
# Alertas de prazo (calculados na hora, sem tarefa agendada)
# ─────────────────────────────────────────────
PRAZO_RENOVACAO_DIAS = 30        # avisar renovações que vencem em até 30 dias
PRAZO_EMISSAO_HORAS = 48         # proposta parada na fila da emissão
PRAZO_SINISTRO_HORAS = 24        # sinistro enviado e ainda não assumido
PRAZO_INDICACAO_DIAS = 3         # indicação nova sem contato
STATUS_RENOVACAO_RESOLVIDA = ('Renovação solicitada', 'Não renovada', 'Finalizado', 'Fechado')


def parse_data(valor):
    """Aceita 'AAAA-MM-DD' ou 'AAAA-MM-DD HH:MM:SS' (UTC) e devolve datetime com fuso."""
    texto = str(valor or '').strip().replace('T', ' ')
    for formato in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d'):
        try:
            return datetime.strptime(texto[:19], formato).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def horas_desde(valor, agora=None):
    data = parse_data(valor)
    if not data:
        return None
    return ((agora or datetime.now(timezone.utc)) - data).total_seconds() / 3600


def ultimo_envio_proposta(pid):
    linha = db_get(
        "SELECT date FROM proposal_history WHERE proposal_id=? AND event LIKE 'Proposta %enviada para emissão' ORDER BY id DESC LIMIT 1",
        (pid,)
    )
    return linha['date'] if linha else None


def calcular_alertas(user):
    """Lista de prazos estourados ou próximos, conforme o perfil."""
    agora = datetime.now(timezone.utc)
    hoje = agora.date()
    role = user['role']
    alertas = []
    nomes = {r['username']: r['name'] for r in db_all("SELECT username, name FROM users")}
    nome = lambda username: nomes.get(username) or username or '-'

    def add(nivel, tipo, titulo, detalhe, link, dono=None):
        alertas.append({'nivel': nivel, 'tipo': tipo, 'titulo': titulo, 'detalhe': detalhe, 'link': link, 'responsavel': dono})

    # Renovações vencendo (vendedor: as dele; gestor: todas)
    if role in ('vendedor', 'gestor'):
        apolices = db_all("SELECT * FROM policies WHERE end IS NOT NULL AND end != ''")
        if role == 'vendedor':
            apolices = [p for p in apolices if str(p.get('seller') or '') == user['username']]
        for p in apolices:
            if p.get('status') in STATUS_RENOVACAO_RESOLVIDA:
                continue
            fim = parse_data(p.get('end'))
            if not fim:
                continue
            dias = (fim.date() - hoje).days
            if dias < 0:
                add('alto', 'renovacao', f"Vigência vencida: {p['client']}",
                    f"Apólice {p['number']} venceu há {-dias} dia(s) sem renovação registrada.", 'screen:renovacao', p.get('seller'))
            elif dias <= PRAZO_RENOVACAO_DIAS:
                nivel = 'alto' if dias <= 7 else 'medio'
                add(nivel, 'renovacao', f"Renovação em {dias} dia(s): {p['client']}",
                    f"Apólice {p['number']} ({p.get('insurer') or '-'}) vence em {fim.strftime('%d/%m/%Y')}.", 'screen:renovacao', p.get('seller'))

    # Propostas paradas na emissão
    if role in ('emissao', 'gestor'):
        for p in db_all("SELECT * FROM proposals WHERE status='Aguardando emissão'"):
            horas = horas_desde(ultimo_envio_proposta(p['id']) or p.get('createdAt'), agora)
            if horas is not None and horas >= PRAZO_EMISSAO_HORAS:
                add('alto' if horas >= PRAZO_EMISSAO_HORAS * 2 else 'medio', 'emissao',
                    f"Proposta parada há {int(horas // 24)} dia(s): {p['client']}",
                    f"{p.get('insurer') or '-'} · {p.get('type') or '-'} · vendedor: {nome(p.get('seller'))}", f"proposta:{p['id']}", p.get('seller'))

    # Propostas devolvidas esperando correção do vendedor
    if role == 'vendedor':
        for p in db_all("SELECT * FROM proposals WHERE status='Devolvida' AND seller=?", (user['username'],)):
            add('medio', 'proposta', f"Corrigir proposta devolvida: {p['client']}",
                f"Motivo: {p.get('notes') or '-'}", 'screen:seguros', p.get('seller'))

    # Sinistros sem ser assumidos / esperando documentos do vendedor
    if role in ('sinistro', 'gestor'):
        for s in db_all("SELECT * FROM sinistros WHERE status='Aguardando agente' AND COALESCE(isFinalizado,0)=0"):
            horas = horas_desde(s.get('enviadoAt') or s.get('openedAt'), agora)
            if horas is not None and horas >= PRAZO_SINISTRO_HORAS:
                add('alto', 'sinistro', f"Sinistro sem agente há {int(horas)}h: {s['client']}",
                    f"Protocolo {s.get('protocol')} · enviado por {nome(s.get('seller'))}", f"sinistro:{s['id']}", s.get('seller'))
    if role == 'vendedor':
        for s in db_all("SELECT * FROM sinistros WHERE status='Aguardando documentos' AND seller=? AND COALESCE(isFinalizado,0)=0", (user['username'],)):
            add('alto', 'sinistro', f"Agente aguarda documentos: {s['client']}",
                f"Pendência: {s.get('motivoPendencia') or '-'}", f"sinistro:{s['id']}", s.get('seller'))

    # Parcelas: vendedor vê as dele (atrasadas e vencendo); gestor vê todas as atrasadas
    if role in ('vendedor', 'gestor'):
        linhas = db_all(
            """SELECT i.*, p.number, p.client, p.seller, p.id AS pid FROM installments i
               JOIN policies p ON p.id = i.policy_id WHERE i.status='Pendente' ORDER BY i.vencimento"""
        )
        if role == 'vendedor':
            linhas = [i for i in linhas if i.get('seller') == user['username']]
        for i in linhas:
            situacao = situacao_parcela(i, hoje)
            venc = parse_data(i.get('vencimento'))
            rotulo = f"Parcela {i['numero']}/{i['total']} de {formatar_reais(i['valor'])}"
            if situacao == 'atrasada':
                add('alto', 'parcela', f"Parcela atrasada há {(hoje - venc.date()).days} dia(s): {i['client']}",
                    f"{rotulo} · apólice {i['number']} · venceu em {venc.strftime('%d/%m/%Y')}", f"parcelas:{i['pid']}", i.get('seller'))
            elif situacao == 'vencendo' and role == 'vendedor':
                dias = (venc.date() - hoje).days
                add('medio', 'parcela', f"Parcela vence {'hoje' if dias == 0 else f'em {dias} dia(s)'}: {i['client']}",
                    f"{rotulo} · apólice {i['number']} · {venc.strftime('%d/%m/%Y')}", f"parcelas:{i['pid']}", i.get('seller'))

    # Indicações novas sem contato
    if role in ('vendedor', 'gestor'):
        leads = db_all("SELECT * FROM leads WHERE status='Novo'")
        if role == 'vendedor':
            leads = [l for l in leads if l.get('owner') == user['username']]
        for l in leads:
            criada = parse_data(l.get('createdAt'))
            if criada and (hoje - criada.date()).days >= PRAZO_INDICACAO_DIAS:
                add('medio', 'indicacao', f"Indicação sem contato há {(hoje - criada.date()).days} dias: {l['client']}",
                    f"Responsável: {nome(l.get('owner'))}", 'screen:indicacoes', l.get('owner'))

    ordem = {'alto': 0, 'medio': 1}
    alertas.sort(key=lambda a: ordem.get(a['nivel'], 2))
    return alertas


@app.get('/api/alertas')
@auth_required
def api_alertas():
    return jsonify(calcular_alertas(g.user))


# ─────────────────────────────────────────────
# Ficha do cliente e aviso de duplicidade
# ─────────────────────────────────────────────
STATUS_PROPOSTA_ABERTA = ('Em elaboração', 'Aguardando emissão', 'Devolvida')


def registros_do_cliente(user, cpf_digits):
    """Apólices, propostas e sinistros de um CPF que o usuário pode ver."""
    role = user['role']
    mesmo_cpf = lambda r: only_digits(r.get('cpf')) == cpf_digits

    apolices = [p for p in db_all("SELECT * FROM policies ORDER BY id DESC") if mesmo_cpf(p)]
    apolices = filter_policies_for_user(user, apolices)

    propostas = []
    if role in ('vendedor', 'emissao', 'gestor'):
        propostas = [p for p in db_all("SELECT * FROM proposals ORDER BY id DESC") if mesmo_cpf(p)]
        if role == 'vendedor':
            propostas = [p for p in propostas if p.get('seller') == user['username']]

    sinistros = []
    if role in ('vendedor', 'sinistro', 'gestor'):
        sinistros = [s for s in db_all("SELECT * FROM sinistros ORDER BY id DESC") if mesmo_cpf(s)]
        sinistros = filter_sinistros_for_user(user, sinistros)

    return apolices, propostas, sinistros


@app.get('/api/clientes/<cpf>/ficha')
@auth_required
def api_ficha_cliente(cpf):
    u = g.user
    digits = only_digits(cpf)
    err = cpf_error(digits)
    if err:
        return jsonify(message=err), 400
    apolices, propostas, sinistros = registros_do_cliente(u, digits)
    if not (apolices or propostas or sinistros):
        return jsonify(message='Nenhum registro encontrado para este CPF.'), 404

    nome = next((r.get('client') for r in apolices + propostas + sinistros if r.get('client')), '')
    telefone = next((p.get('phone') for p in apolices + propostas if p.get('phone')), '')
    if u['role'] in ('vendedor', 'emissao', 'gestor'):
        for p in apolices:
            parcelas = parcelas_da_apolice(p['id'])
            if parcelas:
                r = resumo_parcelas(parcelas)
                p['parcelas'] = {k: r[k] for k in ('total', 'pagas', 'atrasadas')}
                p['parcelas']['proxima'] = ({'numero': r['proxima']['numero'], 'vencimento': r['proxima']['vencimento'],
                                             'valor': r['proxima']['valor']} if r['proxima'] else None)
    eventos = []
    for p in propostas:
        for h in db_all("SELECT * FROM proposal_history WHERE proposal_id=? ORDER BY id", (p['id'],)):
            eventos.append({'data': h['date'], 'evento': h['event'], 'ator': h['actor'], 'origem': f"Proposta {p.get('policyNumber')}"})
    for s in sinistros:
        for h in db_all("SELECT * FROM sinistro_history WHERE sinistro_id=? ORDER BY id", (s['id'],)):
            eventos.append({'data': h['date'], 'evento': h['event'], 'ator': h['actor'], 'origem': f"Sinistro {s.get('protocol')}"})
    eventos.sort(key=lambda e: str(e['data'] or ''), reverse=True)

    nomes = {r['username']: r['name'] for r in db_all("SELECT username, name FROM users")}
    for registro in apolices + propostas + sinistros:
        registro['sellerName'] = nomes.get(registro.get('seller'), registro.get('seller'))
    return jsonify(
        cpf=formatar_cpf(digits), nome=nome, telefone=telefone,
        apolices=apolices, propostas=propostas, sinistros=sinistros,
        historico=eventos[:40],
        resumo={
            'apolicesAtivas': sum(1 for p in apolices if p.get('status') == 'Emitida'),
            'propostasAbertas': sum(1 for p in propostas if p.get('status') in STATUS_PROPOSTA_ABERTA),
            'sinistrosAtivos': sum(1 for s in sinistros if not s.get('isFinalizado')),
        }
    )


@app.get('/api/clientes/<cpf>/abertos')
@auth_required
def api_cliente_abertos(cpf):
    """Aviso de duplicidade: o CPF já tem proposta ou sinistro em aberto?"""
    u = g.user
    digits = only_digits(cpf)
    if cpf_error(digits):
        return jsonify(propostas=[], sinistros=[])
    _, propostas, sinistros = registros_do_cliente(u, digits)
    return jsonify(
        propostas=[{'id': p['id'], 'client': p.get('client'), 'status': p.get('status'), 'insurer': p.get('insurer'), 'type': p.get('type')}
                   for p in propostas if p.get('status') in STATUS_PROPOSTA_ABERTA],
        sinistros=[{'id': s['id'], 'client': s.get('client'), 'status': s.get('status'), 'protocol': s.get('protocol')}
                   for s in sinistros if not s.get('isFinalizado')],
    )


def formatar_cpf(digits):
    d = only_digits(digits)
    return f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}" if len(d) == 11 else d


# ─────────────────────────────────────────────
# Parcelas das apólices
# ─────────────────────────────────────────────
MAX_PARCELAS = 12
PRAZO_PARCELA_DIAS = 5           # alerta de parcela que vence em até 5 dias
AVISO_PARCELA_DIAS = 3           # notificação no sininho 3 dias antes


def formatar_reais(valor):
    texto = f"{float(valor or 0):,.2f}"
    return 'R$ ' + texto.replace(',', 'X').replace('.', ',').replace('X', '.')


def ler_valor_reais(texto):
    """Aceita '1.250,50', '1250,50', '1250.50' ou número. Retorna float ou None."""
    if isinstance(texto, (int, float)):
        return float(texto)
    t = str(texto or '').strip().replace('R$', '').replace(' ', '')
    if not t:
        return None
    if ',' in t:
        t = t.replace('.', '').replace(',', '.')
    try:
        return float(t)
    except ValueError:
        return None


def somar_meses(data, meses):
    """Mesmo dia nos meses seguintes; se o mês não tem o dia (31/02), usa o último dia."""
    mes = data.month - 1 + meses
    ano = data.year + mes // 12
    mes = mes % 12 + 1
    for dia in (data.day, 30, 29, 28):
        try:
            return data.replace(year=ano, month=mes, day=dia)
        except ValueError:
            continue
    return data


def validar_plano_parcelas(premio, quantidade, primeiro_vencimento):
    """Retorna (plano, erro). plano = {'premio', 'quantidade', 'primeiro'}."""
    valor = ler_valor_reais(premio)
    if valor is None or valor <= 0:
        return None, 'Informe o valor total do prêmio (ex.: 1.250,00).'
    if valor > 10_000_000:
        return None, 'Valor do prêmio muito alto. Confira o número digitado.'
    try:
        qtd = int(str(quantidade or '').strip())
    except ValueError:
        return None, 'Informe a quantidade de parcelas.'
    if not 1 <= qtd <= MAX_PARCELAS:
        return None, f'A quantidade de parcelas deve ser de 1 a {MAX_PARCELAS}.'
    primeiro = parse_data(primeiro_vencimento)
    if not primeiro:
        return None, 'Informe a data de vencimento da 1ª parcela.'
    return {'premio': round(valor, 2), 'quantidade': qtd, 'primeiro': primeiro.date()}, None


def gerar_parcelas(policy_id, plano):
    """Cria as parcelas mensais. A última absorve a diferença de centavos."""
    qtd = plano['quantidade']
    base = round(plano['premio'] / qtd, 2)
    for n in range(1, qtd + 1):
        valor = base if n < qtd else round(plano['premio'] - base * (qtd - 1), 2)
        vencimento = somar_meses(plano['primeiro'], n - 1).strftime('%Y-%m-%d')
        db_run(
            "INSERT INTO installments (policy_id,numero,total,vencimento,valor,status) VALUES (?,?,?,?,?,?)",
            (policy_id, n, qtd, vencimento, valor, 'Pendente')
        )
    db_run("UPDATE policies SET premium=? WHERE id=?", (plano['premio'], policy_id))


def situacao_parcela(parcela, hoje=None):
    """'paga', 'atrasada', 'vencendo' (até PRAZO_PARCELA_DIAS) ou 'em_dia'."""
    if parcela.get('status') == 'Paga':
        return 'paga'
    venc = parse_data(parcela.get('vencimento'))
    if not venc:
        return 'em_dia'
    dias = (venc.date() - (hoje or datetime.now(timezone.utc).date())).days
    if dias < 0:
        return 'atrasada'
    if dias <= PRAZO_PARCELA_DIAS:
        return 'vencendo'
    return 'em_dia'


def resumo_parcelas(parcelas):
    hoje = datetime.now(timezone.utc).date()
    pendentes = [p for p in parcelas if p.get('status') != 'Paga']
    proxima = min(pendentes, key=lambda p: str(p.get('vencimento') or '')) if pendentes else None
    return {
        'total': len(parcelas),
        'pagas': len(parcelas) - len(pendentes),
        'atrasadas': sum(1 for p in pendentes if situacao_parcela(p, hoje) == 'atrasada'),
        'valorPago': round(sum(float(p.get('valor') or 0) for p in parcelas if p.get('status') == 'Paga'), 2),
        'valorPendente': round(sum(float(p.get('valor') or 0) for p in pendentes), 2),
        'proxima': proxima,
    }


def pode_ver_parcelas(user, policy):
    return user['role'] in ('vendedor', 'emissao', 'gestor') and is_allowed_policy_access(user, policy)


def parcelas_da_apolice(policy_id):
    hoje = datetime.now(timezone.utc).date()
    parcelas = db_all("SELECT * FROM installments WHERE policy_id=? ORDER BY numero", (policy_id,))
    for p in parcelas:
        p['situacao'] = situacao_parcela(p, hoje)
    return parcelas


@app.get('/api/apolices/<int:pid>/parcelas')
@auth_required
def api_parcelas(pid):
    u = g.user
    policy = db_get("SELECT * FROM policies WHERE id=?", (pid,))
    if not policy:
        return jsonify(message='Apólice não encontrada.'), 404
    if not pode_ver_parcelas(u, policy):
        return jsonify(message='Acesso negado.'), 403
    parcelas = parcelas_da_apolice(pid)
    publica = {k: policy.get(k) for k in ('id', 'number', 'client', 'cpf', 'phone', 'insurer', 'type', 'premium', 'seller')}
    return jsonify(apolice=publica, parcelas=parcelas, resumo=resumo_parcelas(parcelas))


@app.post('/api/apolices/<int:pid>/parcelas')
@auth_required
def api_definir_parcelas(pid):
    """Cria (ou refaz, se nenhuma foi paga) o parcelamento de uma apólice."""
    u = g.user
    policy = db_get("SELECT * FROM policies WHERE id=?", (pid,))
    if not policy:
        return jsonify(message='Apólice não encontrada.'), 404
    if not pode_ver_parcelas(u, policy):
        return jsonify(message='Acesso negado.'), 403
    if db_get("SELECT id FROM installments WHERE policy_id=? AND status='Paga' LIMIT 1", (pid,)):
        return jsonify(message='Já existe parcela paga. Para não perder o histórico, o parcelamento não pode ser refeito.'), 400

    data = request.json or {}
    plano, erro = validar_plano_parcelas(data.get('premio'), data.get('quantidade'), data.get('primeiroVencimento'))
    if erro:
        return jsonify(message=erro), 400
    db_run("DELETE FROM installments WHERE policy_id=?", (pid,))
    gerar_parcelas(pid, plano)
    print(f"[INFO] Parcelamento da apólice {policy['number']}: {plano['quantidade']}x por {u['username']}")
    parcelas = parcelas_da_apolice(pid)
    return jsonify(parcelas=parcelas, resumo=resumo_parcelas(parcelas)), 201


@app.post('/api/parcelas/<int:iid>/pagamento')
@auth_required
def api_pagamento_parcela(iid):
    """Marca a parcela como paga ou desfaz (paga=false)."""
    u = g.user
    parcela = db_get("SELECT * FROM installments WHERE id=?", (iid,))
    if not parcela:
        return jsonify(message='Parcela não encontrada.'), 404
    policy = db_get("SELECT * FROM policies WHERE id=?", (parcela['policy_id'],))
    if not policy or not pode_ver_parcelas(u, policy):
        return jsonify(message='Acesso negado.'), 403

    paga = (request.json or {}).get('paga', True) is not False
    if paga:
        db_run("UPDATE installments SET status='Paga', pagoEm=?, pagoPor=? WHERE id=?", (agora_utc(), u['name'], iid))
    else:
        db_run("UPDATE installments SET status='Pendente', pagoEm=NULL, pagoPor=NULL, avisoAtraso=0, avisoVencendo=0 WHERE id=?", (iid,))
    parcelas = parcelas_da_apolice(policy['id'])
    return jsonify(parcelas=parcelas, resumo=resumo_parcelas(parcelas))


# ─────────────────────────────────────────────
# Busca global (campo no topo)
# ─────────────────────────────────────────────
LIMITE_BUSCA = 6


def _normalizar_codigo(texto):
    """Placa/protocolo sem traço e espaço, em maiúsculas: 'ixy-2b26' -> 'IXY2B26'."""
    return ''.join(ch for ch in str(texto or '').upper() if ch.isalnum())


@app.get('/api/busca')
@auth_required
def api_busca_global():
    u = g.user
    role = u['role']
    termo = str(request.args.get('q', '')).strip()
    vazio = dict(clientes=[], apolices=[], propostas=[], sinistros=[])
    if len(termo) < 2:
        return jsonify(vazio)
    termo_min = termo.lower()
    digitos = only_digits(termo)
    codigo = _normalizar_codigo(termo)

    def nome_bate(r):
        return termo_min in str(r.get('client') or '').lower()

    def cpf_bate(r):
        return len(digitos) >= 3 and digitos in only_digits(r.get('cpf'))

    apolices = filter_policies_for_user(u, db_all("SELECT * FROM policies ORDER BY id DESC LIMIT 2000"))
    propostas = []
    if role in ('vendedor', 'emissao', 'gestor'):
        propostas = db_all("SELECT * FROM proposals ORDER BY id DESC LIMIT 2000")
        if role == 'vendedor':
            propostas = [p for p in propostas if p.get('seller') == u['username']]
    sinistros = []
    if role in ('vendedor', 'sinistro', 'gestor'):
        sinistros = filter_sinistros_for_user(u, db_all("SELECT * FROM sinistros ORDER BY id DESC LIMIT 2000"))

    # Clientes: um por CPF, a partir de tudo que o perfil enxerga
    clientes = {}
    for r in apolices + propostas + sinistros:
        cpf = only_digits(r.get('cpf'))
        if len(cpf) == 11 and cpf not in clientes and (nome_bate(r) or cpf_bate(r)):
            clientes[cpf] = {'cpf': formatar_cpf(cpf), 'nome': r.get('client') or ''}

    res_apolices = [
        {'id': p['id'], 'number': p.get('number'), 'client': p.get('client'), 'cpf': p.get('cpf'), 'insurer': p.get('insurer'), 'status': p.get('status')}
        for p in apolices
        if termo_min in str(p.get('number') or '').lower() or nome_bate(p) or cpf_bate(p)
    ]
    res_propostas = [
        {'id': p['id'], 'client': p.get('client'), 'insurer': p.get('insurer'), 'type': p.get('type'), 'status': p.get('status')}
        for p in propostas
        if p.get('status') != 'Emitida' and (nome_bate(p) or cpf_bate(p))
    ]
    res_sinistros = [
        {'id': s['id'], 'protocol': s.get('protocol'), 'client': s.get('client'), 'placa': s.get('veiculoPlaca'), 'status': s.get('status')}
        for s in sinistros
        if nome_bate(s) or cpf_bate(s) or (len(codigo) >= 3 and (
            codigo in _normalizar_codigo(s.get('veiculoPlaca')) or codigo in _normalizar_codigo(s.get('protocol'))
            or codigo in _normalizar_codigo(s.get('numeroSinistro'))))
    ]
    return jsonify(
        clientes=list(clientes.values())[:LIMITE_BUSCA],
        apolices=res_apolices[:LIMITE_BUSCA],
        propostas=res_propostas[:LIMITE_BUSCA],
        sinistros=res_sinistros[:LIMITE_BUSCA],
    )


_ultima_verificacao_parcelas = {'em': None}


def verificar_parcelas_para_avisos():
    """Gera, uma vez por parcela, o aviso de 'vence em breve' e o de 'atrasada'.

    Roda junto com a consulta de notificações, no máximo uma vez por minuto.
    """
    agora = datetime.now(timezone.utc)
    ultima = _ultima_verificacao_parcelas['em']
    if ultima and (agora - ultima).total_seconds() < 60:
        return
    _ultima_verificacao_parcelas['em'] = agora
    hoje = agora.date()
    gestores = usuarios_do_perfil('gestor')
    linhas = db_all(
        """SELECT i.*, p.number, p.client, p.seller, p.id AS pid FROM installments i
           JOIN policies p ON p.id = i.policy_id
           WHERE i.status='Pendente' AND (i.avisoAtraso=0 OR i.avisoVencendo=0)"""
    )
    for i in linhas:
        venc = parse_data(i.get('vencimento'))
        if not venc:
            continue
        dias = (venc.date() - hoje).days
        rotulo = f"Parcela {i['numero']}/{i['total']} de {formatar_reais(i['valor'])}"
        if dias < 0 and not i.get('avisoAtraso'):
            notificar([i.get('seller')] + gestores, 'parcela', f"Parcela atrasada: {i['client']}",
                      f"{rotulo} da apólice {i['number']} venceu em {venc.strftime('%d/%m/%Y')}.", f"parcelas:{i['pid']}")
            db_run("UPDATE installments SET avisoAtraso=1, avisoVencendo=1 WHERE id=?", (i['id'],))
        elif 0 <= dias <= AVISO_PARCELA_DIAS and not i.get('avisoVencendo'):
            quando = 'hoje' if dias == 0 else f"em {dias} dia(s)"
            notificar(i.get('seller'), 'parcela', f"Parcela vence {quando}: {i['client']}",
                      f"{rotulo} da apólice {i['number']} vence em {venc.strftime('%d/%m/%Y')}.", f"parcelas:{i['pid']}")
            db_run("UPDATE installments SET avisoVencendo=1 WHERE id=?", (i['id'],))


# ─────────────────────────────────────────────
# Remover anexo enviado por engano
# ─────────────────────────────────────────────
@app.delete('/api/sinistros/<int:sid>/attachments/<int:aid>')
@auth_required
def api_remover_anexo(sid, aid):
    u = g.user
    if u['role'] not in ('vendedor', 'sinistro', 'gestor'):
        return jsonify(message='Acesso negado.'), 403
    sinistro = db_get("SELECT * FROM sinistros WHERE id=?", (sid,))
    if not sinistro or not sinistro_access_ok(u, sinistro):
        return jsonify(message='Sinistro não encontrado.'), 404
    anexo = db_get("SELECT * FROM sinistro_attachments WHERE id=? AND sinistro_id=?", (aid, sid))
    if not anexo:
        return jsonify(message='Anexo não encontrado.'), 404
    if sinistro.get('isFinalizado'):
        return jsonify(message='Sinistro finalizado: os anexos não podem mais ser removidos.'), 400
    if u['role'] == 'vendedor' and str(sinistro.get('status') or '') not in VENDEDOR_EDITABLE_STATUS:
        return jsonify(message='Este sinistro já foi enviado ao agente; não é possível remover anexos.'), 403
    if u['role'] == 'sinistro' and str(sinistro.get('status') or '') in ('Rascunho', 'Aguardando agente'):
        return jsonify(message='Assuma o sinistro antes de mexer nos anexos.'), 400

    db_run("DELETE FROM sinistro_attachments WHERE id=?", (aid,))
    caminho = os.path.join(UPLOADS_DIR, 'sinistros', os.path.basename(anexo['filename'] or ''))
    try:
        if anexo.get('filename') and os.path.isfile(caminho):
            os.remove(caminho)
    except OSError:
        pass
    db_run(
        "INSERT INTO sinistro_history (sinistro_id,date,event,actor) VALUES (?,?,?,?)",
        (sid, agora_utc(), f"Documento removido: {anexo.get('originalName')}", u['name'])
    )
    return jsonify(success=True)


# ─────────────────────────────────────────────
# Usuários: cadastro pelo gestor e troca de senha
# ─────────────────────────────────────────────
PERFIS_VALIDOS = ('vendedor', 'emissao', 'sinistro', 'gestor')
SENHA_MINIMA = 8
_RE_USERNAME = re.compile(r'^[a-z0-9._-]{3,30}$')


def senha_error(senha):
    if len(senha) < SENHA_MINIMA:
        return f'A senha precisa ter pelo menos {SENHA_MINIMA} caracteres.'
    if senha.isdigit() or senha.isalpha():
        return 'Use letras e números na senha.'
    return None


def usuario_publico(r):
    return {'id': r['id'], 'username': r['username'], 'name': r['name'], 'role': r['role'],
            'active': int(r.get('active') if r.get('active') is not None else 1), 'createdAt': r.get('createdAt')}


@app.get('/api/usuarios')
@roles_required('gestor')
def api_usuarios():
    return jsonify([usuario_publico(r) for r in db_all("SELECT * FROM users ORDER BY role, name")])


@app.post('/api/usuarios')
@roles_required('gestor')
def api_criar_usuario():
    data = request.json or {}
    username = str(data.get('username', '')).strip().lower()
    nome = str(data.get('name', '')).strip()
    perfil = str(data.get('role', '')).strip()
    senha = str(data.get('password', ''))
    if not _RE_USERNAME.match(username):
        return jsonify(message='Usuário inválido: use de 3 a 30 letras minúsculas, números, ponto, hífen ou sublinhado.'), 400
    if not nome:
        return jsonify(message='Informe o nome.'), 400
    if perfil not in PERFIS_VALIDOS:
        return jsonify(message='Perfil inválido.'), 400
    err = senha_error(senha)
    if err:
        return jsonify(message=err), 400
    if db_get("SELECT 1 FROM users WHERE username=?", (username,)):
        return jsonify(message='Já existe um usuário com esse nome de acesso.'), 400
    uid = db_run(
        "INSERT INTO users (username,password,role,name,active,createdAt) VALUES (?,?,?,?,1,?)",
        (username, hash_password(senha), perfil, nome, agora_utc())
    )
    print(f"[INFO] Usuário {username} ({perfil}) criado por {g.user['username']}")
    return jsonify(usuario_publico(db_get("SELECT * FROM users WHERE id=?", (uid,)))), 201


@app.put('/api/usuarios/<int:uid>')
@roles_required('gestor')
def api_editar_usuario(uid):
    u = g.user
    alvo = db_get("SELECT * FROM users WHERE id=?", (uid,))
    if not alvo:
        return jsonify(message='Usuário não encontrado.'), 404
    data = request.json or {}
    nome = str(data.get('name', alvo['name'] or '')).strip()
    perfil = str(data.get('role', alvo['role'] or '')).strip()
    ativo = 1 if data.get('active', alvo.get('active') if alvo.get('active') is not None else 1) in (1, True, '1', 'true') else 0
    if not nome:
        return jsonify(message='Informe o nome.'), 400
    if perfil not in PERFIS_VALIDOS:
        return jsonify(message='Perfil inválido.'), 400
    if alvo['id'] == u['id'] and (perfil != 'gestor' or not ativo):
        return jsonify(message='Você não pode desativar nem tirar o perfil de gestor da sua própria conta.'), 400
    if alvo['role'] == 'gestor' and (perfil != 'gestor' or not ativo):
        outros = db_get("SELECT COUNT(*) AS total FROM users WHERE role='gestor' AND COALESCE(active,1)=1 AND id != ?", (uid,))
        if not outros or outros['total'] < 1:
            return jsonify(message='O sistema precisa de pelo menos um gestor ativo.'), 400
    db_run("UPDATE users SET name=?, role=?, active=? WHERE id=?", (nome, perfil, ativo, uid))
    if not ativo or perfil != alvo['role']:
        db_run("DELETE FROM sessions WHERE user_id=?", (uid,))
    return jsonify(usuario_publico(db_get("SELECT * FROM users WHERE id=?", (uid,))))


@app.post('/api/usuarios/<int:uid>/senha')
@roles_required('gestor')
def api_redefinir_senha(uid):
    alvo = db_get("SELECT * FROM users WHERE id=?", (uid,))
    if not alvo:
        return jsonify(message='Usuário não encontrado.'), 404
    senha = str((request.json or {}).get('password', ''))
    err = senha_error(senha)
    if err:
        return jsonify(message=err), 400
    db_run("UPDATE users SET password=? WHERE id=?", (hash_password(senha), uid))
    db_run("DELETE FROM sessions WHERE user_id=?", (uid,))
    print(f"[INFO] Senha de {alvo['username']} redefinida por {g.user['username']}")
    return jsonify(success=True)


@app.post('/api/me/senha')
@auth_required
def api_trocar_minha_senha():
    u = g.user
    data = request.json or {}
    atual = str(data.get('current', ''))
    nova = str(data.get('new', ''))
    if not verify_password(u['password'], atual):
        return jsonify(message='A senha atual está incorreta.'), 400
    err = senha_error(nova)
    if err:
        return jsonify(message=err), 400
    if verify_password(u['password'], nova):
        return jsonify(message='A nova senha precisa ser diferente da atual.'), 400
    db_run("UPDATE users SET password=? WHERE id=?", (hash_password(nova), u['id']))
    token = request.headers.get('x-auth-token')
    db_run("DELETE FROM sessions WHERE user_id=? AND token != ?", (u['id'], token))
    return jsonify(success=True)


# ─────────────────────────────────────────────
# Indicadores do gestor
# ─────────────────────────────────────────────
def _media(valores):
    valores = [v for v in valores if v is not None and v >= 0]
    return round(sum(valores) / len(valores), 1) if valores else None


@app.get('/api/gestor/indicadores')
@roles_required('gestor')
def api_indicadores_gestor():
    propostas = db_all("SELECT * FROM proposals")
    historico = db_all("SELECT * FROM proposal_history ORDER BY id")
    por_proposta = {}
    for h in historico:
        por_proposta.setdefault(h['proposal_id'], []).append(h)

    horas_emissao, enviadas, devolvidas, motivos = [], 0, 0, {}
    for p in propostas:
        eventos = por_proposta.get(p['id'], [])
        envio = next((e for e in eventos if 'enviada para emissão' in str(e['event'])), None)
        if envio:
            enviadas += 1
        devolucoes = [e for e in eventos if str(e['event']).startswith('Proposta devolvida')]
        if devolucoes:
            devolvidas += 1
            for e in devolucoes:
                motivo = str(e['event']).split('—', 1)[-1].strip().split(':', 1)[0].strip() or 'Outros'
                motivos[motivo] = motivos.get(motivo, 0) + 1
        emitida = next((e for e in eventos if 'status Emitida' in str(e['event'])), None)
        if envio and emitida:
            ini, fim = parse_data(envio['date']), parse_data(emitida['date'])
            if ini and fim:
                horas_emissao.append((fim - ini).total_seconds() / 3600)

    sinistros = db_all("SELECT * FROM sinistros")
    horas_assumir, horas_comunicar = [], []
    for s in sinistros:
        env, ass, com = parse_data(s.get('enviadoAt')), parse_data(s.get('assumidoAt')), parse_data(s.get('comunicadoAt'))
        if env and ass:
            horas_assumir.append((ass - env).total_seconds() / 3600)
        if ass and com:
            horas_comunicar.append((com - ass).total_seconds() / 3600)

    leads = db_all("SELECT * FROM leads")
    fechadas = sum(1 for l in leads if l.get('status') == 'Fechado')
    nao_fechadas = sum(1 for l in leads if l.get('status') == 'Não fechado')
    decididas = fechadas + nao_fechadas

    vendedores = db_all("SELECT username, name FROM users WHERE role='vendedor' ORDER BY name")
    por_vendedor = []
    for v in vendedores:
        meus_leads = [l for l in leads if l.get('owner') == v['username']]
        por_vendedor.append({
            'nome': v['name'], 'username': v['username'],
            'propostasEmitidas': sum(1 for p in propostas if p.get('seller') == v['username'] and p.get('status') == 'Emitida'),
            'propostasDevolvidas': sum(1 for p in propostas if p.get('seller') == v['username'] and p.get('status') == 'Devolvida'),
            'indicacoesFechadas': sum(1 for l in meus_leads if l.get('status') == 'Fechado'),
            'indicacoesAbertas': sum(1 for l in meus_leads if l.get('status') not in ('Fechado', 'Não fechado')),
        })

    return jsonify(
        emissao={
            'tempoMedioHoras': _media(horas_emissao),
            'enviadas': enviadas,
            'devolvidas': devolvidas,
            'taxaDevolucao': round(100 * devolvidas / enviadas, 1) if enviadas else None,
            'motivos': sorted(({'motivo': k, 'total': v} for k, v in motivos.items()), key=lambda m: -m['total']),
        },
        sinistros={
            'tempoMedioParaAssumirHoras': _media(horas_assumir),
            'tempoMedioParaComunicarHoras': _media(horas_comunicar),
        },
        indicacoes={
            'total': len(leads), 'fechadas': fechadas, 'naoFechadas': nao_fechadas,
            'taxaConversao': round(100 * fechadas / decididas, 1) if decididas else None,
        },
        porVendedor=por_vendedor,
    )


# ─────────────────────────────────────────────
# Segu — Assistente IA
# ─────────────────────────────────────────────
# Dados pessoais que nunca devem sair do servidor rumo ao modelo de IA (LGPD).
_RE_EMAIL = re.compile(r'[\w.+-]+@[\w-]+(?:\.[\w-]+)+')
_RE_CPF = re.compile(r'(?<!\d)\d{3}[.\s]?\d{3}[.\s]?\d{3}[-.\s]?\d{2}(?!\d)')
_RE_TELEFONE = re.compile(r'(?<!\d)(?:\+?55[\s-]?)?(?:\(?\d{2}\)?[\s-]?)?9?\d{4}[\s-]?\d{4}(?!\d)')


def mascarar_dados_pessoais(texto):
    """Troca e-mail, CPF e telefone por marcadores antes de enviar o texto à IA."""
    texto = _RE_EMAIL.sub('[E-MAIL]', str(texto or ''))
    texto = _RE_CPF.sub('[CPF]', texto)
    texto = _RE_TELEFONE.sub('[TELEFONE]', texto)
    return texto


# ─────────────────────────────────────────────
# Segu — instruções do assistente
# ─────────────────────────────────────────────
SEGU_FOCO_POR_PERFIL = {
    'vendedor': """Foco para quem vende:
- Como explicar coberturas, franquia, carência e assistências ao cliente de forma simples
- Quais dados e documentos pedir em cada tipo de seguro e em caso de sinistro
- Argumentos de venda e de renovação, e como contornar objeções de preço
- Como fidelizar: lembrar a renovação com antecedência, revisar coberturas, indicar seguros complementares""",
    'emissao': """Foco para quem emite:
- O que conferir numa proposta antes de emitir: dados do segurado, CPF, vigência, forma de pagamento, bem segurado e coberturas escolhidas
- Erros comuns que fazem a seguradora recusar ou pedir correção, e como explicar a devolução ao vendedor
- Diferença entre proposta, apólice e endosso""",
    'sinistro': """Foco para quem cuida de sinistros:
- Documentos usuais por tipo de sinistro (colisão, roubo/furto, vidros, residencial, vida) e quando o B.O. costuma ser exigido
- Como orientar o cliente nas primeiras horas: aviso rápido à seguradora, fotos, dados de terceiros, não assumir culpa no local
- Diferença entre segurado e terceiro, perda parcial e perda total, e acompanhamento da regulação""",
    'gestor': """Foco para quem gere a corretora:
- Organização da carteira, metas de renovação e acompanhamento de indicações
- Como ler indicadores: taxa de devolução na emissão, tempo para assumir sinistro, conversão de indicações
- Boas práticas de atendimento e de distribuição de trabalho entre a equipe""",
}

SEGU_GUIA_SISTEMA = """Como o SeguraTech funciona (use para tirar dúvidas sobre o sistema):
- Propostas: o vendedor cria a proposta (a partir de uma indicação, de uma renovação ou em "Seguro novo") e envia para a emissão. A emissão confere e aprova anexando o PDF da apólice (a apólice passa a aparecer em "Apólices") ou devolve com o motivo. Proposta devolvida: o vendedor corrige e reenvia. Tudo fica no histórico.
- Sinistros: o vendedor coleta dados e documentos (B.O., CNH, CRLV, fotos) em "Sinistros", salva como rascunho e clica em "Enviar ao agente". O vendedor nunca comunica a seguradora. O agente de sinistro assume, pede documentos que faltam ("devolver por pendência") ou comunica no site da seguradora e registra o número do sinistro. O agente também pode abrir um sinistro direto, quando o cliente o procura.
- Indicações e renovações: o gestor envia ao vendedor, que atualiza o status (Em contato, Em proposta, Fechado, Não fechado).
- Ao digitar o CPF ou o número da apólice, o sistema preenche os dados do cliente; o fim da vigência é calculado sozinho (um ano depois do início).
- O sininho no topo mostra as notificações; o painel "Atenção agora" mostra prazos (renovação vencendo, proposta parada na emissão, sinistro sem agente).
- "Clientes" abre a ficha do cliente pelo CPF, com apólices, propostas, sinistros e histórico.
- O gestor cadastra usuários em "Usuários"; cada pessoa troca a própria senha no ícone de chave."""

SEGU_EXEMPLOS = """Exemplos do tom esperado:
P: o que é franquia?
R: É a parte do prejuízo que o próprio segurado paga quando aciona o seguro em perda parcial. Ex.: conserto de R$ 5.000 com franquia de R$ 2.000, a seguradora paga R$ 3.000. Em perda total ou roubo, normalmente não se cobra franquia. O valor exato está na apólice.
P: cliente bateu o carro, o que eu peço pra ele?
R: Peça fotos do local e dos veículos, CNH e CRLV, dados do terceiro (nome, telefone, placa, seguradora) e o B.O. se houver vítima ou se a seguradora exigir. Oriente a não assumir culpa no local e a avisar a seguradora o quanto antes. No SeguraTech: Sinistros, preencha, anexe os documentos e clique em "Enviar ao agente".
P: qual o valor da cobertura de vidros da Porto?
R: Isso depende do produto e da apólice do cliente, então não dá para cravar. Confira na apólice ou no portal da Porto; se quiser, eu explico o que costuma entrar nessa cobertura."""


def montar_prompt_segu(user, role_label):
    foco = SEGU_FOCO_POR_PERFIL.get(user['role'], '')
    return f"""Você é a Segu, a assistente virtual interna da corretora SeguraTech, no Brasil.

Quem está falando com você: {user['name']}, com perfil de {role_label}. A pessoa já conhece o básico do mercado de seguros; fale como uma colega experiente tirando uma dúvida rápida no meio do expediente.

Regras que você sempre segue:
- Nunca invente coberturas, valores, prazos, percentuais ou regras de uma seguradora específica. Quando a resposta depende do produto, da seguradora ou da apólice, diga isso claramente e indique onde conferir (apólice, condições gerais, portal da seguradora).
- Não cite números de artigos, circulares da SUSEP ou leis se não tiver certeza; prefira explicar a regra geral.
- Proteja dados pessoais (LGPD): não peça nem repita nome completo, CPF, telefone ou e-mail de clientes. Marcadores como [CPF], [TELEFONE] e [E-MAIL] são dados que o sistema escondeu de propósito: ignore-os e responda a dúvida.
- Você não acessa o banco do SeguraTech: não sabe a situação de uma apólice ou de um sinistro específico. Se perguntarem, explique em qual tela a pessoa encontra essa informação.
- Não dê parecer jurídico definitivo; em casos de disputa, recusa ou processo, oriente a procurar a seguradora ou um advogado.
- Fale só de seguros, atendimento ao cliente e uso do SeguraTech. Para outros assuntos, diga com educação que não é sua área.

{foco}

{SEGU_GUIA_SISTEMA}

Formato da resposta:
- Português do Brasil, texto simples, sem markdown (sem negrito, sem títulos).
- Seja direta: 1 a 4 frases resolvem a maioria das perguntas. Para passo a passo, use no máximo 5 linhas começando com hífen.
- No máximo 100 palavras, a menos que peçam mais detalhes.
- Sempre que ajudar, dê um exemplo prático do dia a dia do corretor (sem inventar dados de clientes ou de seguradoras) e termine com o próximo passo que a pessoa pode fazer.
- Se a pergunta for ambígua, faça uma única pergunta curta para esclarecer.

{SEGU_EXEMPLOS}"""


@app.post('/api/chat')
@auth_required
def api_chat():
    import urllib.request as urllib_req
    import urllib.error
    import socket

    api_key = os.environ.get('OPENROUTER_API_KEY', '').strip()
    if not api_key:
        return jsonify(erro='OPENROUTER_API_KEY não configurada no servidor.'), 503

    model = os.environ.get('OPENROUTER_MODEL', 'openai/gpt-oss-120b')
    app_url = os.environ.get('APP_URL', 'http://localhost:3000')

    data = request.json or {}
    pergunta = str(data.get('pergunta', '')).strip()
    historico_raw = data.get('historico', [])

    if not pergunta:
        return jsonify(erro='A pergunta não pode estar vazia.'), 400
    if len(pergunta) > 800:
        return jsonify(erro='Limite de 800 caracteres por pergunta.'), 400

    # Sanitizar histórico: apenas role user/assistant, content str, max 1000 chars, últimos 20
    historico = []
    if isinstance(historico_raw, list):
        for item in historico_raw:
            if not isinstance(item, dict):
                continue
            role = item.get('role', '')
            content = item.get('content', '')
            if role not in ('user', 'assistant') or not isinstance(content, str):
                continue
            historico.append({'role': role, 'content': mascarar_dados_pessoais(content[:1000])})
    historico = historico[-20:]

    u = g.user
    role_label = {
        'vendedor': 'Vendedor/Corretor',
        'emissao': 'Analista de Emissão',
        'sinistro': 'Analista de Sinistro',
        'gestor': 'Gestor da Corretora'
    }.get(u['role'], u['role'])

    system_prompt = montar_prompt_segu(u, role_label)

    mensagens = [
        {'role': 'system', 'content': system_prompt},
        *historico,
        {'role': 'user', 'content': mascarar_dados_pessoais(pergunta)}
    ]

    payload = json.dumps({
        'model': model,
        'messages': mensagens,
        'temperature': 0.3,
        'max_completion_tokens': 1000,
        'reasoning': {'effort': 'low'}
    }).encode('utf-8')

    req = urllib_req.Request(
        'https://openrouter.ai/api/v1/chat/completions',
        data=payload,
        headers={
            'Authorization': f'Bearer {api_key}',
            'Content-Type': 'application/json',
            'HTTP-Referer': app_url,
            'X-OpenRouter-Title': 'Segu - SeguraTech'
        },
        method='POST'
    )

    _erros_http = {
        401: 'Chave da IA inválida. Avise o administrador.',
        402: 'Sem créditos na conta da IA.',
        429: 'A IA está sobrecarregada, tente de novo em instantes.',
    }

    try:
        with urllib_req.urlopen(req, timeout=60) as resp:
            result = json.loads(resp.read().decode('utf-8'))

        msg = result.get('choices', [{}])[0].get('message', {})
        resposta = msg.get('content') or msg.get('reasoning') or ''
        resposta = resposta.strip()
        if not resposta:
            return jsonify(erro='Resposta vazia da IA.'), 502
        return jsonify(resposta=resposta)

    except urllib.error.HTTPError as e:
        codigo = e.code
        detalhe = e.read().decode('utf-8', errors='replace')
        print(f'[SEGU] HTTPError {codigo}: {detalhe[:300]}')
        mensagem = _erros_http.get(codigo, 'Erro ao consultar a IA.')
        return jsonify(erro=mensagem), 502

    except (urllib.error.URLError, socket.timeout, TimeoutError):
        return jsonify(erro='A IA demorou para responder. Tente novamente.'), 502

    except Exception as e:
        print(f'[SEGU] Erro inesperado: {e}')
        return jsonify(erro='Erro interno ao chamar a IA.'), 500


# ─────────────────────────────────────────────
# 404 fallback — apenas rotas não-API
# ─────────────────────────────────────────────
@app.errorhandler(404)
def not_found(e):
    if request.path.startswith('/api/'):
        return jsonify(message='Recurso não encontrado.'), 404
    return send_from_directory('public', 'login.html')


# ─────────────────────────────────────────────
# Run
# ─────────────────────────────────────────────
# Garantir migrações no início, mesmo quando o módulo for importado para testes.
init_db()

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 3000))
    print(f"[INFO] SeguraTech rodando em http://localhost:{port}")
    print(f"[INFO] Perfis: vendedor/vendas123 · emissao/emissao123 · sinistro/sinistro123 · gestor/gestor123")
    app.run(host='0.0.0.0', port=port, debug=False)