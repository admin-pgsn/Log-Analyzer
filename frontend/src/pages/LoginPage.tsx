import { Alert, Anchor, Button, PasswordInput, PinInput, Stack, Text, TextInput, Title } from '@mantine/core'
import { IconAlertTriangle, IconArrowRight, IconKey, IconLock, IconMapPin, IconShieldCheck, IconUser } from '@tabler/icons-react'
import { useQuery } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import { Link, Navigate, useNavigate } from 'react-router'
import { registrationStatus } from '../api/endpoints'
import { useAuth } from '../auth/useAuth'

export function LoginPage() {
  const { user, login, loginSecondStep } = useAuth()
  const navigate = useNavigate()
  const from = '/kh' // after signing in, everyone lands on the dashboard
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
    <div className="kh-login">
      <aside className="kh-login-hero">
        <div className="kh-login-brand">
          <span className="kh-login-logo">
            <svg width="32" height="32" viewBox="0 0 26 26" aria-hidden>
              <path d="M13 3.5 16.2 8H9.8Z" fill="#f0647d" />
              <path d="M5 11.5 13 20l8-8.5-2.6 0L13 16.6 7.6 11.5Z" fill="#fff" />
            </svg>
          </span>
          <div>
            <div className="kh-login-brand-name">Knight Hawk</div>
            <div className="kh-login-brand-sub">Nepal Police &middot; Cyber Bureau</div>
          </div>
        </div>

        <svg className="kh-login-graph" viewBox="0 0 420 255" preserveAspectRatio="xMidYMax meet" aria-hidden>
          <defs>
            <radialGradient id="khGlow" cx="50%" cy="50%" r="50%">
              <stop offset="0%" stopColor="#3b3f8f" stopOpacity="0.55" />
              <stop offset="100%" stopColor="#3b3f8f" stopOpacity="0" />
            </radialGradient>
          </defs>
          
          <g stroke="#5a5fb5" strokeOpacity="0.35" strokeWidth="0.7" fill="none">
            <path d="M20 95 L60 160 L120 150 L170 120 L200 80 L260 70 L300 40 L350 55 L395 10" />
            <path d="M120 150 L110 215 L170 190 L215 165 L260 70" />
            <path d="M170 190 L225 235 L280 215 L320 205 L370 230" />
            <path d="M200 80 L170 120 L215 165 L280 215" />
            <path d="M350 55 L320 100 L375 115 L395 150" />
            <path d="M320 100 L260 70 M110 215 L130 245" />
          </g>
          <g fill="#6d72cc" fillOpacity="0.85">
            <circle cx="20" cy="95" r="2" />
            <circle cx="60" cy="160" r="2" />
            <circle cx="120" cy="150" r="2.5" />
            <circle cx="170" cy="120" r="3.5" />
            <circle cx="260" cy="70" r="3" />
            <circle cx="300" cy="40" r="2" />
            <circle cx="395" cy="10" r="2" />
            <circle cx="320" cy="100" r="2" />
            <circle cx="375" cy="115" r="2" />
            <circle cx="395" cy="150" r="2.5" />
            <circle cx="110" cy="215" r="2" />
            <circle cx="130" cy="245" r="2" />
            <circle cx="170" cy="190" r="2.5" />
            <circle cx="215" cy="165" r="2.5" />
            <circle cx="225" cy="235" r="2.5" />
            <circle cx="280" cy="215" r="3" />
            <circle cx="370" cy="230" r="2.5" />
          </g>
          <g fill="none" stroke="#8d92ee" strokeOpacity="0.5">
            <circle cx="200" cy="80" r="9" />
            <circle cx="320" cy="205" r="9" />
            <circle cx="350" cy="55" r="5" />
          </g>
          <circle cx="200" cy="80" r="3.5" fill="#8d92ee" />
          <circle cx="320" cy="205" r="3.5" fill="#8d92ee" />
          <circle cx="350" cy="55" r="2.5" fill="#8d92ee" />
          <circle cx="118" cy="110" r="9" fill="none" stroke="#f0647d" strokeOpacity="0.4" />
          <circle cx="118" cy="110" r="4" fill="#f0647d" />
        </svg>

        <div className="kh-login-hero-body">
          <h2 className="kh-login-headline">
            Case intelligence,
            <br />
            kept on the record.
          </h2>
          <p className="kh-login-lede">Logs, CDR, IPDR and OSINT in one place, with every step signed for court.</p>

          <ul className="kh-login-points">
            <li>
              <span className="kh-login-point-icon">
                <IconShieldCheck size={16} stroke={1.6} />
              </span>
              <span className="kh-login-point-title">Every action is signed and logged</span>
            </li>
            <li>
              <span className="kh-login-point-icon">
                <IconLock size={16} stroke={1.6} />
              </span>
              <span className="kh-login-point-title">AES-256 encryption, in transit and at rest</span>
            </li>
            <li>
              <span className="kh-login-point-icon">
                <IconMapPin size={16} stroke={1.6} />
              </span>
              <span className="kh-login-point-title">Hosted on-premise. Data never leaves Nepal.</span>
            </li>
          </ul>
        </div>

        <div className="kh-login-hero-foot">Nepal Police Headquarters &middot; Bhotahiti, Kathmandu</div>
      </aside>

      <main className="kh-login-panel">
        <div className="kh-login-card">
          <form onSubmit={submit}>
            <Stack gap="md">
              <div>
                <span className="kh-login-pill">
                  <IconLock size={13} stroke={2} /> Secure casework portal
                </span>
                <Title order={1} className="kh-login-title">
                  Welcome back
                </Title>
                <Text className="kh-login-sub">Use your assigned credentials to access your secure casework workspace.</Text>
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
                    label="Username"
                    placeholder="Enter your username"
                    size="lg"
                    leftSection={<IconUser size={18} stroke={1.5} />}
                    classNames={{ label: 'kh-login-label', input: 'kh-login-input' }}
                    autoComplete="username"
                    value={username}
                    onChange={(e) => setUsername(e.currentTarget.value)}
                    required
                    autoFocus
                  />
                  <PasswordInput
                    label="Password"
                    placeholder="Enter your password"
                    size="lg"
                    leftSection={<IconKey size={18} stroke={1.5} />}
                    classNames={{ label: 'kh-login-label', input: 'kh-login-input', innerInput: 'kh-login-inner' }}
                    autoComplete="current-password"
                    value={password}
                    onChange={(e) => setPassword(e.currentTarget.value)}
                    required
                  />
                </>
              )}
              {error && (
                <Alert color="red" icon={<IconAlertTriangle size={18} />}>
                  {error}
                </Alert>
              )}
              <Button
                type="submit"
                size="lg"
                className="kh-login-submit"
                loading={submitting}
                fullWidth
                disabled={ticket !== null && code.length !== 6}
                rightSection={<IconArrowRight size={20} />}
              >
                {ticket ? 'Verify and sign in' : 'Sign in'}
              </Button>
              {signup.data?.enabled && !ticket ? (
                <Text size="sm" ta="center" c="dimmed">
                  New to Knight Hawk?{' '}
                  <Anchor component={Link} to="/create-account" fw={600} className="kh-login-link">
                    Create your account
                  </Anchor>
                </Text>
              ) : (
                <Text size="sm" ta="center" c="dimmed">
                  Need access? Contact your system administrator.
                </Text>
              )}
              <div className="kh-login-notice">
                <IconShieldCheck size={20} stroke={1.5} />
                <span>For authorised use only. Logins, case views and every change are recorded in an audit log.</span>
              </div>
            </Stack>
          </form>
        </div>
      </main>
    </div>
  )
}
