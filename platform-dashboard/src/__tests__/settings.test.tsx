import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { PlatformSettings } from '@/lib/platform-settings'

// The platform Settings page with its data replaced: groups as tabs, where each value comes from, secrets
// only as set / not set, and a legal change asks for a reason before it is sent.
const data: PlatformSettings = {
  env: 'production', rev: 4, updated_at: null, updated_by: '',
  groups: [
    { name: 'Voice & AI', legal: false, items: [
      { key: 'VOICE_LLM_HEDGE_AFTER_S', label: 'Start the fallback after (s)', help: '', type: 'float', min: 0, max: 6,
        value: 2, env_value: 1.5, default: 1.5, source: 'admin', legal: false, restart: false },
      { key: 'VOICE_LLM_MODEL', label: 'Voice LLM model', help: '', type: 'text',
        value: 'gpt-4.1-mini', env_value: 'gpt-4.1-mini', default: 'gpt-4.1-mini', source: 'default', legal: false, restart: false },
    ] },
    { name: 'Compliance', legal: true, items: [
      { key: 'OUTBOUND_DIALER_ENABLED', label: 'Sales dialer master switch', help: '', type: 'bool',
        value: false, env_value: false, default: false, source: '.env', legal: true, restart: false },
    ] },
  ],
  secrets: [{ key: 'OPENAI_API_KEY', set: true }, { key: 'STRIPE_SECRET_KEY', set: false }],
}
const mutate = vi.fn()

// jsdom has no PointerEvent, and Base UI's switch dispatches one when clicked.
if (!('PointerEvent' in window)) Object.assign(window, { PointerEvent: MouseEvent })

vi.mock('@/lib/platform-settings', () => ({
  usePlatformSettings: () => ({ data, isLoading: false, isError: false, error: null, refetch: vi.fn() }),
  useSettingsHistory: () => ({ data: { history: [] }, isLoading: false }),
  useSaveSettings: () => ({ mutate, isPending: false }),
}))

const { default: Settings } = await import('@/pages/Settings')

afterEach(() => { cleanup(); mutate.mockReset() })

describe('Platform settings', () => {
  it('shows each value with where it comes from, and saves a plain change straight away', async () => {
    render(<Settings />)
    expect(screen.getByText(/Product settings for/)).toBeTruthy()
    expect(screen.getByText('Admin')).toBeTruthy()                       // the hedge value was saved here
    expect(screen.getByText('Default')).toBeTruthy()
    fireEvent.change(screen.getByLabelText('Voice LLM model'), { target: { value: 'gpt-4.1' } })
    fireEvent.click(screen.getByRole('button', { name: /Save 1 change/ }))
    expect(mutate).toHaveBeenCalledWith(
      expect.objectContaining({ changes: { VOICE_LLM_MODEL: 'gpt-4.1' }, rev: 4, confirm_legal: false }), expect.anything())
  })

  it('asks for a reason before a legal change is sent', async () => {
    render(<Settings />)
    fireEvent.click(screen.getByRole('tab', { name: /Compliance/ }))
    fireEvent.click(await screen.findByRole('switch', { name: 'Sales dialer master switch' }))
    fireEvent.click(screen.getByRole('button', { name: /Save 1 change/ }))
    expect(mutate).not.toHaveBeenCalled()
    expect(await screen.findByText('Change legal settings?')).toBeTruthy()
    fireEvent.change(screen.getByLabelText('Reason'), { target: { value: 'Counsel cleared the AU campaign' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save with this reason' }))
    expect(mutate).toHaveBeenCalledWith(expect.objectContaining({
      changes: { OUTBOUND_DIALER_ENABLED: true }, confirm_legal: true, reason: 'Counsel cleared the AU campaign',
    }), expect.anything())
  })
})
