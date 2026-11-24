import { Group, Text } from '@mantine/core'

/** The Knight Hawk mark: a hawk with spread wings inside a shield (an original drawing). */
export function HawkMark({ size = 26 }: { size?: number; color?: string }) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" role="img" aria-label="Knight Hawk" style={{ flex: 'none' }}>
      <path d="M16 1.8 28 6.6v8.8c0 7.2-5.1 12.7-12 14.8C9.1 28.100 4 22.600 4 15.400V6.600Z" fill="#11284a" />
      <path d="M16 4.300 25.600 8.100v7.100c0 5.900-4 10.300-9.600 12.200-5.600-1.900-9.600-6.300-9.600-12.200V8.100Z" fill="#c9a24a" />
      <path d="M9.500 14 16 10.800l6.500 3.200-3.600 1.100L16 20.500l-2.900-5.400Z" fill="#fff" />
      <circle cx="16" cy="12.800" r="1" fill="#c9a24a" />
    </svg>
  )
}

export function Brand({ compact = false }: { compact?: boolean }) {
  return (
    <Group gap={8} wrap="nowrap">
      <HawkMark />
      {!compact && (
        <div>
          <Text fw={800} size="sm" lh={1.1} c="var(--mantine-color-text)" style={{ letterSpacing: 1.2 }}>
            KNIGHT HAWK
          </Text>
          <Text size="10px" c="dimmed" lh={1.1} style={{ letterSpacing: 0.4 }}>
            Investigation Intelligence
          </Text>
        </div>
      )}
    </Group>
  )
}
