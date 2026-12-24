from __future__ import annotations

import io
from typing import Any, Dict, List

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

STEEL_DENSITY = 7.85

THIN_SIDE = Side(border_style="thin", color="CBD5E1")
DARK_SIDE = Side(border_style="thin", color="334155")
GRID_BORDER = Border(left=DARK_SIDE, right=DARK_SIDE, top=DARK_SIDE, bottom=DARK_SIDE)

FONT_TITLE = Font(name="Microsoft YaHei", size=16, bold=True, color="0F172A")
FONT_SUBTITLE = Font(name="Microsoft YaHei", size=10, bold=False, color="475569")
FONT_SEC = Font(name="Microsoft YaHei", size=11, bold=True, color="1E293B")
FONT_TH = Font(name="Microsoft YaHei", size=10, bold=True, color="FFFFFF")
FONT_TD = Font(name="Microsoft YaHei", size=10, bold=False, color="0F172A")
FONT_BOLD = Font(name="Microsoft YaHei", size=10, bold=True, color="0F172A")
FONT_RED = Font(name="Microsoft YaHei", size=11, bold=True, color="B91C1C")

FILL_HEADER = PatternFill(fill_type="solid", fgColor="1E293B")
FILL_SUBHEAD = PatternFill(fill_type="solid", fgColor="F1F5F9")
FILL_TOTAL = PatternFill(fill_type="solid", fgColor="FEF2F2")

ALIGN_CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
ALIGN_LEFT = Alignment(horizontal="left", vertical="center", wrap_text=True)
ALIGN_RIGHT = Alignment(horizontal="right", vertical="center", wrap_text=True)


# =========================================================================
# 1. Nesting & Parts Engineering Summary Excel (.xlsx)
# =========================================================================

