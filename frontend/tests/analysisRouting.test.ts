import { describe, it } from 'node:test'
import assert from 'node:assert/strict'
import type { BackendAnalysisStatus } from '../src/types.ts'
import {
  buildRepairRequest,
  buildVerifyRequest,
  isDisplayedBatchAligned,
  shouldApplyAnalysisResponse,
} from '../src/utils/analysisRouting.ts'

describe('analysisRouting (P1-F repair target binding & P2-3a history/current isolation)', () => {
  it('binds repair strictly to viewedBatch or latest.id + matching output_dir and ignores runOutputDir input box', () => {
    const status: BackendAnalysisStatus = {
      running: false,
      results: [],
      field_states: [],
      latest: {
        id: '20261122_latest',
        run_dir: 'D:/runs/20261122_latest',
        output_dir: 'D:/outputs/latest_out',
        status: 'needs_repair',
        repairable: true,
      },
      history: [
        {
          id: '20261122_latest',
          status: 'needs_repair',
          custom: true,
          output_dir: 'D:/outputs/latest_out',
        },
        {
          id: '20261121_hist',
          status: 'needs_repair',
          custom: true,
          output_dir: 'D:/outputs/hist_out',
        },
      ],
    }

    // Viewing loaded historical/custom batch (analysis.latest reflects loaded batch)
    const histStatus: BackendAnalysisStatus = {
      ...status,
      latest: {
        id: '20261121_hist',
        run_dir: 'D:/runs/20261121_hist',
        output_dir: 'D:/outputs/hist_out',
        status: 'needs_repair',
        repairable: true,
      },
    }
    const histReq = buildRepairRequest(histStatus, '20261121_hist', true)
    assert.deepEqual(histReq, {
      skipCompleted: true,
      outputDir: 'D:/outputs/hist_out',
      repair: true,
      runId: '20261121_hist',
    })

    // Viewing latest batch (viewedBatch === '')
    const latestReq = buildRepairRequest(status, '', false)
    assert.deepEqual(latestReq, {
      skipCompleted: false,
      outputDir: 'D:/outputs/latest_out',
      repair: true,
      runId: '20261122_latest',
    })

    // Missing run_id yields null instead of guessing
    const noIdStatus: BackendAnalysisStatus = {
      running: false,
      results: [],
      field_states: [],
      latest: {
        status: 'needs_repair',
        repairable: true,
      },
      history: [],
    }
    assert.equal(buildRepairRequest(noIdStatus, '', true), null)
  })

  it('disables repair while switchingBatch or when viewedBatch mismatches loaded analysis.latest.id', () => {
    const status: BackendAnalysisStatus = {
      running: false,
      results: [],
      field_states: [],
      latest: {
        id: 'custom-current',
        run_dir: 'D:/runs/custom-current/batch',
        output_dir: 'custom-one',
        status: 'needs_repair',
        repairable: true,
      },
      history: [
        { id: 'custom-current', status: 'needs_repair', custom: true, output_dir: 'custom-one' },
        { id: 'example-historical', status: 'needs_repair', custom: true, output_dir: 'custom-historical' },
      ],
    }

    assert.equal(buildRepairRequest(status, 'example-historical', true, false), null)
    assert.equal(buildRepairRequest(status, 'example-historical', true, true), null)
    assert.equal(buildRepairRequest(status, '', true, true), null)
    assert.equal(buildRepairRequest(status, '', true, false, 'Fixture history unavailable'), null)

    // Verify request must also be blocked whenever switchingBatch, batchLoadError, or viewedBatch !== latest.id
    assert.equal(isDisplayedBatchAligned(status, 'example-historical', false, null), false)
    assert.equal(isDisplayedBatchAligned(status, '', false, null), true)
    assert.equal(isDisplayedBatchAligned(status, '', true, null), false)
    assert.equal(isDisplayedBatchAligned(status, 'custom-current', false, 'Fixture history unavailable'), false)
    assert.equal(buildVerifyRequest(status, 'example-historical', false, null), null)
    assert.equal(buildVerifyRequest(status, 'example-historical', true, null), null)
    assert.equal(buildVerifyRequest(status, 'custom-current', false, 'Fixture history unavailable'), null)
    assert.deepEqual(buildVerifyRequest(status, '', false, null), { runId: 'custom-current' })
    assert.deepEqual(buildVerifyRequest(status, 'custom-current', false, null), { runId: 'custom-current' })
  })

  it('drops stale or cross-view /api/analysis responses', () => {
    assert.equal(shouldApplyAnalysisResponse(5, 5, 'run_hist', 'run_hist'), true)
    assert.equal(shouldApplyAnalysisResponse(4, 5, 'run_hist', 'run_hist'), false)
    assert.equal(shouldApplyAnalysisResponse(5, 5, 'run_hist', ''), false)
    assert.equal(shouldApplyAnalysisResponse(5, 5, '', 'run_hist'), false)
  })
})
