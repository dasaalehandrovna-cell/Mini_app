const fs=require('fs'),vm=require('vm'),assert=require('assert');
const src=fs.readFileSync(__dirname+'/mini_assets/app.js','utf8');
const code=src.slice(src.indexOf('const durableFinanceActions='),src.indexOf('async function mutate('));
const memory=new Map(),messages=[];
function node(tag,content){return {tag,content,children:[],style:{},append(...x){this.children.push(...x)},replaceChildren(...x){this.children=x}};}
const ctx={personalChat:'5',document:{body:{prepend(x){this.panel=x}}},localStorage:{getItem:k=>memory.get(k),setItem:(k,v)=>memory.set(k,v)},node,btn:(label,fn)=>({label,fn}),line:(...args)=>args,chatLabel:r=>'Chat '+r.id,status:(message,bad)=>messages.push([message,bad])};
vm.createContext(ctx);vm.runInContext(code,ctx);
(async()=>{
 const id='a'.repeat(32);
 ctx.financePendingStore([{id,chat:'5',action:'edit'}]);
 ctx.financePendingPanel();
 ctx.api=async()=>({operation_status:'pending',notice:'Ожидается подтверждение'});
 await ctx.document.body.panel.children[1][1].fn();
 assert.equal(ctx.financePendingRecords()[0].state,'pending');
 assert.equal(ctx.document.body.panel.hidden,false);
 ctx.api=async()=>({operation_status:'not_found',notice:'Квитанция не найдена'});
 await ctx.document.body.panel.children[1][1].fn();
 assert.equal(ctx.financePendingRecords().length,1);
 assert.equal(ctx.financePendingRecords()[0].state,'not_found');
 assert(ctx.document.body.panel.children[1][0].content.includes('Редактирование'));
 assert(ctx.document.body.panel.children[1][0].content.includes('Квитанция не найдена'));
 assert.equal(messages.at(-1)[1],true);
 ctx.api=async()=>({operation_status:'confirmed',notice:'Подтверждено'});
 await ctx.document.body.panel.children[1][1].fn();
 assert.equal(ctx.financePendingRecords().length,0);
 assert.equal(ctx.document.body.panel.hidden,true);
 console.log('Finance pending UI: not_found persists, confirmation clears, labels PASS');
})().catch(e=>{console.error(e);process.exitCode=1});
