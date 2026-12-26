import { Activity, CheckCircle2, Clock, PackageX, ShieldCheck } from 'lucide-react';
import type { Metrics } from '../types';

interface Props {
  metrics: Metrics | null;
}

function formatTtr(sec: number): string {
  if (!sec || sec <= 0) return '—';
  if (sec < 60) return `${Math.round(sec)}s`;
  const mins = sec / 60;
  if (mins < 60) return `${mins.toFixed(1)}m`;
  return `${(mins / 60).toFixed(1)}h`;
}

export function MetricsBar({ metrics }: Props) {
  const m = metrics ?? {
    total_contacted: 0,
    resolved: 0,
    rescued: 0,
    rescued_pct: 0,
    rto_confirmed: 0,
    opted_out: 0,
    needs_human: 0,
    avg_ttr_sec: 0,
  };

  const cards = [
    {
      label: 'Contacted',
      value: String(m.total_contacted),
      sub: m.needs_human > 0 ? `${m.needs_human} need human` : 'Active queue',
      icon: Activity,
      tone: 'text-slate-700 bg-slate-100',
    },
    {
      label: 'Resolved',
      value: String(m.resolved),
      sub: m.opted_out > 0 ? `${m.opted_out} opted out` : 'Terminal outcomes',
      icon: CheckCircle2,
      tone: 'text-blue-700 bg-blue-50',
    },
    {
      label: 'Rescued %',
      value: `${m.rescued_pct.toFixed(1)}%`,
      sub: `${m.rescued} saved from RTO`,
      icon: ShieldCheck,
      tone: 'text-emerald-700 bg-emerald-50',
    },
    {
      label: 'Avg TTR',
      value: formatTtr(m.avg_ttr_sec),
      sub: 'Time to resolve',
      icon: Clock,
      tone: 'text-amber-700 bg-amber-50',
    },
    {
      label: 'RTO Confirmed',
      value: String(m.rto_confirmed),
      sub: 'Return to origin',
      icon: PackageX,
      tone: 'text-rose-700 bg-rose-50',
    },
  ];

  return (
    <div className="grid grid-cols-2 gap-3 px-4 py-3 md:grid-cols-5 bg-white border-b border-slate-200">
      {cards.map((c) => {
        const Icon = c.icon;
        return (
          <div
            key={c.label}
            className="flex items-center justify-between rounded-xl border border-slate-200/80 bg-white px-3.5 py-2.5 shadow-sm"
          >
            <div>
              <p className="text-[11px] font-medium uppercase tracking-wide text-slate-500">{c.label}</p>
              <p className="mt-0.5 text-xl font-bold text-slate-900 tabular-nums">{c.value}</p>
              <p className="text-[11px] text-slate-400">{c.sub}</p>
            </div>
            <div className={`rounded-lg p-2 ${c.tone}`}>
              <Icon className="h-4 w-4" />
            </div>
          </div>
        );
      })}
    </div>
  );
}
