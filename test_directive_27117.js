const fs=require('fs'),vm=require('vm'),assert=require('assert');
const source=fs.readFileSync(__dirname+'/mini_assets/app.js','utf8');
class E{constructor(tag,text='',cls=''){this.tag=tag;this.textContent=text;this.className=cls;this.children=[];this.style={};this.value='';this.events={};}append(...x){this.children.push(...x)}addEventListener(k,fn){this.events[k]=fn}showModal(){this.open=true}close(){this.open=false}}
const node=(t,x,c)=>new E(t,x,c),field=(n,e)=>{let l=node('label',n);l.append(e);return l;},btn=(n,fn)=>Object.assign(node('button',n),{onclick:fn}),input=(type,v)=>Object.assign(node('input'),{type,value:v||''}),choose=(o,v)=>Object.assign(node('select'),{value:String(v??o[0][0]),options:o.map(x=>({value:x[0],text:x[1]}))});
const extra=node('div'),body=node('body'),chat=choose([['10','Мой кабинет'],['20','👤 Другой']],10),calls=[];let reloads=0,navs=0;
const ctx={node,field,btn,input,choose,extra,personalChat:'10',document:{body},$:id=>chat,settingGroup:(k,t)=>node('details',t),window:{confirm:()=>true},location:{reload:()=>reloads++},navigateScope:()=>navs++,api:async p=>{calls.push(p);return{};},mutate:async p=>{calls.push(p);return{};},status:()=>{}};
vm.createContext(ctx);vm.runInContext(source.slice(source.indexOf('function onboardingDialog'),source.indexOf('function appearanceView')),ctx);
const all=(e,p)=>[...(p(e)?[e]:[]),...e.children.flatMap(x=>all(x,p))];
const get=(e,t,x)=>all(e,i=>i.tag===t&&i.textContent===x)[0];
(async()=>{
 const pending=ctx.onboardingDialog(),d=body.children[0];
 assert(d.open);assert(get(d,'label','Финансы').children[0].checked);assert(get(d,'label','Напоминалка').children[0].checked);
 for(const t of ['Задачи','Секрет'])assert(get(d,'label',t+' · в разработке').children[0].disabled);
 assert(get(d,'label','Фиксатор · сервер не подключён').children[0].disabled);
 get(d,'label','Финансы').children[0].checked=false;
 await get(d,'button','Сохранить и открыть').onclick();await pending;
 assert.equal(calls[0].action,'onboarding_save');assert.equal(calls[0].finance,false);assert.equal(calls[0].reminder,true);
 ctx.ownerDirectiveView({owner:true,own_private:true,directive:false},{chat:'10'});
 const sw=get(extra,'label','Директивный режим').children[0];assert(!sw.checked);sw.checked=true;await sw.onchange();
 assert.equal(calls[1].action,'directive_set');assert.equal(calls[1].enabled,true);assert.equal(reloads,1);
 ctx.ownerDirectiveView({owner:true,own_private:false,directive:true,target_id:'20'},{chat:'20'});
 const wrap=extra.children[1];assert(get(wrap,'label','Директивный режим').children[0].disabled);
 const pick=get(wrap,'label','Управляемый кабинет').children[0];assert.equal(pick.value,'20');pick.value='10';pick.onchange();assert.equal(navs,1);
 assert(source.includes("api({action:'bootstrap'})"));assert(source.includes("enterScope(data.initial||await requestScopeContext(scope()))"));assert(!source.includes('loadTimers()'));
 console.log('First entry, editable modules, owner-only directive toggle, scope switch, single bootstrap path: PASS');
})().catch(e=>{console.error(e);process.exit(1)});
