import { useCallback, useEffect, useMemo, useState } from 'react'
import { ApiError, api, formatMicro } from '../lib/api'
import type { AccountListItem, AccountListResponse, ValidatorSetResponse } from '../types/api'
import { HashLink } from './HashLink'

type RoleFilter = 'all' | 'citizen' | 'supplier' | 'validator'

const FILTERS: ReadonlyArray<readonly [RoleFilter, string]> = [
  ['all', 'Все'],
  ['validator', 'Валидаторы'],
  ['supplier', 'Поставщики'],
  ['citizen', 'Граждане'],
]

function roleClass(role: string): string {
  if (role === 'validator') return 'badge ok'
  if (role === 'supplier') return 'badge warn'
  return 'badge muted'
}

export function RolesPanel() {
  const [accounts, setAccounts] = useState<AccountListResponse | null>(null)
  const [validators, setValidators] = useState<ValidatorSetResponse | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [role, setRole] = useState<RoleFilter>('all')

  const refresh = useCallback(async () => {
    try {
      const [acc, val] = await Promise.all([
        api.get<AccountListResponse>('/api/v1/accounts'),
        api.get<ValidatorSetResponse>('/api/v1/validators'),
      ])
      setAccounts(acc)
      setValidators(val)
      setError(null)
    } catch (e) {
      setAccounts(null)
      setValidators(null)
      setError(e instanceof ApiError ? e.message : 'Нода недоступна')
    }
  }, [])

  useEffect(() => {
    void refresh()
    const id = window.setInterval(() => void refresh(), 3000)
    return () => window.clearInterval(id)
  }, [refresh])

  const filtered = useMemo(() => {
    const all = accounts?.accounts ?? []
    if (role === 'all') return all
    return all.filter((a) => a.role === role)
  }, [accounts, role])

  const counts = useMemo(() => {
    const next = { total: 0, citizen: 0, supplier: 0, validator: 0 }
    for (const a of accounts?.accounts ?? []) {
      next.total += 1
      if (a.role === 'citizen') next.citizen += 1
      else if (a.role === 'supplier') next.supplier += 1
      else if (a.role === 'validator') next.validator += 1
    }
    return next
  }, [accounts])

  return (
    <div className="stack">
      {error ? <p className="error">{error}</p> : null}

      <section className="panel">
        <div className="panel-title">Аккаунты по ролям</div>
        <p className="muted">
          Высота {accounts?.height ?? '—'} · всего {counts.total} · V {counts.validator} · S{' '}
          {counts.supplier} · C {counts.citizen}
        </p>
        <div className="row" style={{ marginBottom: '0.75rem', flexWrap: 'wrap', gap: '0.5rem' }}>
          {FILTERS.map(([value, label]) => (
            <button
              key={value}
              type="button"
              className={`btn ${role === value ? '' : 'secondary'}`}
              onClick={() => setRole(value)}
            >
              {label}
            </button>
          ))}
          <button type="button" className="btn secondary" onClick={() => void refresh()}>
            Refresh
          </button>
        </div>
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th>Адрес</th>
                <th>Роль</th>
                <th>Статус</th>
                <th>WRT</th>
                <th>ANT</th>
                <th>LZN</th>
                <th>LZN act.</th>
                <th>Last tx</th>
              </tr>
            </thead>
            <tbody>
              {filtered.length === 0 ? (
                <tr>
                  <td colSpan={8} className="muted">
                    Нет аккаунтов
                  </td>
                </tr>
              ) : (
                filtered.map((a: AccountListItem) => (
                  <tr key={a.address}>
                    <td>
                      <HashLink address={a.address} />
                    </td>
                    <td>
                      <span className={roleClass(a.role)}>{a.role}</span>
                    </td>
                    <td>
                      <span className="row" style={{ gap: '0.35rem', flexWrap: 'wrap' }}>
                        {a.genesis_no_zkp ? <span className="badge muted">genesis</span> : null}
                        {a.in_validator_set ? (
                          <span className="badge ok">{a.is_proposer ? 'proposer' : 'in set'}</span>
                        ) : a.role === 'validator' ? (
                          <span className="badge muted">not in set</span>
                        ) : null}
                        {a.open_orders > 0 ? (
                          <span className="badge warn">{a.open_orders} orders</span>
                        ) : null}
                      </span>
                    </td>
                    <td className="mono">{a.wrt_display}</td>
                    <td className="mono">{a.ant_display}</td>
                    <td className="mono">{a.lzn_display}</td>
                    <td className="mono">{a.lzn_activated_display}</td>
                    <td className="mono muted">{a.last_tx_height > 0 ? `h${a.last_tx_height}` : '—'}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>

      <section className="panel">
        <div className="panel-title">
          ValidatorSet
          {validators ? (
            <span className="muted" style={{ fontWeight: 400, marginLeft: '0.5rem' }}>
              proposer <HashLink address={validators.proposer} /> · power{' '}
              {validators.total_power.toLocaleString()}
            </span>
          ) : null}
        </div>
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th>Адрес</th>
                <th>L_i</th>
                <th>s_i</th>
                <th>w_i</th>
                <th>Power</th>
                <th>ANT</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {(validators?.validators ?? []).length === 0 ? (
                <tr>
                  <td colSpan={7} className="muted">
                    Пустой набор
                  </td>
                </tr>
              ) : (
                (validators?.validators ?? []).map((v) => (
                  <tr key={v.address}>
                    <td>
                      <HashLink address={v.address} />
                    </td>
                    <td className="mono">{formatMicro(v.l_i)}</td>
                    <td className="mono">{formatMicro(v.s_i)}</td>
                    <td className="mono">{v.w_i.toFixed(4)}</td>
                    <td className="mono">{v.power.toLocaleString()}</td>
                    <td className="mono">{formatMicro(v.ant)}</td>
                    <td>{v.is_proposer ? <span className="badge ok">proposer</span> : null}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  )
}
