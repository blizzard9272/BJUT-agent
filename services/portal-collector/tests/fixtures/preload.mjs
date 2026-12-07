// Explicit test-only transport fixture; production never imports this module.
import { chromium } from 'playwright';
import dns from 'node:dns/promises';
import net from 'node:net';
import fs from 'node:fs';
import path from 'node:path';
import { PORTAL_CATEGORIES } from '../../src/portal-categories.mjs';
const home=process.env.P33_PRIVATE_DIR || '';
if (!path.isAbsolute(home) || !home.includes('stage2-relocation-20261103') || !home.includes('synthetic-collector')) throw new Error('synthetic_private_root_required');
const record=value=>fs.appendFileSync(path.join(home,'synthetic-transport.jsonl'),JSON.stringify(value)+'\n');
dns.lookup=async(host,options)=>{
  if(host!=='my.bjut.edu.cn')throw new Error('synthetic_dns_denied');
  return options?.all?[{address:'172.21.96.235',family:4}]:{address:'172.21.96.235',family:4};
};
dns.resolve4=async host=>{if(host!=='my.bjut.edu.cn')throw new Error('synthetic_dns_denied');return ['172.21.96.235'];};
dns.resolve6=async()=>[];
const connect=net.Socket.prototype.connect;
net.Socket.prototype.connect=function(...args){
  const options=Array.isArray(args[0])?args[0][0]:args[0];
  const host=typeof options==='object'?options.host:(typeof args[1]==='string'?args[1]:null);
  if(host && !['127.0.0.1','localhost','::1'].includes(host)){record({denied_host:host});throw new Error('synthetic_external_socket_denied');}
  return connect.apply(this,args);
};
const launch=chromium.launchPersistentContext.bind(chromium);
chromium.launchPersistentContext=async(profile,options)=>{
  if(!path.resolve(profile).startsWith(path.resolve(home)+path.sep))throw new Error('synthetic_profile_required');
  const ctx=await launch(profile,{...options,headless:true});
  const route=ctx.route.bind(ctx);
  ctx.route=async(pattern,handler)=>route(pattern,async(real,request)=>{
    const proxy=new Proxy(real,{get(target,key){
      if(key==='continue')return async()=>{
        const url=new URL(request.url());
        if(url.hostname!=='my.bjut.edu.cn')throw new Error('synthetic_fulfill_scope_denied');
        const categories=PORTAL_CATEGORIES.slice(1).map((n,i)=>`<a href="/category/${i}">${n}</a>`).join(' ');
        const rows=Array.from({length:20},(_,i)=>`<li><span style="cursor:pointer" onclick="location.href='/notice/${i}'">合成迁移活动通知第${i+1}项</span><time>2026-11-03</time></li>`).join('');
        const detail=`<article class="notice-detail"><h2>合成迁移活动通知第${Number(url.pathname.split('/').pop())+1}项</h2><p>发布部门：合成部门</p><p>首次发布时间：2026-11-03 10:00:00</p><p>最新发布时间：2026-11-03 10:00:00</p><div class="content">${'这是合成隔离技术验收通知。合成迁移活动材料费为42元，办理地点为合成楼208室，申请者应提交签字申请表。'.repeat(4)}</div></article>`;
        record({fulfilled:url.pathname});
        return real.fulfill({status:200,contentType:'text/html; charset=utf-8',body:`<!doctype html><html><head><meta charset="UTF-8"><title>合成门户</title></head><body>${url.pathname.startsWith('/notice/')?detail:`<nav>${categories}</nav><section><header><span role="tab" tabindex="0" style="cursor:pointer">校发通知</span></header><ul><li role="link" tabindex="0" style="cursor:pointer" onclick="this.setAttribute('aria-current','page')"><span>更多</span></li></ul><ul>${rows}</ul></section>`}</body></html>`});
      };
      const value=target[key];return typeof value==='function'?value.bind(target):value;
    }});
    return handler(proxy,request);
  });
  return ctx;
};
