import { useEffect, useRef, useState, type ChangeEvent } from "react";
import { api } from "../api/client";
import type { AppConfig, CameraProfile, ModelInfo, ServerTestResult } from "../api/types";
import { FULL_LAMP, INDICATOR_COLORS, JUDGE_RULE, keepSavedPasswords, MASK, missingPasswords } from "../lib/domain";
import { useCfg } from "../state/AppState";
import { Check, Field, PasswordInput, TextInput } from "../components/ui";
import { Icon } from "../components/Icon";

// 시스템 설정 화면과 모니터링 빠른 설정 패널이 같이 쓰는 설정 묶음. compact 는 패널용(한 줄씩).

type P = { compact?: boolean };
const num = (v: string) => Number(v);

export function BasicFields({ compact }: P) {
  const { cfg, edit } = useCfg();
  return (
    <div className={`form-grid${compact ? " form-grid--2" : ""}`}>
      <Field label="보드명">
        <TextInput value={cfg.site.board_name} placeholder="비우면 모든 카메라"
          onCommit={(v) => edit((d) => { d.site.board_name = v.trim(); }, "보드명 변경")} />
      </Field>
      <Field label="판정 주기 (초)">
        <TextInput mono type="number" step="1" value={cfg.runtime.cycle_target_sec}
          onCommit={(v) => edit((d) => { d.runtime.cycle_target_sec = num(v); }, "판정 주기 변경")} />
      </Field>
    </div>
  );
}

export function ServerFields({ compact }: P) {
  const { cfg, edit, changes, toast } = useCfg();
  const [result, setResult] = useState<ServerTestResult | null>(null);
  const [busy, setBusy] = useState(false);
  const test = async () => {
    if (changes > 0) return toast("먼저 저장하세요. 전송 테스트는 저장된 설정으로 보냅니다");
    setBusy(true);
    try {
      setResult(await api.serverTest());
    } catch (e) {
      setResult({ url: "", error: (e as Error).message, payload: null });
    } finally {
      setBusy(false);
    }
  };
  const ok = result && !result.error && (result.status_code ?? 0) < 400;
  return (
    <>
      <Check label="전송 사용" checked={cfg.server.enabled} onChange={(v) => edit((d) => { d.server.enabled = v; }, v ? "서버 전송 켬" : "서버 전송 끔")} />
      <div className={`form-grid${compact ? " form-grid--2" : ""}`}>
        <Field label="서버 주소" className="span-2">
          <TextInput mono value={cfg.server.base_url} placeholder="예: http://192.168.0.197:8000"
            onCommit={(v) => edit((d) => { d.server.base_url = v.trim(); }, "서버 주소 변경")} />
        </Field>
        <Field label="경로" className={compact ? "span-2" : ""}>
          <TextInput mono value={cfg.server.path} placeholder="예: /api/camerastatuses"
            onCommit={(v) => edit((d) => { d.server.path = v.trim(); }, "전송 경로 변경")} />
        </Field>
        {!compact && (
          <Field label="응답 대기 (초)">
            <TextInput mono type="number" step="0.5" value={cfg.server.timeout_sec}
              onCommit={(v) => edit((d) => { d.server.timeout_sec = num(v); }, "응답 대기 변경")} />
          </Field>
        )}
      </div>
      <div className="row row--wrap gap-2-5">
        <button type="button" className="btn" onClick={test} disabled={busy}>{busy ? "보내는 중…" : "전송 테스트"}</button>
        {result && (
          <span className={`meta ${ok ? "text-free" : "text-bad"}`}>
            {result.error ? `실패: ${result.error}` : `응답 ${result.status_code}`}
          </span>
        )}
      </div>
      {result && !compact && (
        <pre className="result-box mono">
          {result.body ? `${result.body}\n\n` : ""}보낸 내용:{"\n"}{JSON.stringify(result.payload, null, 2)}
        </pre>
      )}
    </>
  );
}

