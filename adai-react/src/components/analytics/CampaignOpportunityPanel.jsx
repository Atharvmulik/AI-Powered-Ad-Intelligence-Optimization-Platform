// src/components/analytics/CampaignOpportunityPanel.jsx
// ML row (4/12 cols) — campaigns the AI suggests scaling, optimising or reducing.

const statusStyles = {
  SCALE: 'border-emerald-400/30 bg-emerald-500/10 text-emerald-300',
  OPTIMIZE: 'border-violet-400/30 bg-violet-500/10 text-violet-300',
  MONITOR: 'border-amber-400/30 bg-amber-500/10 text-amber-300',
  REDUCE: 'border-orange-400/30 bg-orange-500/10 text-orange-300',
  PAUSE: 'border-red-400/30 bg-red-500/10 text-red-300',
}

const MAX_ROWS = 5

export default function CampaignOpportunityPanel({ opportunities, loading }) {
  const rows = (opportunities ?? []).slice(0, MAX_ROWS)

  return (
    <div className="lg:col-span-4 bg-surface-container border border-outline-variant rounded-xl p-6 flex flex-col h-full">
      <div className="flex items-center gap-2 mb-5">
        <span className="material-symbols-outlined text-primary">radar</span>
        <h3 className="text-on-surface font-bold text-title-lg">Campaign Opportunity Radar</h3>
      </div>

      {rows.length === 0 ? (
        <p className="text-sm text-on-surface-variant">
          {loading ? 'Loading opportunities…' : 'No campaign recommendations yet.'}
        </p>
      ) : (
        <div className="space-y-4">
          {rows.map((row) => (
            <div key={row.campaign_id} className="p-3 rounded-lg bg-surface-container-lowest border border-outline-variant/40">
              <div className="flex items-center justify-between gap-2">
                <span className="text-sm font-semibold text-on-surface truncate">{row.campaign_name}</span>
                <span
                  className={`shrink-0 text-[10px] font-bold px-2 py-0.5 rounded border ${
                    statusStyles[row.status] ?? 'border-outline-variant text-on-surface-variant'
                  }`}
                >
                  {row.status}
                </span>
              </div>
              <p className="text-xs text-on-surface-variant mt-1">{row.reason}</p>
              <p className="text-xs text-primary mt-1">
                {row.recommended_action} · {row.priority} priority
              </p>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
