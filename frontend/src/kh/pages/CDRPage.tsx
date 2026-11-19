// CDR Analysis: the three CDR modules (import & evidence, search & analytics, location & reports) in one workspace.
//
// The workspace is served by this application at /cdr-ui and shown in a frame, like IPDR Analysis. Its data comes from /api/cdr/*, which
// needs a CDR session: one login + one case, opened here with the user's normal login (GET /api/cdr/session). The case is chosen
// here, above the workspace; choosing another one opens a new session and reloads the workspace.

import { Alert, Box, Center, Group, Loader, Select, Text } from '@mantine/core'
import { IconAlertTriangle, IconPhoneCall } from '@tabler/icons-react'
import { useQuery } from '@tanstack/react-query'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router'
import { apiFetch } from '../../api/client'
import { kh } from '../api'

interface CdrStatus {
  managed: boolean
  provisioned: boolean | null
  error: string | null
  services: Record<string, boolean>
}

const LAST_CASE_KEY = 'kh.cdr.case'
const BAR_HEIGHT = 46
// A session lasts hours; renew it quietly well before it ends so the open workspace never loses its login.
const RENEW_MS = 30 * 60 * 1000

function remembered(): string | null {
  try {
    return sessionStorage.getItem(LAST_CASE_KEY)
  } catch {
    return null
  }
}

export function CDRPage() {
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const cases = useQuery({ queryKey: ['kh', 'cdr', 'cases'], queryFn: () => kh.cases({ limit: 100 }) })
  const [caseId, setCaseId] = useState<string | null>(params.get('case') ?? remembered())
  const [session, setSession] = useState<{ caseId: string; at: number; error?: string } | null>(null)
  const status = useQuery({
    queryKey: ['kh', 'cdr', 'status'],
    queryFn: () => apiFetch<CdrStatus>('/cdr/status'),
    // Quick while the services start (first start prepares the databases), then rarely: only to notice one going down.
    refetchInterval: (q) => (q.state.data && Object.values(q.state.data.services).every(Boolean) ? 30000 : 3000),
    retry: false,
  })
  const frameRef = useRef<HTMLIFrameElement>(null)

  // Like IPDR Analysis: only the open cases the user may open (the list is already limited to their own by the server).
  const items = useMemo(() => (cases.data?.items ?? []).filter((c) => c.workflow_status !== 'closed' && c.workflow_status !== 'archived'), [cases.data])
  // Without a choice (or with one the user cannot open) take the first case in the list.
  useEffect(() => {
    if (!items.length) return
    if (!caseId || !items.some((c) => c.display_id === caseId)) setCaseId(items[0].display_id)
  }, [items, caseId])

  const open = useCallback(async (id: string) => {
    try {
      await apiFetch('/cdr/session', { params: { case_id: id } })
      setSession({ caseId: id, at: Date.now() })
    } catch (error) {
      setSession({ caseId: id, at: Date.now(), error: error instanceof Error ? error.message : 'Could not open CDR Analysis for this case' })
    }
  }, [])

  useEffect(() => {
    if (!caseId) return
    try {
      sessionStorage.setItem(LAST_CASE_KEY, caseId)
    } catch {
      /* private window: the choice is simply not remembered */
    }
    void open(caseId)
  }, [caseId, open])

  useEffect(() => {
    if (!caseId) return
    const timer = window.setInterval(() => void apiFetch('/cdr/session', { params: { case_id: caseId } }).catch(() => undefined), RENEW_MS)
    return () => window.clearInterval(timer)
  }, [caseId])

  // "Sign out" inside the workspace only leaves it.
  useEffect(() => {
    const onMessage = (e: MessageEvent) => {
      if (e.origin === window.location.origin && e.data?.type === 'CDR_EXIT') navigate('/kh')
    }
    window.addEventListener('message', onMessage)
    return () => window.removeEventListener('message', onMessage)
  }, [navigate])

  const up = status.data && Object.values(status.data.services).every(Boolean)
  const frame = (content: React.ReactNode) => (
    <Box style={{ position: 'fixed', top: 52, left: 236, right: 0, bottom: 0, zIndex: 10, background: 'var(--mantine-color-body)', display: 'flex', flexDirection: 'column' }}>
      <Group
        h={BAR_HEIGHT}
        px="md"
        gap="sm"
        wrap="nowrap"
        style={{ flex: `0 0 ${BAR_HEIGHT}px`, borderBottom: '1px solid var(--mantine-color-default-border)' }}
      >
        <IconPhoneCall size={18} />
        <Text fw={600} size="sm">
          CDR Analysis
        </Text>
        <Text size="sm" c="dimmed">
          Case
        </Text>
        <Select
          aria-label="Case for CDR Analysis"
          size="xs"
          w={360}
          searchable
          allowDeselect={false}
          data={items.map((c) => ({ value: c.display_id, label: `${c.display_id} — ${c.title}` }))}
          value={caseId}
          onChange={(v) => {
            if (v) {
              setCaseId(v)
              setParams({ case: v }, { replace: true })
            }
          }}
          disabled={!items.length}
          placeholder={cases.isLoading ? 'Loading cases…' : 'No case'}
        />
      </Group>
      <Box style={{ flex: 1, position: 'relative', minHeight: 0 }}>{content}</Box>
    </Box>
  )

  const message = (title: string, text: string, color: string, spin = false) => (
    <Center h="100%" p="md">
      <Box style={{ textAlign: 'center', maxWidth: 520 }}>
        {spin ? <Loader size="md" /> : <IconAlertTriangle size={28} color={`var(--mantine-color-${color}-6)`} />}
        <Text fw={600} mt="sm">
          {title}
        </Text>
        <Text size="sm" c="dimmed" mt={4}>
          {text}
        </Text>
      </Box>
    </Center>
  )

  if (cases.isError)
    return (
      <Alert color="red" icon={<IconAlertTriangle size={18} />} title="CDR Analysis unavailable" maw={560} mx="auto" mt="xl">
        {(cases.error as Error).message}
      </Alert>
    )
  if (cases.isSuccess && !items.length)
    return frame(message('No case to analyse', 'CDR Analysis works on one case at a time. Register a case, or ask to be added to one, and it will appear here.', 'yellow'))
  if (status.isError) return frame(message('CDR Analysis unavailable', (status.error as Error).message, 'red'))
  if (status.data?.error && !up) return frame(message('CDR Analysis could not start', status.data.error, 'red'))
  if (!up) return frame(message('CDR Analysis is starting', 'The first start prepares its databases and can take a minute or two. This page opens it as soon as it is ready.', 'blue', true))
  // A session of an earlier choice does not count: the workspace is only shown for the case that is chosen now.
  if (!caseId || session === null || session.caseId !== caseId) return frame(message('Opening CDR Analysis', 'Opening the workspace for the case…', 'blue', true))
  if (session.error) return frame(message('Could not open CDR Analysis', session.error, 'red'))

  return frame(
    <iframe
      key={`${session.caseId}-${session.at}`}
      ref={frameRef}
      src="/cdr-ui/"
      title="CDR Analysis"
      style={{ width: '100%', height: '100%', border: 'none', display: 'block' }}
    />,
  )
}