/** 모델 고르기: 보드의 models/ 아래에 실제로 있는 모델만 고를 수 있다 (없는 이름을 넣는 실수 방지) */
function ModelField() {
  const { cfg, edit, status } = useCfg();
  const [models, setModels] = useState<ModelInfo[] | null>(null);
  useEffect(() => {
    api.models().then((r) => setModels(r.models)).catch(() => setModels([]));
  }, []);
  const cur = cfg.detection.model ?? "";
  const usable = (models ?? []).filter((m) => m.files.length > 0);
  const known = usable.some((m) => m.name === cur);
  return (
    <Field label="검출 모델">
      <select className="select" value={cur}
        onChange={(e) => {
          const v = e.target.value;
          const label = usable.find((m) => m.name === v)?.label ?? v;
          edit((d) => { d.detection.model = v || null; }, `모델 → ${label || "없음"}`);
        }}>
        {cur !== "" && !known && <option value={cur}>{cur} (보드에 없음)</option>}
        {cur === "" && <option value="">없음</option>}
        {usable.map((m) => <option key={m.name} value={m.name}>{m.label || m.name}</option>)}
      </select>
      {cur !== "" && models && !known && <span className="meta meta--error">이 이름의 모델이 보드에 없습니다. 목록에서 골라 주세요.</span>}
      {status?.model_error && <span className="meta meta--error">{status.model_error}</span>}
    </Field>
  );
}

export function JudgeFields({ compact }: P) {
  const { cfg, edit } = useCfg();
  const car = cfg.detection.classes.car ?? { enabled: true, conf: 0.7 };
  const stab = cfg.detection.stabilize;
  const cycle = cfg.runtime.cycle_target_sec;
  return (
    <div className="stack gap-half">
      <span className="meta">{JUDGE_RULE}</span>
      <div className={`form-grid${compact ? " form-grid--2" : ""}`}>
        <Field label="차량 인식 기준 (0~1)">
          <TextInput mono type="number" step="0.05" value={car.conf}
            onCommit={(v) => edit((d) => { d.detection.classes.car = { ...(d.detection.classes.car ?? { enabled: true }), conf: num(v) }; }, "차량 인식 기준 변경")} />
        </Field>
        <Field label="차량 있음 확인 (연속 회)">
          <TextInput mono type="number" step="1" value={stab.to_occupied}
            onCommit={(v) => edit((d) => { d.detection.stabilize.to_occupied = times(v); }, "차량 있음 확인 횟수 변경")} />
        </Field>
        <Field label="빈칸 확인 (연속 회)">
          <TextInput mono type="number" step="1" value={stab.to_empty}
            onCommit={(v) => edit((d) => { d.detection.stabilize.to_empty = times(v); }, "빈칸 확인 횟수 변경")} />
        </Field>
      </div>
      <span className="meta">
        새 판정이 연속으로 이 횟수만큼 같아야 칸 상태를 바꿉니다. 판정 주기 {cycle}초에 2회면 {cycle}~{cycle * 2}초 뒤 반영됩니다.
      </span>
    </div>
  );
}

/** 만공등 우선순위 순서로 주차 종류 (설정에 빠진 종류는 뒤에) */
function lampOrder(cfg: AppConfig) {
  const order = cfg.indicator.priority ?? [];
  const rank = (id: string) => { const i = order.indexOf(id as never); return i < 0 ? order.length : i; };
  return [...cfg.slot_types].sort((a, b) => rank(a.id) - rank(b.id));
}

/** i 번째를 d(-1 위로, +1 아래로) 만큼 옮긴 새 순서 */
function moved<T>(list: T[], i: number, d: number): T[] {
  const out = [...list];
  [out[i], out[i + d]] = [out[i + d], out[i]];
  return out;
}

/** 연속 확인 횟수: 1~10 정수 */
const times = (v: string) => Math.min(10, Math.max(1, Math.round(num(v)) || 1));

