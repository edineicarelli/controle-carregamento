import base64
import io
import json
import re
import zlib
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)

from app import create_app, data_carregamento_padrao, parse_currency, parse_weight
from backup_manager import is_scheduled_backup_due


def pdf_text(data):
    """Extrai o texto dos streams do PDF gerado pelo ReportLab (ASCII85 + Flate)."""
    parts = []
    for match in re.finditer(rb"stream\r?\n(.*?)endstream", data, re.S):
        raw = match.group(1).strip()
        try:
            parts.append(zlib.decompress(base64.a85decode(raw, adobe=True)))
        except Exception:
            continue
    return b"\n".join(parts).decode("latin-1", "ignore")


def pdf_page_size(data):
    """(largura, altura) em pontos da primeira página, via MediaBox."""
    match = re.search(
        rb"/MediaBox\s*\[\s*([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s*\]",
        data,
    )
    assert match, "MediaBox não encontrado no PDF"
    x0, y0, x1, y1 = (float(v) for v in match.groups())
    return x1 - x0, y1 - y0


class ControleCarregamentoTestCase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test.db")
        self.backup_dir = os.path.join(self.tmpdir.name, "backups")
        self.app = create_app(
            {
                "TESTING": True,
                "DB_PATH": self.db_path,
                "BACKUP_DIR": self.backup_dir,
            }
        )
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmpdir.cleanup()

    def login(self, username, password):
        return self.client.post(
            "/login",
            data={"username": username, "password": password},
            follow_redirects=False,
        )

    def test_default_admin_and_user_roles_lifecycle(self):
        # Sem login, abrir o sistema cai na tela de login
        res = self.client.get("/")
        self.assertEqual(res.status_code, 302)
        self.assertIn("/login", res.headers["Location"])

        # Default admin login
        res = self.login("admin", "admin123")
        self.assertEqual(res.status_code, 302)
        self.assertIn("entrou=1", res.headers["Location"])

        # Tela principal traz a trava de abertura (aba nova -> login)
        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        self.assertIn(b"cc_aberto", res.data)

        # Create operador and basico users
        res = self.client.post(
            "/api/users",
            json={
                "username": "op1",
                "nome": "Operador Um",
                "password": "op123",
                "role": "operador",
                "ativo": True,
            },
        )
        self.assertEqual(res.status_code, 201)

        res = self.client.post(
            "/api/users",
            json={
                "username": "leitor1",
                "nome": "Leitor Basico",
                "password": "leitor123",
                "role": "basico",
                "ativo": True,
            },
        )
        self.assertEqual(res.status_code, 201)
        basico_id = res.get_json()["item"]["id"]

        # Switch to basico: read-only enforcement
        self.client.get("/logout")
        res = self.login("leitor1", "leitor123")
        self.assertEqual(res.status_code, 302)

        self.assertEqual(self.client.get("/api/cargas").status_code, 200)
        self.assertEqual(
            self.client.post("/api/cargas", json={"descricao": "Teste"}).status_code,
            403,
        )
        self.assertEqual(self.client.get("/api/users").status_code, 403)
        self.assertEqual(self.client.get("/api/backups").status_code, 403)
        self.assertEqual(self.client.get("/api/logs").status_code, 403)

        # Switch to operador: CRUD + audit log on delete, but no admin routes
        self.client.get("/logout")
        self.assertEqual(self.login("op1", "op123").status_code, 302)
        self.assertEqual(self.client.get("/api/users").status_code, 403)

        res = self.client.post(
            "/api/cargas",
            json={
                "data_carregamento": "2026-12-16",
                "placa_veiculo": "ABC-1D23",
                "motorista": "JOAO",
                "tipo_veiculo": "C - Carreta",
                "descricao": "CARGA TESTE 1",
                "cidade": "SAO PAULO",
                "data_lancamento": "2026-12-16",
                "valor_frete": "10.530,00",
                "peso": 1000,
                "observacao": "Urgente",
                "carregado": False,
            },
        )
        self.assertEqual(res.status_code, 201)
        carga_id = res.get_json()["item"]["id"]
        self.assertEqual(res.get_json()["item"]["valor_frete"], 10530.0)

        # Appears in 'carregar' list
        res_carregar = self.client.get("/api/cargas?status=carregar").get_json()
        self.assertEqual(res_carregar["total_cargas"], 1)
        self.assertEqual(res_carregar["total_frete"], 10530.0)

        # Mark as carregado -> leaves 'carregar', moves to 'carregados'
        res_toggle = self.client.patch(
            f"/api/cargas/{carga_id}/carregado", json={"carregado": True}
        )
        self.assertEqual(res_toggle.status_code, 200)

        self.assertEqual(
            self.client.get("/api/cargas?status=carregar").get_json()["total_cargas"], 0
        )
        carregados = self.client.get("/api/cargas?status=carregados").get_json()
        self.assertEqual(carregados["total_cargas"], 1)
        self.assertEqual(carregados["items"][0]["id"], carga_id)

        # Delete load -> must leave log in audit_logs
        res_del = self.client.delete(
            f"/api/cargas/{carga_id}", json={"motivo": "Teste de exclusão"}
        )
        self.assertEqual(res_del.status_code, 200)
        self.assertEqual(
            self.client.get("/api/cargas?status=todos").get_json()["total_cargas"], 0
        )

        # Admin checks logs and inactivates basico user
        self.client.get("/logout")
        self.assertEqual(self.login("admin", "admin123").status_code, 302)

        logs = self.client.get("/api/logs?acao=EXCLUSAO").get_json()["items"]
        self.assertEqual(len(logs), 1)
        detalhes = json.loads(logs[0]["detalhes"])
        self.assertEqual(detalhes["motivo"], "TESTE DE EXCLUSÃO")
        self.assertEqual(detalhes["registro_excluido"]["placa_veiculo"], "ABC-1D23")

        # Inactivate basico user
        res_inact = self.client.put(
            f"/api/users/{basico_id}",
            json={"nome": "Leitor Basico", "role": "basico", "ativo": False},
        )
        self.assertEqual(res_inact.status_code, 200)

        self.client.get("/logout")
        res_blocked = self.login("leitor1", "leitor123")
        self.assertEqual(res_blocked.status_code, 403)

    def test_exports_excel_and_pdf(self):
        self.login("admin", "admin123")
        self.client.post(
            "/api/cargas",
            json={
                "data_carregamento": "2026-12-16",
                "placa_veiculo": "XYZ-9999",
                "motorista": "MARCELO",
                "tipo_veiculo": "T - Truck",
                "descricao": "ENTREGA SUL",
                "cidade": "CURITIBA",
                "data_lancamento": "2026-12-16",
                "valor_frete": 7500.50,
                "peso": 1000,
            },
        )

        xlsx_res = self.client.get("/api/cargas/export/excel?status=carregar")
        self.assertEqual(xlsx_res.status_code, 200)
        self.assertTrue(xlsx_res.data.startswith(b"PK"))  # XLSX is a zip archive

        pdf_res = self.client.get("/api/cargas/export/pdf?status=carregar")
        self.assertEqual(pdf_res.status_code, 200)
        self.assertTrue(pdf_res.data.startswith(b"%PDF"))

    def test_exports_completo_e_expedicao(self):
        from openpyxl import load_workbook

        self.login("admin", "admin123")
        self.client.post(
            "/api/cargas",
            json={
                "data_carregamento": "2026-12-16",
                "placa_veiculo": "XYZ-9999",
                "motorista": "MARCELO",
                "tipo_veiculo": "T - Truck",
                "descricao": (
                    "ERNANE-6 ENTREGAS-1126-904-925-971-1080-1126-37-200-201-"
                    "227-228-244-402-581-600-700-800-900-1000-FINALXYZ"
                ),
                "cidade": "CURITIBA - PINHAIS - COLOMBO",
                "data_lancamento": "2026-12-16",
                "valor_frete": 7500.50,
                "peso": 1000,
                "observacao": "OBS INTERNA",
            },
        )

        # PDF completo: mantém valores e totais
        pdf_completo = self.client.get(
            "/api/cargas/export/pdf?status=carregar&tipo=completo"
        )
        self.assertEqual(pdf_completo.status_code, 200)
        self.assertIn("relatorio_carregamento_", pdf_completo.headers["Content-Disposition"])
        texto = pdf_text(pdf_completo.data)
        largura, altura = pdf_page_size(pdf_completo.data)
        self.assertGreater(largura, altura)  # completo em paisagem
        self.assertIn("Valor Frete", texto)
        self.assertIn("Total Frete", texto)
        self.assertIn("7.500,50", texto)

        # PDF expedição: Lista de Carregamento Diário, sem frete/peso,
        # com código e observações e descrição longa completa
        pdf_exp = self.client.get(
            "/api/cargas/export/pdf?status=carregar&tipo=expedicao"
        )
        self.assertEqual(pdf_exp.status_code, 200)
        self.assertIn("relatorio_expedicao_", pdf_exp.headers["Content-Disposition"])
        texto = pdf_text(pdf_exp.data)
        largura, altura = pdf_page_size(pdf_exp.data)
        self.assertGreater(largura, altura)  # expedição em paisagem
        self.assertIn("LISTA DE CARREGAMENTO", texto)
        for campo in (
            "DATA",
            "PLACA DO",
            "MOTORISTA",
            "TIPO DE",
            "DESCRI",
            "CIDADES DE",
            "ENTREGA",
            "OBSERVA",
        ):
            self.assertIn(campo, texto)
        self.assertIn("CURITIBA", texto)
        self.assertIn("OBS INTERNA", texto)
        self.assertIn("1000-FINAL", texto)  # fim da descrição longa, sem corte
        self.assertIn("FINALXYZ", texto)
        self.assertIn("gina 1 de 1", texto)  # "Página" vem escapado no stream
        self.assertNotIn("Total de Cargas", texto)
        self.assertNotIn("Valor Frete", texto)
        self.assertNotIn("Total Frete", texto)
        self.assertNotIn("7.500,50", texto)

        # Excel expedição: cabeçalhos exatos e nenhum valor de frete
        xlsx_exp = self.client.get(
            "/api/cargas/export/excel?status=carregar&tipo=expedicao"
        )
        self.assertEqual(xlsx_exp.status_code, 200)
        self.assertIn("relatorio_expedicao_", xlsx_exp.headers["Content-Disposition"])
        ws = load_workbook(io.BytesIO(xlsx_exp.data)).active
        self.assertEqual(ws.page_setup.orientation, "landscape")
        self.assertEqual(ws["A1"].value, "LISTA DE CARREGAMENTO DIÁRIO")
        headers = [c.value for c in ws[3]]
        self.assertEqual(
            headers,
            [
                "CÓD.",
                "DATA",
                "PLACA DO VEÍCULO",
                "MOTORISTA",
                "TIPO DE VEÍC.",
                "DESCRIÇÃO DO PEDIDO",
                "CIDADES DE ENTREGA",
                "OBSERVAÇÕES",
            ],
        )
        valores = [c.value for row in ws.iter_rows() for c in row]
        self.assertNotIn(7500.50, valores)
        self.assertNotIn("Valor Frete", valores)
        self.assertNotIn("Total de Cargas", valores)
        self.assertIn("CURITIBA - PINHAIS - COLOMBO", valores)
        self.assertIn("OBS INTERNA", valores)
        descricao_cell = ws.cell(row=4, column=6)
        self.assertIn("FINALXYZ", descricao_cell.value)
        self.assertTrue(descricao_cell.alignment.wrap_text)
        self.assertGreater(ws.row_dimensions[4].height, 15)

        # Excel completo continua com Valor Frete
        xlsx_completo = self.client.get(
            "/api/cargas/export/excel?status=carregar&tipo=completo"
        )
        ws = load_workbook(io.BytesIO(xlsx_completo.data)).active
        self.assertEqual(ws.page_setup.orientation, "landscape")
        self.assertIn("Valor Frete", [c.value for c in ws[3]])

        # tipo inválido cai para completo
        pdf_invalido = self.client.get(
            "/api/cargas/export/pdf?status=carregar&tipo=xyz"
        )
        self.assertEqual(pdf_invalido.status_code, 200)
        self.assertIn("Valor Frete", pdf_text(pdf_invalido.data))

    def test_tipos_veiculo_crud_e_inativacao(self):
        self.login("admin", "admin123")

        # Tela traz botão, modal e handlers do cadastro de tipos
        index = self.client.get("/")
        self.assertEqual(index.status_code, 200)
        self.assertIn(b"btn-open-tipos", index.data)
        self.assertIn(b"modal-tipos", index.data)
        js = self.client.get("/static/js/app.js?v=7")
        self.assertEqual(js.status_code, 200)
        self.assertIn(b"btn-open-tipos", js.data)
        self.assertIn(b"/api/tipos-veiculo", js.data)
        # Sair de Observações salva automaticamente e inicia novo lançamento
        self.assertIn(b'fObservacao.addEventListener("blur"', js.data)
        self.assertIn(b"async function salvarCarga()", js.data)

        # Incluir novo tipo (nome é gravado em maiúsculas)
        res = self.client.post(
            "/api/tipos-veiculo", json={"nome": "r - rodotrem", "ativo": True}
        )
        self.assertEqual(res.status_code, 201)
        tipo_id = res.get_json()["item"]["id"]
        self.assertEqual(res.get_json()["item"]["nome"], "R - RODOTREM")

        # Duplicado é recusado
        res = self.client.post(
            "/api/tipos-veiculo", json={"nome": "R - Rodotrem", "ativo": True}
        )
        self.assertEqual(res.status_code, 409)

        # Inativar: sai da lista de ativos (select), continua no cadastro
        res = self.client.put(
            f"/api/tipos-veiculo/{tipo_id}",
            json={"nome": "R - RODOTREM", "ativo": False},
        )
        self.assertEqual(res.status_code, 200)
        ativos = self.client.get("/api/tipos-veiculo?ativos=1").get_json()["items"]
        self.assertNotIn("R - RODOTREM", [t["nome"] for t in ativos])
        todos = self.client.get("/api/tipos-veiculo").get_json()["items"]
        self.assertIn("R - RODOTREM", [t["nome"] for t in todos])

        # Básico não pode incluir nem alterar tipos
        self.client.post(
            "/api/users",
            json={
                "username": "leitor2",
                "nome": "Leitor Dois",
                "password": "leitor123",
                "role": "basico",
                "ativo": True,
            },
        )
        self.client.get("/logout")
        self.login("leitor2", "leitor123")
        self.assertEqual(
            self.client.post(
                "/api/tipos-veiculo", json={"nome": "X - TESTE", "ativo": True}
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.put(
                f"/api/tipos-veiculo/{tipo_id}",
                json={"nome": "R - RODOTREM", "ativo": True},
            ).status_code,
            403,
        )

    def test_manual_scheduled_backup_and_restore(self):
        self.login("admin", "admin123")

        # Insert Carga A
        self.client.post(
            "/api/cargas",
            json={
                "data_carregamento": "2026-12-16",
                "placa_veiculo": "BK1-0001",
                "motorista": "CARLOS",
                "tipo_veiculo": "C - Carreta",
                "descricao": "CARGA ANTES BACKUP",
                "cidade": "CAMPINAS",
                "data_lancamento": "2026-12-16",
                "valor_frete": 5000,
                "peso": 1000,
            },
        )

        # Manual backup
        bk_res = self.client.post("/api/backups/manual", json={"observacao": "Ponto 1"})
        self.assertEqual(bk_res.status_code, 201)
        backup_file = bk_res.get_json()["item"]["arquivo"]
        self.assertTrue(os.path.isfile(os.path.join(self.backup_dir, backup_file)))

        # Download backup
        dl_res = self.client.get(f"/api/backups/{backup_file}/download")
        self.assertEqual(dl_res.status_code, 200)
        self.assertGreater(len(dl_res.data), 1000)
        dl_res.close()

        # Insert Carga B after backup
        self.client.post(
            "/api/cargas",
            json={
                "data_carregamento": "2026-12-17",
                "placa_veiculo": "BK2-0002",
                "motorista": "PEDRO",
                "tipo_veiculo": "C - Carreta",
                "descricao": "CARGA DEPOIS BACKUP",
                "cidade": "CAMPINAS",
                "data_lancamento": "2026-12-17",
                "valor_frete": 9000,
                "peso": 1000,
            },
        )
        self.assertEqual(
            self.client.get("/api/cargas?status=todos").get_json()["total_cargas"], 2
        )

        # Restore backup -> Carga B should no longer exist, only Carga A
        rest_res = self.client.post("/api/backups/restore", json={"arquivo": backup_file})
        self.assertEqual(rest_res.status_code, 200)
        cargas = self.client.get("/api/cargas?status=todos").get_json()
        self.assertEqual(cargas["total_cargas"], 1)
        self.assertEqual(cargas["items"][0]["placa_veiculo"], "BK1-0001")

        # Configure automatic backup & run scheduler check
        cfg_res = self.client.post(
            "/api/backups/config",
            json={
                "ativo": True,
                "frequencia": "intervalo_horas",
                "horario": "23:00",
                "intervalo_horas": 1,
                "retencao_max": 5,
            },
        )
        self.assertEqual(cfg_res.status_code, 200)
        auto_bk = self.app.scheduler.run_pending_check()
        self.assertIsNotNone(auto_bk)
        self.assertEqual(auto_bk["tipo"], "AUTOMATICO")

        # Invalid file upload restore is rejected
        bad_res = self.client.post(
            "/api/backups/upload-restore",
            data={"file": (io.BytesIO(b"not a sqlite file"), "bad.db")},
            content_type="multipart/form-data",
        )
        self.assertEqual(bad_res.status_code, 400)

    def test_schedule_due_logic(self):
        now = datetime(2026, 12, 16, 14, 0, 0)
        cfg_due = {
            "ativo": 1,
            "frequencia": "diario",
            "horario": "13:30",
            "intervalo_horas": 24,
            "ultimo_backup_auto": (now - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S"),
        }
        self.assertTrue(is_scheduled_backup_due(cfg_due, current_dt=now))

        cfg_already_ran = {
            **cfg_due,
            "ultimo_backup_auto": "2026-12-16 13:35:00",
        }
        self.assertFalse(is_scheduled_backup_due(cfg_already_ran, current_dt=now))

    def test_placa_mask_uppercase_and_batch_carregado(self):
        self.login("admin", "admin123")

        r1 = self.client.post(
            "/api/cargas",
            json={
                "data_carregamento": "2026-12-16",
                "placa_veiculo": "mis1597",
                "motorista": "carlos silva",
                "tipo_veiculo": "C - Carreta",
                "data_lancamento": "2026-12-16",
                "descricao": "carga teste minuscula",
                "cidade": "capivari",
                "observacao": "descarga rapida",
                "valor_frete": 1500,
                "peso": 1000,
            },
        )
        self.assertEqual(r1.status_code, 201)
        item1 = r1.get_json()["item"]
        self.assertEqual(item1["placa_veiculo"], "MIS-1597")
        self.assertEqual(item1["motorista"], "CARLOS SILVA")
        self.assertEqual(item1["descricao"], "CARGA TESTE MINUSCULA")
        self.assertEqual(item1["cidade"], "CAPIVARI")
        self.assertEqual(item1["observacao"], "DESCARGA RAPIDA")

        r2 = self.client.post(
            "/api/cargas",
            json={
                "data_carregamento": "2026-12-16",
                "placa_veiculo": "maj0b66",
                "motorista": "marcos",
                "tipo_veiculo": "T - Truck",
                "data_lancamento": "2026-12-16",
                "descricao": "entrega mercosul",
                "cidade": "curitiba",
                "valor_frete": 2500,
                "peso": 1000,
            },
        )
        self.assertEqual(r2.status_code, 201)
        item2 = r2.get_json()["item"]
        self.assertEqual(item2["placa_veiculo"], "MAJ-0B66")

        # Batch mark both as carregado
        batch_res = self.client.patch(
            "/api/cargas/carregado-lote",
            json={"ids": [item1["id"], item2["id"]], "carregado": True},
        )
        self.assertEqual(batch_res.status_code, 200)
        self.assertEqual(batch_res.get_json()["updated_count"], 2)
        self.assertEqual(
            self.client.get("/api/cargas?status=carregar").get_json()["total_cargas"], 0
        )
        self.assertEqual(
            self.client.get("/api/cargas?status=carregados").get_json()["total_cargas"], 2
        )

        # Batch mark both back as not carregado
        batch_reopen = self.client.patch(
            "/api/cargas/carregado-lote",
            json={"ids": [item1["id"], item2["id"]], "carregado": False},
        )
        self.assertEqual(batch_reopen.status_code, 200)
        self.assertEqual(
            self.client.get("/api/cargas?status=carregar").get_json()["total_cargas"], 2
        )

    def test_search_by_loading_date(self):
        self.login("admin", "admin123")
        dates = [
            ("2026-12-12", "AAA-1111"),
            ("2026-12-16", "BBB-2222"),
            ("2026-11-12", "CCC-3333"),
            ("2025-12-12", "DDD-4444"),
        ]
        for dt, placa in dates:
            res = self.client.post(
                "/api/cargas",
                json={
                    "data_carregamento": dt,
                    "placa_veiculo": placa,
                    "tipo_veiculo": "C - Carreta",
                    "descricao": f"CARGA {dt}",
                    "cidade": "CAMPINAS",
                    "data_lancamento": dt,
                    "valor_frete": 1000,
                    "peso": 1000,
                },
            )
            self.assertEqual(res.status_code, 201)

        # Full date: 12/12/2026
        r_day = self.client.get("/api/cargas?status=carregar&q=12/12/2026").get_json()
        self.assertEqual(r_day["total_cargas"], 1)
        self.assertEqual(r_day["items"][0]["placa_veiculo"], "AAA-1111")

        # Month/Year: 12/2026
        r_month = self.client.get("/api/cargas?status=carregar&q=12/2026").get_json()
        self.assertEqual(r_month["total_cargas"], 2)
        self.assertEqual(
            {i["placa_veiculo"] for i in r_month["items"]},
            {"AAA-1111", "BBB-2222"},
        )

        # Year: 2026
        r_year = self.client.get("/api/cargas?status=carregar&q=2026").get_json()
        self.assertEqual(r_year["total_cargas"], 3)
        self.assertEqual(
            {i["placa_veiculo"] for i in r_year["items"]},
            {"AAA-1111", "BBB-2222", "CCC-3333"},
        )

        # Year: 2025
        r_2025 = self.client.get("/api/cargas?status=carregar&q=2025").get_json()
        self.assertEqual(r_2025["total_cargas"], 1)
        self.assertEqual(r_2025["items"][0]["placa_veiculo"], "DDD-4444")


    def _make_xlsx(self, cidade=None, peso=None, frete=None):
        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        if cidade is not None:
            ws["B6"] = cidade
        if peso is not None:
            ws["D39"] = peso
        if frete is not None:
            ws["U42"] = frete
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        return buf

    def test_importar_pasta_xlsx_b6_d39_u42(self):
        self.login("admin", "admin123")
        self.client.post(
            "/api/users",
            json={
                "username": "leitor2",
                "nome": "Leitor Dois",
                "password": "leitor123",
                "role": "basico",
                "ativo": True,
            },
        )

        arquivos = [
            (self._make_xlsx("campinas", 1234.5, 1500.25), "PASTA TESTE/01.xlsx"),
            (self._make_xlsx("VALINHOS", "850,25 kg", "R$ 2.000,50"), "PASTA TESTE/02.xlsx"),
            # cidade repetida: não duplica; peso texto BR com milhar
            (self._make_xlsx("CAMPINAS", "1.000,00", 500), "PASTA TESTE/sub/03.xlsx"),
            # sem cidade/peso: gera avisos, não quebra
            (self._make_xlsx(), "PASTA TESTE/04.xlsx"),
            # inválido: gera aviso, não quebra
            (io.BytesIO(b"nao e xlsx"), "PASTA TESTE/05.xlsx"),
            # não-xlsx e temporário: ignorados
            (io.BytesIO(b"texto"), "PASTA TESTE/notas.txt"),
            (self._make_xlsx("IGNORADA", 999), "PASTA TESTE/~$temp.xlsx"),
        ]
        res = self.client.post(
            "/api/cargas/importar-pasta",
            data={"pasta": "PASTA TESTE", "arquivos": arquivos},
            content_type="multipart/form-data",
        )
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data["descricao"], "PASTA TESTE")
        self.assertEqual(data["cidade"], "CAMPINAS - VALINHOS")
        self.assertEqual(data["peso"], 3084.75)
        self.assertEqual(data["valor_frete"], 4000.75)
        self.assertEqual(data["arquivos_com_frete"], 3)
        self.assertEqual(data["arquivos"], 4)
        self.assertEqual(data["arquivos_com_peso"], 3)
        self.assertTrue(any("04.xlsx" in a and "B6" in a for a in data["avisos"]))
        self.assertTrue(any("04.xlsx" in a and "D39" in a for a in data["avisos"]))
        self.assertTrue(any("04.xlsx" in a and "U42" in a for a in data["avisos"]))
        self.assertTrue(any("05.xlsx" in a for a in data["avisos"]))

        # Sem nenhum XLSX: erro claro
        res = self.client.post(
            "/api/cargas/importar-pasta",
            data={
                "pasta": "VAZIA",
                "arquivos": [(io.BytesIO(b"x"), "VAZIA/a.txt")],
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(res.status_code, 400)

        # Básico não importa
        self.client.get("/logout")
        self.assertEqual(self.login("leitor2", "leitor123").status_code, 302)
        res = self.client.post(
            "/api/cargas/importar-pasta",
            data={
                "pasta": "PASTA TESTE",
                "arquivos": [(self._make_xlsx("CAMPINAS", 10), "PASTA TESTE/01.xlsx")],
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(res.status_code, 403)

    def test_peso_crud_total_e_export_completo(self):
        from openpyxl import load_workbook

        self.login("admin", "admin123")
        res = self.client.post(
            "/api/cargas",
            json={
                "data_carregamento": "2026-12-16",
                "placa_veiculo": "ABC-1234",
                "tipo_veiculo": "C - Carreta",
                "descricao": "PASTA TESTE",
                "cidade": "CAMPINAS - VALINHOS",
                "data_lancamento": "2026-12-16",
                "valor_frete": 5000,
                "peso": "3.084,75",
            },
        )
        self.assertEqual(res.status_code, 201)
        item = res.get_json()["item"]
        self.assertEqual(item["peso"], 3084.75)

        # Edição lê e altera o peso
        res = self.client.put(
            f"/api/cargas/{item['id']}",
            json={
                "data_carregamento": "2026-12-16",
                "placa_veiculo": "ABC-1234",
                "tipo_veiculo": "C - Carreta",
                "descricao": "PASTA TESTE",
                "cidade": "CAMPINAS - VALINHOS",
                "data_lancamento": "2026-12-16",
                "valor_frete": 5000,
                "peso": 3100,
            },
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["item"]["peso"], 3100)

        lista = self.client.get("/api/cargas?status=todos&sort_by=peso&sort_dir=desc")
        self.assertEqual(lista.get_json()["total_peso"], 3100)

        # Excel/PDF completo incluem Peso; expedição continua sem peso/valores
        ws = load_workbook(
            io.BytesIO(
                self.client.get("/api/cargas/export/excel?tipo=completo").data
            )
        ).active
        self.assertIn("Peso", [c.value for c in ws[3]])
        self.assertIn(3100, [c.value for row in ws.iter_rows() for c in row])

        texto = pdf_text(self.client.get("/api/cargas/export/pdf?tipo=completo").data)
        self.assertIn("Peso", texto)
        self.assertIn("Total Peso", texto)
        self.assertIn("3.100,00", texto)

        texto_exp = pdf_text(
            self.client.get("/api/cargas/export/pdf?tipo=expedicao").data
        )
        self.assertNotIn("Peso", texto_exp)
        self.assertNotIn("3.100,00", texto_exp)

    def test_sino_erros_24h_historico_e_perfis(self):
        import sqlite3

        self.login("admin", "admin123")
        for username, nome, role in [
            ("op_sino", "Operador Sino", "operador"),
            ("op_sino2", "Operador Dois", "operador"),
            ("leitor_sino", "Leitor Sino", "basico"),
        ]:
            res = self.client.post(
                "/api/users",
                json={
                    "username": username,
                    "nome": nome,
                    "password": "senha123",
                    "role": role,
                    "ativo": True,
                },
            )
            self.assertEqual(res.status_code, 201)

        # Tela do admin tem sino e modal de histórico
        index = self.client.get("/")
        self.assertIn(b"btn-sino", index.data)
        self.assertIn(b"sino-badge", index.data)
        self.assertIn(b"modal-erros-historico", index.data)

        # Operador importa XLSX sem peso (D39) e sem frete (U42): 2 avisos
        self.client.get("/logout")
        self.assertEqual(self.login("op_sino", "senha123").status_code, 302)
        res = self.client.post(
            "/api/cargas/importar-pasta",
            data={
                "pasta": "PASTA SINO",
                "arquivos": [
                    (self._make_xlsx("CAMPINAS"), "PASTA SINO/01.xlsx")
                ],
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.get_json()["avisos"]), 2)

        sino = self.client.get("/api/notificacoes").get_json()
        self.assertEqual(sino["nao_lidas"], 2)
        mensagens = [i["mensagem"] for i in sino["items"]]
        self.assertTrue(any("D39" in m for m in mensagens))
        self.assertTrue(any("U42" in m for m in mensagens))
        self.assertTrue(all(i["origem"] == "Importação" for i in sino["items"]))

        # Erro de validação do formulário (frontend) e da API (servidor)
        res = self.client.post(
            "/api/notificacoes/erro",
            json={"origem": "Lançamento", "mensagem": "Placa do Veículo é obrigatória."},
        )
        self.assertEqual(res.status_code, 201)
        res = self.client.post("/api/cargas", json={"descricao": "SEM CAMPOS"})
        self.assertEqual(res.status_code, 400)

        sino = self.client.get("/api/notificacoes").get_json()
        self.assertEqual(sino["nao_lidas"], 4)
        self.assertTrue(
            any(
                i["origem"] == "Lançamento" and "obrigatória" in i["mensagem"]
                for i in sino["items"]
            )
        )
        self.assertTrue(
            any(
                i["origem"] == "Lançamento"
                and "Data de Carregamento é obrigatória" in i["mensagem"]
                for i in sino["items"]
            )
        )

        # Marcar lidas zera o badge, mas a lista continua por 24h
        ids = [i["id"] for i in sino["items"]]
        res = self.client.post("/api/notificacoes/marcar-lidas", json={"ids": ids})
        self.assertEqual(res.get_json()["nao_lidas"], 0)
        sino = self.client.get("/api/notificacoes").get_json()
        self.assertEqual(sino["nao_lidas"], 0)
        self.assertEqual(len(sino["items"]), 4)
        self.assertTrue(all(i["lida"] for i in sino["items"]))

        # Erro de 2 dias atrás: fora do sino, dentro do histórico do admin
        antigo = (datetime.now() - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S")
        conn = sqlite3.connect(self.db_path)
        op_id = conn.execute(
            "SELECT id FROM usuarios WHERE username = 'op_sino'"
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO notificacoes_erros"
            " (criado_em, usuario_id, usuario_nome, origem, mensagem, detalhes)"
            " VALUES (?, ?, 'Operador Sino', 'Importação',"
            " 'ERRO ANTIGO PESO D39', 'Pasta: ANTIGA')",
            (antigo, op_id),
        )
        conn.commit()
        conn.close()

        sino = self.client.get("/api/notificacoes").get_json()
        self.assertFalse(any("ERRO ANTIGO" in i["mensagem"] for i in sino["items"]))

        # Operador não acessa o histórico completo
        self.assertEqual(self.client.get("/api/notificacoes/historico").status_code, 403)

        # Outro operador não vê os erros do primeiro
        self.client.get("/logout")
        self.assertEqual(self.login("op_sino2", "senha123").status_code, 302)
        sino2 = self.client.get("/api/notificacoes").get_json()
        self.assertEqual(sino2["items"], [])
        self.assertEqual(sino2["nao_lidas"], 0)

        # Básico não vê sino nem histórico e não registra erro
        self.client.get("/logout")
        self.assertEqual(self.login("leitor_sino", "senha123").status_code, 302)
        self.assertEqual(self.client.get("/api/notificacoes").status_code, 403)
        self.assertEqual(self.client.get("/api/notificacoes/historico").status_code, 403)
        self.assertEqual(
            self.client.post(
                "/api/notificacoes/erro",
                json={"origem": "Sistema", "mensagem": "teste"},
            ).status_code,
            403,
        )
        index_basico = self.client.get("/")
        self.assertNotIn(b"btn-sino", index_basico.data)

        # Admin vê tudo no sino (24h) e o histórico completo com busca
        self.client.get("/logout")
        self.assertEqual(self.login("admin", "admin123").status_code, 302)
        sino_admin = self.client.get("/api/notificacoes").get_json()
        self.assertTrue(any("D39" in i["mensagem"] for i in sino_admin["items"]))
        self.assertFalse(
            any("ERRO ANTIGO" in i["mensagem"] for i in sino_admin["items"])
        )
        historico = self.client.get("/api/notificacoes/historico").get_json()
        self.assertTrue(
            any("ERRO ANTIGO" in i["mensagem"] for i in historico["items"])
        )
        busca = self.client.get(
            "/api/notificacoes/historico?q=ERRO%20ANTIGO"
        ).get_json()
        self.assertEqual(len(busca["items"]), 1)
        self.assertEqual(busca["items"][0]["usuario_nome"], "Operador Sino")


    def _criar_carga(self, **extra):
        payload = {
            "data_carregamento": "2026-12-03",
            "placa_veiculo": "AAA-1111",
            "motorista": "MOTORISTA TESTE",
            "tipo_veiculo": "C - Carreta",
            "descricao": "CARGA TESTE",
            "cidade": "CAMPINAS",
            "data_lancamento": "2026-12-01",
            "valor_frete": 1000,
            "peso": 500,
        }
        payload.update(extra)
        res = self.client.post("/api/cargas", json=payload)
        self.assertEqual(res.status_code, 201, res.get_json())
        return res.get_json()["item"]

    def test_placa_nao_obrigatoria(self):
        self.login("admin", "admin123")
        item = self._criar_carga(placa_veiculo="")
        self.assertEqual(item["placa_veiculo"], "")
        # Sem o campo no payload também aceita
        res = self.client.post(
            "/api/cargas",
            json={
                "data_carregamento": "2026-12-03",
                "tipo_veiculo": "T - Truck",
                "descricao": "SEM PLACA",
                "cidade": "VALINHOS",
                "data_lancamento": "2026-12-01",
                "valor_frete": 800,
                "peso": 400,
            },
        )
        self.assertEqual(res.status_code, 201)
        # Placa preenchida continua formatada/maiúscula
        item2 = self._criar_carga(placa_veiculo="mis1597")
        self.assertEqual(item2["placa_veiculo"], "MIS-1597")

    def test_peso_obrigatorio_frete_opcional(self):
        self.login("admin", "admin123")
        # Frete zerado/ausente aceita, com peso preenchido
        item = self._criar_carga(valor_frete=0)
        self.assertEqual(item["valor_frete"], 0)
        # Peso zerado ou ausente recusa
        for extra in ({"peso": 0}, {"peso": ""}):
            payload = {
                "data_carregamento": "2026-12-03",
                "tipo_veiculo": "T - Truck",
                "descricao": "SEM PESO",
                "cidade": "VALINHOS",
                "data_lancamento": "2026-12-01",
                "valor_frete": 800,
            }
            payload.update(extra)
            res = self.client.post("/api/cargas", json=payload)
            self.assertEqual(res.status_code, 400, res.get_json())
            self.assertIn("Peso", res.get_json()["error"])

    def test_romaneio_entregue_flag_re(self):
        self.login("admin", "admin123")
        self.client.post(
            "/api/users",
            json={
                "username": "leitorre",
                "nome": "Leitor RE",
                "password": "leitor123",
                "role": "basico",
                "ativo": True,
            },
        )
        item = self._criar_carga()
        self.assertEqual(item["romaneio_entregue"], 0)

        # Marcar
        res = self.client.patch(
            f"/api/cargas/{item['id']}/romaneio",
            json={"romaneio_entregue": True},
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["item"]["romaneio_entregue"], 1)
        self.assertEqual(
            res.get_json()["message"], "Romaneio entregue para carregamento."
        )

        # Editar pelo formulário (PUT) preserva o flag
        res = self.client.put(
            f"/api/cargas/{item['id']}",
            json={
                "data_carregamento": "2026-12-04",
                "placa_veiculo": "BBB-2222",
                "motorista": "OUTRO",
                "tipo_veiculo": "T - Truck",
                "descricao": "EDITADA",
                "cidade": "VALINHOS",
                "data_lancamento": "2026-12-01",
                "valor_frete": 1200,
                "peso": 600,
                "carregado": False,
            },
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["item"]["romaneio_entregue"], 1)

        # Ordenável pela coluna R/E
        outro = self._criar_carga(descricao="SEM ROMANEIO")
        lista = self.client.get(
            "/api/cargas?status=todos&sort_by=romaneio_entregue&sort_dir=desc"
        ).get_json()["items"]
        self.assertEqual(lista[0]["id"], item["id"])
        self.assertEqual(lista[-1]["id"], outro["id"])

        # Desmarcar
        res = self.client.patch(
            f"/api/cargas/{item['id']}/romaneio",
            json={"romaneio_entregue": False},
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json()["item"]["romaneio_entregue"], 0)

        # Log de auditoria das duas ações
        logs = self.client.get("/api/logs").get_json()
        acoes = [log["acao"] for log in logs["items"]]
        self.assertIn("ROMANEIO_ENTREGUE", acoes)
        self.assertIn("ROMANEIO_DESMARCADO", acoes)

        # Básico vê o estado, mas não altera (403)
        self.client.get("/logout")
        self.assertEqual(self.login("leitorre", "leitor123").status_code, 302)
        lista = self.client.get("/api/cargas?status=todos").get_json()["items"]
        self.assertTrue(all("romaneio_entregue" in i for i in lista))
        res = self.client.patch(
            f"/api/cargas/{item['id']}/romaneio",
            json={"romaneio_entregue": True},
        )
        self.assertEqual(res.status_code, 403)

    def test_data_carregamento_padrao_dois_dias(self):
        from datetime import date

        # Hoje 14/12 (segunda) -> 16/12
        self.assertEqual(data_carregamento_padrao(date(2026, 12, 14)), "2026-12-16")
        # Hoje quinta 17/12 -> +2 = sábado 19/12 -> segunda 21/12
        self.assertEqual(data_carregamento_padrao(date(2026, 12, 17)), "2026-12-21")
        # Hoje sexta 18/12 -> +2 = domingo 20/12 -> segunda 21/12
        self.assertEqual(data_carregamento_padrao(date(2026, 12, 18)), "2026-12-21")
        # Hoje quarta 16/12 -> sexta 18/12
        self.assertEqual(data_carregamento_padrao(date(2026, 12, 16)), "2026-12-18")

    def test_calculadora_frete_e_peso_backend(self):
        self.assertEqual(parse_currency("1000+1000"), 2000.0)
        self.assertEqual(parse_currency("1000-250"), 750.0)
        self.assertEqual(parse_currency("2x500"), 1000.0)
        self.assertEqual(parse_currency("2*500"), 1000.0)
        self.assertEqual(parse_weight("(1000-200)/2"), 400.0)
        self.assertEqual(parse_weight("1000÷4"), 250.0)
        self.assertEqual(parse_currency("R$ 1.234,56"), 1234.56)
        self.assertEqual(parse_currency("1,5*2"), 3.0)
        self.assertEqual(parse_weight("850 kg"), 850.0)
        self.assertEqual(parse_currency(1500), 1500.0)
        self.assertEqual(parse_currency(""), 0.0)
        for invalida in ("1000/0", "1000+", "abc", "2(3)"):
            with self.assertRaises(ValueError):
                parse_currency(invalida)
        with self.assertRaises(ValueError):
            parse_currency("500-1000")  # resultado negativo
        with self.assertRaises(ValueError):
            parse_weight("-10")

        # Expressão string no payload é calculada e gravada
        self.login("admin", "admin123")
        item = self._criar_carga(valor_frete="1000+1000", peso="2x500")
        self.assertEqual(item["valor_frete"], 2000.0)
        self.assertEqual(item["peso"], 1000.0)
        # Divisão por zero no payload: 400, nada gravado
        res = self.client.post(
            "/api/cargas",
            json={
                "data_carregamento": "2026-12-03",
                "tipo_veiculo": "C - Carreta",
                "descricao": "DIV ZERO",
                "cidade": "CAMPINAS",
                "data_lancamento": "2026-12-01",
                "valor_frete": "1000/0",
            },
        )
        self.assertEqual(res.status_code, 400)

    def test_pesquisa_por_periodo_data_carregamento(self):
        self.login("admin", "admin123")
        self._criar_carga(data_carregamento="2026-12-01", descricao="PERIODO INICIO",
                          valor_frete=100, peso=10)
        self._criar_carga(data_carregamento="2026-12-05", descricao="PERIODO FIM",
                          valor_frete=200, peso=20)
        self._criar_carga(data_carregamento="2026-12-06", descricao="FORA PERIODO",
                          valor_frete=400, peso=40)
        carregada = self._criar_carga(data_carregamento="2026-12-03",
                                      descricao="PERIODO CARREGADA",
                                      valor_frete=800, peso=80)
        self.client.patch(f"/api/cargas/{carregada['id']}/carregado",
                          json={"carregado": True})

        # 01/12/2026 até 05/12/2026, inclusive nas duas pontas
        r = self.client.get(
            "/api/cargas?status=todos&data_inicio=2026-12-01&data_fim=2026-12-05"
        ).get_json()
        self.assertEqual(r["total_cargas"], 3)
        self.assertEqual(
            {i["descricao"] for i in r["items"]},
            {"PERIODO INICIO", "PERIODO FIM", "PERIODO CARREGADA"},
        )
        # Totais refletem o filtro
        self.assertEqual(r["total_frete"], 1100.0)
        self.assertEqual(r["total_peso"], 110.0)

        # Combina com status
        r = self.client.get(
            "/api/cargas?status=carregar&data_inicio=2026-12-01&data_fim=2026-12-05"
        ).get_json()
        self.assertEqual(r["total_cargas"], 2)
        # Combina com pesquisa texto
        r = self.client.get(
            "/api/cargas?status=todos&q=FIM&data_inicio=2026-12-01&data_fim=2026-12-05"
        ).get_json()
        self.assertEqual(r["total_cargas"], 1)
        # Só De / só Até
        r = self.client.get("/api/cargas?status=todos&data_inicio=2026-12-05").get_json()
        self.assertEqual(r["total_cargas"], 2)
        r = self.client.get("/api/cargas?status=todos&data_fim=2026-12-01").get_json()
        self.assertEqual(r["total_cargas"], 1)

        # Período invertido: 400 claro, não lista tudo
        res = self.client.get(
            "/api/cargas?status=todos&data_inicio=2026-12-05&data_fim=2026-12-01"
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("Período inválido", res.get_json()["error"])
        # Data inválida: 400
        res = self.client.get("/api/cargas?status=todos&data_inicio=2026-13-40")
        self.assertEqual(res.status_code, 400)

        # Excel respeita o período
        from openpyxl import load_workbook

        res = self.client.get(
            "/api/cargas/export/excel?status=todos"
            "&data_inicio=2026-12-01&data_fim=2026-12-05"
        )
        self.assertEqual(res.status_code, 200)
        wb = load_workbook(io.BytesIO(res.data))
        texto = "\n".join(
            str(c.value) for row in wb.active.iter_rows() for c in row if c.value
        )
        self.assertIn("PERIODO INICIO", texto)
        self.assertNotIn("FORA PERIODO", texto)

        # PDF (Completo e Expedição) respeita o período
        for tipo in ("completo", "expedicao"):
            res = self.client.get(
                f"/api/cargas/export/pdf?status=todos&tipo={tipo}"
                "&data_inicio=2026-12-01&data_fim=2026-12-05"
            )
            self.assertEqual(res.status_code, 200)
            texto_pdf = pdf_text(res.data)
            self.assertIn("PERIODO INICIO", texto_pdf)
            self.assertNotIn("FORA PERIODO", texto_pdf)

        # Export com período invertido: 400
        res = self.client.get(
            "/api/cargas/export/excel?status=todos"
            "&data_inicio=2026-12-05&data_fim=2026-12-01"
        )
        self.assertEqual(res.status_code, 400)

    def test_migracao_banco_antigo_sem_coluna_romaneio(self):
        import sqlite3

        from db import init_db

        old_db = os.path.join(self.tmpdir.name, "antigo_re.db")
        conn = sqlite3.connect(old_db)
        conn.execute(
            """
            CREATE TABLE cargas (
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
                carregado_em TEXT,
                criado_por TEXT,
                criado_em TEXT NOT NULL,
                atualizado_por TEXT,
                atualizado_em TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO cargas (data_carregamento, placa_veiculo, descricao, cidade,"
            " data_lancamento, valor_frete, criado_em, atualizado_em)"
            " VALUES ('2026-12-01', 'OLD-0002', 'CARGA ANTIGA RE', 'CAMPINAS',"
            " '2026-12-01', 1000, '2026-12-01 10:00:00', '2026-12-01 10:00:00')"
        )
        conn.commit()
        conn.close()

        init_db(old_db)

        conn = sqlite3.connect(old_db)
        conn.row_factory = sqlite3.Row
        colunas = {r["name"] for r in conn.execute("PRAGMA table_info(cargas)")}
        self.assertIn("romaneio_entregue", colunas)
        row = conn.execute("SELECT * FROM cargas").fetchone()
        self.assertEqual(row["placa_veiculo"], "OLD-0002")
        self.assertEqual(row["romaneio_entregue"], 0)
        conn.close()

    def test_migracao_banco_antigo_sem_coluna_peso(self):
        import sqlite3

        from db import init_db

        old_db = os.path.join(self.tmpdir.name, "antigo.db")
        conn = sqlite3.connect(old_db)
        conn.execute(
            """
            CREATE TABLE cargas (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                data_carregamento TEXT NOT NULL,
                placa_veiculo TEXT NOT NULL DEFAULT '',
                motorista TEXT NOT NULL DEFAULT '',
                tipo_veiculo TEXT NOT NULL DEFAULT '',
                descricao TEXT NOT NULL DEFAULT '',
                cidade TEXT NOT NULL DEFAULT '',
                data_lancamento TEXT NOT NULL,
                valor_frete REAL NOT NULL DEFAULT 0.0,
                observacao TEXT NOT NULL DEFAULT '',
                carregado INTEGER NOT NULL DEFAULT 0,
                carregado_em TEXT,
                criado_por TEXT,
                criado_em TEXT NOT NULL,
                atualizado_por TEXT,
                atualizado_em TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO cargas (data_carregamento, placa_veiculo, descricao, cidade,"
            " data_lancamento, valor_frete, criado_em, atualizado_em)"
            " VALUES ('2026-12-01', 'OLD-0001', 'CARGA ANTIGA', 'CAMPINAS',"
            " '2026-12-01', 1000, '2026-12-01 10:00:00', '2026-12-01 10:00:00')"
        )
        conn.commit()
        conn.close()

        init_db(old_db)

        conn = sqlite3.connect(old_db)
        conn.row_factory = sqlite3.Row
        colunas = {r["name"] for r in conn.execute("PRAGMA table_info(cargas)")}
        self.assertIn("peso", colunas)
        row = conn.execute("SELECT * FROM cargas").fetchone()
        self.assertEqual(row["placa_veiculo"], "OLD-0001")
        self.assertEqual(row["peso"], 0.0)
        conn.close()


    def test_licenca_bloqueio_ativacao_e_atualizacao(self):
        # Gera um par de chaves só do teste e assina licenças com ele.
        import hashlib as _hashlib
        import licenca as licenca_mod

        def _expandir(semente):
            h = _hashlib.sha512(semente).digest()
            a = int.from_bytes(h[:32], "little")
            a &= (1 << 254) - 8
            a |= 1 << 254
            return a, h[32:]

        def _encodepoint(ponto):
            x, y = ponto
            bits = [(y >> i) & 1 for i in range(255)] + [x & 1]
            return bytes(sum(bits[i * 8 + j] << j for j in range(8)) for i in range(32))

        semente = bytes(range(32))
        a, prefixo = _expandir(semente)
        publica = _encodepoint(licenca_mod._scalarmult(licenca_mod._B, a))

        def _chave(valida_ate):
            payload = {
                "cliente": "Empresa Teste LTDA", "plano": "Mensal",
                "emitida_em": "2026-12-01", "valida_ate": valida_ate, "id": "teste",
            }
            payload_bytes = json.dumps(payload, separators=(",", ":"),
                                       sort_keys=True).encode()
            r = licenca_mod._hint(prefixo + payload_bytes) % licenca_mod._L
            r_bytes = _encodepoint(licenca_mod._scalarmult(licenca_mod._B, r))
            s_val = (r + licenca_mod._hint(r_bytes + publica + payload_bytes) * a) % licenca_mod._L
            assinatura = r_bytes + s_val.to_bytes(32, "little")
            b64 = lambda b: base64.urlsafe_b64encode(b).decode().rstrip("=")
            return f"CC1.{b64(payload_bytes)}.{b64(assinatura)}"

        licenca_path = os.path.join(self.tmpdir.name, "licenca.json")
        app2 = create_app({
            "TESTING": True, "DB_PATH": self.db_path,
            "BACKUP_DIR": self.backup_dir,
            "LICENSE_REQUIRED": True, "LICENSE_PATH": licenca_path,
            "LICENSE_PUBLIC_KEY_HEX": publica.hex(), "GITHUB_REPO": "",
        })
        client = app2.test_client()
        resp = client.post("/login", data={"username": "admin", "password": "admin123"})
        self.assertEqual(resp.status_code, 302)

        # Sem licença: período de avaliação liberado, com alerta.
        resp = client.get("/api/licenca/status")
        dados = resp.get_json()
        self.assertEqual(dados["estado"], "teste")
        self.assertTrue(dados["liberado"])
        self.assertIn("avaliação", dados["alerta"])

        # Chave adulterada é recusada.
        resp = client.post("/api/licenca/ativar", json={"chave": _chave("2099-01-01")[:-4] + "AAAA"})
        self.assertEqual(resp.status_code, 400)

        # Licença vencida não ativa.
        resp = client.post("/api/licenca/ativar", json={"chave": _chave("2020-01-01")})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("vencida", resp.get_json()["error"])

        # Ativação válida libera e mostra cliente/validade.
        resp = client.post("/api/licenca/ativar", json={"chave": _chave("2099-01-01")})
        self.assertEqual(resp.status_code, 200)
        dados = resp.get_json()
        self.assertEqual(dados["estado"], "valida")
        self.assertEqual(dados["cliente"], "Empresa Teste LTDA")

        # Expira: grava chave vencida direto no arquivo e o sistema bloqueia.
        with open(licenca_path, "w", encoding="utf-8") as fh:
            json.dump({"chave": _chave("2020-01-01")}, fh)
        resp = client.get("/api/cargas")
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(resp.get_json()["codigo"], "LICENCA_EXPIRADA")
        self.assertIn("Licença expirada", resp.get_json()["error"])
        resp = client.get("/")
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/licenca", resp.headers["Location"])
        resp = client.get("/licenca")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Licença expirada", resp.get_data(as_text=True))

        # Atualização sem repositório configurado avisa sem quebrar.
        resp = client.get("/api/atualizacao")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("não configurado", resp.get_json()["erro"])
        self.assertFalse(resp.get_json()["atualizacao_disponivel"])


if __name__ == "__main__":
    unittest.main()
