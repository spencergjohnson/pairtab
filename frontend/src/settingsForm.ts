/** Pool idle timeouts are whole, non-negative seconds (0 disables). */
export function validIdleSeconds(raw: string): boolean {
  return /^\d+$/.test(raw.trim());
}
