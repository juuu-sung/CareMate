import * as FileSystem from 'expo-file-system/legacy';
import { API_BASE_URL } from '@/services/api';

export type ConversationOwner = { elderUserId: string; requesterRole: string; linkCode?: string };
export type ConversationResponse = {
  session_id?: string | null;
  proposal_id?: string | null;
  proposal_version?: number | null;
  answer: string;
  clarification_question: string | null;
  confirmation_needed: boolean;
  awaiting_confirmation?: boolean;
  missing_slots?: string[];
  transcript: string;
};
type Pending = { kind: 'text' | 'speech'; signature: string; payload: Record<string, unknown> };
type ResumeState = Pick<ConversationResponse, 'proposal_id' | 'proposal_version' |
  'confirmation_needed' | 'clarification_question' | 'awaiting_confirmation'>;
type Saved = { owner: string; sessionId: string; response?: ResumeState; pending?: Pending };
const memory = new Map<string, Saved>();
const busy = new Set<string>();

function ownerKey(owner: ConversationOwner) {
  return JSON.stringify([API_BASE_URL, owner.elderUserId, owner.requesterRole, owner.linkCode || '']);
}

function fileUri(key: string) {
  // Keep filenames bounded; validate the full owner after reading, too.
  let hash = 2166136261;
  for (const char of key) hash = Math.imul(hash ^ char.charCodeAt(0), 16777619);
  return FileSystem.documentDirectory ? `${FileSystem.documentDirectory}caremate-chat-${hash >>> 0}.json` : null;
}

function newId() {
  return `chat-${Date.now()}-${Math.random().toString(36).slice(2)}-${Math.random().toString(36).slice(2)}`;
}

async function read(key: string): Promise<Saved> {
  if (memory.has(key)) return memory.get(key)!;
  const uri = fileUri(key);
  if (uri) {
    // Expo's move removes the destination first. Recover the newer temporary
    // record if the app stopped between removal and rename.
    const temporary = `${uri}.tmp`;
    const temporaryInfo = await FileSystem.getInfoAsync(temporary);
    const source = temporaryInfo.exists ? temporary : uri;
    const info = await FileSystem.getInfoAsync(source);
    if (info.exists) {
      // A damaged record must not silently create a new session and repeat a write.
      const saved: Saved = JSON.parse(await FileSystem.readAsStringAsync(source));
      if (saved.owner !== key || typeof saved.sessionId !== 'string') {
        throw new Error('저장된 대화 정보를 확인할 수 없습니다.');
      }
      if (source === temporary) await FileSystem.moveAsync({ from: temporary, to: uri });
      memory.set(key, saved);
      return saved;
    }
  }
  const saved = { owner: key, sessionId: newId() };
  memory.set(key, saved);
  return saved;
}

async function write(key: string, saved: Saved) {
  const uri = fileUri(key);
  if (uri) {
    const temporary = `${uri}.tmp`;
    await FileSystem.writeAsStringAsync(temporary, JSON.stringify(saved));
    await FileSystem.moveAsync({ from: temporary, to: uri });
  }
  memory.set(key, saved);
}

export async function getSavedChat(owner: ConversationOwner) {
  const saved = await read(ownerKey(owner));
  return { sessionId: saved.sessionId, response: saved.response, hasPending: Boolean(saved.pending) };
}

export async function performChatTurn<T extends ConversationResponse>(
  owner: ConversationOwner,
  turn: { kind: 'text' | 'speech'; signature: string; payload: Record<string, unknown> } | null,
  send: (kind: 'text' | 'speech', payload: Record<string, unknown>) => Promise<T>,
): Promise<T | null> {
  const key = ownerKey(owner);
  if (busy.has(key)) throw new Error('이전 요청을 처리 중이에요. 잠시 기다려 주세요.');
  busy.add(key);
  try {
    let saved = await read(key);
    if (!turn && !saved.pending) return null;
    if (saved.pending && turn && (saved.pending.kind !== turn.kind || saved.pending.signature !== turn.signature)) {
      throw new Error('이전 요청의 결과를 먼저 확인해 주세요. 아래의 이전 요청 다시 확인 버튼을 눌러 주세요.');
    }
    if (!saved.pending && turn) {
      const requestId = newId();
      let payload = turn.payload;
      // Recorder files live in cache. Keep a pending recording across restarts
      // until the server's result has been saved locally.
      if (turn.kind === 'speech' && FileSystem.documentDirectory) {
        const audioUri = `${FileSystem.documentDirectory}caremate-pending-${requestId}.${payload.audioFormat || 'm4a'}`;
        await FileSystem.copyAsync({ from: String(payload.fileUri), to: audioUri });
        payload = { ...payload, fileUri: audioUri };
      }
      const ids = turn.kind === 'text'
        ? { session_id: saved.sessionId, client_message_id: requestId,
            proposal_id: saved.response?.proposal_id ?? undefined, proposal_version: saved.response?.proposal_version ?? undefined }
        : { sessionId: saved.sessionId, clientMessageId: requestId,
            proposalId: saved.response?.proposal_id ?? undefined, proposalVersion: saved.response?.proposal_version ?? undefined };
      saved = { ...saved, pending: { ...turn, payload: { ...payload, ...ids } } };
      // Persist the exact request before sending; retries never invent a new ID.
      await write(key, saved);
    }
    let response: T;
    try {
      response = await send(saved.pending!.kind, saved.pending!.payload);
    } catch (error) {
      const status = (error as { status?: number }).status;
      if (status && status >= 400 && status < 500 && status !== 409 && status !== 429) {
        await write(key, { ...saved, pending: undefined });
        await removePendingAudio(saved.pending!);
      }
      throw error;
    }
    // Only the active question and its approval fields are needed after a restart.
    const resume = response.confirmation_needed || response.proposal_id ? {
      confirmation_needed: response.confirmation_needed,
      clarification_question: response.clarification_question,
      awaiting_confirmation: response.awaiting_confirmation,
      proposal_id: response.proposal_id,
      proposal_version: response.proposal_version,
    } : undefined;
    await write(key, { owner: key, sessionId: response.session_id || saved.sessionId, response: resume });
    await removePendingAudio(saved.pending!);
    return response;
  } finally {
    busy.delete(key);
  }
}

async function removePendingAudio(pending: Pending) {
  const uri = String(pending.payload.fileUri || '');
  if (pending.kind === 'speech' && FileSystem.documentDirectory &&
      uri.startsWith(`${FileSystem.documentDirectory}caremate-pending-`)) {
    await FileSystem.deleteAsync(uri, { idempotent: true }).catch(() => {});
  }
}

export async function clearSavedChat(owner: ConversationOwner) {
  const key = ownerKey(owner);
  const uri = fileUri(key);
  const saved = await read(key).catch(() => null);
  if (saved?.pending) await removePendingAudio(saved.pending);
  memory.delete(key);
  if (uri) {
    await FileSystem.deleteAsync(uri, { idempotent: true });
    await FileSystem.deleteAsync(uri + '.tmp', { idempotent: true });
  }
}
