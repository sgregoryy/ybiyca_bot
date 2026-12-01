"""Offline Chromium smoke/regression suite. Run: python tests/browser_audit.py.
Requires playwright and a local chromium executable (CHROMIUM_PATH overrides /usr/bin/chromium).
All HTTP and Telegram calls doubled in an offline DOM; writes never reach production.
"""
import asyncio
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
PAGE = (ROOT/'src/webapp/static/index.html').read_text()
ADMIN = (ROOT/'src/webapp/static/admin.js').read_text()
TG = "window.Telegram={WebApp:{initData:'test',ready(){},expand(){},close(){},disableVerticalSwipes(){},setHeaderColor(){},setBackgroundColor(){},setBottomBarColor(){},openTelegramLink(u){window.lastTelegramLink=u},showConfirm(t,cb){setTimeout(()=>cb(true),40)},BackButton:{show(){},hide(){},onClick(f){window.backApp=f}},HapticFeedback:{notificationOccurred(){},selectionChanged(){},impactOccurred(){}}}}"
PERMS=['users','repairs','finance','manage_access']
DATA={'admin':{'role':'owner','perms':PERMS},'user':{'first_name':'Тест'},'promo':None,'subscription':{'plan':'VIP','end_date':'31.12.2026','days_left':30,'in_channel':None,'channel':'VIP'},'channels':[{'name':'VIP','subscribed':True,'tariffs':[{'id':1,'name':'VIP','price':12345.67,'final_price':12345.67,'days':30}]}],'repairs':[],'purchases':[],'bot_username':'test_bot','payment_methods':['Тест']}
SUMMARY={'role':'owner','perms':PERMS,'finance':{'today':100,'week':100,'month':100,'all':100,'count_month':1,'subs_month':100,'svc_month':0},'chart':[{'d':'01.11','v':100}],'pending_payments':0,'repairs':{'new':1,'work':0,'ready':0},'active_subs':1,'expiring_3':1,'new_users_today':0}
REPAIR={'id':1,'model':'iPhone 15','city':'Москва','client':'Тест','username':'test','status':'new','status_title':'Новая','price':100,'updated':'28.11','warranty':False,'tg_user_id':123,'problem':'Экран','contact':'','track_out':'','warranty_until':None,'notes':[],'statuses':[{'code':'new','title':'Новая'},{'code':'repair','title':'В работе'}]}
CLIENT={'tg_id':123,'name':'Тест','username':'test','since':'01.11','sub':{'plan':'VIP','active':True,'end':'31.12','days_left':30},'blocked':False,'muted':False,'total_rub':100,'payments':[],'orders':[],'repairs':[]}
SERVICES=[{'id':1,'name':'Услуга','description':'Описание','price':50},{'id':2,'name':'Доступ','description':'','price':None}]
EXP=[{'tg_id':123,'name':'Тест','end':'30.11','plan':'VIP','days_left':2}]

