import { useEffect, useRef, useState } from "react";
import { apiUrl } from "./config";

export interface LiveEventItem {
  id: string;
  type: string;
  timestamp: string;
  data: Record<string, unknown>;
}

export function useRealtimeEvents(enabled: boolean, onSignal: (ev: LiveEventItem) => void) {
  const [connected, setConnected] = useState(false);
  const [events, setEvents] = useState<LiveEventItem[]>([]);
  const cbRef = useRef(onSignal);
  cbRef.current = onSignal;

  useEffect(() => {
    if (!enabled) {
      setConnected(false);
      return;
    }
    let closed = false;
    let es: EventSource | null = null;
    try {
      es = new EventSource(apiUrl("/api/events/live"), { withCredentials: true });
      es.onopen = () => {
        if (!closed) setConnected(true);
      };
      es.onerror = () => {
        if (!closed) setConnected(false);
      };
      es.onmessage = (msg) => {
        if (closed || !msg.data) return;
        try {
          const parsed = JSON.parse(msg.data) as { type?: string; data?: Record<string, unknown> };
          const item: LiveEventItem = {
            id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
            type: parsed.type || "event",
            timestamp: new Date().toISOString(),
            data: parsed.data || {},
          };
          setEvents((prev) => [item, ...prev].slice(0, 60));
          cbRef.current(item);
        } catch {
          // ignore heartbeat / non-JSON chunks
        }
      };
    } catch {
      setConnected(false);
    }
    return () => {
      closed = true;
      es?.close();
    };
  }, [enabled]);

  return { connected, events };
}
