# Changelog

All notable changes to **MOAB2 ROI Studio** will be documented in this file.

## [0.4.1] - 2026-11-26

### Added
- **3D Confocal ROI Workbench**: Interactive React 19 + TypeScript UI supporting `.oib`, `.nd2`, and `.ims` microscopy volumes, dual-channel LUT preview tuning, 1-based closed voxel ROI coordinates, global Z-range policy, and multi-tab three-way merge conflict protection.
- **Chained-Mask Imaris 10.1 Quantification**: Automated Python 3.7 bridge (`ImarisXT` / Ice) executing sequential surface reconstruction (`Cell -> Compartment in Cell -> Engulfed Target` vs. `Total Target`), guided cross-DPI `Edit / Unify` (2→1 merge) calibration, and `2×2×2` empty dataset release after each field.
- **Independent HDF5 Readback Verification**: Post-save structural audit verifying zero modification to original image channels, active ROI bounds, fixed intensity thresholds, surface smoothing (`0.2 µm`), `Unify` object counts, and 4-stage volumes.
- **Pure-Python Multi-Level Reporting**: Atomic export of summary Excel workbooks (`mouse_summary` or `file_summary`, `ROI_results`, `QC`), per-mouse expandable outline workbooks (with Windows long-path support beyond `MAX_PATH`), `CD68/IBA1` compartment ratios, and hierarchical CSV summaries. Batches with missing mouse IDs in filename-order mode automatically report measurements by file and require animal identities for mouse-level summaries.
- **Crash Resilience & Local Security**: Atomic JSON writes, `history/` corruption rollback, SHA-256 source fingerprinting, per-field checkpoint resumption, legacy directory migration, `MOAB2_DATA_DIR` external data directory support, `MOAB2_PYTHON37` custom 64-bit Python 3.7 XT interpreter configuration and pre-launch validation, and strict `127.0.0.1` Host/Origin/CSP HTTP hardening.
- **Open-Source & Portable Release Infrastructure**: Added `MIT` `LICENSE`, `CHANGELOG.md`, bilingual `README.md`, safe frontend deployment preserving unrelated files, explicit allowlist portable packaging with third-party license notices and `SHA256SUMS`, and GitHub Actions CI workflows for frontend (`ubuntu-latest`, Node 24) and backend (`windows-latest`, Python 3.13).
