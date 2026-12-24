# UNISON 智能识图 · 自动套料 · 报价合同一体化系统

面向板材下料、电机结构件与非标件加工场景的端到端 **多格式图纸批量导入、CAD 单件矢量/轮廓提取、双屏人工核对修正、二维真实轮廓自动套料、Excel 报表、模板化报价单与一键转合同** 一体化系统。支持 **Web 浏览器多人协同模式** 与 **Windows 原生桌面客户端 (`.exe`)** 双形态运行。

---

## 识图质量与商用验收

下一步开发计划见 [识图与自动报价任务清单](TODO.md)，按优先级列出六项工作和验收方法。

升级已有环境请先运行 `setup_env.bat`。Web 和桌面直启共用项目虚拟环境，旧版 EXE 需要重新打包。打包脚本会避开带有 data 目录的旧版客户端，新目录使用独立数据库。请先备份历史数据，旧任务不会自动重新识别。

1. 有 DXF 时优先导入模型空间文件。程序读取 $INSUNITS 并换算成毫米，单位缺失时必须校准。DWG 需要额外的本地转换器。只有缩略图时仅供查看，不生成零件。
2. 矢量 PDF 按线宽和原始端点拼接闭合轮廓。复杂图缺少尺寸或工艺信息时，使用本地 RapidOCR 模型读取标注，结合相邻尺寸或同心内外径估算比例。OCR 不生成几何。可将环境变量 CAD_OCR 设为 0 关闭识别标注。无可信比例时仅显示纸面尺寸，扫描图的像素比例同样需要校准。
3. 在「CAD 零件核对」中对照原图检查视图、孔径、孔位、材质、板厚和件数。需要校准时填写已知尺寸并点击「应用外形尺寸校准」。误识别项可以忽略，再框选完整轮廓。带有风险提示的候选需要逐件确认。未确认的单件 DXF 仅供核对。
4. 排版与自动报价会重新核算几何。外形自交、孔相交或越界、待校准、未确认、模板缺价等情况需要先处理。按排版耗材报价要求排版与勾选件的编号、材质、厚度和数量一致。净重报价可以不排版。

在根目录运行 `.\.venv\Scripts\python.exe -m unittest discover -s tests -v`。回归用例覆盖随库样图、合成 DXF、扫描件和报价校验。样图测试使用本地 CPU OCR，须保留图纸目录并开启 OCR。真实 DWG 转换还需要用目标现场的转换器与人工核准的 DXF 对照验收。

**能力边界**　图纸线宽、断线、混合视图、字体和打印缩放都可能影响结果。细小轮廓仍可能被当作标注，部分曲线以折线近似，螺纹底孔和公差需要工艺人员确认。当前系统适合辅助报价。上线前建议按图源、客户、制图软件建立独立验收集，对比件数、孔数及位置、尺寸、净面积、切割周长和报价总额，单独记录错误放行与需人工核对的比例。勿以少量样图的测试通过率代替生产准确率。

