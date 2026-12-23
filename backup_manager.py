import os
import sqlite3
import threading
from datetime import datetime

from db import BASE_DIR, get_connection, get_db_path, init_db, log_action, now_str

DEFAULT_BACKUP_DIR = os.path.join(BASE_DIR, "backups")
REQUIRED_TABLES = {"usuarios", "cargas", "audit_logs", "backup_config", "backup_historico"}


def get_backup_dir(backup_dir=None):
    path = backup_dir or os.environ.get("CONTROLE_BACKUP_DIR") or DEFAULT_BACKUP_DIR
    os.makedirs(path, exist_ok=True)
    return path


def verify_sqlite_file(filepath):
    if not os.path.isfile(filepath):
        raise ValueError("Arquivo de backup não encontrado.")
    conn = sqlite3.connect(filepath, timeout=10.0)
    try:
        row = conn.execute("PRAGMA integrity_check;").fetchone()
        if not row or row[0].lower() != "ok":
            raise ValueError("O arquivo de backup falhou na verificação de integridade.")
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        missing = REQUIRED_TABLES - tables
        if missing:
            raise ValueError(
                f"Arquivo SQLite incompatível. Tabelas ausentes: {', '.join(sorted(missing))}"
            )
    except sqlite3.DatabaseError as exc:
        raise ValueError(f"Arquivo inválido ou corrompido: {exc}") from exc
    finally:
        conn.close()


def _prune_auto_backups(conn, backup_dir, retencao_max):
    if not retencao_max or retencao_max < 1:
        return
    rows = conn.execute(
        """
        SELECT id, arquivo FROM backup_historico
        WHERE tipo = 'AUTOMATICO'
        ORDER BY id DESC
        """
    ).fetchall()
    if len(rows) <= retencao_max:
        return
    for old in rows[retencao_max:]:
        filepath = os.path.join(backup_dir, os.path.basename(old["arquivo"]))
        if os.path.isfile(filepath):
            try:
                os.remove(filepath)
            except OSError:
                pass
        conn.execute("DELETE FROM backup_historico WHERE id = ?", (old["id"],))


def create_backup(
    tipo="MANUAL",
    criado_por="Admin",
    usuario_id=None,
    observacao="",
    db_path=None,
    backup_dir=None,
    ip_origem="",
):
    src_path = get_db_path(db_path)
    bdir = get_backup_dir(backup_dir)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:18]
    safe_tipo = tipo.lower()
    filename = f"backup_{safe_tipo}_{stamp}.db"
    dest_path = os.path.join(bdir, filename)

    src_conn = sqlite3.connect(src_path, timeout=15.0)
    dst_conn = sqlite3.connect(dest_path, timeout=15.0)
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    size_bytes = os.path.getsize(dest_path)
    ts = now_str()

    conn = get_connection(db_path)
    try:
        cur = conn.execute(
            """
            INSERT INTO backup_historico (arquivo, tipo, tamanho_bytes, criado_por, criado_em, status, observacao)
            VALUES (?, ?, ?, ?, ?, 'SUCESSO', ?)
            """,
            (filename, tipo, size_bytes, criado_por, ts, observacao or ""),
        )
        backup_id = cur.lastrowid

        if tipo == "AUTOMATICO":
            conn.execute(
                "UPDATE backup_config SET ultimo_backup_auto = ?, atualizado_em = ? WHERE id = 1",
                (ts, ts),
            )
            cfg = conn.execute("SELECT retencao_max FROM backup_config WHERE id = 1").fetchone()
            if cfg:
                _prune_auto_backups(conn, bdir, cfg["retencao_max"])

        log_action(
            conn,
            usuario_id=usuario_id,
            usuario_nome=criado_por,
            acao="BACKUP",
            entidade="BACKUP",
            registro_id=backup_id,
            detalhes={"arquivo": filename, "tipo": tipo, "tamanho_bytes": size_bytes, "observacao": observacao},
            ip_origem=ip_origem,
        )
        conn.commit()
    finally:
        conn.close()

    return {
        "id": backup_id,
        "arquivo": filename,
        "caminho": dest_path,
        "tipo": tipo,
        "tamanho_bytes": size_bytes,
        "criado_por": criado_por,
        "criado_em": ts,
        "status": "SUCESSO",
        "observacao": observacao or "",
    }


