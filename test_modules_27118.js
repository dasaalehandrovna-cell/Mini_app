const fs=require('fs'),vm=require('vm'),assert=require('assert');
const s=fs.readFileSync(__dirname+'/mini_assets/app.js','utf8');
class E{constructor(tag,text=''){this.tag=tag;this.textContent=text;this.children=[];this.style={};this.dataset={};this.hidden=false;}append(...x){this.children.push(...x)}replaceChildren(...x){this.children=x}closest(){return null}}
const els=new Map(),$=k=>{if(!els.has(k))els.set(k,new E('div'));return els.get(k);};
const nav=new E('nav');for(const k of ['home','day','reports','modules','settings']){const b=new E('button');b.dataset.section=k;nav.append(b);}
const extra=new E('section'),node=(t,v)=>new E(t,v),field=(n,x)=>{const e=node('label',n);e.append(x);return e;},btn=(n,fn)=>Object.assign(node('button',n),{onclick:fn});
const ctx={permissions:null,nav,$,extra,document:{querySelector:()=>null},currentRole:'owner',financeMode:'off',reminderModule:false,lastHome:null,displayKey:'',clear:()=>{},applyRole:()=>{},mayCreate:()=>false,mayEdit:()=>false,settingGroup:(k,t)=>node('details',t),node,field,btn,input:t=>node(t),window:{confirm:()=>true},sameScope:()=>true,status:()=>{},api:async()=>({notice:'ok'}),requestScopeContext:async()=>{},enterScope:async()=>{}};
vm.createContext(ctx);
vm.runInContext(s.slice(s.indexOf('function permitted('),s.indexOf('function applyRole(')),ctx);
const all=(e,p)=>[...(p(e)?[e]:[]),...e.children.flatMap(c=>all(c,p))];
const base={finance:false,reminder:true,settings:true,admin:true,google:false,forward:false,legacy:false,restore:false,roles:false,system:false,allowed:{finance:false,reminder:true},selected:{finance:false,reminder:true}};
ctx.syncPermissions(base);assert.deepEqual(nav.children.map(b=>b.hidden),[true,true,true,false,false]);assert.equal(ctx.initialSection(),'reminder');assert.equal(ctx.permitted('google'),false);assert.equal(ctx.permitted('restore'),false);assert.equal($('dayview').hidden,true);
ctx.moduleSettings({permissions:base},{chat:'1'});assert.equal(all(extra,e=>e.tag==='label'&&e.textContent==='Финансы').length,0);assert.equal(all(extra,e=>e.tag==='label'&&e.textContent==='Напоминалка').length,1);
ctx.syncPermissions({...base,reminder:false});assert.equal(ctx.initialSection(),'settings');assert.equal(nav.children[3].hidden,true);
ctx.syncPermissions({...base,finance:true,finance_mode:'visible',reminder:false});assert.equal(ctx.initialSection(),'day');assert.deepEqual(nav.children.map(b=>b.hidden),[false,false,false,false,false]);assert.equal(ctx.permitted('reminder'),false);
console.log('Module capability switches, hidden navigation, no disabled config and initial section: PASS');
