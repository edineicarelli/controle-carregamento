import io
import json
import os
import re
import urllib.request
from datetime import datetime, timedelta
from functools import wraps

from flask import (
    Flask,
    Response,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash
from openpyxl import load_workbook
from werkzeug.utils import secure_filename

from backup_manager import (
    BackupScheduler,
    create_backup,
    get_backup_dir,
    restore_backup,
    verify_sqlite_file,
)
from db import (
    VEHICLE_TYPES,
    get_connection,
    init_db,
    log_action,
    now_str,
    registrar_erro as _registrar_erro_db,
)
from exports import generate_excel_bytes, generate_pdf_bytes
import licenca as licenca_mod
from versao import APP_VERSION, GITHUB_REPO

ROLE_LABELS = {
    "admin": "Administrador",
    "operador": "Operador",
    "basico": "Básico (Somente Leitura)",
}


def _numero_br_para_float(texto):
    """'1.234,56' -> 1234.56; '1,5' -> 1.5; '1.234' -> 1.234 (como antes)."""
    if "," in texto and "." in texto:
        texto = texto.replace(".", "").replace(",", ".")
    elif "," in texto:
        texto = texto.replace(",", ".")
    return float(texto)


def _avaliar_expressao(texto, label):
    """Calculadora dos campos Valor Frete/Peso: + - * / (x, ÷), parênteses
    e números em formato brasileiro. Parser próprio, SEM eval.
    Levanta ValueError com mensagem clara em expressão inválida/divisão por zero.
    """
    limpo = texto.replace("R$", " ").replace("r$", " ")
    limpo = re.sub(r"(?i)kg", " ", limpo)
    limpo = limpo.replace("×", "*").replace("÷", "/")
    limpo = re.sub(r"(?i)(?<=[0-9,)])\s*x\s*(?=[0-9(])", "*", limpo)
    limpo = limpo.replace(" ", "").replace("\t", "")
    if not limpo:
        return 0.0

    tokens = []
    i = 0
    while i < len(limpo):
        ch = limpo[i]
        if ch.isdigit() or ch in ".,":
            j = i
            while j < len(limpo) and (limpo[j].isdigit() or limpo[j] in ".,"):
                j += 1
            trecho = limpo[i:j]
            try:
                tokens.append(("num", _numero_br_para_float(trecho)))
            except ValueError as exc:
                raise ValueError(f"{label} inválido: '{texto.strip()}'.") from exc
            i = j
        elif ch in "+-*/()":
            tokens.append((ch, ch))
            i += 1
        else:
            raise ValueError(f"{label} inválido: '{texto.strip()}'.")

    pos = 0

    def olhar():
        return tokens[pos][0] if pos < len(tokens) else None

    def expressao():
        nonlocal pos
        valor = termo()
        while olhar() in ("+", "-"):
            op = tokens[pos][0]
            pos += 1
            outro = termo()
            valor = valor + outro if op == "+" else valor - outro
        return valor

    def termo():
        nonlocal pos
        valor = fator()
        while olhar() in ("*", "/"):
            op = tokens[pos][0]
            pos += 1
            outro = fator()
            if op == "*":
                valor *= outro
            else:
                if outro == 0:
                    raise ValueError(f"{label}: divisão por zero não é permitida.")
                valor /= outro
        return valor

    def fator():
        nonlocal pos
        tipo = olhar()
        if tipo == "+":
            pos += 1
            return fator()
        if tipo == "-":
            pos += 1
            return -fator()
        if tipo == "(":
            pos += 1
            valor = expressao()
            if olhar() != ")":
                raise ValueError(f"{label} inválido: '{texto.strip()}'.")
            pos += 1
            return valor
        if tipo == "num":
            valor = tokens[pos][1]
            pos += 1
            return valor
        raise ValueError(f"{label} inválido: '{texto.strip()}'.")

    resultado = expressao()
    if pos != len(tokens):
        raise ValueError(f"{label} inválido: '{texto.strip()}'.")
    return resultado


def _parse_br_number(raw, label, decimals=2):
    if raw is None or raw == "":
        return 0.0
    if isinstance(raw, bool):
        raise ValueError(f"{label} inválido.")
    if isinstance(raw, (int, float)):
        return round(float(raw), decimals)
    return round(_avaliar_expressao(str(raw), label), decimals)


def parse_currency(raw):
    valor = _parse_br_number(raw, "Valor do frete", decimals=2)
    if valor < 0:
        raise ValueError("Valor do frete não pode ser negativo.")
    return valor


def parse_weight(raw):
    peso = _parse_br_number(raw, "Peso", decimals=3)
    if peso < 0:
        raise ValueError("Peso não pode ser negativo.")
    return peso


def data_carregamento_padrao(hoje=None):
    """Data de Carregamento de um novo lançamento: hoje + 2 dias corridos;
    se cair sábado, vai para segunda (+2); se cair domingo, segunda (+1).
    Ex.: hoje 14/12 -> 16/12. Retorna ISO (aaaa-mm-dd). O frontend espelha
    esta regra em defaultDataCarregamentoIso()."""
    from datetime import date as _date

    base = hoje or _date.today()
    alvo = base + timedelta(days=2)
    if alvo.weekday() == 5:  # sábado
        alvo += timedelta(days=2)
    elif alvo.weekday() == 6:  # domingo
        alvo += timedelta(days=1)
    return alvo.isoformat()


def format_placa(raw):
    text = str(raw or "").strip().upper()
    if not text:
        return ""
    parts = text.split("/")
    formatted = []
    for part in parts[:2]:
        clean = re.sub(r"[^A-Z0-9]", "", part)[:7]
        if not clean:
            continue
        if len(clean) > 3:
            formatted.append(f"{clean[:3]}-{clean[3:]}")
        else:
            formatted.append(clean)
    return "/".join(formatted)


def normalize_date(raw, fallback=None):
    if not raw:
        return fallback or now_str()[:10]
    text = str(raw).strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", text):
        return text
    m = re.match(r"^(\d{2})/(\d{2})/(\d{4})$", text)
    if m:
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    raise ValueError(f"Data inválida: {text}")


def create_app(test_config=None):
    app = Flask(__name__)
    app.secret_key = os.environ.get("CONTROLE_SECRET_KEY", "controle-carregamento-chave-local-2026")
    app.config["MAX_CONTENT_LENGTH"] = 200 * 1024 * 1024  # 200MB upload limit for DB restore
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
    # Sessão só do navegador aberto: fechar o navegador exige novo login.
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

    if test_config:
        app.config.update(test_config)

    db_path = app.config.get("DB_PATH")
    backup_dir = app.config.get("BACKUP_DIR")

    # Licença: exigida quando CONTROLE_LICENSE_REQUIRED=1 (o instalador
    # dos clientes define; no desenvolvimento fica desligada). Sem
    # licença válida há período de avaliação; vencida, o sistema
    # bloqueia e mostra o alerta de licença expirada.
    if "LICENSE_REQUIRED" not in app.config:
        app.config["LICENSE_REQUIRED"] = os.environ.get(
            "CONTROLE_LICENSE_REQUIRED", ""
        ).strip() in ("1", "true", "sim")
    license_path = app.config.get("LICENSE_PATH") or licenca_mod.caminho_padrao(db_path)

    def licenca_status():
        return licenca_mod.status(
            license_path,
            exigida=app.config["LICENSE_REQUIRED"],
            chave_publica_hex=app.config.get("LICENSE_PUBLIC_KEY_HEX"),
            servidor_url=app.config.get("LICENSE_SERVER_URL"),
        )

    init_db(db_path)

    scheduler = BackupScheduler(db_path=db_path, backup_dir=backup_dir, check_interval_seconds=30)
    app.scheduler = scheduler

    def db_conn():
        return get_connection(db_path)

    def current_user():
        uid = session.get("user_id")
        if not uid:
            return None
        conn = db_conn()
        try:
            row = conn.execute(
                "SELECT id, username, nome, role, ativo FROM usuarios WHERE id = ?",
                (uid,),
            ).fetchone()
            if not row or not row["ativo"]:
                session.clear()
                return None
            return dict(row)
        finally:
            conn.close()

    def login_required(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = current_user()
            if not user:
                if request.path.startswith("/api/"):
                    return jsonify({"error": "Sessão expirada ou não autenticada."}), 401
                return redirect(url_for("login"))
            return fn(user, *args, **kwargs)

        return wrapper

    def roles_required(*allowed_roles):
        def decorator(fn):
            @wraps(fn)
            def wrapper(*args, **kwargs):
                user = current_user()
                if not user:
                    return jsonify({"error": "Sessão expirada ou não autenticada."}), 401
                if user["role"] not in allowed_roles:
                    return jsonify({"error": "Acesso negado para o seu perfil de usuário."}), 403
                return fn(user, *args, **kwargs)

            return wrapper

        return decorator

    # ---------------------- LICENÇA ----------------------
    _ROTAS_LIVRES_LICENCA = ("/static/", "/login", "/logout", "/licenca",
                             "/api/licenca/", "/api/atualizacao")

    @app.before_request
    def _bloqueio_licenca():
        if request.path.startswith(_ROTAS_LIVRES_LICENCA):
            return None
        st = licenca_status()
        if st["liberado"]:
            return None
        if request.path.startswith("/api/"):
            return jsonify({
                "error": st["alerta"] or "Licença expirada.",
                "codigo": "LICENCA_EXPIRADA",
            }), 403
        if current_user():
            return redirect(url_for("licenca_pagina"))
        return None

    @app.route("/licenca")
    @login_required
    def licenca_pagina(user):
        return render_template(
            "licenca.html",
            user=user,
            role_label=ROLE_LABELS.get(user["role"], user["role"]),
            licenca=licenca_status(),
            versao=APP_VERSION,
        )

    @app.route("/api/licenca/status", methods=["GET"])
    @login_required
    def api_licenca_status(user):
        return jsonify({**licenca_status(), "versao": APP_VERSION})

    @app.route("/api/licenca/ativar", methods=["POST"])
    @roles_required("admin")
    def api_licenca_ativar(user):
        data = request.get_json(silent=True) or {}
        dados, erro = licenca_mod.ativar(
            license_path,
            data.get("chave") or "",
            chave_publica_hex=app.config.get("LICENSE_PUBLIC_KEY_HEX"),
        )
        if erro:
            registrar_erro("Licença", f"Ativação recusada: {erro}", user=user)
            return jsonify({"error": erro}), 400
        conn = db_conn()
        try:
            log_action(
                conn, usuario_id=user["id"], usuario_nome=user["nome"],
                acao="LICENCA_ATIVADA", entidade="SISTEMA", registro_id=user["id"],
                detalhes=(f"Licença ativada: {dados.get('cliente')} / "
                          f"{dados.get('plano')} até {dados.get('valida_ate')}"),
                ip_origem=request.remote_addr,
            )
            conn.commit()
        finally:
            conn.close()
        return jsonify({
            "message": "Licença ativada com sucesso.",
            **licenca_status(),
        })

    @app.route("/api/licenca/vincular-cnpj", methods=["POST"])
    @roles_required("admin")
    def api_licenca_vincular_cnpj(user):
        """Vincula o CNPJ da empresa; a liberação vem do servidor do
        fornecedor (flag de pagamento), sem o cliente colar chave."""
        data = request.get_json(silent=True) or {}
        cnpj, erro = licenca_mod.vincular_cnpj(license_path, data.get("cnpj") or "")
        if erro:
            return jsonify({"error": erro}), 400
        conn = db_conn()
        try:
            log_action(
                conn, usuario_id=user["id"], usuario_nome=user["nome"],
                acao="LICENCA_CNPJ_VINCULADO", entidade="SISTEMA",
                registro_id=user["id"],
                detalhes=f"CNPJ vinculado para licença: {cnpj}",
                ip_origem=request.remote_addr,
            )
            conn.commit()
        finally:
            conn.close()
        st = licenca_status()
        if st["liberado"] and st["estado"] == "valida":
            mensagem = "CNPJ vinculado e licença liberada."
        elif st["estado"] == "teste":
            mensagem = ("CNPJ vinculado. Aguardando liberação do fornecedor; "
                        "enquanto isso vale o período de avaliação.")
        else:
            mensagem = "CNPJ vinculado. " + (st["alerta"] or "")
        return jsonify({"message": mensagem, **st})

    @app.route("/api/atualizacao", methods=["GET"])
    @roles_required("admin")
    def api_atualizacao(user):
        """Compara a versão instalada com a última release do GitHub."""
        repo = (app.config["GITHUB_REPO"] if "GITHUB_REPO" in app.config else GITHUB_REPO or "").strip()
        resultado = {"versao_atual": APP_VERSION, "repositorio": repo or None,
                     "atualizacao_disponivel": False, "versao_nova": None,
                     "download_url": None, "erro": None}
        if not repo:
            resultado["erro"] = ("Repositório de atualizações não configurado "
                                 "(CONTROLE_GITHUB_REPO).")
            return jsonify(resultado)
        try:
            req = urllib.request.Request(
                f"https://api.github.com/repos/{repo}/releases/latest",
                headers={"Accept": "application/vnd.github+json",
                         "User-Agent": "ControleCarregamento"},
            )
            with urllib.request.urlopen(req, timeout=6) as resp:
                release = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            resultado["erro"] = f"Não foi possível consultar o GitHub: {exc}"
            return jsonify(resultado)

        def _tupla(v):
            return tuple(int(x) for x in re.findall(r"\d+", v or "")[:3]) or (0,)

        tag = release.get("tag_name") or ""
        resultado["versao_nova"] = tag.lstrip("vV") or None
        if _tupla(tag) > _tupla(APP_VERSION):
            resultado["atualizacao_disponivel"] = True
            for asset in release.get("assets") or []:
                if (asset.get("name") or "").lower().endswith(".exe"):
                    resultado["download_url"] = asset.get("browser_download_url")
                    break
            if not resultado["download_url"]:
                resultado["download_url"] = release.get("html_url")
        return jsonify(resultado)

    # ---------------------- SINO DE ERROS ----------------------
    # Erros ficam gravados para sempre em notificacoes_erros; o sino só
    # exibe as últimas 24h. Admin vê todos; operador só os dele; básico
    # não tem acesso. O histórico completo é só do administrador.

    def registrar_erro(origem, mensagem, detalhes=None, user=None,
                       usuario_nome=None, conn=None):
        """Registra um erro no sino/histórico sem quebrar o fluxo principal."""
        g.erro_registrado = True
        try:
            if conn is not None:
                return _registrar_erro_db(
                    conn,
                    user["id"] if user else None,
                    usuario_nome or (user["nome"] if user else ""),
                    origem,
                    mensagem,
                    detalhes,
                )
            own = db_conn()
            try:
                novo_id = _registrar_erro_db(
                    own,
                    user["id"] if user else None,
                    usuario_nome or (user["nome"] if user else ""),
                    origem,
                    mensagem,
                    detalhes,
                )
                own.commit()
                return novo_id
            finally:
                own.close()
        except Exception:
            return None

    def _origem_erro_rota(path):
        if "importar-pasta" in path:
            return "Importação"
        if "/export/" in path:
            return "Relatórios"
        if path.startswith("/api/cargas"):
            return "Lançamento"
        if path.startswith("/api/tipos-veiculo"):
            return "Tipos de Veículos"
        if path.startswith("/api/users"):
            return "Usuários"
        if path.startswith("/api/backups"):
            return "Backup"
        if path.startswith("/api/logs"):
            return "Logs"
        if path.startswith("/api/change-password"):
            return "Senha"
        return "Sistema"

    @app.after_request
    def _registrar_erro_api(response):
        # Erros de API de usuário autenticado vão para o sino, sem duplicar
        # os já registrados explicitamente e sem registrar o próprio sino.
        try:
            if (
                response.status_code < 400
                or response.status_code == 401
                or not request.path.startswith("/api/")
                or request.path.startswith("/api/notificacoes")
                or getattr(g, "erro_registrado", False)
            ):
                return response
            user = current_user()
            if not user:
                return response
            mensagem = None
            if response.is_json:
                dados = response.get_json(silent=True) or {}
                mensagem = dados.get("error")
            registrar_erro(
                _origem_erro_rota(request.path),
                mensagem or f"Erro HTTP {response.status_code}.",
                detalhes=f"{request.method} {request.path} -> HTTP {response.status_code}",
                user=user,
            )
        except Exception:
            pass
        return response

    @app.route("/")
    @login_required
    def index(user):
        conn = db_conn()
        try:
            rows = conn.execute(
                "SELECT nome FROM tipos_veiculo WHERE ativo = 1 ORDER BY nome ASC"
            ).fetchall()
            active_types = [r["nome"] for r in rows] if rows else VEHICLE_TYPES
        finally:
            conn.close()

        return render_template(
            "index.html",
            user=user,
            role_label=ROLE_LABELS.get(user["role"], user["role"]),
            vehicle_types=active_types,
            licenca=licenca_status(),
            versao=APP_VERSION,
        )

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "GET":
            if current_user():
                return redirect(url_for("index"))
            return render_template("login.html", error=None)

        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""

        conn = db_conn()
        try:
            row = conn.execute(
                "SELECT * FROM usuarios WHERE username = ?",
                (username,),
            ).fetchone()
            if not row or not check_password_hash(row["password_hash"], password):
                registrar_erro(
                    "Login",
                    f"Tentativa de login inválida para o usuário '{username}'.",
                    detalhes=f"IP: {request.remote_addr or ''}",
                    user={"id": row["id"], "nome": username} if row else None,
                    usuario_nome=username,
                    conn=conn,
                )
                conn.commit()
                return render_template("login.html", error="Usuário ou senha inválidos."), 401
            if not row["ativo"]:
                registrar_erro(
                    "Login",
                    f"Usuário inativo tentou entrar: '{username}'.",
                    detalhes=f"IP: {request.remote_addr or ''}",
                    user={"id": row["id"], "nome": username},
                    usuario_nome=username,
                    conn=conn,
                )
                conn.commit()
                return render_template(
                    "login.html", error="Este usuário está inativo. Contate o administrador."
                ), 403

            ts = now_str()
            conn.execute("UPDATE usuarios SET ultimo_login = ? WHERE id = ?", (ts, row["id"]))
            log_action(
                conn,
                usuario_id=row["id"],
                usuario_nome=row["nome"],
                acao="LOGIN",
                entidade="SISTEMA",
                registro_id=row["id"],
                detalhes=f"Login efetuado ({row['username']} - {row['role']})",
                ip_origem=request.remote_addr,
            )
            conn.commit()

            st_licenca = licenca_status()
            if st_licenca["alerta"]:
                registrar_erro(
                    "Licença", st_licenca["alerta"],
                    user={"id": row["id"], "nome": row["nome"]},
                )

            session.clear()
            session.permanent = False
            session["user_id"] = row["id"]
            # entrou=1 marca esta aba como recém-autenticada; abrir o
            # sistema numa aba/janela nova cai na tela de login.
            return redirect(url_for("index", entrou=1))
        finally:
            conn.close()

    @app.route("/logout", methods=["GET", "POST"])
    def logout():
        user = current_user()
        if user:
            conn = db_conn()
            try:
                log_action(
                    conn,
                    usuario_id=user["id"],
                    usuario_nome=user["nome"],
                    acao="LOGOFF",
                    entidade="SISTEMA",
                    registro_id=user["id"],
                    detalhes=f"Logoff efetuado ({user['username']})",
                    ip_origem=request.remote_addr,
                )
                conn.commit()
            finally:
                conn.close()
        session.clear()
        return redirect(url_for("login"))

    @app.route("/api/me", methods=["GET"])
    @login_required
    def api_me(user):
        return jsonify({**user, "role_label": ROLE_LABELS.get(user["role"], user["role"])})

    @app.route("/api/change-password", methods=["POST"])
    @login_required
    def api_change_password(user):
        data = request.get_json(silent=True) or {}
        atual = data.get("senha_atual") or ""
        nova = data.get("nova_senha") or ""
        if len(nova) < 4:
            return jsonify({"error": "A nova senha deve ter pelo menos 4 caracteres."}), 400

        conn = db_conn()
        try:
            row = conn.execute("SELECT password_hash FROM usuarios WHERE id = ?", (user["id"],)).fetchone()
            if not row or not check_password_hash(row["password_hash"], atual):
                return jsonify({"error": "Senha atual incorreta."}), 400
            conn.execute(
                "UPDATE usuarios SET password_hash = ?, atualizado_em = ? WHERE id = ?",
                (generate_password_hash(nova), now_str(), user["id"]),
            )
            log_action(
                conn,
                usuario_id=user["id"],
                usuario_nome=user["nome"],
                acao="ALTERACAO_SENHA",
                entidade="USUARIO",
                registro_id=user["id"],
                detalhes="Usuário alterou a própria senha.",
                ip_origem=request.remote_addr,
            )
            conn.commit()
            return jsonify({"message": "Senha alterada com sucesso."})
        finally:
            conn.close()

    # ---------------------- CARGAS (LOADS) ----------------------

    def _validar_periodo(data_inicio, data_fim):
        """Valida o período de Data de Carregamento (De/Até, inclusive).
        Retorna (inicio_iso, fim_iso) com None onde não informado.
        Período invertido ou data inválida -> ValueError (HTTP 400)."""
        def _parse(valor, rotulo):
            if not valor:
                return None
            iso = normalize_date(str(valor).strip())
            try:
                datetime.strptime(iso, "%Y-%m-%d")
            except ValueError as exc:
                raise ValueError(f"Data {rotulo} do período inválida: {valor}.") from exc
            return iso

        inicio = _parse(data_inicio, "inicial (De)")
        fim = _parse(data_fim, "final (Até)")
        if inicio and fim and inicio > fim:
            raise ValueError(
                "Período inválido: a data inicial (De) é maior que a data final (Até)."
            )
        return inicio, fim

    def _query_cargas(conn, status_filter, search_q, sort_by="data_carregamento", sort_dir="asc",
                      data_inicio=None, data_fim=None):
        clauses = []
        params = []

        inicio, fim = _validar_periodo(data_inicio, data_fim)
        if inicio:
            clauses.append("data_carregamento >= ?")
            params.append(inicio)
        if fim:
            clauses.append("data_carregamento <= ?")
            params.append(fim)

        if status_filter == "carregar":
            clauses.append("carregado = 0")
        elif status_filter == "carregados":
            clauses.append("carregado = 1")

        if search_q:
            m_full_date = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", search_q)
            m_month_year = re.match(r"^(\d{1,2})/(\d{4})$", search_q)
            m_year = re.match(r"^(19|20)\d{2}$", search_q)

            if m_full_date:
                day, month, year = int(m_full_date.group(1)), int(m_full_date.group(2)), int(m_full_date.group(3))
                clauses.append("data_carregamento = ?")
                params.append(f"{year:04d}-{month:02d}-{day:02d}")
            elif m_month_year:
                month, year = int(m_month_year.group(1)), int(m_month_year.group(2))
                clauses.append("data_carregamento LIKE ?")
                params.append(f"{year:04d}-{month:02d}-%")
            elif m_year:
                clauses.append("data_carregamento LIKE ?")
                params.append(f"{search_q}-%")
            else:
                like = f"%{search_q}%"
                clauses.append(
                    """(
                        CAST(id AS TEXT) LIKE ?
                        OR (substr(data_carregamento, 9, 2) || '/' || substr(data_carregamento, 6, 2) || '/' || substr(data_carregamento, 1, 4)) LIKE ?
                        OR data_carregamento LIKE ?
                        OR placa_veiculo LIKE ?
                        OR motorista LIKE ?
                        OR tipo_veiculo LIKE ?
                        OR descricao LIKE ?
                        OR cidade LIKE ?
                        OR CAST(peso AS TEXT) LIKE ?
                        OR observacao LIKE ?
                    )"""
                )
                params.extend([like] * 10)

        allowed_cols = {
            "id": "id",
            "data_carregamento": "data_carregamento",
            "placa_veiculo": "placa_veiculo",
            "motorista": "motorista",
            "tipo_veiculo": "tipo_veiculo",
            "descricao": "descricao",
            "cidade": "cidade",
            "data_lancamento": "data_lancamento",
            "valor_frete": "valor_frete",
            "peso": "peso",
            "carregado": "carregado",
            "romaneio_entregue": "romaneio_entregue",
        }
        col = allowed_cols.get(sort_by, "data_carregamento")
        direction = "DESC" if str(sort_dir).lower() == "desc" else "ASC"

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM cargas {where_sql} ORDER BY {col} {direction}, id ASC"
        return conn.execute(sql, params).fetchall()

    @app.route("/api/cargas", methods=["GET"])
    @login_required
    def list_cargas(user):
        status_filter = (request.args.get("status") or "carregar").lower()
        search_q = (request.args.get("q") or "").strip()
        sort_by = request.args.get("sort_by") or "data_carregamento"
        sort_dir = request.args.get("sort_dir") or "asc"
        data_inicio = request.args.get("data_inicio") or None
        data_fim = request.args.get("data_fim") or None

        conn = db_conn()
        try:
            try:
                rows = _query_cargas(conn, status_filter, search_q, sort_by, sort_dir,
                                     data_inicio=data_inicio, data_fim=data_fim)
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400
            items = [dict(r) for r in rows]
            total_frete = round(sum(float(r["valor_frete"] or 0.0) for r in items), 2)
            total_peso = round(sum(float(r["peso"] or 0.0) for r in items), 3)
            return jsonify(
                {
                    "items": items,
                    "total_cargas": len(items),
                    "total_frete": total_frete,
                    "total_peso": total_peso,
                }
            )
        finally:
            conn.close()

    def _validate_carga_payload(data, old_dict=None):
        raw_dt_carreg = data.get("data_carregamento")
        raw_dt_lanc = data.get("data_lancamento")
        if not raw_dt_carreg and old_dict:
            raw_dt_carreg = old_dict.get("data_carregamento")
        if not raw_dt_lanc and old_dict:
            raw_dt_lanc = old_dict.get("data_lancamento")

        if not raw_dt_carreg:
            raise ValueError("Data de Carregamento é obrigatória.")
        if not raw_dt_lanc:
            raise ValueError("Data de Lançamento é obrigatória.")

        data_carregamento = normalize_date(raw_dt_carreg)
        data_lancamento = normalize_date(raw_dt_lanc)
        valor_frete = parse_currency(data.get("valor_frete"))
        raw_peso = data.get("peso")
        if raw_peso is None and old_dict:
            raw_peso = old_dict.get("peso")
        peso = parse_weight(raw_peso)

        placa = format_placa(data.get("placa_veiculo"))
        motorista = (data.get("motorista") or "").strip().upper()
        tipo_veiculo = (data.get("tipo_veiculo") or "").strip().upper()
        descricao = (data.get("descricao") or "").strip().upper()
        cidade = (data.get("cidade") or "").strip().upper()
        observacao = (data.get("observacao") or "").strip().upper()
        carregado = 1 if data.get("carregado") else 0

        missing = []
        # Placa do Veículo NÃO é obrigatória (preenchida, continua formatada).
        if not tipo_veiculo:
            missing.append("Tipo de Veículo")
        if not descricao:
            missing.append("Descrição")
        if not cidade:
            missing.append("Cidade")
        # Peso é obrigatório; Valor Frete NÃO é (pode ficar zerado).
        if peso <= 0:
            missing.append("Peso (maior que zero)")
        if valor_frete < 0:
            raise ValueError("Valor do frete inválido.")
        if missing:
            raise ValueError(f"Preencha os campos obrigatórios: {', '.join(missing)}.")

        return {
            "data_carregamento": data_carregamento,
            "data_lancamento": data_lancamento,
            "valor_frete": valor_frete,
            "peso": peso,
            "placa_veiculo": placa,
            "motorista": motorista,
            "tipo_veiculo": tipo_veiculo,
            "descricao": descricao,
            "cidade": cidade,
            "observacao": observacao,
            "carregado": carregado,
        }

    @app.route("/api/cargas", methods=["POST"])
    @roles_required("admin", "operador")
    def create_carga(user):
        data = request.get_json(silent=True) or {}
        try:
            fields = _validate_carga_payload(data)
        except ValueError as exc:
            registrar_erro("Lançamento", str(exc), user=user)
            return jsonify({"error": str(exc)}), 400

        ts = now_str()
        carregado_em = ts if fields["carregado"] else None

        conn = db_conn()
        try:
            cur = conn.execute(
                """
                INSERT INTO cargas (
                    data_carregamento, placa_veiculo, motorista, tipo_veiculo,
                    descricao, cidade, data_lancamento, valor_frete, peso, observacao,
                    carregado, carregado_em, criado_por, criado_em, atualizado_por, atualizado_em
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    fields["data_carregamento"],
                    fields["placa_veiculo"],
                    fields["motorista"],
                    fields["tipo_veiculo"],
                    fields["descricao"],
                    fields["cidade"],
                    fields["data_lancamento"],
                    fields["valor_frete"],
                    fields["peso"],
                    fields["observacao"],
                    fields["carregado"],
                    carregado_em,
                    user["nome"],
                    ts,
                    user["nome"],
                    ts,
                ),
            )
            new_id = cur.lastrowid
            new_row = dict(conn.execute("SELECT * FROM cargas WHERE id = ?", (new_id,)).fetchone())
            log_action(
                conn,
                usuario_id=user["id"],
                usuario_nome=user["nome"],
                acao="INCLUSAO",
                entidade="CARGA",
                registro_id=new_id,
                detalhes=new_row,
                ip_origem=request.remote_addr,
            )
            conn.commit()
            return jsonify({"item": new_row, "message": f"Carga #{new_id} registrada com sucesso."}), 201
        finally:
            conn.close()

    @app.route("/api/cargas/<int:carga_id>", methods=["PUT"])
    @roles_required("admin", "operador")
    def update_carga(user, carga_id):
        data = request.get_json(silent=True) or {}
        conn = db_conn()
        try:
            old_row = conn.execute("SELECT * FROM cargas WHERE id = ?", (carga_id,)).fetchone()
            if not old_row:
                return jsonify({"error": "Carga não encontrada."}), 404
            old_dict = dict(old_row)

            try:
                fields = _validate_carga_payload(data, old_dict=old_dict)
            except ValueError as exc:
                registrar_erro(
                    "Lançamento", str(exc),
                    detalhes=f"Alteração da carga #{carga_id}", user=user,
                )
                return jsonify({"error": str(exc)}), 400

            ts = now_str()
            carregado_em = old_dict["carregado_em"]
            if fields["carregado"] and not old_dict["carregado"]:
                carregado_em = ts
            elif not fields["carregado"]:
                carregado_em = None

            conn.execute(
                """
                UPDATE cargas SET
                    data_carregamento = ?, placa_veiculo = ?, motorista = ?, tipo_veiculo = ?,
                    descricao = ?, cidade = ?, data_lancamento = ?, valor_frete = ?, peso = ?,
                    observacao = ?, carregado = ?, carregado_em = ?,
                    atualizado_por = ?, atualizado_em = ?
                WHERE id = ?
                """,
                (
                    fields["data_carregamento"],
                    fields["placa_veiculo"],
                    fields["motorista"],
                    fields["tipo_veiculo"],
                    fields["descricao"],
                    fields["cidade"],
                    fields["data_lancamento"],
                    fields["valor_frete"],
                    fields["peso"],
                    fields["observacao"],
                    fields["carregado"],
                    carregado_em,
                    user["nome"],
                    ts,
                    carga_id,
                ),
            )
            new_dict = dict(conn.execute("SELECT * FROM cargas WHERE id = ?", (carga_id,)).fetchone())
            acao = "ALTERACAO"
            if old_dict["carregado"] != fields["carregado"]:
                acao = "CARREGADO" if fields["carregado"] else "REABERTO"

            log_action(
                conn,
                usuario_id=user["id"],
                usuario_nome=user["nome"],
                acao=acao,
                entidade="CARGA",
                registro_id=carga_id,
                detalhes={"antes": old_dict, "depois": new_dict},
                ip_origem=request.remote_addr,
            )
            conn.commit()
            return jsonify({"item": new_dict, "message": f"Carga #{carga_id} atualizada com sucesso."})
        finally:
            conn.close()

    @app.route("/api/cargas/<int:carga_id>/carregado", methods=["PATCH"])
    @roles_required("admin", "operador")
    def toggle_carregado(user, carga_id):
        data = request.get_json(silent=True) or {}
        conn = db_conn()
        try:
            old_row = conn.execute("SELECT * FROM cargas WHERE id = ?", (carga_id,)).fetchone()
            if not old_row:
                return jsonify({"error": "Carga não encontrada."}), 404

            novo_status = 1 if data.get("carregado", not bool(old_row["carregado"])) else 0
            ts = now_str()
            carregado_em = ts if novo_status else None

            conn.execute(
                """
                UPDATE cargas SET carregado = ?, carregado_em = ?, atualizado_por = ?, atualizado_em = ?
                WHERE id = ?
                """,
                (novo_status, carregado_em, user["nome"], ts, carga_id),
            )
            new_row = dict(conn.execute("SELECT * FROM cargas WHERE id = ?", (carga_id,)).fetchone())
            log_action(
                conn,
                usuario_id=user["id"],
                usuario_nome=user["nome"],
                acao="CARREGADO" if novo_status else "REABERTO",
                entidade="CARGA",
                registro_id=carga_id,
                detalhes={
                    "placa": new_row["placa_veiculo"],
                    "motorista": new_row["motorista"],
                    "descricao": new_row["descricao"],
                    "carregado": bool(novo_status),
                },
                ip_origem=request.remote_addr,
            )
            conn.commit()
            msg = (
                f"Carga #{carga_id} marcada como Carregada e arquivada."
                if novo_status
                else f"Carga #{carga_id} retornada para lista A Carregar."
            )
            return jsonify({"item": new_row, "message": msg})
        finally:
            conn.close()

    @app.route("/api/cargas/<int:carga_id>/romaneio", methods=["PATCH"])
    @roles_required("admin", "operador")
    def toggle_romaneio(user, carga_id):
        """Flag R/E: romaneio entregue para carregamento (coluna da listagem)."""
        data = request.get_json(silent=True) or {}
        conn = db_conn()
        try:
            old_row = conn.execute("SELECT * FROM cargas WHERE id = ?", (carga_id,)).fetchone()
            if not old_row:
                return jsonify({"error": "Carga não encontrada."}), 404

            novo = 1 if data.get(
                "romaneio_entregue", not bool(old_row["romaneio_entregue"])
            ) else 0
            ts = now_str()
            conn.execute(
                """
                UPDATE cargas SET romaneio_entregue = ?, atualizado_por = ?, atualizado_em = ?
                WHERE id = ?
                """,
                (novo, user["nome"], ts, carga_id),
            )
            new_row = dict(conn.execute("SELECT * FROM cargas WHERE id = ?", (carga_id,)).fetchone())
            log_action(
                conn,
                usuario_id=user["id"],
                usuario_nome=user["nome"],
                acao="ROMANEIO_ENTREGUE" if novo else "ROMANEIO_DESMARCADO",
                entidade="CARGA",
                registro_id=carga_id,
                detalhes={
                    "placa": new_row["placa_veiculo"],
                    "motorista": new_row["motorista"],
                    "descricao": new_row["descricao"],
                    "romaneio_entregue": bool(novo),
                },
                ip_origem=request.remote_addr,
            )
            conn.commit()
            msg = (
                "Romaneio entregue para carregamento."
                if novo
                else f"Romaneio da carga #{carga_id} desmarcado."
            )
            return jsonify({"item": new_row, "message": msg})
        finally:
            conn.close()

    @app.route("/api/cargas/carregado-lote", methods=["PATCH"])
    @roles_required("admin", "operador")
    def toggle_carregado_lote(user):
        data = request.get_json(silent=True) or {}
        raw_ids = data.get("ids") or []
        try:
            ids = sorted({int(x) for x in raw_ids})
        except (TypeError, ValueError):
            return jsonify({"error": "Lista de códigos inválida."}), 400
        if not ids:
            return jsonify({"error": "Selecione pelo menos uma carga."}), 400
        if "carregado" not in data:
            return jsonify({"error": "Informe o novo status de carregamento."}), 400

        novo_status = 1 if data.get("carregado") else 0
        ts = now_str()
        carregado_em = ts if novo_status else None
        placeholders = ",".join("?" for _ in ids)

        conn = db_conn()
        try:
            rows = conn.execute(
                f"SELECT * FROM cargas WHERE id IN ({placeholders})",
                ids,
            ).fetchall()
            if not rows:
                return jsonify({"error": "Nenhuma carga encontrada."}), 404

            conn.execute(
                f"""
                UPDATE cargas
                SET carregado = ?, carregado_em = ?, atualizado_por = ?, atualizado_em = ?
                WHERE id IN ({placeholders})
                """,
                [novo_status, carregado_em, user["nome"], ts, *ids],
            )
            for row in rows:
                log_action(
                    conn,
                    usuario_id=user["id"],
                    usuario_nome=user["nome"],
                    acao="CARREGADO" if novo_status else "REABERTO",
                    entidade="CARGA",
                    registro_id=row["id"],
                    detalhes={
                        "lote": True,
                        "placa": row["placa_veiculo"],
                        "motorista": row["motorista"],
                        "descricao": row["descricao"],
                        "carregado": bool(novo_status),
                    },
                    ip_origem=request.remote_addr,
                )
            conn.commit()
            label = "Carregadas" if novo_status else "Não Carregadas"
            return jsonify(
                {
                    "updated_count": len(rows),
                    "message": f"{len(rows)} carga(s) marcada(s) como {label}.",
                }
            )
        finally:
            conn.close()

    @app.route("/api/cargas/<int:carga_id>", methods=["DELETE"])
    @roles_required("admin", "operador")
    def delete_carga(user, carga_id):
        motivo = ""
        if request.is_json:
            body = request.get_json(silent=True) or {}
            motivo = (body.get("motivo") or "").strip().upper()

        conn = db_conn()
        try:
            row = conn.execute("SELECT * FROM cargas WHERE id = ?", (carga_id,)).fetchone()
            if not row:
                return jsonify({"error": "Carga não encontrada."}), 404
            snapshot = dict(row)

            conn.execute("DELETE FROM cargas WHERE id = ?", (carga_id,))
            log_action(
                conn,
                usuario_id=user["id"],
                usuario_nome=user["nome"],
                acao="EXCLUSAO",
                entidade="CARGA",
                registro_id=carga_id,
                detalhes={
                    "motivo": motivo or "Exclusão solicitada pelo usuário",
                    "registro_excluido": snapshot,
                },
                ip_origem=request.remote_addr,
            )
            conn.commit()
            return jsonify({"message": f"Carga #{carga_id} excluída e registrada nos logs."})
        finally:
            conn.close()


    @app.route("/api/cargas/importar-pasta", methods=["POST"])
    @roles_required("admin", "operador")
    def importar_pasta(user):
        """Lê os XLSX de uma pasta: descrição = nome da pasta,
        cidade = célula B6, peso = célula D39 e valor do frete = célula U42
        de cada arquivo."""
        pasta = (request.form.get("pasta") or "").strip()
        uploads = request.files.getlist("arquivos")

        xlsx_files = []
        for upload in uploads:
            rel_path = (upload.filename or "").replace("\\", "/")
            base = rel_path.rsplit("/", 1)[-1]
            if not base.lower().endswith(".xlsx") or base.startswith("~$"):
                continue
            xlsx_files.append((rel_path.lower(), rel_path, base, upload))
        xlsx_files.sort(key=lambda item: item[0])

        if not xlsx_files:
            return jsonify(
                {"error": "Nenhum arquivo XLSX foi encontrado na pasta selecionada."}
            ), 400

        if not pasta:
            pasta = xlsx_files[0][1].split("/")[0]

        cidades = []
        cidades_vistas = set()
        peso_total = 0.0
        frete_total = 0.0
        arquivos_lidos = 0
        arquivos_com_peso = 0
        arquivos_com_frete = 0
        avisos = []

        for _sort_key, _rel_path, base, upload in xlsx_files:
            try:
                workbook = load_workbook(
                    io.BytesIO(upload.read()), data_only=True, read_only=True
                )
            except Exception:
                avisos.append(f"{base}: não foi possível ler o arquivo XLSX.")
                continue
            try:
                sheet = workbook.worksheets[0]
                cidade_raw = sheet["B6"].value
                peso_raw = sheet["D39"].value
                frete_raw = sheet["U42"].value
            except Exception:
                avisos.append(f"{base}: não foi possível ler as células B6/D39/U42.")
                continue
            finally:
                workbook.close()

            arquivos_lidos += 1

            cidade = str(cidade_raw or "").strip().upper()
            if not cidade:
                avisos.append(f"{base}: cidade não encontrada na célula B6.")
            elif cidade not in cidades_vistas:
                cidades_vistas.add(cidade)
                cidades.append(cidade)

            if peso_raw is None or (isinstance(peso_raw, str) and not peso_raw.strip()):
                avisos.append(f"{base}: peso não encontrado na célula D39.")
            else:
                try:
                    peso_total += parse_weight(peso_raw)
                    arquivos_com_peso += 1
                except ValueError:
                    avisos.append(f"{base}: peso inválido na célula D39 ({peso_raw!r}).")

            if frete_raw is None or (isinstance(frete_raw, str) and not frete_raw.strip()):
                avisos.append(f"{base}: valor do frete não encontrado na célula U42.")
            else:
                try:
                    frete = parse_currency(frete_raw)
                    if frete < 0:
                        raise ValueError("Valor do frete inválido.")
                    frete_total += frete
                    arquivos_com_frete += 1
                except ValueError:
                    avisos.append(
                        f"{base}: valor do frete inválido na célula U42 ({frete_raw!r})."
                    )

        if arquivos_lidos == 0:
            for aviso in avisos:
                registrar_erro(
                    "Importação", aviso,
                    detalhes=f"Pasta: {pasta}", user=user,
                )
            if not avisos:
                registrar_erro(
                    "Importação",
                    "Nenhum arquivo XLSX válido pôde ser lido na pasta.",
                    detalhes=f"Pasta: {pasta}", user=user,
                )
            return jsonify(
                {
                    "error": "Nenhum arquivo XLSX válido pôde ser lido na pasta.",
                    "avisos": avisos,
                }
            ), 400

        resultado = {
            "descricao": pasta.strip().upper(),
            "cidade": " - ".join(cidades),
            "cidades": cidades,
            "peso": round(peso_total, 3),
            "valor_frete": round(frete_total, 2),
            "arquivos": arquivos_lidos,
            "arquivos_com_peso": arquivos_com_peso,
            "arquivos_com_frete": arquivos_com_frete,
            "avisos": avisos,
        }

        conn = db_conn()
        try:
            log_action(
                conn,
                usuario_id=user["id"],
                usuario_nome=user["nome"],
                acao="IMPORTACAO_PASTA",
                entidade="CARGA",
                registro_id=None,
                detalhes=resultado,
                ip_origem=request.remote_addr,
            )
            for aviso in avisos:
                registrar_erro(
                    "Importação", aviso,
                    detalhes=f"Pasta: {pasta}", user=user, conn=conn,
                )
            conn.commit()
        finally:
            conn.close()

        return jsonify(resultado)

    # ---------------------- EXPORTS ----------------------

    def _export_params():
        status_filter = (request.args.get("status") or "carregar").lower()
        search_q = (request.args.get("q") or "").strip()
        sort_by = request.args.get("sort_by") or "data_carregamento"
        sort_dir = request.args.get("sort_dir") or "asc"
        tipo = (request.args.get("tipo") or "completo").strip().lower()
        if tipo not in ("completo", "expedicao"):
            tipo = "completo"
        data_inicio = request.args.get("data_inicio") or None
        data_fim = request.args.get("data_fim") or None
        return status_filter, search_q, sort_by, sort_dir, tipo, data_inicio, data_fim

    @app.route("/api/cargas/export/excel", methods=["GET"])
    @login_required
    def export_excel(user):
        status_filter, search_q, sort_by, sort_dir, tipo, data_inicio, data_fim = _export_params()
        labels = {"carregar": "A Carregar", "carregados": "Carregados", "todos": "Todos"}

        conn = db_conn()
        try:
            try:
                rows = _query_cargas(conn, status_filter, search_q, sort_by, sort_dir,
                                     data_inicio=data_inicio, data_fim=data_fim)
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400
            xlsx_bytes = generate_excel_bytes(
                rows,
                filter_label=labels.get(status_filter, "A Carregar"),
                search_term=search_q,
                report_type=tipo,
            )
        finally:
            conn.close()

        if tipo == "expedicao":
            filename = f"relatorio_expedicao_{status_filter}_{now_str()[:10]}.xlsx"
        else:
            filename = f"carregamentos_{status_filter}_{now_str()[:10]}.xlsx"
        return Response(
            xlsx_bytes,
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.route("/api/cargas/export/pdf", methods=["GET"])
    @login_required
    def export_pdf(user):
        status_filter, search_q, sort_by, sort_dir, tipo, data_inicio, data_fim = _export_params()
        labels = {"carregar": "A Carregar", "carregados": "Carregados", "todos": "Todos"}

        conn = db_conn()
        try:
            try:
                rows = _query_cargas(conn, status_filter, search_q, sort_by, sort_dir,
                                     data_inicio=data_inicio, data_fim=data_fim)
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400
            pdf_bytes = generate_pdf_bytes(
                rows,
                filter_label=labels.get(status_filter, "A Carregar"),
                search_term=search_q,
                usuario_nome=user["nome"],
                report_type=tipo,
            )
        finally:
            conn.close()

        if tipo == "expedicao":
            filename = f"relatorio_expedicao_{status_filter}_{now_str()[:10]}.pdf"
        else:
            filename = f"relatorio_carregamento_{status_filter}_{now_str()[:10]}.pdf"
        return Response(
            pdf_bytes,
            mimetype="application/pdf",
            headers={"Content-Disposition": f'inline; filename="{filename}"'},
        )

    # ---------------------- TIPOS DE VEICULO (ADMIN & OPERADOR) ----------------------

    @app.route("/api/tipos-veiculo", methods=["GET"])
    @login_required
    def list_tipos_veiculo(user):
        only_active = request.args.get("ativos") == "1"
        conn = db_conn()
        try:
            sql = "SELECT * FROM tipos_veiculo"
            if only_active:
                sql += " WHERE ativo = 1"
            sql += " ORDER BY nome ASC"
            rows = conn.execute(sql).fetchall()
            return jsonify({"items": [dict(r) for r in rows]})
        finally:
            conn.close()

    @app.route("/api/tipos-veiculo", methods=["POST"])
    @roles_required("admin", "operador")
    def create_tipo_veiculo(user):
        data = request.get_json(silent=True) or {}
        nome = (data.get("nome") or "").strip().upper()
        ativo = 1 if data.get("ativo", True) else 0
        if not nome:
            return jsonify({"error": "Informe o nome do Tipo de Veículo."}), 400

        conn = db_conn()
        try:
            existing = conn.execute(
                "SELECT id FROM tipos_veiculo WHERE nome = ?", (nome,)
            ).fetchone()
            if existing:
                return jsonify({"error": f"O tipo '{nome}' já está cadastrado."}), 409

            ts = now_str()
            cur = conn.execute(
                """
                INSERT INTO tipos_veiculo (nome, ativo, criado_por, criado_em, atualizado_por, atualizado_em)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (nome, ativo, user["nome"], ts, user["nome"], ts),
            )
            tid = cur.lastrowid
            item = dict(conn.execute("SELECT * FROM tipos_veiculo WHERE id = ?", (tid,)).fetchone())
            log_action(
                conn,
                usuario_id=user["id"],
                usuario_nome=user["nome"],
                acao="TIPO_VEICULO_CRIADO",
                entidade="TIPO_VEICULO",
                registro_id=tid,
                detalhes=item,
                ip_origem=request.remote_addr,
            )
            conn.commit()
            return jsonify({"item": item, "message": f"Tipo de veículo '{nome}' incluído com sucesso."}), 201
        finally:
            conn.close()

    @app.route("/api/tipos-veiculo/<int:tipo_id>", methods=["PUT"])
    @roles_required("admin", "operador")
    def update_tipo_veiculo(user, tipo_id):
        data = request.get_json(silent=True) or {}
        nome = (data.get("nome") or "").strip().upper()
        ativo = 1 if data.get("ativo", True) else 0
        if not nome:
            return jsonify({"error": "Informe o nome do Tipo de Veículo."}), 400

        conn = db_conn()
        try:
            old = conn.execute("SELECT * FROM tipos_veiculo WHERE id = ?", (tipo_id,)).fetchone()
            if not old:
                return jsonify({"error": "Tipo de veículo não encontrado."}), 404

            dup = conn.execute(
                "SELECT id FROM tipos_veiculo WHERE nome = ? AND id != ?", (nome, tipo_id)
            ).fetchone()
            if dup:
                return jsonify({"error": f"Já existe outro tipo cadastrado como '{nome}'."}), 409

            ts = now_str()
            conn.execute(
                """
                UPDATE tipos_veiculo
                SET nome = ?, ativo = ?, atualizado_por = ?, atualizado_em = ?
                WHERE id = ?
                """,
                (nome, ativo, user["nome"], ts, tipo_id),
            )
            updated = dict(conn.execute("SELECT * FROM tipos_veiculo WHERE id = ?", (tipo_id,)).fetchone())
            log_action(
                conn,
                usuario_id=user["id"],
                usuario_nome=user["nome"],
                acao="TIPO_VEICULO_ALTERADO",
                entidade="TIPO_VEICULO",
                registro_id=tipo_id,
                detalhes={"antes": dict(old), "depois": updated},
                ip_origem=request.remote_addr,
            )
            conn.commit()
            return jsonify({"item": updated, "message": f"Tipo de veículo '{nome}' atualizado."})
        finally:
            conn.close()

    # ---------------------- USERS (ADMIN ONLY) ----------------------

    @app.route("/api/users", methods=["GET"])
    @roles_required("admin")
    def list_users(user):
        conn = db_conn()
        try:
            rows = conn.execute(
                """
                SELECT id, username, nome, role, ativo, criado_em, atualizado_em, ultimo_login
                FROM usuarios
                ORDER BY id ASC
                """
            ).fetchall()
            return jsonify({"items": [dict(r) for r in rows]})
        finally:
            conn.close()

    @app.route("/api/users", methods=["POST"])
    @roles_required("admin")
    def create_user(user):
        data = request.get_json(silent=True) or {}
        username = (data.get("username") or "").strip().lower()
        nome = (data.get("nome") or "").strip().upper()
        password = data.get("password") or ""
        role = (data.get("role") or "basico").strip().lower()
        ativo = 1 if data.get("ativo", True) else 0

        if not username or not nome or len(password) < 4:
            return jsonify(
                {"error": "Informe usuário, nome e senha (mínimo 4 caracteres)."}
            ), 400
        if role not in ("admin", "operador", "basico"):
            return jsonify({"error": "Perfil inválido."}), 400

        conn = db_conn()
        try:
            existing = conn.execute(
                "SELECT id FROM usuarios WHERE username = ?", (username,)
            ).fetchone()
            if existing:
                return jsonify({"error": f"O usuário '{username}' já existe."}), 409

            ts = now_str()
            cur = conn.execute(
                """
                INSERT INTO usuarios (username, nome, password_hash, role, ativo, criado_em, atualizado_em)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (username, nome, generate_password_hash(password), role, ativo, ts, ts),
            )
            uid = cur.lastrowid
            log_action(
                conn,
                usuario_id=user["id"],
                usuario_nome=user["nome"],
                acao="USUARIO_CRIADO",
                entidade="USUARIO",
                registro_id=uid,
                detalhes={"username": username, "nome": nome, "role": role, "ativo": bool(ativo)},
                ip_origem=request.remote_addr,
            )
            conn.commit()
            created = dict(
                conn.execute(
                    "SELECT id, username, nome, role, ativo, criado_em, atualizado_em, ultimo_login FROM usuarios WHERE id = ?",
                    (uid,),
                ).fetchone()
            )
            return jsonify({"item": created, "message": f"Usuário '{username}' criado com sucesso."}), 201
        finally:
            conn.close()

    @app.route("/api/users/<int:target_id>", methods=["PUT"])
    @roles_required("admin")
    def update_user(user, target_id):
        data = request.get_json(silent=True) or {}
        nome = (data.get("nome") or "").strip().upper()
        role = (data.get("role") or "").strip().lower()
        ativo = 1 if data.get("ativo", True) else 0
        password = data.get("password") or ""

        if not nome:
            return jsonify({"error": "Nome é obrigatório."}), 400
        if role not in ("admin", "operador", "basico"):
            return jsonify({"error": "Perfil inválido."}), 400
        if password and len(password) < 4:
            return jsonify({"error": "A nova senha deve ter pelo menos 4 caracteres."}), 400

        conn = db_conn()
        try:
            old = conn.execute("SELECT * FROM usuarios WHERE id = ?", (target_id,)).fetchone()
            if not old:
                return jsonify({"error": "Usuário não encontrado."}), 404

            # Protect against disabling or demoting the last active admin
            if old["role"] == "admin" and old["ativo"] == 1 and (role != "admin" or ativo == 0):
                other_admins = conn.execute(
                    "SELECT COUNT(*) AS c FROM usuarios WHERE role = 'admin' AND ativo = 1 AND id != ?",
                    (target_id,),
                ).fetchone()["c"]
                if other_admins == 0:
                    return jsonify(
                        {"error": "Não é possível inativar ou rebaixar o único administrador ativo."}
                    ), 400

            ts = now_str()
            if password:
                conn.execute(
                    """
                    UPDATE usuarios SET nome = ?, role = ?, ativo = ?, password_hash = ?, atualizado_em = ?
                    WHERE id = ?
                    """,
                    (nome, role, ativo, generate_password_hash(password), ts, target_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE usuarios SET nome = ?, role = ?, ativo = ?, atualizado_em = ?
                    WHERE id = ?
                    """,
                    (nome, role, ativo, ts, target_id),
                )

            log_action(
                conn,
                usuario_id=user["id"],
                usuario_nome=user["nome"],
                acao="USUARIO_ALTERADO",
                entidade="USUARIO",
                registro_id=target_id,
                detalhes={
                    "username": old["username"],
                    "nome": nome,
                    "role": role,
                    "ativo": bool(ativo),
                    "senha_redefinida": bool(password),
                },
                ip_origem=request.remote_addr,
            )
            conn.commit()
            updated = dict(
                conn.execute(
                    "SELECT id, username, nome, role, ativo, criado_em, atualizado_em, ultimo_login FROM usuarios WHERE id = ?",
                    (target_id,),
                ).fetchone()
            )
            return jsonify({"item": updated, "message": f"Usuário '{old['username']}' atualizado."})
        finally:
            conn.close()

    # ---------------------- AUDIT LOGS (ADMIN ONLY) ----------------------

    @app.route("/api/logs", methods=["GET"])
    @roles_required("admin")
    def list_logs(user):
        acao = (request.args.get("acao") or "").strip().upper()
        q = (request.args.get("q") or "").strip()
        limit = min(int(request.args.get("limit") or 200), 1000)

        clauses = []
        params = []
        if acao:
            clauses.append("acao = ?")
            params.append(acao)
        if q:
            like = f"%{q}%"
            clauses.append("(usuario_nome LIKE ? OR detalhes LIKE ? OR registro_id LIKE ?)")
            params.extend([like, like, like])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        conn = db_conn()
        try:
            rows = conn.execute(
                f"SELECT * FROM audit_logs {where_sql} ORDER BY id DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
            return jsonify({"items": [dict(r) for r in rows]})
        finally:
            conn.close()

    # ---------------------- BACKUPS & RESTORE (ADMIN ONLY) ----------------------

    @app.route("/api/backups", methods=["GET"])
    @roles_required("admin")
    def list_backups(user):
        bdir = get_backup_dir(backup_dir)
        conn = db_conn()
        try:
            cfg = dict(conn.execute("SELECT * FROM backup_config WHERE id = 1").fetchone())
            hist = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM backup_historico ORDER BY id DESC LIMIT 100"
                ).fetchall()
            ]
            for item in hist:
                fpath = os.path.join(bdir, os.path.basename(item["arquivo"]))
                item["existe_disco"] = os.path.isfile(fpath)
            return jsonify({"config": cfg, "items": hist})
        finally:
            conn.close()

    @app.route("/api/backups/manual", methods=["POST"])
    @roles_required("admin")
    def trigger_manual_backup(user):
        data = request.get_json(silent=True) or {}
        obs = (data.get("observacao") or "Backup manual").strip()
        res = create_backup(
            tipo="MANUAL",
            criado_por=user["nome"],
            usuario_id=user["id"],
            observacao=obs,
            db_path=db_path,
            backup_dir=backup_dir,
            ip_origem=request.remote_addr,
        )
        return jsonify({"item": res, "message": f"Backup '{res['arquivo']}' criado com sucesso."}), 201

    @app.route("/api/backups/config", methods=["POST"])
    @roles_required("admin")
    def save_backup_config(user):
        data = request.get_json(silent=True) or {}
        ativo = 1 if data.get("ativo") else 0
        frequencia = (data.get("frequencia") or "diario").strip()
        horario = (data.get("horario") or "23:00").strip()
        try:
            intervalo_horas = max(1, int(data.get("intervalo_horas") or 24))
            retencao_max = max(1, min(100, int(data.get("retencao_max") or 15)))
        except (TypeError, ValueError):
            return jsonify({"error": "Valores numéricos inválidos."}), 400

        if frequencia not in ("diario", "semanal", "intervalo_horas"):
            return jsonify({"error": "Frequência inválida."}), 400
        if not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", horario):
            return jsonify({"error": "Horário inválido. Use formato HH:MM."}), 400

        conn = db_conn()
        try:
            conn.execute(
                """
                UPDATE backup_config
                SET ativo = ?, frequencia = ?, horario = ?, intervalo_horas = ?, retencao_max = ?, atualizado_em = ?
                WHERE id = 1
                """,
                (ativo, frequencia, horario, intervalo_horas, retencao_max, now_str()),
            )
            log_action(
                conn,
                usuario_id=user["id"],
                usuario_nome=user["nome"],
                acao="BACKUP_CONFIG",
                entidade="BACKUP",
                registro_id=1,
                detalhes={
                    "ativo": bool(ativo),
                    "frequencia": frequencia,
                    "horario": horario,
                    "intervalo_horas": intervalo_horas,
                    "retencao_max": retencao_max,
                },
                ip_origem=request.remote_addr,
            )
            conn.commit()
            cfg = dict(conn.execute("SELECT * FROM backup_config WHERE id = 1").fetchone())
            return jsonify({"config": cfg, "message": "Configuração de backup automático salva."})
        finally:
            conn.close()

    @app.route("/api/backups/<path:filename>/download", methods=["GET"])
    @roles_required("admin")
    def download_backup(user, filename):
        bdir = get_backup_dir(backup_dir)
        safe = os.path.basename(filename)
        fpath = os.path.join(bdir, safe)
        if not os.path.isfile(fpath):
            return jsonify({"error": "Arquivo de backup não encontrado."}), 404
        return send_file(fpath, as_attachment=True, download_name=safe)

    @app.route("/api/backups/restore", methods=["POST"])
    @roles_required("admin")
    def restore_existing_backup(user):
        data = request.get_json(silent=True) or {}
        filename = (data.get("arquivo") or "").strip()
        if not filename:
            return jsonify({"error": "Selecione um arquivo de backup para restaurar."}), 400
        try:
            res = restore_backup(
                filename=filename,
                usuario_id=user["id"],
                usuario_nome=user["nome"],
                db_path=db_path,
                backup_dir=backup_dir,
                ip_origem=request.remote_addr,
            )
            return jsonify(
                {
                    "result": res,
                    "message": f"Banco restaurado a partir de '{res['restaurado']}'. Backup de segurança '{res['backup_seguranca']}' gerado.",
                }
            )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

    @app.route("/api/backups/upload-restore", methods=["POST"])
    @roles_required("admin")
    def upload_and_restore_backup(user):
        if "file" not in request.files:
            return jsonify({"error": "Nenhum arquivo enviado."}), 400
        f = request.files["file"]
        if not f.filename:
            return jsonify({"error": "Arquivo inválido."}), 400

        bdir = get_backup_dir(backup_dir)
        safe_orig = secure_filename(f.filename) or "upload.db"
        stamp = now_str().replace(":", "").replace("-", "").replace(" ", "_")
        saved_name = f"upload_{stamp}_{safe_orig}"
        saved_path = os.path.join(bdir, saved_name)
        f.save(saved_path)

        try:
            verify_sqlite_file(saved_path)
            res = restore_backup(
                filename=saved_name,
                usuario_id=user["id"],
                usuario_nome=user["nome"],
                db_path=db_path,
                backup_dir=backup_dir,
                ip_origem=request.remote_addr,
            )
            return jsonify(
                {
                    "result": res,
                    "message": f"Backup enviado e restaurado com sucesso! Segurança: '{res['backup_seguranca']}'.",
                }
            )
        except ValueError as exc:
            if os.path.isfile(saved_path):
                os.remove(saved_path)
            return jsonify({"error": str(exc)}), 400

    # ---------------------- NOTIFICAÇÕES (SINO DE ERROS) ----------------------

    def _corte_24h():
        return (datetime.now() - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")

    def _escopo_notificacoes(user):
        # Admin vê os erros de todos; operador, só os dele.
        if user["role"] == "admin":
            return "", []
        return " AND n.usuario_id = ?", [user["id"]]

    def _contar_nao_lidas(conn, user):
        escopo_sql, escopo_params = _escopo_notificacoes(user)
        row = conn.execute(
            f"""
            SELECT COUNT(*) AS total
            FROM notificacoes_erros n
            LEFT JOIN notificacoes_leituras l
              ON l.notificacao_id = n.id AND l.usuario_id = ?
            WHERE n.criado_em >= ?{escopo_sql} AND l.notificacao_id IS NULL
            """,
            [user["id"], _corte_24h(), *escopo_params],
        ).fetchone()
        return row["total"]

    @app.route("/api/notificacoes", methods=["GET"])
    @roles_required("admin", "operador")
    def list_notificacoes(user):
        escopo_sql, escopo_params = _escopo_notificacoes(user)
        conn = db_conn()
        try:
            rows = conn.execute(
                f"""
                SELECT n.id, n.criado_em, n.usuario_id, n.usuario_nome,
                       n.origem, n.mensagem, n.detalhes,
                       CASE WHEN l.notificacao_id IS NULL THEN 0 ELSE 1 END AS lida
                FROM notificacoes_erros n
                LEFT JOIN notificacoes_leituras l
                  ON l.notificacao_id = n.id AND l.usuario_id = ?
                WHERE n.criado_em >= ?{escopo_sql}
                ORDER BY n.id DESC
                LIMIT 200
                """,
                [user["id"], _corte_24h(), *escopo_params],
            ).fetchall()
            items = []
            for r in rows:
                item = dict(r)
                item["lida"] = bool(item["lida"])
                items.append(item)
            return jsonify(
                {"items": items, "nao_lidas": _contar_nao_lidas(conn, user)}
            )
        finally:
            conn.close()

    @app.route("/api/notificacoes/marcar-lidas", methods=["POST"])
    @roles_required("admin", "operador")
    def marcar_notificacoes_lidas(user):
        data = request.get_json(silent=True) or {}
        raw_ids = data.get("ids")
        ids = None
        if raw_ids is not None:
            try:
                ids = sorted({int(x) for x in raw_ids})[:500]
            except (TypeError, ValueError):
                return jsonify({"error": "Lista de notificações inválida."}), 400
        escopo_sql, escopo_params = _escopo_notificacoes(user)
        ids_sql = ""
        ids_params = []
        if ids is not None:
            if not ids:
                conn = db_conn()
                try:
                    return jsonify({"nao_lidas": _contar_nao_lidas(conn, user)})
                finally:
                    conn.close()
            ids_sql = f" AND n.id IN ({','.join('?' for _ in ids)})"
            ids_params = ids
        conn = db_conn()
        try:
            conn.execute(
                f"""
                INSERT OR IGNORE INTO notificacoes_leituras
                    (notificacao_id, usuario_id, lida_em)
                SELECT n.id, ?, ?
                FROM notificacoes_erros n
                WHERE n.criado_em >= ?{escopo_sql}{ids_sql}
                """,
                [user["id"], now_str(), _corte_24h(), *escopo_params, *ids_params],
            )
            conn.commit()
            return jsonify({"nao_lidas": _contar_nao_lidas(conn, user)})
        finally:
            conn.close()

    @app.route("/api/notificacoes/erro", methods=["POST"])
    @roles_required("admin", "operador")
    def registrar_erro_frontend(user):
        data = request.get_json(silent=True) or {}
        origens_ok = {
            "Lançamento", "Importação", "Tipos de Veículos",
            "Relatórios", "Formulário", "Sistema",
        }
        origem = str(data.get("origem") or "").strip()
        if origem not in origens_ok:
            origem = "Sistema"
        mensagem = str(data.get("mensagem") or "").strip()[:500]
        detalhes = str(data.get("detalhes") or "").strip()[:500]
        if not mensagem:
            return jsonify({"error": "Informe a mensagem do erro."}), 400
        novo_id = registrar_erro(origem, mensagem, detalhes=detalhes, user=user)
        conn = db_conn()
        try:
            return jsonify(
                {"id": novo_id, "nao_lidas": _contar_nao_lidas(conn, user)}
            ), 201
        finally:
            conn.close()

    @app.route("/api/notificacoes/historico", methods=["GET"])
    @roles_required("admin")
    def historico_notificacoes(user):
        q = (request.args.get("q") or "").strip()
        try:
            limit = max(1, min(int(request.args.get("limit") or 500), 500))
        except (TypeError, ValueError):
            limit = 500
        clauses = []
        params = []
        if q:
            like = f"%{q}%"
            clauses.append(
                "(mensagem LIKE ? OR origem LIKE ? OR usuario_nome LIKE ?"
                " OR detalhes LIKE ?)"
            )
            params.extend([like, like, like, like])
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        conn = db_conn()
        try:
            rows = conn.execute(
                f"""
                SELECT id, criado_em, usuario_id, usuario_nome, origem,
                       mensagem, detalhes
                FROM notificacoes_erros
                {where_sql}
                ORDER BY id DESC
                LIMIT ?
                """,
                (*params, limit),
            ).fetchall()
            return jsonify({"items": [dict(r) for r in rows]})
        finally:
            conn.close()

    return app


if __name__ == "__main__":
    import webbrowser
    from waitress import serve

    port = int(os.environ.get("PORT", "3445"))
    host = os.environ.get("HOST", "0.0.0.0")
    application = create_app()
    application.scheduler.start()

    url = f"http://127.0.0.1:{port}"
    print(f"=== Controle de Carregamento iniciado em {url} ===")
    print("Login padrão: admin / admin123")
    if os.environ.get("NO_BROWSER") != "1":
        try:
            webbrowser.open(url)
        except Exception:
            pass
    serve(application, host=host, port=port, threads=8)
