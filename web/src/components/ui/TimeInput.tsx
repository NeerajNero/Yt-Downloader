import { useEffect, useState } from 'react'
import { duration } from '../../lib/format'

/** m:ss(.s) or plain seconds; commits on blur / Enter. */
export default function TimeInput({ value, onCommit, label, width = 64, fractional = false }: {
  value: number
  onCommit: (v: number) => void
  label: string
  width?: number
  fractional?: boolean
}) {
  const displayed = fractional ? String(Number(value.toFixed(3))) : duration(value)
  const [text, setText] = useState(displayed)
  useEffect(() => setText(displayed), [value, displayed])
  const commit = () => {
    const t = text.trim()
    if (t === displayed) return
    const secs = /^\d+(\.\d+)?$/.test(t) ? parseFloat(t) : t.split(':').reduce((a, n) => a * 60 + Number(n), 0)
    if (t && Number.isFinite(secs)) onCommit(secs)
    else setText(displayed)
  }
  return <input type="text" inputMode="decimal" value={text} aria-label={label} onChange={(e) => setText(e.target.value)}
                onBlur={commit} onKeyDown={(e) => e.key === 'Enter' && (e.target as HTMLInputElement).blur()} style={{ width }} />
}
