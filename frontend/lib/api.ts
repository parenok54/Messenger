import axios from 'axios';

const API_URL = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000/api/v1';

export const api = axios.create({
  baseURL: API_URL,
  headers: { 'Content-Type': 'application/json' },
});

// Добавить access token к каждому запросу
api.interceptors.request.use((config) => {
  if (typeof window !== 'undefined') {
    const token = localStorage.getItem('access_token');
    if (token) {
      config.headers.Authorization = `Bearer ${token}`;
    }
  }
  return config;
});

// ─── Обновление access-токена ───────────────────────────────────────────────
// Refresh-токен одноразовый (бэкенд ротирует его при каждом обновлении).
// Если несколько запросов одновременно получили 401 и каждый сам пошёл
// обновлять токен, второй приходил со старым refresh, получал 401 —
// и пользователя выкидывало из аккаунта. Поэтому обновление выполняется
// одно на всех: остальные ждут тот же промис.
let refreshPromise: Promise<string> | null = null;

async function doRefresh(): Promise<string> {
  const refresh = localStorage.getItem('refresh_token');
  if (!refresh) throw new Error('No refresh token');
  const { data } = await axios.post(`${API_URL}/auth/refresh`, { refresh_token: refresh });

  // Динамический импорт — чтобы избежать циклической зависимости со store.
  const { useAuthStore } = await import('@/store/useStore');
  useAuthStore.getState().setRefreshToken(data.refresh_token ?? null);
  // setToken обновляет localStorage и store; WebSocket переподключается сам,
  // потому что подписан на смену токена в store.
  useAuthStore.getState().setToken(data.access_token);
  return data.access_token as string;
}

/** Обновить access-токен (одновременные вызовы разделяют один запрос). */
export function refreshAccessToken(): Promise<string> {
  if (!refreshPromise) {
    refreshPromise = doRefresh().finally(() => {
      refreshPromise = null;
    });
  }
  return refreshPromise;
}

/** Сессия окончательно недействительна — разлогинить и отправить на вход. */
export async function forceLogout() {
  const { useAuthStore } = await import('@/store/useStore');
  useAuthStore.getState().logout();
  if (typeof window !== 'undefined' && window.location.pathname !== '/login') {
    window.location.href = '/login';
  }
}

const AUTH_ENDPOINTS_WITHOUT_REFRESH = ['/auth/refresh', '/auth/login-password', '/auth/verify', '/auth/send-code', '/auth/demo-login', '/auth/register-password'];

// При 401 — один раз обновить токен и повторить запрос
api.interceptors.response.use(
  (res) => res,
  async (error) => {
    const original = error.config;
    const url: string = original?.url || '';
    const isAuthCall = AUTH_ENDPOINTS_WITHOUT_REFRESH.some((p) => url.startsWith(p));

    if (error.response?.status === 401 && original && !original._retry && !isAuthCall && typeof window !== 'undefined') {
      original._retry = true;
      try {
        const newToken = await refreshAccessToken();
        original.headers.Authorization = `Bearer ${newToken}`;
        return api(original);
      } catch (refreshError: any) {
        // Разлогиниваем только если сервер отверг refresh. При сетевой
        // ошибке сессию сохраняем — пользователь может быть просто офлайн.
        if (refreshError?.response?.status === 401 || refreshError?.message === 'No refresh token') {
          await forceLogout();
        }
        return Promise.reject(error);
      }
    }
    return Promise.reject(error);
  }
);

// ─── Auth ────────────────────────────────────────────────────────────────────
export const authApi = {
  sendCode: (
    identifier: string,
    purpose: 'login' | 'register' = 'login',
    reg_phone?: string,
    display_name?: string,
    link_email?: string
  ) =>
    api.post('/auth/send-code', {
      identifier,
      phone: identifier,
      email: identifier,
      purpose,
      reg_phone,
      display_name,
      link_email,
    }),
  verify: (
    identifier: string,
    code: string,
    display_name?: string,
    username?: string,
    reg_phone?: string,
    link_email?: string
  ) =>
    api.post('/auth/verify', {
      identifier,
      phone: identifier,
      email: identifier,
      code,
      display_name,
      username,
      reg_phone,
      link_email,
    }),
  loginPassword: (login: string, password: string) =>
    api.post('/auth/login-password', { login, password }),
  registerPassword: (data: {
    username: string;
    display_name: string;
    password: string;
    phone?: string;
    email?: string;
  }) => api.post('/auth/register-password', data),
  demoLogin: (user_type: string) =>
    api.post('/auth/demo-login', { user_type }),
  /** Отзывает все токены на сервере (и закрывает открытые WebSocket). */
  logout: () => api.post('/auth/logout').catch(() => {}),
  /** Одноразовый билет для подключения к WebSocket (вместо токена в URL). */
  wsTicket: () => api.post<{ ticket: string; expires_in: number }>('/auth/ws-ticket'),
};

