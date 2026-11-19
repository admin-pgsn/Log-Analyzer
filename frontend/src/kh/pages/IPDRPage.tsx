import { Alert, Box, Center, Loader, Text } from '@mantine/core'
import { IconAlertTriangle } from '@tabler/icons-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import { apiFetch } from '../../api/client'

interface EmbedTokenResponse {
  token: string
  expiresIn: number
  url: string
  khCaseRefs: string[]
}

type State =
  | { status: 'loading' }
  | { status: 'ready'; token: string; expiresIn: number; url: string; khCaseRefs: string[] }
  | { status: 'error'; message: string }

export function IPDRPage() {
  const iframeRef = useRef<HTMLIFrameElement>(null)
  const [state, setState] = useState<State>({ status: 'loading' })
  const tokenSentRef = useRef(false)

  // Step 1: fetch the IPDR embed token from KH backend (apiFetch adds the KH auth header).
  useEffect(() => {
    tokenSentRef.current = false
    setState({ status: 'loading' })
    apiFetch<EmbedTokenResponse>('/ipdr/embed-token')
      .then((data) => setState({ status: 'ready', ...data }))
      .catch((err: Error) => setState({ status: 'error', message: err.message }))
  }, [])

  // Step 2: when IPDR signals it is ready (IPDR_READY postMessage), send the token back.
  const handleMessage = useCallback(
    (e: MessageEvent) => {
      if (e.data?.type !== 'IPDR_READY') return
      if (state.status !== 'ready' || tokenSentRef.current) return
      iframeRef.current?.contentWindow?.postMessage(
        { type: 'IPDR_TOKEN', token: state.token, expiresIn: state.expiresIn, khCaseRefs: state.khCaseRefs },
        new URL(state.url).origin,
      )
      tokenSentRef.current = true
    },
    [state],
  )

  useEffect(() => {
    window.addEventListener('message', handleMessage)
    return () => window.removeEventListener('message', handleMessage)
  }, [handleMessage])

  if (state.status === 'loading') {
    return (
      <Center style={{ height: 400 }}>
        <Box style={{ textAlign: 'center' }}>
          <Loader size="md" />
          <Text size="sm" c="dimmed" mt="sm">Loading IPDR Analysis…</Text>
        </Box>
      </Center>
    )
  }

  if (state.status === 'error') {
    return (
      <Alert
        color="red"
        icon={<IconAlertTriangle size={18} />}
        title="IPDR Analysis unavailable"
        maw={560}
        mx="auto"
        mt="xl"
      >
        {state.message}
        <Text size="xs" c="dimmed" mt="xs">
          Make sure the IPDR backend is running and IPDR_EMBED_SECRET is set in both .env files.
        </Text>
      </Alert>
    )
  }

  return (
    <Box
      style={{
        position: 'fixed',
        top: 52,
        left: 236,
        right: 0,
        bottom: 0,
        zIndex: 10,
        background: 'var(--mantine-color-body)',
      }}
    >
      <iframe
        ref={iframeRef}
        src={`${state.url}/?embed=1`}
        style={{ width: '100%', height: '100%', border: 'none', display: 'block' }}
        title="IPDR Analysis"
        allow="same-origin"
      />
    </Box>
  )
}
