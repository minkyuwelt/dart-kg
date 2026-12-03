// API 한 번 부르기의 공통 틀: 조건(key)이 바뀌면 다시 받고, 떠난 요청은 끊고(AbortController), 오류는 한 문구로.
// 세 페이지가 같은 모양으로 쓰던 useEffect+useState 묶음을 하나로 (코드 리뷰 B7).
import { useEffect, useState } from "react";
import { ApiError, API_URL } from "../api";

/** ApiError면 서버가 준 문구와 상태 코드, 아니면 "서버에 닿지 못함" */
export function errorText(e: unknown): string {
  return e instanceof ApiError ? `${e.message} (${e.status})` : `API에 닿지 못했습니다. ${API_URL}에 서버가 떠 있는지 확인하세요.`;
}

type Loaded<T> = { key: string; data: T | null; error: string | null };

/**
 * fetcher를 key가 바뀔 때마다 부른다. fetcher가 null이면 부르지 않는다(아직 고른 것이 없을 때).
 * - loading: 지금 key의 결과가 아직 안 온 상태
 * - keepPrevious: 받는 동안 이전 key의 결과를 그대로 두어 화면이 흐려진 채 남는다(변화 리포트). 끄면 비운다(회사 페이지)
 */
export function useApi<T>(fetcher: ((signal: AbortSignal) => Promise<T>) | null, key: string, opts: { keepPrevious?: boolean } = {}) {
  const [loaded, setLoaded] = useState<Loaded<T>>({ key: "", data: null, error: null });
  // fetcher는 렌더마다 새 함수라 의존성에 넣지 않는다. 다시 받는 기준은 key만이고, key가 바뀐 그 렌더의 fetcher가 쓰인다
  // (fetcher가 보는 값은 모두 key에 들어 있어야 한다)
  const enabled = fetcher !== null;
  useEffect(() => {
    if (!fetcher) return;
    const c = new AbortController();
    fetcher(c.signal)
      .then((d) => setLoaded({ key, data: d, error: null }))
      .catch((e: unknown) => {
        if (c.signal.aborted) return;
        setLoaded({ key, data: null, error: errorText(e) });
      });
    return () => c.abort();
  }, [key, enabled]);   // eslint-disable-line react-hooks/exhaustive-deps
  const current = loaded.key === key;
  return {
    loading: enabled && !current,
    data: opts.keepPrevious || current ? loaded.data : null,
    error: current ? loaded.error : null,
  };
}
