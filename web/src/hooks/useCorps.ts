// 수집 대상 회사 목록(/corps)과 지주별 묶음. 세 페이지가 같은 목록을 같은 꼴로 쓴다 (코드 리뷰 B7).
import { useEffect, useMemo, useState } from "react";
import { corps, type Corp } from "../api";

export type CorpGroup = { holding: Corp; subs: Corp[] };

/** 지주 먼저, 그 아래 자회사 — API 순서(role DESC, 이름순)를 지주별로 묶는다 */
export function groupCorps(list: Corp[]): CorpGroup[] {
  return list.filter((c) => c.role === "holding").map((h) => ({ holding: h, subs: list.filter((c) => c.parent_corp_code === h.corp_code) }));
}

/** 회사 목록. 못 받으면 빈 목록(화면은 목록 없이도 동작한다) */
export function useCorps(): { corps: Corp[]; groups: CorpGroup[] } {
  const [list, setList] = useState<Corp[]>([]);
  useEffect(() => {
    const c = new AbortController();
    corps(c.signal).then(setList).catch(() => setList([]));
    return () => c.abort();
  }, []);
  const groups = useMemo(() => groupCorps(list), [list]);
  return { corps: list, groups };
}
