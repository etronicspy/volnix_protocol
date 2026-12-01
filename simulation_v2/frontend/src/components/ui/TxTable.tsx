import { HashLink } from '../HashLink'
import { humanizeTxError } from '../../lib/pending'
import type { PendingTx } from '../../lib/pending'
import type { TxListItem } from '../../types/api'
import { Badge } from './Badge'
import { DataTable } from './DataTable'

interface Props {
  pending: PendingTx[]
  txs: TxListItem[]
  extraCol?: 'sender' | 'index'
  empty: string
}

export function TxTable({ pending, txs, extraCol = 'sender', empty }: Props) {
  const extraHead = extraCol === 'index' ? 'Index' : 'Sender'
  return (
    <DataTable
      head={['Hash', 'Height', 'Summary', 'Status', extraHead]}
      empty={empty}
      count={pending.length + txs.length}
    >
      {pending.map((t) => (
        <tr key={t.hash}>
          <td>
            <HashLink hash={t.hash} />
          </td>
          <td>
            <Badge tone="warn">mempool</Badge>
          </td>
          <td className="muted" style={{ fontSize: '0.8rem' }}>
            {t.label}
          </td>
          <td>
            <Badge tone="warn">pending</Badge>
          </td>
          <td>{extraCol === 'index' ? '—' : <HashLink address={t.sender} />}</td>
        </tr>
      ))}
      {txs.map((t) => {
        const ok = t.code === 0
        return (
          <tr key={t.hash}>
            <td>
              <HashLink hash={t.hash} />
            </td>
            <td>
              <HashLink height={t.height} />
            </td>
            <td className="muted" style={{ fontSize: '0.8rem' }}>
              {t.summary || '—'}
            </td>
            <td title={!ok ? t.log || undefined : undefined}>
              {ok ? (
                <Badge tone="ok">ok</Badge>
              ) : (
                <Badge tone="bad">{humanizeTxError(t.log)}</Badge>
              )}
            </td>
            <td>{extraCol === 'index' ? t.index : <HashLink address={t.sender} />}</td>
          </tr>
        )
      })}
    </DataTable>
  )
}
