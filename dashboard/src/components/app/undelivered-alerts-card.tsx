import { useQuery } from '@tanstack/react-query'
import { AlertTriangle } from 'lucide-react'
import { Badge } from '@receptionist/shared/components/ui/badge'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@receptionist/shared/components/ui/card'
import { api } from '@receptionist/shared/lib/api'
import { dateTime } from '@receptionist/shared/lib/format'

export interface UndeliveredAlert {
  id: string
  event: string
  channel: 'email' | 'whatsapp' | 'sms'
  subject: string
  text: string
  urgent: boolean
  status: 'pending' | 'gave_up'
  attempts: number
  created_at: string
}

const CHANNEL: Record<UndeliveredAlert['channel'], string> = { email: 'E-mail', whatsapp: 'WhatsApp', sms: 'Text' }

/** Owner alerts whose send failed: still being retried, or given up on after 24 hours. Hidden when there are none. */
export function UndeliveredAlertsCard() {
  const q = useQuery({
    queryKey: ['t-undelivered-alerts'],
    queryFn: () => api<{ alerts: UndeliveredAlert[] }>('/t/settings/undelivered-alerts'),
    refetchInterval: 60_000,
  })
  const alerts = q.data?.alerts ?? []
  if (!alerts.length) return null
  return (
    <Card className="border-amber-300 lg:col-span-2">
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <AlertTriangle className="size-4 text-amber-600" /> Alerts we couldn't deliver
        </CardTitle>
        <CardDescription>
          These didn't reach you. We keep retrying for 24 hours. If one has stopped, check the address above and read
          it here instead.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        {alerts.map((a) => (
          <div key={a.id} className="rounded-md border p-3 text-sm">
            <div className="mb-1 flex flex-wrap items-center gap-2">
              {a.urgent && <Badge variant="destructive">Urgent</Badge>}
              <Badge variant="outline">{CHANNEL[a.channel] ?? a.channel}</Badge>
              <span className="text-muted-foreground">{dateTime(a.created_at)}</span>
              <span className="text-muted-foreground">
                {a.status === 'gave_up' ? '· stopped retrying' : `· retrying (${a.attempts} ${a.attempts === 1 ? 'try' : 'tries'} so far)`}
              </span>
            </div>
            {a.subject && <div className="font-medium">{a.subject}</div>}
            <p className="whitespace-pre-line text-muted-foreground">{a.text}</p>
          </div>
        ))}
      </CardContent>
    </Card>
  )
}
