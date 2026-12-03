// src/components/analytics/RecommendationPerformancePanel.jsx
// ML row (6/12 cols) — what the recommender has been serving and how concentrated it is.

export default function RecommendationPerformancePanel({ recommendationPerformance, loading }) {
  const data = recommendationPerformance
  const hasData = data && data.total > 0
  const maxShare = hasData ? Math.max(...data.top_ads.map((ad) => ad.share), 1) : 1

  return (
    <div className="col-span-12 lg:col-span-6 bg-surface-container-low border border-outline-variant rounded-xl p-6 flex flex-col">
      <div className="flex items-center gap-2 mb-5">
        <span className="material-symbols-outlined text-primary">recommend</span>
        <div>
          <h3 className="text-on-surface font-bold text-title-lg">Recommendation Performance</h3>
          <p className="text-xs text-on-surface-variant">
            {data ? `Last ${data.window_hours}h · ${data.total.toLocaleString()} recommendations` : 'Last 24h'}
          </p>
        </div>
      </div>

      {loading && !data ? (
        <p className="text-sm text-on-surface-variant">Loading recommendations…</p>
      ) : !hasData ? (
        <p className="text-sm text-on-surface-variant">No recommendations in the last 24 hours.</p>
      ) : (
        <>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mb-5">
            {[
              ['Avg score', data.avg_score === null ? '—' : data.avg_score.toFixed(3)],
              ['Distinct ads', data.distinct_ads],
              ['Categories', data.distinct_categories],
              ['Top-ad share', `${data.top_ad_share.toFixed(1)}%`],
            ].map(([label, value]) => (
              <div key={label} className="p-3 rounded-lg bg-surface-container-lowest border border-outline-variant/40">
                <p className="text-[10px] uppercase tracking-wider text-on-surface-variant">{label}</p>
                <p className="text-xl font-bold mt-1 text-on-surface">{value}</p>
              </div>
            ))}
          </div>

          <p className="text-[10px] uppercase tracking-wider text-on-surface-variant mb-2">Most recommended ads</p>
          <div className="space-y-3">
            {data.top_ads.map((ad) => (
              <div key={ad.ad_id}>
                <div className="flex justify-between text-sm">
                  <span className="text-on-surface">
                    {ad.ad_id}
                    {ad.category && <span className="text-on-surface-variant"> · {ad.category}</span>}
                  </span>
                  <span className="font-mono text-on-surface-variant">
                    {ad.count} · {ad.share.toFixed(1)}% · score {ad.avg_score.toFixed(2)}
                  </span>
                </div>
                <div className="h-1.5 mt-1 rounded bg-surface-container-highest">
                  <div className="h-full rounded bg-[#c0c1ff]" style={{ width: `${(ad.share / maxShare) * 100}%` }} />
                </div>
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  )
}
