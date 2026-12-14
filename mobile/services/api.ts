import {
  getAccessToken,
  invalidateAuthSession,
} from '@/services/authSession';

const FALLBACK_API_BASE_URL = 'http://127.0.0.1:8001/api/v1';

export const API_BASE_URL = process.env.EXPO_PUBLIC_API_BASE_URL ?? FALLBACK_API_BASE_URL;

export function buildApiUrl(path: string) {
  return `${API_BASE_URL}${path}`;
}

type AuthenticatedRequestInit = Omit<RequestInit, 'headers'> & {
  headers?: Record<string, string>;
};

export async function authenticatedFetch(
  url: string,
  init: AuthenticatedRequestInit = {}
) {
  const accessToken = await getAccessToken();
  const response = await fetch(url, {
    ...init,
    headers: {
      ...init.headers,
      ...(accessToken ? { Authorization: `Bearer ${accessToken}` } : {}),
    },
  });

  if (response.status === 401 && accessToken && accessToken === await getAccessToken()) {
    await invalidateAuthSession('unauthorized');
  }

  return response;
}

async function createApiError(response: Response) {
  const fallbackMessage = `Request failed with status ${response.status}`;

  try {
    const data = (await response.json()) as {
      detail?: string;
      message?: string;
      error?: string;
    };

    const message = typeof data.detail === 'string' ? data.detail
      : data.message || data.error || (response.status === 422 ? '입력한 내용과 앱 버전을 확인해 주세요.' : fallbackMessage);
    return Object.assign(new Error(message), { status: response.status });
  } catch {
    return Object.assign(new Error(fallbackMessage), { status: response.status });
  }
}

export async function apiPostRaw(path: string, body: unknown): Promise<Response> {
  const response = await authenticatedFetch(buildApiUrl(path), {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify(body),
  });

  if (!response.ok) {
    throw await createApiError(response);
  }

  return response;
}

export async function apiGet<T>(path: string): Promise<T> {
  const response = await authenticatedFetch(buildApiUrl(path));

  if (!response.ok) {
    throw await createApiError(response);
  }

  return response.json() as Promise<T>;
}

export async function apiPost<T>(path: string, body: unknown): Promise<T> {
  const response = await authenticatedFetch(buildApiUrl(path), {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify(body),
  });

  if (!response.ok) {
    throw await createApiError(response);
  }

  if (response.status === 204) {
    return undefined as T;
  }

  return response.json() as Promise<T>;
}

export async function apiPatch<T>(path: string, body: unknown): Promise<T> {
  const response = await authenticatedFetch(buildApiUrl(path), {
    method: "PATCH",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify(body),
  });

  if (!response.ok) {
    throw await createApiError(response);
  }

  return response.json() as Promise<T>;
}

export async function apiPut<T>(path: string, body: unknown): Promise<T> {
  const response = await authenticatedFetch(buildApiUrl(path), {
    method: "PUT",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify(body),
  });

  if (!response.ok) {
    throw await createApiError(response);
  }

  return response.json() as Promise<T>;
}

export async function apiDelete<T>(path: string): Promise<T> {
  const response = await authenticatedFetch(buildApiUrl(path), {
    method: "DELETE",
  });

  if (!response.ok) {
    throw await createApiError(response);
  }

  if (response.status === 204) {
    return undefined as T;
  }

  return response.json() as Promise<T>;
}

export async function apiPostForm<T>(path: string, body: FormData): Promise<T> {
  const response = await authenticatedFetch(buildApiUrl(path), {
    method: 'POST',
    body,
  });

  if (!response.ok) {
    throw await createApiError(response);
  }

  return response.json() as Promise<T>;
}