# Direct DOM harness: no network or external navigation. The production inline
# JavaScript and admin.js are unchanged; only Telegram, fetch and external scripts are doubled.
MOCK = r"""
window.mock={posts:[],admin:true,failAdminScript:false,failServices:false,delayNote:false};
const mockData=__DATA__, mockSummary=__SUMMARY__, mockRepair=__REPAIR__, mockClient=__CLIENT__, mockServices=__SERVICES__, mockExp=__EXP__;
const waitMock=ms=>new Promise(r=>setTimeout(r,ms));
window.fetch=async (path,opts={})=>{
 const u=new URL(path,'https://test.invalid'),p=u.pathname,m=window.mock;
 if(opts.method==='POST')m.posts.push([p,opts.body?JSON.parse(opts.body):null]);
 let d={},status=200;
 if(p==='/api/app/data')d={...mockData,admin:m.admin?mockData.admin:null};
 else if(p==='/api/app/services'){if(m.failServices)throw Error('offline');d=mockServices;}
 else if(p==='/api/app/repair')d={ok:true,id:42,warning:'Заявка сохранена. Доставка уведомления пока не подтверждена.'};
 else if(p==='/api/app/invite')d={invite_link:'https://t.me/+test',expires_in:600};
 else if(p.startsWith('/api/app/services/'))d={ok:true};
 else if(p==='/api/admin/summary')d=mockSummary;
 else if(p==='/api/admin/repairs'){const q=u.searchParams.get('q')||'';if(q==='старый')await waitMock(800);if(q==='новый')await waitMock(50);d={items:[{...mockRepair,model:q||mockRepair.model}],counts:{open:1},filters:[{key:'open',title:'Открытые'}]};}
 else if(p==='/api/admin/repairs/1')d=mockRepair;
 else if(p.startsWith('/api/admin/repairs/1/')){if(m.delayNote)await waitMock(800);d={...mockRepair,notes:[{at:'28.11',text:'Тест'}]};}
 else if(p==='/api/admin/clients')d={items:[{tg_id:123,name:'Тест',username:'test'}]};
 else if(p==='/api/admin/plans')d={items:[{id:1,name:'VIP',price:100,days:30}]};
 else if(p==='/api/admin/clients/123'||p.startsWith('/api/admin/clients/123/'))d=mockClient;
 else if(p==='/api/admin/expiring')d={items:mockExp};
 else if(p==='/api/admin/expiring/123/remind')d={ok:true};
 else if(p==='/api/admin/finance')d={summary:mockSummary.finance,chart:mockSummary.chart,by_method:[],rows:[]};
 else{status=404;d={detail:'unknown test path'};}
 return new Response(JSON.stringify(d),{status,headers:{'Content-Type':'application/json'}});
};
const originalAppend=document.head.appendChild.bind(document.head);
document.head.appendChild=function(node){
 if(node.tagName==='SCRIPT'&&node.getAttribute('src')==='/app/admin.js'){
  const onload=node.onload,onerror=node.onerror;
  setTimeout(()=>{if(window.mock.failAdminScript){onerror?.();return;}const script=document.createElement('script');script.textContent=__ADMIN__;originalAppend(script);onload?.();},10);
  return node;
 }return originalAppend(node);
};
"""
for k,v in {'DATA':DATA,'SUMMARY':SUMMARY,'REPAIR':REPAIR,'CLIENT':CLIENT,'SERVICES':SERVICES,'EXP':EXP,'ADMIN':ADMIN}.items():
    MOCK=MOCK.replace('__'+k+'__',json.dumps(v,ensure_ascii=False))

async def load(page, *, admin=True, fail_admin=False, fail_services=False):
    doc=re.sub(r'<link[^>]*>', '', PAGE)
    script=TG+';'+MOCK+f'window.mock.admin={str(admin).lower()};window.mock.failAdminScript={str(fail_admin).lower()};window.mock.failServices={str(fail_services).lower()};'
    doc=doc.replace('<script src="https://telegram.org/js/telegram-web-app.js"></script>', '<script>'+script+'</script>')
    await page.set_content(doc,wait_until='load')

async def posts(page): return await page.evaluate('window.mock.posts')

