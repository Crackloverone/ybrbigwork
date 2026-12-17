export interface User {
  id: string;
  username: string;
  display_name: string;
  role: 'student' | 'teacher' | 'admin';
  role_label: string;
  status: string;
  created_at?: number;
}

export function getToken(): string {
  return localStorage.getItem('cf_token') || '';
}

export function getUser(): User | null {
  try {
    const raw = localStorage.getItem('cf_user');
    return raw ? (JSON.parse(raw) as User) : null;
  } catch {
    return null;
  }
}

export function setAuth(token: string, user: User): void {
  localStorage.setItem('cf_token', token);
  localStorage.setItem('cf_user', JSON.stringify(user));
}

export function clearAuth(): void {
  localStorage.removeItem('cf_token');
  localStorage.removeItem('cf_user');
}

export async function api<T = any>(path: string, opt: RequestInit & { json?: unknown } = {}): Promise<T> {
  const headers = new Headers(opt.headers || {});
  const token = getToken();
  if (token) headers.set('Authorization', `Bearer ${token}`);
  let body = opt.body;
  if (opt.json !== undefined) {
    headers.set('Content-Type', 'application/json');
    body = JSON.stringify(opt.json);
  }
  const res = await fetch(path, { ...opt, headers, body });
  if (res.status === 401) {
    clearAuth();
    if (!location.pathname.startsWith('/login')) {
      location.href = '/login';
    }
    throw new Error('登录已失效，请重新登录');
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.detail || `请求失败 (${res.status})`);
  }
  return data as T;
}

export function wsUrl(path: string): string {
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${proto}//${location.host}${path}`;
}

export function fmtClock(sec?: number): string {
  const s = Math.max(0, Math.round(Number(sec || 0)));
  return `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`;
}

export function fmtDateTime(ts?: number | null): string {
  if (!ts) return '—';
  const d = new Date(ts * 1000);
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getMonth() + 1}/${d.getDate()} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
