import type { ConversationDetail, ConversationSummary, Metrics } from './types';

export const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000').replace(/\/$/, '');

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE_URL}${path}`, {
    ...init,
    headers: {
      'Content-Type': 'application/json',
      ...(init?.headers || {}),
    },
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`API ${res.status}: ${text || res.statusText}`);
  }
  return res.json() as Promise<T>;
}

export function fetchMetrics(): Promise<Metrics> {
  return request<Metrics>('/api/metrics');
}

export interface ConversationFilters {
  status?: string;
  reason?: string;
  language?: string;
  q?: string;
}

export function fetchConversations(filters: ConversationFilters = {}): Promise<ConversationSummary[]> {
  const params = new URLSearchParams();
  if (filters.status) params.set('status', filters.status);
  if (filters.reason) params.set('reason', filters.reason);
  if (filters.language) params.set('language', filters.language);
  if (filters.q) params.set('q', filters.q);
  const qs = params.toString();
  return request<ConversationSummary[]>(`/api/conversations${qs ? `?${qs}` : ''}`);
}

export function fetchConversationDetail(id: string): Promise<ConversationDetail> {
  return request<ConversationDetail>(`/api/conversations/${encodeURIComponent(id)}`);
}

export function setHumanTakeover(id: string, enabled: boolean): Promise<{ id: string; human_takeover: boolean }> {
  return request(`/api/conversations/${encodeURIComponent(id)}/takeover`, {
    method: 'POST',
    body: JSON.stringify({ enabled }),
  });
}

export function sendHumanReply(id: string, text: string): Promise<{ id: number; role: string; text: string }> {
  return request(`/api/conversations/${encodeURIComponent(id)}/human-reply`, {
    method: 'POST',
    body: JSON.stringify({ text }),
  });
}

export function triggerReminder(id: string): Promise<{ sent: boolean; message: { text: string } | null }> {
  return request(`/api/conversations/${encodeURIComponent(id)}/reminder`, {
    method: 'POST',
  });
}
