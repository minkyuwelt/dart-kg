// 회사 고르는 상자: 지주별 optgroup, 첫 줄은 "모든 회사"나 "고르세요" 같은 빈 선택. 변화 리포트·회사 페이지가 같이 쓴다 (코드 리뷰 B7)
import type { CorpGroup } from "../hooks/useCorps";

export default function CorpSelect({ id, value, emptyLabel, groups, onChange }: {
  id: string; value: string; emptyLabel: string; groups: CorpGroup[]; onChange: (corpCode: string) => void;
}) {
  return (
    <select id={id} value={value} onChange={(e) => onChange(e.target.value)}>
      <option value="">{emptyLabel}</option>
      {groups.map(({ holding, subs }) => (
        <optgroup key={holding.corp_code} label={holding.corp_name}>
          <option value={holding.corp_code}>{holding.corp_name}</option>
          {subs.map((c) => <option key={c.corp_code} value={c.corp_code}>{c.corp_name}</option>)}
        </optgroup>
      ))}
    </select>
  );
}
