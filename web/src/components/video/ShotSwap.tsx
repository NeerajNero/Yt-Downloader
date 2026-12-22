import { useEffect, useState } from 'react'
import { frameUrl, listMoments, type Moment } from '../../lib/api'
import { duration } from '../../lib/format'

export interface SlotShot { slot: string; start: number; length: number }

interface Props {
  videoId: string
  /** The finished edit's different shots, in order. */
  shots: SlotShot[]
  picks: Record<string, number>
  /** Swaps already in the finished edit. */
  saved: Record<string, number>
  onPicks: (picks: Record<string, number>) => void
  onRemake: () => void
  playhead: () => number
  onSeek: (t: number) => void
  disabled: boolean
}

const name = (slot: string) => (slot.startsWith('hook') ? `Hook ${slot.slice(4)}` : slot.startsWith('cover') ? `Fill-in ${slot.slice(5)}` : slot === 'line' ? 'Spoken line' : `Shot ${slot}`)
const still = { width: '100%', aspectRatio: '1', objectFit: 'cover', borderRadius: 6, display: 'block', background: '#000' } as const
const grid = (min: number) => ({ display: 'grid', gridTemplateColumns: `repeat(auto-fill, minmax(${min}px, 1fr))`, gap: 6 }) as const

/** Click a shot of the finished edit, pick another moment, remake: everything else stays the same. */
export default function ShotSwap({ videoId, shots, picks, saved, onPicks, onRemake, playhead, onSeek, disabled }: Props) {
  const [open, setOpen] = useState<string | null>(null)
  const [moments, setMoments] = useState<Moment[] | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const shot = shots.find((x) => x.slot === open)
  const length = shot?.length
  useEffect(() => {
    if (length == null) return
    let live = true
    setMoments(null); setErr(null)
    listMoments(videoId, length).then((m) => live && setMoments(m)).catch((e) => live && setErr((e as Error).message))
    return () => { live = false }
  }, [videoId, open, length])
  if (!shots.length) return null

  const at = (x: SlotShot) => (picks[x.slot] !== saved[x.slot] && picks[x.slot] != null ? picks[x.slot] : x.start)
  const changed = shots.filter((x) => picks[x.slot] !== saved[x.slot])
  const choose = (start: number) => { if (open) { onPicks({ ...picks, [open]: Math.round(start * 1000) / 1000 }); setOpen(null) } }
  const undo = (slot: string) => {
    const next = { ...picks }
    if (saved[slot] != null) next[slot] = saved[slot]; else delete next[slot]
    onPicks(next)
  }
  const used = new Set(shots.map((x) => Math.round(at(x))))
  return (
    <div className="stack" style={{ gap: 6 }}>
      <strong>Swap a shot</strong>
      <span className="muted small">Click a shot you don't like and pick another moment. The song, timing, text and effects stay the same.</span>
      <div style={grid(72)}>
        {shots.map((x) => {
          const isChanged = picks[x.slot] !== saved[x.slot]
          return (
            <button key={x.slot} type="button" disabled={x.slot === 'line'} aria-pressed={open === x.slot} title={x.slot === 'line' ? 'Pick another spoken line above' : `Swap ${name(x.slot).toLowerCase()}`}
                    onClick={() => setOpen(open === x.slot ? null : x.slot)}
                    style={{ padding: 3, background: 'none', color: 'inherit', borderRadius: 8, cursor: 'pointer', border: `2px solid ${open === x.slot || isChanged ? 'var(--accent)' : 'transparent'}` }}>
              <img src={frameUrl(videoId, at(x) + x.length / 2)} alt={name(x.slot)} loading="lazy" style={still} />
              <span className="small muted">{isChanged ? 'changed' : name(x.slot)}</span>
            </button>
          )
        })}
      </div>
      {shot && (
        <div className="stack" style={{ gap: 6 }}>
          <div className="row wrap">
            <strong className="small grow">Pick a moment for {name(shot.slot).toLowerCase()}</strong>
            {picks[shot.slot] !== saved[shot.slot] && <button className="btn small" onClick={() => { undo(shot.slot); setOpen(null) }}>Put it back</button>}
            <button className="btn small" onClick={() => onSeek(at(shot))}>Show in player</button>
            <button className="btn small accent" onClick={() => choose(playhead())} title="Pause the video on the moment you want first">Use the player's moment</button>
          </div>
          {err && <p className="job-error small">{err}</p>}
          {!moments && !err && <span className="muted small">Finding moments…</span>}
          {moments && (
            <div style={{ ...grid(72), maxHeight: 300, overflowY: 'auto' }}>
              {moments.filter((m) => !used.has(Math.round(m.start))).map((m) => (
                <button key={m.start} type="button" onClick={() => choose(m.start)} style={{ padding: 0, border: 'none', background: 'none', color: 'inherit', cursor: 'pointer' }}>
                  <img src={frameUrl(videoId, m.start + shot.length / 2)} alt={`Moment at ${duration(m.start)}`} loading="lazy" style={still} />
                  <span className="small muted">{duration(m.start)}</span>
                </button>
              ))}
            </div>
          )}
        </div>
      )}
      {changed.length > 0 && (
        <button className="btn accent" style={{ justifySelf: 'start' }} disabled={disabled} onClick={onRemake}>
          Remake with {changed.length} swapped {changed.length === 1 ? 'shot' : 'shots'}
        </button>
      )}
    </div>
  )
}
