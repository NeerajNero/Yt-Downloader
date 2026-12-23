import { useEffect, useState } from 'react'
import { enqueue, fileUrl, listMusic, musicFromVideo, uploadMusic, type Dialogue } from '../../../lib/api'
import { duration } from '../../../lib/format'
import { usePoll } from '../../../lib/poll'
import type { Job, LibraryVideo, VideoDetail } from '../../../lib/types'
import OwnMoments, { momentsLength, type OwnMoment } from '../OwnMoments'
import ShotSwap, { type SlotShot } from '../ShotSwap'
import Segmented from '../../ui/Segmented'

/** The `style_edit` job payload (studio/schemas.py StyleEditPayload). */
export interface StyleEdit {
  style: 'bare_minimum' | 'like_a_taxi' | 'emotional' | 'flashy'
  music: string
  seed: number
  format: 'square' | 'tall' | 'portrait'
  text: string | null
  text_style: 'line' | 'word'
  text_pos: 'middle' | 'low'
  cut_text: string | null
  end_text: string | null
  look: 'dark' | 'colour' | 'cool' | 'faded' | 'steel'
  opening: 'scene' | 'text' | 'moments'   // flashy: a spoken scene, or slow shots with typed text; any style: your own moments
  moments: OwnMoment[]            // in the order they play
  scene_s: number                 // emotional, flashy: about how long the spoken scene runs
  dialogue_start: number | null
  dialogue_end: number | null
  handle: string | null
  text_behind: boolean            // text over the fast cuts, or the closing words, behind the character
  half_grey: boolean              // one close-up half grey, half colour
  codec: 'h264' | 'hevc' | 'av1'
  music_gain: number
  picks: Record<string, number>   // swapped shots: slot -> source second
}

/** `with` = what the reference edit used; applied when you switch to the style. */
const STYLES: { value: StyleEdit['style']; label: string; what: string; hook: string; hookHint: string; scene?: boolean; typedToo?: boolean; with: Partial<StyleEdit> }[] = [
  { value: 'bare_minimum', label: 'Bare minimum', what: 'A slow hook with the line appearing word by word, then eight close-ups cut on the beat from the drop, then the same eight again with heavier effects. About 15 seconds.',
    hook: "a *ring* with my *name* on it\nthat's the *bare minimum*", hookHint: 'Two short lines work best.',
    with: { format: 'square', look: 'dark', text_pos: 'middle' } },
  { value: 'like_a_taxi', label: 'Like a taxi', what: 'Three slow story shots with a stacked line, then six close-ups cut long, long, short, short, long, long on the beat, played twice. White flashes, soft blurs and a mirrored ghost. About 17 seconds.',
    hook: 'same stench as\n*raccoon city*\nwhy?', hookHint: 'Three short lines work best. The *starred* line turns big and yellow, and the last line stands alone right before the drop.',
    with: { format: 'tall', look: 'cool', text_pos: 'low', text_style: 'line' } },
  { value: 'emotional', label: 'Emotional', scene: true, what: 'One spoken scene almost untouched, with the voices kept, the song low underneath and every line on screen as it is said. Big glowing words close it, then five calm shots on the beat. About 20 to 50 seconds.',
    hook: 'POV: a mother who saw her son die', hookHint: 'A white bar with this text slides in at the top for the first seconds. *Starred* words turn red. Leave it empty for no bar.',
    with: { format: 'tall', look: 'faded', text_pos: 'middle', text_style: 'line', scene_s: 30 } },
  { value: 'flashy', label: 'Flashy edit', scene: true, typedToo: true, what: 'A dark spoken scene builds up, its last line glows green and shatters when the song drops, then fifteen different close-ups fly by on the beat with whips, zooms, blurs and flashes. Ends on your channel name. About 20 to 45 seconds.',
    hook: 'nothing can stop the goat', hookHint: 'A white bar with this text slides in at the top for the first seconds. *Starred* words turn red. Leave it empty for no bar.',
    with: { format: 'square', look: 'steel', text_pos: 'middle', text_style: 'line', scene_s: 20, opening: 'scene' } },
]
const AUDIO = /\.(mp3|m4a|aac|wav|ogg|opus|flac)$/i
const KEY = 'ytstudio.styleEdit.v2'
const CHANNEL = '@GameTechGuidess'   // the watermark until you type another one
const DEFAULTS: StyleEdit = { style: 'bare_minimum', music: '', seed: 0, format: 'square', text: '', text_style: 'line', text_pos: 'middle', cut_text: '', end_text: '', look: 'dark',
                              dialogue_start: null, dialogue_end: null, handle: CHANNEL, music_gain: 100, picks: {}, scene_s: 30, opening: 'scene', moments: [], text_behind: false, half_grey: false, codec: 'h264' }

