/**
 * Session-name rules, mirroring `backend/api/session_store.py`. The server
 * has the final say (409 on a duplicate); these give instant feedback.
 */

// KNOB-MIRROR session.name_max: input limit for the name dialog and rename box
export const SESSION_NAME_MAX = 120

/** Normalize like the server: NFC, control chars and runs of spaces to one space, trimmed. */
export function cleanSessionName(raw: string): string {
  return raw
    .normalize('NFC')
    // eslint-disable-next-line no-control-regex
    .replace(/[\u0000-\u001f\u007f]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
}

/** Names equal under this key count as duplicates (case and spacing ignored). */
export function sessionNameKey(name: string): string {
  return cleanSessionName(name).toLowerCase()
}

/** Auto-name from an uploaded file name: the name without its extension. */
export function defaultSessionName(filename: string): string {
  const dot = filename.lastIndexOf('.')
  const stem = (dot > 0 ? filename.slice(0, dot) : filename).trim()
  return stem.slice(0, SESSION_NAME_MAX) || 'Untitled'
}

/** Why *name* can't be used, or null when it can. */
export function sessionNameProblem(
  name: string,
  isTaken: (name: string) => boolean,
): string | null {
  const clean = cleanSessionName(name)
  if (!clean) return 'Enter a name.'
  if (clean.length > SESSION_NAME_MAX) return `Use at most ${SESSION_NAME_MAX} characters.`
  if (isTaken(clean)) return 'Another session already has this name.'
  return null
}

function pad(n: number): string {
  return String(n).padStart(2, '0')
}

/** *base* plus a local-time `_YYYY-MM-DD_HHmm` suffix, then `-2`, `-3`, ...
 * until the name is free. The base is shortened so the result fits. */
export function generatedSessionName(
  base: string,
  isTaken: (name: string) => boolean,
  now = new Date(),
): string {
  const stamp =
    `_${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}` +
    `_${pad(now.getHours())}${pad(now.getMinutes())}`
  const root = cleanSessionName(base) || 'Untitled'
  for (let n = 1; ; n++) {
    const tail = n === 1 ? stamp : `${stamp}-${n}`
    const candidate = root.slice(0, SESSION_NAME_MAX - tail.length).trimEnd() + tail
    if (!isTaken(candidate)) return candidate
  }
}
