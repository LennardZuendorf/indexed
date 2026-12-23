/** Show an arrival estimate the way customers read it. */
export function formatEta(minutes: number, locale: string): string {
  if (minutes < 5) return "Arriving now";
  if (minutes < 60) return `In about ${Math.round(minutes / 5) * 5} minutes`;
  const at = new Date(Date.now() + minutes * 60_000);
  return new Intl.DateTimeFormat(locale, { hour: "2-digit", minute: "2-digit" }).format(at);
}
