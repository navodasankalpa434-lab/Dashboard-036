"""Add-ons: theme, flags, per-user prices, login log, backup/restore."""
import json, re
from flask import request, jsonify, Response

TABLES = ('users', 'settings', 'orders', 'wallet_tx', 'activity', 'user_prices', 'logins')


def install(G):
    app, tx, need, stamp = G['app'], G['tx'], G['need'], G['stamp']
    app.config['MAX_CONTENT_LENGTH'] = 20 * 1024 * 1024
    with tx() as c:
        c.execute('CREATE TABLE IF NOT EXISTS user_prices(user TEXT, region TEXT, price REAL, PRIMARY KEY(user,region))')
        c.execute('CREATE TABLE IF NOT EXISTS logins(id INTEGER PRIMARY KEY AUTOINCREMENT, time TEXT, user TEXT, ip TEXT, agent TEXT)')
        if 'glory' not in [r['name'] for r in c.execute('PRAGMA table_info(orders)')]:
            c.execute('ALTER TABLE orders ADD COLUMN glory INTEGER')
        c.commit()

    @app.after_request
    def log_login(res):
        if request.path == '/api/login' and res.status_code == 200:
            d = res.get_json()
            ip = request.headers.get('X-Forwarded-For', request.remote_addr or '').split(',')[0]
            with tx() as c:
                c.execute('INSERT INTO logins(time,user,ip,agent) VALUES(?,?,?,?)',
                          (stamp(), d['name'], ip[:60], request.headers.get('User-Agent', '')[:160]))
                c.commit()
        return res

    @app.route('/api/public')
    def public():
        return jsonify({'wa': G['get_setting']('whatsapp', '')})

    @app.route('/api/admin/tools', methods=['GET', 'POST'])
    def tools():
        u, err = need('admin')
        if err:
            return err
        if request.method == 'POST':
            d = G['body']()
            if 'wa' in d:
                G['set_setting']('whatsapp', re.sub(r'\D', '', str(d['wa']))[:15])
            else:
                user, region = str(d.get('user') or ''), str(d.get('region') or '').strip()
                price = G['money'](d.get('price'))
                with tx() as c:
                    if not region or not c.execute('SELECT 1 FROM users WHERE name=?', (user,)).fetchone():
                        return jsonify({'error': 'Choose a user and a server.'}), 400
                    if price > 0:
                        c.execute('INSERT OR REPLACE INTO user_prices VALUES(?,?,?)', (user, region, price))
                    else:
                        c.execute('DELETE FROM user_prices WHERE user=? AND region=?', (user, region))
                    c.commit()
            return jsonify({'ok': True})
        with tx() as c:
            q = lambda s: [dict(r) for r in c.execute(s)]
            return jsonify({'wa': G['get_setting']('whatsapp', ''),
                            'users': q("SELECT name,role FROM users WHERE role!='admin' ORDER BY name"),
                            'prices': q('SELECT * FROM user_prices ORDER BY user'),
                            'logins': q('SELECT * FROM logins ORDER BY id DESC LIMIT 100')})

    @app.route('/api/admin/backup')
    def backup():
        u, err = need('admin')
        if err:
            return err
        with tx() as c:
            data = {t: [dict(r) for r in c.execute('SELECT * FROM ' + t)] for t in TABLES}
        return Response(json.dumps(data), mimetype='application/json')

    @app.route('/api/admin/restore', methods=['POST'])
    def restore():
        u, err = need('admin')
        if err:
            return err
        data = G['body']()
        try:
            if not any(r.get('role') == 'admin' for r in data['users']):
                raise ValueError('no admin')
            with G['BUY_LOCK'], tx() as c:
                for t in TABLES:
                    cols = [r['name'] for r in c.execute('PRAGMA table_info(%s)' % t)]
                    c.execute('DELETE FROM ' + t)
                    for row in data.get(t, []):
                        keys = [k for k in cols if k in row]
                        c.execute('INSERT INTO %s(%s) VALUES(%s)' % (t, ','.join(keys), ','.join('?' * len(keys))),
                                  [row[k] for k in keys])
                c.execute('DELETE FROM sessions')
                c.commit()
        except Exception:
            return jsonify({'error': 'Invalid backup file. Nothing was changed.'}), 400
        return jsonify({'ok': True})

    html = G['INDEX_HTML'].replace('</head>', CSS + '</head>')
    G['INDEX_HTML'] = html.replace('</body>', JS + '</body>')


