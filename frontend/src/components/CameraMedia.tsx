import { useEffect, useRef, useState, type KeyboardEvent as RKeyboardEvent, type PointerEvent as RPointerEvent, type ReactNode } from "react";
import type { Point, Rect, Slot } from "../api/types";
import { slotType, type SlotState } from "../lib/domain";

export type ColorMode = "state" | "type";

export interface EditHandlers {
  adding: boolean;
  /** 다음에 그을 칸 번호 (추가 중 안내용) */
  nextNo?: number | null;
  onAdd: (lens: number, a: Point, b: Point) => void;
  onMove: (no: number, end: 0 | 1, p: Point) => void;
  /** 선 가운데를 끌어 두 끝점을 함께 옮김 */
  onMoveLine: (no: number, line: [Point, Point]) => void;
  onMoveEnd: (no: number) => void;
  onDelete: (no: number) => void;
  onCancelAdd: () => void;
}

export interface MediaProps {
  /** 렌즈 사진의 원래 크기 (픽셀). 선·박스 좌표(비율)를 화면에 맞게 환산한다 */
  size: [number, number];
  /** 화면에 보이는 영역 (렌즈 사진 대비 비율) = 분석 영역 전체 */
  bbox: Rect;
  /** 이 영상의 렌즈 번호 (선 추가 시 칸에 기록) */
  lens: number;
  /** 이 렌즈의 칸 */
  slots: Slot[];
  states: (no: number) => SlotState;
  imageSrc: string | null;
  message?: string | null;
  dimMessage?: boolean;
  colorMode: ColorMode;
  selectedNo?: number | null;
  onSelect?: (no: number) => void;
  edit?: EditHandlers;
  /** 이 렌즈의 검출 박스 [x1, y1, x2, y2, score] (비율) */
  dets?: [number, number, number, number, number][];
  /** 분석 영역 경계 (점선) */
  views?: Rect[];
  overlay?: ReactNode;
  /** 렌즈가 여러 개일 때 영상 구석에 붙는 이름 */
  lensTag?: string | null;
  /** 작은 영상 (모니터링 카드): 칸 번호를 작게 그리고, 서로 겹칠 만큼 빽빽하면 번호는 빼고 선만 (번호는 칸 칩에) */
  compact?: boolean;
  label: string;
}

const FREE_DASH = "10 6";

function lineColor(mode: ColorMode, slot: Slot, st: SlotState): string {
  if (mode === "type") return slotType(slot.type).color;
  return st === true ? "var(--occ)" : st === false ? "var(--free)" : "var(--unj)";
}

/**
 * 렌즈 영상 하나 위에 칸 선분을 그린다. edit 를 주면 선 추가·끝점 끌기·삭제가 된다.
 * 설정 좌표는 렌즈 사진 대비 비율이고, 안에서는 사진 픽셀로 바꿔 그린다 (가로세로 비율이 그대로 보이게).
 */
