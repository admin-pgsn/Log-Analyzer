import { MantineProvider } from '@mantine/core'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render } from '@testing-library/react'
import type { ReactNode } from 'react'
import { MemoryRouter } from 'react-router'
import { theme } from '../theme'

// The same providers as the real page (src/main.tsx), with a fresh query cache per render and no retries, so a failed request shows at once.
// A test that needs its own QueryClient can still wrap its screen in one: the inner provider wins.
// path: the address the screen is shown at (the tests of screens that read the address or have links pass it).
export function renderWithProviders(ui: ReactNode, path = '/') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <MantineProvider theme={theme}>
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[path]}>{ui}</MemoryRouter>
      </QueryClientProvider>
    </MantineProvider>,
  )
}
