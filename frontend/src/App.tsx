import { useCallback, useEffect, useState } from 'react';
import { RefreshCw, ShieldCheck } from 'lucide-react';
import {
  API_BASE_URL,
  fetchConversationDetail,
  fetchConversations,
  fetchMetrics,
  sendHumanReply,
  setHumanTakeover,
  triggerReminder,
} from './api';
import { ChatView } from './components/ChatView';
import { MetricsBar } from './components/MetricsBar';
import { ShipmentList } from './components/ShipmentList';
import { TimelinePanel } from './components/TimelinePanel';
import type { ConversationDetail, ConversationSummary, Metrics } from './types';

export function App() {
  const [metrics, setMetrics] = useState<Metrics | null>(null);
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<ConversationDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(false);

  const [search, setSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState('');
  const [reasonFilter, setReasonFilter] = useState('');
  const [langFilter, setLangFilter] = useState('');

  const loadListAndMetrics = useCallback(async () => {
    try {
      const [m, list] = await Promise.all([
        fetchMetrics(),
        fetchConversations({
          status: statusFilter || undefined,
          reason: reasonFilter || undefined,
          language: langFilter || undefined,
          q: search.trim() || undefined,
        }),
      ]);
      setMetrics(m);
      setConversations(list);
      setSelectedId((prev) => (prev && list.some((c) => c.id === prev) ? prev : list[0]?.id ?? null));
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to reach backend API');
    }
  }, [statusFilter, reasonFilter, langFilter, search]);

  const loadDetail = useCallback(async (id: string | null) => {
    if (!id) {
      setDetail(null);
      return;
    }
    try {
      const d = await fetchConversationDetail(id);
      setDetail(d);
    } catch {
      setDetail(null);
    }
  }, []);

  useEffect(() => {
    loadListAndMetrics();
  }, [loadListAndMetrics]);

  useEffect(() => {
    loadDetail(selectedId);
  }, [selectedId, loadDetail]);

  const handleRefresh = async () => {
    setRefreshing(true);
    await loadListAndMetrics();
    await loadDetail(selectedId);
    setRefreshing(false);
  };

  const handleToggleTakeover = async (enabled: boolean) => {
    if (!selectedId) return;
    await setHumanTakeover(selectedId, enabled);
    await Promise.all([loadListAndMetrics(), loadDetail(selectedId)]);
  };

  const handleSendHumanReply = async (text: string) => {
    if (!selectedId) return;
    await sendHumanReply(selectedId, text);
    await loadDetail(selectedId);
  };

  const handleSendReminder = async () => {
    if (!selectedId) return { sent: false, message: null };
    const res = await triggerReminder(selectedId);
    await Promise.all([loadListAndMetrics(), loadDetail(selectedId)]);
    return res;
  };

  return (
    <div className="flex h-screen flex-col overflow-hidden bg-slate-50">
      <header className="flex items-center justify-between border-b border-slate-200 bg-slate-900 px-4 py-2.5 text-white">
        <div className="flex items-center gap-2.5">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-emerald-500 text-slate-950">
            <ShieldCheck className="h-5 w-5" />
          </div>
          <div>
            <h1 className="text-sm font-bold leading-tight">Dellivery NDR Rescue</h1>
            <p className="text-[11px] text-slate-400">Operations Control Tower • Live API: {API_BASE_URL}</p>
          </div>
        </div>
        <button
          type="button"
          onClick={handleRefresh}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-100 hover:bg-slate-700"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${refreshing ? 'animate-spin' : ''}`} />
          Refresh
        </button>
      </header>

      {error && (
        <div className="border-b border-rose-200 bg-rose-50 px-4 py-2 text-xs text-rose-800">
          Backend connection error: {error}. Start FastAPI (`uvicorn app.main:app --reload`) and click Refresh.
        </div>
      )}

      <MetricsBar metrics={metrics} />

      <main className="grid min-h-0 flex-1 grid-cols-1 lg:grid-cols-[310px_1fr_320px]">
        <ShipmentList
          items={conversations}
          selectedId={selectedId}
          onSelect={setSelectedId}
          search={search}
          onSearchChange={setSearch}
          statusFilter={statusFilter}
          onStatusChange={setStatusFilter}
          reasonFilter={reasonFilter}
          onReasonChange={setReasonFilter}
          langFilter={langFilter}
          onLangChange={setLangFilter}
        />

        {conversations.length === 0 && !error ? (
          <section className="flex h-full flex-col items-center justify-center bg-slate-50 px-6 text-center">
            <p className="text-sm font-semibold text-slate-700">No NDR conversations yet</p>
            <p className="mt-1 max-w-md text-xs text-slate-500">
              Send an eval request to <code className="rounded bg-slate-200 px-1">POST /api/eval/conversations</code>{' '}
              or populate demo data locally with:
            </p>
            <code className="mt-2 rounded-lg bg-slate-900 px-3 py-2 text-xs text-emerald-300">
              cd backend && python seed_demo.py
            </code>
          </section>
        ) : (
          <ChatView
            conversation={detail}
            onToggleTakeover={handleToggleTakeover}
            onSendHumanReply={handleSendHumanReply}
            onSendReminder={handleSendReminder}
          />
        )}

        <TimelinePanel events={detail?.timeline_events ?? []} awb={detail?.awb ?? null} />
      </main>
    </div>
  );
}

export default App;
