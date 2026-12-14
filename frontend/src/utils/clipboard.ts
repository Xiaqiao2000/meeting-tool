export function copyViaExecCommand(text: string): boolean {
  if (!text || typeof document === 'undefined' || !document.body) return false

  const ta = document.createElement('textarea')
  ta.value = text
  ta.readOnly = true
  ta.setAttribute('readonly', '')
  ta.setAttribute('aria-hidden', 'true')
  ta.style.position = 'fixed'
  ta.style.top = '0'
  ta.style.left = '-9999px'
  ta.style.opacity = '0'
  ta.style.pointerEvents = 'none'

  const openDialogs = document.querySelectorAll('dialog[open]')
  const container =
    openDialogs.length > 0 ? (openDialogs[openDialogs.length - 1] ?? document.body) : document.body
  const prevActive =
    document.activeElement instanceof HTMLElement ? document.activeElement : null

  container.appendChild(ta)
  try {
    ta.focus({ preventScroll: true })
    ta.select()
    ta.setSelectionRange(0, text.length)
    return document.execCommand('copy') === true
  } catch {
    return false
  } finally {
    ta.remove()
    if (prevActive && prevActive.isConnected) {
      try {
        prevActive.focus({ preventScroll: true })
      } catch {
        // ignore focus restore errors
      }
    }
  }
}

export async function copyText(text: string): Promise<boolean> {
  if (!text) return false

  const hasClipboardApi =
    typeof navigator !== 'undefined' &&
    Boolean(navigator.clipboard) &&
    typeof navigator.clipboard.writeText === 'function'

  if (!hasClipboardApi) {
    // Plain HTTP non-localhost contexts lack navigator.clipboard; run execCommand synchronously
    // before any await to preserve the user gesture.
    return copyViaExecCommand(text)
  }

  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    return copyViaExecCommand(text)
  }
}
