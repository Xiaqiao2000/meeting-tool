// Keep a newly focused heading visible even when a success message is still on screen.
export function focusPanel(panel: HTMLElement | null) {
  if (!panel) return
  panel.focus({ preventScroll: true })
  const notices = document.querySelector('.toast-stack')?.getBoundingClientRect()
  const previous = panel.style.scrollMarginBlockStart
  if (notices?.height) panel.style.scrollMarginBlockStart = `${Math.ceil(notices.bottom) + 8}px`
  panel.scrollIntoView({ block: 'start' })
  panel.style.scrollMarginBlockStart = previous
}
