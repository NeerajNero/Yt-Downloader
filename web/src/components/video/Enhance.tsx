import { useRef, useState } from 'react'
import { cancelJob, enqueue, fileUrl } from '../../lib/api'
import { duration } from '../../lib/format'
import type { Job, VideoDetail } from '../../lib/types'
import Progress from '../Progress'
import TimeInput from '../ui/TimeInput'

const PRESETS = {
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
        <button type="button" className={`btn small ${variant === 'baseline' ? 'accent' : ''}`} aria-pressed={variant === 'baseline'} onClick={() => switchTo('baseline')}>Standard upscale</button>
        <button type="button" className={`btn small ${variant === 'enhanced' ? 'accent' : ''}`} aria-pressed={variant === 'enhanced'} onClick={() => switchTo('enhanced')}>AI enhanced</button>
        <a className="btn small" href={enhancedUrl} download>Download enhanced clip</a>
      </div>
      <video className="player-video" ref={video} controls playsInline preload="metadata"
             src={variant === 'enhanced' ? enhancedUrl : fileUrl(result.baseline_path)}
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
  const [preset, setPreset] = useState<Preset>('cinematic')
  const seconds = range.end - range.start
  const latest = video.jobs.find((job) => job.type === 'enhance')
  const result = video.assets.find((asset) => asset.kind === 'enhancement')?.data as Comparison | undefined
  const oversized = Math.max(video.width ?? 0, video.height ?? 0) > 1920 || Math.min(video.width ?? 0, video.height ?? 0) > 1080
  const valid = Number.isFinite(seconds) && range.start >= 0 && seconds >= 1 && seconds <= 30
    && (video.duration == null || range.end <= video.duration + 0.05)
  const disabled = !video.enhancement_available || video.status !== 'ready' || oversized || !valid || Boolean(active) || busy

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
      <span className="muted small">Compare AI enhancement with standard scaling at the same resolution. Select 1–30 seconds of SDR video up to 1080p.</span>
      {!video.enhancement_available && <p className="muted small">Set REALESRGAN_PATH to your Real-ESRGAN Vulkan executable to enable this tool.</p>}
      {oversized && <p className="muted small">This source is above the 1080p limit for enhancement.</p>}
      <div className="row wrap">
        <label className="row small">Preset
          <select value={preset} onChange={(event) => setPreset(event.target.value as Preset)}>
            {Object.entries(PRESETS).map(([value, option]) => <option key={value} value={value}>{option.name}</option>)}
          </select>
        </label>
        <span className="muted small">{PRESETS[preset].description}</span>
      </div>
      <div className="row wrap">
        <label className="row small">Start <TimeInput label="Enhancement start" value={range.start} onCommit={(start) => onRange({ ...range, start })} /></label>
        <label className="row small">End <TimeInput label="Enhancement end" value={range.end} onCommit={(end) => onRange({ ...range, end })} /></label>
        <button className="btn accent" type="button" disabled={disabled}
                onClick={() => void act(() => enqueue('enhance', video.id, { ...range, preset }))}>Enhance selection</button>
      </div>
      {!valid && <span className="muted small">Choose a range of 1–30 seconds inside this video.</span>}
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
      {latest?.status === 'cancelled' && !active && <span className="muted small" role="status">Enhancement cancelled.</span>}
      {result && <Compare key={result.key} result={result} />}
    </section>
  )
}
