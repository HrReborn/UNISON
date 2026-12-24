from __future__ import annotations

import datetime
import json
import os
import sqlite3
import sys
import uuid
from typing import Any, Dict, List, Optional


def get_persistent_data_dir() -> str:
    """
    Store SQLite DB and archived drawings in a persistent directory:
    - When packaged as Windows .exe: `<exe_dir>/data`
    - When running from source: `demo/data`
    """
    if getattr(sys, "frozen", False):
        base = os.path.dirname(os.path.abspath(sys.executable))
    else:
        base = os.path.dirname(os.path.abspath(__file__))
    data_dir = os.path.join(base, "data")
    os.makedirs(os.path.join(data_dir, "files"), exist_ok=True)
    return data_dir


DB_PATH = os.path.join(get_persistent_data_dir(), "unison_cad.db")


def _now_str() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _today_compact() -> str:
    return datetime.datetime.now().strftime("%Y%m%d")


def amount_to_rmb_upper(amount: float) -> str:
    """Convert numeric RMB amount to standard Chinese financial uppercase."""
    if amount < 0:
        return "负" + amount_to_rmb_upper(-amount)
    val = round(float(amount) + 1e-9, 2)
    if val == 0:
        return "零元整"

    digits = "零壹贰叁肆伍陆柒捌玖"
    int_units = ["", "拾", "佰", "仟"]
    sec_units = ["", "万", "亿", "兆"]

    cents = int(round(val * 100))
    int_part = cents // 100
    frac_part = cents % 100
    jiao = frac_part // 10
    fen = frac_part % 10

    res = ""
    if int_part > 0:
        s_int = str(int_part)
        # Split into 4-digit groups from right
        groups = []
        while s_int:
            groups.append(s_int[-4:])
            s_int = s_int[:-4]

        zero_flag = False
        for g_idx in range(len(groups) - 1, -1, -1):
            grp = groups[g_idx]
            grp_val = int(grp)
            if grp_val == 0:
                zero_flag = True
                continue
            if (zero_flag or (len(grp) == 4 and grp[0] == "0")) and res:
                res += "零"
            zero_flag = False

            grp_len = len(grp)
            inner_zero = False
            started = False
            for i, ch in enumerate(grp):
                d = int(ch)
                pos = grp_len - 1 - i
                if d == 0:
                    if started:
                        inner_zero = True
                else:
                    if inner_zero:
                        res += "零"
                        inner_zero = False
                    res += digits[d] + int_units[pos]
                    started = True
            res += sec_units[g_idx]

        res += "元"

    if frac_part == 0:
        res += "整"
    else:
        if jiao > 0:
            res += digits[jiao] + "角"
        elif int_part > 0:
            res += "零"
        if fen > 0:
            res += digits[fen] + "分"

    return res


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    conn = _connect()
    cur = conn.cursor()

    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS tasks (
            id TEXT PRIMARY KEY,
            task_no TEXT NOT NULL,
            title TEXT NOT NULL,
            customer_name TEXT DEFAULT '',
            status TEXT DEFAULT 'draft',
            files_json TEXT NOT NULL,
            parts_json TEXT NOT NULL,
            nesting_json TEXT DEFAULT '{}',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS quote_templates (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            is_default INTEGER DEFAULT 0,
            company_name TEXT DEFAULT '',
            company_contact TEXT DEFAULT '',
            company_phone TEXT DEFAULT '',
            company_address TEXT DEFAULT '',
            company_bank TEXT DEFAULT '',
            company_tax_no TEXT DEFAULT '',
            tax_rate REAL DEFAULT 13.0,
            weight_mode TEXT DEFAULT 'gross',
            loss_factor REAL DEFAULT 1.15,
            material_prices_json TEXT NOT NULL,
            cut_price_per_m_mm REAL DEFAULT 0.18,
            pierce_price REAL DEFAULT 0.5,
            profit_margin_pct REAL DEFAULT 12.0,
            default_freight REAL DEFAULT 0.0,
            valid_days INTEGER DEFAULT 15,
            quote_terms TEXT DEFAULT '',
            contract_terms_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS equipment_catalog (
            id TEXT PRIMARY KEY,
            category TEXT NOT NULL,
            name TEXT NOT NULL,
            model TEXT DEFAULT '',
            specs TEXT DEFAULT '',
            unit TEXT DEFAULT '台',
            unit_price REAL DEFAULT 0.0,
            remark TEXT DEFAULT '',
            sort_order INTEGER DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS equipment_presets (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            description TEXT DEFAULT '',
            include_in_total INTEGER DEFAULT 0,
            items_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS quotations (
            id TEXT PRIMARY KEY,
            quote_no TEXT NOT NULL,
            task_id TEXT DEFAULT '',
            template_id TEXT DEFAULT '',
            template_name TEXT DEFAULT '',
            customer_name TEXT NOT NULL,
            customer_contact TEXT DEFAULT '',
            customer_phone TEXT DEFAULT '',
            customer_address TEXT DEFAULT '',
            project_name TEXT DEFAULT '',
            quote_date TEXT NOT NULL,
            valid_until TEXT DEFAULT '',
            tax_rate REAL DEFAULT 13.0,
            freight REAL DEFAULT 0.0,
            discount_amount REAL DEFAULT 0.0,
            include_equip_in_total INTEGER DEFAULT 0,
            items_json TEXT NOT NULL,
            equipment_json TEXT NOT NULL,
            nesting_summary_json TEXT DEFAULT '{}',
            supplier_info_json TEXT NOT NULL,
            subtotal_parts REAL DEFAULT 0.0,
            subtotal_equip REAL DEFAULT 0.0,
            total_amount REAL DEFAULT 0.0,
            total_amount_cn TEXT DEFAULT '',
            terms_text TEXT DEFAULT '',
            status TEXT DEFAULT '已保存',
            linked_contract_id TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS contracts (
            id TEXT PRIMARY KEY,
            contract_no TEXT NOT NULL,
            quote_id TEXT DEFAULT '',
            quote_no TEXT DEFAULT '',
            task_id TEXT DEFAULT '',
            contract_title TEXT NOT NULL,
            project_name TEXT DEFAULT '',
            sign_date TEXT NOT NULL,
            sign_place TEXT DEFAULT '',
            buyer_info_json TEXT NOT NULL,
            seller_info_json TEXT NOT NULL,
            tax_rate REAL DEFAULT 13.0,
            freight REAL DEFAULT 0.0,
            discount_amount REAL DEFAULT 0.0,
            include_equip_in_total INTEGER DEFAULT 0,
            items_json TEXT NOT NULL,
            equipment_json TEXT NOT NULL,
            subtotal_parts REAL DEFAULT 0.0,
            subtotal_equip REAL DEFAULT 0.0,
            total_amount REAL DEFAULT 0.0,
            total_amount_cn TEXT DEFAULT '',
            clauses_json TEXT NOT NULL,
            status TEXT DEFAULT '待签署',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )

    # Seed default quotation templates if empty
    cur.execute("SELECT COUNT(*) FROM quote_templates")
    if cur.fetchone()[0] == 0:
        default_mat_prices = {
            "Q235B": 4.20,
            "Q345R": 5.10,
            "Q355B": 4.65,
            "Q355D": 4.85,
            "Q355NB": 4.95,
            "45#": 5.30,
            "304": 16.80,
            "316L": 24.50,
        }
        default_contract_terms = {
            "delivery_time": "合同生效且收到预付款后 7 个工作日内交货。",
            "delivery_place": "需方指定工厂仓库（含包装运输）。",
            "payment_terms": "合同签订后预付总货款的 30%，发货前付清 70% 尾款；供方开具 13% 增值税专用发票。",
            "quality_terms": "按需方确认之 CAD 图纸尺寸及国家相关公差标准（GB/T 1804-m）执行，切口去毛刺修棱。",
            "dispute_terms": "如发生争议双方友好协商解决，协商不成提交供方所在地人民法院诉讼解决。",
        }
        now = _now_str()
        templates_seed = [
            (
                "tpl-standard-gross",
                "标准激光/火焰下料报价模板（按排料钢板耗材分摊）",
                1,
                "优尼森精密制造科技有限公司",
                "张经理",
                "138-0000-8888",
                "江苏省苏州市工业园区智能制造产业园 8 号",
                "中国工商银行苏州工业园区支行 6222000012345678",
                "91320594MA1X00000X",
                13.0,
                "gross",
                1.12,
                json.dumps(default_mat_prices, ensure_ascii=False),
                0.18,
                0.50,
                12.0,
                0.0,
                15,
                "1. 以上单价含 13% 增值税专用发票，材料成本已结合套料利用率折算；\n2. 报价有效期 15 天，钢材市场价格大幅波动（±3%以上）时双方另行确认；\n3. 加工过程严格按确认后的单个零件 CAD 图执行。",
                json.dumps(default_contract_terms, ensure_ascii=False),
                now,
            ),
            (
                "tpl-heavy-net",
                "重型厚板/电机定子结构件精加工模板（按净重+损耗系数）",
                0,
                "优尼森精密制造科技有限公司",
                "张经理",
                "138-0000-8888",
                "江苏省苏州市工业园区智能制造产业园 8 号",
                "中国工商银行苏州工业园区支行 6222000012345678",
                "91320594MA1X00000X",
                13.0,
                "net",
                1.18,
                json.dumps(default_mat_prices, ensure_ascii=False),
                0.24,
                0.80,
                15.0,
                500.0,
                15,
                "1. 本报价适用于 ≥25mm 厚板及定子压圈类结构件，含修棱去毛刺与尺寸全检；\n2. 含 13% 增值税，默认按理论净重 × 1.18 材料损耗系数核算。",
                json.dumps(default_contract_terms, ensure_ascii=False),
                now,
            ),
        ]
        cur.executemany(
            """
            INSERT INTO quote_templates (
                id, name, is_default, company_name, company_contact, company_phone,
                company_address, company_bank, company_tax_no, tax_rate, weight_mode,
                loss_factor, material_prices_json, cut_price_per_m_mm, pierce_price,
                profit_margin_pct, default_freight, valid_days, quote_terms,
                contract_terms_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            templates_seed,
        )

    # Seed equipment catalog & presets if empty
    cur.execute("SELECT COUNT(*) FROM equipment_catalog")
    if cur.fetchone()[0] == 0:
        equip_seed = [
            ("eq-1", "加工产线设备", "大幅面万瓦光纤激光切割机", "G6025-12000W", "幅面 6000×2500mm · 碳钢 0.5-40mm", "台", 0.0, "主下料设备", 1),
            ("eq-2", "加工产线设备", "龙门数控火焰/等离子切割机", "CNC-40120", "幅面 12000×4000mm · 特厚板 20-150mm", "台", 0.0, "厚板割板专机", 2),
            ("eq-3", "加工产线设备", "电液伺服数控折弯机", "WC67K-400T/4000", "压力 400T · 折弯长度 4000mm", "台", 0.0, "成型工序", 3),
            ("eq-4", "加工产线设备", "精密宽砂带去毛刺矫平机", "SGP-1300", "自动修棱去氧化皮 · Ra≤3.2", "台", 0.0, "表面与修棱处理", 4),
            ("eq-5", "检测与辅助设备", "超声波探伤及影像三坐标测量组", "UT-3D800", "厚板内部探伤及孔距 ±0.05mm 全检", "套", 0.0, "质检保障设备", 5),
            ("eq-6", "随单交付配套设备", "定制焊接/装配定位工装夹具", "JIG-CUSTOM", "按客户零件图定制配套", "套", 1800.0, "可计入合同总价", 6),
            ("eq-7", "随单交付配套设备", "高强度紧固螺栓与吊装附件包", "GB/T 8.8级配套", "含防松垫圈及防锈木箱托盘", "套", 450.0, "随货交付配件", 7),
        ]
        cur.executemany(
            """
            INSERT INTO equipment_catalog (id, category, name, model, specs, unit, unit_price, remark, sort_order)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            equip_seed,
        )

        now = _now_str()
        presets_seed = [
            (
                "preset-laser",
                "中薄板激光下料+去毛刺标准设备配置",
                "适用于 ≤25mm 割板件（作为供方加工产线能力清单附表，不额外计费）",
                0,
                json.dumps(
                    [
                        {"equip_id": "eq-1", "category": "加工产线设备", "name": "大幅面万瓦光纤激光切割机", "model": "G6025-12000W", "specs": "幅面 6000×2500mm · 碳钢 0.5-40mm", "unit": "台", "quantity": 2, "unit_price": 0.0, "remark": "主力激光切割"},
                        {"equip_id": "eq-4", "category": "加工产线设备", "name": "精密宽砂带去毛刺矫平机", "model": "SGP-1300", "specs": "自动修棱去氧化皮 · Ra≤3.2", "unit": "台", "quantity": 1, "unit_price": 0.0, "remark": "修棱去毛刺"},
                        {"equip_id": "eq-5", "category": "检测与辅助设备", "name": "超声波探伤及影像三坐标测量组", "model": "UT-3D800", "specs": "孔距 ±0.05mm 全检", "unit": "套", "quantity": 1, "unit_price": 0.0, "remark": "出厂检验"},
                    ],
                    ensure_ascii=False,
                ),
                now,
            ),
            (
                "preset-heavy",
                "特厚板火焰切割+探伤产线设备配置",
                "适用于 25-100mm 定子键坯/重型结构件加工",
                0,
                json.dumps(
                    [
                        {"equip_id": "eq-2", "category": "加工产线设备", "name": "龙门数控火焰/等离子切割机", "model": "CNC-40120", "specs": "特厚板 20-150mm", "unit": "台", "quantity": 2, "unit_price": 0.0, "remark": "厚板数控下料"},
                        {"equip_id": "eq-4", "category": "加工产线设备", "name": "精密宽砂带去毛刺矫平机", "model": "SGP-1300", "specs": "修棱打磨", "unit": "台", "quantity": 1, "unit_price": 0.0, "remark": "边缘打磨"},
                        {"equip_id": "eq-5", "category": "检测与辅助设备", "name": "超声波探伤及影像三坐标测量组", "model": "UT-3D800", "specs": "厚板探伤全检", "unit": "套", "quantity": 1, "unit_price": 0.0, "remark": "探伤质检"},
                    ],
                    ensure_ascii=False,
                ),
                now,
            ),
            (
                "preset-turnkey",
                "随单交付工装夹具与紧固附件配套包（计入总价）",
                "随零件一同交付给客户的工装与包装紧固件，金额自动计入报价/合同总价",
                1,
                json.dumps(
                    [
                        {"equip_id": "eq-6", "category": "随单交付配套设备", "name": "定制焊接/装配定位工装夹具", "model": "JIG-CUSTOM", "specs": "按图纸定制配套", "unit": "套", "quantity": 1, "unit_price": 1800.0, "remark": "随货交付"},
                        {"equip_id": "eq-7", "category": "随单交付配套设备", "name": "高强度紧固螺栓与吊装附件包", "model": "GB/T 8.8级配套", "specs": "含防锈托盘包装", "unit": "套", "quantity": 1, "unit_price": 450.0, "remark": "随货交付"},
                    ],
                    ensure_ascii=False,
                ),
                now,
            ),
        ]
        cur.executemany(
            """
            INSERT INTO equipment_presets (id, name, description, include_in_total, items_json, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            presets_seed,
        )

    conn.commit()
    conn.close()


def _next_serial_no(prefix: str, table: str, col: str) -> str:
    day = _today_compact()
    pattern = f"{prefix}-{day}-%"
    conn = _connect()
    cur = conn.cursor()
    cur.execute(f"SELECT COUNT(*) FROM {table} WHERE {col} LIKE ?", (pattern,))
    cnt = cur.fetchone()[0] + 1
    conn.close()
    return f"{prefix}-{day}-{cnt:03d}"


# -------------------- Settings --------------------
def get_setting(key: str, default: str = "") -> str:
    conn = _connect()
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    conn.close()
    return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    conn = _connect()
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()
    conn.close()


# -------------------- Tasks Persistence --------------------
def save_task_record(task_data: Dict[str, Any]) -> Dict[str, Any]:
    conn = _connect()
    now = _now_str()
    tid = task_data.get("id") or f"task-{uuid.uuid4().hex[:10]}"
    existing = conn.execute("SELECT id, task_no, created_at FROM tasks WHERE id = ?", (tid,)).fetchone()
    task_no = existing["task_no"] if existing else (task_data.get("task_no") or _next_serial_no("TSK", "tasks", "task_no"))
    created_at = existing["created_at"] if existing else now

    title = task_data.get("title") or "未命名出图任务"
    customer_name = task_data.get("customer_name") or ""
    status = task_data.get("status") or "已保存"
    files_json = json.dumps(task_data.get("files", []), ensure_ascii=False)
    parts_json = json.dumps(task_data.get("parts", []), ensure_ascii=False)
    nesting_json = json.dumps(task_data.get("nesting", {}), ensure_ascii=False)

    conn.execute(
        """
        INSERT INTO tasks (id, task_no, title, customer_name, status, files_json, parts_json, nesting_json, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            title = excluded.title,
            customer_name = excluded.customer_name,
            status = excluded.status,
            files_json = excluded.files_json,
            parts_json = excluded.parts_json,
            nesting_json = excluded.nesting_json,
            updated_at = excluded.updated_at
        """,
        (tid, task_no, title, customer_name, status, files_json, parts_json, nesting_json, created_at, now),
    )
    conn.commit()
    conn.close()
    return get_task_record(tid)  # type: ignore


def list_task_records(keyword: str = "") -> List[Dict[str, Any]]:
    conn = _connect()
    if keyword.strip():
        kw = f"%{keyword.strip()}%"
        rows = conn.execute(
            "SELECT * FROM tasks WHERE task_no LIKE ? OR title LIKE ? OR customer_name LIKE ? ORDER BY updated_at DESC LIMIT 100",
            (kw, kw, kw),
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM tasks ORDER BY updated_at DESC LIMIT 100").fetchall()
    conn.close()
    out = []
    for r in rows:
        files = json.loads(r["files_json"] or "[]")
        parts = json.loads(r["parts_json"] or "[]")
        out.append(
            {
                "id": r["id"],
                "task_no": r["task_no"],
                "title": r["title"],
                "customer_name": r["customer_name"],
                "status": r["status"],
                "file_count": len(files),
                "part_count": len(parts),
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
            }
        )
    return out


def get_task_record(task_id: str) -> Optional[Dict[str, Any]]:
    conn = _connect()
    r = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    conn.close()
    if not r:
        return None
    return {
        "id": r["id"],
        "task_no": r["task_no"],
        "title": r["title"],
        "customer_name": r["customer_name"],
        "status": r["status"],
        "files": json.loads(r["files_json"] or "[]"),
        "parts": json.loads(r["parts_json"] or "[]"),
        "nesting": json.loads(r["nesting_json"] or "{}"),
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }


def delete_task_record(task_id: str) -> None:
    conn = _connect()
    conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
    conn.commit()
    conn.close()


# -------------------- Quote Templates --------------------
def _deserialize_template(r: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": r["id"],
        "name": r["name"],
        "is_default": bool(r["is_default"]),
        "company_name": r["company_name"],
        "company_contact": r["company_contact"],
        "company_phone": r["company_phone"],
        "company_address": r["company_address"],
        "company_bank": r["company_bank"],
        "company_tax_no": r["company_tax_no"],
        "tax_rate": r["tax_rate"],
        "weight_mode": r["weight_mode"],
        "loss_factor": r["loss_factor"],
        "material_prices": json.loads(r["material_prices_json"] or "{}"),
        "cut_price_per_m_mm": r["cut_price_per_m_mm"],
        "pierce_price": r["pierce_price"],
        "profit_margin_pct": r["profit_margin_pct"],
        "default_freight": r["default_freight"],
        "valid_days": r["valid_days"],
        "quote_terms": r["quote_terms"],
        "contract_terms": json.loads(r["contract_terms_json"] or "{}"),
        "updated_at": r["updated_at"],
    }


def list_quote_templates() -> List[Dict[str, Any]]:
    conn = _connect()
    rows = conn.execute("SELECT * FROM quote_templates ORDER BY is_default DESC, updated_at DESC").fetchall()
    conn.close()
    return [_deserialize_template(r) for r in rows]


def save_quote_template(tpl: Dict[str, Any]) -> Dict[str, Any]:
    conn = _connect()
    tid = tpl.get("id") or f"tpl-{uuid.uuid4().hex[:8]}"
    now = _now_str()
    is_def = 1 if tpl.get("is_default") else 0
    if is_def:
        conn.execute("UPDATE quote_templates SET is_default = 0")
    conn.execute(
        """
        INSERT INTO quote_templates (
            id, name, is_default, company_name, company_contact, company_phone,
            company_address, company_bank, company_tax_no, tax_rate, weight_mode,
            loss_factor, material_prices_json, cut_price_per_m_mm, pierce_price,
            profit_margin_pct, default_freight, valid_days, quote_terms,
            contract_terms_json, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            name = excluded.name,
            is_default = excluded.is_default,
            company_name = excluded.company_name,
            company_contact = excluded.company_contact,
            company_phone = excluded.company_phone,
            company_address = excluded.company_address,
            company_bank = excluded.company_bank,
            company_tax_no = excluded.company_tax_no,
            tax_rate = excluded.tax_rate,
            weight_mode = excluded.weight_mode,
            loss_factor = excluded.loss_factor,
            material_prices_json = excluded.material_prices_json,
            cut_price_per_m_mm = excluded.cut_price_per_m_mm,
            pierce_price = excluded.pierce_price,
            profit_margin_pct = excluded.profit_margin_pct,
            default_freight = excluded.default_freight,
            valid_days = excluded.valid_days,
            quote_terms = excluded.quote_terms,
            contract_terms_json = excluded.contract_terms_json,
            updated_at = excluded.updated_at
        """,
        (
            tid,
            tpl.get("name") or "自定义报价模板",
            is_def,
            tpl.get("company_name") or "",
            tpl.get("company_contact") or "",
            tpl.get("company_phone") or "",
            tpl.get("company_address") or "",
            tpl.get("company_bank") or "",
            tpl.get("company_tax_no") or "",
            float(tpl.get("tax_rate", 13.0)),
            tpl.get("weight_mode") or "gross",
            float(tpl.get("loss_factor", 1.15)),
            json.dumps(tpl.get("material_prices") or {}, ensure_ascii=False),
            float(tpl.get("cut_price_per_m_mm", 0.18)),
            float(tpl.get("pierce_price", 0.5)),
            float(tpl.get("profit_margin_pct", 12.0)),
            float(tpl.get("default_freight", 0.0)),
            int(tpl.get("valid_days", 15)),
            tpl.get("quote_terms") or "",
            json.dumps(tpl.get("contract_terms") or {}, ensure_ascii=False),
            now,
        ),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM quote_templates WHERE id = ?", (tid,)).fetchone()
    conn.close()
    return _deserialize_template(row)


def delete_quote_template(tid: str) -> None:
    conn = _connect()
    conn.execute("DELETE FROM quote_templates WHERE id = ?", (tid,))
    conn.commit()
    conn.close()


# -------------------- Equipment Catalog & Presets --------------------
def list_equipment_catalog() -> List[Dict[str, Any]]:
    conn = _connect()
    rows = conn.execute("SELECT * FROM equipment_catalog ORDER BY sort_order ASC, name ASC").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def save_equipment_item(item: Dict[str, Any]) -> Dict[str, Any]:
    conn = _connect()
    eid = item.get("id") or f"eq-{uuid.uuid4().hex[:8]}"
    conn.execute(
        """
        INSERT INTO equipment_catalog (id, category, name, model, specs, unit, unit_price, remark, sort_order)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            category = excluded.category,
            name = excluded.name,
            model = excluded.model,
            specs = excluded.specs,
            unit = excluded.unit,
            unit_price = excluded.unit_price,
            remark = excluded.remark
        """,
        (
            eid,
            item.get("category") or "加工产线设备",
            item.get("name") or "未命名设备",
            item.get("model") or "",
            item.get("specs") or "",
            item.get("unit") or "台",
            float(item.get("unit_price") or 0.0),
            item.get("remark") or "",
            int(item.get("sort_order") or 99),
        ),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM equipment_catalog WHERE id = ?", (eid,)).fetchone()
    conn.close()
    return dict(row)


def delete_equipment_item(eid: str) -> None:
    conn = _connect()
    conn.execute("DELETE FROM equipment_catalog WHERE id = ?", (eid,))
    conn.commit()
    conn.close()


def list_equipment_presets() -> List[Dict[str, Any]]:
    conn = _connect()
    rows = conn.execute("SELECT * FROM equipment_presets ORDER BY updated_at DESC").fetchall()
    conn.close()
    return [
        {
            "id": r["id"],
            "name": r["name"],
            "description": r["description"],
            "include_in_total": bool(r["include_in_total"]),
            "items": json.loads(r["items_json"] or "[]"),
            "updated_at": r["updated_at"],
        }
        for r in rows
    ]


def save_equipment_preset(preset: Dict[str, Any]) -> Dict[str, Any]:
    conn = _connect()
    pid = preset.get("id") or f"preset-{uuid.uuid4().hex[:8]}"
    now = _now_str()
    conn.execute(
        """
        INSERT INTO equipment_presets (id, name, description, include_in_total, items_json, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            name = excluded.name,
            description = excluded.description,
            include_in_total = excluded.include_in_total,
            items_json = excluded.items_json,
            updated_at = excluded.updated_at
        """,
        (
            pid,
            preset.get("name") or "设备清单预设",
            preset.get("description") or "",
            1 if preset.get("include_in_total") else 0,
            json.dumps(preset.get("items") or [], ensure_ascii=False),
            now,
        ),
    )
    conn.commit()
    conn.close()
    return next(p for p in list_equipment_presets() if p["id"] == pid)


# -------------------- Quotations (Save & History Query) --------------------
def _recalc_commercial_totals(payload: Dict[str, Any]) -> Dict[str, Any]:
    items = payload.get("items") or []
    equip = payload.get("equipment") or []
    include_equip = bool(payload.get("include_equip_in_total"))
    freight = float(payload.get("freight") or 0.0)
    discount = float(payload.get("discount_amount") or 0.0)

    subtotal_parts = 0.0
    for idx, it in enumerate(items):
        it["seq"] = idx + 1
        qty = float(it.get("quantity") or 0)
        up = float(it.get("unit_price") or 0.0)
        amt = round(qty * up, 2)
        it["amount"] = amt
        subtotal_parts += amt

    subtotal_equip = 0.0
    for idx, eq in enumerate(equip):
        eq["seq"] = idx + 1
        qty = float(eq.get("quantity") or 0)
        up = float(eq.get("unit_price") or 0.0)
        amt = round(qty * up, 2)
        eq["amount"] = amt
        subtotal_equip += amt

    total = subtotal_parts + (subtotal_equip if include_equip else 0.0) + freight - discount
    total = round(max(0.0, total), 2)

    payload["subtotal_parts"] = round(subtotal_parts, 2)
    payload["subtotal_equip"] = round(subtotal_equip, 2)
    payload["total_amount"] = total
    payload["total_amount_cn"] = amount_to_rmb_upper(total)
    return payload


def _deserialize_quotation(r: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": r["id"],
        "quote_no": r["quote_no"],
        "task_id": r["task_id"],
        "template_id": r["template_id"],
        "template_name": r["template_name"],
        "customer_name": r["customer_name"],
        "customer_contact": r["customer_contact"],
        "customer_phone": r["customer_phone"],
        "customer_address": r["customer_address"],
        "project_name": r["project_name"],
        "quote_date": r["quote_date"],
        "valid_until": r["valid_until"],
        "tax_rate": r["tax_rate"],
        "freight": r["freight"],
        "discount_amount": r["discount_amount"],
        "include_equip_in_total": bool(r["include_equip_in_total"]),
        "items": json.loads(r["items_json"] or "[]"),
        "equipment": json.loads(r["equipment_json"] or "[]"),
        "nesting_summary": json.loads(r["nesting_summary_json"] or "{}"),
        "supplier_info": json.loads(r["supplier_info_json"] or "{}"),
        "subtotal_parts": r["subtotal_parts"],
        "subtotal_equip": r["subtotal_equip"],
        "total_amount": r["total_amount"],
        "total_amount_cn": r["total_amount_cn"],
        "terms_text": r["terms_text"],
        "status": r["status"],
        "linked_contract_id": r["linked_contract_id"],
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }


def save_quotation(q: Dict[str, Any]) -> Dict[str, Any]:
    _recalc_commercial_totals(q)
    conn = _connect()
    now = _now_str()
    qid = q.get("id") or f"qt-{uuid.uuid4().hex[:10]}"
    existing = conn.execute("SELECT id, quote_no, created_at, linked_contract_id FROM quotations WHERE id = ?", (qid,)).fetchone()
    quote_no = existing["quote_no"] if existing else (q.get("quote_no") or _next_serial_no("BJ", "quotations", "quote_no"))
    created_at = existing["created_at"] if existing else now
    linked_cid = q.get("linked_contract_id") or (existing["linked_contract_id"] if existing else "")

    today_str = datetime.date.today().isoformat()
    conn.execute(
        """
        INSERT INTO quotations (
            id, quote_no, task_id, template_id, template_name, customer_name,
            customer_contact, customer_phone, customer_address, project_name,
            quote_date, valid_until, tax_rate, freight, discount_amount,
            include_equip_in_total, items_json, equipment_json, nesting_summary_json,
            supplier_info_json, subtotal_parts, subtotal_equip, total_amount,
            total_amount_cn, terms_text, status, linked_contract_id, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            template_id = excluded.template_id,
            template_name = excluded.template_name,
            customer_name = excluded.customer_name,
            customer_contact = excluded.customer_contact,
            customer_phone = excluded.customer_phone,
            customer_address = excluded.customer_address,
            project_name = excluded.project_name,
            quote_date = excluded.quote_date,
            valid_until = excluded.valid_until,
            tax_rate = excluded.tax_rate,
            freight = excluded.freight,
            discount_amount = excluded.discount_amount,
            include_equip_in_total = excluded.include_equip_in_total,
            items_json = excluded.items_json,
            equipment_json = excluded.equipment_json,
            nesting_summary_json = excluded.nesting_summary_json,
            supplier_info_json = excluded.supplier_info_json,
            subtotal_parts = excluded.subtotal_parts,
            subtotal_equip = excluded.subtotal_equip,
            total_amount = excluded.total_amount,
            total_amount_cn = excluded.total_amount_cn,
            terms_text = excluded.terms_text,
            status = excluded.status,
            linked_contract_id = excluded.linked_contract_id,
            updated_at = excluded.updated_at
        """,
        (
            qid,
            quote_no,
            q.get("task_id") or "",
            q.get("template_id") or "",
            q.get("template_name") or "",
            q.get("customer_name") or "待填客户",
            q.get("customer_contact") or "",
            q.get("customer_phone") or "",
            q.get("customer_address") or "",
            q.get("project_name") or "",
            q.get("quote_date") or today_str,
            q.get("valid_until") or "",
            float(q.get("tax_rate", 13.0)),
            float(q.get("freight", 0.0)),
            float(q.get("discount_amount", 0.0)),
            1 if q.get("include_equip_in_total") else 0,
            json.dumps(q.get("items") or [], ensure_ascii=False),
            json.dumps(q.get("equipment") or [], ensure_ascii=False),
            json.dumps(q.get("nesting_summary") or {}, ensure_ascii=False),
            json.dumps(q.get("supplier_info") or {}, ensure_ascii=False),
            q["subtotal_parts"],
            q["subtotal_equip"],
            q["total_amount"],
            q["total_amount_cn"],
            q.get("terms_text") or "",
            q.get("status") or "已保存",
            linked_cid,
            created_at,
            now,
        ),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM quotations WHERE id = ?", (qid,)).fetchone()
    conn.close()
    return _deserialize_quotation(row)


def list_quotations(keyword: str = "", status: str = "") -> List[Dict[str, Any]]:
    conn = _connect()
    sql = "SELECT * FROM quotations WHERE 1=1"
    params: List[Any] = []
    if keyword.strip():
        kw = f"%{keyword.strip()}%"
        sql += " AND (quote_no LIKE ? OR customer_name LIKE ? OR project_name LIKE ? OR items_json LIKE ?)"
        params.extend([kw, kw, kw, kw])
    if status.strip():
        sql += " AND status = ?"
        params.append(status.strip())
    sql += " ORDER BY updated_at DESC LIMIT 200"
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return [_deserialize_quotation(r) for r in rows]


def get_quotation(qid: str) -> Optional[Dict[str, Any]]:
    conn = _connect()
    r = conn.execute("SELECT * FROM quotations WHERE id = ?", (qid,)).fetchone()
    conn.close()
    return _deserialize_quotation(r) if r else None


def delete_quotation(qid: str) -> None:
    conn = _connect()
    conn.execute("DELETE FROM quotations WHERE id = ?", (qid,))
    conn.commit()
    conn.close()


# -------------------- Contracts (1-Click Auto Conversion from Quotation) --------------------
def _deserialize_contract(r: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": r["id"],
        "contract_no": r["contract_no"],
        "quote_id": r["quote_id"],
        "quote_no": r["quote_no"],
        "task_id": r["task_id"],
        "contract_title": r["contract_title"],
        "project_name": r["project_name"],
        "sign_date": r["sign_date"],
        "sign_place": r["sign_place"],
        "buyer_info": json.loads(r["buyer_info_json"] or "{}"),
        "seller_info": json.loads(r["seller_info_json"] or "{}"),
        "tax_rate": r["tax_rate"],
        "freight": r["freight"],
        "discount_amount": r["discount_amount"],
        "include_equip_in_total": bool(r["include_equip_in_total"]),
        "items": json.loads(r["items_json"] or "[]"),
        "equipment": json.loads(r["equipment_json"] or "[]"),
        "subtotal_parts": r["subtotal_parts"],
        "subtotal_equip": r["subtotal_equip"],
        "total_amount": r["total_amount"],
        "total_amount_cn": r["total_amount_cn"],
        "clauses": json.loads(r["clauses_json"] or "{}"),
        "status": r["status"],
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }


def convert_quotation_to_contract(quote_id: str) -> Dict[str, Any]:
    """
    Automatically convert a saved Quotation into a Contract:
    - Table columns, item rows, equipment list, tax, freight, and RMB totals remain 100% IDENTICAL!
    - Header, parties (甲方/乙方), and legal clauses are automatically populated from quotation & template.
    """
    quote = get_quotation(quote_id)
    if not quote:
        raise ValueError("未找到对应报价单")

    # Find template default contract terms if available
    templates = list_quote_templates()
    tpl = next((t for t in templates if t["id"] == quote.get("template_id")), None) or (
        templates[0] if templates else {}
    )
    default_clauses = tpl.get("contract_terms") or {
        "delivery_time": "合同生效后 7 个工作日内交货。",
        "delivery_place": "甲方指定交货地点。",
        "payment_terms": "预付 30%，发货前付清 70%，乙方开具等额增值税专用发票。",
        "quality_terms": "按确认之 CAD 零件图尺寸及国家标准验收。",
        "dispute_terms": "友好协商解决，协商不成提交乙方所在地人民法院管辖。",
    }

    sup = quote.get("supplier_info") or {}
    buyer_info = {
        "name": quote.get("customer_name") or "",
        "contact": quote.get("customer_contact") or "",
        "phone": quote.get("customer_phone") or "",
        "address": quote.get("customer_address") or "",
        "tax_no": "",
        "bank": "",
    }
    seller_info = {
        "name": sup.get("company_name") or tpl.get("company_name") or "",
        "contact": sup.get("company_contact") or tpl.get("company_contact") or "",
        "phone": sup.get("company_phone") or tpl.get("company_phone") or "",
        "address": sup.get("company_address") or tpl.get("company_address") or "",
        "tax_no": sup.get("company_tax_no") or tpl.get("company_tax_no") or "",
        "bank": sup.get("company_bank") or tpl.get("company_bank") or "",
    }

    # If quotation already linked to a contract, reuse its ID to update or create fresh if requested
    existing_cid = quote.get("linked_contract_id")
    existing_ct = get_contract(existing_cid) if existing_cid else None

    contract_payload = {
        "id": existing_ct["id"] if existing_ct else f"ct-{uuid.uuid4().hex[:10]}",
        "contract_no": existing_ct["contract_no"] if existing_ct else None,
        "quote_id": quote["id"],
        "quote_no": quote["quote_no"],
        "task_id": quote.get("task_id") or "",
        "contract_title": "产品购销及钢板下料加工合同",
        "project_name": quote.get("project_name") or "",
        "sign_date": datetime.date.today().isoformat(),
        "sign_place": "苏州市",
        "buyer_info": existing_ct["buyer_info"] if existing_ct else buyer_info,
        "seller_info": existing_ct["seller_info"] if existing_ct else seller_info,
        "tax_rate": quote["tax_rate"],
        "freight": quote["freight"],
        "discount_amount": quote["discount_amount"],
        "include_equip_in_total": quote["include_equip_in_total"],
        "items": quote["items"],
        "equipment": quote["equipment"],
        "clauses": existing_ct["clauses"] if existing_ct else default_clauses,
        "status": existing_ct["status"] if existing_ct else "待签署",
    }
    saved_contract = save_contract(contract_payload)

    # Mark quotation status as 已转合同 and link contract_id
    quote["status"] = "已转合同"
    quote["linked_contract_id"] = saved_contract["id"]
    save_quotation(quote)
    return saved_contract


def save_contract(c: Dict[str, Any]) -> Dict[str, Any]:
    _recalc_commercial_totals(c)
    conn = _connect()
    now = _now_str()
    cid = c.get("id") or f"ct-{uuid.uuid4().hex[:10]}"
    existing = conn.execute("SELECT id, contract_no, created_at FROM contracts WHERE id = ?", (cid,)).fetchone()
    contract_no = existing["contract_no"] if existing else (c.get("contract_no") or _next_serial_no("HT", "contracts", "contract_no"))
    created_at = existing["created_at"] if existing else now
    today_str = datetime.date.today().isoformat()

    conn.execute(
        """
        INSERT INTO contracts (
            id, contract_no, quote_id, quote_no, task_id, contract_title,
            project_name, sign_date, sign_place, buyer_info_json, seller_info_json,
            tax_rate, freight, discount_amount, include_equip_in_total,
            items_json, equipment_json, subtotal_parts, subtotal_equip,
            total_amount, total_amount_cn, clauses_json, status, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            contract_title = excluded.contract_title,
            project_name = excluded.project_name,
            sign_date = excluded.sign_date,
            sign_place = excluded.sign_place,
            buyer_info_json = excluded.buyer_info_json,
            seller_info_json = excluded.seller_info_json,
            tax_rate = excluded.tax_rate,
            freight = excluded.freight,
            discount_amount = excluded.discount_amount,
            include_equip_in_total = excluded.include_equip_in_total,
            items_json = excluded.items_json,
            equipment_json = excluded.equipment_json,
            subtotal_parts = excluded.subtotal_parts,
            subtotal_equip = excluded.subtotal_equip,
            total_amount = excluded.total_amount,
            total_amount_cn = excluded.total_amount_cn,
            clauses_json = excluded.clauses_json,
            status = excluded.status,
            updated_at = excluded.updated_at
        """,
        (
            cid,
            contract_no,
            c.get("quote_id") or "",
            c.get("quote_no") or "",
            c.get("task_id") or "",
            c.get("contract_title") or "产品购销及钢板下料加工合同",
            c.get("project_name") or "",
            c.get("sign_date") or today_str,
            c.get("sign_place") or "",
            json.dumps(c.get("buyer_info") or {}, ensure_ascii=False),
            json.dumps(c.get("seller_info") or {}, ensure_ascii=False),
            float(c.get("tax_rate", 13.0)),
            float(c.get("freight", 0.0)),
            float(c.get("discount_amount", 0.0)),
            1 if c.get("include_equip_in_total") else 0,
            json.dumps(c.get("items") or [], ensure_ascii=False),
            json.dumps(c.get("equipment") or [], ensure_ascii=False),
            c["subtotal_parts"],
            c["subtotal_equip"],
            c["total_amount"],
            c["total_amount_cn"],
            json.dumps(c.get("clauses") or {}, ensure_ascii=False),
            c.get("status") or "待签署",
            created_at,
            now,
        ),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM contracts WHERE id = ?", (cid,)).fetchone()
    conn.close()
    return _deserialize_contract(row)


def list_contracts(keyword: str = "") -> List[Dict[str, Any]]:
    conn = _connect()
    if keyword.strip():
        kw = f"%{keyword.strip()}%"
        rows = conn.execute(
            "SELECT * FROM contracts WHERE contract_no LIKE ? OR quote_no LIKE ? OR buyer_info_json LIKE ? OR project_name LIKE ? ORDER BY updated_at DESC LIMIT 200",
            (kw, kw, kw, kw),
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM contracts ORDER BY updated_at DESC LIMIT 200").fetchall()
    conn.close()
    return [_deserialize_contract(r) for r in rows]


def get_contract(cid: str) -> Optional[Dict[str, Any]]:
    if not cid:
        return None
    conn = _connect()
    r = conn.execute("SELECT * FROM contracts WHERE id = ?", (cid,)).fetchone()
    conn.close()
    return _deserialize_contract(r) if r else None


def delete_contract(cid: str) -> None:
    conn = _connect()
    conn.execute("DELETE FROM contracts WHERE id = ?", (cid,))
    conn.commit()
    conn.close()