function remembered(): StyleEdit {
  try {
    const o = JSON.parse(localStorage.getItem(KEY) ?? '{}') as Partial<StyleEdit>
    return { ...DEFAULTS, style: o.style ?? 'bare_minimum', music: o.music ?? '', format: o.format ?? 'square', handle: o.handle ?? CHANNEL,
             text_style: o.text_style ?? 'line', text_pos: o.text_pos ?? 'middle', end_text: o.end_text ?? '', look: o.look ?? 'dark', scene_s: o.scene_s ?? 30, opening: o.opening === 'text' ? 'text' : 'scene', codec: o.codec ?? 'h264' }
  } catch { return DEFAULTS }
}

const styleEdits = (video: VideoDetail) =>
  video.clips.filter((c) => c.output_path && c.render_settings?.style_edit).sort((a, b) => b.updated_at.localeCompare(a.updated_at))

interface TextIdea { mood: string; hook: string[]; cuts: string[]; end: string }

interface Props {
  video: VideoDetail
  dialogue: Dialogue | null
  active: (type: string) => Job | undefined
  run: (type: string, payload?: Record<string, unknown>, okMsg?: string) => void
  /** Settings of a finished style edit opened with Tweak. */
  loaded: StyleEdit | null
  playhead: () => number
  onSeek: (t: number) => void
}

