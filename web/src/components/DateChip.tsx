// 근거 공시 칩: 접수번호 앞 8자리가 접수일이라 날짜로 보여 주고, 누르면 DART 뷰어. 질문 페이지 관계표와 회사 페이지 표가 같이 쓴다 (코드 리뷰 B7)
function fmtDate(rceptNo: string): string {
  const d = rceptNo.slice(0, 8);
  return `${d.slice(0, 4)}.${d.slice(4, 6)}.${d.slice(6, 8)}`;
}

export default function DateChip({ rceptNo, url }: { rceptNo: string; url: string }) {
  return <a className="chip chipQuiet" href={url} target="_blank" rel="noreferrer" title={`접수번호 ${rceptNo} — DART에서 보기`}>{fmtDate(rceptNo)}</a>;
}
