# MOAB2 ROI Studio

**3D 共聚焦显微图像 ROI 选区与 Imaris 10.1 (`ImarisXT`) 免校准串联掩膜定量工作台**

[English](README.md) | **简体中文**

[![CI](https://github.com/abc1637605473/Automatic-tool-for-Imaris/actions/workflows/ci.yml/badge.svg)](https://github.com/abc1637605473/Automatic-tool-for-Imaris/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Version](https://img.shields.io/badge/Version-v0.5.1-green.svg)](CHANGELOG.md)
[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11%20%2B%20Imaris%2010.1-lightgrey.svg)](#运行环境要求)
[![Python](https://img.shields.io/badge/Python-3.13%20%2F%203.7-3776AB.svg)](#运行环境要求)
[![Frontend](https://img.shields.io/badge/Frontend-React%2019%20%2B%20TypeScript-61DAFB.svg)](#运行环境要求)

---

## 项目简介

**MOAB2 ROI Studio** 是一套面向荧光共聚焦三维影像（`.oib`、`.nd2`、`.ims`）的本地全栈定量分析工作台，专为 **“细胞主体 → 胞内区室 → 目标吞噬体”串联掩膜三维建面（`Cell → Compartment in Cell → Engulfed Target vs. Total Target`）** 流程设计，集成了实验室多人协同 3D ROI 选区、本机 **Bitplane Imaris 10.1 (`ImarisXT`)** 无人值守批处理、独立 HDF5 结果回读核验与层级化科研 Excel/CSV 报告交付。

虽然内置默认示例模板为 `IBA1`（细胞主体）/ `CD68`（胞内区室）/ `MOAB2`（吞噬目标），**但三通道的蛋白名称、通道映射、固定阈值与平滑参数均可在前端界面自由配置**，可直接通用于 `IBA1 / CD68 / PSD95`（突触修剪）、`IBA1 / CD68 / Aβ`、`GFAP / LAMP1 / Target` 等各类三通道吞噬与共定位定量实验。

核心工程保证：
- **免校准纯 ImarisXT 接口执行**：通过 `GetStatisticsByName('Volume')` 直接对所有 Surface 碎片体积求和（`fragment_sum`），并在 ROI 局部框内用 NumPy 向量化执行通道掩膜（`mask_scope = 'roi'`），彻底摆脱屏幕坐标校准与模拟鼠标点击。
- **独立 HDF5 与 SHA-256 回读核验**：每个视野在 Imaris 保存 `.ims` 后，由独立 Python 进程直接解析底层 HDF5 文件，强制核验原始通道体素未被改写、ROI 边界、固定阈值、平滑参数、碎片对象数、派生掩膜通道以及四阶段体积之和。
- **生物重复单元自适应汇总**：当所有纳入视野均有小鼠 ID 时，自动按`（组别 + 小鼠 ID）`汇总至独立动物单元；在按文件名直跑模式下，若存在未标注鼠号的视野，则自动切换为按文件汇总并保留逐 ROI 明细。

---

## 工作流架构

```mermaid
flowchart LR
  A["1. 原始共聚焦三维影像 (.oib / .nd2 / .ims)"] --> B["2. 样本治理与 3D ROI 选区 (1-based 闭区间体素 + 双通道 LUT)"]
  B --> C["3. Imaris 10.1 ImarisXT 引擎 (fragment_sum + NumPy ROI 局部掩膜)"]
  C --> D["4. 独立 HDF5 回读与 SHA-256 一致性核验"]
  D --> E["5. 原子级科研交付 (总汇总 + 按鼠分册 Excel、CSV、独立 .ims)"]
```

---

## 定量方法与指标

在每个已确认的三维 ROI `[x0, x1, y0, y1, z0, z1]`（1-based 闭区间体素坐标，含 Z 轴反向顺序校验）内，管线使用固定手动下限阈值与表面平滑参数按序执行四个三维建面阶段：

1. **细胞主体（`V_Cell`）**：在原始细胞通道（如 `IBA1`）上建面，并在当前 ROI 局部边界框内对区室通道生成掩膜通道（`Cell Mask`）。
2. **胞内区室（`V_Compartment in Cell`）**：在细胞掩膜后的区室通道（如 `CD68`）上建面，并在当前 ROI 局部边界框内对目标通道生成掩膜通道（`Compartment Mask`）。
3. **区室内吞噬目标（`V_Target in Compartment`）**：在区室掩膜后的目标通道（如 `MOAB2`）上建面，得到吞噬相关目标体积。
4. **总目标（`V_Total Target`）**：在同一三维 ROI 内，使用完全相同的目标阈值和平滑参数对原始目标通道独立建面，作为分母基准。

各阶段均对 ROI 内全部 Surface 碎片体积直接求和（`fragment_sum`），每个 ROI 计算以下核心定量指标：

$$
\text{吞噬体积分数 (\%)} = \frac{V_{\text{Target in Compartment}}}{V_{\text{Total Target}}} \times 100\%, \qquad \text{区室/细胞体积比} = \frac{V_{\text{Compartment in Cell}}}{V_{\text{Cell}}}
$$

- **零分母保护**：当 `V_Total Target == 0` 时，该 ROI 记为无效（`valid = false`），百分比留空（不做除零也不记假性 `0%`）；同理当 `V_Cell == 0` 时区室/细胞比留空。
- **统计汇总层级**：所有纳入视野均有小鼠 ID 时，同一小鼠的多个视野与 ROI 汇总至同一个独立动物样本；在按文件名直跑的批次中，只要任一视野缺少小鼠 ID，整批即自动按文件维度汇报统计结果，同时完整保留逐 ROI 数值。

### 两个视野的合成报告示例

以两组模拟体积为例（每组 1 只小鼠、各 1 个视野、每个视野 2 个有效 ROI，共 **2 个视野、4 个有效 ROI、2 只小鼠**）：

| 组别 / 小鼠 | 两个 ROI 的分子 / 分母（`µm³`） | ROI 百分比的均值 | 按体积加权的百分比 |
|---|---|---:|---:|
| `DemoA` / `M01` | `10 / 100`，`60 / 200` | `20.00%` | `23.33%` |
| `DemoB` / `M02` | `15 / 100`，`40 / 100` | `27.50%` | `27.50%` |

第一组两个 ROI 各自占 `10%` 和 `30%`（算术均值 `20.00%`）；按体积加权则使用体积之和 `(10 + 60) / (100 + 200) × 100% = 23.33%`。可在 `backend/` 目录下脱离 Imaris 运行以下命令复核 Excel 计算公式：

```powershell
py -3.13 -B -m unittest discover -s tests -p test_excel_delivery.py -v
```

---

## 实测性能与一致性验证

在真实 60× 四通道共聚焦数据集（**94 个视野 / 136 个 ROI**，Windows 便携版环境）上的实测对比：

| 评估指标 | 旧版 `v0.4.1`（`Edit / Unify` 点击 + 全图掩膜） | 当前 `v0.5.0+`（纯 ImarisXT `fragment_sum` + NumPy ROI 掩膜） | 验证结果 |
|---|---:|---:|---|
| 端到端全批处理耗时（94 视野 / 136 ROI） | `128.61 min` | `41.06 min` | **3.13× 速度提升** |
| 定量口径数值一致性（四阶段体积与吞噬分数） | 基准对照 | 纯接口碎片体积求和 | **Pearson `r > 0.9999997`** |
| 保存后 HDF5 独立回读核验 | 通过 | 强制校对 `objects == pieces`、派生掩膜通道、原始体素与 ROI 边界 | **100% 通过** |

---

## 核心特性

- **科研数据可信闭环**：原生驱动 Imaris 10.1 锁定建面阈值与平滑参数，记录原图 `SHA-256` 指纹防错配，并在每个视野 `.ims` 落盘后通过独立 HDF5 回读确认体素、参数、对象数与体积完全一致。
- **免校准纯 ImarisXT 自动化**：彻底移除按钮坐标定位与模拟点击，全流程通过原生 `ImarisXT` 与 NumPy 切片完成，不受显示器分辨率、Windows DPI 缩放或窗口焦点漂移影响；支持 `MOAB2_DATA_DIR` 外置数据目录与旧版工程一键迁移。
- **并发编辑与断电自愈**：前端具备三路冲突合并与操作级撤销保护，防止多标签页互相覆盖；后端具备原子 JSON 写入、`history/` 损坏自动回滚、按视野断点续跑、RAM/磁盘预警线与跨视野自动重启回收 Imaris 内存、以及批处理防睡眠保护。
- **安全本地运行**：HTTP 服务严格仅监听 `127.0.0.1`，开启 `Host` / `Origin` / CSP 校验与路径穿越拦截，所有科研影像与结果均留在本机。

---

## 输出产物一览

| 交付文件 | 输出位置（批次输出目录内） | 内容说明 |
|---|---|---|
| **总汇总工作簿** | `*.xlsx`（临时写入后原子替换发布） | 包含 `小鼠汇总`（或 `文件汇总`）、按鼠独立分表、`全部ROI明细` 及 `参数与质控` 工作表 |
| **按鼠独立分册** | 按鼠分册子目录（`*.xlsx`） | 按独立动物单元生成的可折叠层级 Excel 分册，支持 Windows 超 260 字符长路径 |
| **四级统计 CSV** | `*.csv` | 导出 ROI / 视野 / 小鼠 / 实验组四级纯文本汇总表，便于导入 R / Python / GraphPad |
| **独立可读 `.ims` 成果** | `Imaris结果文件/` | 通过 HDF5 回读核验的最终 `.ims` 文件（含原始通道、派生掩膜通道与四阶段 Surface） |

---

## 运行环境要求

- **操作系统**：Windows 10 / Windows 11（64 位）
- **Imaris 软件**：已安装并激活 **Bitplane Imaris 10.1.x**（需包含 **ImarisXT** 模块授权）
- **源码运行环境** *(若直接下载 GitHub Releases 便携版压缩包，无需配置 Python 或 Node)*：
  - **Python 3.13**：主服务、HDF5 核验与纯 Python Excel 导出（依赖见 [backend/requirements.txt](backend/requirements.txt)）
  - **64 位 Python 3.7**：驱动 Imaris 10.1 `ImarisLib` XT 接口（依赖见 [backend/portable-requirements-py37.txt](backend/portable-requirements-py37.txt)，用于开启 `numpy==1.21.6` ROI 掩膜加速）
  - **Node.js 24+**：仅修改或重新构建前端界面时需要

---

## 快速开始

### 方式一：普通实验室用户（推荐 · 下载便携版）

1. 若 **Releases** 已提供便携包，下载 `MOAB2_ROI_Tool_v*_Portable_*.zip`，并用 `Get-FileHash -Algorithm SHA256 压缩包路径` 核对发布页 SHA-256 校验值。
2. **解压前**右键 `.zip` → **属性** → 勾选底部的 **“解除锁定 (Unblock)”** → 确定后再解压到空间充足的非系统盘纯英文短路径（例如 `D:\MOAB2_ROI_Tool`）。
3. 双击 **`启动选区工具.cmd`**，系统会自动启动本地服务并打开浏览器工作台。
4. 进入 **“统计指挥台”** 页面，确认 **Imaris 10.1** 安装目录后点击 **“执行 ImarisXT 自检”**（自检需在空闲场景下进行，如已打开其他图像文档请先保存并关闭）。

便携版详细日常操作指引见 [backend/README.md](backend/README.md)。

### 方式二：开发者源码运行与构建

#### 1. 安装后端依赖并启动服务

在仓库根目录打开 PowerShell：

```powershell
cd backend
py -3.13 -m pip install -r requirements.txt
# 为 64 位 Python 3.7 安装 NumPy 1.21.6 以启用 ROI 向量化掩膜加速
py -3.7-64 -m pip install -r portable-requirements-py37.txt
$env:MOAB2_PYTHON37 = (py -3.7-64 -c "import sys; print(sys.executable)").Trim()
py -3.13 -B -X utf8 app.py --port 8765
```

未设置 `MOAB2_PYTHON37` 时，后端会自动查找 `backend/runtime/python37/python.exe`（便携包内置）。服务启动后访问 `http://127.0.0.1:8765/` 即可使用（`backend/web/` 已包含预构建静态资源）。

#### 2. 前端开发、测试与部署构建

另开一个 PowerShell 窗口于仓库根目录：

```powershell
cd frontend
npm ci
npm run lint
npm test
npm run dev       # 本地热更新开发服务器
npm run deploy    # lint -> test -> tsc 与 vite 构建 -> 原子同步产物到 ../backend/web/
```

如需构建后直接部署到外部便携包目录：

```powershell
$env:MOAB2_PORTABLE_WEB = "D:\MOAB2_ROI_Tool\web"
npm run deploy
```

#### 3. 运行后端单元测试

```powershell
cd backend
py -3.13 -B -m unittest discover -s tests -v
```

> 注：涉及本地私人实验批次兼容性的个别测试用例在未设置 `MOAB2_REAL_RUN_ID` 环境变量时会自动 `skipTest`，其余合成验证与回归测试均可独立运行通过。

---

## 适用范围与已知边界

- **支持图像格式**：共聚焦三维堆栈 `.oib`、`.nd2` 与 `.ims`。
- **维度要求**：面向单时间点（`T = 1`）3D Z-stack；若单个 `.nd2` 文件包含多个位点（`P > 1`），需先拆分为单视野再导入。
- **分割口径**：采用人工核对后锁定的固定下限强度阈值与平滑半径，用于保证跨实验组、跨批次定量口径严格一致，而非逐视野自适应自动阈值。
- **运行平台**：仅支持 Windows 10/11（64 位）配合本地合法授权安装的 Imaris 10.1.x + ImarisXT；ImarisXT 自检需使用空闲场景。

---

## 仓库结构

```text
Automatic-tool-for-Imaris/
├── .github/workflows/ci.yml      # GitHub Actions CI（前端 Ubuntu/Node 24 + 后端 Windows/Py 3.13）
├── CITATION.cff                  # 学术引用元数据文件
├── CHANGELOG.md                  # 版本更新与实测基准日志
├── LICENSE                       # MIT 开源协议
├── README.md                     # 英文主页文档
├── README_zh.md                  # 简体中文完整文档
├── frontend/                     # React 19 + TypeScript + Vite 前端工作台
│   ├── src/                      # 画布 ROI 标注、样本治理表、方案配置、批处理指挥台
│   ├── tests/                    # 前端单元测试 (node:test)
│   └── scripts/                  # 原子部署脚本 (deploy-to-portable.mjs)
└── backend/                      # 本地服务、ImarisXT 驱动引擎、HDF5 核验与 Excel 交付
    ├── app.py                    # 127.0.0.1 本地 HTTP 服务入口
    ├── core.py                   # 项目状态、原子写入、SHA-256 指纹与 ROI 坐标数学
    ├── sample_registry.py        # 实验组/鼠号/脑片治理与自然排序兜底
    ├── analysis_manager.py       # 批处理调度、历史恢复与并发锁控制
    ├── batch_runner.py           # 逐视野队列执行、断点续跑与独立 .ims 路由
    ├── completion_recovery.py    # 完成后深度核验、修复与缺件重建
    ├── excel_delivery.py         # 纯 Python Excel（汇总 + 按鼠分册）与 CSV 交付生成
    ├── resources.py              # 内存/磁盘监控、自动回收与安全缓存清理
    ├── build_portable.py         # 独立 Windows x64 便携包构建与 SHA256SUMS 校验工具
    ├── engine/                   # 兼容 Python 3.7+ 的 ImarisXT 桥接与 HDF5 检查/核验模块
    ├── tests/                    # 后端单元测试与回归测试
    └── web/                      # 预构建前端静态产物（免 Node.js 直接启动后端）
```

---

<details>
<summary><strong>从 v0.4.x（`Edit → Unify` 校准工作流）升级说明</strong></summary>

- 自 `v0.5.0` / `v0.5.1` 起，已彻底移除依赖屏幕坐标的 `Edit → Unify` 校准与模拟鼠标点击，全面切换为纯 `ImarisXT` 接口 `fragment_sum` 碎片体积求和与 ROI 局部框 NumPy 掩膜（`mask_scope = 'roi'`）。
- 系统在项目清单与核验记录中显式隔离了执行口径（`fragment_sum + roi` 与历史 `unify + full_frame`），阻止静默跨口径复用结果或混跑（`[E_METHOD_MISMATCH]`）；历史旧批次仍可作为记录查看。
- 升级新版便携包时，请勿直接覆盖旧目录；在工作台中打开 **“交接清单 → 从旧版本工具目录导入数据…”**（或 **“清理 / 重置 → 导入旧版目录…”**），即可将视野、ROI 选区、分组规则与预览图无损迁移至新版。

</details>

---

## 学术引用

如果本工具对您的共聚焦影像定量分析或论文发表有所帮助，可点击 GitHub 右侧 **“Cite this repository”**（基于 [CITATION.cff](CITATION.cff)），或使用以下 BibTeX：

```bibtex
@software{moab2_roi_studio,
  title   = {MOAB2 ROI Studio: 3D Confocal ROI Curation and Calibration-Free Imaris 10.1 Batch Quantification Workbench},
  author  = {MOAB2 ROI Studio Contributors},
  version = {0.5.1},
  year    = {2026},
  license = {MIT},
  url     = {https://github.com/abc1637605473/Automatic-tool-for-Imaris}
}
```

---

## 开源协议与声明

- 本项目基于 [**MIT License**](LICENSE) 开源。
- 本仓库**不包含**任何 Bitplane / Oxford Instruments Imaris 商业软件本体、`ImarisLib` 模块或授权文件；三维表面重构运行于用户本机已合法授权的 Imaris 10.1 环境。
- 仓库内默认蛋白名（`IBA1`、`CD68`、`MOAB2`）与示例阈值仅用于流程演示，正式实验前请务必根据本批次成像条件核对通道映射与参数。
