import { useState } from 'react';
import { ChevronDown, ChevronRight, ShieldAlert } from 'lucide-react';
import type { TimelineEventRow } from '../types';

interface Props {
  events: TimelineEventRow[];
  awb: string | null;
}

const EVENT_DOT: Record<string, string> = {
  ndr_received: 'bg-sky-500',
  message_sent: 'bg-emerald-500',
  message_received: 'bg-slate-500',
  pii_masked: 'bg-purple-500',
  opt_out: 'bg-rose-600',
  reminder_sent: 'bg-cyan-500',
  tms_write_attempted: 'bg-amber-500',
  tms_write_succeeded: 'bg-emerald-600',
  tms_write_failed: 'bg-rose-600',
  human_takeover: 'bg-amber-600',
  safety_promise_blocked: 'bg-red-500',
};

function formatTime(iso: string | null): string {
  if (!iso) return '';
  try {
    return new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  } catch {
    return '';
  }
}

export function TimelinePanel({ events, awb }: Props) {
  const [expanded, setExpanded] = useState<Record<number, boolean>>({});

  const toggle = (id: number) => {
    setExpanded((prev) => ({ ...prev, [id]: !prev[id] }));
  };

  return (
    <aside className="flex h-full min-h-0 flex-col border-l border-slate-200 bg-white">
      <div className="flex items-center justify-between border-b border-slate-200 px-3.5 py-3">
        <div>
          <h3 className="text-xs font-bold uppercase tracking-wide text-slate-700">Audit Timeline</h3>
          <p className="font-mono text-[11px] text-slate-400">{awb ?? 'Append-only log'}</p>
        </div>
        <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[10px] font-semibold text-slate-600">
          {events.length} events
        </span>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto p-3.5">
        {events.length === 0 ? (
          <div className="flex flex-col items-center justify-center py-10 text-center text-xs text-slate-400">
            <ShieldAlert className="mb-2 h-5 w-5 text-slate-300" />
            No timeline events yet.
          </div>
        ) : (
          <ol className="relative space-y-3 border-l border-slate-200 pl-4">
            {events.map((ev) => {
              const isOpen = !!expanded[ev.id];
              const dot = EVENT_DOT[ev.event_type] ?? 'bg-slate-400';
              return (
                <li key={ev.id} className="relative">
                  <span
                    className={`absolute -left-[21px] top-1.5 h-2.5 w-2.5 rounded-full ring-4 ring-white ${dot}`}
                  />
                  <button
                    type="button"
                    onClick={() => toggle(ev.id)}
                    className="w-full rounded-lg border border-slate-200/80 bg-slate-50/70 px-2.5 py-1.5 text-left hover:bg-slate-100"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="inline-flex items-center gap-1 font-mono text-[11px] font-semibold text-slate-800">
                        {isOpen ? (
                          <ChevronDown className="h-3 w-3 text-slate-400" />
                        ) : (
                          <ChevronRight className="h-3 w-3 text-slate-400" />
                        )}
                        {ev.event_type}
                      </span>
                      <span className="text-[10px] text-slate-400 tabular-nums">{formatTime(ev.created_at)}</span>
                    </div>
                  </button>
                  {isOpen && (
                    <pre className="mt-1 overflow-x-auto rounded-lg bg-slate-900 p-2 text-[10px] leading-relaxed text-emerald-200">
                      {JSON.stringify(ev.payload, null, 2)}
                    </pre>
                  )}
                </li>
              );
            })}
          </ol>
        )}
      </div>
    </aside>
  );
}
