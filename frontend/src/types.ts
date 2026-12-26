export type ConvStatus = 'open' | 'resolved' | 'rto' | 'opted_out' | 'needs_human';

export interface Metrics {
  total_contacted: number;
  resolved: number;
  rescued: number;
  rescued_pct: number;
  rto_confirmed: number;
  opted_out: number;
  needs_human: number;
  avg_ttr_sec: number;
}

export interface ExtractedOutcome {
  slot?: string;
  date?: string;
  address?: string;
  pincode?: string;
  landmark?: string;
  city?: string;
  switch_prepaid?: boolean;
  action?: string;
  [key: string]: unknown;
}

export interface ConversationSummary {
  id: string;
  awb: string;
  state: string;
  status: ConvStatus | string;
  language: string;
  reason_code: string | null;
  human_takeover: boolean;
  reminder_sent: boolean;
  extracted_outcome: ExtractedOutcome;
  created_at: string | null;
  updated_at: string | null;
}

export interface ChatMessage {
  id: number;
  role: 'customer' | 'agent' | 'human_ops' | 'system' | string;
  text: string;
  masked_text: string | null;
  meta: Record<string, unknown> | null;
  created_at: string | null;
}

export interface TimelineEventRow {
  id: number;
  awb: string;
  event_type: string;
  payload: Record<string, unknown>;
  created_at: string | null;
}

export interface ConversationDetail extends ConversationSummary {
  pending_action: Record<string, unknown> | null;
  messages: ChatMessage[];
  timeline_events: TimelineEventRow[];
}
