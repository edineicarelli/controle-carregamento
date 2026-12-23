import html
import io
import math
import re
from datetime import datetime

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as pdf_canvas
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

REPORT_TYPES = ("completo", "expedicao")


def _normalize_report_type(report_type):
    tipo = str(report_type or "completo").strip().lower()
    return tipo if tipo in REPORT_TYPES else "completo"


def format_br_date(date_str):
    if not date_str:
        return ""
    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(date_str[:10], fmt).strftime("%d/%m/%Y")
        except ValueError:
            continue
    return date_str


def format_brl(value):
    val = float(value or 0.0)
    formatted = f"{val:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {formatted}"


def format_peso(value):
    val = float(value or 0.0)
    formatted = f"{val:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return formatted


def _row_value(row, key, default=None):
    try:
        value = row[key]
    except (KeyError, IndexError, TypeError):
        return default
    return default if value is None else value


EXPEDICAO_HEADERS = [
    "CÓD.",
    "DATA",
    "PLACA DO VEÍCULO",
    "MOTORISTA",
    "TIPO DE VEÍC.",
    "DESCRIÇÃO DO PEDIDO",
    "CIDADES DE ENTREGA",
    "OBSERVAÇÕES",
]
EXPEDICAO_TITLE = "LISTA DE CARREGAMENTO DIÁRIO"

_WEEKDAYS_PT = [
    "segunda-feira", "terça-feira", "quarta-feira", "quinta-feira",
    "sexta-feira", "sábado", "domingo",
]
_MONTHS_PT = [
    "janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho",
    "agosto", "setembro", "outubro", "novembro", "dezembro",
]


def _data_por_extenso(momento=None):
    momento = momento or datetime.now()
    return (
        f"{_WEEKDAYS_PT[momento.weekday()]}, {momento.day} de "
        f"{_MONTHS_PT[momento.month - 1]} de {momento.year}"
    )


def _paragraph(text, style):
    """Paragraph com escape de XML: texto do usuário nunca vira marcação
    e sempre quebra de linha aparecendo completo."""
    return Paragraph(html.escape(str(text if text is not None else "")), style)


