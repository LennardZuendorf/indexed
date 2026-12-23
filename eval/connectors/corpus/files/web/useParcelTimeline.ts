import { useEffect, useState } from "react";

const POLL_INTERVAL_MS = 15_000;

export interface TimelineEvent {
  at: string;
  status: string;
  location?: string;
}

/** Load the events of one parcel and refresh them until it is delivered. */
export function useParcelTimeline(trackingNumber: string): TimelineEvent[] {
  const [events, setEvents] = useState<TimelineEvent[]>([]);

  useEffect(() => {
    let stopped = false;
    async function load() {
      const response = await fetch(`/api/v3/parcels/${trackingNumber}/events`);
      const next: TimelineEvent[] = await response.json();
      if (stopped) return;
      setEvents(next);
      if (next.at(-1)?.status !== "DELIVERED") setTimeout(load, POLL_INTERVAL_MS);
    }
    void load();
    return () => {
      stopped = true;
    };
  }, [trackingNumber]);

  return events;
}
