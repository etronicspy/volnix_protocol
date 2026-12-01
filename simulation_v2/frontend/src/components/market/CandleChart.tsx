import { useEffect, useMemo, useRef, useState } from 'react'
import {
  CandlestickSeries,
  ColorType,
  CrosshairMode,
  HistogramSeries,
  createChart,
} from 'lightweight-charts'
import type {
  CandlestickData,
  HistogramData,
  IChartApi,
  ISeriesApi,
  MouseEventParams,
  Time,
  UTCTimestamp,
} from 'lightweight-charts'
import { SCALE } from '../../config'
import type { Candle } from '../../types/api'
import styles from './CandleChart.module.css'

const UP = '#1f7a4c'
const DOWN = '#a33b2d'

interface Bar {
  time: number
  open: number
  high: number
  low: number
  close: number
  volume: number
}

interface Props {
  candles: Candle[]
  fitKey: string
}

function toWrt(micro: number): number {
  return micro / SCALE
}

function formatQty(value: number): string {
  if (!Number.isFinite(value)) return '—'
  return value.toLocaleString('en-US', { maximumFractionDigits: 6 })
}

function formatChainTime(unix: number): string {
  const date = new Date(unix * 1000)
  const part = (n: number) => String(n).padStart(2, '0')
  return `${date.getUTCFullYear()}-${part(date.getUTCMonth() + 1)}-${part(date.getUTCDate())} ${part(date.getUTCHours())}:${part(date.getUTCMinutes())}`
}

function scaleAroundPrice(base: () => { priceRange: { minValue: number; maxValue: number } | null } | null) {
  const info = base()
  if (!info?.priceRange) return info
  let { minValue, maxValue } = info.priceRange
  if (maxValue < minValue) {
    const swap = minValue
    minValue = maxValue
    maxValue = swap
  }
  const mid = (minValue + maxValue) / 2
  const span = maxValue - minValue
  // Zoom to the traded range. Do not pin the axis to 0 — that flattens LZN/WRT
  // (~0.017) against rare spikes (~0.074) and hides flat candles on the baseline.
  // Modest pad only — price-scale scaleMargins also add headroom.
  const pad = Math.max(span * 0.08, Math.abs(mid) * 0.03, 1e-6)
  let low = minValue - pad
  let high = maxValue + pad
  if (low < 0) {
    high -= low
    low = 0
  }
  return {
    priceRange: { minValue: low, maxValue: high },
  }
}

