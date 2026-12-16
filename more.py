"""Currency, bank transfer requests, guild tracking, FFGlory records."""
import re, uuid
from flask import request, jsonify
import extras

GETS = ('balance', 'transactions', 'group-history', 'activity-log', 'notifications', 'redeemed-coupons', 'glory-progression')
POSTS = {'redeem-coupon': 'code', 'cancel-transaction': 'transaction_id'}


def install(G):
    app, tx, need, money, ffg = G['app'], G['tx'], G['need'], G['money'], G['ffg']
    get, put = G['get_setting'], G['set_setting']
    app.config['MAX_CONTENT_LENGTH'] = 60 * 1024 * 1024
    with tx() as c:
        c.execute('CREATE TABLE IF NOT EXISTS topups(id TEXT PRIMARY KEY, user TEXT, time TEXT, amount REAL, method TEXT, receipt TEXT, status TEXT)')
        c.commit()
    if 'topups' not in extras.TABLES:
        extras.TABLES += ('topups',)

    def methods():
        return [m.strip() for m in get('pay_methods', '').split('\n') if m.strip()]

    @app.route('/api/rate')
    def rate():
        return jsonify({'rate': money(get('usd_rate', '350')) or 350})

    @app.route('/api/pay', methods=['GET', 'POST'])
    def pay():
        u, err = need()
        if err:
            return err
        d = G['body']()
        if request.method == 'POST' and 'methods' in d:
            if u['role'] != 'admin':
                return jsonify({'error': 'Not allowed.'}), 403
            put('pay_methods', str(d['methods'])[:2000])
            if money(d.get('rate')) > 0:
                put('usd_rate', money(d['rate']))
            return jsonify({'ok': True})
        if request.method == 'POST':
            amount, method, img = money(d.get('amount')), str(d.get('method')), str(d.get('receipt'))
            if not 0 < amount <= 1e7 or method not in methods():
                return jsonify({'error': 'Enter an amount and choose a payment method.'}), 400
            if len(img) > 700000 or not re.fullmatch(r'data:image/jpeg;base64,[A-Za-z0-9+/=]+', img):
                return jsonify({'error': 'Attach a receipt photo.'}), 400
            with G['BUY_LOCK'], tx() as c:
                if c.execute("SELECT COUNT(*) FROM topups WHERE user=? AND status='pending'", (u['name'],)).fetchone()[0] >= 5:
                    return jsonify({'error': 'You already have 5 requests waiting.'}), 400
                c.execute('INSERT INTO topups VALUES(?,?,?,?,?,?,?)',
                          (uuid.uuid4().hex, u['name'], G['stamp'](), amount, method, img, 'pending'))
                c.commit()
            return jsonify({'ok': True})
        with tx() as c:
            rows = c.execute("SELECT id,user,time,amount,method,status FROM topups WHERE ?='admin' OR user=? ORDER BY status='pending' DESC, time DESC LIMIT 100",
                             (u['role'], u['name']))
            return jsonify({'methods': methods(), 'requests': [dict(r) for r in rows]})

    @app.route('/api/pay/<tid>', methods=['GET', 'POST'])
    def pay_one(tid):
        u, err = need()
        if err:
            return err
        with G['BUY_LOCK'], tx() as c:
            r = c.execute('SELECT * FROM topups WHERE id=?', (tid,)).fetchone()
            if not r or (u['role'] != 'admin' and r['user'] != u['name']):
                return jsonify({'error': 'Request not found.'}), 404
            if request.method == 'GET':
                return jsonify({'receipt': r['receipt']})
            if u['role'] != 'admin':
                return jsonify({'error': 'Not allowed.'}), 403
            status = 'accepted' if G['body']().get('accept') is True else 'declined'
            if c.execute("UPDATE topups SET status=? WHERE id=? AND status='pending'", (status, tid)).rowcount != 1:
                return jsonify({'error': 'Already handled.'}), 409
            if status == 'accepted':
                if c.execute('UPDATE users SET coins=coins+? WHERE name=?', (r['amount'], r['user'])).rowcount != 1:
                    return jsonify({'error': 'User no longer exists.'}), 404
                G['wallet_tx'](c, r['user'], 'topup', r['amount'], 'Transfer - ' + r['method'], u['name'])
            c.commit()
        return jsonify({'ok': True})

    @app.route('/api/track')
    def track():
        u, err = need()
        if err:
            return err
        q = request.args.get('q', '').strip().lower()
        if len(q) < 3:
            return jsonify({'results': []})
        try:
            live = G['upstream_groups']()
        except (RuntimeError, ValueError):
            live = {}
        with tx() as c:
            rows = c.execute("SELECT * FROM orders WHERE status!='deleted' AND (clan_id=? OR instr(lower(clan_name),?)) ORDER BY created DESC LIMIT 20", (q, q)).fetchall()
        store = get('store_name', 'Glory FF')
        return jsonify({'results': [{
            'clan_name': r['clan_name'], 'clan_id': r['clan_id'], 'server': r['region_name'], 'created': r['created'],
            'seller': r['user'] if r['role'] == 'reseller' else store,
            'status': (live.get(r['group_id']) or {}).get('status') or r['status'],
            'glory': (live.get(r['group_id']) or {}).get('glory', r['glory'])} for r in rows]})

    @app.route('/api/admin/ffg/<name>', methods=['GET', 'POST'])
    def records(name):
        u, err = need('admin')
        if err:
            return err
        try:
            if request.method == 'POST' and name in POSTS:
                k = POSTS[name]
                return jsonify({'data': ffg('POST', '/api/client/' + name, {k: str(G['body']().get('value', ''))[:80]})})
            if request.method == 'GET' and name in GETS:
                path = '/api/client/' + name
                if name == 'glory-progression':
                    gid = request.args.get('value', '')
                    if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', gid):
                        return jsonify({'error': 'Enter a group ID.'}), 400
                    return jsonify({'data': ffg('GET', path, query={'group_id': gid})})
                return jsonify({'data': ffg('GET', path)})
        except (RuntimeError, ValueError) as e:
            return jsonify({'error': str(e)}), 502
        return jsonify({'error': 'Unknown action.'}), 404

    G['INDEX_HTML'] = G['INDEX_HTML'].replace('</body>', UI + '</body>')