def export_nesting_bom_xlsx(
    task_title: str,
    parts: List[Dict[str, Any]],
    groups: List[Dict[str, Any]],
) -> bytes:
    wb = openpyxl.Workbook()

    # Sheet 1: 钢板排版耗材汇总
    ws1 = wb.active
    ws1.title = "钢板排版耗材汇总"

    ws1.merge_cells("A1:K1")
    ws1["A1"] = f"钢板套料排版与耗材核算汇总表 — {task_title or '出图任务'}"
    ws1["A1"].font = FONT_TITLE
    ws1["A1"].alignment = ALIGN_CENTER
    ws1.row_dimensions[1].height = 34

    headers1 = [
        "材质分组",
        "板厚(mm)",
        "钢板序号",
        "钢板规格(mm)",
        "本板件数",
        "板材利用率(%)",
        "零件净重(kg)",
        "整板投料毛重(kg)",
        "余料/废料重(kg)",
        "切割总周长(m)",
        "穿孔总次数",
    ]
    ws1.append(headers1)
    for col_idx in range(1, len(headers1) + 1):
        c = ws1.cell(row=2, column=col_idx)
        c.font = FONT_TH
        c.fill = FILL_HEADER
        c.alignment = ALIGN_CENTER
        c.border = GRID_BORDER
    ws1.row_dimensions[2].height = 24

    parts_map = {p["id"]: p for p in parts}
    row_num = 3
    tot_parts = 0
    tot_net = 0.0
    tot_gross = 0.0
    tot_cut_m = 0.0
    tot_pierces = 0

    for g in groups:
        sw = float(g.get("sheet_width", 6000))
        sh = float(g.get("sheet_height", 1500))
        thk = float(g.get("thickness", 10))
        sheet_area = sw * sh
        sheet_gross_kg = sheet_area * thk * STEEL_DENSITY * 1e-6

        for s in g.get("sheets", []):
            pls = s.get("placements", [])
            net_kg = 0.0
            cut_mm = 0.0
            pierces = 0
            used_area = 0.0
            for pl in pls:
                pt = parts_map.get(pl["part_id"])
                if not pt:
                    continue
                net_kg += float(pt.get("weight_kg", 0))
                cut_mm += float(pt.get("cut_length_mm", 0))
                pierces += 1 + len(pt.get("holes") or [])
                used_area += float(pt.get("net_area_mm2", 0))

            util = round(100.0 * used_area / max(1.0, sheet_area), 2)
            scrap_kg = max(0.0, sheet_gross_kg - net_kg)
            vals = [
                g.get("material", ""),
                thk,
                f"钢板 #{s.get('sheet_index', 1)}",
                f"{int(sw)} × {int(sh)}",
                len(pls),
                util,
                round(net_kg, 2),
                round(sheet_gross_kg, 2),
                round(scrap_kg, 2),
                round(cut_mm / 1000.0, 2),
                pierces,
            ]
            ws1.append(vals)
            for col_idx in range(1, len(vals) + 1):
                c = ws1.cell(row=row_num, column=col_idx)
                c.font = FONT_TD
                c.border = GRID_BORDER
                c.alignment = ALIGN_RIGHT if col_idx >= 5 else ALIGN_CENTER
            ws1.row_dimensions[row_num].height = 21
            row_num += 1

            tot_parts += len(pls)
            tot_net += net_kg
            tot_gross += sheet_gross_kg
            tot_cut_m += cut_mm / 1000.0
            tot_pierces += pierces

    avg_util = round(100.0 * tot_net / max(0.001, tot_gross), 2) if tot_gross > 0 else 0.0
    sum_vals = [
        "合计 / 平均",
        "-",
        f"共 {row_num - 3} 张板",
        "-",
        tot_parts,
        avg_util,
        round(tot_net, 2),
        round(tot_gross, 2),
        round(max(0.0, tot_gross - tot_net), 2),
        round(tot_cut_m, 2),
        tot_pierces,
    ]
    ws1.append(sum_vals)
    for col_idx in range(1, len(sum_vals) + 1):
        c = ws1.cell(row=row_num, column=col_idx)
        c.font = FONT_BOLD
        c.fill = FILL_TOTAL
        c.border = GRID_BORDER
        c.alignment = ALIGN_RIGHT if col_idx >= 5 else ALIGN_CENTER
    ws1.row_dimensions[row_num].height = 24

    widths1 = [14, 11, 13, 16, 11, 15, 15, 17, 16, 15, 13]
    for i, w in enumerate(widths1, 1):
        ws1.column_dimensions[get_column_letter(i)].width = w

    # Sheet 2: 零件工程明细 BOM
    ws2 = wb.create_sheet(title="零件工程明细BOM")
    ws2.merge_cells("A1:L1")
    ws2["A1"] = f"CAD 单个零件核对确认工程明细表 (BOM) — {task_title or '出图任务'}"
    ws2["A1"].font = FONT_TITLE
    ws2["A1"].alignment = ALIGN_CENTER
    ws2.row_dimensions[1].height = 34

    headers2 = [
        "序号",
        "来源图纸",
        "零件名称",
        "材质",
        "板厚(mm)",
        "外形尺寸(mm)",
        "内孔数量",
        "单件净面积(cm²)",
        "切割周长(mm)",
        "单件理论重(kg)",
        "数量(件)",
        "总净重(kg)",
    ]
    ws2.append(headers2)
    for col_idx in range(1, len(headers2) + 1):
        c = ws2.cell(row=2, column=col_idx)
        c.font = FONT_TH
        c.fill = FILL_HEADER
        c.alignment = ALIGN_CENTER
        c.border = GRID_BORDER
    ws2.row_dimensions[2].height = 24

    active_parts = [p for p in parts if p.get("status") != "ignored"]
    for idx, p in enumerate(active_parts, 1):
        qty = int(p.get("quantity", 1))
        wt = float(p.get("weight_kg", 0))
        r_vals = [
            idx,
            p.get("source_filename") or "",
            p.get("name") or "",
            p.get("material") or "",
            float(p.get("thickness") or 0),
            f"{p.get('width_mm', 0)} × {p.get('height_mm', 0)}",
            len(p.get("holes") or []),
            round(float(p.get("net_area_mm2") or 0) / 100.0, 2),
            round(float(p.get("cut_length_mm") or 0), 1),
            round(wt, 3),
            qty,
            round(wt * qty, 2),
        ]
        ws2.append(r_vals)
        rn = idx + 2
        for col_idx in range(1, len(r_vals) + 1):
            c = ws2.cell(row=rn, column=col_idx)
            c.font = FONT_TD
            c.border = GRID_BORDER
            c.alignment = ALIGN_LEFT if col_idx in (2, 3) else (ALIGN_RIGHT if col_idx >= 7 else ALIGN_CENTER)
        ws2.row_dimensions[rn].height = 21

    widths2 = [7, 26, 24, 11, 11, 18, 10, 16, 15, 16, 11, 14]
    for i, w in enumerate(widths2, 1):
        ws2.column_dimensions[get_column_letter(i)].width = w

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


