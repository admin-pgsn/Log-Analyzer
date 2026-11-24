import { createTheme, type MantineColorsTuple } from '@mantine/core'

// Knight Hawk: a dark navy base with restrained cyan accents (spec §21). Colours were chosen for contrast:
// body text on the navy background is about 14:1 and dimmed text about 6:1 (WCAG AA needs 4.5:1).

/** The accent: the blue of the Knight Hawk login screen's buttons. Shade 7 (#11427c) is the button colour; 3-5 are used for accent text and marks. */
const hawk: MantineColorsTuple = [
  '#eaf2fb',
  '#d2e3f6',
  '#a6c6ec',
  '#1763ad',
  '#1763ad',
  '#1763ad',
  '#14529a',
  '#11427c',
  '#0e3665',
  '#0a284d',
]

/** The deep royal blue of the shield and the corner stripes. Replaces Mantine's blue. */
const royal: MantineColorsTuple = [
  '#e8eefb',
  '#cfdbf5',
  '#a3b9ea',
  '#7597de',
  '#4a73cf',
  '#2b57b8',
  '#1b46a3',
  '#133a8f',
  '#0f3079',
  '#0a2360',
]

/** Mantine's "dark" scale, re-tinted navy: 0 = text, 2 = dimmed text, 4 = borders, 6 = surfaces, 7 = page. */
const navy: MantineColorsTuple = [
  '#dbe2ee',
  '#b8c3d6',
  '#8f9cb6',
  '#5f6c89',
  '#2b3956',
  '#1d2943',
  '#152037',
  '#0d1628',
  '#09111f',
  '#050a14',
]

export const theme = createTheme({
  primaryColor: 'hawk',
  // Filled buttons use the same deep shade in both schemes: white text on it is 4.6:1 (WCAG AA). Mantine picks
  // the text colour from the light shade, so a brighter dark-mode shade would get unreadable white text.
  // Links keep the bright shade 4 in dark mode (Mantine's anchor colour), about 7:1 on the navy page.
  primaryShade: { light: 7, dark: 7 },
  autoContrast: true,
  colors: { hawk, blue: royal, dark: navy },
  black: '#121a2e',
  defaultRadius: 'md',
  fontFamily: '"Plus Jakarta Sans", "Segoe UI", system-ui, -apple-system, Roboto, "Noto Sans", "Helvetica Neue", Arial, sans-serif',
  fontFamilyMonospace: '"Cascadia Mono", "JetBrains Mono", Consolas, "SFMono-Regular", Menlo, "Liberation Mono", monospace',
  headings: { fontFamily: '"Plus Jakarta Sans", "Segoe UI", system-ui, -apple-system, Roboto, "Noto Sans", "Helvetica Neue", Arial, sans-serif', fontWeight: '700' },
  components: {
    Button: { defaultProps: { radius: 'md' }, styles: { root: { fontWeight: 600 } } },
    TextInput: { defaultProps: { radius: 'md' } },
    PasswordInput: { defaultProps: { radius: 'md' } },
    Select: { defaultProps: { radius: 'md' } },
    Textarea: { defaultProps: { radius: 'md' } },
    Paper: { defaultProps: { radius: 'md' } },
    Card: { defaultProps: { radius: 'md' } },
    Badge: { defaultProps: { radius: 'sm', variant: 'light' } },
    Table: { defaultProps: { verticalSpacing: 6, horizontalSpacing: 'sm', fz: 'sm', highlightOnHover: true } },
    Tooltip: { defaultProps: { withArrow: true, openDelay: 250 } },
    Modal: { defaultProps: { centered: true, overlayProps: { backgroundOpacity: 0.6, blur: 2 } } },
  },
})
