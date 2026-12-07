// src/components/campaigns/CampaignIntelligence.jsx

import { useState, useMemo, useEffect, useRef, useCallback } from 'react'
import { createPortal } from 'react-dom'

const PREVIEW_COUNT = 6
const hasTraffic = (c) => (c.impressions ?? 0) > 0 || (c.raw_clicks ?? 0) > 0

const FRAUD_RISK_CONFIG = {
  low: {
    dot: 'bg-green-500',
    text: 'text-green-500',
    label: 'Low Fraud Risk',
    icon: 'verified',
    iconColor: 'text-primary',
    opacity: '',
  },
  medium: {
    dot: 'bg-amber-500',
    text: 'text-amber-500',
    label: 'Medium Fraud Risk',
    icon: 'warning',
    iconColor: 'text-amber-500',
    opacity: '',
  },
  high: {
    dot: 'bg-red-500',
    text: 'text-red-500',
    label: 'High Fraud Risk',
    icon: 'bug_report',
    iconColor: 'text-error',
    opacity: '',
  },
}

const STATUS_OPACITY = {
  scheduled: 'opacity-60 grayscale hover:grayscale-0 hover:opacity-100',
  paused: 'opacity-70',
  active: '',
}

function CampaignCard({ campaign }) {
  const risk = FRAUD_RISK_CONFIG[(campaign.fraud_risk ?? 'low').toLowerCase()] ?? FRAUD_RISK_CONFIG.low
  const statusClass = STATUS_OPACITY[(campaign.status ?? 'active').toLowerCase()] ?? ''
  const spendPct = campaign.budget > 0 ? (campaign.spend / campaign.budget) * 100 : 0
  const isScheduled = (campaign.status ?? '').toLowerCase() === 'scheduled'
  const fraudPct = campaign.raw_clicks > 0 ? (campaign.fraud_filtered / campaign.raw_clicks) * 100 : 0
  const hasCtr = Number.isFinite(campaign.actual_ctr) && Number.isFinite(campaign.predicted_ctr)
  const noTraffic = !hasTraffic(campaign)

  return (
    <div className={`bg-surface-container-low border border-outline-variant rounded-xl p-5 hover:border-primary/50 transition-all group ${statusClass}`}>
      <div className="flex justify-between items-start mb-3">
        <div className="flex items-center gap-2">
          <span className={`w-2 h-2 rounded-full animate-pulse ${isScheduled ? 'bg-on-surface-variant' : 'bg-green-500'}`} />
          <h3 className="font-title-lg text-title-lg">{campaign.campaign_name}</h3>
        </div>
        <span className="material-symbols-outlined text-on-surface-variant cursor-pointer hover:text-primary">
          more_vert
        </span>
      </div>

      <div className="mb-3 flex items-center gap-2">
        {noTraffic ? (
          <>
            <span className="w-1.5 h-1.5 rounded-full bg-on-surface-variant" />
            <span className="text-xs font-label-md text-on-surface-variant">No traffic yet</span>
          </>
        ) : (
          <>
            <span className={`w-1.5 h-1.5 rounded-full ${risk.dot}`} />
            <span className={`text-xs font-label-md ${risk.text}`}>
              {risk.label}{campaign.raw_clicks > 0 ? ` · ${fraudPct.toFixed(1)}% of clicks flagged` : ''}
            </span>
          </>
        )}
      </div>

      <p className="text-xs font-label-md text-on-surface-variant mb-2 tracking-wider uppercase">
        {campaign.campaign_type} • {campaign.channel}
      </p>

      {!isScheduled && (
        <>
          {/* Fraud-Filtered Clicks */}
          <div className="mb-4 p-3 bg-surface-container rounded-lg">
            <div className="flex justify-between items-center mb-2">
              <span className="text-xs font-label-md text-on-surface-variant">Clicks Validation</span>
              {!noTraffic && (
                <span className={`material-symbols-outlined text-sm ${risk.iconColor}`}>{risk.icon}</span>
              )}
            </div>
            {noTraffic ? (
              <p className="text-xs text-on-surface-variant">
                No impressions or clicks recorded for this campaign by the ML pipeline yet.
              </p>
            ) : (
            <div className="flex justify-between items-baseline">
              <div>
                <p className="text-[10px] text-on-surface-variant">Raw Clicks</p>
                <p className="text-sm font-mono text-on-surface-variant">{campaign.raw_clicks.toLocaleString()}</p>
              </div>
              <span className="text-on-surface-variant">→</span>
              <div>
                <p className="text-[10px] text-green-500">Clean Clicks</p>
                <p className="text-sm font-mono text-green-500">{campaign.clean_clicks.toLocaleString()}</p>
              </div>
              <div className="text-right">
                <p className="text-[10px] text-error flex items-center gap-1">
                  <span className="material-symbols-outlined text-xs">bug_report</span>Filtered
                </p>
                <p className="text-sm font-mono text-error">
                  {campaign.fraud_filtered > 0 ? '-' : ''}{campaign.fraud_filtered.toLocaleString()}
                </p>
              </div>
            </div>
            )}
          </div>

          <div className="space-y-4">
            <div>
              <div className="flex justify-between text-xs mb-1 font-label-md">
                <span className="text-on-surface-variant">Spend Progress</span>
                <span className="text-on-surface">
                  ${campaign.spend.toLocaleString()} / ${campaign.budget.toLocaleString()}
                </span>
              </div>
              <div className="w-full bg-surface-dim h-1.5 rounded-full overflow-hidden">
                <div
                  className="bg-primary h-full rounded-full"
                  style={{ width: `${spendPct}%` }}
                />
              </div>
            </div>

            <div className="grid grid-cols-2 gap-4 pt-2">
              <div className="p-3 bg-surface-container rounded-lg">
                <p className="text-[10px] font-label-md text-on-surface-variant uppercase">ROAS</p>
                <p className="text-lg font-bold text-tertiary">{campaign.roas}x</p>
              </div>
              <div className="p-3 bg-surface-container rounded-lg">
                <p className="text-[10px] font-label-md text-on-surface-variant uppercase">CPA</p>
                <p className="text-lg font-bold text-primary">
                  {noTraffic || campaign.clean_clicks <= 0 ? '—' : `$${campaign.cpa}`}
                </p>
              </div>
            </div>

            {hasCtr && !noTraffic && (
              <div className="grid grid-cols-3 gap-2 text-center">
                <div className="p-2 bg-surface-container rounded-lg">
                  <p className="text-[10px] font-label-md text-on-surface-variant uppercase">Impressions</p>
                  <p className="text-sm font-mono text-on-surface">{(campaign.impressions ?? 0).toLocaleString()}</p>
                </div>
                <div className="p-2 bg-surface-container rounded-lg">
                  <p className="text-[10px] font-label-md text-on-surface-variant uppercase">Observed CTR</p>
                  <p className="text-sm font-mono text-primary">{campaign.actual_ctr.toFixed(2)}%</p>
                </div>
                <div className="p-2 bg-surface-container rounded-lg">
                  <p className="text-[10px] font-label-md text-on-surface-variant uppercase">Predicted CTR</p>
                  <p className="text-sm font-mono text-tertiary">{campaign.predicted_ctr.toFixed(2)}%</p>
                </div>
              </div>
            )}
          </div>
        </>
      )}

      {isScheduled && (
        <div className="space-y-4">
          <div>
            <div className="flex justify-between text-xs mb-1 font-label-md">
              <span className="text-on-surface-variant">Status</span>
              <span className="text-on-surface capitalize">{campaign.status}</span>
            </div>
            <div className="w-full bg-surface-dim h-1.5 rounded-full overflow-hidden">
              <div className="bg-outline-variant h-full rounded-full" style={{ width: '0%' }} />
            </div>
          </div>
          <div className="grid grid-cols-1 gap-4 pt-2">
            <div className="p-3 bg-surface-container rounded-lg flex justify-between items-center">
              <p className="text-xs font-label-md text-on-surface-variant uppercase">Budget Allocation</p>
              <p className="text-body-md font-bold text-on-surface">${campaign.budget.toLocaleString()}</p>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

const flaggedPct = (c) => (c.raw_clicks > 0 ? (c.fraud_filtered / c.raw_clicks) * 100 : 0)
const riskOf = (c) => (hasTraffic(c) ? (c.fraud_risk ?? 'low').toLowerCase() : 'none')
const cpaOf = (c) => (hasTraffic(c) && c.clean_clicks > 0 ? c.cpa : null)
const fmtInt = (n) => (Number.isFinite(n) ? Math.round(n).toLocaleString() : '—')
const fmtPct = (n) => (Number.isFinite(n) ? `${n.toFixed(2)}%` : '—')
const fmtMoney = (n) => (Number.isFinite(n) ? `$${Math.round(n).toLocaleString()}` : '—')

const COLUMNS = [
  { key: 'name',          label: 'Campaign',      align: 'text-left',  get: (c) => (c.campaign_name ?? '').toLowerCase(), defaultDir: 'asc' },
  { key: 'flagged',       label: 'Fraud risk',    align: 'text-left',  get: flaggedPct },
  { key: 'raw_clicks',    label: 'Raw clicks',    align: 'text-right', get: (c) => c.raw_clicks },
  { key: 'clean_clicks',  label: 'Clean clicks',  align: 'text-right', get: (c) => c.clean_clicks },
  { key: 'impressions',   label: 'Impressions',   align: 'text-right', get: (c) => c.impressions ?? 0 },
  { key: 'actual_ctr',    label: 'Observed CTR',  align: 'text-right', get: (c) => c.actual_ctr ?? 0 },
  { key: 'predicted_ctr', label: 'Predicted CTR', align: 'text-right', get: (c) => c.predicted_ctr ?? 0 },
  { key: 'roas',          label: 'ROAS',          align: 'text-right', get: (c) => c.roas },
  { key: 'cpa',           label: 'CPA',           align: 'text-right', get: cpaOf },
  { key: 'spend',         label: 'Spend / budget', align: 'text-right', get: (c) => c.spend },
]

const FILTERS = [
  { key: 'all',    label: 'All' },
  { key: 'high',   label: 'High risk' },
  { key: 'medium', label: 'Medium risk' },
  { key: 'low',    label: 'Low risk' },
  { key: 'none',   label: 'No traffic' },
]

const FILTER_TONE = {
  all:    'text-on-surface',
  high:   'text-red-500',
  medium: 'text-amber-500',
  low:    'text-green-500',
  none:   'text-on-surface-variant',
}

function sortCampaigns(list, sortKey, sortDir) {
  const col = COLUMNS.find((c) => c.key === sortKey) ?? COLUMNS[1]
  const dir = sortDir === 'asc' ? 1 : -1
  return [...list].sort((a, b) => {
    // campaigns without traffic always sink, except when sorting by name
    if (sortKey !== 'name') {
      const ta = hasTraffic(a), tb = hasTraffic(b)
      if (ta !== tb) return ta ? -1 : 1
    }
    const va = col.get(a), vb = col.get(b)
    if (va === null || va === undefined) return vb === null || vb === undefined ? 0 : 1
    if (vb === null || vb === undefined) return -1
    if (va < vb) return -1 * dir
    if (va > vb) return 1 * dir
    return 0
  })
}

function RiskBadge({ campaign }) {
  const key = riskOf(campaign)
  if (key === 'none') {
    return (
      <span className="inline-flex items-center gap-2 text-xs text-on-surface-variant">
        <span className="w-1.5 h-1.5 rounded-full bg-on-surface-variant" />No traffic
      </span>
    )
  }
  const cfg = FRAUD_RISK_CONFIG[key] ?? FRAUD_RISK_CONFIG.low
  return (
    <span className={`inline-flex items-center gap-2 text-xs font-label-md ${cfg.text}`}>
      <span className={`w-1.5 h-1.5 rounded-full ${cfg.dot}`} />
      {key.charAt(0).toUpperCase() + key.slice(1)} · {flaggedPct(campaign).toFixed(1)}%
    </span>
  )
}

// ---------------------------------------------------------------------------
// Pop-up with every campaign (table or cards)
// ---------------------------------------------------------------------------

function AllCampaignsModal({ campaigns, initialFilter, onClose }) {
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState(initialFilter)
  const [sortKey, setSortKey] = useState('flagged')
  const [sortDir, setSortDir] = useState('desc')
  const [view, setView] = useState('table')
  const dialogRef = useRef(null)
  const searchRef = useRef(null)

  // lock page scroll, close on Escape, keep Tab focus inside the dialog
  useEffect(() => {
    const previousOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    searchRef.current?.focus()

    const onKeyDown = (e) => {
      if (e.key === 'Escape') {
        e.stopPropagation()
        onClose()
        return
      }
      if (e.key === 'Tab' && dialogRef.current) {
        const focusable = [...dialogRef.current.querySelectorAll('button, input, select, [href]')].filter((el) => !el.disabled)
        if (!focusable.length) return
        const first = focusable[0]
        const last = focusable[focusable.length - 1]
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault()
          last.focus()
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault()
          first.focus()
        }
      }
    }
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.body.style.overflow = previousOverflow
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [onClose])

  const counts = useMemo(() => {
    const c = { all: campaigns.length, high: 0, medium: 0, low: 0, none: 0 }
    campaigns.forEach((x) => { c[riskOf(x)] = (c[riskOf(x)] ?? 0) + 1 })
    return c
  }, [campaigns])

  const rows = useMemo(() => {
    const q = query.trim().toLowerCase()
    const filtered = campaigns.filter((c) =>
      (filter === 'all' || riskOf(c) === filter) &&
      (!q || (c.campaign_name ?? '').toLowerCase().includes(q)),
    )
    return sortCampaigns(filtered, sortKey, sortDir)
  }, [campaigns, query, filter, sortKey, sortDir])

  const toggleSort = (key) => {
    if (key === sortKey) {
      setSortDir((d) => (d === 'asc' ? 'desc' : 'asc'))
    } else {
      setSortKey(key)
      setSortDir(COLUMNS.find((c) => c.key === key)?.defaultDir ?? 'desc')
    }
  }

  return createPortal(
    <div
      className="fixed inset-0 z-[100] flex items-center justify-center bg-black/70 p-4"
      onMouseDown={(e) => { if (e.target === e.currentTarget) onClose() }}
    >
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-label="All campaigns"
        className="bg-surface-container-low border border-outline-variant rounded-xl shadow-2xl w-full max-w-[1400px] h-[90vh] flex flex-col overflow-hidden"
      >
        {/* header */}
        <div className="flex flex-wrap items-center gap-3 p-4 border-b border-outline-variant">
          <div className="mr-auto">
            <h3 className="font-title-lg text-title-lg text-on-surface">All campaigns</h3>
            <p className="text-xs text-on-surface-variant">
              Showing {rows.length} of {campaigns.length}
            </p>
          </div>
          <input
            ref={searchRef}
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search campaigns…"
            aria-label="Search campaigns"
            className="px-3 py-2 bg-surface-container border border-outline-variant rounded-lg text-sm text-on-surface placeholder:text-on-surface-variant focus:outline-none focus:border-primary"
          />
          <select
            aria-label="Sort by"
            value={sortKey}
            onChange={(e) => toggleSort(e.target.value)}
            className="px-3 py-2 bg-surface-container border border-outline-variant rounded-lg text-sm text-on-surface"
          >
            {COLUMNS.map((c) => <option key={c.key} value={c.key}>Sort: {c.label}</option>)}
          </select>
          <div className="flex border border-outline-variant rounded-lg overflow-hidden" role="group" aria-label="View">
            {['table', 'cards'].map((v) => (
              <button
                key={v}
                type="button"
                onClick={() => setView(v)}
                aria-pressed={view === v}
                className={`px-3 py-2 text-sm capitalize ${view === v ? 'bg-primary/20 text-primary' : 'text-on-surface-variant hover:text-on-surface'}`}
              >
                {v}
              </button>
            ))}
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            className="p-2 text-on-surface-variant hover:text-on-surface"
          >
            <span className="material-symbols-outlined">close</span>
          </button>
        </div>

        {/* filter chips */}
        <div className="flex flex-wrap gap-2 px-4 py-3 border-b border-outline-variant">
          {FILTERS.map((f) => (
            <button
              key={f.key}
              type="button"
              onClick={() => setFilter(f.key)}
              aria-pressed={filter === f.key}
              className={`px-3 py-1 rounded-full border text-xs font-label-md transition-colors ${
                filter === f.key
                  ? 'border-primary bg-primary/15'
                  : 'border-outline-variant hover:border-primary/50'
              } ${FILTER_TONE[f.key]}`}
            >
              {f.label} · {counts[f.key] ?? 0}
            </button>
          ))}
        </div>

        {/* body */}
        <div className="flex-1 overflow-auto">
          {rows.length === 0 ? (
            <p className="p-8 text-center text-on-surface-variant">No campaigns match these filters.</p>
          ) : view === 'table' ? (
            <table className="w-full min-w-[1000px] text-sm">
              <thead className="sticky top-0 bg-surface-container-low z-10">
                <tr className="border-b border-outline-variant text-[11px] font-label-md uppercase tracking-wider text-on-surface-variant">
                  {COLUMNS.map((col) => (
                    <th
                      key={col.key}
                      scope="col"
                      aria-sort={sortKey === col.key ? (sortDir === 'asc' ? 'ascending' : 'descending') : 'none'}
                      className={`p-3 ${col.align}`}
                    >
                      <button type="button" onClick={() => toggleSort(col.key)} className="uppercase tracking-wider hover:text-on-surface">
                        {col.label}{sortKey === col.key ? (sortDir === 'asc' ? ' ▲' : ' ▼') : ''}
                      </button>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-outline-variant">
                {rows.map((c) => {
                  const cpa = cpaOf(c)
                  const spendPct = c.budget > 0 ? Math.min((c.spend / c.budget) * 100, 100) : 0
                  const idle = !hasTraffic(c)
                  return (
                    <tr key={c.campaign_id} className="hover:bg-surface-container transition-colors">
                      <td className="p-3">
                        <p className="text-on-surface">{c.campaign_name}</p>
                        <p className="text-[10px] uppercase tracking-wider text-on-surface-variant">
                          {[c.campaign_type, c.channel].filter(Boolean).join(' • ')}
                        </p>
                      </td>
                      <td className="p-3"><RiskBadge campaign={c} /></td>
                      <td className="p-3 text-right font-mono">{idle ? '—' : fmtInt(c.raw_clicks)}</td>
                      <td className="p-3 text-right font-mono text-green-500">{idle ? '—' : fmtInt(c.clean_clicks)}</td>
                      <td className="p-3 text-right font-mono">{idle ? '—' : fmtInt(c.impressions)}</td>
                      <td className="p-3 text-right font-mono text-primary">{idle ? '—' : fmtPct(c.actual_ctr)}</td>
                      <td className="p-3 text-right font-mono text-tertiary">{idle ? '—' : fmtPct(c.predicted_ctr)}</td>
                      <td className="p-3 text-right font-mono">{Number.isFinite(c.roas) ? `${c.roas}x` : '—'}</td>
                      <td className="p-3 text-right font-mono">{cpa === null ? '—' : fmtMoney(cpa)}</td>
                      <td className="p-3 text-right">
                        <p className="font-mono text-xs">{fmtMoney(c.spend)} / {fmtMoney(c.budget)}</p>
                        <div className="mt-1 h-1 w-full bg-surface-dim rounded-full overflow-hidden">
                          <div className="h-full bg-primary" style={{ width: `${spendPct}%` }} />
                        </div>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          ) : (
            <div className="p-4 grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-gutter">
              {rows.map((c) => <CampaignCard key={c.campaign_id} campaign={c} />)}
            </div>
          )}
        </div>
      </div>
    </div>,
    document.body,
  )
}

// ---------------------------------------------------------------------------
// Section on the page: a short preview + entry points to the pop-up
// ---------------------------------------------------------------------------

export default function CampaignIntelligence({ campaigns }) {
  const list = useMemo(() => campaigns ?? [], [campaigns])
  const [modal, setModal] = useState({ open: false, filter: 'all' })
  const triggerRef = useRef(null)

  const openModal = (filter = 'all') => setModal({ open: true, filter })
  const closeModal = useCallback(() => {
    setModal((m) => ({ ...m, open: false }))
    triggerRef.current?.focus()
  }, [])

  const { preview, activeCount, counts } = useMemo(() => {
    const active = list.filter(hasTraffic)
    const c = { high: 0, medium: 0, low: 0, none: 0 }
    list.forEach((x) => { c[riskOf(x)] = (c[riskOf(x)] ?? 0) + 1 })
    return {
      preview: [...active].sort((a, b) => flaggedPct(b) - flaggedPct(a)).slice(0, PREVIEW_COUNT),
      activeCount: active.length,
      counts: c,
    }
  }, [list])

  const header = (
    <div className="flex flex-wrap justify-between items-end gap-4 mb-6">
      <div>
        <h2 className="font-headline-lg text-headline-lg text-on-surface">Campaign Intelligence</h2>
        <p className="font-body-md text-on-surface-variant">
          ML-powered attribution and fraud-filtered metrics
        </p>
      </div>
      {list.length > 0 && (
        <button
          ref={triggerRef}
          type="button"
          onClick={() => openModal('all')}
          className="inline-flex items-center gap-2 px-4 py-2 border border-outline-variant rounded-lg text-sm text-on-surface hover:border-primary/60 transition-colors"
        >
          <span className="material-symbols-outlined text-base">table_view</span>
          View all {list.length} campaigns
        </button>
      )}
    </div>
  )

  if (!list.length) {
    return (
      <section>
        {header}
        <p className="text-on-surface-variant font-body-md">No campaigns found.</p>
      </section>
    )
  }

  const chips = [
    { key: 'high',   label: 'High risk',   tone: 'text-red-500' },
    { key: 'medium', label: 'Medium risk', tone: 'text-amber-500' },
    { key: 'low',    label: 'Low risk',    tone: 'text-green-500' },
    { key: 'none',   label: 'No traffic',  tone: 'text-on-surface-variant' },
  ]

  return (
    <section>
      {header}

      <div className="flex flex-wrap items-center gap-2 mb-4">
        <span className="text-xs text-on-surface-variant mr-1">
          {activeCount} with live traffic · open a group:
        </span>
        {chips.map((chip) => (
          <button
            key={chip.key}
            type="button"
            onClick={() => openModal(chip.key)}
            className={`px-3 py-1 rounded-full border border-outline-variant text-xs font-label-md hover:border-primary/60 transition-colors ${chip.tone}`}
          >
            {chip.label} · {counts[chip.key] ?? 0}
          </button>
        ))}
      </div>

      <p className="text-xs text-on-surface-variant mb-3">
        Highest flagged share first — top {preview.length} of {activeCount} campaigns with traffic
      </p>
      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-gutter">
        {preview.map((campaign) => (
          <CampaignCard key={campaign.campaign_id} campaign={campaign} />
        ))}
      </div>

      {modal.open && (
        <AllCampaignsModal campaigns={list} initialFilter={modal.filter} onClose={closeModal} />
      )}
    </section>
  )
}
