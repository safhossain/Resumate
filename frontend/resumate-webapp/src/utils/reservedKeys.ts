/** Browser IANA timezone for reserved placeholder injection (e.g. date_0). */
export function userTimezone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
  } catch {
    return 'UTC'
  }
}

/** Reserved placeholder keys (must match backend ``RESERVED_SENSITIVE_KEYS``). */
// KNOB-MIRROR reserved.keys: frontend copy for UX hints
export const RESERVED_SENSITIVE_KEYS = new Set(['date_0'])