/** 점검용 (현장 운영에는 필요 없음): 보드가 쓰는 검출 모델 확인·교체, 현장 문의용 진단 파일 */
export function MaintFields() {
  return (
    <div className="stack gap-half">
      <div className="form-grid">
        <ModelField />
      </div>
      <div className="row row--wrap">
        <a className="btn" href={api.diagnosticsUrl()} title="worker.log · web.log · status.json · system.txt · config.json">진단 파일 내려받기</a>
      </div>
      <span className="meta">로그·상태·보드 정보를 ZIP 하나로 받습니다. 재부팅한 뒤의 기록만 남아 있고, 카메라 비밀번호는 빠집니다.</span>
    </div>
  );
}

export function RecordFields() {
  const { cfg, edit } = useCfg();
  const r = cfg.runtime.results;
  return (
    <div className="stack gap-half">
      <Check label="기록 이미지 저장" sub="끄면 모니터링 화면(최신 이미지)만 남고 저장 장치에 쓰지 않음"
        checked={r.enabled} onChange={(v) => edit((d) => { d.runtime.results.enabled = v; }, v ? "기록 이미지 저장 켬" : "기록 이미지 저장 끔")} />
      <div className="form-grid form-grid--2">
        <Field label="저장 상한 (MB)">
          <TextInput mono type="number" step="10" value={r.max_mb}
            onCommit={(v) => edit((d) => { d.runtime.results.max_mb = Math.max(10, num(v)); }, "기록 이미지 저장 상한 변경")} />
        </Field>
        <Field label="변화 없을 때 저장 간격 (분)">
          <TextInput mono type="number" step="1" value={Math.round(r.save_interval_sec / 60)}
            onCommit={(v) => edit((d) => { d.runtime.results.save_interval_sec = Math.max(1, num(v)) * 60; }, "기록 이미지 저장 간격 변경")} />
        </Field>
      </div>
    </div>
  );
}

export function LampFields() {
  const { cfg, edit } = useCfg();
  const ind = cfg.indicator;
  return (
    <div className="stack gap-half">
      <Check label="만공등 제어 사용" sub="판정할 수 없을 때는 보내지 않아 마지막 색 유지"
        checked={ind.enabled} onChange={(v) => edit((d) => { d.indicator.enabled = v; }, v ? "만공등 제어 켬" : "만공등 제어 끔")} />
      <div className="form-grid form-grid--2">
        <Field label="같은 색 다시 보내기 (초)">
          <TextInput mono type="number" step="10" value={ind.resend_sec}
            onCommit={(v) => edit((d) => { d.indicator.resend_sec = Math.max(10, num(v)); }, "만공등 재전송 주기 변경")} />
        </Field>
      </div>
      <span className="meta">빈칸이 여러 종류면 위쪽 종류의 색을 켭니다. 화살표로 순서를 바꿉니다.</span>
      {lampOrder(cfg).map((t, i, list) => (
        <div key={t.id} className="lamp-row">
          <span className="lamp-row__rank meta">{i + 1}순위</span>
          <span className="row gap-half">
            <button type="button" className="btn btn--ghost btn--icon" aria-label={`${t.name} 순위 올리기`} disabled={i === 0}
              onClick={() => edit((d) => { d.indicator.priority = moved(list.map((x) => x.id), i, -1); }, `만공등 순위: ${t.name} 올림`)}>▲</button>
            <button type="button" className="btn btn--ghost btn--icon" aria-label={`${t.name} 순위 내리기`} disabled={i === list.length - 1}
              onClick={() => edit((d) => { d.indicator.priority = moved(list.map((x) => x.id), i, 1); }, `만공등 순위: ${t.name} 내림`)}>▼</button>
          </span>
          <span className="lamp-row__name">{t.name}</span>
          <div role="radiogroup" aria-label={`${t.name} 빈칸 색`} className="row row--wrap gap-1">
            {INDICATOR_COLORS.map((c) => (
              <button key={c.id} type="button" role="radio" aria-checked={t.color_available === c.id} aria-label={c.name} title={c.name}
                className="swatch" onClick={() => edit((d) => {
                  const x = d.slot_types.find((s) => s.id === t.id);
                  if (x) x.color_available = c.id;
                }, `${t.name} 만공등 → ${c.name}`)}>
                <span className="swatch__fill" style={{ background: c.hex }} />
              </button>
            ))}
          </div>
        </div>
      ))}
      <div className="lamp-row">
        <span className="lamp-row__rank meta">항상</span>
        <span className="lamp-row__pad" aria-hidden="true" />
        <span className="lamp-row__name">만차</span>
        <span className="meta row">
          <span className="swatch__fill" style={{ background: FULL_LAMP.hex }} />{FULL_LAMP.name} (고정)
        </span>
      </div>
    </div>
  );
}