class _NumberedCanvas(pdf_canvas.Canvas):
    """Canvas em duas passadas para o rodapé 'Página X de Y'."""

    def __init__(self, *args, footer_left="", **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_page_states = []
        self._footer_left = footer_left

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self._draw_footer(total)
            super().showPage()
        super().save()

    def _draw_footer(self, total_pages):
        page_width, _page_height = self._pagesize
        self.saveState()
        self.setFont("Helvetica", 8)
        self.setFillColor(colors.HexColor("#444444"))
        self.drawString(10 * mm, 9 * mm, self._footer_left)
        self.drawRightString(
            page_width - 10 * mm,
            9 * mm,
            f"Página {self._pageNumber} de {total_pages}",
        )
        self.restoreState()


def _generate_expedicao_pdf_bytes(rows):
    """Lista de Carregamento Diário (modelo antigo): A4 paisagem, faixa de
    título, zebra, sem frete/peso e descrição completa com quebra de linha."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=landscape(A4),
        leftMargin=10 * mm,
        rightMargin=10 * mm,
        topMargin=10 * mm,
        bottomMargin=14 * mm,
        title="Lista de Carregamento Diário — Controle de Carregamento",
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "ExpedicaoTitle",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=17,
        leading=20,
        textColor=colors.HexColor("#5B6B7F"),
    )
    header_style = ParagraphStyle(
        "ExpedicaoHeader",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=7,
        leading=9,
        textColor=colors.black,
    )
    cell_style = ParagraphStyle(
        "ExpedicaoCell",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=8,
        leading=10,
        textColor=colors.black,
    )

    usable = 277 * mm  # A4 paisagem (297mm) menos margens de 10mm
    title_table = Table(
        [[_paragraph(EXPEDICAO_TITLE, title_style)]], colWidths=[usable]
    )
    title_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#D9E1EC")),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )

    # Paisagem: ganho principalmente para descrição e cidades.
    col_widths = [12 * mm, 20 * mm, 34 * mm, 36 * mm, 30 * mm, 62 * mm, 48 * mm, 35 * mm]
    table_data = [[_paragraph(h, header_style) for h in EXPEDICAO_HEADERS]]
    for r in rows:
        texts = [
            _row_value(r, "id", ""),
            format_br_date(r["data_carregamento"]),
            r["placa_veiculo"] or "",
            r["motorista"] or "",
            r["tipo_veiculo"] or "",
            r["descricao"] or "",
            r["cidade"] or "",
            _row_value(r, "observacao", "") or "",
        ]
        table_data.extend(_expedicao_table_rows(texts, col_widths, cell_style))
    table = Table(table_data, colWidths=col_widths, repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("LINEBELOW", (0, 0), (-1, 0), 0.8, colors.black),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                (
                    "ROWBACKGROUNDS",
                    (0, 1),
                    (-1, -1),
                    [colors.white, colors.HexColor("#F2F2F2")],
                ),
                ("TOPPADDING", (0, 0), (-1, -1), 2.5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
                ("LEFTPADDING", (0, 0), (-1, -1), 2.5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 2.5),
            ]
        )
    )

    footer_left = _data_por_extenso()
    doc.build(
        [title_table, Spacer(1, 3 * mm), table],
        canvasmaker=lambda *a, **kw: _NumberedCanvas(
            *a, footer_left=footer_left, **kw
        ),
    )
    buf.seek(0)
    return buf.getvalue()


def _chunk_text(text, width, style, max_height):
    """Divide um texto em pedaços que cabem em max_height, sem perder nada."""
    text = str(text or "")
    if not text:
        return [""]
    if _paragraph(text, style).wrap(width, 100000)[1] <= max_height:
        return [text]
    chunks, current = [], ""
    for token in re.split(r"(\s+)", text):
        if not token:
            continue
        candidate = current + token
        if _paragraph(candidate, style).wrap(width, 100000)[1] <= max_height:
            current = candidate
            continue
        if current.strip():
            chunks.append(current.strip())
            current = ""
        # Token sozinho maior que o limite: corta por caracteres.
        while token and _paragraph(token, style).wrap(width, 100000)[1] > max_height:
            lo, hi = 1, len(token)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if _paragraph(token[:mid], style).wrap(width, 100000)[1] <= max_height:
                    lo = mid
                else:
                    hi = mid - 1
            chunks.append(token[:lo])
            token = token[lo:]
        current = token
    if current.strip() or not chunks:
        chunks.append(current.strip())
    return chunks


def _expedicao_table_rows(texts, col_widths, style):
    """Uma linha lógica; se for mais alta que a página, vira continuações
    (demais células em branco) para o texto aparecer completo."""
    max_height = 450  # pontos; cabe no quadro útil do A4 paisagem
    chunked = [
        _chunk_text(text, width - 5, style, max_height)
        for text, width in zip(texts, col_widths)
    ]
    total = max(len(c) for c in chunked)
    rows = []
    for i in range(total):
        rows.append(
            [
                _paragraph(c[i] if i < len(c) else "", style)
                for c in chunked
            ]
        )
    return rows


def generate_excel_bytes(rows, filter_label="Carregar", search_term="", report_type="completo"):
    report_type = _normalize_report_type(report_type)
    expedicao = report_type == "expedicao"

    wb = Workbook()
    ws = wb.active
    ws.title = "Lista Diária" if expedicao else "Carregamentos"
    # Todos os relatórios imprimem em paisagem (A4), ajustados à largura.
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_margins.left = 0.35
    ws.page_margins.right = 0.35
    ws.page_margins.top = 0.45
    ws.page_margins.bottom = 0.45
    ws.page_margins.header = 0.25
    ws.page_margins.footer = 0.25

    if expedicao:
        headers = list(EXPEDICAO_HEADERS)
        title = EXPEDICAO_TITLE
    else:
        headers = [
            "Código",
            "Data Carreg.",
            "Placa Veículo",
            "Motorista",
            "Tipo Veículo",
            "Descrição",
            "Cidade",
            "Data Lanç.",
            "Valor Frete",
            "Peso",
            "Observação",
            "Status",
        ]
        title = "CONTROLE DE CARREGAMENTO DE CARGAS"

    last_col = get_column_letter(len(headers))

    # Title rows
    ws.merge_cells(f"A1:{last_col}1")
    ws["A1"] = title
    if expedicao:
        ws["A1"].font = Font(name="Calibri", size=16, color="5B6B7F")
        ws["A1"].fill = PatternFill(start_color="D9E1EC", end_color="D9E1EC", fill_type="solid")
        ws["A1"].alignment = Alignment(horizontal="left", vertical="center")
    else:
        ws["A1"].font = Font(name="Calibri", size=14, bold=True, color="FFFFFF")
        ws["A1"].fill = PatternFill(start_color="1E3A5F", end_color="1E3A5F", fill_type="solid")
        ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 28

    ws.merge_cells(f"A2:{last_col}2")
    filtro_txt = f"Filtro: {filter_label}"
    if search_term:
        filtro_txt += f" | Pesquisa: {search_term}"
    filtro_txt += f" | Gerado em: {datetime.now().strftime('%d/%m/%Y %H:%M:%S')}"
    ws["A2"] = filtro_txt
    ws["A2"].font = Font(name="Calibri", size=10, italic=True, color="333333")
    ws["A2"].alignment = Alignment(horizontal="left", vertical="center")
    ws.row_dimensions[2].height = 20

    ws.append(headers)

    header_fill = PatternFill(start_color="2E5B88", end_color="2E5B88", fill_type="solid")
    header_font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    thin_side = Side(border_style="thin", color="CCCCCC")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=3, column=col_idx)
        if expedicao:
            cell.font = Font(name="Calibri", size=10, bold=True, color="000000")
            cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
            cell.border = Border(bottom=Side(border_style="medium", color="000000"))
        else:
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center", vertical="center")
            cell.border = cell_border
    ws.row_dimensions[3].height = 22

    total_frete = 0.0
    total_peso = 0.0
    for row in rows:
        if expedicao:
            # Lista diária: sem frete e sem peso.
            values = [
                _row_value(row, "id", ""),
                format_br_date(row["data_carregamento"]),
                row["placa_veiculo"] or "",
                row["motorista"] or "",
                row["tipo_veiculo"] or "",
                row["descricao"] or "",
                row["cidade"] or "",
                _row_value(row, "observacao", "") or "",
            ]
            center_cols = ()
            money_col = None
            peso_col = None
        else:
            frete = float(row["valor_frete"] or 0.0)
            total_frete += frete
            peso = float(_row_value(row, "peso", 0.0) or 0.0)
            total_peso += peso
            status_txt = "Sim" if row["carregado"] else "Não"
            values = [
                row["id"],
                format_br_date(row["data_carregamento"]),
                row["placa_veiculo"] or "",
                row["motorista"] or "",
                row["tipo_veiculo"] or "",
                row["descricao"] or "",
                row["cidade"] or "",
                format_br_date(row["data_lancamento"]),
                frete,
                peso,
                row["observacao"] or "",
                status_txt,
            ]
            center_cols = (1, 2, 8, 12)
            money_col = 9
            peso_col = 10

        ws.append(values)
        r_idx = ws.max_row
        if expedicao:
            widths_tmp = [8, 12, 16, 22, 16, 55, 32, 24]
            linhas = 1
            for c_idx, valor in enumerate(values, start=1):
                texto = str(valor or "")
                linhas = max(linhas, math.ceil(len(texto) / max(widths_tmp[c_idx - 1] - 1, 1)))
            ws.row_dimensions[r_idx].height = min(409.5, max(15, linhas * 12.75))
        for c_idx in range(1, len(headers) + 1):
            c = ws.cell(row=r_idx, column=c_idx)
            c.font = Font(name="Calibri", size=10)
            if expedicao:
                c.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
                if r_idx % 2 == 1:  # zebra: linhas ímpares de dados em cinza claro
                    c.fill = PatternFill(start_color="F2F2F2", end_color="F2F2F2", fill_type="solid")
            elif c_idx in center_cols:
                c.alignment = Alignment(horizontal="center", vertical="center")
            elif money_col is not None and c_idx == money_col:
                c.number_format = '"R$ "#,##0.00'
                c.alignment = Alignment(horizontal="right", vertical="center")
            elif peso_col is not None and c_idx == peso_col:
                c.number_format = '#,##0.00'
                c.alignment = Alignment(horizontal="right", vertical="center")
            else:
                c.alignment = Alignment(horizontal="left", vertical="center")
            if not expedicao:
                c.border = cell_border

    # Summary row
    summary_row = ws.max_row + 1
    if expedicao:
        summary_row = None  # lista diária não tem linha de total
    else:
        ws.cell(row=summary_row, column=1, value="TOTAL").font = Font(bold=True)
        ws.cell(row=summary_row, column=2, value=f"{len(rows)} cargas").font = Font(bold=True)
        total_cell = ws.cell(row=summary_row, column=9, value=total_frete)
        total_cell.font = Font(bold=True)
        total_cell.number_format = '"R$ "#,##0.00'
        total_cell.alignment = Alignment(horizontal="right", vertical="center")
        total_peso_cell = ws.cell(row=summary_row, column=10, value=round(total_peso, 3))
        total_peso_cell.font = Font(bold=True)
        total_peso_cell.number_format = '#,##0.00'
        total_peso_cell.alignment = Alignment(horizontal="right", vertical="center")
    if summary_row is not None:
        for c_idx in range(1, len(headers) + 1):
            c = ws.cell(row=summary_row, column=c_idx)
            c.fill = PatternFill(start_color="E9EFF5", end_color="E9EFF5", fill_type="solid")
            c.border = cell_border

    if expedicao:
        col_widths = [8, 12, 16, 22, 16, 55, 32, 24]
    else:
        col_widths = [9, 13, 19, 20, 18, 42, 26, 13, 16, 14, 26, 10]
    for idx, width in enumerate(col_widths, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = width

    ws.freeze_panes = "A4"

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf.getvalue()


def generate_pdf_bytes(
    rows, filter_label="Carregar", search_term="", usuario_nome="Admin", report_type="completo"
):
    report_type = _normalize_report_type(report_type)
    expedicao = report_type == "expedicao"
    if expedicao:
        return _generate_expedicao_pdf_bytes(rows)

    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=landscape(A4),
        leftMargin=10 * mm,
        rightMargin=10 * mm,
        topMargin=10 * mm,
        bottomMargin=10 * mm,
        title=(
            "Relatório de Expedição — Controle de Carregamento"
            if expedicao
            else "Relatório de Controle de Carregamento"
        ),
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "TitleCustom",
        parent=styles["Heading1"],
        fontSize=14,
        textColor=colors.HexColor("#1E3A5F"),
        spaceAfter=4,
    )
    meta_style = ParagraphStyle(
        "MetaCustom",
        parent=styles["Normal"],
        fontSize=8.5,
        textColor=colors.HexColor("#444444"),
        spaceAfter=8,
    )
    cell_style = ParagraphStyle(
        "CellCustom",
        parent=styles["Normal"],
        fontSize=8.5 if expedicao else 7.2,
        leading=10.5 if expedicao else 9,
    )

    elements = []
    elements.append(
        Paragraph(
            "CONTROLE DE CARREGAMENTO DE CARGAS — RELATÓRIO DE EXPEDIÇÃO"
            if expedicao
            else "CONTROLE DE CARREGAMENTO DE CARGAS — RELATÓRIO",
            title_style,
        )
    )

    meta_text = (
        f"<b>Visualização:</b> {html.escape(str(filter_label))} &nbsp;&nbsp;|&nbsp;&nbsp; "
        f"<b>Usuário:</b> {html.escape(str(usuario_nome))} &nbsp;&nbsp;|&nbsp;&nbsp; "
        f"<b>Gerado em:</b> {datetime.now().strftime('%d/%m/%Y %H:%M:%S')}"
    )
    if search_term:
        meta_text += f" &nbsp;&nbsp;|&nbsp;&nbsp; <b>Pesquisa:</b> {html.escape(str(search_term))}"
    elements.append(Paragraph(meta_text, meta_style))

    total_frete = 0.0
    total_peso = 0.0
    if expedicao:
        # Sem valores financeiros: somente os 6 campos da expedição.
        table_data = [
            [
                "Data Carreg.",
                "Placa",
                "Motorista",
                "Tipo",
                "Descrição",
                "Cidade",
            ]
        ]
        for r in rows:
            table_data.append(
                [
                    format_br_date(r["data_carregamento"]),
                    _paragraph(r["placa_veiculo"] or "", cell_style),
                    _paragraph(r["motorista"] or "", cell_style),
                    _paragraph(r["tipo_veiculo"] or "", cell_style),
                    _paragraph(r["descricao"] or "", cell_style),
                    _paragraph(r["cidade"] or "", cell_style),
                ]
            )
        # Paisagem A4 com margens de 10mm: ~277mm úteis.
        col_widths = [
            30 * mm,
            34 * mm,
            52 * mm,
            38 * mm,
            78 * mm,
            45 * mm,
        ]
        align_rules = [
            ("ALIGN", (0, 1), (1, -1), "CENTER"),
            ("ALIGN", (3, 1), (3, -1), "CENTER"),
        ]
    else:
        table_data = [
            [
                "Cód.",
                "Data Carreg.",
                "Placa",
                "Motorista",
                "Tipo",
                "Descrição",
                "Cidade",
                "Data Lanç.",
                "Valor Frete",
                "Peso",
                "Observação",
                "Carreg.",
            ]
        ]
        for r in rows:
            frete = float(r["valor_frete"] or 0.0)
            total_frete += frete
            peso = float(_row_value(r, "peso", 0.0) or 0.0)
            total_peso += peso
            table_data.append(
                [
                    str(r["id"]),
                    format_br_date(r["data_carregamento"]),
                    _paragraph(r["placa_veiculo"] or "", cell_style),
                    _paragraph(r["motorista"] or "", cell_style),
                    _paragraph(r["tipo_veiculo"] or "", cell_style),
                    _paragraph(r["descricao"] or "", cell_style),
                    _paragraph(r["cidade"] or "", cell_style),
                    format_br_date(r["data_lancamento"]),
                    format_brl(frete),
                    format_peso(peso),
                    _paragraph(r["observacao"] or "", cell_style),
                    "Sim" if r["carregado"] else "Não",
                ]
            )
        col_widths = [
            12 * mm,
            19 * mm,
            25 * mm,
            26 * mm,
            24 * mm,
            48 * mm,
            32 * mm,
            19 * mm,
            23 * mm,
            17 * mm,
            24 * mm,
            12 * mm,
        ]
        align_rules = [
            ("ALIGN", (0, 1), (1, -1), "CENTER"),
            ("ALIGN", (7, 1), (7, -1), "CENTER"),
            ("ALIGN", (8, 1), (9, -1), "RIGHT"),
            ("ALIGN", (11, 1), (11, -1), "CENTER"),
        ]

    table = Table(table_data, colWidths=col_widths, repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E3A5F")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, 0), 8.5 if expedicao else 7.5),
                ("ALIGN", (0, 0), (-1, 0), "CENTER"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("FONTSIZE", (0, 1), (-1, -1), 8.5 if expedicao else 7.2),
                *align_rules,
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F4F7FA")]),
                ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#CBD5E1")),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ("LEFTPADDING", (0, 0), (-1, -1), 3),
                ("RIGHTPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    elements.append(table)
    elements.append(Spacer(1, 6 * mm))

    if expedicao:
        summary_text = f"<b>Total de Cargas:</b> {len(rows)}"
    else:
        summary_text = (
            f"<b>Total de Cargas:</b> {len(rows)} &nbsp;&nbsp;&nbsp;&nbsp; "
            f"<b>Total Frete:</b> {format_brl(total_frete)} &nbsp;&nbsp;&nbsp;&nbsp; "
            f"<b>Total Peso:</b> {format_peso(total_peso)}"
        )
    summary_para = Paragraph(
        summary_text,
        ParagraphStyle("Summary", parent=styles["Normal"], fontSize=10, textColor=colors.HexColor("#1E3A5F")),
    )
    elements.append(summary_para)

    doc.build(elements)
    buf.seek(0)
    return buf.getvalue()
