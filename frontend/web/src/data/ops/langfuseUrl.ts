export function resolveLangfuseUrl(raw: string, pageHostname: string): string | null {
  try {
    const url = new URL(raw)
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) return null
    const loopback = new Set(['localhost', '127.0.0.1', '[::1]'])
    if (loopback.has(url.hostname) && !loopback.has(pageHostname)) {
      const page = new URL(`http://${pageHostname}/`)
      if (page.username || page.password || page.port || page.pathname !== '/' || page.search || page.hash || page.hostname !== pageHostname.toLowerCase()) return null
      url.hostname = page.hostname
    }
    return url.toString()
  } catch {
    return null
  }
}
