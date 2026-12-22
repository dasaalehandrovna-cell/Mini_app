const fs=require('fs'),vm=require('vm'),assert=require('assert');
const src=fs.readFileSync(__dirname+'/mini_assets/app.js','utf8');
class E{constructor(tag,text='',cls=''){this.tag=tag;this.textContent=text;this.className=cls;this.children=[];this.style={};this.value='';}append(...v){this.children.push(...v)}replaceChildren(...v){this.children=v}}
const node=(t,x,c)=>new E(t,x,c),btn=(t,f,c)=>Object.assign(node('button',t,c),{onclick:f}),input=(t,v='')=>Object.assign(node('input'),{type:t,value:v}),line=(...v)=>{const x=node('div');x.append(...v);return x},field=(l,e)=>{const x=node('label',l);x.append(e);return x};
let fields,save;const extra=node('section');
const ctx={node,btn,input,line,field,extra,today:'2026-12-22',reminderPage:0,reminderFilter:'all',requestId:()=>1,dialog:(t,f,cb)=>{fields=f;save=cb},mutate:async()=>{},showSection:()=>{}};
vm.createContext(ctx);
vm.runInContext(src.slice(src.indexOf('const chatNames='),src.indexOf('function options('))+'\n'+src.slice(src.indexOf('function reminderForm('),src.indexOf('// Google reports use')),ctx);
const texts=e=>[e.textContent,...e.children.flatMap(texts)].filter(Boolean);
vm.runInContext("chatNames.set('-12',{id:'-12',title:'Проект',kind:'group'})",ctx);
assert.equal(ctx.chatLabel({id:'-12',title:'-12'}),'👥 Проект');
assert.deepEqual(JSON.parse(JSON.stringify(ctx.chatChoices([{id:'-12',title:'Проект'},{id:'-13',title:'Проект'}]))),[['-12','👥 Проект · ID -12'],['-13','👥 Проект · ID -13']]);
const d={targets_allowed:['-12','1234'],target_chats:[{id:'-12',title:'Проект'},{id:'1234',title:'Иван'}],counts:{all:2,active:1,paused:1,done:0},rows:[{id:'a',text:'Пауза',enabled:0,completed:0,interval:5,start_date:'2026-12-22',start_hour:8,end_hour:22,targets:['-12']},{id:'b',text:'Активно',enabled:1,completed:0,interval:10,start_date:'2026-12-22',start_hour:8,end_hour:22,targets:['1234']}]};
ctx.reminderForm(null,d,{chat:'-12'});
assert(fields.flatMap(texts).includes('👥 Проект'));assert(fields.flatMap(texts).includes('👤 Иван'));assert(fields.flatMap(texts).includes('Нужно включить'));
ctx.reminderView(d,{chat:'-12'});assert.equal(texts(extra).filter(x=>x==='Нужно включить').length,2);
const cards=extra.children[0].children.filter(x=>x.tag==='article');assert(texts(cards[0]).includes('Нужно включить'));assert(!texts(cards[1]).includes('Нужно включить'));
console.log('6 UI checks passed');
