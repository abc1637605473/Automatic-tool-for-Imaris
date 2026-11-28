# Changelog

All notable changes to **MOAB2 ROI Studio** will be documented in this file.

## [0.5.1] - 2026-11-28

This release uses ImarisXT directly. The Imaris Edit → Unify button locator, screen calibration, and simulated clicks are removed. Surface fragment volumes are summed through the ImarisXT API (`fragment_sum`). Masks are applied within each ROI using NumPy.

### Fixed

- Record the process ID and creation time before polling ImarisXT so a retry can reuse an instance that is still starting. Limit automatic recycling to positively identified sessions with verified idle scenes.
- Preserve active Imaris documents during self-check and clear the synthetic dataset after a failed check.
- Surface conflicting field status and ROI edits together. Allow draft export when another session has deleted a field.
- Pause with the original field error when a session cannot be safely recycled. Keep the worker running while Imaris CPU time shows continuing activity.
- Keep delivery recovery available until both Excel and IMS outputs are published and batch completion is recorded.

## [0.5.0] - 2026-11-28

### Changed
- **Calibration-Free `fragment_sum` Aggregation**: Removed Imaris UI `Edit / Unify` screen calibration and Win32 click automation (`engine/session_profile.py`, `engine/native_session.py`, `CalibrationModal.tsx`, `/api/environment/cal*`, and `prepare` / `unify-preflight` worker modes). All Surface stage volumes are now aggregated directly via ImarisXT `GetStatisticsByName('Volume')` summation (`aggregation_mode = 'fragment_sum'`), eliminating window focus, DPI scaling, and UI drift failures. (The prior Unify workflow remains available in Git history at `551a26c`.)
- **ROI-Scoped NumPy Vectorized Masking**: Upgraded `engine/xt_worker.py` `mask()` to pass the tight ROI bounding box into `s.GetMask()` and read/write only the ROI `[x0:x1, y0:y1, z0:z1]` sub-volumes instead of full-frame `X×Y×Z` buffers, vectorized with Python 3.7 `numpy==1.21.6` (`runtime/deps37`, `backend/portable-requirements-py37.txt`).
- **Multi-Fragment HDF5 Readback Verification**: Updated `engine/inspect_ims.py`, `engine/verify_run.py`, and `completion_recovery.py` to sum per-object Surface volumes inside `.ims` HDF5 outputs and enforce exact `objects == intended['objects']` matching.
- **Benchmark Validation (`MOAB2_ROI_Tool_Portable`, 94 fields / 136 ROIs)**: End-to-end runtime improved from `128.61 min` (`v0.4.1` Unify) to `41.06 min` (`3.13×` speedup) with `Pearson r > 0.9999997` across all four reconstruction stages and the phagocytic volume ratio.

### Fixed
- **Execution-Method Isolation (`fragment_sum` + `roi` vs. Legacy `unify` + `full_frame`)**: Recorded `volume_aggregation` and `mask_scope` across `project.json`, frozen execution manifests, stage metadata, `final_verified.json`, `verification_report.json`, and Excel `参数与质控` sheets; included both fields and stage-level object/fragment consistency checks in cache reuse (`existing_field`), skip matching (`find_completed_paths`), resume/repair signatures (`selection_signature`, `manifest_matches_eligible`, `batch_runner.run`), and HDF5 verification (`verify_run`, `completion_recovery`) to block silent cross-method reuse or mixed-method resumption.
- **16-Bit ImarisXT Ice Wire Preservation**: Preserved signed `int16` bit patterns in NumPy-vectorized `_apply_mask_slice()` for `eTypeUInt16` volumes (covering `32767`, `32768/-32768`, and `65535/-1`) so `SetDataSubVolumeAs1DArrayShorts` never fails Ice `sequence<short>` marshaling.
- **Strict Derived Mask Channel Verification**: Enforced mandatory presence, exact name matching, and 3D level-0 dataset dimensions (`>= Z×Y×X`, compatible with Imaris block padding) for derived mask channels in both `verify_run.py` and `completion_recovery.py`.

## [0.4.1] - 2026-11-26 (Updated 2026-11-27)