// IDIS 카메라 (Web API v1.6): 만공등 ledControl. type=internal 카메라 내장 LED (외부 등은 type=external)
const IDIS_LED_URL = "http://{ip}:{port}/cgi-bin/webSetup.cgi?action=ledControl&mode=0&type=internal&color={color_hex}";

// IDIS 카메라 (Web API v1.6): streamIndex 1 은 동영상 전용이라 스냅샷이 안 된다
const NEW_PROFILE: CameraProfile = {
  snapshot_url: "http://{ip}:{port}/cgi-bin/webSetup.cgi?action=videoStreamSnapshot&mode=1&streamIndex=2&channel={channel}",
  auth: "digest", user: "admin", password: "", lenses: 2, views: [[0, 0, 1, 1]],
  led_url: IDIS_LED_URL,
};
const pct = (x: number) => `${Math.round(x * 1000) / 10}`;

export function ProfilesFields() {
  const { cfg, edit, toast } = useCfg();
  const [newName, setNewName] = useState("");
  const rename = (from: string, to: string) => {
    const n = to.trim();
    if (!n || n === from) return;
    if (cfg.camera_profiles[n]) return toast("같은 이름의 프로필이 있습니다");
    edit((d) => {
      d.camera_profiles = Object.fromEntries(Object.entries(d.camera_profiles).map(([k, v]) => [k === from ? n : k, v]));
      for (const c of d.cameras) if (c.profile === from) c.profile = n;
      if (d.camera_profiles[n].password === MASK) d.camera_profiles[n].password = "";
    }, `프로필 이름 → ${n}`);
    if (cfg.camera_profiles[from].password === MASK) toast("이름을 바꿨으니 공통 비밀번호를 다시 입력하세요", 4000);
  };
  const setP = (name: string, fn: (p: CameraProfile) => void, note: string) =>
    edit((d) => { fn(d.camera_profiles[name]); }, note);

  return (
    <>
      {Object.entries(cfg.camera_profiles).map(([name, p]) => {
        const used = cfg.cameras.filter((c) => c.profile === name).length;
        return (
          <div key={name} className="profile">
            <div className="profile__head">
              <span className="strong">{name}</span>
              <span className="meta">카메라 {used}대 사용 중</span>
              <span className="spacer" />
              <button type="button" className="btn btn--danger" disabled={used > 0} title={used ? "사용 중인 프로필은 삭제할 수 없습니다" : undefined}
                onClick={() => edit((d) => { delete d.camera_profiles[name]; }, `프로필 ${name} 삭제`)}>삭제</button>
            </div>
            <div className="profile__body">
              <div className="form-grid form-grid--2 profile__fields">
                <Field label="이름"><TextInput value={name} onCommit={(v) => rename(name, v)} /></Field>
                <Field label="렌즈 수 · 렌즈마다 사진을 따로 받음">
                  <select className="select" value={p.lenses} onChange={(e) => setP(name, (x) => { x.lenses = Number(e.target.value); }, "렌즈 수 변경")}>
                    {[1, 2, 3, 4].map((n) => <option key={n} value={n}>{n}개</option>)}
                  </select>
                </Field>
                <Field label="스냅샷 주소 · {ip}, {port}에 카메라 값, {channel}에 렌즈 번호(1부터, 0부터는 {channel0})가 들어감" className="span-2">
                  <TextInput mono value={p.snapshot_url} onCommit={(v) => setP(name, (x) => { x.snapshot_url = v.trim(); }, "스냅샷 주소 변경")} />
                </Field>
                <Field label="만공등 주소 · {ip}, {port}, {controller_ip}(카메라의 컨트롤러 IP), {color}(색 이름), {color_hex}(0xRRGGBB), {rgb}(RRGGBB) · IDIS 외부 등은 type=external" className="span-2">
                  <TextInput mono value={p.led_url} onCommit={(v) => setP(name, (x) => { x.led_url = v.trim(); }, "만공등 주소 변경")} />
                </Field>
                <Field label="인증">
                  <select className="select" value={p.auth} onChange={(e) => setP(name, (x) => { x.auth = e.target.value as CameraProfile["auth"]; }, "인증 방식 변경")}>
                    <option value="digest">다이제스트 (Digest)</option>
                    <option value="basic">기본 (Basic)</option>
                    <option value="none">인증 없음</option>
                  </select>
                </Field>
                <Field label="공통 사용자"><TextInput value={p.user} onCommit={(v) => setP(name, (x) => { x.user = v; }, "공통 사용자 변경")} /></Field>
                <Field label="공통 비밀번호"><PasswordInput value={p.password} onCommit={(v) => setP(name, (x) => { x.password = v; }, v ? "공통 비밀번호 변경" : "공통 비밀번호 지움")} /></Field>
                <ViewsFields profile={p} onChange={(views) => setP(name, (x) => { x.views = views; }, "분석 영역 변경")} />
              </div>
            </div>
          </div>
        );
      })}
      <div className="row row--wrap">
        <input className="input input--name" placeholder="새 프로필 이름" value={newName} onChange={(e) => setNewName(e.target.value)} />
        <button type="button" className="btn btn--soft" onClick={() => {
          const n = newName.trim();
          if (!n || cfg.camera_profiles[n]) return toast("이름을 확인하세요");
          edit((d) => { d.camera_profiles[n] = structuredClone(NEW_PROFILE); }, `프로필 ${n} 추가`);
          setNewName("");
        }}><Icon name="plus" size={14} />프로필 추가</button>
      </div>
    </>
  );
}

