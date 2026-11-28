# MOAB2 ROI Studio

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Version](https://img.shields.io/badge/Version-v0.5.1-green.svg)](CHANGELOG.md)
[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11%20%2B%20Imaris%2010.1-lightgrey.svg)](#%E8%BF%90%E8%A1%8C%E7%8E%AF%E5%A2%83%E8%A6%81%E6%B1%82--prerequisites)
[![Python](https://img.shields.io/badge/Python-3.13%20%2F%203.7-3776AB.svg)](#%E8%BF%90%E8%A1%8C%E7%8E%AF%E5%A2%83%E8%A6%81%E6%B1%82--prerequisites)
[![Frontend](https://img.shields.io/badge/Frontend-React%2019%20%2B%20TypeScript-61DAFB.svg)](#%E8%BF%90%E8%A1%8C%E7%8E%AF%E5%A2%83%E8%A6%81%E6%B1%82--prerequisites)

> **3D 共聚焦显微图像 ROI 选区与 Imaris 10.1 串联掩膜自动化定量工作台**  
> *3D Confocal ROI Selection & Chained-Mask Imaris 10.1 Surface Quantification Workbench*

> [!IMPORTANT]
> **v0.5.1 已移除 Imaris「Edit → Unify」按钮定位、屏幕校准和自动点击。** 分析直接通过 ImarisXT 读取各 Surface 碎片的 `Volume` 并求和（`fragment_sum`），使用 NumPy 在 ROI 内处理掩膜。安装后只需配置 Imaris 10.1 并通过 XT 自检。
>
> **v0.5.1 removes the Imaris Edit → Unify button locator, screen calibration, and simulated clicks.** ImarisXT reads each Surface fragment’s volume and sums the values. NumPy applies masks within each ROI.

---

## 项目简介 / Overview

**MOAB2 ROI Studio** 是一套面向荧光共聚焦三维影像（`.oib` / `.nd2` / `.ims`）的本地全栈定量分析工作台，专为 **“细胞主体 → 胞内区室 → 目标吞噬体”串联掩膜三维建面（Chained-Mask Surface Reconstruction）** 流程设计，兼顾实验室多人协同选区、无人值守批处理、独立 HDF5 结果回读核验与层级化科研 Excel/CSV 报告交付。

*MOAB2 ROI Studio is a local full-stack workbench for 3D multi-channel confocal microscopy (`.oib` / `.nd2` / `.ims`). It streamlines collaborative 3D ROI curation, unattended batch quantification via native **Bitplane Imaris 10.1 (ImarisXT)** chained-mask surface reconstruction (`Cell → Compartment in Cell → Engulfed Target vs. Total Target`), independent HDF5 readback verification, and mouse-level Excel/CSV scientific reporting.*

### 核心流程管线与定量指标 / Pipeline & Metrics

```text
原始共聚焦图像 (.oib / .nd2 / .ims)
   │
   ├─► 1. 样本治理与分组规则（层级：组别 → 小鼠 → 脑片 → 视野 / 按文件名自然排序）
   ├─► 2. 3D ROI 交互选区（1-based 闭区间体素坐标 + 全局 Z 策略 + 双通道 LUT 实时调光）
   ├─► 3. 串联掩膜建面（Cell → Compartment in Cell → Engulfed in Compartment vs. Total）
   │        └─ 驱动本机 Imaris 10.1（纯 Python 3.7 ImarisXT：碎片体积求和 + NumPy ROI 局部掩膜 + 2×2×2 内存释放）
   ├─► 4. 独立 HDF5 回读核验（校验原始通道体素未改、ROI 边界、固定阈值、平滑、多碎片对象数与四阶段体积之和）
   └─► 5. 原子级科研交付（总汇总 Excel + 按小鼠分册可折叠 Excel + 4 级汇总 CSV + 独立可读 .ims）
```

每个 ROI 输出以下指标。

- **吞噬相关 MOAB2 体积分数（%）**。在同一三维 ROI 内，对 IBA1 建面并在 ROI 局部框内掩膜原始 CD68；再对掩膜内的 CD68 建面并掩膜原始 MOAB2。各阶段均通过 ImarisXT `GetStatisticsByName('Volume')` 对 ROI 内全部碎片体积求和，消除原本依赖屏幕点击 `Edit/Unify` 带来的焦点、分辨率与界面漂移风险。分子是最后一次掩膜后重新建面的 MOAB2 体积，分母是同一 ROI 内对原始 MOAB2 独立建面的体积。两者使用相同的 MOAB2 阈值和平滑参数。百分比为分子除以分母乘以 100。分母为零时，该 ROI 标为无效，百分比留空。该指标描述指定平滑与重新建面流程下的体积分数。
- **区室/细胞体积比**：`胞内区室（如 CD68）体积 / 细胞主体（如 IBA1）体积`（同步输出单 ROI 均值与加权体积比）
- **四阶段绝对 3D 体积（`µm³`）**：各阶段 Surface 绝对体积与参数质控记录

所有纳入视野都有小鼠 ID 时，以“组别 + 小鼠 ID”识别独立动物。同鼠的多个视野归入同一只鼠。在按文件名运行的批次中，如果任何纳入视野缺少小鼠 ID，则整批按文件汇总，并保留每个 ROI 的测量值。

### 两个视野的合成报告示例

下表给出导出测试使用的模拟体积。每组各有一只鼠，每只鼠各纳入一个视野、两个 ROI，共 **2 个视野、4 个有效 ROI、2 只鼠**。

| 组别 / 小鼠 | 两个 ROI 的分子 / 分母（µm³） | ROI 百分比的均值 | 按体积加权的百分比 |
|---|---|---:|---:|
| DemoA / M01 | 10 / 100，60 / 200 | 20.00% | 23.33% |
| DemoB / M02 | 15 / 100，40 / 100 | 27.50% | 27.50% |

第一行的两个 ROI 各占 10% 和 30%。加权结果使用体积之和，即 70 / 300 × 100%。在 `backend` 目录运行 `py -3.13 -B -m unittest discover -s tests -p test_excel_delivery.py -v` 可复核工作簿中的这些结果。此示例从模拟体积开始，无需运行 Imaris。

---

## 核心特性 / Key Features

- **科研数据可信闭环 / Verifiable Scientific Pipeline**：直接驱动 Imaris 10.1 原生建面内核锁定定量口径，并在每个视野保存后从输出 `.ims`（HDF5）独立回读核验原始通道体素完整性、ROI 边界、阈值、平滑参数与 Surface 体积；支持源图 SHA-256 指纹防错配。
- **免校准纯接口全自动执行 / Calibration-Free ImarisXT Execution**：全面移除 `Edit / Unify` 屏幕坐标校准与模拟鼠标点击，所有建面（`fragment_sum` 碎片体积汇总）与 ROI 局部掩膜（`NumPy` 切片向量化）均通过原生 ImarisXT 接口完成，无需定位按钮，也无需核对显示分辨率、DPI 缩放或窗口焦点；支持 `MOAB2_DATA_DIR` 外置数据目录与旧版工程无损迁移。
- **并发与断电自愈 / Concurrency & Crash Resilience**：前端三路合并与操作级撤销保护，防止多标签页覆盖选区；后端原子 JSON 写入、`history/` 损坏自动回滚、按视野检查点断点续跑、磁盘/内存防爆保护及防休眠机制。
- **安全本地服务 / Local-Only Security**：HTTP 服务严格绑定 `127.0.0.1`，具备 `Host`/`Origin`/CSP 校验与路径穿越拦截；不向外部上传任何科研图像或实验数据。

---

## 仓库结构 / Repository Structure

```text
moab2-roi-tool/
├── .github/workflows/ci.yml  # GitHub Actions CI（前端 lint/test/build + 后端 syntax/unittest）
├── .gitignore
├── .gitattributes
├── CHANGELOG.md              # 版本变更记录
├── LICENSE                   # MIT 开源协议
├── README.md
├── frontend/                 # React 19 + TypeScript + Vite 前端工作台源码
│   ├── src/
│   ├── tests/                # 前端单元测试 (node:test)
│   └── scripts/              # 部署脚本 (构建至 backend/web 或自定义便携包目录)
└── backend/                  # Python 本地服务、ImarisXT 驱动引擎、HDF5 核验与 Excel 导出
    ├── app.py                # 本地 HTTP 服务入口 (127.0.0.1:8765)
    ├── core.py               # 状态管理、原子写入、SHA-256 指纹与 ROI 坐标数学
    ├── analysis_manager.py   # 批处理调度、历史恢复与并发锁控制
    ├── batch_runner.py       # 逐视野队列执行、断点续跑与独立交付
    ├── completion_recovery.py# 完成后核验、修复与缺件重建
    ├── excel_delivery.py     # 纯 Python Excel（汇总 + 按鼠分册 + 参数质控）原子导出
    ├── engine/               # Imaris 10.1 XT 交互、环境绑定、转换与 HDF5 核验（兼容 Python 3.7+）
    ├── tests/                # 后端单元测试与回归测试
    └── web/                  # 预构建的前端静态产物（支持克隆后免 Node.js 直接运行后端）
```

---

## 运行环境要求 / Prerequisites

- **操作系统**：Windows 10 / Windows 11（64 位）
- **Imaris 软件**：已安装 **Bitplane Imaris 10.1.x**（需具备 **ImarisXT** 模块授权）
- **源码运行环境**（仅使用 GitHub Releases 便携包可跳过）：
  - **Python 3.13**（主服务、HDF5 核验与 Excel 导出，依赖见 [backend/requirements.txt](backend/requirements.txt)）
  - **64 位 Python 3.7**（运行 Imaris 10.1 的 `ImarisLib` XT 接口）
  - **Node.js 24+**（仅修改/构建前端时需要）

---

## 快速开始 / Quick Start

### 方式一：普通实验室用户（推荐 · 下载便携版）

1. 若 **Releases** 已提供便携包，下载对应版本的 `MOAB2_ROI_Tool_v*_Portable_*.zip`，并将 `Get-FileHash -Algorithm SHA256 压缩包路径` 的结果与同版本发布的校验值核对。仅提供源码时，使用下方的源码运行步骤。
2. **解压前**右键 `.zip` → **属性** → 勾选底部的 **“解除锁定 (Unblock)”** → 确定后解压至非系统盘英文短路径（例如 `D:\MOAB2_ROI_Tool`）。
3. 双击 **`启动选区工具.cmd`**，浏览器自动打开工作台。
4. 进入 **“统计”** 页面，依次完成 **① Imaris 10.1 目录识别 → ② ImarisXT 通信自检** 即可开始分析（`v0.5.0` 起已移除屏幕校准步骤）。自检需要空闲场景，如已打开其他文档，请先保存并关闭该文档。

详细日常操作指引见 [backend/README.md](backend/README.md)。

### 方式二：开发者源码运行与构建

#### 1. 安装后端依赖并启动服务

从仓库根目录打开 PowerShell。系统已通过 Windows Python Launcher 注册 64 位 Python 3.7 时，可以这样启动：

```powershell
cd backend
$env:MOAB2_PYTHON37 = (py -3.7-64 -c "import sys; print(sys.executable)").Trim()
py -3.13 -m pip install -r requirements.txt
py -3.13 -B -X utf8 app.py --port 8765
```

也可在启动前将 `MOAB2_PYTHON37` 设为现有 64 位 Python 3.7 的 `python.exe` 绝对路径。未设置时，工具使用 `backend/runtime/python37/python.exe`，便携版已包含这个运行时。3.7 专供 XT 通信，`requirements.txt` 由 3.13 安装。“统计 → ImarisXT 通信自检”会显示解释器路径，并在启动 Imaris 前检查其版本和位数。

访问 `http://127.0.0.1:8765/` 即可打开界面（`backend/web/` 已包含预构建静态资源）。

#### 2. 前端开发、测试与部署构建

从仓库根目录另开一个 PowerShell 窗口。

```powershell
cd frontend
npm ci
npm run lint
npm test
npm run dev       # 本地开发热更新
npm run deploy    # lint -> test -> tsc & vite build -> 同步产物到 ../backend/web/
```

如需构建输出到外部便携包目录，可通过环境变量指定目标 `web` 目录：

```powershell
$env:MOAB2_PORTABLE_WEB = "D:\MOAB2_ROI_Tool\web"
npm run deploy
```

#### 3. 运行后端单元测试

```powershell
cd backend
python -B -m unittest discover -s tests -v
```

> 注：部分真实历史批次兼容测试在未设置 `MOAB2_REAL_RUN_ID` 环境变量时会自动 `skipTest`，所有合成与隔离回归用例均可独立运行。

---

## 开源协议与声明 / License & Disclaimer

- 本项目基于 [**MIT License**](LICENSE) 开源。
- 本仓库**不包含**任何 Bitplane / Oxford Instruments Imaris 商业软件本体、`ImarisLib` 模块或授权文件；实际三维表面重构需在用户本机已合法授权安装的 Imaris 10.1 环境下运行。
- 仓库内默认参数预设（如示例蛋白名与阈值）仅用于演示串联掩膜流程；正式实验分析前请务必根据本批次共聚焦成像条件核对通道映射与强度阈值。