/** Pick a style and a song, get a finished edit. */
export default function StyleSection({ video, dialogue, active, run, loaded, playhead, onSeek }: Props) {
  const [s, setS] = useState<StyleEdit>(() => {
    // Carry on from the last edit of this video, so changing one thing keeps the rest.
    const last = loaded ?? styleEdits(video)[0]?.render_settings?.style_edit as StyleEdit | undefined
    return last ? { ...DEFAULTS, ...last } : remembered()
  })
  const [hook, setHook] = useState<'text' | 'line'>(s.dialogue_start != null ? 'line' : 'text')
  const [tracks, setTracks] = useState<string[]>([])
  const [idea, setIdea] = useState('')
  const [hideIdeas, setHideIdeas] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [sendErr, setSendErr] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const { data: library } = usePoll<LibraryVideo[]>('/api/videos', 10000)
  const set = (p: Partial<StyleEdit>) => setS((o) => ({ ...o, ...p }))
  const refresh = () => listMusic().then(setTracks).catch((e) => setErr((e as Error).message))
  useEffect(() => { void refresh() }, [])
  useEffect(() => {
    if (!loaded) return
    setS({ ...DEFAULTS, ...loaded }); setHook(loaded.dialogue_start != null ? 'line' : 'text')
  }, [loaded])
  useEffect(() => {
    try { localStorage.setItem(KEY, JSON.stringify({ style: s.style, music: s.music, format: s.format, handle: s.handle, text_style: s.text_style, text_pos: s.text_pos, end_text: s.end_text, look: s.look, scene_s: s.scene_s, opening: s.opening, codec: s.codec })) } catch { /* */ }
  }, [s.style, s.music, s.format, s.handle, s.text_style, s.text_pos, s.end_text, s.look, s.scene_s, s.opening, s.codec])

  const songs = (library ?? []).filter((v) => v.status === 'ready' && v.storage_path && AUDIO.test(v.storage_path) && !tracks.includes(v.storage_path.split('/').pop() ?? ''))
  const job = active('style_edit')
  const latest = styleEdits(video)[0]
  const sending = active('resolve')
  const sent = video.jobs.filter((j) => j.type === 'resolve' && j.clip_id === latest?.id && (j.status === 'done' || j.status === 'error') && j.created_at > (latest?.updated_at ?? '')).sort((a, b) => b.created_at.localeCompare(a.created_at))[0]
  const send = () => { setSendErr(null); setCopied(false); enqueue('resolve', video.id, {}, latest?.id).catch((e) => setSendErr((e as Error).message)) }
  const style = STYLES.find((x) => x.value === s.style) ?? STYLES[0]
  const own = s.opening === 'moments'      // the story is your own moments, in any style
  const typedOpening = Boolean(style.typedToo) && s.opening === 'text'
  const scene = Boolean(style.scene) && !typedOpening && !own
  const bar = scene || own                 // the text is a title bar
  const fast = !style.scene || Boolean(style.typedToo)      // has fast cuts that can carry text
  const spoken = dialogue?.lines ?? []
  const lines = scene ? spoken : spoken.filter((l) => l.end - l.start <= 8.4)
  const byText = !own && (typedOpening || hook === 'text')
  const useLine = !own && (scene || !byText)      // a scene always starts at a line: the picked one, or the best
  const pickLine = (key: string) => { const l = lines.find((x) => `${x.start}-${x.end}` === key); set({ dialogue_start: l?.start ?? null, dialogue_end: l?.end ?? null, ...(scene ? { picks: {} } : {}) }) }
  const lineKey = s.dialogue_start != null ? `${s.dialogue_start}-${s.dialogue_end}` : ''
  const blocked = !s.music ? 'Pick a song first.' : own && !s.moments.length ? 'Add at least one moment first.' : own && momentsLength(s.moments) < 1.5 ? 'Your moments must add up to at least 1.5 seconds.' : own && momentsLength(s.moments) > 60 ? 'Your moments add up to more than 60 seconds. Shorten or remove some.' : scene && !lines.length ? `This style needs a spoken scene. Run Prepare on this video first${style.typedToo ? ', or open with typed text' : ''}.` : !own && !scene && !byText && s.dialogue_start == null ? 'Pick a spoken line first.' : null

  const thinking = active('style_text')
  const ideaJob = video.jobs.filter((j) => j.type === 'style_text' && (j.status === 'done' || j.status === 'error')).sort((a, b) => b.created_at.localeCompare(a.created_at))[0]
  const ideas = (ideaJob?.status === 'done' && ideaJob.id !== hideIdeas ? ideaJob.result?.options ?? [] : []) as TextIdea[]
  const suggest = () => run('style_text', { style: s.style, music: s.music || null, seed: s.seed, picks: s.picks, idea: idea || null, handle: s.handle || null, scene_s: s.scene_s, opening: s.opening, moments: s.moments,
                                            dialogue_start: useLine ? s.dialogue_start : null, dialogue_end: useLine ? s.dialogue_end : null })
  const useIdea = (o: TextIdea, all: boolean) => { setHook('text'); set({ text: o.hook.join('\n'), ...(all ? { cut_text: o.cuts.join('\n'), end_text: o.end } : {}) }) }

  const switchTo = (value: StyleEdit['style']) => {
    const next = STYLES.find((x) => x.value === value) ?? STYLES[0]
    // a scene style uses the text and the spoken line for other things, so they don't carry over
    const fresh = Boolean(next.scene) !== scene || next.typedToo || style.typedToo ? { text: '', cut_text: '', dialogue_start: null, dialogue_end: null } : {}
    set({ style: value, picks: {}, seed: 0, ...fresh, ...next.with, ...(own ? { opening: 'moments' as const } : {}) })
  }

  const pickSong = async (value: string) => {
    setErr(null)
    if (!value.startsWith('video:')) return set({ music: value })
    setBusy(true)
    try { const r = await musicFromVideo(value.slice(6)); await refresh(); set({ music: r.name }) } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }
  const upload = async (file: File | undefined) => {
    if (!file) return
    setErr(null); setBusy(true)
    try { const r = await uploadMusic(file); await refresh(); set({ music: r.name }) } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }
  const make = (seed: number) => {
    const picks = seed === s.seed ? s.picks : {}      // other shots: start over
    set({ seed, picks })
    run('style_edit', { ...s, seed, picks, text: bar || byText ? s.text : null,
                        dialogue_start: useLine ? s.dialogue_start : null, dialogue_end: useLine ? s.dialogue_end : null },
        'Making your edit. It shows up here and in Review.')
  }

  return (
    <div className="stack">
      <div className="stack" style={{ gap: 4 }}>
        <strong>Style</strong>
        <Segmented value={s.style} options={STYLES} onChange={switchTo} />
        <span className="muted small">{style.what}</span>
      </div>

      <div className="stack" style={{ gap: 4 }}>
        <strong>Song</strong>
        <div className="row wrap">
          <select className="grow" value={s.music} disabled={busy} onChange={(e) => void pickSong(e.target.value)} aria-label="Song">
            <option value="">{busy ? 'Adding…' : 'Pick a song'}</option>
            {s.music && !tracks.includes(s.music) && <option value={s.music}>{s.music}</option>}
            {tracks.length > 0 && <optgroup label="Music">{tracks.map((t) => <option key={t} value={t}>{t}</option>)}</optgroup>}
            {songs.length > 0 && <optgroup label="Downloaded songs">{songs.map((v) => <option key={v.id} value={`video:${v.id}`}>{v.title}</option>)}</optgroup>}
          </select>
          <label className="btn small">Upload<input type="file" accept="audio/*,video/*" hidden onChange={(e) => { void upload(e.target.files?.[0]); e.target.value = '' }} /></label>
        </div>
        <span className="muted small">{scene || (own && style.scene) ? (fast ? 'Plays low under the voices, and its drop lands where the fast cuts start. Songs with a hard drop fit best.' : 'Plays low under the voices and comes up when the talking ends. Slow, sad songs fit best.') : "The song's drop lands where the fast cuts start."}</span>
      </div>

      {style.scene && (
        <div className="stack" style={{ gap: 6 }}>
          <strong>Opening</strong>
          <Segmented value={!style.typedToo && s.opening === 'text' ? 'scene' : s.opening} options={[{ value: 'scene', label: 'Spoken scene' }, ...(style.typedToo ? [{ value: 'text' as const, label: 'Typed text' }] : []), { value: 'moments', label: 'My own moments' }]} onChange={(opening) => set({ opening, picks: {}, text: '', dialogue_start: null, dialogue_end: null })} />
          {typedOpening && <span className="muted small">Two slow shots with your text, then the drop. Works on videos without speech.</span>}
        </div>
      )}

      {!style.scene && (
        <div className="stack" style={{ gap: 6 }}>
          <strong>Opening</strong>
          <Segmented value={own ? 'moments' : hook} options={[{ value: 'text', label: 'Typed text' }, { value: 'line', label: 'Spoken line' }, { value: 'moments', label: 'My own moments' }]}
                     onChange={(v) => { if (v !== 'moments') setHook(v); if (own !== (v === 'moments')) set({ opening: v === 'moments' ? 'moments' : 'scene', picks: {}, text: '' }) }} />
        </div>
      )}

      {own && <OwnMoments videoId={video.id} moments={s.moments} lines={spoken} length={video.duration ?? null} onChange={(moments) => set({ moments })} playhead={playhead} onSeek={onSeek} />}

      {scene && (
        <div className="stack" style={{ gap: 6 }}>
          <strong>Scene</strong>
          <select value={lineKey} disabled={!lines.length} aria-label="Scene starts at" onChange={(e) => pickLine(e.target.value)}>
            <option value="">{lines.length ? 'Best scene (picked for you)' : 'No spoken lines found yet'}</option>
            {lines.map((l) => <option key={`${l.start}-${l.end}`} value={`${l.start}-${l.end}`}>{duration(l.start)} · {l.text || 'speech'}</option>)}
          </select>
          <Segmented value={String(s.scene_s)} options={(fast ? ['12', '20', '30'] : ['20', '30', '45']).map((v) => ({ value: v, label: `${v} s` }))} onChange={(v) => set({ scene_s: Number(v), picks: {} })} />
          <span className="muted small">{lines.length ? 'Starts at the line you pick and stops at the end of a line, at most about this long.' : 'Run Prepare on this video first, so the app knows what is said.'}</span>
        </div>
      )}

      <div className="stack" style={{ gap: 6 }}>
        <strong>Text ideas</strong>
        <div className="row wrap">
          <input type="text" className="grow" maxLength={200} value={idea} placeholder="Mood or idea, like: cold and lonely (optional)" aria-label="Mood or idea"
                 onChange={(e) => setIdea(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter' && !thinking) suggest() }} />
          <button className="btn small" disabled={Boolean(thinking) || video.status !== 'ready'} onClick={suggest}>{thinking ? 'Thinking' : ideas.length ? 'Suggest again' : 'Suggest text'}</button>
        </div>
        <span className="muted small">{thinking?.progress_note ?? 'Looks at the shots and the spoken lines, then writes a few options. Uses your Gemini key.'}</span>
        {!thinking && ideaJob?.status === 'error' && <p className="job-error small">{ideaJob.error}</p>}
        {!thinking && ideas.length > 0 && (
          <div className="stack" style={{ gap: 6 }}>
            {ideas.map((o, i) => (
              <div className="step" key={i}>
                <div className="stack grow" style={{ gap: 2 }}>
                  <strong>{o.hook.map((l) => l.replaceAll('*', '')).join(' / ')}</strong>
                  <span className="muted small">{[o.mood, o.cuts.map((l) => l.replaceAll('*', '')).join(', '), o.end.replaceAll('*', '')].filter(Boolean).join(' · ')}</span>
                </div>
                {o.cuts.length > 0 && <button className="btn small" onClick={() => useIdea(o, false)}>Hook only</button>}
                <button className="btn small accent" onClick={() => useIdea(o, o.cuts.length > 0)}>Use</button>
              </div>
            ))}
            {typeof ideaJob?.result?.note === 'string' && <span className="muted small">{ideaJob.result.note}</span>}
            <button className="btn small" style={{ justifySelf: 'start' }} onClick={() => setHideIdeas(ideaJob?.id ?? null)}>Hide ideas</button>
          </div>
        )}
      </div>

      <div className="stack" style={{ gap: 6 }}>
        <strong>{bar ? 'Title bar' : 'Hook'}</strong>
        {bar || byText ? (
          <>
            <textarea rows={3} maxLength={200} value={s.text ?? ''} placeholder={typedOpening ? 'they said he was *finished*\nhe was *just starting*' : bar && !style.scene ? 'POV: you took the *wrong one*' : style.hook} aria-label={bar ? 'Title bar' : 'Hook text'}
                      onChange={(e) => set({ text: e.target.value })} />
            <span className="muted small">{typedOpening ? 'Two short lines work best. The last line turns green and shatters on the drop.' : bar && !style.scene ? 'A white bar with this text slides in at the top for the first seconds. Leave it empty for no bar.' : style.hookHint}{!bar && ' Put *stars* around the words that should glow. Leave it empty for no text.'}</span>
          </>
        ) : lines.length ? (
          <>
            <select value={lineKey} aria-label="Spoken line"
                    onChange={(e) => pickLine(e.target.value)}>
              <option value="">Pick a line from the video</option>
              {lines.map((l) => <option key={`${l.start}-${l.end}`} value={`${l.start}-${l.end}`}>{duration(l.start)} · {l.text || 'speech'}</option>)}
            </select>
            <span className="muted small">Uses that moment with its own voice, and shows the words as they are said.</span>
          </>
        ) : <span className="muted small">No spoken lines found yet. Run Prepare on this video first.</span>}
      </div>

      <div className="stack" style={{ gap: 6 }}>
        <strong>Your own text</strong>
        {!fast ? (
          <input type="text" maxLength={40} value={s.cut_text ?? ''} placeholder="Closing words, like: it's over" aria-label="Closing words" onChange={(e) => set({ cut_text: e.target.value })} />
        ) : (
          <textarea rows={3} maxLength={400} value={s.cut_text ?? ''} placeholder={'NO MERCY\nNO *FEAR*\nLEON KENNEDY'} aria-label="Text during the fast cuts"
                    onChange={(e) => set({ cut_text: e.target.value })} />
        )}
        <span className="muted small">{!fast ? 'Big glowing letters right after the last spoken line.' : 'Shown during the fast cuts, one row at a time. Rows change on the beat.'}</span>
        <label className="check"><input type="checkbox" checked={s.text_behind} onChange={(e) => set({ text_behind: e.target.checked })} /> Put this text behind the character</label>
        <input type="text" maxLength={80} value={s.end_text ?? ''} placeholder={style.typedToo ? 'End text (empty shows your watermark)' : 'End text, like: follow for more (optional)'} aria-label="End text" onChange={(e) => set({ end_text: e.target.value })} />
        <div className="row wrap">
          <Segmented value={s.text_style} options={[{ value: 'line', label: 'Build up the line' }, { value: 'word', label: 'One word at a time' }]} onChange={(text_style) => set({ text_style })} />
          <Segmented value={s.text_pos} options={[{ value: 'middle', label: 'Middle' }, { value: 'low', label: 'Lower' }]} onChange={(text_pos) => set({ text_pos })} />
        </div>
      </div>

      <div className="stack" style={{ gap: 4 }}>
        <strong>Look</strong>
        <Segmented value={s.look} options={[{ value: 'dark', label: 'Dark green' }, { value: 'cool', label: 'Cool film' }, { value: 'steel', label: 'Steel' }, { value: 'faded', label: 'Faded' }, { value: 'colour', label: 'Full colour' }]} onChange={(look) => set({ look })} />
        <label className="check"><input type="checkbox" checked={s.half_grey} onChange={(e) => set({ half_grey: e.target.checked })} /> One close-up half grey, half colour</label>
      </div>

      <strong>Shape and watermark</strong>
      <div className="row wrap">
        <Segmented value={s.format} options={[{ value: 'square', label: 'Square' }, { value: 'tall', label: 'Tall' }, { value: 'portrait', label: 'Vertical 9:16' }]} onChange={(format) => set({ format })} />
        <input type="text" className="grow" maxLength={40} value={s.handle ?? ''} placeholder="No watermark" aria-label="Watermark at the bottom" onChange={(e) => set({ handle: e.target.value })} />
      </div>
      <Segmented value={s.codec} options={[{ value: 'h264', label: 'H.264, plays everywhere' }, { value: 'hevc', label: 'HEVC, smaller' }, { value: 'av1', label: 'AV1, smallest' }]} onChange={(codec) => set({ codec })} />

      {err && <p className="job-error">{err}</p>}
      <div className="row wrap">
        <button className="btn accent" disabled={Boolean(job) || busy || Boolean(blocked) || video.status !== 'ready'} onClick={() => make(s.seed)}>
          {job ? (job.status === 'queued' ? 'Queued' : `${Math.round(job.progress ?? 0)}%`) : 'Make edit'}
        </button>
        <button className="btn" disabled={Boolean(job) || busy || Boolean(blocked) || video.status !== 'ready'} title="Same style and song, different shots"
                onClick={() => make(1 + Math.floor(Math.random() * 999999))}>Try other shots</button>
        <span className="muted small">{job?.progress_note ?? blocked ?? ''}</span>
      </div>

      {latest?.output_path && (
        <div className="stack" style={{ gap: 6 }}>
          <strong>Latest edit</strong>
          <video key={`${latest.id}-${latest.updated_at}`} src={`${fileUrl(latest.output_path)}&v=${encodeURIComponent(latest.updated_at)}`} controls playsInline preload="metadata" style={{ width: '100%', maxHeight: 420, borderRadius: 8, background: '#000' }} />
          <div className="row wrap">
            <span className="muted small grow">{latest.title}</span>
            <a className="btn small" href={fileUrl(latest.output_path)} download>Download</a>
            <button className="btn small accent" disabled={Boolean(sending)} onClick={send}>{sending ? (sending.status === 'queued' ? 'Queued' : `${Math.round(sending.progress ?? 0)}%`) : 'Send to Resolve'}</button>
          </div>
          {sendErr && <p className="job-error small">{sendErr}</p>}
          {sending && <span className="muted small">{sending.progress_note ?? 'Making the files for Resolve.'}</span>}
          {!sending && sent?.status === 'error' && <p className="job-error small">{sent.error}</p>}
          {!sending && sent?.status === 'done' && (
            <div className="stack" style={{ gap: 4 }}>
              <strong className="small">Ready for DaVinci Resolve</strong>
              <span className="muted small">In Resolve: File, Import, Timeline, then pick {String(sent.result?.file)} in this folder. Keep the folder where it is.</span>
              <div className="row">
                <input type="text" className="grow" readOnly value={String(sent.result?.folder)} aria-label="Folder for Resolve" onFocus={(e) => e.target.select()} />
                <button className="btn small" onClick={() => { void navigator.clipboard?.writeText(String(sent.result?.folder)).then(() => setCopied(true)) }}>{copied ? 'Copied' : 'Copy'}</button>
              </div>
              <span className="muted small">Every shot is there twice: with the app's effects on top, and clean underneath with room to trim. Captions are titles, and also in captions.srt. Text behind the character and half grey stay in the app's own video.</span>
            </div>
          )}
          <ShotSwap videoId={video.id} shots={(latest.render_settings?.shots ?? []) as SlotShot[]} picks={s.picks} saved={(latest.render_settings?.style_edit as StyleEdit).picks ?? {}}
                    onPicks={(picks) => set({ picks, seed: (latest.render_settings?.style_edit as StyleEdit).seed })} playhead={playhead} onSeek={onSeek}
                    disabled={Boolean(job) || busy || Boolean(blocked) || s.style !== (latest.render_settings?.style_edit as StyleEdit).style} onRemake={() => make((latest.render_settings?.style_edit as StyleEdit).seed)} />
        </div>
      )}
    </div>
  )
}