async def run():
    async with async_playwright() as p:
        browser=await p.chromium.launch(executable_path=os.environ.get('CHROMIUM_PATH','/usr/bin/chromium'),headless=True,args=['--no-sandbox','--disable-dev-shm-usage'])
        for width in [320,375,390,430]:
            ctx=await browser.new_context(viewport={'width':width,'height':852},is_mobile=True,has_touch=True,reduced_motion='reduce')
            
            page=await ctx.new_page(); errors=[]; page.on('pageerror',lambda e: errors.append(str(e)))
            await load(page); await page.locator('#tab-tariffs .card').first.wait_for()
            for tab in ['sub','services','repair','info','tariffs','admin']:
                await page.locator(f'nav [data-tab="{tab}"]').click()
                assert await page.locator(f'#tab-{tab}').is_visible(),tab
                assert await page.evaluate('document.documentElement.scrollWidth <= innerWidth'),(width,tab)
            await page.locator('#adm-body .kpi').first.wait_for()
            for section in ['repairs','clients','expiring','finance','summary']:
                await page.locator(f'[data-a="nav"][data-v="{section}"]').first.click()
                await page.wait_for_timeout(70)
                assert await page.evaluate('document.documentElement.scrollWidth <= innerWidth'),(width,section)
            assert await page.locator('#tab-admin').evaluate("el=>getComputedStyle(el).animationName")=='none'
            assert await page.evaluate("() => {const e=document.createElement('div');e.className='skeleton';document.body.append(e);const a=getComputedStyle(e,'::before').animationName;e.remove();return a}")=='none'
            assert not errors,errors
            await ctx.close(); print(f'PASS mobile width {width}: all tabs + admin sections + reduced motion')
        ctx=await browser.new_context(viewport={'width':390,'height':844}); 
        page=await ctx.new_page(); errors=[]; page.on('pageerror',lambda e: errors.append(str(e)))
        await load(page); await page.locator('nav [data-tab="admin"]').click(); await page.locator('#adm-body .kpi').first.wait_for()
        await page.locator('[data-a="nav"][data-v="repairs"]').click(); await page.locator('#rep-q').fill('старый'); await page.wait_for_timeout(420)
        await page.locator('#rep-q').fill('новый'); await page.wait_for_timeout(1000)
        assert 'новый' in await page.locator('#adm-list').inner_text() and 'старый' not in await page.locator('#adm-list').inner_text()
        print('PASS stale search response cannot replace latest')
        await page.locator('[data-a="repair"]').first.click(); await page.locator('#r-price').fill('100abc'); await page.locator('[data-a="r-price"]').click(); await page.wait_for_timeout(100)
        assert not any(path.endswith('/price') for path,_ in (await posts(page)))
        print('PASS invalid price prevented')
        await page.evaluate('window.mock.delayNote=true'); await page.locator('#r-note').fill('Тест'); await page.locator('[data-a="r-note"]').click(); await page.locator('[data-a="r-note"]').evaluate('(el)=>el.click()')
        await page.locator('[data-a="nav"][data-v="clients"]').click(); await page.locator('#cl-q').wait_for(); await page.wait_for_timeout(1000)
        assert await page.locator('#cl-q').is_visible(); assert sum(path.endswith('/note') for path,_ in (await posts(page)))==1
        print('PASS duplicate click suppressed; delayed mutation cannot overwrite another screen')
        await page.locator('#cl-q').fill('Тест'); await page.locator('[data-a="client"]').first.click(); await page.locator('[data-a="c-ext"]').first.click(); await page.wait_for_timeout(120)
        assert sum(path.endswith('/extend') for path,_ in (await posts(page)))==1
        await page.locator('[data-a="nav"][data-v="expiring"]').click(); await page.locator('[data-a="exp-remind"]').click(); await page.wait_for_timeout(150)
        assert await page.locator('[data-a="exp-remind"]').is_disabled(); await page.locator('[data-a="exp-all"]').click(); await page.wait_for_timeout(150)
        assert sum(path.endswith('/remind') for path,_ in (await posts(page)))==1
        print('PASS extend confirmation and reminder deduplication in current view')
        await page.locator('nav [data-tab="repair"]').click(); await page.locator('#r-model').fill('iPhone'); await page.locator('#r-city').fill('Москва'); await page.locator('#r-problem').fill('Экран'); await page.locator('#r-send').click(); await page.locator('#r-msg').filter(has_text='сохранена').wait_for(); assert await page.locator('#r-model').input_value()==''
        print('PASS repair saved with truthful delivery warning')
        await page.locator('nav [data-tab="sub"]').click(); await page.locator('#open-ch').click(); await page.wait_for_timeout(100); assert await page.evaluate('window.lastTelegramLink')=='https://t.me/+test'
        print('PASS subscription invite UI uses mock Telegram link')
        assert not errors,errors
        await ctx.close()
        ctx=await browser.new_context(viewport={'width':390,'height':844}); page=await ctx.new_page()
        await load(page,fail_admin=True,fail_services=True); await page.locator('nav [data-tab="admin"]').click(); await page.locator('[data-retry="admin"]').wait_for(); await page.evaluate('window.mock.failAdminScript=false'); await page.locator('[data-retry="admin"]').click(); await page.locator('#adm-body .kpi').first.wait_for()
        await page.locator('nav [data-tab="services"]').click(); await page.locator('[data-retry="services"]').wait_for(); await page.evaluate('window.mock.failServices=false'); await page.locator('[data-retry="services"]').click(); await page.locator('[data-buy]').wait_for()
        print('PASS offline script/services recovery')
        await ctx.close()
        ctx=await browser.new_context(); page=await ctx.new_page(); await load(page,admin=False); await page.evaluate("showTab('admin')"); await page.locator('#tab-tariffs .card').first.wait_for(); assert not await page.locator('nav [data-tab="admin"]').count(); assert await page.locator('#tab-tariffs').is_visible(); print('PASS non-staff admin deep link denied by interface')
        await ctx.close(); await browser.close()

if __name__=='__main__': asyncio.run(run())
