import { loadAuthSession } from '@/services/authSession';
import { apiGet, apiPatch, apiPost } from '@/services/api';

export const POLICY_VERSION = '2026-12-14';
export type SharingScope = 'location' | 'conversation_sharing' | 'voice_health';
export type PrivacyState = {
  policy_version: string;
  consents: Record<SharingScope, boolean>;
  retention_days: Record<'location' | 'chat' | 'health' | 'access', number>;
};
export type AccessEvent = {
  guardian_name: string;
  created_at: string;
  resource: string;
  allowed: boolean;
};

export function getPrivacy() {
  return apiGet<PrivacyState>('/privacy/consents');
}

export async function allowsLocation() {
  try {
    const session = await loadAuthSession();
    if (session?.role !== 'parent') return false;
    return (await getPrivacy()).consents.location;
  } catch {
    return false;
  }
}

export function setSharing(scope: SharingScope, granted: boolean) {
  return apiPatch<PrivacyState>('/privacy/consents', { scope, granted, policy_version: POLICY_VERSION });
}

export function getAccessHistory() {
  return apiGet<{ items: AccessEvent[] }>('/privacy/access-history?limit=30');
}

export function deleteOwnAccount(password: string) {
  return apiPost<void>('/privacy/delete-account', { password, confirm: 'DELETE' });
}
