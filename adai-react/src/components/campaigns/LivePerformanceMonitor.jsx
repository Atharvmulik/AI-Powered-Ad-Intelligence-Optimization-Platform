// src/components/campaigns/LivePerformanceMonitor.jsx

import { useState, useEffect, useCallback, useRef } from 'react'
import {
  LineChart, Line, XAxis, YAxis, CartesianGrid,
  Tooltip, ResponsiveContainer, Legend
} from 'recharts'
import CampaignChartTooltip from './CampaignChartTooltip'
import { useCampaignsWebSocket } from '@/hooks/useCampaignsWebSocket'

const TIME_FORMAT = { hour: '2-digit', minute: '2-digit', second: '2-digit' }
const HISTORY_LENGTH = 12
const LATENCY_TARGET_MS = 100

// The backend labels chart buckets "HH:MM:SS" in UTC; show them in the viewer's local time.
function utcClockToLocal(clock) {
  const parts = String(clock ?? '').split(':').map(Number)
  if (parts.length < 2 || parts.some((n) => !Number.isFinite(n))) return String(clock ?? '')
  const d = new Date()
  d.setUTCHours(parts[0], parts[1], parts[2] ?? 0, 0)
  if (d.getTime() > Date.now() + 3600 * 1000) d.setUTCDate(d.getUTCDate() - 1) // bucket from before UTC midnight
  return d.toLocaleTimeString('en-US', TIME_FORMAT)
}

// Last 5 real values of a counter, scaled to bar heights (10-100%).
function toSparkline(values) {
  const last = values.slice(-5)
  if (last.length === 0) return [10, 10, 10, 10, 10]
  const padded = [...Array(5 - last.length).fill(last[0]), ...last]
  const min = Math.min(...padded)
  const max = Math.max(...padded)
  if (max === min) return padded.map(() => 50)
  return padded.map((v) => 10 + ((v - min) / (max - min)) * 90)
}

function SparkBar({ sparkline, colorClass }) {
  return (
    <div className="flex gap-[2px] items-end h-6">
      {sparkline.map((height, i) => (
        <div
          key={i}
          className={`w-1 ${colorClass} rounded-sm`}
          style={{ height: `${height}%` }}
        />
      ))}
    </div>
  )
}

function LiveCounterCard({ label, value, subtext, borderColor, textColor, sparkline, sparkColorClass }) {
  return (
    <div className={`p-3 bg-surface-container rounded-lg border-l-4 ${borderColor}`}>
      <div className="flex justify-between items-start mb-2">
        <p className="text-xs font-label-md text-on-surface-variant uppercase tracking-wider">{label}</p>
        <SparkBar sparkline={sparkline} colorClass={sparkColorClass} />
      </div>
      <p className={`text-2xl font-bold ${textColor}`}>{value}</p>
      <p className="text-[10px] text-on-surface-variant mt-1">{subtext}</p>
    </div>
  )
}