UI = r'''<link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;700;800&display=swap" rel="stylesheet">
<style>
body,button,input,select,h1,h2,h3,.hd,.gc .name,.big,#authTitle,#cd b{font-family:'Plus Jakarta Sans',sans-serif}
.btn,.pill,.tabs button{border-radius:999px}input,select,textarea{border-radius:16px}
#sheet{position:fixed;inset:0;z-index:40;background:var(--bg);overflow:auto;padding:14px}#sheet>div{max-width:720px;margin:auto}
#sheet img{max-width:100%;border-radius:12px}textarea{width:100%;background:#0a0a0b;color:var(--txt);border:1px solid var(--line);padding:12px;font:inherit}
#menu{position:fixed;top:62px;right:12px;z-index:30;width:230px;box-shadow:0 12px 40px #000a}#menu .btn{width:100%;margin-top:8px}
</style>
<script>
let cur=localStorage.gl_cur||'LKR',RATE=350;
rs=n=>cur==='USD'?'$'+(Number(n||0)/RATE).toFixed(2):'Rs '+Number(n||0).toLocaleString('en-US',{maximumFractionDigits:2});
function repaint(){if(!S)return;$('wallet').textContent=rs(S.balance);sync();if(curP==='admin')drawAdmin();else go(curP)}
fetch('/api/rate').then(r=>r.json()).then(d=>{RATE=d.rate;repaint()});
const top0=document.querySelector('.top .row');top0.lastElementChild.remove();top0.insertAdjacentHTML('beforeend','<button class="pill" aria-label="Menu" style="color:inherit;cursor:pointer" onclick="menu()">☰</button>');
function menu(){if($('menu'))return $('menu').remove();const a=S.role==='admin';
 $('appView').insertAdjacentHTML('beforeend',`<div id="menu" class="card"><button class="btn" onclick="cur=cur==='LKR'?'USD':'LKR';localStorage.gl_cur=cur;menu();repaint()">Currency: ${cur} ⇄</button><button class="btn" onclick="menu();payPage()">${a?'Transfer requests':'Add money'}</button><button class="btn" onclick="menu();go('find')">Track a guild</button>${a?'<button class="btn" onclick="menu();records()">FFGlory records</button>':''}<button class="btn" onclick="menu();go('acc')">Account</button><button class="btn dng" onclick="menu();logout()">Log out</button></div>`)}
function sheet(h){$('sheet')?.remove();document.body.insertAdjacentHTML('beforeend',`<div id="sheet"><div><button class="btn" onclick="$('sheet').remove()">← Back</button><br><br>${h}</div></div>`)}
async function payPage(){const r=await api('/api/pay');if(!r.ok)return toast(r.d.error);const a=S.role==='admin',m=r.d.methods;
 const form=a?`<div class="card"><h3>Payment methods</h3><label>One per line, with account details</label><textarea id="pm" rows="4">${esc(m.join('\n'))}</textarea><label>1 USD in LKR</label><input id="pr" type="number" value="${RATE}"><button class="btn pri wide" onclick="paySave()">Save</button></div>`
 :`<div class="card"><h3>Add money</h3>${m.length?`<label>Amount (${cur})</label><input id="pa" type="number" min="0" step="0.01"><label>Payment method</label><select id="pm">${m.map(x=>`<option>${esc(x)}</option>`).join('')}</select><label>Receipt photo</label><input id="pf" type="file" accept="image/*"><button class="btn pri wide" id="ps" onclick="paySend()">Send request</button>`:'No payment methods yet. Contact the admin.'}</div>`;
 sheet(form+r.d.requests.map(x=>`<div class="card"><div class="row"><b>${rs(x.amount)}</b><span class="st ${x.status==='accepted'?'on':''}">${esc(x.status)}</span></div><div class="mut">${esc(x.user)} · ${esc(x.method)} · ${esc(x.time)}</div><button class="btn" onclick="receipt('${esc(x.id)}',this)">View receipt</button> ${a&&x.status==='pending'?`<button class="btn pri" onclick="decide('${esc(x.id)}',true)">Accept</button> <button class="btn dng" onclick="decide('${esc(x.id)}',false)">Decline</button>`:''}</div>`).join(''))}
async function paySave(){const r=await api('/api/pay',{methods:$('pm').value,rate:$('pr').value});if(!r.ok)return toast(r.d.error);RATE=+$('pr').value||RATE;toast('Saved.');repaint()}
async function paySend(){const f=$('pf').files[0],v=+$('pa').value;if(!f||!v)return toast('Add the amount and receipt.');$('ps').disabled=true;
 try{const i=await createImageBitmap(f),k=Math.min(1,1200/Math.max(i.width,i.height)),c=document.createElement('canvas');c.width=i.width*k;c.height=i.height*k;c.getContext('2d').drawImage(i,0,0,c.width,c.height);
 const r=await api('/api/pay',{amount:cur==='USD'?v*RATE:v,method:$('pm').value,receipt:c.toDataURL('image/jpeg',.7)});if(!r.ok){$('ps').disabled=false;return toast(r.d.error)}toast('Request sent.');payPage()}catch(e){$('ps').disabled=false;toast('That photo could not be read.')}}
async function receipt(id,b){const r=await api('/api/pay/'+id);if(r.ok)b.insertAdjacentHTML('afterend',`<img alt="Receipt" src="${esc(r.d.receipt)}">`),b.remove()}
async function decide(id,accept){if(!confirm(accept?'Accept and add the money?':'Decline this request?'))return;const r=await api('/api/pay/'+id,{accept});toast(r.ok?'Done.':r.d.error);payPage()}
find=async function(){const q=$('q').value.trim(),r=await api('/api/track?q='+encodeURIComponent(q));if(!r.ok)return toast(r.d.error);
 $('found').innerHTML=r.d.results.map(o=>`<div class="gc"><div class="row"><div class="name">${esc(o.clan_name||o.clan_id)}</div><span class="st ${isOn(o.status)?'on':''}"><i></i>${esc(o.status)}</span></div><div class="sub">ID: ${esc(o.clan_id)} | ${esc(o.server)}</div><div class="big">${esc(o.glory??'—')}</div><div class="mut">Seller: ${esc(o.seller)} · since ${esc(o.created)}</div></div>`).join('')||`<div class="card mut">${q.length<3?'Type at least 3 characters.':'No guild found.'}</div>`};
$('q').placeholder='Clan name or full clan ID';$('q').nextElementSibling.textContent='View only. Shows status, glory and seller.';
function show(d){if(d===null||typeof d!=='object')return esc(d);if(Array.isArray(d))return d.map(x=>`<div class="card">${show(x)}</div>`).join('')||'Nothing yet.';return Object.entries(d).map(([k,v])=>`<div><span class="mut">${esc(k.replace(/_/g,' '))}:</span> ${show(v)}</div>`).join('')}
function records(){sheet(`<div class="card"><h3>FFGlory records</h3><select id="fa">${['balance','transactions','group-history','glory-progression','activity-log','notifications','redeemed-coupons','redeem-coupon','cancel-transaction'].map(x=>`<option value="${x}">${x.replace(/-/g,' ')}</option>`).join('')}</select><label>Group ID, coupon code or transaction ID (if needed)</label><input id="fv"><button class="btn pri wide" onclick="runRec()">Run</button></div><div class="card"><h3>Bulk coupons</h3><label>How many (1 basic credit each, max 10)</label><input id="bn" type="number" min="1" max="10"><button class="btn wide" onclick="bulk()">Create</button></div><div id="fo"></div>`)}
async function runRec(){const n=$('fa').value,v=$('fv').value.trim(),post=n==='redeem-coupon'||n==='cancel-transaction';if(post&&(!v||!confirm('Run '+n+'?')))return;const r=await api('/api/admin/ffg/'+n+(post?'':'?value='+encodeURIComponent(v)),post?{value:v}:undefined);$('fo').innerHTML=`<div class="card">${r.ok?show(r.d.data):esc(r.d.error)}</div>`}
async function bulk(){const n=Math.min(10,Math.floor(+$('bn').value));if(!(n>0)||!confirm('Spend '+n+' basic credits?'))return;let ok=0;for(;ok<n;ok++){const r=await api('/api/admin/coupons',{basic_credits:1,premium_credits:0});if(!r.ok){toast(r.d.error);break}}$('fo').textContent=ok+' coupons created. See Admin > Coupons.'}
const out0=logout;logout=q=>{$('menu')?.remove();$('sheet')?.remove();out0(q)};
</script>'''
