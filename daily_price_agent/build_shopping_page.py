"""Generate the shopping-cart web page (installable PWA) from today's price data.

Reads output/prices.json (written by main.py) and produces output/shopping_page.html,
plus copies the PWA assets (manifest, service worker, icons) into output/ so the page
can be installed on Android ("Add to home screen") and used offline.

The embedded shopping data can be encrypted with a passphrase (AES-GCM, WebCrypto-
compatible). Use that for a public GitHub Pages site: the page then asks for the
passphrase once per device and keeps it in local storage.

Usage:
  python main.py                          # refresh prices.json (all watchlist items)
  python build_shopping_page.py           # plain local page (localhost server)
  python build_shopping_page.py --passphrase "my secret"   # encrypted page for public hosting
  PAGE_PASSPHRASE="my secret" python build_shopping_page.py
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
from datetime import date
from pathlib import Path

import config
from secure_data import encrypt_bytes

BASE = Path(__file__).resolve().parent
OUT = BASE / "output"
PWA = BASE / "pwa"


def _clean_platforms(data: dict) -> dict:
    """Drop platform entries that have neither a price nor a link (e.g. an
    Amazon option on a Flipkart-only item)."""
    for it in data.get("items", []):
        it["platforms"] = [
            p for p in it.get("platforms", [])
            if p.get("price") is not None or p.get("link_url")
        ]
    return data


def load_data() -> dict:
    p = OUT / "prices.json"
    if p.exists():
        with p.open(encoding="utf-8") as f:
            return _clean_platforms(json.load(f))
    # Fallback: historical-only data straight from the unified watchlist
    wp = config.WATCHLIST_PATH
    with wp.open(encoding="utf-8") as f:
        watch = json.load(f)
    items = []
    for x in watch:
        plats = []
        a = x.get("amazon") or {}
        if a.get("avg_price_inr") is not None:
            plats.append({
                "platform": "amazon", "price": a["avg_price_inr"], "source": "historical",
                "link_url": a.get("add_to_cart_url") or a.get("product_url", ""),
                "link_label": "Add to cart", "product_url": a.get("product_url", ""), "note": "",
            })
        f = x.get("flipkart") or {}
        if f.get("avg_price_inr") is not None:
            plats.append({
                "platform": f.get("platform", "flipkart"), "price": f["avg_price_inr"], "source": "historical",
                "link_url": f.get("product_url", ""), "link_label": "View product",
                "product_url": f.get("product_url", ""), "note": "",
            })
        if not plats:
            continue
        best = min(plats, key=lambda p: p["price"])
        items.append({
            "key": x.get("key", ""), "name": x.get("name", ""),
            "buy_count": x.get("total_buy_count_12m", 0),
            "best": {"platform": best["platform"], "price": best["price"], "source": "historical"},
            "platforms": plats,
        })
    return {"date": date.today().isoformat(), "pincode": config.PINCODE,
            "city": config.CITY, "items": items, "errors": []}


def copy_pwa_assets() -> None:
    """Copy manifest/service worker/icons next to the page (also used by GitHub Pages)."""
    if not PWA.exists():
        return
    icons_src = PWA / "icons"
    if icons_src.exists():
        shutil.copytree(icons_src, OUT / "icons", dirs_exist_ok=True)
    for name in ("manifest.webmanifest", "sw.js"):
        src = PWA / name
        if src.exists():
            shutil.copy2(src, OUT / name)


HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>Shopping cart builder</title>
<meta name="theme-color" content="#0a8f6a">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="default">
<link rel="manifest" href="./manifest.webmanifest">
<link rel="icon" href="./icons/favicon.ico" sizes="any">
<link rel="icon" type="image/png" sizes="192x192" href="./icons/icon-192.png">
<link rel="apple-touch-icon" href="./icons/apple-touch-icon.png">
<style>
:root{--amz:#b5651d;--fk:#0a8f6a;--min:#c0392b;--blk:#f8cb46;--ins:#fc8019;--bg:#f6f7f9;--card:#fff;--line:#e3e6ea;--ink:#1c2024;--mut:#6b7280}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html{-webkit-text-size-adjust:100%}
body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Arial,sans-serif;background:var(--bg);color:var(--ink);font-size:15px;line-height:1.35;padding-bottom:290px}
header{background:#fff;border-bottom:1px solid var(--line);padding:10px 14px;position:sticky;top:0;z-index:30;display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.brand{display:flex;flex-direction:column;gap:1px;min-width:0}
h1{font-size:17px;margin:0;white-space:nowrap}
.sub{color:var(--mut);font-size:11px}
header input[type=search]{flex:1 1 240px;height:42px;padding:8px 12px;border:1px solid var(--line);border-radius:10px;font-size:14px;min-width:0;background:#fff}
.hbtns{display:flex;gap:6px;flex-wrap:wrap}
button{border:1px solid var(--line);background:#fff;border-radius:9px;cursor:pointer;font-size:13px;font-family:inherit;min-height:38px;padding:8px 12px;color:var(--ink)}
button:hover{border-color:#9aa0a6}
button.primary{background:#111;color:#fff;border-color:#111}
button.amz{background:var(--amz);color:#fff;border-color:var(--amz)}
button.fk{background:var(--fk);color:#fff;border-color:var(--fk)}
button.min{background:var(--min);color:#fff;border-color:var(--min)}
button.blk{background:var(--blk);color:#1c2024;border-color:var(--blk)}
button.ins{background:var(--ins);color:#fff;border-color:var(--ins)}
button:disabled{opacity:.6;cursor:default}
.livebar{max-width:1180px;margin:8px auto 0;padding:0 14px;display:flex;align-items:center;gap:8px;font-size:12px;color:var(--mut)}
.dot{width:9px;height:9px;border-radius:50%;background:#9aa0a6;display:inline-block;flex:0 0 auto}
.dot.live{background:#1e8e3e;box-shadow:0 0 0 3px #e6f4ea}
.dot.work{background:#f9ab00;box-shadow:0 0 0 3px #fef7e0;animation:pulse 1s infinite}
.dot.err{background:#d93025;box-shadow:0 0 0 3px #fce8e6}
.dot.off{background:#9aa0a6}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.4}}
.mini{margin-left:auto;min-height:30px;padding:3px 10px;font-size:11px;flex:0 0 auto}
.wrap{max-width:1180px;margin:0 auto;padding:14px 14px 24px}
.note{background:#fff8e1;border:1px solid #ffe08a;border-radius:10px;font-size:12.5px;margin:0 0 12px;padding:10px 12px}
.note summary{cursor:pointer;font-weight:600}
.note p{margin:8px 0 0}
.note .tiny{color:#6b5b1e}
.toolbar{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:12px}
.chip{padding:7px 11px;border-radius:20px;font-size:12px;min-height:34px;background:#fff}
.chip.on{background:#111;color:#fff;border-color:#111}
.item{background:var(--card);border:1px solid var(--line);border-radius:12px;margin-bottom:9px;padding:11px 12px;display:grid;grid-template-columns:32px 1fr;gap:7px;align-items:start}
.item.off{opacity:.72}
.item .chkwrap{display:flex;justify-content:center;align-items:flex-start;padding-top:1px;min-height:40px;cursor:pointer}
.item .chk{width:22px;height:22px;margin-top:2px}
.ihead{display:flex;gap:10px;align-items:flex-start;justify-content:space-between}
.item h3{margin:0;font-size:14.5px;font-weight:600;line-height:1.3}
.qtybox{display:flex;align-items:center;gap:5px;color:var(--mut);font-size:11px;white-space:nowrap;flex:0 0 auto}
.qty{width:52px;height:34px;padding:4px 6px;border:1px solid var(--line);border-radius:8px;font-size:13px;text-align:center;background:#fff}
.meta{color:var(--mut);font-size:11px;margin-top:3px}
.opts{display:flex;gap:6px;flex-wrap:wrap;margin-top:9px}
.opt{border:1px solid var(--line);border-radius:9px;padding:8px 10px;cursor:pointer;font-size:12px;background:#fff;display:flex;gap:7px;align-items:center;min-height:40px;user-select:none}
.opt.sel{border-color:#111;box-shadow:0 0 0 1px #111 inset}
.opt.best{border-style:dashed}
.opt .p{font-weight:600}
.opt.amz .p{color:var(--amz)}.opt.fk .p{color:var(--fk)}.opt.min .p{color:var(--min)}.opt.blk .p{color:#9a6700}.opt.ins .p{color:#c2410c}
.opt .pr{font-weight:700;font-variant-numeric:tabular-nums}
.tag{font-size:9px;padding:1px 5px;border-radius:6px;background:#eee;color:#666;white-space:nowrap}
.tag.live{background:#e6f4ea;color:#137333}.tag.hist{background:#fef7e0;color:#a05a00}
.tag.unav{background:#fce8e6;color:#a50e0e}.tag.best{background:#111;color:#fff}
.empty{background:#fff;border:1px dashed var(--line);border-radius:12px;padding:22px;text-align:center;color:var(--mut);font-size:13px}
.summary{position:fixed;bottom:0;left:0;right:0;background:#fff;border-top:1px solid var(--line);padding:8px 12px calc(8px + env(safe-area-inset-bottom,0px));z-index:25;box-shadow:0 -2px 12px rgba(0,0,0,.07)}
.inner{max-width:1180px;margin:0 auto}
.sumline{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.sumline strong{font-size:15px}
.pill{padding:2px 8px;border-radius:10px;font-size:11px;background:#f0f0f0;white-space:nowrap}
.sumactions{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:6px;margin-top:7px}
.sumactions button{min-width:0;padding:9px 4px;font-size:12px;font-weight:600;white-space:nowrap;min-height:42px;overflow:hidden;text-overflow:ellipsis}
.plist{margin-top:8px;max-height:min(26vh,220px);overflow:auto;display:none;border:1px solid var(--line);border-radius:10px;padding:9px 10px;background:#fafafa;font-size:12.5px}
.plist.show{display:block}.plist h4{margin:8px 0 4px;font-size:12px}.plist h4:first-child{margin-top:0}
.plist div{padding:3px 0}
.plist label{display:flex;gap:7px;align-items:center;min-height:32px}
.done{text-decoration:line-through;color:var(--mut)}
@media(min-width:760px){
  header{padding:12px 20px}
  header input[type=search]{flex:1 1 260px;max-width:340px}
  .wrap{padding:18px 20px 24px}
  .inner{display:flex;align-items:center;gap:16px}
  .sumline{flex:0 0 auto}
  .sumactions{display:flex;flex:1;flex-wrap:wrap;justify-content:flex-end;margin:0;gap:5px}
  .sumactions button{flex:0 0 auto;padding:8px 11px}
  .plist{max-height:230px}
  body{padding-bottom:150px}
  .toast{bottom:calc(140px + env(safe-area-inset-bottom,0px))}
}
.sheet{position:fixed;inset:0;background:rgba(15,23,42,.48);z-index:60;display:flex;align-items:flex-end;justify-content:center;padding:0}
.sheet[hidden]{display:none}
.sheetcard{background:#fff;width:100%;max-width:620px;max-height:86vh;display:flex;flex-direction:column;border-radius:18px 18px 0 0;box-shadow:0 -8px 30px rgba(0,0,0,.25);padding-bottom:env(safe-area-inset-bottom,0px)}
.sheethead{display:flex;align-items:center;gap:10px;padding:14px 16px 10px;border-bottom:1px solid var(--line)}
.sheethead h2{font-size:16px;margin:0;flex:1}
.sheethead .x{border:0;background:#f0f0f0;border-radius:50%;width:34px;height:34px;min-height:34px;padding:0;font-size:15px}
.sheetbody{padding:12px 16px;overflow:auto;flex:1}
.sheetbody h4{margin:16px 0 8px;font-size:12.5px;color:var(--mut);text-transform:uppercase;letter-spacing:.03em}
.sheetnote{margin:0 0 12px;font-size:13px;color:#374151}
.openlink{display:flex;align-items:center;gap:10px;border:1px solid var(--line);border-radius:11px;padding:12px;margin-bottom:8px;text-decoration:none;color:var(--ink);background:#fff;min-height:52px}
.openlink.primary{background:#111;color:#fff;border-color:#111;font-weight:600}
.openlink .olname{flex:1;font-size:13.5px;line-height:1.3}
.openlink .olmeta{color:var(--mut);font-size:11px;white-space:nowrap}
.openlink.primary .olmeta{color:#d1d5db}
.openlink .olgo{font-size:11px;font-weight:700;color:var(--fk);white-space:nowrap}
.openlink.primary .olgo{color:#a7f3d0}
.sheetfoot{padding:10px 16px calc(10px + env(safe-area-inset-bottom,0px));border-top:1px solid var(--line)}
.sheetfoot button{width:100%;min-height:46px;font-size:14px}
@media(min-width:760px){.sheet{align-items:center;padding:20px}.sheetcard{border-radius:18px}.sheetfoot{padding-bottom:12px}}
.lock{position:fixed;inset:0;background:linear-gradient(160deg,#0f766e,#065f46);z-index:100;display:flex;align-items:center;justify-content:center;padding:22px}
.lock[hidden]{display:none}
.lockcard{background:#fff;border-radius:18px;max-width:400px;width:100%;padding:26px 22px;box-shadow:0 20px 50px rgba(0,0,0,.3);text-align:center}
.lockicon{border-radius:14px}
.lockcard h2{margin:14px 0 6px;font-size:19px}
.lockcard p{margin:0 0 16px;color:var(--mut);font-size:13px}
.lockcard input[type=password]{width:100%;height:46px;padding:8px 12px;border:1px solid var(--line);border-radius:10px;font-size:16px;margin-bottom:10px}
.remember{display:flex;gap:8px;align-items:center;justify-content:center;font-size:12.5px;color:#374151;margin-bottom:14px}
.remember input{width:17px;height:17px}
.lockcard button{width:100%;min-height:46px;font-size:15px}
.lockerr{color:#b42318;font-size:12.5px;margin-top:10px}
.toast{position:fixed;left:50%;bottom:calc(165px + env(safe-area-inset-bottom,0px));transform:translate(-50%,14px);background:#111;color:#fff;padding:9px 14px;border-radius:20px;font-size:12.5px;opacity:0;pointer-events:none;transition:opacity .2s,transform .2s;z-index:70;max-width:88vw;text-align:center}
.toast.show{opacity:1;transform:translate(-50%,0)}
.installhint{max-width:1180px;margin:8px auto 0;padding:0 14px}
.installhint[hidden]{display:none}
.installhint .ih{display:flex;gap:8px;align-items:center;flex-wrap:wrap;background:#e8f5ef;border:1px solid #b7e1cf;border-radius:10px;padding:8px 10px;font-size:12px;color:#14532d}
.installhint .ih span{flex:1 1 220px;min-width:0}
.installhint button{min-height:32px;padding:4px 10px;font-size:11.5px;background:#fff}
.selmark{font-size:11px;font-weight:700;color:#0a8f6a}
.item.on{border-color:#0a8f6a}
@media(min-width:760px){.toast{bottom:calc(92px + env(safe-area-inset-bottom,0px))}}
</style></head><body>
<header>
  <div class="brand"><h1>Cart builder</h1><div class="sub" id="subline">Loading…</div></div>
  <input type="search" id="q" placeholder="Search items…" enterkeyhint="search" autocomplete="off" aria-label="Search items">
  <div class="hbtns">
    <button id="installBtn" class="primary" hidden>Install app</button>
    <button onclick="selectBest()">Select best</button>
    <button onclick="clearAll()">Clear</button>
  </div>
</header>
<div class="livebar"><span id="dot" class="dot off"></span><span id="livetext">Loading…</span><button id="refreshBtn" class="mini" onclick="refreshNow()" hidden>Refresh</button></div>
<div class="installhint" id="installHint" hidden><div class="ih">
  <span><strong>Install on phone:</strong> open in Chrome → menu ⋮ → <strong>Install app</strong> / Add to home screen. Share this link on WhatsApp to install it on another phone (no APK needed).</span>
  <button onclick="shareApp()">Share link</button>
  <button onclick="hideInstallHint()" aria-label="Hide install tip">✕</button>
</div></div>
<div class="wrap">
  <details class="note"><summary>How this works</summary>
    <p>Prices are live where available, otherwise your historical average — labelled <span class="tag hist">hist</span>, with <span class="tag unav">no offer</span> when the platform currently has no buyable offer at your pincode (hover/tap-hold for the reason; Amazon Fresh needs the signed-in storefront). <strong>Blinkit</strong> and <strong>Swiggy Instamart</strong> show a live price only when the item is confidently matched and in stock at your pincode; otherwise they are left out for that item.</p>
    <p><strong>To order:</strong> ① tick the items you need → ② tap the store/price you want for each → ③ tap <strong>Amazon</strong>, <strong>Flipkart</strong>, <strong>Minutes</strong>, <strong>Blinkit</strong> or <strong>Instamart</strong> in the bar at the bottom. Ticking an item only builds your list — it does not place an order by itself. <strong>Amazon</strong> adds all selected Amazon items with their quantities in one tap. <strong>Flipkart / Minutes / Blinkit / Instamart</strong> open each product page — tap <em>Add to cart</em> there while logged in (for Blinkit and Instamart you can also add it in their app).</p>
    <p class="tiny">Install on Android: open this page in Chrome → menu ⋮ → <strong>Install app / Add to home screen</strong>. Share this link on WhatsApp to install it on another phone (there is no APK); the same passphrase unlocks the list on that phone. The app works offline with the last daily update.</p>
  </details>
  <div class="toolbar" id="toolbar">
    <button class="chip on" data-f="all" onclick="setFilter('all')">All <span id="cntAll">0</span></button>
    <button class="chip" data-f="sel" onclick="setFilter('sel')">Selected <span id="cntSel">0</span></button>
    <button class="chip" data-f="both" onclick="setFilter('both')">Both platforms <span id="cntBoth">0</span></button>
  </div>
  <div id="list"></div>
</div>
<div class="summary" id="summary">
  <div class="inner">
    <div class="sumline">
      <strong id="cnt">0 items selected</strong>
      <span class="pill" id="est">Est. ₹0</span>
      <span class="pill" id="brk">A 0 · F 0 · M 0 · B 0 · I 0</span>
    </div>
    <div class="sumactions">
      <button class="amz" onclick="openPlatform('amazon')" title="Add all selected Amazon items to your Amazon cart">Amazon</button>
      <button class="fk" onclick="openPlatform('flipkart')" title="Open selected Flipkart product pages">Flipkart</button>
      <button class="min" onclick="openPlatform('flipkart_minutes')" title="Open selected Flipkart Minutes product pages">Minutes</button>
      <button class="blk" onclick="openPlatform('blinkit')" title="Open selected Blinkit product pages">Blinkit</button>
      <button class="ins" onclick="openPlatform('instamart')" title="Open selected Swiggy Instamart product pages">Instamart</button>
      <button onclick="shareList()" title="Share your shopping list">Share list</button>
      <button onclick="toggleList()" title="Show your checklist">Checklist</button>
      <button onclick="shareApp()" title="Send this app link on WhatsApp">Share app</button>
    </div>
  </div>
  <div class="plist" id="plist"></div>
</div>
<div class="sheet" id="sheet" hidden onclick="if(event.target===this)closeSheet()">
  <div class="sheetcard" role="dialog" aria-modal="true" aria-labelledby="sheetTitle">
    <div class="sheethead"><h2 id="sheetTitle"></h2><button class="x" onclick="closeSheet()" aria-label="Close">✕</button></div>
    <div class="sheetbody" id="sheetBody"></div>
    <div class="sheetfoot"><button class="primary" onclick="closeSheet()">Done</button></div>
  </div>
</div>
<div class="lock" id="lock" hidden>
  <div class="lockcard">
    <img src="./icons/icon-192.png" alt="" width="64" height="64" class="lockicon">
    <h2>Your shopping list</h2>
    <p>Enter the passphrase to unlock the items and prices on this device. It is remembered only on this phone.</p>
    <form id="lockForm">
      <input id="pass" type="password" autocomplete="current-password" placeholder="Passphrase" required>
      <label class="remember"><input type="checkbox" id="remember" checked> Remember on this device</label>
      <button class="primary" type="submit" id="unlockBtn">Unlock</button>
      <div class="lockerr" id="lockErr" hidden>Wrong passphrase — try again.</div>
    </form>
  </div>
</div>
<div class="toast" id="toast" role="status"></div>
__PAYLOAD__
<script>
const $=id=>document.getElementById(id);
const LS_STATE='cartbuilder', LS_PASS='cartbuilder_pass';
const PLAT={amazon:{name:'Amazon',cls:'amz'},flipkart:{name:'Flipkart',cls:'fk'},flipkart_minutes:{name:'Minutes',full:'Flipkart Minutes',cls:'min'},blinkit:{name:'Blinkit',cls:'blk'},instamart:{name:'Instamart',full:'Swiggy Instamart',cls:'ins'}};
const PLAT_ORDER=['amazon','flipkart','flipkart_minutes','blinkit','instamart'];
let DATA=null, ITEMS=[], filterMode='all', apiOk=false, pollTimer=null, toastTimer=null;
let state=(()=>{try{return JSON.parse(localStorage.getItem(LS_STATE)||'{}')}catch(e){return {}}})();

function save(){try{localStorage.setItem(LS_STATE,JSON.stringify(state))}catch(e){}}
function get(i){let s=state[i.key]||{on:false,plat:bestOf(i),qty:1,added:false};if(!i.platforms.some(p=>p.platform===s.plat)){s={...s,plat:bestOf(i)};state[i.key]=s}return s}
function bestOf(i){return (i.best&&i.best.platform)||(i.platforms[0]&&i.platforms[0].platform)||''}
function money(v){return v==null?'—':'₹'+Number(v).toLocaleString('en-IN',{maximumFractionDigits:0})}
function esc(s){return (s||'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
function escAttr(s){return (s||'').replace(/&/g,'&amp;').replace(/"/g,'&quot;').replace(/'/g,'&#39;').replace(/</g,'&lt;')}
function toast(msg){const el=$('toast');el.textContent=msg;el.classList.add('show');clearTimeout(toastTimer);toastTimer=setTimeout(()=>el.classList.remove('show'),2600)}

function setLive(text,cls){$('livetext').textContent=text;$('dot').className='dot '+cls}
function snapshotStatus(){
  const d=(DATA&&DATA.date)||'';
  const local=['localhost','127.0.0.1'].includes(location.hostname)||location.protocol==='file:';
  if(local && location.protocol!=='file:') setLive('Live server not reachable — showing saved snapshot'+(d?' ('+d+')':''),'off');
  else setLive('Daily snapshot'+(d?' · '+d:'')+' · updates every morning','off');
}
function setSubline(){
  const d=DATA||{};
  $('subline').textContent=[d.date,d.pincode?'Pincode '+d.pincode:'',d.city||''].filter(Boolean).join(' · ');
}

function render(){
  if(!DATA) return;
  const q=$('q').value.trim().toLowerCase();
  const list=$('list'); list.innerHTML='';
  let shown=0;
  ITEMS.forEach(i=>{
    const s=get(i);
    if(filterMode==='sel' && !s.on) return;
    if(filterMode==='both' && i.platforms.length<2) return;
    if(q && !i.name.toLowerCase().includes(q)) return;
    shown++;
    let opts='';
    i.platforms.forEach(p=>{
      const sel=s.on&&s.plat===p.platform;
      const isBest=i.best&&i.best.platform===p.platform;
      const pn=PLAT[p.platform]||{name:p.platform,cls:''};
      const why=p.note?` title="${esc(p.note)}"`:'';
      const noOffer=(p.available===false&&p.source!=='live')?'<span class="tag unav">no offer</span>':'';
      opts+=`<div class="opt ${pn.cls}${sel?' sel':''}${isBest?' best':''}" role="button" tabindex="0"${why} onclick="pick('${escAttr(i.key)}','${p.platform}')" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();pick('${escAttr(i.key)}','${p.platform}')}">
        <span class="p">${pn.name}</span><span class="pr">${money(p.price)}</span>
        <span class="tag ${p.source==='live'?'live':'hist'}" title="${p.source==='live'?'Live price':'Historical average'}">${p.source==='live'?'live':'hist'}</span>${noOffer}${isBest?'<span class="tag best">best</span>':''}${sel?'<span class="selmark">✓</span>':''}
      </div>`;
    });
    const el=document.createElement('div');
    el.className='item'+(s.on?' on':' off');
    el.innerHTML=`<label class="chkwrap"><input type="checkbox" class="chk" ${s.on?'checked':''} onchange="toggle('${escAttr(i.key)}',this.checked)" aria-label="Select ${escAttr(i.name)}"></label>
      <div>
        <div class="ihead"><h3>${esc(i.name)}</h3>
          <label class="qtybox">Qty <input class="qty" type="number" inputmode="numeric" min="1" max="99" value="${s.qty||1}" onchange="qty('${escAttr(i.key)}',this.value)"></label>
        </div>
        <div class="meta">bought ${i.buy_count}× in 12 months</div>
        <div class="opts">${opts}</div>
      </div>`;
    list.appendChild(el);
  });
  if(!shown) list.innerHTML='<div class="empty">'+(ITEMS.length?'No items match this view.':'No items in this snapshot.')+'</div>';
  summary();
  syncBarHeight();
}

function toggle(k,v){const i=ITEMS.find(x=>x.key===k);const s=get(i);s.on=v;state[k]=s;save();render();if(v)maybeOrderHint()}
function pick(k,p){const i=ITEMS.find(x=>x.key===k);const s=get(i);s.plat=p;s.on=true;state[k]=s;save();render();maybeOrderHint()}
function maybeOrderHint(){
  try{if(localStorage.getItem('orderHintShown')==='1')return;localStorage.setItem('orderHintShown','1')}catch(e){}
  setTimeout(()=>toast('Selected. Now tap a store button below to add it to your cart.'),350);
}
function qty(k,v){const i=ITEMS.find(x=>x.key===k);const s=get(i);s.qty=Math.max(1,Math.min(99,parseInt(v)||1));state[k]=s;save();summary()}
function selectBest(){ITEMS.forEach(i=>{const s=get(i);state[i.key]={on:true,plat:bestOf(i),qty:s.qty||1,added:!!s.added}});save();render()}
function clearAll(){state={};save();$('q').value='';filterMode='all';syncFilterChips();closeSheet();render()}
function selected(){return ITEMS.filter(i=>get(i).on)}
function setFilter(mode){filterMode=mode;syncFilterChips();render()}
function syncFilterChips(){document.querySelectorAll('.chip').forEach(c=>c.classList.toggle('on',c.dataset.f===filterMode))}

function summary(){
  if(!DATA) return;
  const s=selected();
  let total=0;const c={amazon:0,flipkart:0,flipkart_minutes:0,blinkit:0,instamart:0};
  s.forEach(i=>{const st=get(i);const p=i.platforms.find(x=>x.platform===st.plat);
    if(p&&p.price!=null) total+=p.price*(st.qty||1);
    if(c[st.plat]!=null) c[st.plat]++;});
  $('cnt').textContent=s.length+(s.length===1?' item selected':' items selected');
  $('est').textContent='Est. '+money(total);
  $('brk').textContent=`A ${c.amazon} · F ${c.flipkart} · M ${c.flipkart_minutes} · B ${c.blinkit} · I ${c.instamart}`;
  $('cntAll').textContent=ITEMS.length;
  $('cntSel').textContent=s.length;
  $('cntBoth').textContent=ITEMS.filter(i=>i.platforms.length>1).length;
  const pl=$('plist');pl.innerHTML='';
  PLAT_ORDER.forEach(p=>{
    const rows=s.filter(i=>get(i).plat===p);if(!rows.length)return;
    const h=document.createElement('h4');h.textContent=(PLAT[p].full||PLAT[p].name)+' ('+rows.length+')';pl.appendChild(h);
    rows.forEach(i=>{const st=get(i);const d=document.createElement('div');
      d.innerHTML=`<label><input type="checkbox" class="chk add" data-k="${escAttr(i.key)}" ${st.added?'checked':''}> <span class="${st.added?'done':''}">${esc(i.name)} × ${st.qty||1}</span></label>`;pl.appendChild(d);});
  });
  pl.querySelectorAll('.add').forEach(x=>x.onchange=()=>{const i=ITEMS.find(y=>y.key===x.dataset.k);const st=get(i);st.added=x.checked;state[i.key]=st;save();summary()});
}
function toggleList(){const p=$('plist');p.classList.toggle('show');syncBarHeight()}
function syncBarHeight(){const bar=$('summary');document.body.style.paddingBottom=(bar.offsetHeight+22)+'px'}
window.addEventListener('resize',syncBarHeight);

function linksFor(p){
  return selected().filter(i=>get(i).plat===p).map(i=>{
    const st=get(i);const pl=i.platforms.find(x=>x.platform===p);
    let url=pl&&pl.link_url;
    if(p==='amazon'&&url){url=url.replace(/Quantity(?:\.SS)?\.1=\d+/, 'Quantity.SS.1='+(st.qty||1));}
    return {name:i.name,qty:st.qty||1,price:pl&&pl.price,url:url,platform:p};
  }).filter(x=>x.url);
}
function asinOf(url){
  if(!url) return '';
  const m=url.match(/[?&]ASIN(?:\.\d+)?=([A-Z0-9]{10})/i)||url.match(/\/dp\/([A-Z0-9]{10})/i);
  return m?m[1].toUpperCase():'';
}
function amazonBulkUrl(ls){
  const map=new Map();
  ls.forEach(x=>{const a=asinOf(x.url);if(a)map.set(a,(map.get(a)||0)+(x.qty||1));});
  if(!map.size) return '';
  const params=new URLSearchParams();
  let i=1;
  for(const [asin,q] of map){params.set('ASIN.'+i,asin);params.set('Quantity.'+i,String(Math.min(99,q)));i++;}
  return 'https://www.amazon.in/gp/aws/cart/add.html?'+params.toString();
}
function showSheet(title,html){$('toast').classList.remove('show');$('sheetTitle').textContent=title;$('sheetBody').innerHTML=html;$('sheet').hidden=false;document.body.style.overflow='hidden'}
function closeSheet(){$('sheet').hidden=true;document.body.style.overflow=''}
function openPlatform(p){
  const ls=linksFor(p);
  if(!ls.length){toast('No selected items on '+PLAT[p].name);return}
  let body='';
  if(p==='amazon'){
    const bulk=amazonBulkUrl(ls);
    body+='<p class="sheetnote">One tap adds every selected item with its quantity to your Amazon cart. Review the cart before paying.</p>';
    if(bulk) body+=`<a class="openlink primary" target="_blank" rel="noopener" href="${escAttr(bulk)}"><span class="olname">Add all ${ls.length} item${ls.length>1?'s':''} to Amazon cart</span><span class="olgo">Open</span></a>`;
    body+='<a class="openlink" target="_blank" rel="noopener" href="https://www.amazon.in/gp/cart/view.html"><span class="olname">Open my Amazon cart</span><span class="olgo">Open</span></a>';
    body+='<h4>Or add individually</h4>';
  } else {
    const nm=PLAT[p].full||PLAT[p].name;
    const quick=(p==='blinkit'||p==='instamart');
    body+=`<p class="sheetnote">Tap an item to open its product page, then tap <strong>Add to cart</strong> in ${nm}${quick?' (or add it in the '+nm+' app)':''} while logged in.</p>`;
  }
  ls.forEach(x=>{
    body+=`<a class="openlink" target="_blank" rel="noopener" href="${escAttr(x.url)}"><span class="olname">${esc(x.name)}</span><span class="olmeta">×${x.qty} · ${money(x.price)}</span><span class="olgo">${p==='amazon'?'Add':'Open'}</span></a>`;
  });
  showSheet((PLAT[p].full||PLAT[p].name)+' · '+ls.length+' item'+(ls.length>1?'s':''),body);
}
function listText(){
  let t='Shopping list ('+((DATA&&DATA.date)||'')+')\n';
  PLAT_ORDER.forEach(p=>{
    const ls=linksFor(p);if(!ls.length)return;
    t+='\n'+(PLAT[p].full||PLAT[p].name)+' ('+ls.length+'):\n';
    ls.forEach(x=>{t+=' • '+x.name+' ×'+x.qty+' — '+x.url+'\n'});
  });
  return t;
}
async function shareList(){
  const t=listText();
  if(navigator.share){
    try{await navigator.share({title:'Shopping list',text:t});return}catch(e){if(e&&e.name==='AbortError')return}
  }
  try{await navigator.clipboard.writeText(t);toast('List copied — paste it into WhatsApp or notes.')}
  catch(e){prompt('Copy this list:',t)}
}
async function shareApp(){
  const url=location.href.split('#')[0];
  const text='Our shopping list app. Open it in Chrome, install it from the menu, and ask me for the passphrase.';
  if(navigator.share){
    try{await navigator.share({title:'Shopping cart builder',text,url});return}catch(e){if(e&&e.name==='AbortError')return}
  }
  try{await navigator.clipboard.writeText(url);toast('App link copied — paste it into WhatsApp.')}
  catch(e){prompt('Copy this app link:',url)}
}
function hideInstallHint(){try{localStorage.setItem('installHintHidden','1')}catch(e){}$('installHint').hidden=true}
function initInstallHint(){
  if(!/^https?:$/.test(location.protocol))return;
  if(window.matchMedia&&window.matchMedia('(display-mode: standalone)').matches)return;
  try{if(localStorage.getItem('installHintHidden')==='1')return}catch(e){}
  $('installHint').hidden=false;
}

function initInstall(){
  let deferred=null;
  window.addEventListener('beforeinstallprompt',e=>{e.preventDefault();deferred=e;$('installBtn').hidden=false;});
  $('installBtn').onclick=async()=>{if(!deferred)return;deferred.prompt();try{await deferred.userChoice}catch(e){}deferred=null;$('installBtn').hidden=true;};
  window.addEventListener('appinstalled',()=>{$('installBtn').hidden=true;toast('Installed — open it from your home screen.')});
  if(window.matchMedia&&window.matchMedia('(display-mode: standalone)').matches)$('installBtn').hidden=true;
}
function initSW(){
  if(!('serviceWorker' in navigator))return;
  if(location.protocol!=='https:'&&!['localhost','127.0.0.1'].includes(location.hostname))return;
  window.addEventListener('load',()=>{navigator.serviceWorker.register('./sw.js').catch(()=>{})});
}

async function fetchPrices(force){
  if(location.protocol==='file:'||!DATA){snapshotStatus();return}
  try{
    const r=await fetch('/api/prices'+(force?'?refresh=1':''),{cache:'no-store'});
    if(!r.ok)throw new Error('HTTP '+r.status);
    const j=await r.json();
    apiOk=true;$('refreshBtn').hidden=false;
    if(j.data&&j.data.items&&j.data.items.length){
      DATA=j.data;ITEMS=j.data.items;setSubline();render();
    }
    if(j.refreshing){
      setLive('Fetching live prices… '+(j.progress||0)+'/'+(j.total||'?'),'work');
      clearTimeout(pollTimer);pollTimer=setTimeout(()=>fetchPrices(false),1500);
    }else if(j.error){
      setLive('Live fetch error: '+j.error,'err');
    }else if(j.updated){
      const t=new Date(j.updated);
      setLive('Live prices · updated '+t.toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'}),'live');
    }else{
      setLive('Snapshot — waiting for the first live fetch…','off');
      clearTimeout(pollTimer);pollTimer=setTimeout(()=>fetchPrices(false),2500);
    }
  }catch(e){
    apiOk=false;$('refreshBtn').hidden=true;snapshotStatus();
  }
}
function refreshNow(){if(!apiOk){toast('Live refresh needs the local server');return}setLive('Starting live price fetch…','work');fetchPrices(true)}

function boot(){
  ITEMS=(DATA&&DATA.items)||[];
  setSubline();
  syncFilterChips();
  render();
  fetchPrices(false);
}

// ---- passphrase-protected embedded data (public hosting) -------------------
function b64ToBytes(b64){const s=atob(b64);const u=new Uint8Array(s.length);for(let i=0;i<s.length;i++)u[i]=s.charCodeAt(i);return u}
async function decryptPayload(enc,pass){
  const baseKey=await crypto.subtle.importKey('raw',new TextEncoder().encode(pass),'PBKDF2',false,['deriveKey']);
  const key=await crypto.subtle.deriveKey(
    {name:'PBKDF2',salt:b64ToBytes(enc.salt),iterations:enc.iter,hash:'SHA-256'},
    baseKey,{name:'AES-GCM',length:256},false,['decrypt']);
  const plain=await crypto.subtle.decrypt({name:'AES-GCM',iv:b64ToBytes(enc.iv)},key,b64ToBytes(enc.ct));
  return JSON.parse(new TextDecoder().decode(plain));
}
async function start(){
  const dataEl=$('DATA'), encEl=$('ENC');
  if(dataEl&&dataEl.textContent.trim()){
    try{DATA=JSON.parse(dataEl.textContent)}catch(e){}
    if(DATA){boot();return}
  }
  if(!encEl){setLive('No shopping data in this page','err');return}
  if(!window.crypto||!crypto.subtle){setLive('This browser needs HTTPS to unlock the encrypted list','err');return}
  let enc;
  try{enc=JSON.parse(encEl.textContent)}catch(e){setLive('Corrupt shopping data','err');return}
  const saved=localStorage.getItem(LS_PASS);
  if(saved){
    try{DATA=await decryptPayload(enc,saved);boot();return}
    catch(e){localStorage.removeItem(LS_PASS)}
  }
  $('lock').hidden=false;
  $('lockForm').onsubmit=async ev=>{
    ev.preventDefault();
    const pass=$('pass').value;
    $('lockErr').hidden=true;$('unlockBtn').disabled=true;$('unlockBtn').textContent='Unlocking…';
    try{
      DATA=await decryptPayload(enc,pass);
      if($('remember').checked)localStorage.setItem(LS_PASS,pass);
      $('lock').hidden=true;$('pass').value='';
      boot();
    }catch(e){$('lockErr').hidden=false}
    finally{$('unlockBtn').disabled=false;$('unlockBtn').textContent='Unlock'}
  };
  $('pass').focus();
}

document.getElementById('q').oninput=render;
initInstall();initInstallHint();initSW();
start();
</script></body></html>"""


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--passphrase", default=os.environ.get("PAGE_PASSPHRASE", ""),
                    help="Encrypt the embedded shopping data (also read from PAGE_PASSPHRASE)")
    ap.add_argument("--plain", action="store_true",
                    help="Force plain (unencrypted) output even if PAGE_PASSPHRASE is set")
    args = ap.parse_args()

    data = load_data()
    payload_json = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    passphrase = "" if args.plain else (args.passphrase or "").strip()

    if passphrase:
        encrypted = encrypt_bytes(payload_json.encode("utf-8"), passphrase)
        payload_script = (
            '<script id="ENC" type="application/json">'
            + json.dumps(encrypted).replace("</", "<\\/")
            + "</script>"
        )
        mode = "encrypted"
    else:
        payload_script = '<script id="DATA" type="application/json">' + payload_json + "</script>"
        mode = "plain"

    page = HTML.replace("__PAYLOAD__", payload_script)
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / "shopping_page.html"
    path.write_text(page, encoding="utf-8")
    copy_pwa_assets()
    print(f"Wrote {path} ({len(page):,} bytes, {len(data['items'])} items, {mode})")


if __name__ == "__main__":
    main()
