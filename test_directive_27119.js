const fs=require('fs'),vm=require('vm'),assert=require('assert');
const source=fs.readFileSync(__dirname+'/mini_assets/app.js','utf8');
class El{constructor(tag,text=''){this.tag=tag;this.textContent=text;this.children=[];this.style={};this.value='';}append(...v){this.children.push(...v)}replaceChildren(...v){this.children=v}get options(){return this.children}addEventListener(){}}
const node=(t,x)=>new El(t,x),field=(l,e)=>{const x=node('label',l);x.append(e);return x;},btn=(n,fn)=>Object.assign(node('button',n),{onclick:fn}),choose=(items,v)=>{const e=node('select');for(const [value,label] of items){const o=node('option',label);o.value=String(value);e.append(o)}e.value=String(v??items[0]?.[0]??'');return e;},input=()=>node('input');
const extra=node('div'),chat=choose([['1','Owner'],['2','User']],2),calls=[];
const ctx={node,field,btn,choose,input,extra,personalChat:'1',window:{confirm:()=>true},$:()=>chat,settingGroup:(k,t)=>node('details',t),mutate:async p=>{calls.push(p);return{}},api:async p=>({tabs:[{id:0,title:'First'},{id:8,title:'Second'}]}),sameScope:()=>true,showSection:async()=>{},status:()=>{},navigateScope:()=>{}};
vm.createContext(ctx);
vm.runInContext(source.slice(source.indexOf('function ownerDirectiveView'),source.indexOf('function appearanceView')),ctx);
vm.runInContext(source.slice(source.indexOf('function googlePlacement'),source.indexOf('function googleView')),ctx);
const all=(e,p)=>[...(p(e)?[e]:[]),...e.children.flatMap(x=>all(x,p))],get=(root,t,l)=>all(root,x=>x.tag===t&&x.textContent===l)[0];
(async()=>{
 ctx.ownerDirectiveView({owner:true,directive:true,own_private:false,target_id:'2',permissions:{lock_admin:true,settings_locked:false}},{chat:'2'});
 const lock=get(extra,'label','🔒 Принудительное управление').children[0];assert(!lock.checked);lock.checked=true;await lock.onchange();assert.equal(calls[0].action,'directive_lock_set');assert.equal(calls[0].enabled,true);
 const g=ctx.googlePlacement({placement:{1:{position:'start'}},settings_editable:true},{chat:'2'},1);
 const pos=get(g,'label','Создавать листы').children[0];assert.equal(pos.value,'start');pos.value='after';pos.onchange();await get(g,'button','Загрузить список листов').onclick();const anchor=get(g,'label','После листа').children[0];anchor.value='0';await get(g,'button','Сохранить расположение').onclick();assert.equal(calls[1].action,'google_placement_set');assert.equal(calls[1].anchor,0);
 const read=ctx.googlePlacement({settings_editable:false},{chat:'2'},2);assert(get(read,'button','Сохранить расположение').disabled);assert(get(read,'label','Создавать листы').children[0].disabled);
 assert(source.includes("name==='settings'||name==='finance-settings'"));assert(source.includes("btn('Финансы',()=>showSection('day'))"));
 console.log('Directive lock checkbox, Google placement and locked controls: PASS');
})().catch(e=>{console.error(e);process.exit(1)});
