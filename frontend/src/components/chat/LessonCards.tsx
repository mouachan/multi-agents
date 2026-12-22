import { useState } from 'react'
import { AlertTriangle, Check, ChevronDown, ChevronUp, Lightbulb, X } from 'lucide-react'
import { useAuth } from '../../auth/AuthContext'
import { useTranslation } from '../../i18n/LanguageContext'
import { agentVisual } from '../../lib/agents'
import { cn } from '../../lib/cn'
import { lessonsApi } from '../../services/api'
import type { LessonStatus, ProposedLesson } from '../../types/chat'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'

/** Evidence longer than this is folded to a few lines */
const LONG_EVIDENCE = 280

/** The MLflow trace ids the backend accepts with a decision (any other value is refused with a 422) */
const TRACE_ID = /\btr-[0-9a-f]{32}\b/

/** MLflow trace id of a turn: the one of the done event, else read from its MLflow URL, else none. */
export function mlflowTraceId(id?: string | null, url?: string | null): string | undefined {
  return [id, url].map((text) => text?.match(TRACE_ID)?.[0]).find(Boolean)
}

type Decided = { status: Exclude<LessonStatus, 'proposed'>; by?: string | null; reason?: string | null }

function Evidence({ text }: { text: string }) {
  const { t } = useTranslation()
  const long = text.length > LONG_EVIDENCE || text.split('\n').length > 4
  const [open, setOpen] = useState(!long)
  return (
    <div className="mt-2 rounded-lg bg-surface-muted px-2.5 py-2">
      <p className="label mb-0.5">{t('lessons.evidence')}</p>
      <p className={cn('whitespace-pre-wrap text-xs leading-relaxed text-ink-muted', !open && 'line-clamp-3')}>{text}</p>
      {long && (
        <button
          type="button"
          onClick={() => setOpen(!open)}
          className="mt-1 inline-flex items-center gap-0.5 text-[11px] font-medium text-brand-600 hover:underline dark:text-brand-400"
        >
          {open ? <ChevronUp className="h-3 w-3" /> : <ChevronDown className="h-3 w-3" />}
          {t(open ? 'lessons.showLess' : 'lessons.showMore')}
        </button>
      )}
    </div>
  )
}

/**
 * A lesson the agent proposed: a person validates it (the agent will read it in its next sessions) or
 * rejects it. The backend records the decision, and writes it as human feedback on the MLflow trace of
 * the turn (trace_id).
 */
function LessonCard({ lesson, agentId, traceId }: { lesson: ProposedLesson; agentId?: string; traceId?: string }) {
  const { t } = useTranslation()
  const { user } = useAuth()
  const [reason, setReason] = useState('')
  const [sending, setSending] = useState<'validate' | 'reject' | null>(null)
  const [decided, setDecided] = useState<Decided | null>(
    lesson.status === 'validated' || lesson.status === 'rejected' ? { status: lesson.status, by: lesson.decided_by, reason: lesson.decision_reason } : null,
  )
  const [alreadyDecided, setAlreadyDecided] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const decide = async (decision: 'validate' | 'reject') => {
    setSending(decision)
    setError(null)
    try {
      const result = await lessonsApi.decide(lesson.id, decision, { reason: reason.trim() || undefined, trace_id: traceId })
      const status = result?.status === 'validated' || result?.status === 'rejected'
        ? result.status : decision === 'validate' ? 'validated' : 'rejected'
      setDecided({ status, by: result?.decided_by || user.username, reason: result ? result.decision_reason : reason.trim() || null })
    } catch (err: any) {
      if (err?.response?.status === 409) setAlreadyDecided(true)
      else {
        const detail = err?.response?.data?.detail
        setError(typeof detail === 'string' ? detail : err?.message || t('lessons.failed'))
      }
    } finally {
      setSending(null)
    }
  }

  const closed = !!decided || alreadyDecided
  return (
    <div className="rounded-xl border border-line bg-surface px-3 py-2.5 shadow-card">
      <div className="flex items-start gap-2">
        <Lightbulb className={cn('mt-0.5 h-4 w-4 shrink-0', agentVisual(agentId).accent.text)} />
        <div className="min-w-0 flex-1">
          <p className="label">{t('lessons.proposed')}</p>
          <p className="text-sm font-semibold text-ink">{lesson.title}</p>
        </div>
        {decided && (
          <Badge tone={decided.status === 'validated' ? 'success' : 'danger'} dot>
            {t(`lessons.${decided.status}`)}
          </Badge>
        )}
      </div>
      <p className="mt-1.5 whitespace-pre-wrap text-sm leading-relaxed text-ink">{lesson.lesson}</p>
      {lesson.evidence && <Evidence text={lesson.evidence} />}

      <div className="mt-2.5 flex flex-wrap items-center gap-2">
        {!closed && (
          <input
            className="input h-8 min-w-[10rem] flex-1 py-1 text-xs"
            value={reason}
            maxLength={300}
            onChange={(e) => setReason(e.target.value)}
            placeholder={t('lessons.reason')}
            aria-label={t('lessons.reason')}
          />
        )}
        {decided && (
          <p className="flex-1 text-xs text-ink-muted">
            {decided.by && t('lessons.decidedBy').replace('{user}', decided.by)}
            {decided.reason && <span className="italic"> · {decided.reason}</span>}
          </p>
        )}
        {alreadyDecided && <p className="flex-1 text-xs text-ink-muted">{t('lessons.alreadyDecided')}</p>}
        <Button size="xs" variant="primary" icon={<Check className="h-3.5 w-3.5" />}
          loading={sending === 'validate'} disabled={closed || !!sending} onClick={() => decide('validate')}>
          {t('lessons.validate')}
        </Button>
        <Button size="xs" variant="secondary" icon={<X className="h-3.5 w-3.5" />}
          loading={sending === 'reject'} disabled={(closed && decided?.status !== 'validated') || !!sending}
          onClick={() => decide('reject')}>
          {t('lessons.reject')}
        </Button>
      </div>
      {error && (
        <p className="mt-1.5 flex items-center gap-1.5 text-xs text-red-600 dark:text-red-400">
          <AlertTriangle className="h-3.5 w-3.5 shrink-0" /> {error}
        </p>
      )}
    </div>
  )
}

/** The lessons proposed in an assistant turn, under its message. */
export function LessonCards({ lessons, agentId, traceId }: { lessons: ProposedLesson[]; agentId?: string; traceId?: string }) {
  const { t } = useTranslation()
  return (
    <div className="mt-2 space-y-2">
      {lessons.map((lesson) => <LessonCard key={lesson.id} lesson={lesson} agentId={agentId} traceId={traceId} />)}
      <p className="text-[11px] text-ink-subtle">{t('lessons.hint')}</p>
    </div>
  )
}
