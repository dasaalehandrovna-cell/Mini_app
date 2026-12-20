const fs=require('fs'),vm=require('vm'),assert=require('assert');
const source=fs.readFileSync(__dirname+'/mini_assets/app.js','utf8');
class Elem{constructor(tag,text='',cls=''){this.tag=tag;this.textContent=text;this.className=cls;this.children=[];this.style={};this.value='';}append(...x){this.children.push(...x)}replaceChildren(...x){this.children=x}}
const node=(t,x,c)=>new Elem(t,x,c),field=(n,e)=>{let l=node('label',n);l.append(e);return l;},line=(...x)=>{let l=node('div');l.append(...x);return l;},btn=(n,fn)=>Object.assign(node('button',n),{onclick:fn}),choose=(o,v)=>Object.assign(node('select'),{value:String(v??o[0][0]),options:o.map(x=>({text:x[1]})),selectedIndex:0}),input=(type,v)=>Object.assign(node('input'),{type,value:v||''});
const calls=[],sc={day:'2026-12-20'},extra=node('div'),d={modes:[{id:1,enabled:true},{id:2,enabled:true},{id:3,enabled:false}],native_auto:{1:true,2:true},auto_reports:[],auto_reports_allowed:true,links:[],status:{},visual_styles:[],visual_style:0};
const ctx={node,field,line,btn,choose,input,extra,status:()=>{},sameScope:()=>true,dialog:()=>{},mutate:async p=>{calls.push(p);return {enabled:p.enabled};},showSection:async()=>ctx.googleView(d,sc)};
vm.createContext(ctx);vm.runInContext(source.slice(source.indexOf('const GOOGLE_SECTIONS='),source.indexOf('function tile(')),ctx);
const all=(e,p)=>[...(p(e)?[e]:[]),...e.children.flatMap(x=>all(x,p))],get=(tag,text)=>all(extra,e=>e.tag===tag&&e.textContent===text)[0],cb=n=>get('label',n===1?'Вся база · автообновление':'Обычная текущая неделя Чт–Ср · автообновление').children[0];
(async()=>{
 ctx.googleView(d,sc);get('button','Автоматизация').onclick();assert(cb(1).checked&&cb(2).checked);
 cb(1).checked=false;await cb(1).onchange();assert(!cb(1).checked&&cb(2).checked);assert.equal(calls[0].action,'google_auto_native');assert.equal(calls[0].lane,1);assert.equal(calls[0].enabled,false);
 get('button','1 · Обычные отчёты').onclick();assert(!cb(1).checked);assert(get('label','Режим 1 включён').children[0].checked);assert(!get('button','Обновить всю базу сейчас').disabled);
 await get('button','Обновить всю базу сейчас').onclick();assert.equal(calls[1].action,'google_native_refresh');assert.equal(calls[1].lane,1);
 get('button','2 · По статьям').onclick();assert(cb(2).checked);assert(get('label','Автообновление выбранного листа'));cb(2).checked=false;await cb(2).onchange();
 get('button','Автоматизация').onclick();assert(!cb(1).checked&&!cb(2).checked);assert.equal(calls.filter(x=>x.action==='google_auto_native').length,2);
 console.log('Native switches default on, independent, shared UI state, manual refresh enabled: PASS');
})().catch(e=>{console.error(e);process.exit(1)});