def restore_backup(
    filename,
    usuario_id,
    usuario_nome,
    db_path=None,
    backup_dir=None,
    ip_origem="",
):
    bdir = get_backup_dir(backup_dir)
    safe_name = os.path.basename(filename)
    target_path = os.path.join(bdir, safe_name)
    verify_sqlite_file(target_path)

    # Create safety backup of current database before restoring
    pre_backup = create_backup(
        tipo="PRE_RESTAURACAO",
        criado_por=usuario_nome,
        usuario_id=usuario_id,
        observacao=f"Backup automático antes de restaurar {safe_name}",
        db_path=db_path,
        backup_dir=bdir,
        ip_origem=ip_origem,
    )

    live_path = get_db_path(db_path)
    src_conn = sqlite3.connect(target_path, timeout=15.0)
    dst_conn = sqlite3.connect(live_path, timeout=15.0)
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    # Ensure schema migrations / defaults and log restoration
    init_db(db_path)
    conn = get_connection(db_path)
    try:
        log_action(
            conn,
            usuario_id=usuario_id,
            usuario_nome=usuario_nome,
            acao="RESTAURACAO",
            entidade="BACKUP",
            registro_id=safe_name,
            detalhes={
                "arquivo_restaurado": safe_name,
                "backup_seguranca": pre_backup["arquivo"],
            },
            ip_origem=ip_origem,
        )
        conn.commit()
    finally:
        conn.close()

    return {
        "restaurado": safe_name,
        "backup_seguranca": pre_backup["arquivo"],
    }


def is_scheduled_backup_due(cfg, current_dt=None):
    if not cfg or not cfg["ativo"]:
        return False

    now = current_dt or datetime.now()
    freq = cfg["frequencia"]
    last_str = cfg["ultimo_backup_auto"]
    last_dt = None
    if last_str:
        try:
            last_dt = datetime.strptime(last_str, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            last_dt = None

    if freq == "intervalo_horas":
        hours = max(1, int(cfg["intervalo_horas"] or 24))
        if last_dt is None:
            return True
        return (now - last_dt).total_seconds() >= hours * 3600

    # diario or semanal check HH:MM
    horario = cfg["horario"] or "23:00"
    try:
        hh, mm = [int(x) for x in horario.split(":")]
    except (ValueError, AttributeError):
        hh, mm = 23, 0

    scheduled_today = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if now < scheduled_today:
        return False

    if last_dt is None:
        return True

    if freq == "diario":
        return last_dt.date() < now.date()

    if freq == "semanal":
        return (now.date() - last_dt.date()).days >= 7

    return False


class BackupScheduler:
    def __init__(self, db_path=None, backup_dir=None, check_interval_seconds=30):
        self.db_path = db_path
        self.backup_dir = backup_dir
        self.check_interval_seconds = check_interval_seconds
        self._stop_event = threading.Event()
        self._thread = None
        self._lock = threading.Lock()

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="BackupScheduler")
        self._thread.start()

    def stop(self):
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2)

    def run_pending_check(self):
        with self._lock:
            conn = get_connection(self.db_path)
            try:
                cfg = conn.execute("SELECT * FROM backup_config WHERE id = 1").fetchone()
            finally:
                conn.close()

            if is_scheduled_backup_due(cfg):
                return create_backup(
                    tipo="AUTOMATICO",
                    criado_por="Agendador Automático",
                    observacao=f"Agendamento ({cfg['frequencia']})",
                    db_path=self.db_path,
                    backup_dir=self.backup_dir,
                )
            return None

    def _run_loop(self):
        while not self._stop_event.wait(self.check_interval_seconds):
            try:
                self.run_pending_check()
            except Exception:
                # Avoid killing scheduler thread on transient errors
                pass
