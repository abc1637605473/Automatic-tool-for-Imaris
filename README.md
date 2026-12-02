# MOAB2 ROI Studio

**3D Confocal ROI Curation & Calibration-Free Imaris 10.1 (ImarisXT) Chained-Mask Quantification Workbench**

**English** | [简体中文](README_zh.md)

[![CI](https://github.com/abc1637605473/Automatic-tool-for-Imaris/actions/workflows/ci.yml/badge.svg)](https://github.com/abc1637605473/Automatic-tool-for-Imaris/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Version](https://img.shields.io/badge/Version-v0.5.1-green.svg)](CHANGELOG.md)
[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11%20%2B%20Imaris%2010.1-lightgrey.svg)](#prerequisites)
[![Python](https://img.shields.io/badge/Python-3.13%20%2F%203.7-3776AB.svg)](#prerequisites)
[![Frontend](https://img.shields.io/badge/Frontend-React%2019%20%2B%20TypeScript-61DAFB.svg)](#prerequisites)

---

## Overview

**MOAB2 ROI Studio** is a local full-stack workbench for quantitative 3D multi-channel confocal microscopy (`.oib`, `.nd2`, and `.ims`). It is built for **3-channel chained-mask 3D surface quantification** (`Cell -> Compartment in Cell -> Engulfed Target vs. Total Target`), combining collaborative 3D ROI curation, unattended batch execution via native **Bitplane Imaris 10.1 (`ImarisXT`)**, independent HDF5 readback verification, and hierarchical Excel/CSV reporting.

Although `IBA1` (Cell), `CD68` (Compartment), and `MOAB2` (Target) are provided as built-in template defaults, **all channel mappings, protein labels, intensity thresholds, and smoothing parameters are fully customizable** in the UI for general 3-channel engulfment and colocalization workflows (such as `IBA1 / CD68 / PSD95` synaptic pruning, `IBA1 / CD68 / Aβ`, or `GFAP / LAMP1 / Target`).

Key engineering guarantees:
- **Calibration-free native ImarisXT execution**: Aggregates fragment volumes directly via `GetStatisticsByName('Volume')` (`fragment_sum`) and applies ROI-scoped vectorized masking with NumPy (`mask_scope = 'roi'`), removing screen coordinate calibration and simulated UI clicks.
- **Independent HDF5 & SHA-256 verification**: After Imaris saves each `.ims` deliverable, a separate Python process reads the HDF5 file directly to verify unmodified raw channel voxels, active ROI bounds, fixed thresholds, smoothing settings, object counts, derived mask channels, and summed Surface volumes.
- **Biological-unit-aware reporting**: Automatically summarizes measurements per animal (`group + mouse_id`) or falls back to file-level reporting when animal IDs are absent in filename-order batches.

---

## Workflow Architecture

```mermaid
flowchart LR
  A["1. Raw 3D Confocal (.oib / .nd2 / .ims)"] --> B["2. Sample Registry & 3D ROI Curation (1-based closed voxels, dual-channel LUT)"]
  B --> C["3. Imaris 10.1 ImarisXT Engine (fragment_sum + NumPy ROI Mask)"]
  C --> D["4. Independent HDF5 & SHA-256 Readback Audit"]
  D --> E["5. Atomic Deliverables (Summary + Per-Mouse Excel, CSV, Verified .ims)"]
```

---

## Quantification Method & Metrics

Within each confirmed 3D ROI `[x0, x1, y0, y1, z0, z1]` (1-based inclusive voxel coordinates, with reversible Z-order normalization guarded), the pipeline runs four Surface reconstruction stages using fixed manual lower intensity thresholds and surface smoothing:

1. **Cell (`V_Cell`)**: Reconstructs the host cell body surface (e.g., `IBA1`) on the raw cell channel and masks the compartment channel inside the ROI bounding box (`Cell Mask`).
2. **Compartment in Cell (`V_Compartment in Cell`)**: Reconstructs the intracellular compartment (e.g., `CD68`) from the cell-masked compartment channel and masks the target channel inside the ROI bounding box (`Compartment Mask`).
3. **Engulfed Target (`V_Target in Compartment`)**: Reconstructs the target signal (e.g., `MOAB2`) from the compartment-masked target channel.
4. **Total Target (`V_Total Target`)**: Reconstructs the total target signal independently from the raw target channel inside the exact same ROI, using identical target threshold and smoothing parameters.

At every stage, volume is computed by summing all reconstructed Surface fragment volumes within the ROI (`fragment_sum`). The two primary derived metrics per ROI are:

$$
\text{Engulfed Fraction (\%)} = \frac{V_{\text{Target in Compartment}}}{V_{\text{Total Target}}} \times 100\%, \qquad \text{Compartment / Cell Ratio} = \frac{V_{\text{Compartment in Cell}}}{V_{\text{Cell}}}
$$

- **Zero-denominator handling**: When `V_Total Target == 0`, the ROI is marked invalid (`valid = false`) and its percentage is left blank (no division-by-zero or artificial zero). Similarly, `Compartment / Cell Ratio` is left blank when `V_Cell == 0`.
- **Biological unit aggregation**: When all included fields specify a `mouse_id`, measurements are grouped by `(group, mouse_id)` so multiple fields/ROIs from one animal aggregate to one biological unit (`mouse_summary` + per-mouse workbooks). In filename-order mode, if any included field lacks a `mouse_id`, the batch automatically switches to file-level reporting while preserving per-ROI rows.

### Synthetic 2-Field Report Example

Consider a minimal 2-group cohort (1 mouse per group, 1 field per mouse, 2 valid ROIs per field; **2 fields, 4 valid ROIs, 2 mice**):

| Group / Mouse | Two ROIs: Numerator / Denominator (`µm³`) | Mean of ROI Percentages | Volume-Weighted Percentage |
|---|---|---:|---:|
| `DemoA` / `M01` | `10 / 100`, `60 / 200` | `20.00%` | `23.33%` |
| `DemoB` / `M02` | `15 / 100`, `40 / 100` | `27.50%` | `27.50%` |

For `DemoA / M01`, the two ROIs have individual percentages of `10%` and `30%` (mean `20.00%`), while volume-weighted pooling uses total volumes `(10 + 60) / (100 + 200) × 100% = 23.33%`. You can verify these workbook formulas offline (without Imaris) from `backend/`:

```powershell
py -3.13 -B -m unittest discover -s tests -p test_excel_delivery.py -v
```

---

## Validation & Benchmark

Evaluated on a real 60× 4-channel confocal cohort (**94 fields / 136 ROIs**, Windows portable distribution):

| Metric | Legacy `v0.4.1` (`Edit / Unify` GUI + Full-Frame Mask) | Current `v0.5.0+` (`fragment_sum` + NumPy ROI Mask) | Result |
|---|---:|---:|---|
| End-to-End Runtime (94 fields / 136 ROIs) | `128.61 min` | `41.06 min` | **3.13× speedup** |
| Numerical Agreement (4 Stages & Ratio) | Reference | Pure ImarisXT `fragment_sum` | **Pearson `r > 0.9999997`** |
| Post-Save HDF5 Verification Pass Rate | Verified | Independent HDF5 readback (`objects == pieces`, mask channels, raw voxels, ROI bounds) | **100% pass** |

---

## Key Features

- **Verifiable Scientific Pipeline**: Drives Imaris 10.1 natively with locked thresholds/smoothing, hashes source files (`SHA-256`) to prevent sample-source mismatch, and independently verifies every saved `.ims` via HDF5 readback before accepting results.
- **Calibration-Free ImarisXT Execution**: Replaces screen-pixel button locators and GUI clicking with native `ImarisXT` API calls (`fragment_sum` + vectorized ROI-subvolume NumPy masking), immune to resolution, DPI scaling, and focus drift. Supports external `MOAB2_DATA_DIR` storage and lossless legacy project migration.
- **Concurrency & Crash Resilience**: Multi-tab React frontend with three-way state merge and operation-level undo; atomic fsync JSON writes, automatic `history/` corruption rollback, per-field checkpoint resumption, RAM/disk guardrails with automatic between-field Imaris recycling, and Windows wake-lock protection during unattended runs.
- **Local-Only Security**: HTTP server binds strictly to `127.0.0.1` with `Host`/`Origin`/CSP validation and path-traversal protection. Raw imaging data never leaves the local workstation.

---

## Outputs & Deliverables

| Artifact | Location (under batch output folder) | Contents |
|---|---|---|
| **Master Summary Workbook** | `*.xlsx` (atomic staged publish) | Summary sheet (`小鼠汇总` or `文件汇总`), per-mouse detail sheets, `全部ROI明细` (all ROI rows), and `参数与质控` (thresholds, smoothing, method mode, HDF5 QC) |
| **Per-Mouse Workbooks** | Per-mouse subdirectory (`*.xlsx`) | Collapsible/expandable outline workbooks per biological unit (`group + mouse_id`), with Windows long-path (`>260` chars) support |
| **Hierarchical CSV Summaries** | `*.csv` | 4-level flat CSV exports (ROI, field, mouse, and group summaries) for downstream R/Python/GraphPad analysis |
| **Verified Standalone `.ims` Files** | `Imaris结果文件/` | Single-copy verified Imaris scenes containing the original channels, derived mask channels, and all 4 Surface reconstructions |

---

## Prerequisites

- **OS**: Windows 10 / Windows 11 (64-bit)
- **Imaris**: Licensed **Bitplane Imaris 10.1.x** with the **ImarisXT** module enabled
- **Source-Run Dependencies** *(not needed when using the standalone Windows portable `.zip`)*:
  - **Python 3.13**: Main backend server, HDF5 verification, and pure-Python Excel export ([backend/requirements.txt](backend/requirements.txt))
  - **64-bit Python 3.7**: Runs `ImarisLib` / Ice XT bindings ([backend/portable-requirements-py37.txt](backend/portable-requirements-py37.txt) for `numpy==1.21.6` ROI masking acceleration)
  - **Node.js 24+**: Only required if modifying or rebuilding the React frontend

---

## Quick Start

### Option 1: Portable Release (Recommended for Lab Workstations)

1. Download `MOAB2_ROI_Tool_v*_Portable_*.zip` from **Releases** (if provided) and verify its hash using `Get-FileHash -Algorithm SHA256 <zip_path>`.
2. **Before extracting**, right-click the `.zip` -> **Properties** -> check **Unblock** -> click **OK**, then extract to a short ASCII path on a spacious non-system drive (e.g., `D:\MOAB2_ROI_Tool`).
3. Double-click `启动选区工具.cmd` to start the local server and open the workbench in your browser.
4. Go to the **Analysis (统计指挥台)** tab, confirm the **Imaris 10.1** install directory, and click **Run ImarisXT Self-Check** (ensure Imaris has an idle scene with no unsaved open document).

Detailed Chinese day-to-day lab instructions are in [backend/README.md](backend/README.md).

### Option 2: Run from Source (Developers)

#### 1. Install Backend Dependencies & Start Server

Open PowerShell at the repository root:

```powershell
cd backend
py -3.13 -m pip install -r requirements.txt
# Install NumPy 1.21.6 into 64-bit Python 3.7 for ROI-scoped masking acceleration
py -3.7-64 -m pip install -r portable-requirements-py37.txt
$env:MOAB2_PYTHON37 = (py -3.7-64 -c "import sys; print(sys.executable)").Trim()
py -3.13 -B -X utf8 app.py --port 8765
```

If `MOAB2_PYTHON37` is unset, the backend automatically looks for a bundled `backend/runtime/python37/python.exe` (included in portable builds). Open `http://127.0.0.1:8765/` in your browser (`backend/web/` already contains pre-built static frontend assets).

#### 2. Frontend Development, Testing & Deployment

In a separate PowerShell window at the repository root:

```powershell
cd frontend
npm ci
npm run lint
npm test
npm run dev       # Vite dev server with HMR
npm run deploy    # lint -> test -> tsc & vite build -> atomic deploy to ../backend/web/
```

To deploy frontend assets directly into an existing portable folder:

```powershell
$env:MOAB2_PORTABLE_WEB = "D:\MOAB2_ROI_Tool\web"
npm run deploy
```

#### 3. Run Backend Unit Tests

```powershell
cd backend
py -3.13 -B -m unittest discover -s tests -v
```

> Note: Tests targeting private historical real-cohort directories automatically skip when `MOAB2_REAL_RUN_ID` is unset; all synthetic, concurrency, verification, and isolation regression suites run standalone.

---

## Scope & Limitations

- **Supported Formats**: 3D confocal `.oib`, `.nd2`, and `.ims` stacks.
- **Dimensional Scope**: Designed for single-timepoint (`T = 1`) 3D z-stacks; multi-position `.nd2` files (`P > 1`) must be split into single fields before import.
- **Segmentation Model**: Uses fixed manual lower intensity thresholds and surface grain-size smoothing (optimized for standardized multi-batch quantitative comparison rather than adaptive per-field thresholding).
- **Platform & Session Requirements**: Requires Windows 10/11 (64-bit) with locally licensed Bitplane Imaris 10.1.x + ImarisXT; ImarisXT self-checks require an idle Imaris scene.

---

## Repository Structure

```text
Automatic-tool-for-Imaris/
├── .github/workflows/ci.yml      # GitHub Actions CI (Frontend Ubuntu/Node 24 + Backend Windows/Py 3.13)
├── CITATION.cff                  # Machine-readable software citation metadata
├── CHANGELOG.md                  # Release history and benchmark records
├── LICENSE                       # MIT License
├── README.md                     # English documentation (primary homepage)
├── README_zh.md                  # 简体中文完整文档
├── frontend/                     # React 19 + TypeScript + Vite workbench
│   ├── src/                      # Canvas ROI editor, sample table, method config, batch console
│   ├── tests/                    # Unit tests (node:test)
│   └── scripts/                  # Atomic frontend deploy script (deploy-to-portable.mjs)
└── backend/                      # Local HTTP server, ImarisXT engine, HDF5 audit & Excel delivery
    ├── app.py                    # Local-only 127.0.0.1 HTTP server & API routes
    ├── core.py                   # Project state, atomic JSON writes, SHA-256, ROI math
    ├── sample_registry.py        # Group/mouse/section governance & natural-order fallback
    ├── analysis_manager.py       # Batch orchestration, recovery state & lock coordination
    ├── batch_runner.py           # Field queue execution, checkpoint resume & IMS routing
    ├── completion_recovery.py    # Post-batch verification, repair & missing-delivery rebuild
    ├── excel_delivery.py         # Pure-Python Excel & CSV hierarchical workbook builder
    ├── resources.py              # RAM/disk telemetry, auto-recycling & safe cache cleanup
    ├── build_portable.py         # Standalone Windows x64 portable ZIP builder & SHA256SUMS verifier
    ├── engine/                   # Python 3.7+ compatible ImarisXT worker, HDF5 inspector & verifier
    ├── tests/                    # Backend regression & verification unit tests
    └── web/                      # Pre-built frontend assets (allows running backend without Node.js)
```

---

<details>
<summary><strong>Upgrading from v0.4.x (`Edit → Unify` workflow)</strong></summary>

- Starting in `v0.5.0` / `v0.5.1`, screen-calibrated `Edit → Unify` GUI clicking has been removed in favor of pure `ImarisXT` `fragment_sum` volume aggregation and ROI-scoped NumPy masking (`mask_scope = 'roi'`).
- Execution-method isolation (`fragment_sum` + `roi` vs. legacy `unify` + `full_frame`) prevents silent cross-method cache reuse or mixed-method batch resumption (`[E_METHOD_MISMATCH]`). Legacy batches remain readable as historical records; re-running with the new engine starts a clean batch under the verified v0.5 method profile.
- Use **Transfer / Handover -> Import Legacy Directory** (or **Reset -> Migrate from Legacy Version**) inside the workbench to import fields, ROIs, naming rules, and previews into a fresh portable installation without altering your old directory.

</details>

---

## Citation

If this tool assists your confocal imaging analysis or publication, please use GitHub's **"Cite this repository"** button (powered by [CITATION.cff](CITATION.cff)) or cite:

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

## License & Disclaimer

- Released under the [**MIT License**](LICENSE).
- This repository **does not** contain any Bitplane / Oxford Instruments Imaris commercial binaries, `ImarisLib` modules, or license files; 3D Surface reconstruction runs against your locally licensed Imaris 10.1 installation.
- Built-in protein names (`IBA1`, `CD68`, `MOAB2`) and default threshold values are demonstration presets only—always verify channel assignments, intensity thresholds, and smoothing parameters for your imaging setup before formal experiments.
