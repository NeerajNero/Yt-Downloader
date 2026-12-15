import { useRef, useState } from 'react'
import { cancelJob, enqueue, fileUrl } from '../../lib/api'
import { duration } from '../../lib/format'
import type { Job, VideoDetail } from '../../lib/types'
import Progress from '../Progress'
import TimeInput from '../ui/TimeInput'

const PRESETS = {
  polish: { name: 'Post-edit polish', description: 'Gentle CPU-based noise reduction and sharpening at the original resolution. Supports SDR exports up to 4K.' },
  seedvr2: { name: 'SeedVR2 7B preview', description: 'Experimental AI restoration for SDR clips up to 1440p and 60 frames. One second can take several minutes.' },
  cinematic: { name: 'Cinematic', description: 'AI cleanup with stronger contrast, colour and local detail.' },
  detail: { name: 'Detail recovery', description: 'A larger model for soft footage. It runs much slower, so start with a second or two.' },
  fast: { name: 'Fast cleanup', description: 'Light cleanup and upscaling.' },
} as const
type Preset = keyof typeof PRESETS

type Range = { start: number; end: number }
type Comparison = Range & {
  key: string
  preset?: Preset
  baseline_path: string
  enhanced_path: string
  width: number
  height: number
}

function Compare({ result }: { result: Comparison }) {
  const [variant, setVariant] = useState<'baseline' | 'enhanced'>('enhanced')
  const video = useRef<HTMLVideoElement>(null)
  const resume = useRef<{ time: number; playing: boolean } | null>(null)
  const enhancedUrl = fileUrl(result.enhanced_path)
  const baselineUrl = fileUrl(result.baseline_path)
  const polish = result.preset === 'polish'
  const native = polish || result.preset === 'seedvr2'

  const switchTo = (next: typeof variant) => {
    const player = video.current
    if (next === variant || !player) return
    if (player.readyState >= 1) resume.current = { time: player.currentTime, playing: !player.paused }
    setVariant(next)
  }

  return (
    <div className="stack">
      <span className="muted small">{duration(result.start)}–{duration(result.end)} · {result.width} × {result.height} · {PRESETS[result.preset ?? 'fast'].name}</span>
      <div className="row wrap" role="group" aria-label="Comparison version">
        <button type="button" className={`btn small ${variant === 'baseline' ? 'accent' : ''}`} aria-pressed={variant === 'baseline'} onClick={() => switchTo('baseline')}>{native ? 'Unfiltered reference' : 'Standard upscale'}</button>
        <button type="button" className={`btn small ${variant === 'enhanced' ? 'accent' : ''}`} aria-pressed={variant === 'enhanced'} onClick={() => switchTo('enhanced')}>{polish ? 'Polished' : 'AI enhanced'}</button>
        {native && <a className="btn small" href={baselineUrl} download>Download reference</a>}
        <a className="btn small" href={enhancedUrl} download>{polish ? 'Download polished clip' : 'Download enhanced clip'}</a>
      </div>
      <video className="player-video" ref={video} controls playsInline preload="metadata"
             src={variant === 'enhanced' ? enhancedUrl : baselineUrl}
             onLoadedMetadata={(event) => {
               const previous = resume.current
               if (!previous) return
               resume.current = null
               const player = event.currentTarget
               player.currentTime = Math.min(previous.time, player.duration)
               if (previous.playing) void player.play().catch(() => {})
             }} />
    </div>
  )
}

