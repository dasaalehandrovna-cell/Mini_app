const fs=require('fs'),vm=require('vm'),assert=require('assert');
const src=fs.readFileSync(__dirname+'/mini_assets/app.js','utf8');
class E{constructor(tag,text=''){this.tag=tag;this.textContent=text;this.children=[];this.style={};this.value='';}append(...v){this.children.push(...v)}replaceChildren(...v){this.children=v}}
const node=(t,x)=>new E(t,x),field=(l,e)=>{const x=node('label',l);x.append(e);return x},btn=(t,f)=>Object.assign(node('button',t),{onclick:f}),input=(t,v='')=>Object.assign(node('input'),{type:t,value:v}),line=(...v)=>{const x=node('div');x.append(...v);return x};
const calls=[];let dialogFields,callback,kind;
const ctx={node,field,btn,input,line,googleLink:(url,t)=>node('a',t),sameScope:()=>true,api:async p=>{calls.push(p);return {lane:p.lane,email:'demo@example.invalid',previous:['',null,null],ticket:'signed',expires:1}},mutate:async p=>{calls.push(p);return{}},dialog:(t,f,cb,save,k)=>{dialogFields=f;callback=cb;kind=k},showSection:async()=>{},status:()=>{},navigator:{clipboard:{writeText:async()=>{}}}};
vm.createContext(ctx);vm.runInContext(src.slice(src.indexOf('function googleConnection'),src.indexOf('function googleView')),ctx);
const all=(e,p)=>[...(p(e)?[e]:[]),...e.children.flatMap(x=>all(x,p))],get=(root,t,l)=>all(root,x=>x.tag===t&&x.textContent===l)[0];
(async()=>{
 const d={owner:true,managed:true,links:[],connection:{fixed:false,can_bind:true,lanes:[1,2],can_disconnect:true,managed:true}};
 const group=ctx.googleConnection(d,{chat:'-100'},null);
 assert(get(group,'button','Подключить таблицу режима 1'));
 await get(group,'button','Подключить одну таблицу для обоих режимов').onclick();
 assert.equal(calls[0].lane,0);assert.equal(calls[0].chat,'-100');
 const root=node('div');root.append(...dialogFields);
 const consent=all(root,x=>x.tag==='input'&&x.type==='checkbox')[0];const link=all(root,x=>x.tag==='input'&&x.type==='url')[0];
 await assert.rejects(callback,/Подтвердите/);consent.checked=true;link.value='https://docs.google.com/spreadsheets/d/example/edit';await callback();
 assert.equal(calls[1].action,'google_connect_finish');assert.equal(calls[1].lane,0);assert.equal(calls[1].consent,true);assert(!('code' in calls[1]));assert.equal(kind,undefined);assert(!all(root,x=>x.textContent.includes('код')).length);
 const locked=ctx.googleConnection({...d,connection:{...d.connection,lanes:[2],can_disconnect:false},links:[{lane:1,url:'example'}]},{chat:'2'});
 assert(!get(locked,'button','Изменить таблицу режима 1'));assert(get(locked,'button','Подключить таблицу режима 2'));assert(!get(locked,'button','Подключить одну таблицу для обоих режимов'));
 const fixed=ctx.googleConnection({...d,connection:{fixed:true,can_bind:false,lanes:[],can_disconnect:false}},{chat:'1'});assert.equal(all(fixed,x=>x.tag==='button').length,0);
 console.log('Google connection UI: directive, shared mode, confirmation, initial locked mode and fixed owner PASS');
})().catch(e=>{console.error(e);process.exit(1)});
