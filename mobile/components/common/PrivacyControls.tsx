import { useCallback, useState } from 'react';
import { ActivityIndicator, Alert, StyleSheet, Switch, Text, TextInput, TouchableOpacity, View } from 'react-native';
import { useFocusEffect, useRouter } from 'expo-router';
import { clearAuthSession, loadAuthSession } from '@/services/authSession';
import { clearGuardianLetterState } from '@/services/letterNotifications';
import { clearSavedChat } from '@/services/chatConversation';
import { ensureBackgroundLocationSync, stopBackgroundLocationSync } from '@/services/locationTask';
import {
  AccessEvent, deleteOwnAccount, getAccessHistory, getPrivacy, POLICY_VERSION,
  PrivacyState, setSharing, SharingScope,
} from '@/services/privacy';

const options: { scope: SharingScope; title: string; detail: string }[] = [
  { scope: 'location', title: '위치 수집과 공유', detail: '현재 위치를 주변 검색에 사용하고 연결된 보호자에게 위치와 안전구역 이탈을 알립니다. 기기 권한에 따라 앱을 닫아도 수집합니다.' },
  { scope: 'conversation_sharing', title: '대화 공유', detail: '보관 중인 대화 내용과 요약을 연결된 보호자가 볼 수 있습니다. 꺼도 본인 대화 기록은 남습니다.' },
  { scope: 'voice_health', title: '음성 건강 분석과 공유', detail: '음성과 전사문에서 건강 신호를 분석하고 보호자에게 참고 점수를 보여 줍니다. 꺼도 음성 대화는 가능합니다.' },
];

const resources: Record<string, string> = {
  read_guardian_dashboard: '돌봄 현황', read_guardian_alerts: '알림', read_guardian_alert_history: '알림 이력',
  get_latest_location: '최근 위치', create_location_request: '위치 갱신 요청', read_safety_zones: '안전구역',
  get_elder_daily_health: '일별 건강 신호', get_elder_utterance_health: '발화별 건강 신호',
  read_guardian_conversations: '대화 기록', read_guardian_schedules: '일정', get_agent_profile: '건강 프로필',
  send_message: 'AI 대화', send_speech: '음성 대화', get_history: '대화 내역', get_letters_for_elder: '편지',
  guardian_login: '로그인 시 돌봄 정보', guardian_signup: '보호자 연결', guardian_relink: '보호자 재연결',
  read_location_request_status: '위치 요청 상태',
  create_safety_zone_for_guardian: '안전구역 등록', update_safety_zone_for_guardian: '안전구역 변경',
  delete_safety_zone_for_guardian: '안전구역 삭제', update_guardian_alert: '알림 상태 변경',
  list_medications: '복약 목록', medication_analytics: '복약 통계', record_medication: '복약 기록',
  update_agent_profile: '건강 프로필 수정', explain_health_metric: '건강 신호 설명',
  parent_care_info_update: '돌봄 정보 변경', parent_care_info_update_with_images: '돌봄 서류 등록',
  parent_medication_image_analysis: '약 사진 분석', current_mode: '돌봄 모드', patch_mode: '돌봄 모드 변경',
  create_schedule_for_guardian: '일정 추가', update_schedule_for_guardian: '일정 변경',
  delete_schedule_for_guardian: '일정 삭제', get_schedules: '일정 목록', send_letter: '편지 발송',
  stream_tts: '음성 재생', get_alerts: '알림 조회', get_place_status: '장소 확인',
};

export function PrivacyControls() {
  const [state, setState] = useState<PrivacyState | null>(null);
  const [events, setEvents] = useState<AccessEvent[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);

  useFocusEffect(useCallback(() => {
    let active = true;
    setState(null);
    setError('');
    setEvents(null);
    void getPrivacy().then(value => {
      if (active) setState(value);
    }).catch(() => {
      if (active) setError('개인정보 설정을 불러오지 못했습니다.');
    });
    return () => { active = false; };
  }, [attempt]));

  async function update(scope: SharingScope, enabled: boolean) {
    if (busy || !state) return;
    setBusy(true);
    try {
      const next = await setSharing(scope, enabled);
      setState(next);
      if (scope === 'location') {
        try {
          if (!enabled) await stopBackgroundLocationSync();
          else {
            const session = await loadAuthSession();
            if (session?.role === 'parent') {
              const result = await ensureBackgroundLocationSync(session);
              if (!result.started) Alert.alert('위치 권한 확인', result.message);
            }
          }
        } catch {
          Alert.alert('설정 저장 완료', '기기의 위치 권한과 백그라운드 설정을 확인해 주세요.');
        }
      }
    } catch {
      Alert.alert('저장 실패', '연결 상태를 확인하고 다시 시도해 주세요.');
      setAttempt(n => n + 1);
    } finally {
      setBusy(false);
    }
  }

  async function toggleHistory() {
    if (events) return setEvents(null);
    setBusy(true);
    try {
      setEvents((await getAccessHistory()).items);
    } catch {
      Alert.alert('확인 실패', '접근 기록을 불러올 수 없습니다.');
    } finally {
      setBusy(false);
    }
  }

  return (
    <View style={styles.card}>
      <Text style={styles.heading}>개인정보와 공유</Text>
      {!state && !error && <ActivityIndicator />}
      {!!error && <TouchableOpacity onPress={() => setAttempt(n => n + 1)}>
        <Text style={styles.link}>{error} 다시 시도</Text>
      </TouchableOpacity>}
      {state && <>
        <Text style={styles.body}>원하는 항목만 켜세요. 끄면 새 수집이나 공유가 중단됩니다. 이미 저장된 기록은 보관 기간이 지나면 삭제됩니다.</Text>
        {state.policy_version !== POLICY_VERSION && <Text style={styles.danger}>새 안내를 확인하려면 앱을 업데이트해 주세요.</Text>}
        {options.map(({ scope, title, detail }) => (
          <View key={scope} style={styles.section}>
            <View style={styles.row}>
              <Text style={styles.title}>{title}</Text>
              <Switch accessibilityLabel={title} disabled={busy || state.policy_version !== POLICY_VERSION}
                value={state.consents[scope]} onValueChange={value => void update(scope, value)} />
            </View>
            <Text style={styles.body}>{detail}</Text>
          </View>
        ))}
        <Text style={styles.body}>위치 {state.retention_days.location}일 · 대화 {state.retention_days.chat}일 · 건강 분석 {state.retention_days.health}일 · 접근 기록 {state.retention_days.access}일</Text>
        <TouchableOpacity disabled={busy} onPress={() => void toggleHistory()} accessibilityRole="button">
          <Text style={styles.link}>{events ? '접근 기록 닫기' : '보호자 접근 기록 보기'}</Text>
        </TouchableOpacity>
        {events && <Text style={styles.body}>{events.length ? '최근 30건까지 접근 허용 여부를 보여 드립니다.' : '보호자 접근 기록이 없습니다.'}</Text>}
        {events?.map((event, i) => (
          <View key={i} style={styles.section}>
            <Text style={styles.title}>{resources[event.resource] ?? '돌봄 기능'} · {event.allowed ? '허용' : '거절'}</Text>
            <Text style={styles.body}>{event.guardian_name} · {new Date(event.created_at).toLocaleString('ko-KR')}</Text>
          </View>
        ))}
      </>}
    </View>
  );
}