# =========================================================================
# 2. UNIFIED Commercial Table Renderer (100% Identical Format for Quote & Contract!)
# =========================================================================

UNIFIED_COL_WIDTHS = [7, 24, 21, 11, 8, 10, 12, 14, 15, 18]
UNIFIED_HEADERS = [
    "序号",
    "零件 / 项目名称",
    "规格尺寸 (mm)",
    "材质",
    "单位",
    "数量",
    "单重(kg)",
    "含税单价(元)",
    "含税金额(元)",
    "工艺 / 备注",
]


def _write_unified_commercial_tables(
    ws: Any,
    start_row: int,
    doc_obj: Dict[str, Any],
) -> int:
    """
    Renders the EXACT SAME 10-column commercial line-items table + optional equipment configuration table
    + subtotals, freight, discount, tax rate, and RMB uppercase grand total row for BOTH Quotation and Contract!
    Returns next available row index.
    """
    for i, w in enumerate(UNIFIED_COL_WIDTHS, 1):
        ws.column_dimensions[get_column_letter(i)].width = w

    r = start_row
    # Table Header
    for c_idx, h_text in enumerate(UNIFIED_HEADERS, 1):
        cell = ws.cell(row=r, column=c_idx, value=h_text)
        cell.font = FONT_TH
        cell.fill = FILL_HEADER
        cell.alignment = ALIGN_CENTER
        cell.border = GRID_BORDER
    ws.row_dimensions[r].height = 25
    r += 1

    items = doc_obj.get("items") or []
    for idx, it in enumerate(items, 1):
        vals = [
            idx,
            it.get("name") or "",
            it.get("spec") or "",
            it.get("material") or "",
            it.get("unit") or "件",
            float(it.get("quantity") or 0),
            round(float(it.get("unit_weight_kg") or 0), 3),
            round(float(it.get("unit_price") or 0), 2),
            round(float(it.get("amount") or 0), 2),
            it.get("remark") or "",
        ]
        for c_idx, val in enumerate(vals, 1):
            cell = ws.cell(row=r, column=c_idx, value=val)
            cell.font = FONT_TD
            cell.border = GRID_BORDER
            if c_idx in (2, 10):
                cell.alignment = ALIGN_LEFT
            elif c_idx in (6, 7, 8, 9):
                cell.alignment = ALIGN_RIGHT
                if c_idx in (8, 9):
                    cell.number_format = "#,##0.00"
            else:
                cell.alignment = ALIGN_CENTER
        ws.row_dimensions[r].height = 22
        r += 1

    # Parts Subtotal Row
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=8)
    ws.cell(row=r, column=1, value="加工零件明细小计").alignment = ALIGN_RIGHT
    ws.cell(row=r, column=9, value=round(float(doc_obj.get("subtotal_parts") or 0), 2)).number_format = "#,##0.00"
    ws.cell(row=r, column=9).alignment = ALIGN_RIGHT
    ws.cell(row=r, column=10, value=f"含 {doc_obj.get('tax_rate', 13)}% 增值税").alignment = ALIGN_LEFT
    for c_idx in range(1, 11):
        c = ws.cell(row=r, column=c_idx)
        c.font = FONT_BOLD
        c.fill = FILL_SUBHEAD
        c.border = GRID_BORDER
    ws.row_dimensions[r].height = 22
    r += 1

    # Equipment Configuration Table (if configured!)
    equip = doc_obj.get("equipment") or []
    include_eq = bool(doc_obj.get("include_equip_in_total"))
    if equip:
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=10)
        eq_title = (
            "配套设备清单（随单交付，金额计入总价）"
            if include_eq
            else "配套加工与质检设备配置清单（供方产线保障配置，不额外计费）"
        )
        t_cell = ws.cell(row=r, column=1, value=eq_title)
        t_cell.font = FONT_SEC
        t_cell.fill = FILL_SUBHEAD
        t_cell.alignment = ALIGN_LEFT
        for c_idx in range(1, 11):
            ws.cell(row=r, column=c_idx).border = GRID_BORDER
            ws.cell(row=r, column=c_idx).fill = FILL_SUBHEAD
        ws.row_dimensions[r].height = 23
        r += 1

        eq_headers = ["序号", "设备名称", "型号", "类别", "单位", "数量", "规格/加工参数", "单价(元)", "金额(元)", "备注"]
        for c_idx, h_text in enumerate(eq_headers, 1):
            cell = ws.cell(row=r, column=c_idx, value=h_text)
            cell.font = FONT_BOLD
            cell.fill = FILL_SUBHEAD
            cell.alignment = ALIGN_CENTER
            cell.border = GRID_BORDER
        ws.row_dimensions[r].height = 22
        r += 1

        for idx, eq in enumerate(equip, 1):
            vals = [
                idx,
                eq.get("name") or "",
                eq.get("model") or "",
                eq.get("category") or "",
                eq.get("unit") or "台",
                float(eq.get("quantity") or 1),
                eq.get("specs") or "",
                round(float(eq.get("unit_price") or 0), 2) if include_eq else 0.0,
                round(float(eq.get("amount") or 0), 2) if include_eq else 0.0,
                eq.get("remark") or "",
            ]
            for c_idx, val in enumerate(vals, 1):
                cell = ws.cell(row=r, column=c_idx, value=val)
                cell.font = FONT_TD
                cell.border = GRID_BORDER
                cell.alignment = ALIGN_RIGHT if c_idx in (6, 8, 9) else (ALIGN_LEFT if c_idx in (2, 7, 10) else ALIGN_CENTER)
                if c_idx in (8, 9):
                    cell.number_format = "#,##0.00"
            ws.row_dimensions[r].height = 21
            r += 1

    # Freight & Discount Row (if non-zero)
    freight = float(doc_obj.get("freight") or 0)
    discount = float(doc_obj.get("discount_amount") or 0)
    if freight != 0 or discount != 0:
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=8)
        ws.cell(row=r, column=1, value=f"运杂费: ¥{freight:.2f}   |   优惠减免: -¥{discount:.2f}").alignment = ALIGN_RIGHT
        ws.cell(row=r, column=9, value=round(freight - discount, 2)).number_format = "#,##0.00"
        ws.cell(row=r, column=9).alignment = ALIGN_RIGHT
        for c_idx in range(1, 11):
            c = ws.cell(row=r, column=c_idx)
            c.font = FONT_TD
            c.border = GRID_BORDER
        ws.row_dimensions[r].height = 21
        r += 1

    # Grand Total Row (Identical RMB Upper + Numeric Total)
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=2)
    ws.cell(row=r, column=1, value="价税合计（人民币大写）").alignment = ALIGN_CENTER
    ws.merge_cells(start_row=r, start_column=3, end_row=r, end_column=7)
    ws.cell(row=r, column=3, value=doc_obj.get("total_amount_cn") or "零元整").alignment = ALIGN_LEFT
    ws.cell(row=r, column=8, value="小写合计:").alignment = ALIGN_RIGHT
    tot_cell = ws.cell(row=r, column=9, value=round(float(doc_obj.get("total_amount") or 0), 2))
    tot_cell.number_format = "¥#,##0.00"
    tot_cell.alignment = ALIGN_RIGHT
    ws.cell(row=r, column=10, value=f"含 {doc_obj.get('tax_rate', 13)}% 税").alignment = ALIGN_CENTER

    for c_idx in range(1, 11):
        c = ws.cell(row=r, column=c_idx)
        c.font = FONT_RED if c_idx in (3, 9) else FONT_BOLD
        c.fill = FILL_TOTAL
        c.border = GRID_BORDER
    ws.row_dimensions[r].height = 27
    return r + 1


