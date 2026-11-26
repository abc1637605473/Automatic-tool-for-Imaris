export type Theme = 'light' | 'dark'
export type NavTab = 'select' | 'data' | 'method' | 'analysis'
export type DrawerType = null | 'resources' | 'export' | 'shortcuts' | 'reset'
export type DirectoryGroupMode = 'subfolder' | 'manual'
export type ImageFormat = 'OIB' | 'ND2' | 'IMS'
export type CanvasTool = 'draw' | 'select' | 'pan'
export type DisplayMode = 'overlay' | 'target' | 'cell'
export type OrgMode = 'hierarchy' | 'filename_order'

export type EffectiveFieldStatus =
  | 'unreviewed'
  | 'pending'
  | 'selected'
  | 'complete'
  | 'running'
  | 'preparing'
  | 'releasing'
  | 'verifying'
  | 'exporting'
  | 'retrying'
  | 'queued'
  | 'stopped'
  | 'failed'
  | 'needs_repair'
  | 'empty'
  | 'excluded'
  | 'needs_review'
  | 'source_alternative'

export interface BackendRoi {
  id: string
  /** 1-based inclusive [xmin, xmax, ymin, ymax, zmin, zmax] */
  roi: [number, number, number, number, number, number]
  z_confirmed?: boolean
  z_source?: string
  decision: 'keep' | 'pending'
  note: string
  created_at?: string
  confirmed_at?: string
  updated_at?: string
  confirmation_source?: string
}

export interface BackendSample {
  group: string
  mouse_id: string
  section_id: string
  field_id: string
}

export interface BackendSampleReview {
  eligible: boolean
  needs_review: boolean
  source_alternative: boolean
  reasons: string[]
  duplicate_ids: string[]
  primary_id?: string
}

export interface BackendField {
  id: string
  name: string
  path: string
  format: ImageFormat
  size_xyz: [number, number, number]
  spacing_xyz_um: [number, number, number]
  channels: string[]
  status: 'unreviewed' | 'selected' | 'empty' | 'excluded'
  preview_ready: boolean
  review_note: string
  next_roi_number: number
  directory_id?: string
  folder_group?: string
  source_size?: number
  source_mtime_ns?: number
  source_sha256?: string | null
  sample: BackendSample
  sample_review?: BackendSampleReview
  sample_parse?: {
    mode?: string
    issues?: string[]
    at?: string
  }
  rois: BackendRoi[]
}

export interface BackendMethodRole {
  protein: string
  channel: number // 1-based
  threshold: number
}

export interface BackendMethod {
  roles: {
    target: BackendMethodRole
    cell: BackendMethodRole
    compartment: BackendMethodRole
  }
  smooth_um: number
  confirmed: boolean
  confirmed_at?: string
  is_template_defaults?: boolean
  template_defaults_acknowledged?: boolean
  selection_rule: string
  parameter_note: string
  automatic_threshold: boolean
  background_subtraction: boolean
  split_touching_objects: boolean
  interpretation?: string
}

export interface BackendSampleConfig {
  groups: string[]
  separator: string
  mouse_parts: number
  group_in_name: boolean
  mouse_allowlist: string[]
  section_max: number | null
  field_max: number | null
  organization_mode: OrgMode
}

export interface BackendSampleReviewSummary {
  eligible_fields: number
  pending_fields: number
  alternative_fields: number
}

export interface BackendDeletedBatch {
  id: string
  label: string
  at?: string
  deleted_at?: string
  fields: BackendField[]
}

export interface BackendProject {
  schema: string
  schema_version?: number
  tool_version?: string
  coordinate_system: string
  revision: number
  project_name: string
  created_at?: string
  updated_at?: string
  recovered_from_backup?: {
    at: string
    snapshot: string
    corrupt_file: string
    error: string
  }
  z_policy: {
    mode: string
    range: [number, number]
  }
  method: BackendMethod
  method_warnings?: string[]
  sample_config: BackendSampleConfig
  sample_review_summary?: BackendSampleReviewSummary
  deleted_field_batches?: BackendDeletedBatch[]
  fields: BackendField[]
}

export interface BackendStateResponse {
  state: BackendProject
  root: string
  data_dir?: string
  version: string
  supports_run_output: boolean
  can_restore_reset: boolean
  stage?: string
}

export interface BackendScanReport {
  source_id: string
  path: string
  scanned_at: string
  found: number
  added: number
  unchanged: number
  deleted_skipped?: number
  issues: { image?: string; path?: string; reason?: string; error?: string }[]
  added_ids: string[]
}

export interface BackendDirectory {
  id: string
  path: string
  recursive: boolean
  formats: string[] // ['.oib', '.nd2', '.ims']
  group: string
  group_mode: DirectoryGroupMode
  last_scan?: BackendScanReport
}