export function DeleteAccount({ guardian = false }: { guardian?: boolean }) {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const notice = guardian
    ? '보호자 계정, 연결 및 편지와 보호자 대화를 삭제합니다. 부모님의 계정과 일정, 복약 정보는 유지됩니다.'
    : '부모님 계정과 일정, 복약, 위치, 대화, 건강 기록 및 첨부 파일을 삭제합니다. 보호자 연결도 해제됩니다.';

  async function remove() {
    if (busy) return;
    setBusy(true);
    try {
      const session = await loadAuthSession();
      if (!session || session.role !== (guardian ? 'guardian' : 'parent')) {
        throw new Error('로그인 상태를 확인해 주세요.');
      }
      await deleteOwnAccount(password);
      setPassword('');
      const cleanup = await Promise.allSettled([
        clearSavedChat({ elderUserId: session.parentId, requesterRole: session.role,
          linkCode: session.role === 'guardian' ? session.linkCode : undefined }),
        ...(session.role === 'parent' ? [stopBackgroundLocationSync(), clearGuardianLetterState(session.parentId)] : []),
        clearAuthSession(),
      ]);
      if (cleanup.some(task => task.status === 'rejected')) {
        Alert.alert('탈퇴 완료', '이 기기에 일부 데이터가 남아 있을 수 있습니다. 앱 데이터를 지워 주세요.');
      }
      router.replace('/');
    } catch (failure) {
      Alert.alert('탈퇴 요청 실패', failure instanceof Error ? failure.message : '다시 시도해 주세요.');
    } finally {
      setBusy(false);
    }
  }

  return <View style={styles.card}>
    <TouchableOpacity disabled={busy} onPress={() => { setPassword(''); setOpen(!open); }}>
      <Text style={styles.link}>{open ? '취소' : '회원 탈퇴 및 개인정보 삭제'}</Text>
    </TouchableOpacity>
    {open && <>
      <Text style={styles.body}>{notice}</Text>
      <TextInput placeholder="현재 비밀번호" accessibilityLabel="현재 비밀번호" secureTextEntry
        value={password} editable={!busy} onChangeText={setPassword} maxLength={128} style={styles.input} />
      <TouchableOpacity disabled={busy || password.length < 8} accessibilityRole="button"
        onPress={() => Alert.alert('영구 삭제할까요?', '삭제 후 복구할 수 없습니다.', [
          { text: '취소', style: 'cancel' }, { text: '영구 삭제', style: 'destructive', onPress: () => void remove() },
        ])}>
        <Text style={[styles.danger, password.length < 8 && { opacity: 0.5 }]}>{busy ? '처리 중…' : '계정과 데이터 삭제'}</Text>
      </TouchableOpacity>
    </>}
  </View>;
}

const styles = StyleSheet.create({
  card: { backgroundColor: '#fff', padding: 20, borderRadius: 20, gap: 12, marginBottom: 16 },
  heading: { fontSize: 22, fontWeight: '800', color: '#0F172A' },
  row: { flexDirection: 'row', alignItems: 'center', gap: 8 },
  section: { borderTopWidth: 1, borderColor: '#E2E8F0', gap: 6, paddingTop: 12 },
  title: { flexShrink: 1, fontSize: 18, fontWeight: '700', color: '#1E293B' },
  body: { fontSize: 16, lineHeight: 24, color: '#475569' },
  link: { color: '#1D4ED8', textAlign: 'center', fontSize: 17, fontWeight: '700', paddingVertical: 12 },
  danger: { color: '#B91C1C', textAlign: 'center', fontSize: 17, fontWeight: '700', paddingVertical: 12 },
  input: { borderWidth: 1, borderColor: '#CBD5E1', borderRadius: 12, padding: 14, fontSize: 17 },
});
