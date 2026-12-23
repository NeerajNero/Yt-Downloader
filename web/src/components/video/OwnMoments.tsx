import { useState } from 'react'
import { frameUrl, type DialogueLine } from '../../lib/api'
import { duration } from '../../lib/format'

/** One piece of your own story, in source seconds (studio/schemas.py OwnMoment). */
export interface OwnMoment { start: number; end: number; text?: string | null }

interface Props {
  videoId: string
  moments: OwnMoment[]
  lines: DialogueLine[]
  length: number | null
  onChange: (moments: OwnMoment[]) => void
  playhead: () => number
  onSeek: (t: number) => void
}

const MOST = 20
const CLIP_S = 2
const round = (t: number) => Math.round(t * 100) / 100
export const momentsLength = (moments: OwnMoment[]) => moments.reduce((sum, m) => sum + m.end - m.start, 0)

/** Choose spoken lines and silent clips, put them in order. They become the story before the drop. */
export default function OwnMoments({ videoId, moments, lines, length, onChange, playhead, onSeek }: Props) {
  const [find, setFind] = useState('')
  const last = length ?? Infinity
  const full = moments.length >= MOST
  const change = (i: number, m: OwnMoment) => onChange(moments.map((x, k) => (k === i ? m : x)))
  const move = (i: number, by: number) => {
    const next = [...moments]
    const [m] = next.splice(i, 1)
    next.splice(i + by, 0, m)
    onChange(next)
  }
  const addLine = (l: DialogueLine) =>
    onChange([...moments, { start: round(Math.max(0, l.start - 0.2)), end: round(Math.min(last, l.end + 0.25, l.start + 29)), text: l.text || null }])
  const addClip = () => {
    const start = round(Math.max(0, Math.min(playhead(), last - CLIP_S)))
    onChange([...moments, { start, end: round(start + CLIP_S) }])
  }
  const shown = lines.filter((l) => l.text.toLowerCase().includes(find.trim().toLowerCase()))
  return (
    <div className="stack" style={{ gap: 6 }}>
      <span className="muted small">Add spoken lines and clips in the order you want them. They play with their own sound, then the song drops and the style's shots follow.</span>
      {moments.map((m, i) => (
        <div className="step" key={`${i}-${m.start}`}>
          <button type="button" onClick={() => onSeek(m.start)} title="Show in player" style={{ padding: 0, border: 'none', background: 'none', cursor: 'pointer', flex: 'none' }}>
            <img src={frameUrl(videoId, (m.start + m.end) / 2)} alt={`Moment ${i + 1}`} loading="lazy" style={{ width: 64, height: 48, objectFit: 'cover', borderRadius: 6, display: 'block', background: '#000' }} />
          </button>
          <div className="stack grow" style={{ gap: 4, minWidth: 0 }}>
            <span className="small">{i + 1}. {m.text || 'Clip'}</span>
            <div className="row wrap">
              <span className="muted small">{duration(m.start)}</span>
              <label className="row small muted" style={{ gap: 4 }}>
                <input type="number" key={m.end - m.start} min={0.5} max={30} step={0.1} defaultValue={round(m.end - m.start)} aria-label={`Seconds of moment ${i + 1}`} style={{ width: 70 }}
                       onBlur={(e) => { const s = Number(e.target.value); if (s >= 0.3 && s <= 30) { if (s !== round(m.end - m.start)) change(i, { ...m, end: round(Math.min(last, m.start + s)) }) } else e.target.value = String(round(m.end - m.start)) }}
                       onKeyDown={(e) => { if (e.key === 'Enter') e.currentTarget.blur() }} /> s
              </label>
              <button className="btn small" title="Start this moment where the player is now"
                      onClick={() => { const start = round(Math.max(0, Math.min(playhead(), last - (m.end - m.start)))); change(i, { ...m, start, end: round(start + m.end - m.start) }) }}>Start at player</button>
            </div>
          </div>
          <button className="btn small" disabled={i === 0} aria-label={`Move moment ${i + 1} up`} onClick={() => move(i, -1)}>↑</button>
          <button className="btn small" disabled={i === moments.length - 1} aria-label={`Move moment ${i + 1} down`} onClick={() => move(i, 1)}>↓</button>
          <button className="btn small" aria-label={`Remove moment ${i + 1}`} onClick={() => onChange(moments.filter((_, k) => k !== i))}>✕</button>
        </div>
      ))}
      <div className="row wrap">
        <button className="btn small accent" disabled={full} onClick={addClip} title="Pause the video on the moment you want first">Add clip from the player</button>
        <span className="muted small">{moments.length ? `${momentsLength(moments).toFixed(1)} s in total, at most 60` : 'Pause the video where the clip should start, then add it.'}</span>
      </div>
      {lines.length > 0 ? (
        <>
          <input type="text" value={find} placeholder="Find a spoken line" aria-label="Find a spoken line" onChange={(e) => setFind(e.target.value)} />
          <div className="stack" style={{ gap: 2, maxHeight: 220, overflowY: 'auto' }}>
            {shown.map((l) => (
              <div className="row" key={`${l.start}-${l.end}`} style={{ flexWrap: 'nowrap' }}>
                <span className="small grow" style={{ minWidth: 0 }}><span className="muted">{duration(l.start)}</span> {l.text || 'speech'}</span>
                <button className="btn small" onClick={() => onSeek(l.start)} aria-label={`Show the line at ${duration(l.start)}`}>Show</button>
                <button className="btn small" disabled={full} onClick={() => addLine(l)} aria-label={`Add the line at ${duration(l.start)}`}>Add</button>
              </div>
            ))}
            {!shown.length && <span className="muted small">No line has those words.</span>}
          </div>
        </>
      ) : <span className="muted small">Run Prepare on this video to pick from its spoken lines and get captions.</span>}
    </div>
  )
}
