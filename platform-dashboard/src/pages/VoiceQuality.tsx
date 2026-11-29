import { useState } from 'react'
import { EmptyState, ErrorBanner, PageHeader, TableSkeleton } from '@receptionist/shared/components/blocks'
import { SimpleSelect } from '@receptionist/shared/components/simple-select'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@receptionist/shared/components/ui/card'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@receptionist/shared/components/ui/table'
import { cn } from '@receptionist/shared/lib/utils'
import { useVoiceQuality, type VoiceQualityStats } from '@/lib/platform'

const DAYS = [
  { value: '1', label: 'Last 24 hours' },
  { value: '7', label: 'Last 7 days' },
  { value: '30', label: 'Last 30 days' },
]

const seconds = (s: number | null) => (s == null ? '—' : `${s.toFixed(2)} s`)
const percent = (r: number | null) => (r == null ? '—' : `${(r * 100).toFixed(r && r < 0.1 ? 1 : 0)}%`)

function Stat({ label, value, hint, bad }: { label: string; value: string; hint?: string; bad?: boolean }) {
  return (
    <Card>
      <CardHeader className="pb-2">
        <CardDescription>{label}</CardDescription>
        <CardTitle className={cn('text-2xl tabular-nums', bad && 'text-amber-700 dark:text-amber-400')}>{value}</CardTitle>
      </CardHeader>
      {hint && <CardContent className="pt-0 text-xs text-muted-foreground">{hint}</CardContent>}
    </Card>
  )
}

/** How calls sounded: speed, voice switches, audio stalls, and how often callers wondered if it's an AI. */
export default function VoiceQuality() {
  const [days, setDays] = useState('7')
  const q = useVoiceQuality(Number(days))
  const r = q.data
  const o: VoiceQualityStats | undefined = r?.overall
  const t = r?.targets
  return (
    <>
      <PageHeader title="Voice quality"
        description="How the agent sounded on real calls, from what each call recorded. The launch gate: quick replies, one voice, no stalls, and few callers asking if it's an AI."
        actions={<SimpleSelect size="sm" value={days} onChange={setDays} options={DAYS} />} />
      {q.error && <ErrorBanner error={q.error} />}
      {q.isLoading ? <TableSkeleton rows={4} cols={6} /> : !o || o.calls === 0 ? (
        <EmptyState title="No finished calls in this period" description="Numbers appear after the first calls end." />
      ) : (
        <>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <Stat label="Reply time, typical" value={seconds(o.response_p50_s)} bad={!!t && (o.response_p50_s ?? 0) > t.response_p50_s}
              hint={t ? `Target ${t.response_p50_s} s (end of the caller's turn to the first word)` : undefined} />
            <Stat label="Reply time, slowest 5%" value={seconds(o.response_p95_s)} bad={!!t && (o.response_p95_s ?? 0) > t.response_p95_s}
              hint={t ? `Target ${t.response_p95_s} s` : undefined} />
            <Stat label="Calls that switched voice" value={percent(o.fallback_rate)} bad={!!t && (o.fallback_rate ?? 0) > t.fallback_rate}
              hint={`${o.fallback_calls} of ${o.calls} calls fell back to another voice, LLM or STT`} />
            <Stat label="Calls with audio stalls" value={percent(o.stall_rate)} bad={o.stall_calls > 0}
              hint={o.stall_calls ? `${o.audio_stalls} stalls, ${o.audio_stalls_starved} because the machine was overloaded` : 'The voice never froze'} />
            <Stat label="Callers who asked “are you an AI?”" value={percent(o.asked_if_ai_rate)}
              hint={`${o.asked_if_ai_calls} calls. Fewer means it sounds more human.`} />
            <Stat label="Hung up in the first 15 s" value={percent(o.early_hang_up_rate)} bad={(o.early_hang_up_rate ?? 0) > 0.1}
              hint={`${o.early_hang_ups} inbound calls`} />
            <Stat label="Honesty guard" value={String(o.honesty_guard_hits)} bad={o.honesty_guard_hits > 0}
              hint="Times a “I'm a real person” was caught before it was spoken" />
            <Stat label="Human sounds" value={`${o.pause_sounds} · ${o.backchannels}`}
              hint="“Hmm” on a slow reply · “mm-hmm” while the caller talked" />
          </div>
          <Card className="mt-4">
            <CardHeader>
              <CardTitle>By practice</CardTitle>
              <CardDescription>
                {r?.region ? `This stack (${r.region}). ` : ''}{o.calls} finished calls{r?.capped ? ' (the newest 20,000)' : ''}.
              </CardDescription>
            </CardHeader>
            <CardContent>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Practice</TableHead>
                    <TableHead className="text-right">Calls</TableHead>
                    <TableHead className="text-right">Reply p50</TableHead>
                    <TableHead className="text-right">Reply p95</TableHead>
                    <TableHead className="text-right">Voice switched</TableHead>
                    <TableHead className="text-right">Stalls</TableHead>
                    <TableHead className="text-right">“Are you an AI?”</TableHead>
                    <TableHead className="text-right">Early hang-ups</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {r?.practices.map((p) => (
                    <TableRow key={p.tenant_id}>
                      <TableCell className="font-medium">{p.name}</TableCell>
                      <TableCell className="text-right tabular-nums">{p.calls}</TableCell>
                      <TableCell className="text-right tabular-nums">{seconds(p.response_p50_s)}</TableCell>
                      <TableCell className="text-right tabular-nums">{seconds(p.response_p95_s)}</TableCell>
                      <TableCell className="text-right tabular-nums">{percent(p.fallback_rate)}</TableCell>
                      <TableCell className={cn('text-right tabular-nums', p.stall_calls > 0 && 'text-amber-700 dark:text-amber-400')}>{p.stall_calls}</TableCell>
                      <TableCell className="text-right tabular-nums">{percent(p.asked_if_ai_rate)}</TableCell>
                      <TableCell className="text-right tabular-nums">{percent(p.early_hang_up_rate)}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </CardContent>
          </Card>
        </>
      )}
    </>
  )
}
