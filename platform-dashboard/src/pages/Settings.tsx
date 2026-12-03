import { useMemo, useState } from 'react'
import { toast } from 'sonner'
import { AlertTriangle, CheckCircle2, History, Loader2, Save, Undo2, XCircle } from 'lucide-react'
import { ConfirmDialog, ErrorBanner, PageHeader, TableSkeleton } from '@receptionist/shared/components/blocks'
import { SimpleSelect } from '@receptionist/shared/components/simple-select'
import { Badge } from '@receptionist/shared/components/ui/badge'
import { Button } from '@receptionist/shared/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@receptionist/shared/components/ui/card'
import { Input } from '@receptionist/shared/components/ui/input'
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from '@receptionist/shared/components/ui/sheet'
import { Switch } from '@receptionist/shared/components/ui/switch'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@receptionist/shared/components/ui/tabs'
import { Textarea } from '@receptionist/shared/components/ui/textarea'
import { ApiError } from '@receptionist/shared/lib/api'
import { timeAgo } from '@receptionist/shared/lib/format'
import { cn } from '@receptionist/shared/lib/utils'
import {
  useSaveSettings, usePlatformSettings, useSettingsHistory,
  type Changes, type SettingItem, type SettingSource, type SettingValue,
} from '@/lib/platform-settings'

const MIN_REASON = 10
const KEYS_TAB = 'Keys in .env'

const SOURCE: Record<SettingSource, { label: string; className: string }> = {
  admin: { label: 'Admin', className: 'bg-sky-100 text-sky-800 dark:bg-sky-500/20 dark:text-sky-300' },
  '.env': { label: '.env', className: 'bg-muted text-muted-foreground' },
  default: { label: 'Default', className: 'bg-transparent text-muted-foreground' },
}

const show = (v: SettingValue | null | undefined) =>
  v === '' || v === null || v === undefined ? '(empty)' : typeof v === 'boolean' ? (v ? 'on' : 'off') : String(v)

function Control({ item, value, onChange }: { item: SettingItem; value: SettingValue; onChange: (v: SettingValue) => void }) {
  if (item.type === 'bool') {
    return <Switch checked={!!value} onCheckedChange={(v) => onChange(!!v)} aria-label={item.label} />
  }
  if (item.type === 'choice') {
    return (
      <SimpleSelect value={String(value)} onChange={onChange}
        className={cn('w-full', item.choice_labels ? 'sm:w-80' : 'sm:w-56')}
        options={(item.choices ?? []).map((c) => ({ value: c, label: item.choice_labels?.[c] ?? c }))} />
    )
  }
  if (item.type === 'int' || item.type === 'float') {
    return (
      <Input type="number" className="w-full sm:w-40" value={String(value)} min={item.min} max={item.max}
        step={item.type === 'int' ? 1 : 'any'} aria-label={item.label}
        onChange={(e) => onChange(e.target.value === '' ? '' : Number(e.target.value))} />
    )
  }
  return <Input value={String(value)} onChange={(e) => onChange(e.target.value)} aria-label={item.label}
    placeholder={item.type === 'list' ? 'Comma-separated' : undefined} />
}

function Row({ item, draft, onChange, onReset }: {
  item: SettingItem
  draft: SettingValue | null | undefined
  onChange: (v: SettingValue) => void
  onReset: () => void
}) {
  const changed = draft !== undefined
  const value = draft === null ? item.env_value : changed ? draft : item.value
  const source: SettingSource = draft === null ? (item.source === 'admin' ? '.env' : item.source) : changed ? 'admin' : item.source
  const limits = [item.min !== undefined && `min ${item.min}`, item.max !== undefined && `max ${item.max}`].filter(Boolean).join(', ')
  return (
    <div className={cn('grid gap-2 border-b py-3 last:border-0 sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)] sm:items-center',
      changed && 'bg-amber-50/60 dark:bg-amber-500/5')}>
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-sm font-medium">{item.label}</span>
          <Badge variant="secondary" className={cn('border-0', SOURCE[source].className)}>{SOURCE[source].label}</Badge>
          {item.restart && <Badge variant="outline">applies after restart</Badge>}
        </div>
        <div className="mt-0.5 font-mono text-[11px] text-muted-foreground">{item.key}</div>
        {(item.help || limits) && <p className="mt-1 text-xs text-muted-foreground">{[item.help, limits].filter(Boolean).join(' ')}</p>}
      </div>
      <div className="flex items-center gap-2">
        <div className="min-w-0 flex-1"><Control item={item} value={value} onChange={onChange} /></div>
        {(source === 'admin') && (
          <Button variant="ghost" size="sm" onClick={onReset} title={`Back to the .env value: ${show(item.env_value)}`}>
            <Undo2 /> Reset
          </Button>
        )}
      </div>
    </div>
  )
}