export default function LivePerformanceMonitor({ livePerformance }) {
  const [ctrData, setCtrData] = useState([])
  const [liveCounters, setLiveCounters] = useState({
    eventsPerSec: 0,
    activeUsers: 0,
    fraudBlockedToday: 0,
    avgLatency: 0,
    p95Latency: null,
  })
  const [history, setHistory] = useState({ events: [], users: [], fraud: [], latency: [] })
  const initializedRef = useRef(false)

  // Seed chart + counters from the REST response (once)
  useEffect(() => {
    if (!livePerformance) return

    if (!initializedRef.current) {
      initializedRef.current = true

      let points = []
      if (Array.isArray(livePerformance.chart_data)) {
        points = livePerformance.chart_data.map((d) => ({
          time: utcClockToLocal(d.time),
          ctr: d.ctr ?? null,
          predictedCtr: d.predicted_ctr ?? null,
          fraudRate: d.fraud_rate ?? null,
          events: d.events ?? 0,
        }))
      } else if (Array.isArray(livePerformance.timestamps)) {
        // legacy arrays
        const ctrHistory = livePerformance.ctr_history ?? []
        const fraudHistory = livePerformance.fraud_rate_history ?? []
        points = livePerformance.timestamps.map((ts, i) => ({
          time: new Date(ts).toLocaleTimeString('en-US', TIME_FORMAT),
          ctr: ctrHistory[i] ?? null,
          predictedCtr: null,
          fraudRate: fraudHistory[i] ?? null,
          events: livePerformance.events_per_second ?? 0,
        }))
      }

      setCtrData(points)
      setLiveCounters((prev) => ({
        ...prev,
        eventsPerSec: livePerformance.events_per_second ?? 0,
        activeUsers: livePerformance.active_users ?? 0,
        fraudBlockedToday: livePerformance.fraud_blocked_today ?? 0,
        avgLatency: livePerformance.avg_latency_ms ?? 0,
      }))
    } else {
      setLiveCounters((prev) => ({
        ...prev,
        eventsPerSec: livePerformance.events_per_second ?? prev.eventsPerSec,
        activeUsers: livePerformance.active_users ?? prev.activeUsers,
        fraudBlockedToday: livePerformance.fraud_blocked_today ?? prev.fraudBlockedToday,
        avgLatency: livePerformance.avg_latency_ms ?? prev.avgLatency,
      }))
    }

    setHistory((prev) => ({
      ...prev,
      events: [...prev.events, livePerformance.events_per_second ?? 0].slice(-HISTORY_LENGTH),
      users: [...prev.users, livePerformance.active_users ?? 0].slice(-HISTORY_LENGTH),
      fraud: [...prev.fraud, livePerformance.fraud_blocked_today ?? 0].slice(-HISTORY_LENGTH),
      latency: [...prev.latency, livePerformance.avg_latency_ms ?? 0].slice(-HISTORY_LENGTH),
    }))
  }, [livePerformance])

  // WebSocket updates: counters + a real CTR / predicted CTR / fraud-rate point
  const handleWsMessage = useCallback((payload) => {
    setLiveCounters({
      eventsPerSec: payload.events_per_second,
      activeUsers: payload.active_users,
      fraudBlockedToday: payload.fraud_blocked_today,
      avgLatency: payload.avg_latency_ms,
      p95Latency: payload.p95_latency_ms ?? null,
    })

    const newPoint = {
      time: new Date(payload.timestamp).toLocaleTimeString('en-US', TIME_FORMAT),
      // Older backends do not send these; null makes Recharts skip the point
      ctr: Number.isFinite(payload.ctr) ? payload.ctr : null,
      predictedCtr: Number.isFinite(payload.predicted_ctr) ? payload.predicted_ctr : null,
      fraudRate: Number.isFinite(payload.fraud_rate) ? payload.fraud_rate : null,
      events: payload.events_per_second,
    }

    setCtrData((prev) => [...prev.slice(-19), newPoint])

    setHistory((prev) => ({
      events: [...prev.events, payload.events_per_second].slice(-HISTORY_LENGTH),
      users: [...prev.users, payload.active_users].slice(-HISTORY_LENGTH),
      fraud: [...prev.fraud, payload.fraud_blocked_today].slice(-HISTORY_LENGTH),
      latency: [...prev.latency, payload.avg_latency_ms].slice(-HISTORY_LENGTH),
    }))
  }, [])

  useCampaignsWebSocket({ onMessage: handleWsMessage })

  const p95 = liveCounters.p95Latency
  const latencySubtext = Number.isFinite(p95)
    ? `p95 ${Math.round(p95)}ms · target < ${LATENCY_TARGET_MS}ms`
    : `Mean inference latency · target < ${LATENCY_TARGET_MS}ms`

  return (
    <section>
      <div className="flex justify-between items-end mb-6">
        <div>
          <h2 className="font-headline-lg text-headline-lg text-on-surface">Live Performance Monitor</h2>
          <p className="font-body-md text-on-surface-variant">
            Real-time metrics from the ML pipeline (refreshed every few seconds)
          </p>
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-gutter">
        {/* Chart Panel */}
        <div className="lg:col-span-2 bg-surface-container-low border border-outline-variant rounded-xl p-6">
          <div className="flex justify-between items-center mb-4">
            <div>
              <h3 className="font-title-lg text-title-lg">Click-Through Rate vs Fraud Rate — Live</h3>
              <p className="text-xs text-on-surface-variant mt-1">
                CTR model: XGBoost | Fraud: Isolation Forest + XGBoost ensemble
              </p>
            </div>
            <div className="flex items-center gap-2">
              <span className="w-2 h-2 bg-green-500 rounded-full animate-pulse" />
              <span className="text-xs font-bold text-green-500">LIVE</span>
            </div>
          </div>
          <ResponsiveContainer width="100%" height={220}>
            <LineChart data={ctrData}>
              <CartesianGrid strokeDasharray="3 3" stroke="#1a1a24" />
              <XAxis dataKey="time" stroke="#6b7280" fontSize={10} tickLine={false} />
              <YAxis stroke="#6b7280" fontSize={10} tickLine={false} unit="%" />
              <Tooltip content={<CampaignChartTooltip />} />
              <Legend />
              <Line type="monotone" dataKey="ctr" stroke="#6366f1" strokeWidth={2} dot={false} name="Observed CTR" unit="%" connectNulls />
              <Line type="monotone" dataKey="predictedCtr" stroke="#22c55e" strokeWidth={2} strokeDasharray="5 4" dot={false} name="Predicted CTR" unit="%" connectNulls />
              <Line type="monotone" dataKey="fraudRate" stroke="#ef4444" strokeWidth={2} dot={false} name="Fraud Rate" unit="%" connectNulls />
            </LineChart>
          </ResponsiveContainer>
        </div>

        {/* Live Counter Cards */}
        <div className="bg-surface-container-low border border-outline-variant rounded-xl p-6 space-y-3">
          <LiveCounterCard
            label="Events / Second"
            value={Number(liveCounters.eventsPerSec ?? 0).toFixed(1)}
            subtext="Click events, last minute"
            borderColor="border-primary"
            textColor="text-primary"
            sparkline={toSparkline(history.events)}
            sparkColorClass="bg-primary/60"
          />
          <LiveCounterCard
            label="Fraud Blocked (24h)"
            value={Math.round(liveCounters.fraudBlockedToday).toLocaleString()}
            subtext="Events scored >= 0.8, last 24 hours"
            borderColor="border-error"
            textColor="text-error"
            sparkline={toSparkline(history.fraud)}
            sparkColorClass="bg-error/60"
          />
          <LiveCounterCard
            label="Inference Latency"
            value={`${Math.round(liveCounters.avgLatency)}ms`}
            subtext={latencySubtext}
            borderColor="border-tertiary"
            textColor="text-tertiary"
            sparkline={toSparkline(history.latency)}
            sparkColorClass="bg-tertiary/60"
          />
        </div>
      </div>
    </section>
  )
}
