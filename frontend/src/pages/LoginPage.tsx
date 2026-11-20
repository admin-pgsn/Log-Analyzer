import { Alert, Anchor, Box, Button, Group, PasswordInput, PinInput, Stack, Text, TextInput, Title } from '@mantine/core'
import { IconAlertTriangle, IconArrowRight, IconFingerprint, IconLock, IconShieldCheck, IconUser } from '@tabler/icons-react'
import { useQuery } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import { Link, Navigate, useLocation, useNavigate } from 'react-router'
import { registrationStatus } from '../api/endpoints'
import { useAuth } from '../auth/useAuth'
import { HawkMark } from '../kh/Brand'
import { AuthMountains } from './authBackground'

const LABEL_STYLES = { label: { fontWeight: 700, fontSize: 17, marginBottom: 6 } }

export function LoginPage() {
  const { user, login, loginSecondStep } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const from = (location.state as { from?: string } | null)?.from ?? '/kh'
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [ticket, setTicket] = useState<string | null>(null)
  const [code, setCode] = useState('')
  const signup = useQuery({ queryKey: ['auth', 'registration'], queryFn: registrationStatus, staleTime: 60_000, retry: false })

  if (user) return <Navigate to={from} replace />

  async function submit(event: FormEvent) {
    event.preventDefault()
    setSubmitting(true)
    setError(null)
    try {
      if (ticket) {
        await loginSecondStep(ticket, code)
        navigate(from, { replace: true })
      } else {
        const next = await login(username, password)
        if (next) {
          setTicket(next.mfaTicket) // the password was right: now the code
          setPassword('')
        } else {
          navigate(from, { replace: true })
        }
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Login failed')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="kh-auth">
      <AuthMountains />
      <Box w={1180} maw="100%" style={{ position: 'relative', zIndex: 1 }}>
        <Group align="center" justify="space-between" gap={60} wrap="nowrap">
          <Stack gap="xl" visibleFrom="md" style={{ flex: 1 }}>
            <Group gap="lg" wrap="nowrap">
              <HawkMark size={96} />
              <Box style={{ borderLeft: '2px solid #121a2e', paddingLeft: 22 }}>
                <Text fw={800} fz={44} lh={1.05} c="#121a2e" style={{ letterSpacing: 0.5 }}>
                  KNIGHT HAWK
                </Text>
                <Text fz={15} c="#3a4357" style={{ letterSpacing: 5 }}>
                  INVESTIGATION INTELLIGENCE
                </Text>
              </Box>
            </Group>
            <div>
              <Text fw={800} fz={36} c="#121a2e" lh={1.2}>
                Intelligence. Integrity. <span className="kh-accent">Justice.</span>
              </Text>
              <Text fz={20} c="#3a4357" mt={6}>
                Unified Investigation &amp; Case Management Platform
              </Text>
            </div>
            <Group gap="sm">
              <IconShieldCheck size={34} stroke={1.4} color="#133a8f" />
              <Text c="#3a4357">
                Restricted access <span className="kh-accent">•</span> Authorized personnel only
              </Text>
            </Group>
          </Stack>
          <Box className="kh-auth-card" w={520} maw="100%">
            <form onSubmit={submit}>
              <Stack gap="md">
                <div>
                  <Group gap="xs" hiddenFrom="md" mb="xs">
                    <HawkMark size={36} />
                    <Text fw={800} c="#121a2e" style={{ letterSpacing: 1.5 }}>
                      KNIGHT HAWK
                    </Text>
                  </Group>
                  <Title order={1} fz={40} fw={800} lh={1.1}>
                    Welcome <span className="kh-accent">back</span>
                  </Title>
                  <Text c="#3a4357" fz={18}>
                    Sign in to your secure workspace
                  </Text>
                </div>
                {ticket ? (
                  <Stack gap={6}>
                    <Text size="sm" fw={600}>
                      Two-step verification
                    </Text>
                    <Text size="sm" c="dimmed">
                      Enter the 6-digit code shown in your authenticator app for Knight Hawk.
                    </Text>
                    <PinInput length={6} type="number" oneTimeCode value={code} onChange={setCode} aria-label="Verification code" autoFocus />
                    <Anchor
                      component="button"
                      type="button"
                      size="xs"
                      onClick={() => {
                        setTicket(null)
                        setCode('')
                        setError(null)
                      }}
                    >
                      Start again with another account
                    </Anchor>
                  </Stack>
                ) : (
                  <>
                    <TextInput
                      label="Official Email / User ID"
                      placeholder="Enter user ID"
                      size="md"
                      leftSection={<IconUser size={20} stroke={1.5} />}
                      styles={LABEL_STYLES}
                      autoComplete="username"
                      value={username}
                      onChange={(e) => setUsername(e.currentTarget.value)}
                      required
                      autoFocus
                    />
                    <div>
                      <PasswordInput
                        label="Password"
                        placeholder="Enter password"
                        size="md"
                        leftSection={<IconLock size={20} stroke={1.5} />}
                        styles={LABEL_STYLES}
                        autoComplete="current-password"
                        value={password}
                        onChange={(e) => setPassword(e.currentTarget.value)}
                        required
                      />
                      <Text size="sm" ta="right" mt={6} className="kh-accent">
                        Forgot password? Ask your Supervisor or Administrator.
                      </Text>
                    </div>
                  </>
                )}
                {error && (
                  <Alert color="red" icon={<IconAlertTriangle size={18} />}>
                    {error}
                  </Alert>
                )}
                <Button type="submit" size="lg" loading={submitting} fullWidth disabled={ticket !== null && code.length !== 6} rightSection={<IconArrowRight size={22} />}>
                  {ticket ? 'Verify and sign in' : 'Secure Sign In'}
                </Button>
                <Group gap="xs" justify="center">
                  <IconFingerprint size={26} stroke={1.4} color="#133a8f" />
                  <Text c="#3a4357">Multi-factor authentication enabled</Text>
                </Group>
                <Box style={{ borderTop: '1px solid #dfe2ea' }} pt="sm">
                  {signup.data?.enabled && !ticket ? (
                    <Text size="sm" ta="center">
                      Need access?{' '}
                      <Anchor component={Link} to="/create-account" c="#a8173a" fw={600}>
                        Create your own login
                      </Anchor>
                    </Text>
                  ) : (
                    <Text size="sm" ta="center">
                      Need access? Contact your system administrator.
                    </Text>
                  )}
                  <Text size="xs" c="dimmed" ta="center" mt={6}>
                    For authorised use only. Logins, case views and every change are recorded in an audit log.
                  </Text>
                </Box>
              </Stack>
            </form>
          </Box>
        </Group>
      </Box>
    </div>
  )
}
