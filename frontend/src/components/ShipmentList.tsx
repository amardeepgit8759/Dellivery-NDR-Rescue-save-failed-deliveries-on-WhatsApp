import { Search, UserCheck } from 'lucide-react';
import type { ConversationSummary } from '../types';

interface Props {
  items: ConversationSummary[];
  selectedId: string | null;
  onSelect: (id: string) => void;
  search: string;
  onSearchChange: (v: string) => void;
  statusFilter: string;
  onStatusChange: (v: string) => void;
  reasonFilter: string;
  onReasonChange: (v: string) => void;
  langFilter: string;
  onLangChange: (v: string) => void;
}

const STATUS_BADGE: Record<string, string> = {
  open: 'bg-sky-50 text-sky-700 border-sky-200',
  resolved: 'bg-emerald-50 text-emerald-700 border-emerald-200',
  rto: 'bg-rose-50 text-rose-700 border-rose-200',
  opted_out: 'bg-slate-100 text-slate-600 border-slate-200',
  needs_human: 'bg-amber-50 text-amber-800 border-amber-200',
};

const LANG_LABEL: Record<string, string> = {
  en: 'EN',
  hi: 'हिंदी',
  hinglish: 'Hinglish',
  ta: 'தமிழ்',
};

export function ShipmentList({
  items,
  selectedId,
  onSelect,
  search,
  onSearchChange,
  statusFilter,
  onStatusChange,
  reasonFilter,
  onReasonChange,
  langFilter,
  onLangChange,
}: Props) {
  return (
    <aside className="flex h-full min-h-0 flex-col border-r border-slate-200 bg-white">
      <div className="space-y-2 border-b border-slate-200 p-3">
        <div className="relative">
          <Search className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-slate-400" />
          <input
            type="text"
            value={search}
            onChange={(e) => onSearchChange(e.target.value)}
            placeholder="Search AWB..."
            className="w-full rounded-lg border border-slate-200 bg-slate-50 py-1.5 pl-8 pr-3 text-sm focus:border-emerald-500 focus:bg-white focus:outline-none"
          />
        </div>
        <div className="grid grid-cols-3 gap-1.5">
          <select
            value={statusFilter}
            onChange={(e) => onStatusChange(e.target.value)}
            className="rounded-md border border-slate-200 bg-white px-1.5 py-1 text-[11px] text-slate-700 focus:border-emerald-500 focus:outline-none"
          >
            <option value="">All Status</option>
            <option value="open">Open</option>
            <option value="resolved">Resolved</option>
            <option value="rto">RTO</option>
            <option value="opted_out">Opted Out</option>
            <option value="needs_human">Needs Human</option>
          </select>
          <select
            value={reasonFilter}
            onChange={(e) => onReasonChange(e.target.value)}
            className="rounded-md border border-slate-200 bg-white px-1.5 py-1 text-[11px] text-slate-700 focus:border-emerald-500 focus:outline-none"
          >
            <option value="">All Reasons</option>
            <option value="CUSTOMER_NOT_REACHABLE">Not Reachable</option>
            <option value="ADDRESS_ISSUE">Address Issue</option>
            <option value="FUTURE_DELIVERY_REQUESTED">Future Date</option>
            <option value="CUSTOMER_REFUSED">Refused</option>
            <option value="COD_NOT_READY">COD Not Ready</option>
          </select>
          <select
            value={langFilter}
            onChange={(e) => onLangChange(e.target.value)}
            className="rounded-md border border-slate-200 bg-white px-1.5 py-1 text-[11px] text-slate-700 focus:border-emerald-500 focus:outline-none"
          >
            <option value="">All Lang</option>
            <option value="en">EN</option>
            <option value="hi">Hindi</option>
            <option value="hinglish">Hinglish</option>
            <option value="ta">Tamil</option>
          </select>
        </div>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto divide-y divide-slate-100">
        {items.length === 0 ? (
          <div className="p-6 text-center text-xs text-slate-400">
            No conversations match your filters.
          </div>
        ) : (
          items.map((c) => {
            const active = c.id === selectedId;
            const badge = STATUS_BADGE[c.status] ?? 'bg-slate-100 text-slate-600 border-slate-200';
            return (
              <button
                key={c.id}
                type="button"
                onClick={() => onSelect(c.id)}
                className={`w-full px-3.5 py-3 text-left transition-colors hover:bg-slate-50 ${
                  active ? 'bg-emerald-50/70 border-l-4 border-l-emerald-600' : 'border-l-4 border-l-transparent'
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-mono text-xs font-semibold text-slate-900">{c.awb}</span>
                  <span className={`rounded-full border px-2 py-0.5 text-[10px] font-medium ${badge}`}>
                    {c.status.replace('_', ' ')}
                  </span>
                </div>
                <div className="mt-1.5 flex items-center justify-between text-[11px] text-slate-500">
                  <span className="truncate">{(c.reason_code || 'UNKNOWN').replace(/_/g, ' ')}</span>
                  <div className="flex items-center gap-1.5 shrink-0">
                    {c.human_takeover && (
                      <span title="Human takeover active" className="text-amber-600">
                        <UserCheck className="h-3.5 w-3.5" />
                      </span>
                    )}
                    <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-medium text-slate-600">
                      {LANG_LABEL[c.language] ?? c.language.toUpperCase()}
                    </span>
                  </div>
                </div>
              </button>
            );
          })
        )}
      </div>
    </aside>
  );
}
