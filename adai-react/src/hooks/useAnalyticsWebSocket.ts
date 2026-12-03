// src/hooks/useAnalyticsWebSocket.ts
//
// One WebSocket for the whole Analytics page. The backend pushes a full snapshot of every
// section on /ws/analytics/live; this hook only owns the connection (connect, reconnect,
// cleanup) and hands each parsed snapshot to the caller.

import { useEffect, useRef, useState } from 'react';
import { AnalyticsLiveSnapshot, AnalyticsRange } from '@/types/analytics';

const RECONNECT_DELAY_MS = 3000;
const SNAPSHOT_ROUTE = '/ws/analytics/live';

export function useAnalyticsWebSocket(
  onSnapshot: (snapshot: AnalyticsLiveSnapshot) => void,
  range?: AnalyticsRange | null,
): boolean {
  const [isConnected, setIsConnected] = useState(false);

  // Keep the latest callback in a ref so a new function identity never tears the socket down.
  const onSnapshotRef = useRef(onSnapshot);
  useEffect(() => {
    onSnapshotRef.current = onSnapshot;
  }, [onSnapshot]);

  const rangeStart = range?.start;
  const rangeEnd = range?.end;

  useEffect(() => {
    let disposed = false;
    let socket: WebSocket | null = null;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;

    const connect = () => {
      if (disposed) return;

      const query = rangeStart && rangeEnd ? `?start=${encodeURIComponent(rangeStart)}&end=${encodeURIComponent(rangeEnd)}` : '';
      const url = `${import.meta.env.VITE_WS_URL ?? 'ws://localhost:8000'}${SNAPSHOT_ROUTE}${query}`;
      const ws = new WebSocket(url);
      socket = ws;

      ws.onopen = () => {
        if (!disposed) setIsConnected(true);
      };

      ws.onmessage = (event: MessageEvent) => {
        // A frame from a socket that was replaced by a new period must not overwrite fresher data.
        if (disposed) return;
        try {
          onSnapshotRef.current(JSON.parse(event.data) as AnalyticsLiveSnapshot);
        } catch {
          // malformed frame — ignore
        }
      };

      ws.onerror = () => {
        if (ws.readyState !== WebSocket.CLOSING && ws.readyState !== WebSocket.CLOSED) {
          ws.close();
        }
      };

      ws.onclose = (event: CloseEvent) => {
        if (socket === ws) socket = null;
        if (disposed) return;
        setIsConnected(false);
        const isNormalClose = event.code === 1000 || event.code === 1001;
        if (!isNormalClose && reconnectTimer === null) {
          reconnectTimer = setTimeout(() => {
            reconnectTimer = null;
            connect();
          }, RECONNECT_DELAY_MS);
        }
      };
    };

    connect();

    return () => {
      disposed = true;
      if (reconnectTimer !== null) clearTimeout(reconnectTimer);
      socket?.close();
    };
  }, [rangeStart, rangeEnd]); // a new period opens a new socket, so the server re-filters

  return isConnected;
}