def export_quotation_xlsx(quote: Dict[str, Any]) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "正式报价单"

    sup = quote.get("supplier_info") or {}
    ws.merge_cells("A1:J1")
    ws["A1"] = f"{sup.get('company_name') or '供方单位'} — 产 品 报 价 单"
    ws["A1"].font = FONT_TITLE
    ws["A1"].alignment = ALIGN_CENTER
    ws.row_dimensions[1].height = 34

    info_rows = [
        ("客户名称（需方）：", quote.get("customer_name") or "", "报价单号：", quote.get("quote_no") or ""),
        ("客户联系人/电话：", f"{quote.get('customer_contact') or ''}  {quote.get('customer_phone') or ''}", "报价日期：", quote.get("quote_date") or ""),
        ("项目名称：", quote.get("project_name") or "", "有效期至：", quote.get("valid_until") or ""),
    ]
    r = 2
    for l1, v1, l2, v2 in info_rows:
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=2)
        ws.cell(row=r, column=1, value=l1).font = FONT_BOLD
        ws.merge_cells(start_row=r, start_column=3, end_row=r, end_column=6)
        ws.cell(row=r, column=3, value=v1).font = FONT_TD
        ws.cell(row=r, column=7, value=l2).font = FONT_BOLD
        ws.merge_cells(start_row=r, start_column=8, end_row=r, end_column=10)
        ws.cell(row=r, column=8, value=v2).font = FONT_TD
        ws.row_dimensions[r].height = 20
        r += 1

    r += 1
    r = _write_unified_commercial_tables(ws, r, quote)
    r += 1

    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=10)
    ws.cell(row=r, column=1, value="报价说明与条款：").font = FONT_SEC
    r += 1

    ws.merge_cells(start_row=r, start_column=1, end_row=r + 2, end_column=10)
    t_cell = ws.cell(row=r, column=1, value=quote.get("terms_text") or "")
    t_cell.font = FONT_TD
    t_cell.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
    for rr in range(r, r + 3):
        ws.row_dimensions[rr].height = 19
    r += 4

    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=5)
    ws.cell(row=r, column=1, value=f"供方（盖章）：{sup.get('company_name') or ''}").font = FONT_BOLD
    ws.merge_cells(start_row=r, start_column=6, end_row=r, end_column=10)
    ws.cell(row=r, column=6, value=f"需方确认（签字/盖章）：{quote.get('customer_name') or ''}").font = FONT_BOLD
    r += 1
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=5)
    ws.cell(row=r, column=1, value=f"经办人：{sup.get('company_contact') or ''}   电话：{sup.get('company_phone') or ''}").font = FONT_TD
    ws.merge_cells(start_row=r, start_column=6, end_row=r, end_column=10)
    ws.cell(row=r, column=6, value="确认日期：        年    月    日").font = FONT_TD

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def export_contract_xlsx(contract: Dict[str, Any]) -> bytes:
    """
    Exports formal Contract (.xlsx) whose central items & equipment table has 100% IDENTICAL format
    to `export_quotation_xlsx`, with automatically converted buyer/seller header, contract clauses, and seal blocks.
    """
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "购销加工合同"

    buyer = contract.get("buyer_info") or {}
    seller = contract.get("seller_info") or {}

    ws.merge_cells("A1:J1")
    ws["A1"] = contract.get("contract_title") or "产品购销及钢板下料加工合同"
    ws["A1"].font = FONT_TITLE
    ws["A1"].alignment = ALIGN_CENTER
    ws.row_dimensions[1].height = 36

    meta_rows = [
        ("甲方（需方）：", buyer.get("name") or "", "合同编号：", contract.get("contract_no") or ""),
        ("乙方（供方）：", seller.get("name") or "", "关联报价单：", contract.get("quote_no") or ""),
        ("工程/项目名称：", contract.get("project_name") or "", "签订日期/地点：", f"{contract.get('sign_date') or ''} / {contract.get('sign_place') or ''}"),
    ]
    r = 2
    for l1, v1, l2, v2 in meta_rows:
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=2)
        ws.cell(row=r, column=1, value=l1).font = FONT_BOLD
        ws.merge_cells(start_row=r, start_column=3, end_row=r, end_column=6)
        ws.cell(row=r, column=3, value=v1).font = FONT_TD
        ws.cell(row=r, column=7, value=l2).font = FONT_BOLD
        ws.merge_cells(start_row=r, start_column=8, end_row=r, end_column=10)
        ws.cell(row=r, column=8, value=v2).font = FONT_TD
        ws.row_dimensions[r].height = 20
        r += 1

    r += 1
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=10)
    ws.cell(row=r, column=1, value="一、产品明细、设备配置与价款（表格格式与确认报价单一致）：").font = FONT_SEC
    ws.row_dimensions[r].height = 22
    r += 1

    # Call the EXACT SAME unified table writer as Quotation!
    r = _write_unified_commercial_tables(ws, r, contract)
    r += 1

    clauses = contract.get("clauses") or {}
    clause_lines = [
        ("二、交货期限：", clauses.get("delivery_time") or ""),
        ("三、交货地点与运输：", clauses.get("delivery_place") or ""),
        ("四、结算与付款方式：", clauses.get("payment_terms") or ""),
        ("五、质量标准与验收：", clauses.get("quality_terms") or ""),
        ("六、违约责任与争议解决：", clauses.get("dispute_terms") or ""),
    ]
    for title, body in clause_lines:
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=10)
        c = ws.cell(row=r, column=1, value=f"{title}{body}")
        c.font = FONT_TD
        c.alignment = ALIGN_LEFT
        ws.row_dimensions[r].height = 22
        r += 1

    r += 1
    sign_rows = [
        (f"甲方（盖章）：{buyer.get('name') or ''}", f"乙方（盖章）：{seller.get('name') or ''}"),
        (f"委托代理人：{buyer.get('contact') or ''}   电话：{buyer.get('phone') or ''}", f"委托代理人：{seller.get('contact') or ''}   电话：{seller.get('phone') or ''}"),
        (f"地址：{buyer.get('address') or ''}", f"地址：{seller.get('address') or ''}"),
        (f"税号：{buyer.get('tax_no') or ''}", f"税号：{seller.get('tax_no') or ''}"),
        (f"开户行及账号：{buyer.get('bank') or ''}", f"开户行及账号：{seller.get('bank') or ''}"),
        (f"签署日期：{contract.get('sign_date') or ''}", f"签署日期：{contract.get('sign_date') or ''}"),
    ]
    for left_txt, right_txt in sign_rows:
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=5)
        ws.merge_cells(start_row=r, start_column=6, end_row=r, end_column=10)
        c1 = ws.cell(row=r, column=1, value=left_txt)
        c2 = ws.cell(row=r, column=6, value=right_txt)
        c1.font = FONT_BOLD if "盖章" in left_txt else FONT_TD
        c2.font = FONT_BOLD if "盖章" in right_txt else FONT_TD
        c1.border = GRID_BORDER
        c2.border = GRID_BORDER
        for k in range(1, 11):
            ws.cell(row=r, column=k).border = GRID_BORDER
        ws.row_dimensions[r].height = 22
        r += 1

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