CSS = r'''<link href="https://fonts.googleapis.com/css2?family=Outfit:wght@600;700&family=Rajdhani:wght@600;700&display=swap" rel="stylesheet">
<style>
:root{--gold:#38d6c4;--gold2:#4aa8ff}
h1,h2,h3,.gc .name,.big{font-family:Rajdhani,sans-serif}#authTitle{font-family:Outfit,sans-serif;font-size:28px}
.btn.pri,.tabs button.on{color:#04131a}.logo i{background:linear-gradient(135deg,#38d6c4,#8b7bff);color:#fff}
.gc{border-color:#38d6c455}.gc .name{color:#eafffb}.opt.on{background:#0f2426}
@property --a{syntax:'<angle>';inherits:false;initial-value:0deg}
.lc{border:2px solid transparent;background:linear-gradient(#141416,#141416) padding-box,conic-gradient(from var(--a),#222 0 55%,#38d6c4,#4aa8ff,#c06bff,#222) border-box;animation:spin 4s linear infinite;box-shadow:0 0 34px #38d6c433}
@keyframes spin{to{--a:360deg}}
#wa{display:block;text-align:center;margin-top:12px;color:#25d366;border-color:#25d36655;text-decoration:none}
.flag{font-size:28px;margin-right:12px}.opt>div:first-child{display:flex;align-items:center}.opt.off{opacity:.55;cursor:not-allowed}
#cd{position:fixed;inset:0;z-index:60;background:#000d;display:grid;place-content:center;text-align:center}#cd b{font:700 90px Rajdhani;color:#38d6c4}
@media(prefers-reduced-motion:reduce){.lc{animation:none}}
</style>'''

