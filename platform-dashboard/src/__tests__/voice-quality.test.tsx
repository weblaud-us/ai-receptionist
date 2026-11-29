import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { VoiceQualityReport, VoiceQualityStats } from '@/lib/platform'

// The voice-quality page (plan 2026-11-29 §9) with its data replaced: it shows the launch-gate numbers,
// flags the ones over target, and lists practices.
const stats = (over: Partial<VoiceQualityStats> = {}): VoiceQualityStats => ({
  calls: 120, response_p50_s: 0.72, response_p95_s: 1.6, fallback_calls: 1, fallback_rate: 0.0083, stall_calls: 2,
  stall_rate: 0.0167, audio_stalls: 5, audio_stalls_starved: 4, honesty_guard_hits: 0, clinical_guard_hits: 0,
  asked_if_ai_calls: 6, asked_if_ai_rate: 0.05, early_hang_ups: 3, early_hang_up_rate: 0.025, transferred: 4,
  messages: 10, pause_sounds: 30, backchannels: 80, ...over,
})
let report: VoiceQualityReport | undefined

vi.mock('@/lib/platform', () => ({
  useVoiceQuality: () => ({ data: report, isLoading: false, error: null }),
}))

afterEach(cleanup)

describe('Voice quality', () => {
  it('shows the launch-gate numbers, flags what is over target, and lists practices', async () => {
    report = {
      days: 7, since: '2026-11-22T00:00:00Z', capped: false, region: 'ap-southeast-2',
      targets: { response_p50_s: 0.8, response_p95_s: 1.4, fallback_rate: 0.02, stall_rate: 0 },
      overall: stats(),
      practices: [{ tenant_id: 'ten_a', name: 'Harbour Smiles', ...stats({ calls: 80 }) }],
    }
    const { default: VoiceQuality } = await import('@/pages/VoiceQuality')
    render(<VoiceQuality />)
    // The summary cards come first; the practice table repeats the numbers.
    expect(screen.getAllByText('0.72 s')[0].className).not.toContain('text-amber')   // under target: plain
    expect(screen.getAllByText('1.60 s')[0].className).toContain('text-amber')       // over the 1.4 s target: flagged
    expect(screen.getAllByText('5.0%').length).toBeGreaterThan(0)                    // callers who asked "are you an AI?"
    expect(screen.getByText('Harbour Smiles')).toBeTruthy()
    expect(screen.getByText(/4 because the machine was overloaded/)).toBeTruthy()
  })

  it('says so when there are no calls yet', async () => {
    report = { days: 7, since: '', capped: false, region: '', targets: { response_p50_s: 0.8, response_p95_s: 1.4,
      fallback_rate: 0.02, stall_rate: 0 }, overall: stats({ calls: 0 }), practices: [] }
    const { default: VoiceQuality } = await import('@/pages/VoiceQuality')
    render(<VoiceQuality />)
    expect(screen.getByText('No finished calls in this period')).toBeTruthy()
  })
})
