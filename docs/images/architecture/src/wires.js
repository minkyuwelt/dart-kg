// 두 요소 사이에 직각 꺾임 화살표를 그린다. 요소 위치는 실제 레이아웃에서 읽으므로 글 길이가 바뀌어도 어긋나지 않는다.
function wires(canvas, specs){
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg'); svg.setAttribute('class','wires');
  const defs=`<defs><marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#4a5160"/></marker></defs>`;
  svg.innerHTML=defs; canvas.appendChild(svg);
  const cb=canvas.getBoundingClientRect();
  const box=id=>{const r=document.getElementById(id).getBoundingClientRect();return {l:r.left-cb.left,r:r.right-cb.left,t:r.top-cb.top,b:r.bottom-cb.top,cx:(r.left+r.right)/2-cb.left,cy:(r.top+r.bottom)/2-cb.top}};
  const pt=(b,side,off=0)=>side==='r'?[b.r,b.cy+off]:side==='l'?[b.l,b.cy+off]:side==='t'?[b.cx+off,b.t]:[b.cx+off,b.b];
  for(const s of specs){
    const a=box(s.from),b=box(s.to);
    const [x1,y1]=pt(a,s.fs||'r',s.fo||0),[x2,y2]=pt(b,s.ts||'l',s.to2||0);
    let d;
    if(s.via==='h'){const mx=s.mx!=null?s.mx:(x1+x2)/2; d=`M${x1},${y1} H${mx} V${y2} H${x2}`;}
    else if(s.via==='v'){const my=s.my!=null?s.my:(y1+y2)/2; d=`M${x1},${y1} V${my} H${x2} V${y2}`;}
    else if(s.via==='down'){ // 아래로 내려가 가로로 간 뒤 올라옴. my가 0이면 두 상자 아래 24px
      if(!s.my) s.my=Math.max(a.b,b.b)+24;
      d=`M${x1},${y1} V${s.my} H${x2} V${y2}`;}
    else d=`M${x1},${y1} L${x2},${y2}`;
    const p=document.createElementNS(svg.namespaceURI,'path'); p.setAttribute('d',d); p.setAttribute('marker-end','url(#arr)'); if(s.dash)p.setAttribute('class','dash'); svg.appendChild(p);
    if(s.label){const t=document.createElementNS(svg.namespaceURI,'text'); t.setAttribute('class','bg'); t.setAttribute('text-anchor','middle');
      const lx=s.lx!=null?s.lx:(s.via==='h'&&s.mx!=null?s.mx:(x1+x2)/2), ly=s.ly!=null?s.ly:(s.via==='down'?s.my+16:(y1==y2?y1-7:(y1+y2)/2+4));
      t.setAttribute('x',lx); t.setAttribute('y',ly); t.textContent=s.label; svg.appendChild(t);}
  }
}