export function CameraMedia(props: MediaProps) {
  const { size, bbox, lens, slots, states, imageSrc, message, dimMessage, colorMode, selectedNo, onSelect, edit, dets, views, overlay, lensTag, compact, label } = props;
  const [W, H] = size;
  const [x0, y0, bw, bh] = [bbox[0] * W, bbox[1] * H, bbox[2] * W, bbox[3] * H];
  const P = (p: Point): Point => [p[0] * W, p[1] * H];
  const wrap = useRef<HTMLDivElement>(null);
  const svg = useRef<SVGSVGElement>(null);
  const [px, setPx] = useState(1); // 화면 1px 이 기준 좌표로 몇인지
  // 끝점 끌기(end 0·1) 또는 선 통째로 끌기(line: 잡은 점과 원래 두 끝점)
  const drag = useRef<{ no: number; end: 0 | 1 | "line"; moved: boolean; from?: Point; orig?: [Point, Point] } | null>(null);
  const [pending, setPending] = useState<Point | null>(null);
  const [hover, setHover] = useState<Point | null>(null);

  useEffect(() => {
    const el = wrap.current;
    if (!el) return;
    const ro = new ResizeObserver(() => el.clientWidth && setPx(bw / el.clientWidth));
    ro.observe(el);
    return () => ro.disconnect();
  }, [bw]);

  useEffect(() => {
    if (!edit?.adding) {
      setPending(null);
      setHover(null);
    }
  }, [edit?.adding]);

  const toRef = (e: { clientX: number; clientY: number }): Point => {
    const s = svg.current!;
    const pt = s.createSVGPoint();
    pt.x = e.clientX;
    pt.y = e.clientY;
    const p = pt.matrixTransform(s.getScreenCTM()!.inverse());
    const cx = Math.min(x0 + bw, Math.max(x0, p.x));
    const cy = Math.min(y0 + bh, Math.max(y0, p.y));
    return [Math.round((cx / W) * 1e4) / 1e4, Math.round((cy / H) * 1e4) / 1e4];
  };

  const onPointerDown = (e: RPointerEvent<SVGSVGElement>) => {
    if (!edit?.adding) return;
    const p = toRef(e);
    if (!pending) {
      setPending(p);
      setHover(p);
    } else {
      edit.onAdd(lens, pending, p);
      setPending(null);
      setHover(null);
    }
  };
  const onPointerMove = (e: RPointerEvent<SVGSVGElement>) => {
    const d = drag.current;
    if (d && edit) {
      d.moved = true;
      if (d.end === "line" && d.from && d.orig) edit.onMoveLine(d.no, shiftLine(d.orig, d.from, toRef(e)));
      else if (d.end !== "line") edit.onMove(d.no, d.end, toRef(e));
    } else if (pending) setHover(toRef(e));
  };
  // 선 통째로 옮기기: 잡은 점에서 움직인 만큼 두 끝점을 옮기되, 렌즈 영역(bbox) 밖으로는 못 나가게 이동량을 자른다
  const shiftLine = ([a, b]: [Point, Point], from: Point, to: Point): [Point, Point] => {
    const [lx, ly, hx, hy] = [bbox[0], bbox[1], bbox[0] + bbox[2], bbox[1] + bbox[3]];
    const dx = Math.min(hx - Math.max(a[0], b[0]), Math.max(lx - Math.min(a[0], b[0]), to[0] - from[0]));
    const dy = Math.min(hy - Math.max(a[1], b[1]), Math.max(ly - Math.min(a[1], b[1]), to[1] - from[1]));
    const r = (v: number) => Math.round(v * 1e4) / 1e4;
    return [[r(a[0] + dx), r(a[1] + dy)], [r(b[0] + dx), r(b[1] + dy)]];
  };
  const endDrag = () => {
    if (drag.current?.moved && edit) edit.onMoveEnd(drag.current.no);
    drag.current = null;
  };
  const grab = (no: number, end: 0 | 1) => (e: RPointerEvent<SVGCircleElement>) => {
    e.stopPropagation();
    svg.current?.setPointerCapture(e.pointerId);
    drag.current = { no, end, moved: false };
    onSelect?.(no);
  };
  const grabLine = (s: Slot) => (e: RPointerEvent<SVGLineElement>) => {
    if (edit?.adding) return;
    e.stopPropagation();
    onSelect?.(s.no);
    if (!edit) return;
    svg.current?.setPointerCapture(e.pointerId);
    drag.current = { no: s.no, end: "line", moved: false, from: toRef(e), orig: [s.line[0], s.line[1]] };
  };
  const onKeyDown = (e: RKeyboardEvent) => {
    if (!edit) return;
    if (e.key === "Escape") edit.onCancelAdd();
    if ((e.key === "Delete" || e.key === "Backspace") && selectedNo != null) {
      e.preventDefault();
      edit.onDelete(selectedNo);
    }
  };

  const u = px; // 화면 px → 사진 픽셀
  // 칸 번호 상자 (화면 px). 선 가운데에서 오른쪽으로 off 만큼
  const tag = compact ? { font: 11, h: 15, ch: 7, pad: 6, off: 12 } : { font: 12, h: 18, ch: 8, pad: 10, off: 22 };
  const tagAt = (s: Slot) => {
    const [[ax, ay], [bx, by]] = [P(s.line[0]), P(s.line[1])];
    return { x: (ax + bx) / 2 + tag.off * u, y: (ay + by) / 2, w: (String(s.no).length * tag.ch + tag.pad) * u };
  };
  const tags = slots.map(tagAt);
  const crowded = !!compact && tags.some((a, i) => tags.some((b, j) => j > i
    && Math.abs(a.x - b.x) < (a.w + b.w) / 2 && Math.abs(a.y - b.y) < tag.h * u));
  // 받은 원본 전체 중 분석 영역만 보이게 (서버에서 다시 자르지 않는다)
  const imgBox = { width: `${100 / bbox[2]}%`, height: `${100 / bbox[3]}%`, left: `${(-bbox[0] / bbox[2]) * 100}%`, top: `${(-bbox[1] / bbox[3]) * 100}%` };
  return (
    <div ref={wrap} className="media" style={{ aspectRatio: `${bw} / ${bh}` }}>
      {imageSrc && <img className="media__img" style={imgBox} src={imageSrc} alt="" draggable={false} />}
      <svg ref={svg} className="media__svg" viewBox={`${x0} ${y0} ${bw} ${bh}`} preserveAspectRatio="none"
        role="img" aria-label={label} tabIndex={edit ? 0 : undefined}
        style={{ cursor: edit?.adding ? "crosshair" : "default" }}
        onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={endDrag} onPointerCancel={endDrag}
        onKeyDown={onKeyDown}>
        {/* 분석 영역 경계 (2개 이상일 때). 좌우·4분할 모두 보이게 영역마다 테두리 */}
        {views && views.length > 1 && views.map((v, i) => (
          <rect key={i} x={v[0] * W} y={v[1] * H} width={v[2] * W} height={v[3] * H} fill="none"
            stroke="var(--media-line)" strokeWidth={u} strokeDasharray={`${4 * u} ${4 * u}`} />
        ))}
        {dets?.map((d, i) => (
          <rect key={i} x={d[0] * W} y={d[1] * H} width={(d[2] - d[0]) * W} height={(d[3] - d[1]) * H} fill="none"
            stroke="var(--media-det)" strokeWidth={1.5 * u} />
        ))}
        {slots.map((s) => {
          const st = states(s.no);
          const color = lineColor(colorMode, s, st);
          const sel = s.no === selectedNo;
          const [[ax, ay], [bx, by]] = [P(s.line[0]), P(s.line[1])];
          const w = (sel ? 6 : edit ? 4.5 : st == null ? 2.5 : 4) * u;
          const dash = colorMode === "state" && st === false ? FREE_DASH.split(" ").map((n) => Number(n) * u).join(" ") : undefined;
          const { x: mx, y: my, w: tw } = tagAt(s);
          const th = tag.h * u;
          return (
            <g key={s.no}>
              {sel && <line x1={ax} y1={ay} x2={bx} y2={by} stroke="var(--media-fg)" strokeWidth={w + 5 * u} strokeLinecap="round" />}
              <line x1={ax} y1={ay} x2={bx} y2={by} stroke={color} strokeWidth={w} strokeLinecap="round" strokeDasharray={dash} />
              {(onSelect || edit) && (
                <line x1={ax} y1={ay} x2={bx} y2={by} stroke="transparent" strokeWidth={16 * u}
                  style={{ cursor: edit && !edit.adding ? "move" : "pointer" }} onPointerDown={grabLine(s)} />
              )}
              {!crowded && (
                <g style={{ cursor: onSelect ? "pointer" : "default" }}
                  onPointerDown={(e) => { if (onSelect && !edit?.adding) { e.stopPropagation(); onSelect(s.no); } }}>
                  <rect x={mx - tw / 2} y={my - th / 2} width={tw} height={th} rx={4 * u}
                    fill="var(--media-tag)" stroke={sel ? "var(--media-fg)" : "none"} strokeWidth={u} />
                  <text className="slot-tag" x={mx} y={my} fontSize={tag.font * u} textAnchor="middle" dominantBaseline="central">{s.no}</text>
                </g>
              )}
              {edit && !edit.adding && ([0, 1] as const).map((end) => (
                <circle key={end} cx={s.line[end][0] * W} cy={s.line[end][1] * H} r={6 * u} fill="var(--media-fg)" stroke={color} strokeWidth={2.5 * u}
                  style={{ cursor: "grab" }} onPointerDown={grab(s.no, end)} />
              ))}
            </g>
          );
        })}
        {pending && hover && (
          <>
            <line x1={pending[0] * W} y1={pending[1] * H} x2={hover[0] * W} y2={hover[1] * H} stroke="var(--draft-line)" strokeWidth={3 * u}
              strokeDasharray={`${6 * u} ${4 * u}`} />
            <circle cx={pending[0] * W} cy={pending[1] * H} r={6 * u} fill="var(--draft-line)" />
          </>
        )}
      </svg>
      {lensTag && <span className="media__lens">{lensTag}</span>}
      {message && <div className={`media__msg${dimMessage ? " media__msg--dim" : ""}`}>{message}</div>}
      {overlay}
      {edit?.adding && (
        <div className="media__hint">
          {edit.nextNo != null ? `${edit.nextNo}번 칸 · ` : ""}
          {pending ? "두 번째 점을 클릭하세요" : "첫 번째 점을 클릭하세요"} · Esc 로 추가 끝내기
        </div>
      )}
    </div>
  );
}
