import json
import os
import sqlite3
from datetime import datetime
from werkzeug.security import generate_password_hash

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DATA_DIR = os.path.join(BASE_DIR, "data")
DEFAULT_DB_PATH = os.path.join(DEFAULT_DATA_DIR, "controle_carregamento.db")

VEHICLE_TYPES = [
    "TQ - TANQUE",
    "C - CARRETA",
    "BT - BITRUCK",
    "CH - 3/4 CAMINHÃO",
    "T - TRUCK",
]


def get_db_path(db_path=None):
    return db_path or os.environ.get("CONTROLE_DB_PATH") or DEFAULT_DB_PATH


def get_connection(db_path=None):
    path = get_db_path(db_path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    try:
        conn.execute("PRAGMA journal_mode = WAL;")
    except sqlite3.DatabaseError:
        pass
    return conn


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def init_db(db_path=None):
    conn = get_connection(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS usuarios (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                nome TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('admin', 'operador', 'basico')),
                ativo INTEGER NOT NULL DEFAULT 1,
                criado_em TEXT NOT NULL,
                atualizado_em TEXT NOT NULL,
                ultimo_login TEXT
            );

            CREATE TABLE IF NOT EXISTS cargas (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                data_carregamento TEXT NOT NULL,
                placa_veiculo TEXT NOT NULL DEFAULT '',
                motorista TEXT NOT NULL DEFAULT '',
                tipo_veiculo TEXT NOT NULL DEFAULT '',
                descricao TEXT NOT NULL DEFAULT '',
                cidade TEXT NOT NULL DEFAULT '',
                data_lancamento TEXT NOT NULL,
                valor_frete REAL NOT NULL DEFAULT 0.0,
                peso REAL NOT NULL DEFAULT 0.0,
                observacao TEXT NOT NULL DEFAULT '',
                carregado INTEGER NOT NULL DEFAULT 0,
                romaneio_entregue INTEGER NOT NULL DEFAULT 0,
                carregado_em TEXT,
                criado_por TEXT,
                criado_em TEXT NOT NULL,
                atualizado_por TEXT,
                atualizado_em TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_cargas_carregado ON cargas (carregado);
            CREATE INDEX IF NOT EXISTS idx_cargas_data_carregamento ON cargas (data_carregamento);

            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                data_hora TEXT NOT NULL,
                usuario_id INTEGER,
                usuario_nome TEXT NOT NULL,
                acao TEXT NOT NULL,
                entidade TEXT NOT NULL,
                registro_id TEXT,
                detalhes TEXT NOT NULL,
                ip_origem TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_audit_data_hora ON audit_logs (data_hora DESC);
            CREATE INDEX IF NOT EXISTS idx_audit_acao ON audit_logs (acao);

            CREATE TABLE IF NOT EXISTS backup_config (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                ativo INTEGER NOT NULL DEFAULT 0,
                frequencia TEXT NOT NULL DEFAULT 'diario' CHECK (frequencia IN ('diario', 'semanal', 'intervalo_horas')),
                horario TEXT NOT NULL DEFAULT '23:00',
                intervalo_horas INTEGER NOT NULL DEFAULT 24,
                retencao_max INTEGER NOT NULL DEFAULT 15,
                ultimo_backup_auto TEXT,
                atualizado_em TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS backup_historico (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                arquivo TEXT NOT NULL,
                tipo TEXT NOT NULL CHECK (tipo IN ('MANUAL', 'AUTOMATICO', 'PRE_RESTAURACAO', 'UPLOAD')),
                tamanho_bytes INTEGER NOT NULL DEFAULT 0,
                criado_por TEXT NOT NULL,
                criado_em TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'SUCESSO',
                observacao TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS notificacoes_erros (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                criado_em TEXT NOT NULL,
                usuario_id INTEGER,
                usuario_nome TEXT NOT NULL DEFAULT '',
                origem TEXT NOT NULL DEFAULT 'Sistema',
                mensagem TEXT NOT NULL,
                detalhes TEXT NOT NULL DEFAULT ''
            );

            CREATE INDEX IF NOT EXISTS idx_notif_erros_criado_em
                ON notificacoes_erros (criado_em DESC);
            CREATE INDEX IF NOT EXISTS idx_notif_erros_usuario
                ON notificacoes_erros (usuario_id);

            CREATE TABLE IF NOT EXISTS notificacoes_leituras (
                notificacao_id INTEGER NOT NULL REFERENCES notificacoes_erros (id),
                usuario_id INTEGER NOT NULL REFERENCES usuarios (id),
                lida_em TEXT NOT NULL,
                PRIMARY KEY (notificacao_id, usuario_id)
            );

            CREATE TABLE IF NOT EXISTS tipos_veiculo (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                nome TEXT NOT NULL UNIQUE COLLATE NOCASE,
                ativo INTEGER NOT NULL DEFAULT 1,
                criado_por TEXT,
                criado_em TEXT NOT NULL,
                atualizado_por TEXT,
                atualizado_em TEXT NOT NULL
            );
            """
        )

        # Migração segura: bancos antigos não têm a coluna peso.
        colunas_cargas = {
            row["name"] for row in conn.execute("PRAGMA table_info(cargas)").fetchall()
        }
        if "peso" not in colunas_cargas:
            conn.execute(
                "ALTER TABLE cargas ADD COLUMN peso REAL NOT NULL DEFAULT 0.0"
            )
        # Migração segura: bancos antigos não têm a flag R/E (romaneio entregue).
        if "romaneio_entregue" not in colunas_cargas:
            conn.execute(
                "ALTER TABLE cargas ADD COLUMN romaneio_entregue"
                " INTEGER NOT NULL DEFAULT 0"
            )

        # Seed default vehicle types if table is empty
        cur = conn.execute("SELECT COUNT(*) AS total FROM tipos_veiculo")
        if cur.fetchone()["total"] == 0:
            ts = now_str()
            for vt in VEHICLE_TYPES:
                conn.execute(
                    """
                    INSERT INTO tipos_veiculo (nome, ativo, criado_por, criado_em, atualizado_por, atualizado_em)
                    VALUES (?, 1, 'SISTEMA', ?, 'SISTEMA', ?)
                    """,
                    (vt.upper(), ts, ts),
                )

        # Seed default admin user if table is empty
        cur = conn.execute("SELECT COUNT(*) AS total FROM usuarios")
        if cur.fetchone()["total"] == 0:
            ts = now_str()
            conn.execute(
                """
                INSERT INTO usuarios (username, nome, password_hash, role, ativo, criado_em, atualizado_em)
                VALUES (?, ?, ?, 'admin', 1, ?, ?)
                """,
                ("admin", "Admin", generate_password_hash("admin123"), ts, ts),
            )

        # Seed default backup configuration
        cur = conn.execute("SELECT COUNT(*) AS total FROM backup_config")
        if cur.fetchone()["total"] == 0:
            conn.execute(
                """
                INSERT INTO backup_config (id, ativo, frequencia, horario, intervalo_horas, retencao_max, atualizado_em)
                VALUES (1, 0, 'diario', '23:00', 24, 15, ?)
                """,
                (now_str(),),
            )

        # Normalize existing text fields in cargas to uppercase (Unicode-safe)
        rows = conn.execute(
            "SELECT id, placa_veiculo, motorista, tipo_veiculo, descricao, cidade, observacao FROM cargas"
        ).fetchall()
        for r in rows:
            u_placa = (r["placa_veiculo"] or "").upper()
            u_mot = (r["motorista"] or "").upper()
            u_tipo = (r["tipo_veiculo"] or "").upper()
            u_desc = (r["descricao"] or "").upper()
            u_cid = (r["cidade"] or "").upper()
            u_obs = (r["observacao"] or "").upper()
            if (
                u_placa != r["placa_veiculo"]
                or u_mot != r["motorista"]
                or u_tipo != r["tipo_veiculo"]
                or u_desc != r["descricao"]
                or u_cid != r["cidade"]
                or u_obs != r["observacao"]
            ):
                conn.execute(
                    """
                    UPDATE cargas
                    SET placa_veiculo = ?, motorista = ?, tipo_veiculo = ?, descricao = ?, cidade = ?, observacao = ?
                    WHERE id = ?
                    """,
                    (u_placa, u_mot, u_tipo, u_desc, u_cid, u_obs, r["id"]),
                )

        conn.commit()
    finally:
        conn.close()


def log_action(
    conn,
    usuario_id,
    usuario_nome,
    acao,
    entidade,
    registro_id=None,
    detalhes=None,
    ip_origem=None,
):
    if isinstance(detalhes, (dict, list)):
        detalhes_str = json.dumps(detalhes, ensure_ascii=False)
    else:
        detalhes_str = str(detalhes or "")

    conn.execute(
        """
        INSERT INTO audit_logs (data_hora, usuario_id, usuario_nome, acao, entidade, registro_id, detalhes, ip_origem)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            now_str(),
            usuario_id,
            usuario_nome or "Sistema",
            acao,
            entidade,
            str(registro_id) if registro_id is not None else None,
            detalhes_str,
            ip_origem or "",
        ),
    )


def registrar_erro(conn, usuario_id, usuario_nome, origem, mensagem,
                   detalhes=None, criado_em=None):
    """Grava uma notificação de erro (histórico permanente, nunca apagado).

    Não faz commit: quem chama decide a transação. Retorna o id criado.
    """
    def _limpar(valor, limite):
        texto = str(valor or "").strip()
        texto = "".join(c for c in texto if c >= " " or c in "\n\t")
        return texto[:limite]

    if isinstance(detalhes, (dict, list)):
        detalhes_str = json.dumps(detalhes, ensure_ascii=False)
    else:
        detalhes_str = str(detalhes or "")
    cur = conn.execute(
        """
        INSERT INTO notificacoes_erros
            (criado_em, usuario_id, usuario_nome, origem, mensagem, detalhes)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            criado_em or now_str(),
            usuario_id,
            _limpar(usuario_nome, 120),
            _limpar(origem, 60) or "Sistema",
            _limpar(mensagem, 500),
            _limpar(detalhes_str, 1000),
        ),
    )
    return cur.lastrowid
