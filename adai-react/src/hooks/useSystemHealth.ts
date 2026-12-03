// ============================================================
// src/hooks/useSystemHealth.ts
// ============================================================

import { useState, useEffect, useCallback } from 'react'
import {
  getServiceCards,
  getNFRBadges,
  getLatencyTrend,
  getKafkaThroughput,
  getAuditLog,
  deriveOverallStatus,
} from '@/services/systemHealthService'
import type {
  ServiceHealthResponse,
  NFRBadgeResponse,
  LatencyTrendResponse,
  KafkaThroughputResponse,
  AuditLogEntry,
  OverallStatus,
} from '@/services/systemHealthService'

// ---------------------------------------------------------------------------
// State shape
// ---------------------------------------------------------------------------

export interface SystemHealthState {
  services:        ServiceHealthResponse[]
  nfrBadges:       NFRBadgeResponse | null
  latencyTrend:    LatencyTrendResponse[]
  kafkaThroughput: KafkaThroughputResponse | null
  auditLog:        AuditLogEntry[]
  overallStatus:   OverallStatus
  loading:         boolean
  error:           string | null
  stale:           boolean   // true when the most recent background refresh failed
}

const INITIAL_STATE: SystemHealthState = {
  services:        [],
  nfrBadges:       null,
  latencyTrend:    [],
  kafkaThroughput: null,
  auditLog:        [],
  overallStatus:   'unknown',
  loading:         true,
  error:           null,
  stale:           false,
}

// How often each part is refreshed in the background (live CPU, memory and
// events/sec arrive over the WebSocket instead).
const POLL_MS = {
  services:   15_000,
  badges:     15_000,
  throughput: 15_000,
  trend:      60_000,
  audit:      10_000,
} as const

// ---------------------------------------------------------------------------
// Hook
// ---------------------------------------------------------------------------

export function useSystemHealth() {
  const [state, setState] = useState<SystemHealthState>(INITIAL_STATE)

  // First load and manual retry: shows the page-level loading state.
  const fetchAll = useCallback(async () => {
    setState((prev: SystemHealthState) => ({ ...prev, loading: true, error: null }))

    try {
      const [
        services,
        nfrBadges,
        latencyTrend,
        kafkaThroughput,
        auditLog,
      ] = await Promise.all([
        getServiceCards(),
        getNFRBadges(),
        getLatencyTrend(),
        getKafkaThroughput(),
        getAuditLog(50),
      ])

      setState({
        services:        services        ?? [],
        nfrBadges:       nfrBadges       ?? null,
        latencyTrend:    latencyTrend    ?? [],
        kafkaThroughput: kafkaThroughput ?? null,
        auditLog:        auditLog        ?? [],
        overallStatus:   deriveOverallStatus(services ?? []),
        loading:         false,
        error:           null,
        stale:           false,
      })
    } catch (err) {
      setState((prev: SystemHealthState) => ({
        ...prev,
        loading: false,
        error: err instanceof Error ? err.message : 'Failed to load system health data',
      }))
    }
  }, [])

  // Background refresh: never shows the loading screen.  If it fails the old
  // values stay on screen and `stale` turns true so the header can say so.
  const poll = useCallback(
    <T,>(load: () => Promise<T>, apply: (data: T) => Partial<SystemHealthState>) =>
      async () => {
        try {
          const data = await load()
          setState((prev: SystemHealthState) => ({ ...prev, ...apply(data), stale: false }))
        } catch {
          setState((prev: SystemHealthState) => ({ ...prev, stale: true }))
        }
      },
    [],
  )

  useEffect(() => {
    fetchAll()
  }, [fetchAll])

  useEffect(() => {
    const jobs: Array<[() => Promise<void>, number]> = [
      [
        poll(getServiceCards, (services) => ({
          services: services ?? [],
          overallStatus: deriveOverallStatus(services ?? []),
        })),
        POLL_MS.services,
      ],
      [poll(getNFRBadges, (nfrBadges) => ({ nfrBadges: nfrBadges ?? null })), POLL_MS.badges],
      [poll(getKafkaThroughput, (kafkaThroughput) => ({ kafkaThroughput: kafkaThroughput ?? null })), POLL_MS.throughput],
      [poll(getLatencyTrend, (latencyTrend) => ({ latencyTrend: latencyTrend ?? [] })), POLL_MS.trend],
      [poll(() => getAuditLog(50), (auditLog) => ({ auditLog: auditLog ?? [] })), POLL_MS.audit],
    ]
    const timers = jobs.map(([run, ms]) => window.setInterval(run, ms))
    return () => timers.forEach((id) => window.clearInterval(id))
  }, [poll])

  return { ...state, refreshSystemHealth: fetchAll }
}