const isFullView = (views: CameraProfile["views"]) =>
  views.length === 1 && views[0].every((v, i) => Math.abs(v - [0, 0, 1, 1][i]) < 1e-6);

/** 분석 영역 바로 고르기. 4분할은 어안 카메라의 쿼드뷰(한 사진에 펼친 화면 4개) */
const VIEW_PRESETS: { name: string; views: CameraProfile["views"] }[] = [
  { name: "전체", views: [[0, 0, 1, 1]] },
  { name: "좌우 2분할", views: [[0, 0, 0.5, 1], [0.5, 0, 0.5, 1]] },
  { name: "4분할 (어안 쿼드뷰)", views: [[0, 0, 0.5, 0.5], [0.5, 0, 0.5, 0.5], [0, 0.5, 0.5, 0.5], [0.5, 0.5, 0.5, 0.5]] },
];

/**
 * 분석 영역: 보통은 렌즈 사진 전체라 접어 둔다. 한 사진에 화면이 여러 개 들어오는 카메라
 * (2분할 출력, 어안 카메라의 여러 화면 보기 등)만 나눈다. 나눠 둔 프로필은 펼쳐서 보인다.
 */
function ViewsFields({ profile, onChange }: { profile: CameraProfile; onChange: (views: CameraProfile["views"]) => void }) {
  const { toast } = useCfg();
  const full = isFullView(profile.views);
  return (
    <details className="more span-2" open={!full}>
      <summary className="more__head">
        분석 영역 <span className="meta">· {full ? "렌즈 사진 전체" : `렌즈마다 ${profile.views.length}개로 나눔`}</span>
      </summary>
      <div className="more__body">
        <span className="meta">한 사진에 화면이 여러 개 들어오는 카메라(2분할 출력, 어안 카메라의 쿼드뷰 등)만 나눕니다. 영역마다 따로 모델에 넣어 차가 더 크게 들어가고, 화면 표시와 선은 사진 전체 그대로입니다.</span>
        <span className="row row--wrap gap-1">
          {VIEW_PRESETS.map((pr) => (
            <button key={pr.name} type="button" className="btn btn--ghost" onClick={() => onChange(pr.views)}>{pr.name}</button>
          ))}
        </span>
        <div className="more__row">
          <Field label="렌즈 사진 대비 % (x,y,가로,세로; …)" className="more__field">
            <TextInput mono value={profile.views.map((v) => v.map(pct).join(",")).join("; ")} onCommit={(v) => {
              const views = v.split(";").map((s) => s.trim()).filter(Boolean).map((s) => s.split(",").map((n) => Number(n) / 100));
              const bad = !views.length || views.some((x) => x.length !== 4 || x.some(Number.isNaN)
                || x[0] < 0 || x[1] < 0 || x[2] <= 0 || x[3] <= 0 || x[0] + x[2] > 1.0001 || x[1] + x[3] > 1.0001);
              if (bad) return toast("예: 0,0,100,100 (전체) · 0,0,50,100; 50,0,50,100 (좌우 2분할)");
              onChange(views as CameraProfile["views"]);
            }} />
          </Field>
          <ViewsPreview profile={profile} />
        </div>
      </div>
    </details>
  );
}