// ─── Users ───────────────────────────────────────────────────────────────────
export const usersApi = {
  getMe: () => api.get('/users/me'),
  updateMe: (data: { username?: string; display_name?: string; bio?: string }) =>
    api.patch('/users/me', data),
  /** Привязка / смена почты: код на новый адрес, затем подтверждение. */
  sendEmailCode: (email: string) => api.post('/users/me/email/send-code', { email }),
  verifyEmailCode: (email: string, code: string) => api.post('/users/me/email/verify', { email, code }),
  uploadAvatar: (file: File) => {
    const form = new FormData();
    form.append('file', file);
    return api.post('/users/me/avatar', form, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
  },
  search: (q: string) => api.get(`/users/search?q=${encodeURIComponent(q)}`),
  getById: (id: string) => api.get(`/users/${id}`),
};

// ─── Chats ───────────────────────────────────────────────────────────────────
export const chatsApi = {
  list: () => api.get('/chats'),
  create: (data: { type: string; title?: string; description?: string; member_ids: string[] }) =>
    api.post('/chats', data),
  getById: (id: string) => api.get(`/chats/${id}`),
  update: (chatId: string, data: { title?: string; description?: string | null }) =>
    api.patch(`/chats/${chatId}`, data),
  remove: (chatId: string) => api.delete(`/chats/${chatId}`),
  uploadAvatar: (chatId: string, file: File) => {
    const form = new FormData();
    form.append('file', file);
    return api.post(`/chats/${chatId}/avatar`, form, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
  },
  deleteAvatar: (chatId: string) => api.delete(`/chats/${chatId}/avatar`),
  addMember: (chatId: string, userId: string) =>
    api.post(`/chats/${chatId}/members/${userId}`),
  markAsRead: (chatId: string, messageId?: string) =>
    api.post(`/chats/${chatId}/read`, null, { params: messageId ? { message_id: messageId } : undefined }),
  pinMessage: (chatId: string, messageId: string) =>
    api.post(`/chats/${chatId}/pin/${messageId}`),
  unpinMessage: (chatId: string) =>
    api.delete(`/chats/${chatId}/pin`),
  removeMember: (chatId: string, userId: string) =>
    api.delete(`/chats/${chatId}/members/${userId}`),
  updateMemberRole: (chatId: string, userId: string, data: any) =>
    api.patch(`/chats/${chatId}/members/${userId}/role`, typeof data === 'string' ? { role: data } : data),
  listRoles: (chatId: string) =>
    api.get(`/chats/${chatId}/roles`),
  createRole: (chatId: string, data: any) =>
    api.post(`/chats/${chatId}/roles`, data),
  updateRole: (chatId: string, roleId: string, data: any) =>
    api.patch(`/chats/${chatId}/roles/${roleId}`, data),
  deleteRole: (chatId: string, roleId: string) =>
    api.delete(`/chats/${chatId}/roles/${roleId}`),
};

// ─── Messages ────────────────────────────────────────────────────────────────
export const messagesApi = {
  getHistory: (chatId: string, beforeId?: string, limit = 50) =>
    api.get(`/chats/${chatId}/messages`, { params: { limit, ...(beforeId ? { before_id: beforeId } : {}) } }),
  send: (chatId: string, content: string, reply_to_id?: string) =>
    api.post(`/chats/${chatId}/messages`, { content, type: 'text', reply_to_id }),
  uploadFile: (chatId: string, file: File, reply_to_id?: string) => {
    const form = new FormData();
    form.append('file', file);
    if (reply_to_id) form.append('reply_to_id', reply_to_id);
    return api.post(`/chats/${chatId}/messages/upload`, form, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
  },
  edit: (chatId: string, messageId: string, content: string) =>
    api.patch(`/chats/${chatId}/messages/${messageId}`, { content }),
  delete: (chatId: string, messageId: string) =>
    api.delete(`/chats/${chatId}/messages/${messageId}`),
  toggleReaction: (chatId: string, messageId: string, emoji: string) =>
    api.post(`/chats/${chatId}/messages/${messageId}/reactions`, { emoji }),
};