### Fixed (2026-11-27)
- **ImarisXT Cold-Start & Path Alias Reliability**: Pre-created hidden NTFS directory junctions (`engine/native_paths.py`) before `local_env.py` in `Start-Imaris-Local.ps1` and `Run-Local.ps1` (and released via `Restore-Imaris-Registry.ps1 --release`), used ASCII working directories, cleaned orphaned `ImarisServerIce` processes, ordered `SetDataSet` with explicit extents/voxels before `SetSurpassScene`, and added a settle pause + transient crash retry for `xt-check`.
- **Manual-Save Overwrite Protection & Incomplete-Batch Repair**: Detached `GetCurrentFileName()` onto disposable `runtime/temp/batch_idle_*.ims` during `release`, improved `[E_VERIFY_RAW_CHANNEL]` missing/shrunk-channel diagnostics, enabled single-field repair on incomplete batches, verified source SHA-256 hashes before mutating checkpoints during repair, cleaned stale `saved_metadata.json`/`provisional.json`, and preserved custom `output_dir` metadata.
- **Imaris Memory Control, Anti-Deadlock & Watchdog Recovery**: Added backed-up and restorable Imaris 10.1 registry cache/history caps (`DataCacheSize`, `TextureCacheSize`, `HistorySize=0`, `3DPreviewMemoryLimitMB`), automatic between-field Imaris recycling (`6.0 GB` Imaris RAM / `2.0 GB` available RAM with `< 1.5 GB` loop guard / `15` fields), reuse of already-verified same-PID Imaris sessions without redundant per-field preflights (while preserving `imported_*.ims` HDF5 flush before `ds.Clone()`), post-Unify `0.25s` settle, per-step `progress.json` heartbeats, and stall watchdog (`[E_IMARIS_STALLED]`) with automatic forced restart and retry.
- **Automatic Low-Disk Storage Cleanup**: Automatically deletes per-field internal `data/converted_sources` copies and orphan retry/failure `*_result_*.ims` intermediates once field verification passes, and moves verified batch `.ims` results into `outputs/.../Imaris结果文件/` on completion (updating audit pointers to preserve verification compatibility with single-copy disk footprint).

### Added
- **3D Confocal ROI Workbench**: Interactive React 19 + TypeScript UI supporting `.oib`, `.nd2`, and `.ims` microscopy volumes, dual-channel LUT preview tuning, 1-based closed voxel ROI coordinates, global Z-range policy, and multi-tab three-way merge conflict protection.
- **Chained-Mask Imaris 10.1 Quantification**: Automated Python 3.7 bridge (`ImarisXT` / Ice) executing sequential surface reconstruction (`Cell -> Compartment in Cell -> Engulfed Target` vs. `Total Target`), guided cross-DPI `Edit / Unify` (2→1 merge) calibration, and `2×2×2` empty dataset release after each field.
- **Independent HDF5 Readback Verification**: Post-save structural audit verifying zero modification to original image channels, active ROI bounds, fixed intensity thresholds, surface smoothing (`0.2 µm`), `Unify` object counts, and 4-stage volumes.
- **Pure-Python Multi-Level Reporting**: Atomic export of summary Excel workbooks (`mouse_summary` or `file_summary`, `ROI_results`, `QC`), per-mouse expandable outline workbooks (with Windows long-path support beyond `MAX_PATH`), `CD68/IBA1` compartment ratios, and hierarchical CSV summaries. Batches with missing mouse IDs in filename-order mode automatically report measurements by file and require animal identities for mouse-level summaries.
- **Crash Resilience & Local Security**: Atomic JSON writes, `history/` corruption rollback, SHA-256 source fingerprinting, per-field checkpoint resumption, legacy directory migration, `MOAB2_DATA_DIR` external data directory support, `MOAB2_PYTHON37` custom 64-bit Python 3.7 XT interpreter configuration and pre-launch validation, and strict `127.0.0.1` Host/Origin/CSP HTTP hardening.
- **Open-Source & Portable Release Infrastructure**: Added `MIT` `LICENSE`, `CHANGELOG.md`, bilingual `README.md`, safe frontend deployment preserving unrelated files, explicit allowlist portable packaging with third-party license notices and `SHA256SUMS`, and GitHub Actions CI workflows for frontend (`ubuntu-latest`, Node 24) and backend (`windows-latest`, Python 3.13).