/** 렌즈 사진(화면의 렌즈 자리와 같은 4:3으로 표시) 안의 분석 영역 */
function ViewsPreview({ profile }: { profile: CameraProfile }) {
  const [rw, rh] = [1600, 1200];
  return (
    <div className="views-preview stack gap-1-5">
      <span className="meta">렌즈 {profile.lenses}개 × 분석 영역 {profile.views.length}개</span>
      <svg viewBox={`0 0 ${rw} ${rh}`} role="img" aria-label="렌즈 사진 안의 분석 영역"
        className="views-preview__svg" style={{ aspectRatio: `${rw} / ${rh}` }}>
        {profile.views.map((v, i) => (
          <g key={i}>
            <rect x={v[0] * rw} y={v[1] * rh} width={v[2] * rw} height={v[3] * rh} fill="var(--view-fill)" stroke="var(--view-line)" strokeWidth={rw / 200} />
            <text x={(v[0] + v[2] / 2) * rw} y={(v[1] + v[3] / 2) * rh} fill="var(--media-veil-text)" fontSize={rw / 20} textAnchor="middle" dominantBaseline="central">{i + 1}</text>
          </g>
        ))}
      </svg>
    </div>
  );
}

export function FileFields() {
  const { reload, toast } = useCfg();
  const fileRef = useRef<HTMLInputElement>(null);
  const onFile = async (e: ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0];
    e.target.value = "";
    if (!f) return;
    try {
      const data = JSON.parse(await f.text());
      const kept = keepSavedPasswords(data, await api.config());
      const note = kept ? `\n비밀번호가 없는 카메라·프로필 ${kept}개는 지금 비밀번호를 그대로 씁니다.` : "";
      if (!window.confirm(`가져온 설정으로 지금 설정을 모두 덮어쓰고 바로 저장합니다. 계속할까요?${note}`)) return;
      await api.saveConfig(data);
      await reload();
      const miss = missingPasswords(await api.config());
      const more = miss.length > 4 ? ` 외 ${miss.length - 4}곳` : "";
      toast(miss.length ? `가져왔습니다. 비밀번호를 넣어야 할 곳: ${miss.slice(0, 4).join(", ")}${more}` : "가져왔습니다", miss.length ? 10000 : 2400);
    } catch (err) {
      toast(`가져오기 실패: ${(err as Error).message}`, 5000);
    }
  };
  return (
    <div className="row row--wrap">
      <a className="btn" href={api.exportUrl()} title="카메라 비밀번호는 빠집니다. 비밀번호까지 옮기려면 SSH 로 config.json 을 복사">내보내기</a>
      <a className="btn" href={api.imagesZipUrl()} title="렌즈별 최신 원본 사진과 판정 상태(status.json)">현재 이미지 내려받기 (ZIP)</a>
      <span className="spacer" />
      <button type="button" className="btn btn--danger" onClick={() => fileRef.current?.click()}>가져오기…</button>
      <input ref={fileRef} type="file" accept=".json,application/json" hidden onChange={onFile} />
    </div>
  );
}
