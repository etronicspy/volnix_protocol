import { useEffect, useState } from 'react'
import { api } from '../lib/api'
import type { PaceStatus } from '../types/api'
import styles from './BlockSpeedControl.module.css'

const TIME_SCALE_MODES = [10, 100, 250, 500, 1000, 10000] as const
type TimeScaleMode = (typeof TIME_SCALE_MODES)[number]

function nearestMode(scale: number): TimeScaleMode {
  let best: TimeScaleMode = 100
  let bestDist = Number.POSITIVE_INFINITY
  for (const mode of TIME_SCALE_MODES) {
    const dist = Math.abs(mode - scale)
    if (dist < bestDist) {
      best = mode
      bestDist = dist
    }
  }
  return best
}

function formatWindow(sec: number): string {
  if (sec < 1) return `${Math.round(sec * 1000)} ms`
  if (sec < 60) {
    const digits = sec < 10 ? 1 : 0
    return `${sec.toFixed(digits)} s`
  }
  return '60 s'
}

function formatWall(sec: number): string {
  if (sec < 0.01) return `${Math.round(sec * 1000)} ms`
  if (sec < 1) return `${(sec * 1000).toFixed(0)} ms`
  if (sec < 10) return `${sec.toFixed(2)} s`
  return `${sec.toFixed(1)} s`
}

export function BlockSpeedControl() {
  const [pace, setPace] = useState<PaceStatus | null>(null)
  const [scale, setScale] = useState<TimeScaleMode>(100)
  const [error, setError] = useState<string | null>(null)
  const [pending, setPending] = useState(false)

  useEffect(() => {
    let cancelled = false
    async function poll() {
      try {
        const res = await api.get<PaceStatus>('/api/v1/operator/pace')
        if (cancelled) return
        setPace(res)
        if (!pending) {
          setScale(nearestMode(Number(res.time_scale) || 100))
        }
        setError(null)
      } catch {
        if (!cancelled) setError('node offline')
      }
    }
    void poll()
    const id = window.setInterval(() => void poll(), 1000)
    return () => {
      cancelled = true
      window.clearInterval(id)
    }
  }, [pending])

  async function selectMode(next: TimeScaleMode) {
    setScale(next)
    setPending(true)
    try {
      const res = await api.post<PaceStatus>('/api/v1/operator/time-scale', {
        time_scale: next,
      })
      setScale(nearestMode(Number(res.time_scale) || next))
      setPace(res)
      setError(null)
    } catch {
      setError('set failed')
    } finally {
      setPending(false)
    }
  }

  const windowLabel = pace ? formatWindow(pace.attempt_window_sec) : '—'
  const wallLabel = pace ? formatWall(pace.wall_sleep_sec ?? pace.produce_interval_sec) : '—'
  const debt = pace?.pace_debt_blocks ?? 0
  const title =
    'Stand pace only: wall_sleep = canon T / scale. Chain time is header.time (sim). Modes ×10…×10000.'

  return (
    <div className={styles.wrap} title={title}>
      <span className={styles.label} id="time-scale-label">
        Pace
      </span>
      <div className={styles.modes} role="group" aria-labelledby="time-scale-label">
        {TIME_SCALE_MODES.map((mode) => (
          <button
            key={mode}
            type="button"
            className={scale === mode ? styles.modeActive : styles.mode}
            aria-pressed={scale === mode}
            disabled={pending || error === 'node offline'}
            onClick={() => void selectMode(mode)}
          >
            ×{mode}
          </button>
        ))}
      </div>
      <span className={styles.value}>
        {error ? (
          <span className={styles.err}>{error}</span>
        ) : (
          <span className={styles.wall}>sleep {wallLabel}</span>
        )}
      </span>
      <span className={styles.meta} aria-hidden>
        canon {windowLabel}
        {debt > 0 ? ` · debt ${debt}` : ''}
      </span>
    </div>
  )
}
