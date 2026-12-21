// Chrome 112 warns when the attribute is present but the API is disabled.
// Older engines already use the positioned menu rendered by v-if.
export const manualPopover = typeof HTMLElement !== 'undefined' &&
  typeof HTMLElement.prototype.showPopover === 'function' ? 'manual' : undefined
