const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const source = ts.transpileModule(fs.readFileSync(path.join(__dirname, '../services/chatConversation.ts'), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
}).outputText;

function storage() {
  const files = new Map();
  const store = {
    files, documentDirectory: 'file:///documents/', failMove: false,
    getInfoAsync: async (uri) => ({ exists: files.has(uri) }),
    readAsStringAsync: async (uri) => files.get(uri),
    writeAsStringAsync: async (uri, data) => { files.set(uri, data); },
    async moveAsync({ from, to }) {
      files.delete(to);
      if (store.failMove) { store.failMove = false; throw new Error('interrupted move'); }
      files.set(to, files.get(from)); files.delete(from);
    },
    copyAsync: async ({ from, to }) => { assert.ok(files.has(from)); files.set(to, files.get(from)); },
    deleteAsync: async (uri) => { files.delete(uri); },
  };
  return store;
}

function load(store) {
  const exports = {};
  vm.runInNewContext(source, { exports, require: (id) => {
    if (id === 'expo-file-system/legacy') return store;
    if (id === '@/services/api') return { API_BASE_URL: 'https://test.invalid' };
    throw new Error(`Unexpected dependency: ${id}`);
  } });
  return exports;
}

const owner = { elderUserId: 'elder-1', requesterRole: 'parent' };
const turn = (text) => ({ kind: 'text', signature: text, payload: { text, mode: 'basic' } });
const response = { answer: '', clarification_question: '등록할까요?', confirmation_needed: true,
  awaiting_confirmation: true, transcript: '일정', proposal_id: 'proposal-1', proposal_version: 1 };

test('restart retains session and newest proposal version', async () => {
  const store = storage();
  let chat = load(store);
  let first;
  await chat.performChatTurn(owner, turn('일정'), async (_, payload) => { first = payload; return response; });
  chat = load(store);
  await chat.performChatTurn(owner, turn('오후 4시'), async (_, payload) => {
    assert.equal(payload.session_id, first.session_id);
    assert.notEqual(payload.client_message_id, first.client_message_id);
    assert.equal(payload.proposal_version, 1);
    return { ...response, proposal_version: 2 };
  });
  await chat.performChatTurn(owner, turn('네'), async (_, payload) => {
    assert.equal(payload.proposal_id, 'proposal-1');
    assert.equal(payload.proposal_version, 2);
    return { ...response, confirmation_needed: false, proposal_id: null, proposal_version: null };
  });
  assert.equal((await chat.getSavedChat(owner)).hasPending, false);
});

test('network failure retries exact request after restart and blocks a different turn', async () => {
  const store = storage();
  let chat = load(store);
  let original;
  await assert.rejects(chat.performChatTurn(owner, turn('네'), async (_, payload) => {
    original = JSON.stringify(payload); throw new Error('timeout');
  }), /timeout/);
  chat = load(store);
  await assert.rejects(chat.performChatTurn(owner, turn('다른 요청'), async () => response), /이전 요청/);
  assert.equal((await chat.getSavedChat(owner)).hasPending, true);
  await chat.performChatTurn(owner, null, async (_, payload) => {
    assert.equal(JSON.stringify(payload), original); return response;
  });
  assert.equal((await chat.getSavedChat(owner)).hasPending, false);
});

test('recovers temporary response when app stops between remove and rename', async () => {
  const store = storage();
  let chat = load(store);
  await assert.rejects(chat.performChatTurn(owner, turn('일정'), async () => {
    store.failMove = true; return response;
  }), /interrupted/);
  chat = load(store);
  const restored = await chat.getSavedChat(owner);
  assert.equal(restored.response.proposal_id, 'proposal-1');
  assert.equal(restored.hasPending, false);
  assert.ok(![...store.files.keys()].some((uri) => uri.endsWith('.tmp')));
});

test('409 retains pending request; rejected 400 clears it', async () => {
  const chat = load(storage());
  for (const status of [409, 400]) {
    await assert.rejects(chat.performChatTurn(owner, turn('네'), async () => {
      throw Object.assign(new Error('rejected'), { status });
    }), /rejected/);
    assert.equal((await chat.getSavedChat(owner)).hasPending, status === 409);
  }
});

test('pending recording survives cache removal and is deleted after recovery', async () => {
  const store = storage();
  store.files.set('file:///cache/audio.m4a', 'audio bytes');
  let chat = load(store);
  let persistentUri;
  await assert.rejects(chat.performChatTurn(owner,
    { kind: 'speech', signature: 'audio', payload: { fileUri: 'file:///cache/audio.m4a', audioFormat: 'm4a' } },
    async (_, payload) => { persistentUri = payload.fileUri; throw new Error('timeout'); }), /timeout/);
  assert.ok(persistentUri.startsWith(store.documentDirectory));
  store.files.delete('file:///cache/audio.m4a');
  chat = load(store);
  await chat.performChatTurn(owner, null, async (_, payload) => {
    assert.equal(store.files.get(payload.fileUri), 'audio bytes'); return response;
  });
  assert.equal(store.files.has(persistentUri), false);
});

test('concurrent taps cannot send a second request and different owners have different sessions', async () => {
  const chat = load(storage());
  let release;
  const waiting = new Promise((resolve) => { release = resolve; });
  const first = chat.performChatTurn(owner, turn('일정'), async () => { await waiting; return response; });
  await assert.rejects(chat.performChatTurn(owner, turn('일정'), async () => response), /처리 중/);
  release(); await first;
  assert.notEqual((await chat.getSavedChat(owner)).sessionId,
    (await chat.getSavedChat({ ...owner, elderUserId: 'elder-2' })).sessionId);
});

test('account cleanup removes only the owner’s pending recording and conversation', async () => {
  const store = storage();
  const chat = load(store);
  const other = { ...owner, elderUserId: 'elder-2' };
  await chat.performChatTurn(other, turn('일정'), async () => response);
  const previous = await chat.getSavedChat(other);
  const first = await chat.getSavedChat(owner);
  store.files.set('file:///source', 'sample');
  await assert.rejects(chat.performChatTurn(owner, {
    kind: 'speech', signature: 'voice', payload: { fileUri: 'file:///source' },
  }, async () => { throw new Error('offline'); }), /offline/);
  await chat.clearSavedChat(owner);
  assert.equal(Array.from(store.files.keys()).some(key => key.includes('caremate-pending-')), false);
  assert.equal((await chat.getSavedChat(other)).sessionId, previous.sessionId);
  assert.notEqual((await chat.getSavedChat(owner)).sessionId, first.sessionId);
});

test('stored restart state does not keep the full answer or transcript', async () => {
  const store = storage();
  const chat = load(store);
  await chat.performChatTurn(owner, turn('신청'), async () => ({
    ...response, transcript: 'PRIVATE_TRANSCRIPT', answer: 'PRIVATE_ANSWER',
  }));
  for (const data of store.files.values()) assert.doesNotMatch(data, /PRIVATE_/);
  assert.equal((await chat.getSavedChat(owner)).response.proposal_id, 'proposal-1');
});