export default function Enhance({ video, range, onRange, active }: {
  video: VideoDetail
  range: Range
  onRange: (range: Range) => void
  active: Job | undefined
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [selectedPreset, setSelectedPreset] = useState<Preset | null>(null)
  const seconds = range.end - range.start
  const latest = video.jobs.find((job) => job.type === 'enhance')
  const result = video.assets.find((asset) => asset.kind === 'enhancement')?.data as Comparison | undefined
  const longEdge = Math.max(video.width ?? 0, video.height ?? 0)
  const shortEdge = Math.min(video.width ?? 0, video.height ?? 0)
  const canUpscale = video.enhancement_available && longEdge <= 1920 && shortEdge <= 1080
  const canPreview = video.seedvr2_available && longEdge <= 2560 && shortEdge <= 1440
  const preset = selectedPreset ?? (canUpscale ? 'cinematic' : 'polish')
  const polish = preset === 'polish'
  const seed = preset === 'seedvr2'
  const oversized = longEdge > 3840 || shortEdge > 2160
  const minimum = seed ? 0.5 : 1
  const limit = polish ? 180 : seed ? 2 : 30
  const whole = video.duration
  const valid = Number.isFinite(seconds) && range.start >= 0 && seconds >= minimum && seconds <= limit
    && (video.duration == null || range.end <= video.duration + 0.05)
  const available = { polish: !oversized, seedvr2: canPreview, cinematic: canUpscale, detail: canUpscale, fast: canUpscale }
  const disabled = !available[preset] || video.status !== 'ready' || !valid || Boolean(active) || busy

  const act = async (work: () => Promise<unknown>) => {
    setBusy(true)
    setError(null)
    try { await work() }
    catch (e) { setError((e as Error).message) }
    finally { setBusy(false) }
  }

  return (
    <section className="panel stack">
      <div className="panel-head"><h3>Enhance video</h3></div>
      {oversized && <p className="muted small">This source exceeds the 4K UHD limit.</p>}
      {!video.enhancement_available && longEdge <= 1920 && shortEdge <= 1080 && <p className="muted small">Set REALESRGAN_PATH to enable the AI upscale presets.</p>}
      <div className="row wrap">
        <label className="row small">Preset
          <select value={preset} onChange={(event) => setSelectedPreset(event.target.value as Preset)}>
            {(Object.keys(PRESETS) as Preset[]).map((value) => (
              <option key={value} value={value} disabled={!available[value]}>{PRESETS[value].name}</option>
            ))}
          </select>
        </label>
        <span className="muted small">{PRESETS[preset].description}</span>
      </div>
      <div className="row wrap">
        <label className="row small">Start <TimeInput fractional label="Enhancement start" value={range.start} onCommit={(start) => onRange({ ...range, start })} /></label>
        <label className="row small">End <TimeInput fractional label="Enhancement end" value={range.end} onCommit={(end) => onRange({ ...range, end })} /></label>
        {whole != null && whole >= minimum && whole <= limit && (
          <button className="btn small" type="button" onClick={() => onRange({ start: 0, end: whole })}>Select entire video</button>
        )}
        {seed && whole != null && whole > 2 && (
          <button className="btn small" type="button" onClick={() => {
            const start = Math.min(range.start, whole - 1)
            onRange({ start, end: start + 1 })
          }}>Select 1 second</button>
        )}
        <button className="btn accent" type="button" disabled={disabled}
                onClick={() => void act(() => enqueue('enhance', video.id, { ...range, preset }))}>{polish ? 'Polish selection' : seed ? 'Run AI preview' : 'Enhance selection'}</button>
      </div>
      {!valid && <span className="muted small">Choose a range of {minimum}–{limit} seconds inside this video.</span>}
      {active && (
        <div className="stack">
          <div className="row wrap">
            <span className="muted small" role="status">{active.progress_note ?? active.status.replace('_', ' ')}</span>
            <button type="button" className="btn small" disabled={busy || active.status === 'cancel_requested'}
                    onClick={() => void act(() => cancelJob(active.id))}>Cancel enhancement</button>
          </div>
          <Progress value={active.progress} active={active.status === 'running'} />
        </div>
      )}
      {error && <p className="job-error" role="alert">{error}</p>}
      {latest?.status === 'error' && !active && <p className="job-error" role="alert">{latest.error ?? 'Enhancement failed.'}</p>}
      {latest?.status === 'cancelled' && !active && <span className="muted small" role="status">Enhancement cancelled.</span>}
      {result && <Compare key={result.key} result={result} />}
    </section>
  )
}
