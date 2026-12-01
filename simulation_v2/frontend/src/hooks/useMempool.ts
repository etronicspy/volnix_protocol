import { useEffect, useRef, useState } from 'react'
import { fetchMempool, settleTx } from '../lib/pending'
import type { PendingTx } from '../lib/pending'

export function useMempool(refreshKey: number, address?: string) {
  const [txs, setTxs] = useState<PendingTx[]>([])
  const watched = useRef<Set<string>>(new Set())

  useEffect(() => {
    let cancelled = false
    void (async () => {
      try {
        const live = await fetchMempool(address)
        if (cancelled) return
        const hashes = new Set(live.map((tx) => tx.hash))
        const left = [...watched.current].filter((hash) => !hashes.has(hash))
        await Promise.all(
          left.map(async (hash) => {
            const s = await settleTx(hash)
            if (s) watched.current.delete(hash)
          }),
        )
        if (cancelled) return
        for (const tx of live) watched.current.add(tx.hash)
        setTxs(live)
      } catch {
        if (!cancelled) setTxs([])
      }
    })()
    return () => {
      cancelled = true
    }
  }, [refreshKey, address])

  return { txs }
}
