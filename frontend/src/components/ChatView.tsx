import { useState, type FormEvent } from 'react';
import { BellRing, Bot, Globe, Send, UserCheck } from 'lucide-react';
import type { ConversationDetail } from '../types';

interface Props {
  conversation: ConversationDetail | null;
  onToggleTakeover: (enabled: boolean) => Promise<void>;
  onSendHumanReply: (text: string) => Promise<void>;
  onSendReminder: () => Promise<{ sent: boolean; message: { text: string } | null }>;
}

const LANG_NAMES: Record<string, string> = {
  en: 'English',
  hi: 'Hindi (Devanagari)',
  hinglish: 'Hinglish',
  ta: 'Tamil',
};

function formatTime(iso: string | null): string {
  if (!iso) return '';
  try {
    return new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  } catch {
    return '';
  }
}

export function ChatView({ conversation, onToggleTakeover, onSendHumanReply, onSendReminder }: Props) {
  const [reply, setReply] = useState('');
  const [busy, setBusy] = useState(false);
  const [reminderNotice, setReminderNotice] = useState<string | null>(null);

  if (!conversation) {
    return (
      <section className="flex h-full min-h-0 items-center justify-center bg-slate-50 text-sm text-slate-400">
        Select an NDR conversation to inspect the thread.
      </section>
    );
  }

  const outcome = conversation.extracted_outcome || {};
  const chips: { label: string; value: string }[] = [];
  if (outcome.date) chips.push({ label: 'Date', value: String(outcome.date) });
  if (outcome.slot) chips.push({ label: 'Slot', value: String(outcome.slot) });
  if (outcome.pincode) chips.push({ label: 'Pincode', value: String(outcome.pincode) });
  if (outcome.landmark) chips.push({ label: 'Landmark', value: String(outcome.landmark) });
  if (outcome.switch_prepaid) chips.push({ label: 'Payment', value: 'Prepaid' });
  if (outcome.action === 'rto') chips.push({ label: 'Action', value: 'RTO' });
  if (outcome.address) chips.push({ label: 'Address', value: String(outcome.address).slice(0, 36) });

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    const text = reply.trim();
    if (!text || busy) return;
    setBusy(true);
    try {
      await onSendHumanReply(text);
      setReply('');
    } finally {
      setBusy(false);
    }
  };

  const handleReminder = async () => {
    setBusy(true);
    setReminderNotice(null);
    try {
      const res = await onSendReminder();
      setReminderNotice(res.sent ? 'Reminder sent (1/1 used).' : 'Reminder cap reached (max 1 allowed).');
    } catch {
      setReminderNotice('Failed to send reminder.');
    } finally {
      setBusy(false);
    }
  };

  const canSendReminder = conversation.status === 'open' && !conversation.reminder_sent && !conversation.human_takeover;

  return (
    <section className="flex h-full min-h-0 flex-col bg-white">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 px-4 py-3">
        <div>
          <div className="flex items-center gap-2">
            <h2 className="font-mono text-sm font-bold text-slate-900">{conversation.awb}</h2>
            <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-[11px] font-medium text-emerald-700">
              <Globe className="h-3 w-3" />
              {LANG_NAMES[conversation.language] ?? conversation.language}
            </span>
            <span className="rounded-full bg-slate-100 px-2 py-0.5 text-[10px] font-semibold text-slate-600">
              FSM: {conversation.state}
            </span>
          </div>
          {chips.length > 0 && (
            <div className="mt-1.5 flex flex-wrap gap-1.5">
              {chips.map((c) => (
                <span
                  key={c.label}
                  className="rounded-md border border-emerald-200 bg-emerald-50/70 px-2 py-0.5 text-[11px] text-emerald-800"
                >
                  <span className="font-semibold">{c.label}:</span> {c.value}
                </span>
              ))}
            </div>
          )}
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={handleReminder}
            title={
              conversation.reminder_sent
                ? '1-reminder cap already reached'
                : 'Send single allowed follow-up reminder'
            }
            className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs font-medium transition ${
              canSendReminder
                ? 'border-sky-200 bg-sky-50 text-sky-700 hover:bg-sky-100'
                : 'border-slate-200 bg-slate-50 text-slate-400 hover:bg-slate-100'
            }`}
          >
            <BellRing className="h-3.5 w-3.5" />
            {conversation.reminder_sent ? 'Reminder Sent (1/1)' : 'Send Reminder'}
          </button>

          <button
            type="button"
            onClick={() => onToggleTakeover(!conversation.human_takeover)}
            className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs font-semibold transition ${
              conversation.human_takeover
                ? 'border-amber-300 bg-amber-100 text-amber-900 hover:bg-amber-200'
                : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
            }`}
          >
            {conversation.human_takeover ? (
              <>
                <UserCheck className="h-3.5 w-3.5" />
                Human Takeover ON
              </>
            ) : (
              <>
                <Bot className="h-3.5 w-3.5" />
                AI Active — Take Over
              </>
            )}
          </button>
        </div>
      </div>

      {reminderNotice && (
        <div className="border-b border-sky-200 bg-sky-50 px-4 py-1.5 text-xs text-sky-800">
          {reminderNotice}
        </div>
      )}

      {/* Message thread */}
      <div className="chat-wallpaper min-h-0 flex-1 space-y-2.5 overflow-y-auto px-4 py-4">
        {conversation.messages.map((m) => {
          const isCustomer = m.role === 'customer';
          const isHuman = m.role === 'human_ops';
          return (
            <div key={m.id} className={`flex ${isCustomer ? 'justify-start' : 'justify-end'}`}>
              <div
                className={`max-w-[78%] rounded-2xl px-3.5 py-2 text-sm shadow-sm ${
                  isCustomer
                    ? 'rounded-tl-sm bg-white text-slate-900'
                    : isHuman
                    ? 'rounded-tr-sm bg-amber-100 text-amber-950 border border-amber-200'
                    : 'rounded-tr-sm bg-[#d9fdd3] text-slate-900'
                }`}
              >
                <p className="mb-0.5 text-[10px] font-semibold uppercase tracking-wide text-slate-500">
                  {isCustomer ? 'Customer' : isHuman ? 'Human Ops' : 'AI Agent'}
                </p>
                <p className="whitespace-pre-wrap leading-relaxed">{m.text}</p>
                <p className="mt-1 text-right text-[10px] text-slate-500">{formatTime(m.created_at)}</p>
              </div>
            </div>
          );
        })}
      </div>

      {/* Manual reply box */}
      <form onSubmit={handleSubmit} className="flex items-center gap-2 border-t border-slate-200 bg-slate-50 p-3">
        <input
          type="text"
          value={reply}
          onChange={(e) => setReply(e.target.value)}
          disabled={!conversation.human_takeover || busy}
          placeholder={
            conversation.human_takeover
              ? 'Type manual ops reply...'
              : 'Enable Human Takeover above to pause AI and reply manually'
          }
          className="flex-1 rounded-full border border-slate-300 bg-white px-4 py-2 text-sm focus:border-emerald-500 focus:outline-none disabled:bg-slate-100 disabled:text-slate-400"
        />
        <button
          type="submit"
          disabled={!conversation.human_takeover || !reply.trim() || busy}
          className="inline-flex h-9 w-9 items-center justify-center rounded-full bg-emerald-600 text-white transition hover:bg-emerald-700 disabled:bg-slate-300"
          title="Send manual reply"
        >
          <Send className="h-4 w-4" />
        </button>
      </form>
    </section>
  );
}
