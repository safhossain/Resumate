/** Split a client error (`"409: {\"detail\": \"...\"}"`) into its HTTP status
 * and the server's `detail` message (or the raw text). */
export function parseApiError(err: unknown): { status: number | null; message: string } {
  const raw = err instanceof Error ? err.message : String(err)
  const m = raw.match(/^(\d{3}): ([\s\S]*)$/)
  if (!m) return { status: null, message: raw }
  let message = m[2]
  try {
    const detail = JSON.parse(m[2])?.detail
    if (typeof detail === 'string') message = detail
  } catch { /* plain-text body */ }
  return { status: Number(m[1]), message }
}