export function CandleChart({ candles, fitKey }: Props) {
  const host = useRef<HTMLDivElement>(null)
  const chartRef = useRef<IChartApi | null>(null)
  const candleRef = useRef<ISeriesApi<'Candlestick'> | null>(null)
  const volumeRef = useRef<ISeriesApi<'Histogram'> | null>(null)
  const prevLen = useRef(0)
  const [hover, setHover] = useState<{ key: string; time: number } | null>(null)

  const bars = useMemo<Bar[]>(
    () =>
      candles.map((candle) => ({
        time: candle.time,
        open: toWrt(candle.open),
        high: toWrt(candle.high),
        low: toWrt(candle.low),
        close: toWrt(candle.close),
        volume: toWrt(candle.volume),
      })),
    [candles],
  )
  const hasBars = bars.length > 0
  const hoverTime = hover?.key === fitKey ? hover.time : null
  const shown = (hoverTime != null ? bars.find((bar) => bar.time === hoverTime) : undefined) ?? bars[bars.length - 1]
  const rising = shown != null && shown.close >= shown.open

  useEffect(() => {
    if (!hasBars) return
    const el = host.current
    if (!el) return
    const chart = createChart(el, {
      autoSize: true,
      layout: {
        background: { type: ColorType.Solid, color: '#faf8f3' },
        textColor: '#5a665e',
        fontFamily: "'IBM Plex Sans', system-ui, sans-serif",
      },
      grid: {
        vertLines: { color: '#e6e0d4' },
        horzLines: { color: '#e6e0d4' },
      },
      rightPriceScale: {
        borderColor: '#d4cdc0',
        // Default LWC margins (0.2/0.1) re-expand a padded OHLC range down through 0.
        scaleMargins: { top: 0.06, bottom: 0.06 },
      },
      timeScale: {
        borderColor: '#d4cdc0',
        timeVisible: true,
        secondsVisible: false,
      },
      crosshair: { mode: CrosshairMode.Normal },
      localization: {
        timeFormatter: (time: Time) => (typeof time === 'number' ? formatChainTime(time) : String(time)),
      },
    })
    const series = chart.addSeries(
      CandlestickSeries,
      {
        upColor: UP,
        downColor: DOWN,
        borderVisible: true,
        borderUpColor: UP,
        borderDownColor: DOWN,
        wickUpColor: UP,
        wickDownColor: DOWN,
        priceLineVisible: false,
        lastValueVisible: true,
        priceFormat: { type: 'price', precision: 6, minMove: 0.000001 },
        autoscaleInfoProvider: scaleAroundPrice,
      },
      0,
    )
    const volume = chart.addSeries(
      HistogramSeries,
      { priceFormat: { type: 'volume' }, priceScaleId: 'right' },
      1,
    )
    chart.priceScale('right').applyOptions({
      scaleMargins: { top: 0.06, bottom: 0.06 },
    })
    const volumePane = chart.panes()[1]
    if (volumePane) volumePane.setHeight(88)
    const onMove = (param: MouseEventParams) => {
      setHover(typeof param.time === 'number' ? { key: fitKey, time: param.time } : null)
    }
    chart.subscribeCrosshairMove(onMove)
    chartRef.current = chart
    candleRef.current = series
    volumeRef.current = volume
    prevLen.current = 0
    return () => {
      chart.unsubscribeCrosshairMove(onMove)
      chart.remove()
      chartRef.current = null
      candleRef.current = null
      volumeRef.current = null
    }
  }, [hasBars, fitKey])

  useEffect(() => {
    const chart = chartRef.current
    const series = candleRef.current
    const volume = volumeRef.current
    if (!chart || !series || !volume) return
    const candleData: CandlestickData[] = bars.map((bar) => ({
      time: bar.time as UTCTimestamp,
      open: bar.open,
      high: bar.high,
      low: bar.low,
      close: bar.close,
    }))
    const volumeData: HistogramData[] = bars.map((bar) => ({
      time: bar.time as UTCTimestamp,
      value: bar.volume,
      color: bar.close >= bar.open ? 'rgba(31, 122, 76, 0.45)' : 'rgba(163, 59, 45, 0.45)',
    }))
    const prev = prevLen.current
    const range = prev > 0 ? chart.timeScale().getVisibleLogicalRange() : null
    series.setData(candleData)
    volume.setData(volumeData)
    if (candleData.length === 0) {
      prevLen.current = 0
      return
    }
    if (prev === 0 || range == null) {
      // Prefer a recent window so rare early spikes (LZN 0.074 vs long 0.017
      // flat) do not crush the live price scale. Scroll left for full history.
      const n = candleData.length
      if (n > 20) {
        chart.timeScale().setVisibleLogicalRange({ from: n - 20, to: n + 1 })
      } else {
        chart.timeScale().fitContent()
      }
    } else if (range.to >= prev - 1.5) {
      chart.timeScale().scrollToRealTime()
    } else {
      chart.timeScale().setVisibleLogicalRange(range)
    }
    prevLen.current = candleData.length
  }, [bars, fitKey])

  if (!hasBars || shown == null) {
    return <div className={styles.empty}>No trades yet</div>
  }

  return (
    <div className={styles.wrap}>
      <div className={styles.legend}>
        <span>{formatChainTime(shown.time)} UTC</span>
        <span className={rising ? styles.up : styles.down}>O {formatQty(shown.open)}</span>
        <span>H {formatQty(shown.high)}</span>
        <span>L {formatQty(shown.low)}</span>
        <span className={rising ? styles.up : styles.down}>C {formatQty(shown.close)}</span>
        <span>V {formatQty(shown.volume)}</span>
      </div>
      <div ref={host} className={styles.chart} />
    </div>
  )
}
