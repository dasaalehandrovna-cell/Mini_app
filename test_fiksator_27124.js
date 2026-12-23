const fs=require('fs'),vm=require('vm'),assert=require('assert');
const s=fs.readFileSync(__dirname+'/mini_assets/app.js','utf8');
class E{constructor(tag,text='',cls=''){this.tag=tag;this.textContent=text;this.children=[];this.className=cls;this.style={};this.value='';}append(...a){this.children.push(...a)}replaceChildren(...a){this.children=a;}}
const node=(t,v,c)=>new E(t,v,c),input=(t,v)=>Object.assign(node(t),{value:v||''}),btn=(t,fn)=>Object.assign(node('button',t),{onclick:fn}),field=(t,x)=>{const e=node('label',t);e.append(x);return e;};
const extra=node('section'),calls=[];let shown=0;
const ctx={node,input,btn,field,line:(...a)=>{const e=node('div');e.append(...a);return e;},extra,chatNames:new Map([['1',{title:'Chat A'}]]),choose:(o,v)=>Object.assign(node('select'),{options:o,value:v}),settingGroup:(k,v)=>node('details',v),showSection:async()=>{shown++;},mutate:async(p,sc)=>{calls.push([p,sc]);return{};},status:()=>{},dialog:()=>{},navigator:{},window:{},tg:null,URL};
vm.createContext(ctx);vm.runInContext(s.slice(s.indexOf('let fixCategory='),s.indexOf('let reminderPage=')),ctx);
const sc={chat:'1'},data={counts:{maps:1},months:{'2026-12':1},rows:[{day:'2026-12-22',title:'Example',chat_title:'Chat A',source_chat:'1',message_id:5,categories:{maps:['https://maps.app.goo.gl/test']},link:'https://t.me/example/5',favorite:false,text:'Original'}],categories:['maps'],settings_editable:true};
const all=(e,p)=>[...(p(e)?[e]:[]),...e.children.flatMap(x=>all(x,p))],get=(t,x)=>all(extra,e=>e.tag===t&&e.textContent===x)[0];
(async()=>{ctx.fiksatorView(data,sc);assert(get('button','📍 Карты · 1'));assert(get('h3','2026-12-22'));assert(get('button','Сообщение ↗'));get('button','📍 Карты · 1').onclick();assert.equal(vm.runInContext('fixCategory',ctx),'maps');ctx.fiksatorView(data,sc);
const month=all(extra,e=>e.tag==='select')[0];month.value='2026-12';month.onchange();assert.equal(vm.runInContext('fixMonth',ctx),'2026-12');
await get('button','Сохранить категории').onclick();assert.equal(calls[0][0].action,'fiksator_categories');assert.deepEqual([...calls[0][0].categories],['maps']);
await get('button','☆ Избранное').onclick();assert.equal(calls[1][0].fields.favorite,true);assert.equal(calls[1][0].source,'1');
assert(shown>=4);console.log('Fiksator category, months, settings and favorite UI: PASS');})().catch(e=>{console.error(e);process.exit(1)});
