import { ref } from 'vue'

export type FlashKind = 'info' | 'warning' | 'error'

export const flashMessage = ref<{ text: string; kind: FlashKind } | null>(null)

let flashTimer: ReturnType<typeof setTimeout> | null = null

/** Brief app-wide toast (e.g. reserved-key auto-transform). */
// KNOB ui.toast.durations: default flash-toast duration (ms)
export function showFlash(text: string, kind: FlashKind = 'info', ms = 3200) {
  flashMessage.value = { text, kind }
  if (flashTimer) clearTimeout(flashTimer)
  flashTimer = setTimeout(() => {
    flashMessage.value = null
  }, ms)
}