JS = r'''<script>
const CC={SG:'SG',SINGAPORE:'SG',IND:'IN',IN:'IN',INDIA:'IN',BD:'BD',BANGLADESH:'BD',PK:'PK',PAKISTAN:'PK',ID:'ID',INDONESIA:'ID',TH:'TH',THAILAND:'TH',VN:'VN',VIETNAM:'VN',BR:'BR',BRAZIL:'BR',US:'US',TW:'TW',TAIWAN:'TW',RU:'RU',RUSSIA:'RU',MY:'MY',MALAYSIA:'MY',LK:'LK',EU:'EU',EUROPE:'EU'};
function flag(x){const k=CC[String(x.region_code).toUpperCase()]||CC[String(x.region_name).toUpperCase()];return k?String.fromCodePoint(...[...k].map(c=>127397+c.charCodeAt(0))):'🌐'}
$('authTitle').textContent='Welcome back';
fetch('/api/public').then(r=>r.json()).then(d=>{if(d.wa)$('swap').insertAdjacentHTML('afterend',`<a class="btn wide" id="wa" target="_blank" rel="noopener" href="https://wa.me/${esc(d.wa)}">WhatsApp admin</a>`)});
drawRegions=function(){$('regions').innerHTML=regions.map(x=>{const off=x.maintenance||(S.role!=='admin'&&!x.price_rs);
 return `<div class="opt ${off?'off':x.id===selRegion?'on':''}" ${off?'':`onclick="selRegion='${esc(x.id)}';drawRegions()"`}><div><span class="flag">${flag(x)}</span><div><b>${esc(x.region_name)}</b><div class="mut">${esc(x.tier)}</div></div></div><b>${x.maintenance?'🛠 Maintenance':S.role==='admin'?'Free':x.price_rs?rs(x.price_rs):'Price not set'}</b></div>`}).join('')||'No servers available.'};
loadStore=async function(){const r=await api('/api/store');if(!r.ok){$('regions').textContent=r.d.error;return}regions=r.d.regions;
 const ok=x=>!x.maintenance&&(S.role==='admin'||x.price_rs);if(!regions.some(x=>x.id===selRegion&&ok(x)))selRegion=(regions.find(ok)||{}).id||'';drawRegions()};
async function sync(){const r=await api('/api/state');if(!r.ok)return;S=r.d;$('wallet').textContent=rs(S.balance);
 $('wtx').innerHTML=S.walletTx.length?'<table>'+S.walletTx.map(t=>`<tr><td>${esc(t.time)}</td><td>${esc(t.note)}</td><td>${rs(t.amount)}</td></tr>`).join('')+'</table>':'No transactions yet.'}
buy=async function(){const clan=$('clanId').value.trim();if(busy)return;if(!selRegion||!/^\d{4,20}$/.test(clan))return toast('Choose a server and enter a numeric Guild ID.');
 if(!confirm('Launch for guild '+clan+'?'))return;busy=true;$('buyBtn').disabled=true;$('buyMsg').textContent='Launching…';
 const r=await api('/api/store/buy',{region:selRegion,clan_id:clan,request_id:Date.now()+'-'+Math.random().toString(36).slice(2)});
 if(!r.ok){busy=false;$('buyBtn').disabled=false;$('buyMsg').textContent=r.d.error;return}
 $('clanId').value='';$('buyMsg').textContent='Launched.';await sync();await loadOrders(true);
 document.body.insertAdjacentHTML('beforeend','<div id="cd"><b>10</b><div>Starting your group…</div></div>');
 let n=10;const t=setInterval(async()=>{$('cd').firstChild.textContent=--n;if(n)return;clearInterval(t);$('cd').remove();busy=false;$('buyBtn').disabled=false;await sync();go('home')},1000)};
toggleDet=async function(g){const el=$('det-'+g);if(!el.classList.toggle('hidden')){el.textContent='Loading…';const r=await api('/api/group/'+encodeURIComponent(g)+'/details');if(!r.ok){el.textContent=r.d.error;return}const d=r.d,v=x=>esc(x??'—');
 el.innerHTML=`<h3>${v(d.clan_name)} · Lv.${v(d.clan_level)}</h3><div class="mut">Clan total glory</div><div class="big">${v(d.clan_total)}</div><div class="kv"><div><small>Weekly</small><b>${v(d.weekly)}</b></div><div><small>Members</small><b>${v(d.members)}/${v(d.capacity)}</b></div><div><small>Captain</small><b>${v(d.captain)}</b></div></div><div class="chips">${d.accounts.map(a=>`<span class="chip">${esc(typeof a==='string'?a:a.nickname||a.name||a.account_id||a.id)}</span>`).join('')}</div>`}};
$('q').placeholder='Guild name, Guild ID or client name';
AT.push(['tools','Tools']);const draw0=drawAdmin;let T;
drawAdmin=async function(){if(aTab!=='tools')return draw0();const r=await api('/api/admin/tools');if(!r.ok)return toast(r.d.error);T=r.d;
 $('aBody').innerHTML=`<div class="card"><h3>Price for one user</h3><label>User</label><select id="tu">${T.users.map(u=>`<option value="${esc(u.name)}">${esc(u.name)} (${esc(u.role)})</option>`).join('')}</select><label>Server</label><select id="tr">${OV.regions.map(x=>`<option value="${esc(x.id)}">${esc(x.region_name)}</option>`).join('')}</select><label>Price Rs (0 removes it)</label><input id="tp" type="number" min="0"><button class="btn pri wide" onclick="tool({user:$('tu').value,region:$('tr').value,price:$('tp').value})">Save price</button>${T.prices.map(p=>`<div class="mut">${esc(p.user)} · ${esc(p.region)} · ${rs(p.price)}</div>`).join('')}</div>
 <div class="card"><h3>WhatsApp on login screen</h3><input id="tw" value="${esc(T.wa)}" placeholder="947XXXXXXXX"><button class="btn wide" onclick="tool({wa:$('tw').value})">Save number</button></div>
 <div class="card"><h3>Backup and restore</h3><button class="btn wide" onclick="backup()">Download backup</button><label>Restore from file (replaces all data)</label><input type="file" accept=".json" onchange="restore(this.files[0])"></div>
 <div class="card"><h3>Who logged in</h3>${T.logins.map(l=>`<div style="padding:6px 0"><b>${esc(l.user)}</b> · ${esc(l.time)}<div class="mut">${esc(l.ip)} · ${esc(l.agent)}</div></div>`).join('')}</div>`};
async function tool(b){const r=await api('/api/admin/tools',b);toast(r.ok?'Saved.':r.d.error);drawAdmin()}
async function backup(){const r=await api('/api/admin/backup');if(!r.ok)return toast(r.d.error);const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([JSON.stringify(r.d)]));a.download='glory-backup.json';a.click()}
async function restore(f){if(!f||!confirm('Replace ALL data with this backup?'))return;let d;try{d=JSON.parse(await f.text())}catch(e){return toast('Not a backup file.')}const r=await api('/api/admin/restore',d);if(!r.ok)return toast(r.d.error);toast('Restored. Sign in again.');logout(true)}
const go0=go;let first=true;go=function(p){if(first){first=false;const s=sessionStorage.gl_tab;if(s&&(s!=='admin'||S.role==='admin'))p=s}sessionStorage.gl_tab=p;go0(p)};
setInterval(()=>{if(tok&&S&&!document.hidden&&!busy)sync()},15000);
</script>'''
