import { Platform } from 'react-native';
import Constants from 'expo-constants';
import * as Notifications from 'expo-notifications';
import * as FileSystem from 'expo-file-system/legacy';

import { planMedicationReminders } from './medicationReminderPlan';
import { getMedications, type MedicationItem } from '@/services/medications';

const MEDICATION_CHANNEL_ID = 'caremate-medication-reminders';
const MEDICATION_REMINDER_KIND = 'caremate-medication-reminder';
const REMINDER_STATE_FILE_URI = FileSystem.documentDirectory
  ? `${FileSystem.documentDirectory}caremate-medication-reminders.json`
  : null;

type MedicationReminderState = {
  enabledElderUserIds: string[];
};

export type MedicationReminderStatus = {
  isDevice: boolean;
  enabled: boolean;
  permissionGranted: boolean;
  scheduledCount: number;
  statusLabel: string;
  detail: string;
};

Notifications.setNotificationHandler({
  handleNotification: async () => ({
    shouldShowBanner: true,
    shouldShowList: true,
    shouldPlaySound: true,
    shouldSetBadge: false,
  }),
});

function allowsNotifications(
  settings: Notifications.NotificationPermissionsStatus
) {
  return (
    settings.granted ||
    settings.ios?.status === Notifications.IosAuthorizationStatus.PROVISIONAL
  );
}

function isPhysicalNotificationDevice() {
  return Platform.OS !== 'ios' || Constants.isDevice !== false;
}

function normalizeEnabledIds(value: unknown) {
  return Array.isArray(value)
    ? value.map((item) => String(item)).filter((item) => item.length > 0)
    : [];
}

async function readReminderState(): Promise<MedicationReminderState> {
  if (!REMINDER_STATE_FILE_URI) {
    return { enabledElderUserIds: [] };
  }

  try {
    const fileInfo = await FileSystem.getInfoAsync(REMINDER_STATE_FILE_URI);

    if (!fileInfo.exists) {
      return { enabledElderUserIds: [] };
    }

    const contents = await FileSystem.readAsStringAsync(REMINDER_STATE_FILE_URI);
    const parsed = JSON.parse(contents) as Partial<MedicationReminderState>;

    return {
      enabledElderUserIds: normalizeEnabledIds(parsed.enabledElderUserIds),
    };
  } catch {
    return { enabledElderUserIds: [] };
  }
}

async function writeReminderState(state: MedicationReminderState) {
  if (!REMINDER_STATE_FILE_URI) {
    return;
  }

  await FileSystem.writeAsStringAsync(
    REMINDER_STATE_FILE_URI,
    JSON.stringify({
      enabledElderUserIds: Array.from(new Set(state.enabledElderUserIds)),
    })
  );
}

export async function setMedicationReminderEnabled(
  elderUserId: string,
  enabled: boolean
) {
  const state = await readReminderState();
  const currentIds = new Set(state.enabledElderUserIds);

  if (enabled) {
    currentIds.add(elderUserId);
  } else {
    currentIds.delete(elderUserId);
  }

  await writeReminderState({ enabledElderUserIds: Array.from(currentIds) });
}

export async function isMedicationReminderEnabled(elderUserId: string) {
  const state = await readReminderState();
  return state.enabledElderUserIds.includes(elderUserId);
}

async function ensureReminderChannel() {
  if (Platform.OS !== 'android') {
    return;
  }

  await Notifications.setNotificationChannelAsync(MEDICATION_CHANNEL_ID, {
    name: '복약 알림',
    importance: Notifications.AndroidImportance.HIGH,
    vibrationPattern: [0, 250, 250, 250],
    lightColor: '#4F7CFF',
  });
}

async function ensureNotificationPermission() {
  const current = await Notifications.getPermissionsAsync();

  if (allowsNotifications(current)) {
    return true;
  }

  const requested = await Notifications.requestPermissionsAsync({
    ios: {
      allowAlert: true,
      allowBadge: false,
      allowSound: true,
    },
  });

  if (!allowsNotifications(requested)) {
    return false;
  }

  return true;
}

async function cancelExistingMedicationReminders(elderUserId?: string) {
  const scheduled = await Notifications.getAllScheduledNotificationsAsync();

  await Promise.all(
    scheduled
      .filter((request) => {
        const data = request.content.data ?? {};

        if (data.kind !== MEDICATION_REMINDER_KIND) {
          return false;
        }

        if (!elderUserId) {
          return true;
        }

        return data.elderUserId === elderUserId;
      })
      .map((request) =>
        Notifications.cancelScheduledNotificationAsync(request.identifier)
      )
  );
}

// Serialize OS mutations. A late fetch from an old session cannot replace a new user's queue.
let owner: string | null = null;
let pending = Promise.resolve();

function enqueue<T>(work: () => Promise<T>) {
  const job = pending.then(work);
  pending = job.then(() => {}, () => {});
  return job;
}

async function reconcile(elderUserId: string, medications: MedicationItem[]) {
  const scheduled = await Notifications.getAllScheduledNotificationsAsync();
  const existing = scheduled.filter((item) => item.content.data?.kind === MEDICATION_REMINDER_KIND);
  const available = 64 - (scheduled.length - existing.length);
  const now = Date.now();
  const plan = planMedicationReminders(medications, now, available, new Date(now).getTimezoneOffset() === -540);
  const desired = new Map(plan.map((event) => [
    ['dose', elderUserId, event.daily ? 'daily' : event.at, event.time, Number(event.followUp)].join('-'), event,
  ]));
  for (const item of existing) {
    if (!desired.delete(item.identifier)) {
      await Notifications.cancelScheduledNotificationAsync(item.identifier);
    }
  }
  for (const [identifier, event] of desired) {
    if (owner !== elderUserId || event.at <= Date.now()) continue;
    await Notifications.scheduleNotificationAsync({
      identifier,
      content: {
        title: event.followUp ? '복약 기록을 다시 확인해 주세요' : '복약 일정 알림',
        body: '앱에서 복용 여부를 확인하고 기록해 주세요.',
        sound: true,
        data: { kind: MEDICATION_REMINDER_KIND, elderUserId, timeScope: event.time },
      },
      trigger: event.daily ? {
        type: Notifications.SchedulableTriggerInputTypes.DAILY,
        hour: new Date(event.at).getHours(),
        minute: new Date(event.at).getMinutes(),
        channelId: MEDICATION_CHANNEL_ID,
      } : {
        type: Notifications.SchedulableTriggerInputTypes.DATE,
        date: new Date(event.at),
        channelId: MEDICATION_CHANNEL_ID,
      },
    });
  }
  return plan.length;
}

