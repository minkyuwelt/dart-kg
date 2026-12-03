// 회사 페이지 (0013 세 번째 페이지). 회사 하나를 고르면 기준일의 임원·최대주주·출자·겸직 표 자리와 지분 추이를 한 장으로.
// API(/corps/{corp_code})가 한 번에 주는 것을 그대로 표로 보여 준다. 화면이 하는 것은 숫자 표기(원 → 억 원)와 "분기 행 접기"뿐.
// 돕는 질문(usecases 2절): 1 그 시점 대표·최대주주, 6 이 자회사의 지분율·장부가액이 해마다 어떻게 변했나, 3 겸직, 11 재무 숫자 추이(0015).
// 재무 표는 따로 받는다(/corps/{corp_code}/financials) — 기준일과 상관없는 연도별 숫자라, 기준일을 바꿔도 다시 받지 않는다.
import { useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { corpPage, financials, type ConcurrentPosition, type CorpPage, type Executive, type Financials, type FsDiv, type Investment, type Ref, type Shareholder, type StakePoint } from "../api";
import CorpSelect from "../components/CorpSelect";
import DateChip from "../components/DateChip";
import GroupMap from "../components/GroupMap";
import { useApi } from "../hooks/useApi";
import { useCorps } from "../hooks/useCorps";
import s from "./corp.module.css";

const today = () => new Date().toISOString().slice(0, 10);

// 머리 판의 바로가기 순서 = 아래 표 순서. 표가 길어도 어디에 무엇이 몇 건인지 머리에서 먼저 보인다
const SECTIONS = [["financials", "재무"], ["stakes", "지분 추이"], ["shareholders", "최대주주"], ["executives", "임원"], ["concurrent_positions", "겸직 표 자리"], ["investments", "출자"]] as const;
type SectionId = (typeof SECTIONS)[number][0];
// 표 한 판에 처음 보이는 줄 수. 넘치면 "모두 보기"
const ROWS = 8;

// 원 → 읽기 쉬운 단위. 공시 숫자는 원 단위 정수라 억 원이면 소수 한 자리까지만
function won(v: number | null): string {
  if (v === null || v === undefined) return "—";
  const abs = Math.abs(v);
  if (abs >= 1e12) return `${(v / 1e12).toFixed(2)}조 원`;
  if (abs >= 1e8) return `${(v / 1e8).toFixed(1)}억 원`;
  if (abs >= 1e4) return `${Math.round(v / 1e4).toLocaleString()}만 원`;
  return `${v.toLocaleString()}원`;
}
const pct = (v: number | null) => (v === null || v === undefined ? "—" : `${v}%`);
const num = (v: number | null) => (v === null || v === undefined ? "—" : v.toLocaleString());

export default function CorpPageView() {
  const { corpCode = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const asOf = params.get("as_of") ?? today();

  const { corps: corpList, groups } = useCorps();
  // 회사·기준일이 바뀌면 다시 받는다. 다른 회사의 표가 남아 보이지 않게 받는 동안은 비운다(keepPrevious 없음)
  const { data, loading, error } = useApi(corpCode ? (signal) => corpPage(corpCode, asOf, signal) : null, `${corpCode}|${asOf}`);
  // 재무 표가 실패해도 페이지의 나머지는 보인다 — 오류는 재무 판 안에만
  const fin = useApi(corpCode ? (signal) => financials(corpCode, signal) : null, corpCode);

  function go(next: string) {
    navigate(`/corps/${next}${asOf !== today() ? `?as_of=${asOf}` : ""}`);
  }
  function setAsOf(v: string) {
    const p = new URLSearchParams(params);
    if (v && v !== today()) p.set("as_of", v);
    else p.delete("as_of");
    setParams(p, { replace: true });
  }

  return (
    <main>
      <div className={s.toolbar}>
        <div className="field">
          <label htmlFor="corp">회사</label>
          <CorpSelect id="corp" value={corpCode} emptyLabel="고르세요" groups={groups} onChange={go} />
        </div>
        <div className="field">
          <label htmlFor="as_of">기준일</label>
          <input id="as_of" type="date" value={asOf} max={today()} onChange={(e) => setAsOf(e.target.value)} />
        </div>
      </div>

      {!corpCode && corpList.length > 0 && (
        <section className="panel" aria-label="회사 고르기">
          <div className="panelHead"><h3>회사 <span className="panelCount">{corpList.length}</span></h3></div>
          <GroupMap groups={groups} variant="list" />
        </section>
      )}
      {!corpCode && corpList.length === 0 && <p className="muted">회사 목록을 불러오지 못했습니다. API 서버가 떠 있는지 확인하세요.</p>}

      {error && <p role="alert" className="alert">{error}</p>}
      {loading && !data && <p className="muted" aria-live="polite">불러오고 있습니다.</p>}

      {data && <Body data={data} fin={fin.data} finError={fin.error} />}
    </main>
  );
}

function Body({ data, fin, finError }: { data: CorpPage; fin: Financials | null; finError: string | null }) {
  const { corp } = data;
  const noOwnTable = data.executives.length === 0 && data.concurrent_positions.length > 0;
  // 지분 추이: 분기마다 한 줄이면 5년에 20줄. 기본은 12월 말(사업보고서) 행만, 단추로 분기까지
  const [quarters, setQuarters] = useState(false);
  const yearEnd = data.stake_history.filter((h) => h.stlm_dt.endsWith("-12-31"));
  const stakes = quarters || yearEnd.length === 0 ? data.stake_history : yearEnd;
  // 머리 판 바로가기의 건수. 지분 추이만 접힌 행 수(화면이 고른 것)이고 나머지는 응답 그대로
  const finRows = fin ? fin.fs_divs.CFS.length + fin.fs_divs.OFS.length : 0;
  const counts: Record<SectionId, number> = { financials: finRows, stakes: stakes.length, shareholders: data.shareholders.length, executives: data.executives.length,
                                              concurrent_positions: data.concurrent_positions.length, investments: data.investments.length };

  return (
    <div>
      <header className={`panel ${s.head}`}>
        <div className={s.headTitle}>
          <h2 className={s.corpName}>{corp.corp_name}</h2>
          <span className={corp.role === "holding" ? "chip" : "chip chipQuiet"}>{corp.role === "holding" ? "지주회사" : "직속 자회사"}</span>
          {corp.stock_code ? <span className="chip chipQuiet">상장 {corp.stock_code}</span> : <span className="chip chipQuiet">비상장</span>}
        </div>
        <dl className={s.facts}>
          {corp.role !== "holding" && (
            <div><dt>지주</dt><dd><Link to={`/corps/${corp.parent_corp_code}`}>{corp.parent_corp_name}</Link>{corp.stake_pct !== null ? <span className={s.factSub}> 지분 {corp.stake_pct}%</span> : null}</dd></div>
          )}
          <div>
            <dt>최신 정기보고서</dt>
            <dd>{corp.latest_report ? <><a href={corp.latest_report.url} target="_blank" rel="noreferrer">{corp.latest_report.report_nm}</a><span className={s.factSub}> 접수 {corp.latest_report.rcept_dt}</span></> : <span className="muted">없음 — 감사보고서만 내는 회사</span>}
              {corp.filing_gaps.map((g) => (
                <span key={g.last_period} className={s.factSub}><br />끊김 — <a href={g.url} target="_blank" rel="noreferrer">{g.label}</a></span>
              ))}
            </dd>
          </div>
          <div><dt>기준일</dt><dd>{data.as_of}</dd></div>
          <div><dt>고유번호</dt><dd className={s.factMono}>{corp.corp_code}</dd></div>
        </dl>
        <Structure data={data} />
        <nav className={s.jump} aria-label="이 페이지의 표">
          {SECTIONS.map(([id, label]) => (
            <a key={id} href={`#${id}`} className={counts[id] === 0 ? s.jumpOff : s.jumpOn}>{label} <b>{counts[id]}</b></a>
          ))}
        </nav>
        {data.in_filing_gap && (
          <p role="note" className={s.headNote}>
            {data.as_of}은 정기보고서가 없는 기간({data.in_filing_gap.label})이라, 아래 표가 비어 있거나 모자랍니다. 관계가 끝났다는 뜻이 아닙니다.
          </p>
        )}
        {noOwnTable && <p className={s.headNote}>임원·최대주주 표를 내지 않는 회사입니다. 지주 겸직 표의 자리만 있습니다.</p>}
      </header>

      <FinancialsTable fin={fin} error={finError} />
      <StakesTable data={data} stakes={stakes} yearEnd={yearEnd.length} quarters={quarters} onQuarters={() => setQuarters((q) => !q)} />
      <ShareholdersTable rows={data.shareholders} />
      <ExecutivesTable rows={data.executives} noOwnTable={noOwnTable} />
      <ConcurrentTable rows={data.concurrent_positions} />
      <InvestmentsTable rows={data.investments} />
    </div>
  );
}

// ----- 재무 표 (0015). 연도가 열이 아니라 행: 회사마다 연도 수가 다르고(2023~), 좁은 화면에서 가로로 넘치지 않게 -----

const ratio = (v: number | null) => (v === null || v === undefined ? "—" : `${(v * 100).toFixed(2)}%`);
const growth = (v: number | null) => (v === null || v === undefined ? "—" : `${v > 0 ? "+" : ""}${(v * 100).toFixed(1)}%`);

function FinancialsTable({ fin, error }: { fin: Financials | null; error: string | null }) {
  const [picked, setPicked] = useState<FsDiv | null>(null);
  if (error) {
    return <section id="financials" className="panel"><div className="panelHead"><h3>재무</h3></div><p role="alert" className="alert">{error}</p></section>;
  }
  if (!fin) {
    return <section id="financials" className="panel"><div className="panelHead"><h3>재무</h3></div><p className="panelEmpty">불러오고 있습니다.</p></section>;
  }
  const div: FsDiv | null = picked && fin.fs_divs[picked].length > 0 ? picked : fin.default_fs_div;
  const rows = div ? [...fin.fs_divs[div]].reverse() : [];   // 최근 연도가 위
  const divs = (["CFS", "OFS"] as FsDiv[]).filter((d) => fin.fs_divs[d].length > 0);
  const owners = rows.some((r) => r.roe_basis === "owners");
  const fromFrmtrm = rows.some((r) => r.prev_source === "frmtrm");
  return (
    <Section id="financials" title="재무" rows={rows} empty={fin.note ?? "재무 숫자가 없습니다."}
             note={`사업보고서 재무제표(OpenDART). ${fin.disclaimer}`}
             tools={divs.length > 1 && divs.map((d) => (
               <button key={d} type="button" className={`btnQuiet ${d === div ? "btnQuietOn" : ""}`} onClick={() => setPicked(d)} aria-pressed={d === div}>
                 {fin.fs_div_labels[d]}
               </button>
             ))}
             head={<tr><th>사업연도</th><th className="num">자산총계</th><th className="num">자본총계</th><th className="num">당기순이익</th>
                       <th className="num" title={fin.rules.roe}>ROE</th><th className="num" title={fin.rules.roa}>ROA</th>
                       <th className="num" title={fin.rules.equity_ratio}>자기자본비율</th><th className="num" title={fin.rules.net_income_growth}>순이익 증가</th>
                       <th className="num" title={fin.rules.asset_growth}>자산 증가</th><th>근거</th></tr>}
             row={(r) => (
               <tr key={`${r.fs_div}${r.bsns_year}`}>
                 <td className="strong nowrap">{r.bsns_year}{divs.length === 1 && <span className="dim"> {fin.fs_div_labels[r.fs_div]}</span>}</td>
                 <td className="num">{won(r.assets)}</td>
                 <td className="num">{won(r.equity)}</td>
                 <td className="num">{won(r.net_income)}</td>
                 <td className="num">{ratio(r.roe)}</td>
                 <td className="num">{ratio(r.roa)}</td>
                 <td className="num">{ratio(r.equity_ratio)}</td>
                 <td className="num">{growth(r.net_income_growth)}</td>
                 <td className="num">{growth(r.asset_growth)}</td>
                 <td className="nowrap">
                   <a href={r.url} target="_blank" rel="noreferrer">{r.rcept_no}</a>
                   {r.prev_url && <> · <a href={r.prev_url} target="_blank" rel="noreferrer" title="전년 값을 가져온 보고서">전년</a></>}
                 </td>
               </tr>
             )}
             footer={rows.length > 0 && (
               <p className={s.finNote}>
                 비율은 공시 숫자로 계산한 값입니다(평균은 당기 말·전기 말).{owners && " 연결 ROE의 분자는 지배주주 순이익입니다."}
                 {fromFrmtrm && " 전년 보고서가 없는 해는 그 보고서의 전기 숫자로 계산했습니다."} 부채비율·BIS·NPL은 재무제표 API에 없거나 금융사에 맞지 않아 넣지 않았습니다.
               </p>
             )} />
  );
}

// ----- 표 다섯. 하나가 표 하나이고, 열 순서·빈 문구·보조 단추를 각자 가진다 -----

function StakesTable({ data, stakes, yearEnd, quarters, onQuarters }: {
  data: CorpPage; stakes: StakePoint[]; yearEnd: number; quarters: boolean; onQuarters: () => void;
}) {
  const maxBook = Math.max(0, ...stakes.map((h) => h.book_value ?? 0));
  return (
    <Section id="stakes" title="지분 추이" rows={stakes} empty="출자 표에 이 회사가 없습니다."
             tools={yearEnd > 0 && yearEnd < data.stake_history.length && (
               <button type="button" className={`btnQuiet ${quarters ? "btnQuietOn" : ""}`} onClick={onQuarters} aria-pressed={quarters}>
                 분기 포함 {data.stake_history.length}건
               </button>
             )}
             head={<tr><th>기준일</th><th>출자한 회사</th><th>주식 종류</th><th className="num">주식 수</th><th className="num">지분율</th><th className="num">장부가액</th><th>근거</th></tr>}
             row={(h, i) => (
               <tr key={i}>
                 <td className="strong nowrap">{h.stlm_dt}</td>
                 <td><Link to={`/corps/${h.investor_corp_code}`}>{h.investor_corp_name}</Link></td>
                 <td className="dim">{h.share_class ?? "—"}</td>
                 <td className="num">{num(h.shares)}</td>
                 <td className="num">{pct(h.pct)}</td>
                 <td className="num"><Bar v={h.book_value} max={maxBook}>{won(h.book_value)}</Bar></td>
                 <td><Src r={h} /></td>
               </tr>
             )} />
  );
}

function ShareholdersTable({ rows }: { rows: Shareholder[] }) {
  return (
    <Section id="shareholders" title="최대주주와 특수관계인" rows={rows} empty="이 날짜에 유효한 최대주주 표가 없습니다."
             head={<tr><th>이름</th><th>관계</th><th>주식 종류</th><th className="num">주식 수</th><th className="num">지분율</th><th>근거</th></tr>}
             row={(h, i) => (
               <tr key={i}>
                 <td className="strong">{h.holder_corp_code ? <Link to={`/corps/${h.holder_corp_code}`}>{h.nm}</Link> : h.nm}</td>
                 <td className="dim">{h.relate ?? "—"}</td>
                 <td className="dim">{h.stock_knd ?? "—"}</td>
                 <td className="num">{num(h.shares)}</td>
                 <td className="num">{pct(h.pct)}</td>
                 <td><Src r={h} /></td>
               </tr>
             )} />
  );
}

function ExecutivesTable({ rows, noOwnTable }: { rows: Executive[]; noOwnTable: boolean }) {
  return (
    <Section id="executives" title="임원" rows={rows}
             empty={noOwnTable ? "임원 표가 없습니다. 아래 겸직 표 자리를 보세요." : "이 날짜에 유효한 임원 표가 없습니다."}
             head={<tr><th>이름</th><th>등기구분</th><th>직위</th><th>상근</th><th>담당</th><th>재임 시작</th><th>근거</th></tr>}
             row={(e, i) => (
               <tr key={i}>
                 <td className="strong nowrap">{e.nm}</td>
                 <td>{e.rgist_exctv_at ? <span className={e.rgist_exctv_at === "사외이사" ? "chip" : "chip chipQuiet"}>{e.rgist_exctv_at}</span> : "—"}</td>
                 <td>{e.ofcps ?? "—"}</td>
                 <td className="dim">{e.fte_at ?? "—"}</td>
                 <td className="dim">{e.chrg_job ?? "—"}</td>
                 <td className="dim nowrap">{e.tenure_start_on ?? "—"}</td>
                 <td><Src r={e} /></td>
               </tr>
             )} />
  );
}

function ConcurrentTable({ rows }: { rows: ConcurrentPosition[] }) {
  return (
    <Section id="concurrent_positions" title="지주 겸직 표의 자리" rows={rows} empty="지주 겸직 표에 이 회사 자리가 없습니다."
             note="지주 사업보고서의 계열회사 임원 겸직 현황 표에서."
             head={<tr><th>이름</th><th>직책</th><th>상근</th><th>선임</th><th>지주</th><th>사람 연결</th><th>근거</th></tr>}
             row={(c, i) => (
               <tr key={i}>
                 <td className="strong nowrap">{c.nm}</td>
                 <td>{c.ofcps ?? "—"}</td>
                 <td className="dim">{c.fte_at ?? "—"}</td>
                 <td className="dim nowrap">{c.appointed_on ?? c.appointed_raw ?? "—"}</td>
                 <td className="dim">{c.holding_corp_name}</td>
                 <td className="dim">{c.person_method_label}</td>
                 <td><Src r={c} /></td>
               </tr>
             )} />
  );
}

function InvestmentsTable({ rows }: { rows: Investment[] }) {
  return (
    <Section id="investments" title="타법인 출자" rows={rows} empty="이 날짜에 유효한 출자 표가 없습니다."
             head={<tr><th>출자 대상</th><th>목적</th><th>최초 취득</th><th className="num">주식 수</th><th className="num">지분율</th><th className="num">장부가액</th><th>근거</th></tr>}
             row={(v, i) => (
               <tr key={i}>
                 <td className="strong">{v.investee_corp_code ? <Link to={`/corps/${v.investee_corp_code}`}>{v.investee_name}</Link> : v.investee_name}</td>
                 <td className="dim">{v.invstmnt_purps ?? "—"}</td>
                 <td className="dim nowrap">{v.frst_acqs_de ?? "—"}</td>
                 <td className="num">{num(v.shares)}</td>
                 <td className="num">{pct(v.pct)}</td>
                 <td className="num">{won(v.book_value)}</td>
                 <td><Src r={v} /></td>
               </tr>
             )} />
  );
}

// 지배구조 그림: 지주 → 이 회사 → 이 회사가 출자한 회사(장부가액 큰 순 STRUCT_MAX곳). 선 위의 숫자는 지분율.
// 데이터는 이미 응답에 있는 것뿐(지주·지분, 출자 표). HTML 상자와 CSS 선으로 그려 좁은 화면에서는 세로로 쌓인다
const STRUCT_MAX = 6;
function Structure({ data }: { data: CorpPage }) {
  const { corp } = data;
  const kids = data.investments.slice(0, STRUCT_MAX);
  const rest = data.investments.length - kids.length;
  if (corp.role !== "holding" && !corp.parent_corp_code && kids.length === 0) return null;
  return (
    <div className={s.struct} aria-label="지배구조">
      {corp.parent_corp_code && (
        <>
          <Link to={`/corps/${corp.parent_corp_code}`} className={s.node}>{corp.parent_corp_name}</Link>
          <span className={s.edge}><span className={s.edgePct}>{corp.stake_pct !== null ? `${corp.stake_pct}%` : ""}</span></span>
        </>
      )}
      <span className={`${s.node} ${s.nodeSelf}`}>{corp.corp_name}</span>
      {kids.length > 0 && (
        <>
          <span className={s.edgeStub} />
          <ul className={s.kids}>
            {kids.map((v, i) => (
              <li key={i} className={s.kid}>
                <span className={s.kidPct}>{v.pct !== null ? `${v.pct}%` : ""}</span>
                {v.investee_corp_code ? <Link to={`/corps/${v.investee_corp_code}`} className={s.node}>{v.investee_name}</Link> : <span className={`${s.node} ${s.nodeOut}`}>{v.investee_name}</span>}
              </li>
            ))}
            {rest > 0 && <li className={s.kid}><span className={s.kidPct} /><a href="#investments" className={s.nodeMore}>+{rest}곳</a></li>}
          </ul>
        </>
      )}
    </div>
  );
}

// 숫자 아래 얇은 막대. 같은 표 안의 최댓값을 100으로. 한 종류 한 색이라 범례는 없다
function Bar({ v, max, children }: { v: number | null; max: number; children: React.ReactNode }) {
  const w = v && max > 0 ? Math.max(2, Math.round((v / max) * 100)) : 0;
  return (
    <span className={s.bar}>
      {children}
      <span className={s.barTrack} aria-hidden="true"><span className={s.barFill} style={{ width: `${w}%` }} /></span>
    </span>
  );
}

function Section<T>({ id, title, rows, empty, note, tools, head, row, footer }: {
  id: string; title: string; rows: T[]; empty: string; note?: string; tools?: React.ReactNode; head: React.ReactNode; row: (r: T, i: number) => React.ReactNode;
  footer?: React.ReactNode;
}) {
  // 줄이 많으면(임원 30명, 출자 60곳) 처음 ROWS줄만 보이고 나머지는 단추로 편다 — 페이지가 표 다섯 개라 하나가 길면 나머지가 안 보인다
  const [all, setAll] = useState(false);
  const shown = all || rows.length <= ROWS ? rows : rows.slice(0, ROWS);
  return (
    <section id={id} className="panel">
      <div className="panelHead">
        <h3>{title} <span className="panelCount">{rows.length}</span></h3>
        {note && <p className="panelNote">{note}</p>}
        {tools && <div className={s.tools}>{tools}</div>}
      </div>
      {rows.length === 0 ? (
        <p className="panelEmpty">{empty}</p>
      ) : (
        <div className="tblWrap">
          <table className="tbl">
            <thead>{head}</thead>
            <tbody>{shown.map(row)}</tbody>
          </table>
          {rows.length > ROWS && (
            <button type="button" className={s.more} onClick={() => setAll((a) => !a)} aria-expanded={all}>
              {all ? `처음 ${ROWS}줄만 보기` : `나머지 ${rows.length - ROWS}줄 더 보기`}
            </button>
          )}
        </div>
      )}
      {footer}
    </section>
  );
}

// 근거 공시 칩 (components/DateChip). 표 행의 두 칸(접수번호·url)만 넘긴다
function Src({ r }: { r: Pick<Ref, "source_rcept_no" | "url"> }) {
  return <DateChip rceptNo={r.source_rcept_no} url={r.url} />;
}
