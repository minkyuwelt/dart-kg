// 지주 네 곳과 자회사 59곳을 다 펼쳐 보이는 지도. 자회사 칩을 누르면 회사 페이지.
// 두 꼴: "map"(질문 시작 화면 — 지주 네 칸, 칸 머리는 남색 띠에 자회사 수), "list"(회사 페이지 — 지주 한 줄에 자회사 칩). 데이터와 동작은 같다 (코드 리뷰 B7)
import { Link } from "react-router-dom";
import type { CorpGroup } from "../hooks/useCorps";
import s from "./groupmap.module.css";

export default function GroupMap({ groups, variant }: { groups: CorpGroup[]; variant: "map" | "list" }) {
  const v = variant === "map" ? { root: s.map, group: s.group, name: s.groupName, subs: s.groupSubs } : { root: s.pick, group: s.pickGroup, name: s.pickHolding, subs: s.pickSubs };
  return (
    <div className={v.root}>
      {groups.map(({ holding, subs }) => (
        <div key={holding.corp_code} className={v.group}>
          <Link to={`/corps/${holding.corp_code}`} className={v.name}>
            {holding.corp_name}
            {variant === "map" && <span className={s.groupN}>{subs.length}</span>}
          </Link>
          <div className={v.subs}>
            {subs.map((c) => <Link key={c.corp_code} to={`/corps/${c.corp_code}`}>{c.corp_name}</Link>)}
          </div>
        </div>
      ))}
    </div>
  );
}