export function changeMedicationReminderOwner(next: string | null) {
  owner = next;
  return enqueue(async () => {
    const scheduled = await Notifications.getAllScheduledNotificationsAsync();
    for (const item of scheduled) {
      const data = item.content.data;
      if (data?.kind === MEDICATION_REMINDER_KIND && (!next || data.elderUserId !== next)) {
        await Notifications.cancelScheduledNotificationAsync(item.identifier);
      }
    }
  });
}

export function disableMedicationReminders(elderUserId: string) {
  return enqueue(async () => {
    await setMedicationReminderEnabled(elderUserId, false);
    await cancelExistingMedicationReminders(elderUserId);
  });
}

export function scheduleDailyMedicationReminders({ elderUserId }: { elderUserId: string }) {
  return enqueue(async () => {
    if (!elderUserId || elderUserId !== owner || !isPhysicalNotificationDevice()) {
      return { granted: false, scheduledCount: 0, isSimulator: !isPhysicalNotificationDevice() };
    }
    await ensureReminderChannel();
    if (!(await ensureNotificationPermission())) {
      await cancelExistingMedicationReminders(elderUserId);
      return { granted: false, scheduledCount: 0 };
    }
    const items = await getMedications(elderUserId);
    if (owner !== elderUserId) return { granted: false, scheduledCount: 0 };
    await setMedicationReminderEnabled(elderUserId, true);
    return { granted: true, scheduledCount: await reconcile(elderUserId, items) };
  });
}

// Background refreshes never request permission. Always use a fresh server snapshot.
export function syncMedicationRemindersIfEnabled({ elderUserId }: { elderUserId: string }) {
  return enqueue(async () => {
    if (!elderUserId || owner !== elderUserId || !isPhysicalNotificationDevice()) return;
    if (!(await isMedicationReminderEnabled(elderUserId)) ||
        !allowsNotifications(await Notifications.getPermissionsAsync())) {
      await cancelExistingMedicationReminders(elderUserId);
      return;
    }
    await ensureReminderChannel();
    const items = await getMedications(elderUserId);
    if (owner === elderUserId) await reconcile(elderUserId, items);
  });
}

export async function getMedicationReminderStatus(
  elderUserId?: string
): Promise<MedicationReminderStatus> {
  const isDevice = isPhysicalNotificationDevice();
  const settings = await Notifications.getPermissionsAsync();
  const permissionGranted = allowsNotifications(settings);
  const scheduled = await Notifications.getAllScheduledNotificationsAsync();
  const scheduledCount = scheduled.filter((request) => {
    const data = request.content.data ?? {};

    if (data.kind !== MEDICATION_REMINDER_KIND) {
      return false;
    }

    if (!elderUserId) {
      return true;
    }

    return data.elderUserId === elderUserId;
  }).length;
  const enabled = elderUserId ? await isMedicationReminderEnabled(elderUserId) : false;

  if (!isDevice) {
    return {
      isDevice,
      enabled,
      permissionGranted,
      scheduledCount,
      statusLabel: '시뮬레이터',
      detail: 'iOS 시뮬레이터에서는 실제 복약 알림 수신을 검증하기 어렵습니다.',
    };
  }

  if (!permissionGranted) {
    return {
      isDevice,
      enabled: false,
      permissionGranted,
      scheduledCount,
      statusLabel: '권한 꺼짐',
      detail: '복약 알림을 받으려면 기기 알림 권한을 허용해야 합니다.',
    };
  }

  if (enabled && scheduledCount > 0) {
    return {
      isDevice,
      enabled,
      permissionGranted,
      scheduledCount,
      statusLabel: '켜짐',
      detail: `기기에 알림 ${scheduledCount}건이 예약되어 있어요. 앱을 열면 다음 알림이 추가돼요.`,
    };
  }

  if (enabled) {
    return {
      isDevice,
      enabled,
      permissionGranted,
      scheduledCount,
      statusLabel: '예약 없음',
      detail: '알림은 켜져 있지만 예약된 약 시간이 없습니다.',
    };
  }

  return {
    isDevice,
    enabled,
    permissionGranted,
    scheduledCount,
    statusLabel: '꺼짐',
    detail: '복약 화면에서 알림을 켜면 약 변경 시 자동으로 다시 맞춥니다.',
  };
}

export function addMedicationReminderResponseListener(
  onReminderPress: (data: {
    elderUserId: string;
    medicationId: string;
    medicationName: string;
    timeScope: string;
  }) => void
) {
  return Notifications.addNotificationResponseReceivedListener((response) => {
    const data = response.notification.request.content.data ?? {};

    if (data.kind !== MEDICATION_REMINDER_KIND) {
      return;
    }

    onReminderPress({
      elderUserId: String(data.elderUserId || ''),
      medicationId: String(data.medicationId || ''),
      medicationName: String(data.medicationName || ''),
      timeScope: String(data.timeScope || ''),
    });
  });
}
