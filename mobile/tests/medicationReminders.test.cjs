const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const at = (time, day = '20') => Date.parse('2026-12-' + day + 'T' + time + ':00+09:00');
const item = (time, status = 'scheduled', id = 'a') => ({ id, name: '혈압약', time, status });
const kind = 'caremate-medication-reminder';
function load(name, modules = {}, clock = Date) {
  const source = fs.readFileSync(path.join(__dirname, '../services/' + name + '.ts'), 'utf8');
  const code = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  }).outputText;
  const exports = {};
  vm.runInNewContext(code, { exports, Date: clock, require: id => {
    assert.ok(id in modules, id);
    return modules[id];
  } });
  return exports;
}
const planner = load('medicationReminderPlan');
const plan = (...args) => Array.from(planner.planMedicationReminders(...args), e => e.at);

test('KST slots group simultaneous doses, skip invalid times and respect the device budget', () => {
  const items = [item('08:00'), item('08:00', 'taken', 'b'), item('25:00'), item('07:00', 'scheduled', null)];
  assert.deepEqual(plan(items, at('07:45'), 3), [at('08:00'), at('08:10'), at('08:00', '21')]);
  assert.deepEqual(plan(items, at('08:05'), 1), [at('08:10')]);
  assert.deepEqual(plan(items, at('08:10'), 1), [at('08:00', '21')]);
  assert.deepEqual(plan(items, at('08:05'), 0), []);
  assert.equal(plan([...items, item('16:15')], at('07:45'), 100).length, 48);
});

test('both records suppress only the current day, midnight never repeats a previous dose', () => {
  for (const status of ['taken', 'missed']) {
    assert.deepEqual(plan([item('08:00', status)], at('07:00'), 2), [at('08:00', '21'), at('08:10', '21')]);
  }
  assert.deepEqual(plan([item('23:55')], at('23:50'), 2), [at('23:55'), at('23:55', '21')]);
});

function device(kst = false) {
  const state = { now: at('07:45'), allowed: true, requests: 0, items: [item('08:00')], writes: 0 };
  const queue = new Map([['calendar', { identifier: 'calendar', content: { data: { kind: 'calendar' } } }]]);
  const permissions = async () => ({ granted: state.allowed });
  const notifications = {
    setNotificationHandler() {}, getPermissionsAsync: permissions,
    IosAuthorizationStatus: { PROVISIONAL: 3 }, SchedulableTriggerInputTypes: { DATE: 'date', DAILY: 'daily' },
    requestPermissionsAsync: async () => { state.requests++; return permissions(); },
    getAllScheduledNotificationsAsync: async () => [...queue.values()],
    cancelScheduledNotificationAsync: async id => queue.delete(id),
    scheduleNotificationAsync: async event => {
      state.writes++;
      assert.ok(['date', 'daily'].includes(event.trigger.type));
      assert.ok(!JSON.stringify(event.content).includes('혈압약'));
      queue.set(event.identifier, event);
    },
  };
  let file = null;
  const api = load('medicationReminders', {
    'expo-notifications': notifications, 'expo-constants': { default: { isDevice: true } },
    'react-native': { Platform: { OS: 'ios' } },
    'expo-file-system/legacy': { documentDirectory: 'local/', getInfoAsync: async () => ({ exists: !!file }),
      readAsStringAsync: async () => file, writeAsStringAsync: async (_, data) => { file = data; } },
    '@/services/medications': { getMedications: async () => state.items },
    './medicationReminderPlan': planner,
  }, class extends Date {
      static now() { return state.now; }
      getTimezoneOffset() { return kst ? -540 : 0; }
      getHours() { return (super.getUTCHours() + (kst ? 9 : 0)) % 24; }
      getMinutes() { return super.getUTCMinutes(); }
    });
  const times = () => [...queue.values()].filter(e => e.content.data.kind === kind)
    .map(e => e.trigger.date.getTime()).sort((a,b) => a-b);
  return { api, state, times, queue };
}

