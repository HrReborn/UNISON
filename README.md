# CAD 智能识图 · 零件确认 · 自动套料工作台

面向板材下料与非标件加工场景的 **PDF/CAD 矢量零件提取、双屏人工核对修正、二维真实轮廓自动套料与人工微调** 系统，支持 **Web 浏览器协同模式** 与 **Windows 原生桌面客户端 (`.exe`)** 双形态运行。

---

## 一、快速上手（拉取代码后直接运行）

### 环境前置要求
- **Python 3.10 – 3.13**（Windows 安装时请勾选 `Add Python to PATH`）
- Windows 10 / 11（桌面客户端模式直接调用系统内置 `Edge WebView2`，无需额外安装 GUI 运行时）

### 方式 1：Windows 一键启动（推荐）
克隆仓库后无需手动敲命令，直接双击根目录脚本（首次运行会自动创建 `.venv` 并安装全部依赖）：

- **Web 开发调试模式（带代码修改热重载）**：双击 `启动Demo.bat`（自动打开 `http://127.0.0.1:8765`）
- **Windows 原生桌面窗口模式**：双击 `启动Windows桌面版(快速直启).bat`
- **仅初始化环境**：双击 `setup_env.bat`
- **打包独立分发版 `.exe`**：双击 `打包Windows客户端.bat`（产物位于 `dist/CAD智能识图排版工作台/`）

### 方式 2：命令行手动启动（Windows / macOS / Linux）

```bash
# 1. 创建并激活虚拟环境
python -m venv .venv

# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

# 2. 安装依赖（国内可使用阿里云镜像加速）
pip install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/

# 3. 启动 Web 开发服务（支持热重载）
cd demo
uvicorn app:app --host 127.0.0.1 --port 8765 --reload

# 4. 或在 Windows 下启动原生桌面客户端窗口
python desktop_app.py
```

macOS / Linux / Git Bash 也可直接执行 `./run_dev.sh`。

---

## 二、目录结构与模块职责

```text
.
├── demo/
│   ├── app.py              # FastAPI 服务入口与 REST API 路由（兼容源码运行与 PyInstaller 打包）
│   ├── desktop_app.py      # Windows 原生桌面外壳（pywebview + WebView2 + 原生文件保存对话框）
│   ├── pdf_extractor.py    # 矢量 PDF 几何提取引擎（过滤图框/尺寸箭头/中心线，提取闭合轮廓与内孔、估算比例）
│   ├── nester.py           # 二维真实多边形自动套料算法（Shapely + NumPy 二维栅格包络排料）
│   ├── dxf_exporter.py     # 单件 1:1 DXF 与整板套料 DXF 导出模块（基于 ezdxf R2010）
│   ├── app.ico             # Windows 桌面图标
│   └── static/             # 前端工作台（纯原生 ES6 + Canvas 2D，零外部 CDN 依赖，内网离线可用）
│       ├── index.html      # 三步式工作台页面结构
│       ├── styles.css      # 工业 CAD 双屏样式
│       └── app.js          # 双屏对照缩放、框选提取、内孔编辑、钢板拖拽旋转与实时几何碰撞检测
├── 图纸/                   # 本地验证样本图纸（如仓库包含）
├── requirements.txt        # Python 依赖声明
├── pyproject.toml          # 标准 Python 项目元数据
├── setup_env.bat           # Windows 一键初始化环境脚本
├── 启动Demo.bat            # Windows 一键启动 Web 热重载开发服务
├── 启动Windows桌面版(快速直启).bat # Windows 一键启动原生桌面窗口
├── 打包Windows客户端.bat    # 一键打包独立 EXE 客户端
└── run_dev.sh              # macOS / Linux / Git Bash 一键开发启动脚本
```

---

## 三、协作开发约定（核心几何与数据契约）

为了方便多人并行扩展（如接入 DWG 解析、报价单模板、合同自动转换、数据库持久化），前后端统一遵循以下几何约定：

1. **单件局部坐标系 (`PartObject`)**：
   - 单位统一为 **毫米 (`mm`)**，采用标准 CAD **Y 轴向上** 笛卡尔坐标系。
   - 每个零件的 `outer`（闭合外轮廓顶点数组 `[[x, y], ...]`）与 `holes`（内孔数组）均已归一化至局部包围盒左下角 `(min_x = 0, min_y = 0)`，包络宽高为 `(width_mm, height_mm)`。
2. **钢板排版放置变换 (`Placement`)**：
   - 放置记录字段为 `{ uid, part_id, cx, cy, angle }`。
   - 旋转中心固定为零件局部包围盒中心 `(lcx, lcy) = (width_mm / 2, height_mm / 2)`，逆时针旋转 `angle`（角度制）后平移至钢板坐标 `(cx, cy)`。`nester.py`、`dxf_exporter.py` 与前端 `app.js` 严格共用此变换公式。
3. **前端无构建依赖**：
   - `demo/static/` 下为原生模块化 JS/CSS，修改保存后刷新页面（Web 模式）或重开桌面窗口即可生效，无需 Node 打包构建；若后续引入 Vue/React 工程化，可将构建产物输出至 `demo/static/` 保持后端与打包脚本无缝兼容。

---

## 四、后续迭代路线图

- [x] 单 PDF 矢量图纸导入、闭合轮廓与圆孔/异形孔自动提取
- [x] 左原图 / 右 CAD 双屏对照、框选重提、尺寸校准、内孔增删改与单件 DXF 导出
- [x] 按材质+板厚分组二维真实轮廓自动排版、人工拖拽旋转、实时碰撞/越界预警与整板 DXF/CSV 导出
- [x] Windows 原生桌面客户端封装与独立 `.exe` 打包
- [ ] 批量 PDF / DWG / 图片 OCR 混合导入
- [ ] 排版与零件数据自动导入报价单模板（SQLite / PostgreSQL 长期保存与历史检索）
- [ ] 报价单一键转同格式购销/加工合同 & 可配置设备清单
