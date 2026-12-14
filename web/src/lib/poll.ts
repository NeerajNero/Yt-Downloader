// Live data without websockets: every screen polls its endpoint once a second
// (slower when the tab is hidden), and any mutation calls invalidate() so all
// pollers refetch straight away.
import { useEffect, useState } from 'react'

const listeners = new Set<() => void>()

export function invalidate() {
  listeners.forEach((l) => l())
}

async function getJson<T>(url: string, signal: AbortSignal): Promise<T> {
  const r = await fetch(url, { cache: 'no-store', signal })
  if (!r.ok) {
    let msg = `${r.status} ${r.statusText}`
    try { msg = (await r.json()).detail ?? msg } catch { /* not json */ }
    throw new Error(msg)
  }
  return r.json() as Promise<T>
}

export interface Polled<T> { data: T | null; loading: boolean; error: string | null; refresh: () => void }

export function usePoll<T>(url: string | null, intervalMs = 1000): Polled<T> {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(Boolean(url))
  useEffect(() => {
    setData(null); setError(null); setLoading(Boolean(url))
    if (!url) return
    const controller = new AbortController()
    const { signal } = controller
    let timer: number | undefined
    let inflight = false
    const tick = async () => {
      if (inflight) return
      window.clearTimeout(timer)
      inflight = true
      try {
        const next = await getJson<T>(url, signal)
        if (signal.aborted) return
        setData((prev) => (JSON.stringify(prev) === JSON.stringify(next) ? prev : next))
        setError(null)
      } catch (e) {
        if (!signal.aborted) setError((e as Error).message)
      } finally {
        inflight = false
        if (!signal.aborted) {
          setLoading(false)
          const delay = document.hidden ? Math.max(intervalMs, 5000) : intervalMs
          timer = window.setTimeout(now, delay)
        }
      }
    }
    const now = () => { void tick() }
    now()
    listeners.add(now)
    document.addEventListener('visibilitychange', now)
    return () => {
      controller.abort()
      listeners.delete(now)
      document.removeEventListener('visibilitychange', now)
      window.clearTimeout(timer)
    }
  }, [url, intervalMs])

  return { data, loading, error, refresh: () => invalidate() }
}