/** Product settings for this environment: saved here, they win over .env. Keys and passwords stay in .env. */
export default function Settings() {
  const q = usePlatformSettings()
  const save = useSaveSettings()
  const [changes, setChanges] = useState<Changes>({})
  const [legalOpen, setLegalOpen] = useState(false)
  const [reason, setReason] = useState('')
  const [historyOpen, setHistoryOpen] = useState(false)
  const history = useSettingsHistory(historyOpen)

  const items = useMemo(() => Object.fromEntries((q.data?.groups ?? []).flatMap((g) => g.items).map((i) => [i.key, i])), [q.data])
  const count = Object.keys(changes).length
  const legalKeys = Object.keys(changes).filter((k) => items[k]?.legal)

  const set = (item: SettingItem, v: SettingValue | null) =>
    setChanges((c) => {
      const next = { ...c }
      const unchanged = v === null ? item.source !== 'admin' : v === item.value && item.source === 'admin'
      if (unchanged || (v !== null && v === item.value)) delete next[item.key]
      else next[item.key] = v
      return next
    })

  const submit = (confirm_legal = false) => {
    if (!q.data) return
    save.mutate({ changes, rev: q.data.rev, reason: reason.trim(), confirm_legal }, {
      onSuccess: () => {
        toast.success(`Saved ${count} setting${count === 1 ? '' : 's'}. Calls pick them up from the next one.`)
        setChanges({})
        setReason('')
        setLegalOpen(false)
      },
      onError: (e) => {
        if (e instanceof ApiError && e.status === 409) {
          toast.error('Someone else saved settings since you opened this page. Reloading; your edits are kept.')
          q.refetch()
        } else toast.error(e instanceof Error ? e.message : 'Not saved')
      },
    })
  }

  const onSave = () => (legalKeys.length ? setLegalOpen(true) : submit(false))

  return (
    <>
      <PageHeader
        title="Settings"
        description={<>Product settings for <b>{q.data?.env ?? '…'}</b>. A value saved here wins over <code className="rounded bg-muted px-1">.env</code>; Reset goes back to it. API keys and passwords stay in <code className="rounded bg-muted px-1">.env</code>. Calls pick up a change from the next call; the API within 30 seconds.</>}
        actions={<>
          <Button variant="outline" onClick={() => setHistoryOpen(true)}><History /> History</Button>
          <Button onClick={onSave} disabled={!count || save.isPending}>
            {save.isPending ? <Loader2 className="animate-spin" /> : <Save />}
            {count ? `Save ${count} change${count === 1 ? '' : 's'}` : 'Save'}
          </Button>
        </>}
      />
      {q.isError && <ErrorBanner error={q.error} onRetry={() => q.refetch()} />}
      {q.isLoading && <TableSkeleton />}
      {q.data && (
        <Tabs defaultValue={q.data.groups[0]?.name}>
          <TabsList className="flex-wrap">
            {q.data.groups.map((g) => {
              const n = g.items.filter((i) => i.key in changes).length
              return <TabsTrigger key={g.name} value={g.name}>{g.name}{n > 0 && <Badge className="ml-1.5">{n}</Badge>}</TabsTrigger>
            })}
            <TabsTrigger value={KEYS_TAB}>{KEYS_TAB}</TabsTrigger>
          </TabsList>
          {q.data.groups.map((g) => (
            <TabsContent key={g.name} value={g.name} className="space-y-4">
              {g.legal && (
                <div className="flex items-start gap-3 rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900 dark:border-amber-500/40 dark:bg-amber-500/10 dark:text-amber-200">
                  <AlertTriangle className="mt-0.5 size-4 shrink-0" />
                  <div>These decide who may be called, where, and how. Each change needs a reason and is recorded with your name. Change one only with legal sign-off.</div>
                </div>
              )}
              <Card>
                <CardContent className="py-1">
                  {g.items.map((item) => (
                    <Row key={item.key} item={item} draft={changes[item.key]}
                      onChange={(v) => set(item, v)} onReset={() => set(item, null)} />
                  ))}
                </CardContent>
              </Card>
            </TabsContent>
          ))}
          <TabsContent value={KEYS_TAB}>
            <Card>
              <CardHeader>
                <CardTitle>Keys in .env</CardTitle>
                <CardDescription>Secrets are never shown or edited here. Change them in the server's .env and restart.</CardDescription>
              </CardHeader>
              <CardContent className="grid gap-x-6 gap-y-1 sm:grid-cols-2">
                {q.data.secrets.map((s) => (
                  <div key={s.key} className="flex items-center justify-between gap-2 py-1 text-sm">
                    <span className="font-mono text-xs">{s.key}</span>
                    {s.set
                      ? <span className="flex items-center gap-1 text-emerald-700 dark:text-emerald-400"><CheckCircle2 className="size-4" /> Set</span>
                      : <span className="flex items-center gap-1 text-muted-foreground"><XCircle className="size-4" /> Not set</span>}
                  </div>
                ))}
              </CardContent>
            </Card>
          </TabsContent>
        </Tabs>
      )}

      <ConfirmDialog open={legalOpen} onOpenChange={setLegalOpen} title="Change legal settings?"
        description={<>You are changing {legalKeys.map((k) => items[k]?.label ?? k).join(', ')}. Say why; it is kept with your name.</>}
        confirmLabel="Save with this reason" destructive loading={save.isPending}
        onConfirm={() => (reason.trim().length >= MIN_REASON ? submit(true) : toast.error(`Give a reason of at least ${MIN_REASON} characters`))}>
        <Textarea value={reason} onChange={(e) => setReason(e.target.value)} rows={3} aria-label="Reason"
          placeholder="e.g. Counsel cleared AI cold calls to Canada on 30 Nov" />
      </ConfirmDialog>

      <Sheet open={historyOpen} onOpenChange={setHistoryOpen}>
        <SheetContent className="w-full overflow-y-auto sm:max-w-lg">
          <SheetHeader>
            <SheetTitle>Settings history</SheetTitle>
            <SheetDescription>Latest 100 changes in {q.data?.env}.</SheetDescription>
          </SheetHeader>
          <div className="space-y-3 px-4 pb-6">
            {history.isLoading && <Loader2 className="animate-spin" />}
            {history.data?.history.length === 0 && <p className="text-sm text-muted-foreground">No changes yet.</p>}
            {history.data?.history.map((h, i) => (
              <div key={i} className="rounded-md border p-3 text-sm">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium">{items[h.key]?.label ?? h.key}</span>
                  {h.legal && <Badge variant="destructive">Legal</Badge>}
                  <span className="text-xs text-muted-foreground">{timeAgo(h.at)} · {h.by_email}</span>
                </div>
                <div className="mt-1 font-mono text-xs">{show(h.old)} → {h.reset ? `${show(h.new)} (back to .env)` : show(h.new)}</div>
                {h.reason && <p className="mt-1 text-xs text-muted-foreground">“{h.reason}”</p>}
              </div>
            ))}
          </div>
        </SheetContent>
      </Sheet>
    </>
  )
}
