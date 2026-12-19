import type { MedicationItem } from './medications';

const MINUTE = 60_000;
const DAY = 1440 * MINUTE;
const SEOUL = 9 * 60 * MINUTE;
export const FOLLOW_UP_MINUTES = 10;

export type DoseReminder = {
  at: number;
  time: string;
  followUp: boolean;
  daily: boolean;
};

// One check-in per time group. Never carry an unanswered dose into a new KST day.
export function planMedicationReminders(items: MedicationItem[], now: number, limit: number, localIsKst = false) {
  const today = Math.floor((now + SEOUL) / DAY) * DAY - SEOUL;
  const slots = new Map<string, boolean>();
  for (const item of items) {
    if (!item.id || !/^([01]\d|2[0-3]):[0-5]\d$/.test(item.time)) continue;
    slots.set(item.time, Boolean(slots.get(item.time)) || item.status === 'scheduled');
  }

  const events: DoseReminder[] = [];
  for (const [time, pending] of slots) {
    const [hour, minute] = time.split(':').map(Number);
    const first = today + (hour * 60 + minute) * MINUTE;
    for (const followUp of [false, true]) {
      const at = first + (followUp ? FOLLOW_UP_MINUTES * MINUTE : 0);
      if (at >= today + DAY) continue;
      // A native daily trigger cannot skip one pending occurrence. Use dated
      // requests until the app next opens after that occurrence has passed.
      if (localIsKst && (pending || at <= now)) {
        events.push({ at: at > now ? at : at + DAY, time, followUp, daily: true });
      } else {
        for (let day = pending ? 0 : 1; day < 14; day++) {
          if (at + day * DAY > now) {
            events.push({ at: at + day * DAY, time, followUp, daily: false });
          }
        }
      }
    }
  }
  return events.sort((a, b) => a.at - b.at || Number(a.followUp) - Number(b.followUp))
    .slice(0, Math.max(0, Math.min(48, limit)));
}