**分发前核查**　[ezdxf](https://github.com/mozman/ezdxf) 使用 MIT，[RapidOCR](https://github.com/RapidAI/RapidOCR) 使用 Apache-2.0，分发模型需保留其许可和来源说明。[Shapely](https://github.com/shapely/shapely) 使用 BSD-3-Clause，其依赖 [GEOS](https://libgeos.org/) 使用 LGPL。[PyMuPDF](https://pymupdf.readthedocs.io/en/latest/about.html#license-and-copyright) 提供 AGPL 和商业许可。闭源交付前应核对使用方式与分发义务，必要时取得商业许可或评估迁移至 [pypdfium2](https://github.com/pypdfium2-team/pypdfium2) 并重新验证矢量提取。[LibreDWG](https://github.com/LibreDWG/libredwg) 使用 GPL-3.0。[ODA File Converter](https://www.opendesign.com/guestfiles/oda_file_converter) 是外部程序，需单独核实授权。本仓库的打包脚本不包含 DWG 转换器。

---

## 一、完整业务闭环功能

1. **多格式批量图纸导入与历史任务管理（模块 1）**
   - 支持矢量与扫描 PDF、DXF、DWG、图片（PNG / JPG / BMP / WEBP）以及 ZIP 压缩包混合批量导入。
   - 支持任务持久化保存与历史出图任务检索回溯。
2. **CAD 单个零件提取与双屏人工核对修正（模块 2）**
   - 通过线型、线宽和原始端点区分标注与轮廓，重建闭合外轮廓与圆孔、异形内孔，交叉核对图纸比例并核算净面积、切割周长与理论单重。
   - **左原图 / 右 CAD 双屏对照**：支持多图纸联动切换、原图旋转 90°、`✂️ 框选区域重提零件`、参数化新建零件、等比/非等比外形尺寸校准、零件旋转/镜像、内孔增删改及单件 1:1 `.dxf` 导出。
3. **二维真实轮廓自动排版与人工拖拽修正（模块 3）**
   - 按 `材质 + 板厚` 自动分组套料，支持板幅规格、留边距离、割缝间距与旋转步进配置，支持圆弧/异形件真实多边形嵌套与多张板续排。
   - 画布支持鼠标拖拽移动、旋转手柄任意角度微调、`🧲 向左下紧凑贴合`、复制/补放/删除、`Ctrl+Z` 多步撤销及**实时碰撞与越界标红预警**。
4. **排版与工程 BOM 标准 Excel (`.xlsx`) 导出（模块 4）**
   - 基于 `openpyxl` 一键生成多工作表标准 `.xlsx` 文档（含《钢板排版耗材汇总》与《零件工程明细 BOM》）。
5. **报价单模板管理、数据自动导入与历史记录检索（模块 5）**
   - 内置多套可配置**报价模板**（支持“按排版钢板耗材分摊”与“按理论净重 × 损耗系数”双计价模型、分材质单价、切割费、穿孔费、毛利率与增值税率）。
   - 一键将排版与零件数据自动导入报价模板生成正式报价单，自动核算含税单价与**人民币大写金额**。
   - 基于本地 SQLite 数据库**长期保存**所有报价单，支持按单号、客户、项目、零件名快速检索历史记录、复制新建、导出正式 `.xlsx` 与 A4 标准打印/导出 PDF。
6. **报价单一键转购销/加工合同（模块 6）**
   - **表格格式 100% 一致**：产品明细表与设备配置附表在网页 A4 视图与导出的 `.xlsx` 文件中均与源报价单保持完全一致的列结构与排版样式。
   - **内容自动转换**：自动切换合同抬头与独立合同编号（`HT-YYYYMMDD-XXX`）、关联源报价单号、转换甲乙双方主体信息，自动带入交货期/交货地点/付款方式/验收标准/争议解决条款及双方签章栏，并归档至历史合同库。
7. **设备清单按要求灵活配置（模块 7）**
   - 内置基础**设备库**与多套**配置预设方案**，支持自由增删设备、保存新预设，并支持一键切换“供方产线能力保障清单（不额外计费）”或“随单交付配套设备（金额自动计入报价/合同总价）”。

---

## 二、快速上手（拉取代码即跑）

### 环境前置要求
- **Python 3.10 – 3.13**（Windows 安装时请勾选 `Add Python to PATH`）
- Windows 10 / 11（桌面客户端直接调用系统内置 `Edge WebView2`）

### 方式 1：Windows 一键脚本（零配置推荐）
克隆仓库后直接双击根目录脚本（首次运行自动创建 `.venv` 并安装全部依赖）：

- **Web 开发调试模式（支持代码热重载）**：双击 `启动Demo.bat`（自动打开 `http://127.0.0.1:8765`）
- **Windows 原生桌面客户端窗口**：双击 `启动Windows桌面版(快速直启).bat`
- **打包独立桌面版 `.exe`**：双击 `打包Windows客户端.bat`，以脚本提示的 dist 子目录为准。保留与 EXE 同级的 _internal 目录。

### 方式 2：命令行启动（Windows / macOS / Linux）

```bash
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# macOS / Linux:      source .venv/bin/activate

pip install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/

cd demo
uvicorn app:app --host 127.0.0.1 --port 8765 --reload
```

macOS / Linux / Git Bash 亦可直接执行 `./run_dev.sh`。

---

## 三、目录与模块架构

```text
.
├── demo/
│   ├── app.py              # FastAPI 服务入口与全流程 REST API
│   ├── desktop_app.py      # Windows 原生桌面外壳（pywebview + WebView2 + 文本/二进制原生另存为对话框）
│   ├── database.py         # SQLite 持久化层（历史任务、报价模板、设备库与预设、报价单库、合同库、人民币大写转换）
│   ├── cad_importers.py    # 多格式图纸统一导入调度（PDF 多页/扫描回退、DXF 1:1 矢量、DWG 转换/内嵌预览、图像矢量化、ZIP 解包）
│   ├── pdf_extractor.py    # 矢量 PDF 闭环提取、多视图判断与标注尺寸匹配
│   ├── drawing_ocr.py      # 本地离线文字识别与页面标注缓存
│   ├── part_review.py      # 排版、报价、整板导出前校验及几何重算
│   ├── nester.py           # 二维真实多边形自动套料引擎（Shapely + NumPy 二维栅格包络）
│   ├── dxf_exporter.py     # 单件 1:1 DXF 与整板套料 DXF 导出（ezdxf）
│   ├── excel_exporter.py   # 排版 BOM、正式报价单、同格式购销合同 Excel (.xlsx) 导出引擎（openpyxl）
│   ├── app.ico             # Windows 桌面应用图标
│   └── static/             # 五步式工业 CAD + ERP 前端工作台（零外部 CDN 依赖，内网离线可用，含 A4 打印样式）
│       ├── index.html
│       ├── styles.css
│       └── app.js
├── 图纸/                   # 本地验证样本图纸（PDF / DWG）
├── requirements.txt        # Python 依赖声明
├── pyproject.toml          # 标准 Python 项目元数据
├── setup_env.bat           # Windows 一键初始化虚拟环境
├── 启动Demo.bat            # Windows 一键启动 Web 热重载开发服务
├── 启动Windows桌面版(快速直启).bat
├── 打包Windows客户端.bat
└── run_dev.sh              # macOS / Linux / Git Bash 一键启动脚本
```

---

## 四、迭代路线图完成状态

- [x] 单页/多页矢量 PDF 闭合轮廓与圆孔/异形孔自动提取
- [x] 批量 PDF / DXF / DWG / 图片轮廓矢量化 / ZIP 混合导入与历史任务保存
- [x] 左原图 / 右 CAD 双屏对照、框选重提、尺寸校准、内孔增删改与单件 DXF 导出
- [x] 按材质+板厚分组二维真实轮廓自动排版、人工拖拽旋转、实时碰撞/越界预警
- [x] 排版耗材与零件 BOM 标准 `.xlsx` Excel 报表导出
- [x] 报价单多模板管理、排版数据自动导入计价、SQLite 长期保存与历史报价检索
- [x] 报价单一键转同格式购销/加工合同（表格结构一致、内容自动转换、A4 打印与 `.xlsx` 导出）
- [x] 基础设备库与可配置设备清单预设方案
- [x] Windows 原生桌面客户端封装与独立 `.exe` 打包
