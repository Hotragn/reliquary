import rough from 'roughjs/bundled/rough.esm.js';
import fs from 'fs';
const gen = rough.generator({options:{seed:7}});
const W=1600,H=1040;
let out=[];
const esc=s=>s.replace(/&/g,'&amp;').replace(/</g,'&lt;');
function pathsToSvg(d, extra=''){
  return gen.toPaths(d).map(p=>`<path d="${p.d}" stroke="${p.stroke}" stroke-width="${p.strokeWidth}" fill="${p.fill||'none'}" ${extra}/>`).join('');
}
function box(x,y,w,h,fill,stroke='#1e1e1e',opts={}){
  out.push(pathsToSvg(gen.rectangle(x,y,w,h,{fill,fillStyle:opts.solid?'solid':'hachure',hachureGap:9,fillWeight:1.4,stroke,strokeWidth:2.2,roughness:1.5,...opts.o})));
}
function text(x,y,lines,size=26,anchor='middle',weight='normal',fill='#1e1e1e'){
  const ls=Array.isArray(lines)?lines:[lines];
  out.push(`<text x="${x}" y="${y}" font-family="'Patrick Hand','Kalam',cursive" font-size="${size}" text-anchor="${anchor}" font-weight="${weight}" fill="${fill}">${ls.map((l,i)=>`<tspan x="${x}" dy="${i?size*1.22:0}">${esc(l)}</tspan>`).join('')}</text>`);
}
function node(x,y,w,h,title,lines,fill){
  box(x,y,w,h,fill);
  // white label plate so hachure doesn't hurt legibility
  out.push(`<rect x="${x+8}" y="${y+8}" width="${w-16}" height="${h-16}" fill="#ffffff" fill-opacity="0.82" rx="6"/>`);
  text(x+w/2,y+38,title,30,'middle','bold');
  if(lines.length) text(x+w/2,y+38+34,lines,22);
}
function arrow(x1,y1,x2,y2,label,lx,ly,dash=false){
  const o={stroke:'#1e1e1e',strokeWidth:2.4,roughness:1.3,...(dash?{strokeLineDash:[10,8]}:{})};
  out.push(pathsToSvg(gen.line(x1,y1,x2,y2,o)));
  const a=Math.atan2(y2-y1,x2-x1),L=18;
  for(const s of [-0.45,0.45]) out.push(pathsToSvg(gen.line(x2,y2,x2-L*Math.cos(a+s),y2-L*Math.sin(a+s),{stroke:'#1e1e1e',strokeWidth:2.4,roughness:1})));
  if(label){ out.push(`<rect x="${lx-label.length*5.6}" y="${ly-22}" width="${label.length*11.2}" height="30" fill="#fff" fill-opacity="0.9"/>`); text(lx,ly,label,22,'middle','normal','#7a2e0e'); }
}
// background
out.push(`<rect width="${W}" height="${H}" fill="#fffdf8"/>`);
text(W/2,56,'Reliquary: capture before, restore after',40,'middle','bold');
// legend bands
text(60,125,'CAPTURE (before the command runs)',24,'start','bold','#8a5a00');
text(60,585,'RECOVER (any later session, or you)',24,'start','bold','#0b5e2e');
// capture row
node(60,150,300,130,'Agent','kiro-cli 3.8.0 (V3)'.split('|'),'#dbe4ff');
node(470,150,330,130,'PreToolUse hook',['never blocks','spots destructive shell commands'],'#ffe8cc');
node(1010,150,360,130,'Destructive command',['git clean, git reset --hard,','rm, mv, find -delete'],'#ffc9c9');
arrow(360,215,470,215,'tool call',415,190);
arrow(800,215,1010,215,'then it runs',905,190);
// stores
node(300,360,360,140,'Snapshot store',['~/.reliquary, mode 0700','content-addressed blobs'],'#d3f9d8');
node(760,360,420,140,'Manifest (JSON)',['PROTECTED, PARTIAL,','NOT_PROTECTED, NOTHING_AT_RISK'],'#fff3bf');
arrow(560,280,480,360,'1 copy files',440,325);
arrow(700,280,880,360,'2 record honestly',860,325);
// recover row
node(60,630,380,230,'MCP server (stdio)',['list_graves','show_manifest','preview_restore','restore'],'#e5dbff');
node(560,630,480,230,'Restore engine',['no overwrite by default','replace_committed only if disk == HEAD','displaced bytes saved first','SHA-256 verify, result into manifest'],'#c5f6fa');
node(1160,610,380,120,'CLI',['install, list, show, restore,','prune, crypt'],'#ffd8a8');
node(1160,760,380,140,'Crypt dashboard',['127.0.0.1, one grave per command','Raise = the same restore code'],'#fcc2d7');
node(60,930,380,80,'Fresh agent session',[],'#dbe4ff');
arrow(250,930,250,860,'asks to get files back',250,905);
arrow(440,745,560,745,'calls',500,725);
arrow(1160,670,1040,700,'',0,0);
arrow(1160,830,1040,800,'',0,0);
// engine reads store + manifest
arrow(640,630,520,500,'reads blobs',540,575);
arrow(940,630,960,500,'updates manifest',1030,575,true);
// disclaimer
text(1040,990,['SHA-256 checks file bytes only.','Tested on kiro-cli 3.8.0, Linux only.'],22,'start','normal','#555');
const svg=`<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}">${out.join('\n')}</svg>`;
fs.writeFileSync('reliquary-architecture.svg',svg);
console.log('ok',svg.length);