const elder = { elderUserId: 'alice' };
test('sync replaces old repeating notifications, cancels after records, edits and deletion', async () => {
  const { api, state, times, queue } = device();
  queue.set('old', { identifier: 'old', content: { data: { kind, ...elder } } });
  await api.changeMedicationReminderOwner('alice');
  await api.scheduleDailyMedicationReminders(elder);
  assert.ok(!queue.has('old'));
  assert.equal(times().length, 28);
  await Promise.all([api.syncMedicationRemindersIfEnabled(elder), api.syncMedicationRemindersIfEnabled(elder)]);
  assert.equal(state.writes, 28);
  state.now = at('08:02');
  state.items = [item('08:00', 'taken')];
  await api.syncMedicationRemindersIfEnabled(elder);
  assert.equal(times()[0], at('08:00', '21'));
  state.items = [item('19:00', 'taken')];
  await api.syncMedicationRemindersIfEnabled(elder);
  assert.equal(times()[0], at('19:00', '21'));
  state.items = [];
  await api.syncMedicationRemindersIfEnabled(elder);
  assert.deepEqual([...queue.keys()], ['calendar']);
});

test('only explicit opt-in asks permission and account switching cancels old reminders', async () => {
  const { api, state, times } = device();
  await api.changeMedicationReminderOwner('alice');
  state.allowed = false;
  assert.equal((await api.scheduleDailyMedicationReminders(elder)).granted, false);
  assert.equal(state.requests, 1);
  state.allowed = true;
  await api.syncMedicationRemindersIfEnabled(elder);
  assert.equal(times().length, 0);
  await api.scheduleDailyMedicationReminders(elder);
  assert.ok(times().length);
  state.allowed = false;
  await api.syncMedicationRemindersIfEnabled(elder);
  assert.equal(state.requests, 1);
  assert.equal(times().length, 0);
  state.allowed = true;
  await api.syncMedicationRemindersIfEnabled(elder);
  assert.ok(times().length);
  await api.changeMedicationReminderOwner('bob');
  await api.syncMedicationRemindersIfEnabled(elder);
  assert.equal(times().length, 0);
  await api.changeMedicationReminderOwner('alice');
  await api.disableMedicationReminders('alice');
  await api.syncMedicationRemindersIfEnabled(elder);
  assert.equal(times().length, 0);
});

test('native daily alarms continue in Korea and a completed dose skips only the upcoming retry', () => {
  const events = (status, now) => planner.planMedicationReminders([item('08:00', status)], at(now), 48, true);
  const initial = events('scheduled', '07:59');
  assert.equal(initial.length, 2);
  assert.ok(initial.every(e => e.daily));
  const logged = events('taken', '08:04');
  assert.equal(logged[0].at, at('08:00', '21'));
  assert.ok(logged[0].daily);
  assert.ok(logged.slice(1).every(e => !e.daily && e.followUp && e.at >= at('08:10', '21')));
  assert.ok(events('missed', '08:11').every(e => e.daily));
});

test('KST sync retains the recurring primary and removes today’s follow-up after a record', async () => {
  const { api, queue, state } = device(true);
  const daily = () => [...queue.values()].filter(e => e.trigger?.type === 'daily')
    .map(e => [e.trigger.hour, e.trigger.minute]);
  await api.changeMedicationReminderOwner('alice');
  await api.scheduleDailyMedicationReminders(elder);
  assert.deepEqual(daily(), [[8, 0], [8, 10]]);
  state.now = at('08:03');
  state.items = [item('08:00', 'missed')];
  await api.syncMedicationRemindersIfEnabled(elder);
  assert.deepEqual(daily(), [[8, 0]]);
  const dated = [...queue.values()].filter(e => e.trigger?.type === 'date');
  assert.ok(dated.length && dated.every(e => e.trigger.date.getTime() >= at('08:10', '21')));
  state.now = at('08:11');
  await api.syncMedicationRemindersIfEnabled(elder);
  assert.deepEqual(daily(), [[8, 0], [8, 10]]);
  assert.equal(queue.size, 3);
  await api.changeMedicationReminderOwner(null);
  assert.deepEqual([...queue.keys()], ['calendar']);
});