export interface BackendDirectoriesConfig {
  sources: BackendDirectory[]
}

export interface BackendResourcePolicy {
  min_system_free_gb: number
  min_output_free_gb: number
  min_available_ram_gb: number
  max_cache_gb: number
  max_imaris_ram_gb: number
  cleanup_intermediates: boolean
}

export interface BackendResourceSample {
  at?: string
  system_disk_free_gb: number
  output_disk_free_gb: number
  available_ram_gb: number
  total_ram_gb: number
  imaris_ram_gb: number
  cache_gb?: number
  system_temp_imaris_files?: number
  system_temp_imaris_gb?: number
}

export interface BackendResourcesResponse {
  policy: BackendResourcePolicy
  sample: BackendResourceSample
  presets: {
    low_ram_8gb: BackendResourcePolicy
    workstation: BackendResourcePolicy
  }
}

export interface BackendEnvironmentStatus {
  imaris_install: string
  imaris_found: boolean
  python37: string
  python37_found: boolean
  xt: {
    xt_ok?: boolean
    version?: string
    imaris_install?: string
    pid?: number
    checked_at?: string
    error?: string
  }
  calibration: {
    calibrated?: boolean
    layout_matches?: boolean | null
    client_size?: [number, number]
    dpi?: number
    edit?: [number, number]
    unify?: [number, number]
    imaris_version?: string
    imaris_install?: string
    calibrated_at?: string
    verified_at?: string
  }
  system: {
    total_ram_gb: number
    available_ram_gb: number
    recommended_preset: 'low_ram_8gb' | 'workstation'
    imaris_windows_open: number
  }
  registry_backup_exists: boolean
}

export interface BackendAnalysisResultRow {
  group: string
  mouse_id: string
  section_id: string
  field_id: string
  image: string
  source?: string
  roi_id: string
  engulfed_um3: number
  total_um3: number
  percent: number
  cd68_um3?: number
  iba1_um3?: number
  cd68_iba1_ratio?: number | null
  valid: boolean
}

export interface BackendFieldState {
  id?: string
  name?: string
  image?: string
  source: string
  group?: string
  mouse_id?: string
  section_id?: string
  field_id?: string
  roi_count?: number
  status: string
  reused?: boolean
  error?: string
}

export interface BackendSourceError {
  id?: string
  source: string
  error: string
}

export interface BackendAnalysisStatus {
  running: boolean
  statistical_unit?: 'mouse' | 'file'
  starting?: boolean
  stage?: string
  active_field?: string
  live_field?: string
  error?: string
  latest?: {
    id?: string
    run_dir?: string
    output_dir?: string
    status?: string
    error?: string
    repairable?: boolean
    delivery_only?: boolean
    damaged_fields?: {
      id: string
      source: string
      image?: string
      error: string
    }[]
    damaged_deliveries?: {
      path: string
      expected_sha256?: string
      actual_sha256?: string
      error?: string
    }[]
    verification?: {
      field_count?: number
      roi_count?: number
    }
  } | null
  progress?: {
    roi?: string
    stage?: string
    event?: string
  } | null
  results: BackendAnalysisResultRow[]
  history: { id: string; status: string; error?: string; custom?: boolean; output_dir?: string }[]
  field_states: BackendFieldState[]
  batch?: {
    fields: BackendFieldState[]
    status?: string
    skipped_completed?: string[]
    resource_stop_reason?: string[]
    resources?: BackendResourceSample
  } | null
  resources?: BackendResourceSample | null
  completed_sources?: string[]
  source_errors?: BackendSourceError[]
  matches_current_selection?: boolean
  sample_review_pending_fields?: number
}

export interface BackendSamplePreviewRow {
  id: string
  name: string
  before: BackendSample
  sample: BackendSample
  review: BackendSampleReview
}

export interface BackendSamplePreviewResponse {
  id: string
  rows: BackendSamplePreviewRow[]
}

export interface BackendDeletePreviewPlan {
  scope: 'field' | 'section' | 'mouse'
  id: string
  revision: number
  label: string
  field_ids: string[]
  field_count: number
  roi_count: number
  kept_count: number
  names: string[]
}

export interface BackendCalStartResult {
  pid: number
  client_size: [number, number]
  dpi: number
  version: string
  image_url: string
  panel_url: string
}

export interface BackendCalEditResult {
  edit: [number, number]
  client_size: [number, number]
  dpi: number
  image_url: string
  panel_url: string
}

export interface ResetOptions {
  clearDirectoriesAndFields: boolean
  clearRoisOnly: boolean
  clearInternalCache: boolean
  resetGroupsAndRules: boolean
}

export interface LogEntry {
  id: string
  time: string
  level: 'PASS' | 'RUN' | 'INFO' | 'WARN'
  text: string
}

export interface RamSample {
  label: string
  imarisGb: number
  availGb: number
}
