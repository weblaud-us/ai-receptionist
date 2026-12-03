/** Product settings managed here instead of .env (backend: core/platform_settings.py, /platform/settings). */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '@receptionist/shared/lib/api'

export type SettingValue = string | number | boolean
export type SettingSource = 'admin' | '.env' | 'default'

export interface SettingItem {
  key: string
  label: string
  help: string
  type: 'bool' | 'int' | 'float' | 'choice' | 'text' | 'list'
  choices?: string[]
  /** What each choice shows instead of its raw value (e.g. a Speechify voice id → "Harper (female, American)"). */
  choice_labels?: Record<string, string>
  min?: number
  max?: number
  value: SettingValue
  env_value: SettingValue
  default: SettingValue
  source: SettingSource
  legal: boolean
  restart: boolean
}

export interface SettingGroup {
  name: string
  legal: boolean
  items: SettingItem[]
}

export interface PlatformSettings {
  env: string
  rev: number
  updated_at: string | null
  updated_by: string
  groups: SettingGroup[]
  secrets: { key: string; set: boolean }[]
}

export interface SettingChange {
  key: string
  old: SettingValue
  new: SettingValue
  reset: boolean
  by_email: string
  reason: string
  legal: boolean
  at: string
}

/** null = back to the .env value. */
export type Changes = Record<string, SettingValue | null>

const NO_TENANT = { tenant: null } as const // platform-level: never send X-Tenant-Id

export const usePlatformSettings = () =>
  useQuery({ queryKey: ['platform-settings'], queryFn: () => api<PlatformSettings>('/platform/settings', NO_TENANT) })

export const useSettingsHistory = (enabled: boolean) =>
  useQuery({
    queryKey: ['platform-settings-history'],
    queryFn: () => api<{ history: SettingChange[] }>('/platform/settings/history', NO_TENANT),
    enabled,
  })

export function useSaveSettings() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (body: { changes: Changes; rev: number; reason?: string; confirm_legal?: boolean }) =>
      api<PlatformSettings>('/platform/settings', { method: 'PATCH', body, ...NO_TENANT }),
    onSuccess: (data) => {
      qc.setQueryData(['platform-settings'], data)
      qc.invalidateQueries({ queryKey: ['platform-settings-history'] })
    },
  })
}
