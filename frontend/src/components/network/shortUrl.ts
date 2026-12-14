export function shortUrl(url: string, max = 72): string {
  if (url.length <= max) return url;
  return url.slice(0, max - 1) + "…";
}
