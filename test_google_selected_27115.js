const fs=require('fs'),vm=require('vm'),assert=require('assert');
const source=fs.readFileSync(__dirname+'/mini_assets/app.js','utf8');
class Elem{constructor(tag,text='',cls=''){this.tag=tag;this.textContent=text;this.className=cls;this.children=[];this.style={};this.value='';}append(...x){this.children.push(...x)}replaceChildren(...x){this.children=x}}
const node=(t,x,c)=>new Elem(t,x,c),field=(n,e)=>{let l=node('label',n);l.append(e);return l;},line=(...x)=>{let l=node('div');l.append(...x);return l;},btn=(n,fn)=>Object.assign(node('button',n),{onclick:fn}),choose=(o,v)=>Object.assign(node('select'),{value:String(v??o[0][0]),options:o.map(x=>({text:x[1]})),selectedIndex:0}),input=(type,v)=>Object.assign(node('input'),{type,value:v||''});
const calls=[],sc={day:'2026-12-19'},configs=[],ctx={node,field,line,btn,choose,input,status:()=>{},sameScope:()=>true,dialog:()=>{},mutate:async p=>{calls.push(p);const a=p.kind==='thu'?'2026-12-17':'2026-12-14',b=p.kind==='thu'?'2026-12-23':'2026-12-15',kind=p.kind==='thu'&&!p.style?'thu':'custom';return {auto_report:{id:[p.lane,kind,a,b,p.style].join('|'),enabled:p.enabled,target_matches:true,status:'Обновлено',url:'https://docs.google.com/spreadsheets/d/test/edit#gid=12'}};}};
vm.createContext(ctx);vm.runInContext(source.slice(source.indexOf('const weekNames='),source.indexOf('function googleView(')),ctx);
const all=(e,p)=>[...(p(e)?[e]:[]),...e.children.flatMap(x=>all(x,p))];
(async()=>{
 const panel=ctx.googlePeriodPanel(sc,2,Array.from({length:20},(_,i)=>'Тест '+(i+1)),20,true,configs,true);
 const [kind,first,last,style]=all(panel,x=>x.tag==='select'),cb=all(panel,x=>x.type==='checkbox')[0];
 assert(!cb.checked);cb.checked=true;await cb.onchange();assert(cb.checked);assert.equal(calls[0].style,20);assert.equal(calls[0].kind,'thu');
 style.value='19';style.onchange();assert(!cb.checked);style.value='20';style.onchange();assert(cb.checked);
 kind.value='weekday';kind.onchange();assert(!cb.checked);cb.checked=true;await cb.onchange();assert(cb.checked);assert.equal(calls[1].week_start,0);assert.equal(calls[1].week_end,1);
 kind.value='thu';kind.onchange();assert(cb.checked);cb.checked=false;await cb.onchange();assert(!cb.checked);
 kind.value='weekday';kind.onchange();assert(cb.checked);assert.equal(configs.filter(x=>x.enabled).length,1);
 console.log('Google checkbox independent date/style, POST exact selection, disable only one: PASS');
})().catch(e=>{console.error(e);process.exit(1)});
