const fs=require('fs'),vm=require('vm'),assert=require('assert');
const src=fs.readFileSync(__dirname+'/mini_assets/app.js','utf8');
const code=src.slice(src.indexOf('async function bootstrapWithRecovery()'),src.indexOf('(async()=>{disableAll()'));
(async()=>{
 const calls=[],statusWrites=[],css=new Set(),delays=[];
 const context={api:async p=>{calls.push(p);if(calls.length===1){const e=new Error('Восстановление');e.code='recovery_pending';e.httpStatus=503;throw e;}return {chats:[{id:'1'}]};},document:{body:{classList:{add:x=>css.add(x)}}},status:x=>statusWrites.push(x),setTimeout:(f,ms)=>{delays.push(ms);f();}};
 vm.createContext(context);vm.runInContext(code,context);
 const data=await context.bootstrapWithRecovery();assert.equal(data.chats.length,1);assert.equal(calls.length,2);assert(calls.every(c=>c.action==='bootstrap'));assert(css.has('boot-wait'));assert.equal(statusWrites[0],'Восстановление');assert.equal(delays[0],10000);
 let attempts=0;context.api=async()=>{attempts++;const e=new Error('Сеанс истёк');e.code='telegram_expired';e.httpStatus=401;throw e;};
 await assert.rejects(context.bootstrapWithRecovery(),/Сеанс истёк/);assert.equal(attempts,1);
 console.log('Boot UI: deferred read-only bootstrap, 10s retry, authorization errors not retried PASS');
})().catch(e=>{console.error(e);process.exitCode=1;});
