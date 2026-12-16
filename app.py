"""Glory FF dashboard - FFGlory only (single file Flask app).

Environment variables:
  FFGLORY_API_KEY     your FFGlory account API key (required)
  FFGLORY_MASTER_KEY  shared x-api-key header (optional, default is FFGlory's published one)
  ADMIN_USER / ADMIN_PASS  first admin login (if ADMIN_PASS is empty a random one is printed once)
  DB_PATH, PORT
"""
import os, re, json, uuid, time, sqlite3, secrets, threading, urllib.request, urllib.error
from urllib.parse import urlencode
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from html import escape
from flask import Flask, request, jsonify, Response
from werkzeug.security import generate_password_hash, check_password_hash

BASE = os.path.dirname(os.path.abspath(__file__))


def _db_path():
    env = os.environ.get('DB_PATH')
    if env:
        return env
    local = os.path.join(BASE, 'glory.db')
    try:
        with open(local, 'a'):
            pass
        return local
    except OSError:
        return '/tmp/glory.db'


DB_PATH = _db_path()
SESSION_SECONDS = 12 * 3600
SL_TZ = timezone(timedelta(hours=5, minutes=30))
FFGLORY_BASE = 'https://ffglory.pro'
FFGLORY_MASTER_KEY = os.environ.get('FFGLORY_MASTER_KEY', '22e15fc938aef0cf08bff1a4dd7a4aaa')
HTTP_TIMEOUT = 10
DEFAULT_BOTS = 4
app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 1024 * 1024
BUY_LOCK = threading.Lock()
FAILS = {}  # ip -> (count, first_time)


def tx():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    return closing(c)


def now_sl():
    return datetime.now(SL_TZ)


def stamp():
    return now_sl().strftime('%Y-%m-%d %H:%M:%S')


def money(x):
    try:
        return round(float(x or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def init_db():
    with tx() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users(name TEXT PRIMARY KEY, pass TEXT, role TEXT, email TEXT DEFAULT '', coins REAL DEFAULT 0, created TEXT);
        CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, name TEXT, created INTEGER);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY, user TEXT, role TEXT, region_id TEXT, region_name TEXT, tier TEXT,
            clan_id TEXT, clan_name TEXT DEFAULT '', group_id TEXT, bots INTEGER DEFAULT 4, price REAL, status TEXT, created TEXT);
        CREATE TABLE IF NOT EXISTS wallet_tx(id INTEGER PRIMARY KEY AUTOINCREMENT, time TEXT, user TEXT, kind TEXT, amount REAL, balance REAL, note TEXT, by TEXT);
        CREATE TABLE IF NOT EXISTS activity(id INTEGER PRIMARY KEY AUTOINCREMENT, time TEXT, user TEXT, actor TEXT, group_id TEXT, action TEXT, detail TEXT);
        """)
        if not c.execute("SELECT 1 FROM users WHERE role='admin'").fetchone():
            name = os.environ.get('ADMIN_USER', '').strip() or 'admin'
            pw = os.environ.get('ADMIN_PASS', '')
            if not pw:
                pw = secrets.token_urlsafe(10)
                print('=== FIRST ADMIN LOGIN: %s / %s  (change it, shown only once) ===' % (name, pw), flush=True)
            c.execute('INSERT INTO users(name,pass,role,coins,created) VALUES(?,?,?,?,?)',
                      (name, generate_password_hash(pw), 'admin', 0, stamp()))
        c.commit()


init_db()


def body():
    return request.get_json(silent=True) or {}


def current_user():
    t = request.headers.get('X-Token', '')
    if not t:
        return None
    with tx() as c:
        r = c.execute('SELECT s.created, u.name, u.role FROM sessions s JOIN users u ON u.name=s.name WHERE s.token=?', (t,)).fetchone()
        if not r:
            return None
        if int(time.time()) - int(r['created'] or 0) > SESSION_SECONDS:
            c.execute('DELETE FROM sessions WHERE token=?', (t,))
            c.commit()
            return None
        return r


def need(*roles):
    u = current_user()
    if not u:
        return None, (jsonify({'error': 'Please sign in again.'}), 401)
    if roles and u['role'] not in roles:
        return None, (jsonify({'error': 'Not allowed.'}), 403)
    return u, None


def get_setting(key, default=''):
    with tx() as c:
        r = c.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
    return r['value'] if r and r['value'] is not None else default


def set_setting(key, value):
    with tx() as c:
        c.execute('INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)', (key, str(value)))
        c.commit()


def log_act(c, user, actor, gid, action, detail=''):
    c.execute('INSERT INTO activity(time,user,actor,group_id,action,detail) VALUES(?,?,?,?,?,?)',
              (stamp(), user, actor, str(gid or ''), action[:40], str(detail)[:300]))


def wallet_tx(c, user, kind, amount, note, by):
    bal = c.execute('SELECT coins FROM users WHERE name=?', (user,)).fetchone()['coins']
    c.execute('INSERT INTO wallet_tx(time,user,kind,amount,balance,note,by) VALUES(?,?,?,?,?,?,?)',
              (stamp(), user, kind, money(amount), money(bal), note[:200], by))


# ---------------- FFGlory API ----------------
def ffg(method, path, payload=None, query=None):
    key = os.environ.get('FFGLORY_API_KEY', '').strip()
    if not key:
        raise RuntimeError('FFGLORY_API_KEY is not set on the server.')
    if not path.startswith('/api/'):
        raise RuntimeError('Invalid API path.')
    url = FFGLORY_BASE + path + '?' + urlencode({'api_key': key, **(query or {})})
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        'x-api-key': FFGLORY_MASTER_KEY, 'Content-Type': 'application/json',
        'Accept': 'application/json', 'User-Agent': 'GloryFF-Dashboard/1.0'})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
            raw = r.read(2 * 1024 * 1024)
            return json.loads(raw.decode('utf-8', 'replace')) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read(65536).decode('utf-8', 'replace')
        try:
            msg = (json.loads(raw) or {}).get('error')
        except Exception:
            msg = None
        raise ValueError(str(msg or 'FFGlory rejected the request (HTTP %s).' % e.code)[:240])
    except (TimeoutError, urllib.error.URLError, OSError):
        raise RuntimeError('Could not reach FFGlory in time. Try again.')
    except ValueError:
        raise RuntimeError('FFGlory returned an invalid response.')


UP_CACHE = {'t': 0, 'groups': {}}


def upstream_groups(force=False):
    """map group_id -> upstream group dict, cached for 5 seconds"""
    if not force and time.time() - UP_CACHE['t'] < 5:
        return UP_CACHE['groups']
    data = ffg('GET', '/api/client/my-groups')
    if isinstance(data, list):
        UP_CACHE['groups'] = {str(g.get('group_id')): g for g in data if isinstance(g, dict) and g.get('group_id')}
        UP_CACHE['t'] = time.time()
    return UP_CACHE['groups']


def pick(o, keys):
    for k in keys:
        if isinstance(o, dict) and o.get(k) not in (None, ''):
            return o[k]
    return None


def group_details(gid):
    out = {}
    with ThreadPoolExecutor(max_workers=2) as ex:
        f = {'glory': ex.submit(ffg, 'POST', '/api/client/group-action', {'action': 'get-glory', 'group_id': gid}),
             'clan': ex.submit(ffg, 'POST', '/api/client/group-action', {'action': 'get-clan-info', 'group_id': gid})}
        for k, fut in f.items():
            try:
                out[k] = fut.result(timeout=HTTP_TIMEOUT + 2)
            except Exception as e:
                out[k] = {'error': str(e)[:200]}
    accts = pick(out.get('glory'), ['accounts']) or []
    dec = (out.get('clan') or {}).get('decoded') or {}
    out['summary'] = {
        'clan_name': str(dec.get('clan_name') or ''),
        'bots': len(accts) if isinstance(accts, list) else DEFAULT_BOTS,
        'glory': pick(out.get('glory'), ['glory', 'total_glory', 'group_glory', 'value']),
        'clan_level': dec.get('clan_level'), 'members': dec.get('member_num'), 'capacity': dec.get('capacity'),
        'captain': dec.get('captain_id'),
        'clan_total': ((out.get('clan') or {}).get('clan_glory') or {}).get('total_glory'),
        'weekly': ((out.get('clan') or {}).get('clan_glory') or {}).get('weekly_glory'),
        'accounts': accts if isinstance(accts, list) else []}
    return out


def remember_details(gid, summ):
    with tx() as c:
        if summ.get('clan_name'):
            c.execute('UPDATE orders SET clan_name=? WHERE group_id=?', (summ['clan_name'][:80], gid))
        if summ.get('bots'):
            c.execute('UPDATE orders SET bots=? WHERE group_id=?', (int(summ['bots']), gid))
        c.commit()


# ---------------- store config ----------------
def store_cfg():
    try:
        return json.loads(get_setting('store_config', '{}') or '{}')
    except Exception:
        return {}


def price_for(user, role, rid):
    with tx() as c:
        r = c.execute('SELECT price FROM user_prices WHERE user=? AND region=?', (user, rid)).fetchone()
    if r:
        return money(r['price'])
    cfg = store_cfg().get(rid, {})
    return money(cfg.get('customer_price_rs' if role == 'customer' else 'price_rs'))


def public_regions(pricing, role):
    res, user = [], current_user()['name']
    for r in (pricing.get('regions') or []) if isinstance(pricing, dict) else []:
        rid = str(r.get('id') or '')
        if rid:
            res.append({'id': rid, 'region_name': str(r.get('region_name') or rid), 'region_code': str(r.get('region_code') or rid),
                        'tier': str(r.get('tier') or 'basic').lower(), 'price_rs': price_for(user, role, rid),
                        'maintenance': r.get('enabled') is False})
    return res


# ---------------- auth ----------------
USERNAME_RE = re.compile(r'[A-Za-z0-9_.-]{3,30}')
EMAIL_RE = re.compile(r'[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}')


@app.route('/api/login', methods=['POST'])
def login():
    ip = request.headers.get('X-Forwarded-For', request.remote_addr or '').split(',')[0].strip()
    cnt, first = FAILS.get(ip, (0, time.time()))
    if time.time() - first > 600:
        cnt, first = 0, time.time()
    if cnt >= 8:
        return jsonify({'error': 'Too many attempts. Wait 10 minutes.'}), 429
    d = body()
    name, pw = (d.get('name') or '').strip(), d.get('pass') or ''
    with tx() as c:
        u = c.execute('SELECT * FROM users WHERE lower(name)=lower(?)', (name,)).fetchone()
        if not u or not check_password_hash(u['pass'], pw):
            FAILS[ip] = (cnt + 1, first)
            return jsonify({'error': 'Incorrect username or password.'}), 401
        FAILS.pop(ip, None)
        t = secrets.token_urlsafe(24)
        c.execute('INSERT INTO sessions VALUES(?,?,?)', (t, u['name'], int(time.time())))
        c.commit()
    return jsonify({'token': t, 'name': u['name'], 'role': u['role']})


@app.route('/api/register', methods=['POST'])
def register():
    d = body()
    name, email, pw = (d.get('name') or '').strip(), (d.get('email') or '').strip().lower(), d.get('pass') or ''
    if not USERNAME_RE.fullmatch(name):
        return jsonify({'error': 'Username: 3-30 characters (letters, numbers, _ . -).'}), 400
    if not EMAIL_RE.fullmatch(email) or len(email) > 120:
        return jsonify({'error': 'Enter a valid email.'}), 400
    if not 6 <= len(pw) <= 64:
        return jsonify({'error': 'Password must be 6-64 characters.'}), 400
    with tx() as c:
        if c.execute('SELECT 1 FROM users WHERE lower(name)=lower(?)', (name,)).fetchone():
            return jsonify({'error': 'That username is taken.'}), 400
        if c.execute('SELECT 1 FROM users WHERE lower(email)=?', (email,)).fetchone():
            return jsonify({'error': 'That email is already registered.'}), 400
        c.execute('INSERT INTO users(name,pass,role,email,coins,created) VALUES(?,?,?,?,?,?)',
                  (name, generate_password_hash(pw), 'customer', email, 0, stamp()))
        c.commit()
    return jsonify({'ok': True})


@app.route('/api/logout', methods=['POST'])
def logout():
    with tx() as c:
        c.execute('DELETE FROM sessions WHERE token=?', (request.headers.get('X-Token', ''),))
        c.commit()
    return jsonify({'ok': True})


@app.route('/api/password', methods=['POST'])
def change_password():
    u, err = need()
    if err:
        return err
    d = body()
    new = d.get('newPass') or ''
    if not 6 <= len(new) <= 64:
        return jsonify({'error': 'New password must be 6-64 characters.'}), 400
    with tx() as c:
        me = c.execute('SELECT pass FROM users WHERE name=?', (u['name'],)).fetchone()
        if not check_password_hash(me['pass'], d.get('currentPass') or ''):
            return jsonify({'error': 'Current password is wrong.'}), 400
        c.execute('UPDATE users SET pass=? WHERE name=?', (generate_password_hash(new), u['name']))
        c.commit()
    return jsonify({'ok': True})


@app.route('/api/state')
def state():
    u, err = need()
    if err:
        return err
    with tx() as c:
        me = c.execute('SELECT name,role,email,coins FROM users WHERE name=?', (u['name'],)).fetchone()
        tx_rows = [dict(r) for r in c.execute('SELECT time,kind,amount,balance,note FROM wallet_tx WHERE user=? ORDER BY id DESC LIMIT 100', (u['name'],))]
    return jsonify({'name': me['name'], 'role': me['role'], 'email': me['email'], 'balance': money(me['coins']),
                    'walletTx': tx_rows, 'storeName': get_setting('store_name', 'Glory FF'),
                    'dashboardLink': get_setting('dashboard_link', '') or request.host_url.rstrip('/')})


# ---------------- store ----------------
@app.route('/api/store')
def store_catalog():
    u, err = need()
    if err:
        return err
    try:
        return jsonify({'regions': public_regions(ffg('GET', '/api/pricing'), u['role'])})
    except (RuntimeError, ValueError) as e:
        return jsonify({'error': str(e)}), 502


@app.route('/api/store/buy', methods=['POST'])
def store_buy():
    u, err = need('reseller', 'customer', 'admin')
    if err:
        return err
    d = body()
    region, clan = str(d.get('region') or '').strip(), str(d.get('clan_id') or '').strip()
    rid = str(d.get('request_id') or '')[:80]
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,40}', region) or not re.fullmatch(r'\d{4,20}', clan) or not rid:
        return jsonify({'error': 'Choose a region and enter a valid numeric Guild ID.'}), 400
    with BUY_LOCK:
        try:
            with tx() as c:
                old = c.execute('SELECT * FROM orders WHERE id=?', (rid,)).fetchone()
                if old:
                    if old['user'] != u['name']:
                        return jsonify({'error': 'Invalid request.'}), 409
                    return jsonify({'ok': True, 'order': dict(old), 'duplicate': True})
            pricing, account = ffg('GET', '/api/pricing'), ffg('GET', '/api/auth/me')
            reg = next((r for r in pricing.get('regions', []) if str(r.get('id')) == region and r.get('enabled', True)), None)
            if not reg:
                return jsonify({'error': 'Server is under maintenance.'}), 400
            if u['role'] == 'admin':
                price = 0.0
            else:
                price = price_for(u['name'], u['role'], region)
                if price <= 0:
                    return jsonify({'error': 'Price not set for this region.'}), 400
            tier = str(reg.get('tier') or 'basic').lower()
            field = 'premium_credits' if tier == 'premium' else 'basic_credits'
            if int(account.get(field) or 0) < 1:
                return jsonify({'error': 'Out of stock right now. You were not charged.'}), 409
            with tx() as c:
                bal = money(c.execute('SELECT coins FROM users WHERE name=?', (u['name'],)).fetchone()['coins'])
            if bal < price:
                return jsonify({'error': 'Insufficient wallet. Need Rs %s.' % format(price, ',.2f')}), 400
            res = ffg('POST', '/api/client/auto-clan-group', {'region': region, 'clan_id': clan})
            if not isinstance(res, dict) or res.get('success') is not True or not res.get('group_id'):
                raise RuntimeError('FFGlory did not confirm the launch. You were not charged.')
            gid = str(res['group_id'])[:120]
            rname = str(reg.get('region_name') or region)
            with tx() as c:
                cur = c.execute('UPDATE users SET coins=coins-? WHERE name=? AND coins>=?', (price, u['name'], price))
                if cur.rowcount != 1:
                    app.logger.error('Wallet deduct failed after launch group=%s user=%s', gid, u['name'])
                elif price:
                    wallet_tx(c, u['name'], 'purchase', -price, 'Glory %s - guild %s' % (rname, clan), u['name'])
                c.execute('INSERT INTO orders(id,user,role,region_id,region_name,tier,clan_id,group_id,bots,price,status,created) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                          (rid, u['name'], u['role'], region, rname, tier, clan, gid, DEFAULT_BOTS, price, 'running', stamp()))
                log_act(c, u['name'], u['name'], gid, 'launch', '%s - guild %s' % (rname, clan))
                c.commit()
                order = dict(c.execute('SELECT * FROM orders WHERE id=?', (rid,)).fetchone())
            UP_CACHE['t'] = 0
            return jsonify({'ok': True, 'order': order})
        except (RuntimeError, ValueError) as e:
            return jsonify({'error': str(e)}), 502


def visible_orders(c, u, q=''):
    sql, args = 'SELECT * FROM orders', []
    where = []
    if u['role'] != 'admin':
        where.append('user=?'); args.append(u['name'])
    q = q.strip()
    if q:
        where.append('(clan_id LIKE ? OR lower(clan_name) LIKE ? OR group_id LIKE ?)')
        like = '%' + q.lower().replace('%', '') + '%'
        args += [like, like, like]
    if where:
        sql += ' WHERE ' + ' AND '.join(where)
    return [dict(r) for r in c.execute(sql + ' ORDER BY created DESC LIMIT 300', args)]


@app.route('/api/orders')
def orders():
    u, err = need()
    if err:
        return err
    q = request.args.get('q', '')
    live = {}
    try:
        live = upstream_groups(force=request.args.get('fresh') == '1')
    except (RuntimeError, ValueError):
        pass
    with tx() as c:
        rows = visible_orders(c, u, '')
        for r in rows:
            g = live.get(r['group_id'])
            if g:
                r['status'] = str(g.get('status') or 'unknown')[:40]
                r['glory'] = pick(g, ['glory'])
                r['uptime'] = pick(g, ['uptime'])
            elif live and r['status'] not in ('deleted', 'stopped'):
                r['status'] = 'offline'
            if u['role'] != 'admin':
                pass
        for r in rows:
            c.execute('UPDATE orders SET status=?, glory=COALESCE(?,glory) WHERE id=?', (r['status'], r.get('glory'), r['id']))
        c.commit()
    # fill missing guild names (max 4 per call) so search by name works
    missing = [r for r in rows if not r['clan_name'] and r['status'] != 'deleted'][:4]
    if missing:
        def fill(r):
            try:
                resp = ffg('POST', '/api/client/group-action', {'action': 'get-clan-info', 'group_id': r['group_id']})
                n = str(((resp or {}).get('decoded') or {}).get('clan_name') or '')
                if n:
                    r['clan_name'] = n
                    with tx() as c2:
                        c2.execute('UPDATE orders SET clan_name=? WHERE id=?', (n[:80], r['id']))
                        c2.commit()
            except Exception:
                pass
        with ThreadPoolExecutor(max_workers=4) as ex:
            list(ex.map(fill, missing))
    if q.strip():
        ql = q.strip().lower()
        rows = [r for r in rows if ql in r['clan_id'].lower() or ql in (r['clan_name'] or '').lower() or ql in r['group_id'].lower() or ql in r['user'].lower()]
    return jsonify({'orders': rows})


def own_order(c, u, gid):
    if u['role'] == 'admin':
        return c.execute('SELECT * FROM orders WHERE group_id=?', (gid,)).fetchone() or {}
    return c.execute('SELECT * FROM orders WHERE group_id=? AND user=?', (gid, u['name'])).fetchone()


@app.route('/api/group/<gid>/details')
def details(gid):
    u, err = need()
    if err:
        return err
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', gid):
        return jsonify({'error': 'Invalid group.'}), 400
    with tx() as c:
        if own_order(c, u, gid) is None:
            return jsonify({'error': 'You can only view your own groups.'}), 403
    out = group_details(gid)
    remember_details(gid, out['summary'])
    return jsonify(out['summary'])


@app.route('/api/group/<gid>/action', methods=['POST'])
def group_action(gid):
    u, err = need()
    if err:
        return err
    action = str(body().get('action') or '')
    allowed = ('restart', 'stop', 'delete') if u['role'] == 'admin' else ('restart', 'stop')
    if action not in allowed or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', gid):
        return jsonify({'error': 'Invalid action.'}), 400
    with tx() as c:
        o = own_order(c, u, gid)
    if o is None:
        return jsonify({'error': 'You can only manage your own groups.'}), 403
    try:
        res = ffg('POST', '/api/client/group-action', {'action': action, 'group_id': gid})
    except (RuntimeError, ValueError) as e:
        return jsonify({'error': str(e)}), 502
    with tx() as c:
        st = {'restart': 'running', 'stop': 'stopped', 'delete': 'deleted'}[action]
        c.execute('UPDATE orders SET status=? WHERE group_id=?', (st, gid))
        log_act(c, o['user'] if o else 'admin', u['name'], gid, action)
        c.commit()
    UP_CACHE['t'] = 0
    return jsonify({'ok': True, 'result': res})


@app.route('/api/invoice/<oid>')
def invoice(oid):
    u, err = need()
    if err:
        return err
    with tx() as c:
        o = c.execute('SELECT * FROM orders WHERE id=?', (oid,)).fetchone()
    if not o or (u['role'] != 'admin' and o['user'] != u['name']):
        return jsonify({'error': 'Invoice not found.'}), 404
    store = get_setting('store_name', 'Glory FF')
    link = get_setting('dashboard_link', '') or request.host_url.rstrip('/')
    seller = o['user'] if o['role'] == 'reseller' else store
    rows = [('Invoice no.', o['id'][:12].upper()), ('Date', o['created']), ('Seller', seller),
            ('Server', o['region_name']), ('Bots', o['bots'] or DEFAULT_BOTS),
            ('Guild name', o['clan_name'] or '-'), ('Guild ID', o['clan_id']),
            ('Group ID', o['group_id']), ('Dashboard', link)]
    tr = ''.join('<tr><th>%s</th><td>%s</td></tr>' % (escape(str(k)), escape(str(v))) for k, v in rows)
    html = ('<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>Invoice</title><style>body{font-family:Arial,sans-serif;background:#111;color:#eee;margin:0;padding:24px}'
            '.box{max-width:520px;margin:auto;background:#1b1b1b;border:1px solid #38d6c4;border-radius:14px;padding:22px}'
            'h1{margin:0 0 4px;color:#38d6c4}table{width:100%%;border-collapse:collapse;margin-top:16px}'
            'th{text-align:left;color:#9a9a9a;padding:9px 6px;width:38%%;border-bottom:1px solid #2a2a2a}'
            'td{padding:9px 6px;border-bottom:1px solid #2a2a2a;word-break:break-all}</style></head><body><div class="box">'
            '<h1>%s</h1><div style="color:#9a9a9a">Glory service invoice</div><table>%s</table></div></body></html>'
            % (escape(store), tr))
    return Response(html, mimetype='text/html', headers={
        'Content-Disposition': 'attachment; filename="invoice-%s.html"' % re.sub(r'[^A-Za-z0-9]', '', o['clan_id'] or o['id'][:8])})


# ---------------- admin ----------------
@app.route('/api/admin/overview')
def admin_overview():
    u, err = need('admin')
    if err:
        return err
    calls = {'account': '/api/auth/me', 'pricing': '/api/pricing', 'groups': '/api/client/my-groups', 'coupons': '/api/client/my-coupons'}
    try:
        with ThreadPoolExecutor(max_workers=4) as ex:
            futs = {k: ex.submit(ffg, 'GET', p) for k, p in calls.items()}
            res = {k: f.result(timeout=HTTP_TIMEOUT + 2) for k, f in futs.items()}
    except (RuntimeError, ValueError, TimeoutError) as e:
        return jsonify({'error': str(e)}), 502
    cfg = store_cfg()
    regions = []
    for r in res['pricing'].get('regions', []):
        rid = str(r.get('id') or '')
        s = cfg.get(rid, {})
        regions.append({'id': rid, 'region_name': r.get('region_name') or rid, 'tier': str(r.get('tier') or 'basic').lower(),
                        'upstream_enabled': r.get('enabled', True) is not False, 'enabled': bool(s.get('enabled')),
                        'price_rs': money(s.get('price_rs')), 'customer_price_rs': money(s.get('customer_price_rs', s.get('price_rs')))})
    with tx() as c:
        users = [dict(r) for r in c.execute('SELECT name,role,email,coins,created FROM users ORDER BY created DESC')]
        acts = [dict(r) for r in c.execute('SELECT * FROM activity ORDER BY id DESC LIMIT 200')]
        revenue = c.execute("SELECT COALESCE(SUM(price),0) s, COUNT(*) n FROM orders").fetchone()
    return jsonify({'account': res['account'], 'regions': regions, 'groups': res['groups'], 'coupons': res['coupons'],
                    'users': users, 'activity': acts, 'revenue': money(revenue['s']), 'orderCount': revenue['n'],
                    'settings': {'storeName': get_setting('store_name', 'Glory FF'), 'dashboardLink': get_setting('dashboard_link', '')}})


@app.route('/api/admin/prices', methods=['POST'])
def admin_prices():
    u, err = need('admin')
    if err:
        return err
    rows = body().get('regions')
    if not isinstance(rows, list) or len(rows) > 300:
        return jsonify({'error': 'Invalid list.'}), 400
    saved = {}
    for r in rows:
        try:
            rid = str(r.get('id') or '')
            p, cp = float(r.get('price_rs')), float(r.get('customer_price_rs'))
        except (TypeError, ValueError, AttributeError):
            return jsonify({'error': 'Enter valid prices.'}), 400
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,40}', rid) or not (0 <= p <= 1e8) or not (0 <= cp <= 1e8):
            return jsonify({'error': 'Invalid region or price.'}), 400
        saved[rid] = {'enabled': bool(r.get('enabled')), 'price_rs': round(p, 2), 'customer_price_rs': round(cp, 2)}
    set_setting('store_config', json.dumps(saved))
    return jsonify({'ok': True})


@app.route('/api/admin/settings', methods=['POST'])
def admin_settings():
    u, err = need('admin')
    if err:
        return err
    d = body()
    link = str(d.get('dashboardLink') or '').strip()[:300]
    if link and not re.match(r'^https?://', link):
        return jsonify({'error': 'Dashboard link must start with http:// or https://'}), 400
    set_setting('store_name', (str(d.get('storeName') or '').strip()[:60] or 'Glory FF'))
    set_setting('dashboard_link', link)
    return jsonify({'ok': True})


@app.route('/api/admin/users', methods=['POST'])
def admin_create_user():
    u, err = need('admin')
    if err:
        return err
    d = body()
    name, pw, role = (d.get('name') or '').strip(), d.get('pass') or '', d.get('role') or 'reseller'
    if role not in ('reseller', 'customer') or not USERNAME_RE.fullmatch(name) or not 6 <= len(pw) <= 64:
        return jsonify({'error': 'Valid username (3-30), role and password (6-64) required.'}), 400
    with tx() as c:
        if c.execute('SELECT 1 FROM users WHERE lower(name)=lower(?)', (name,)).fetchone():
            return jsonify({'error': 'Username already exists.'}), 400
        c.execute('INSERT INTO users(name,pass,role,email,coins,created) VALUES(?,?,?,?,?,?)',
                  (name, generate_password_hash(pw), role, (d.get('email') or '')[:120], 0, stamp()))
        c.commit()
    return jsonify({'ok': True})


@app.route('/api/admin/role', methods=['POST'])
def admin_role():
    u, err = need('admin')
    if err:
        return err
    d = body()
    name, role = str(d.get('name') or ''), str(d.get('role') or '')
    if role not in ('customer', 'reseller'):
        return jsonify({'error': 'Choose customer or reseller.'}), 400
    with tx() as c:
        t = c.execute('SELECT role FROM users WHERE name=?', (name,)).fetchone()
        if not t or t['role'] not in ('customer', 'reseller'):
            return jsonify({'error': 'Only customer/reseller accounts can change role.'}), 400
        c.execute('UPDATE users SET role=? WHERE name=?', (role, name))
        c.execute('DELETE FROM sessions WHERE name=?', (name,))
        c.commit()
    return jsonify({'ok': True})


@app.route('/api/admin/balance', methods=['POST'])
def admin_balance():
    u, err = need('admin')
    if err:
        return err
    d = body()
    amount, mode = money(d.get('amount')), d.get('mode')
    if amount <= 0 or mode not in ('add', 'remove'):
        return jsonify({'error': 'Enter a valid amount.'}), 400
    with tx() as c:
        r = c.execute('SELECT coins FROM users WHERE name=?', (d.get('name'),)).fetchone()
        if not r:
            return jsonify({'error': 'User not found.'}), 404
        if mode == 'remove' and money(r['coins']) < amount:
            return jsonify({'error': 'Insufficient balance.'}), 400
        delta = amount if mode == 'add' else -amount
        c.execute('UPDATE users SET coins=coins+? WHERE name=?', (delta, d['name']))
        wallet_tx(c, d['name'], 'topup' if mode == 'add' else 'deduct', delta, (d.get('note') or 'Admin adjustment'), u['name'])
        c.commit()
    return jsonify({'ok': True})


@app.route('/api/admin/launch', methods=['POST'])
def admin_free_launch():  # kept for symmetry: admin buys through /api/store/buy (free)
    return jsonify({'error': 'Use the Buy tab; admin launches are free.'}), 400


@app.route('/api/admin/coupons', methods=['POST'])
def coupon_create():
    u, err = need('admin')
    if err:
        return err
    d = body()
    try:
        b, p = int(d.get('basic_credits', 0)), int(d.get('premium_credits', 0))
    except (TypeError, ValueError):
        return jsonify({'error': 'Credits must be whole numbers.'}), 400
    if not (0 <= b <= 100 and 0 <= p <= 20 and b + p >= 1):
        return jsonify({'error': 'Basic 0-100, premium 0-20, at least one.'}), 400
    try:
        return jsonify(ffg('POST', '/api/client/create-coupon', {'basic_credits': b, 'premium_credits': p}))
    except (RuntimeError, ValueError) as e:
        return jsonify({'error': str(e)}), 502


@app.route('/api/admin/coupons/cancel', methods=['POST'])
def coupon_cancel():
    u, err = need('admin')
    if err:
        return err
    code = str(body().get('code') or '').strip().upper()
    if not re.fullmatch(r'[A-Z0-9-]{3,40}', code):
        return jsonify({'error': 'Invalid coupon code.'}), 400
    try:
        return jsonify(ffg('POST', '/api/client/cancel-coupon', {'code': code}))
    except (RuntimeError, ValueError) as e:
        return jsonify({'error': str(e)}), 502


@app.route('/')
def index():
    return Response(INDEX_HTML, mimetype='text/html')


INDEX_HTML = r'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Glory FF</title>
<link href="https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@500;600;700&family=Inter:wght@400;500;600&display=swap" rel="stylesheet">
<style>
:root{--bg:#0e0e0f;--card:#1a1a1b;--card2:#232324;--line:#2e2e30;--txt:#ececec;--mut:#9a9a9f;--gold:#f5b94a;--gold2:#d9a441;--glory:#9be7b5;--red:#f87171;--blue:#3b82f6}
*{box-sizing:border-box}html,body{margin:0;background:var(--bg);color:var(--txt);font-family:Inter,system-ui,sans-serif;font-size:15px;overflow-x:hidden}
h1,h2,h3,.hd{font-family:"Space Grotesk",Inter,sans-serif}.hidden{display:none!important}.mut{color:var(--mut);font-size:13px}.mono{font-family:ui-monospace,monospace}
button,input,select{font:inherit}
input,select{width:100%;background:#0a0a0b;border:1px solid var(--line);border-radius:12px;color:var(--txt);padding:12px 14px;outline:none}
input:focus,select:focus{border-color:var(--gold)}label{display:block;color:var(--mut);font-size:13px;margin:12px 0 6px}
.btn{border:1px solid var(--line);background:var(--card2);color:var(--txt);border-radius:12px;padding:11px 14px;font-weight:600;cursor:pointer}
.btn:hover{border-color:var(--gold)}.btn.pri{background:linear-gradient(90deg,var(--gold2),var(--gold));color:#1a1200;border:0}.btn.dng{color:var(--red)}.btn:disabled{opacity:.5;cursor:wait}.btn.wide{width:100%;margin-top:14px}
.top{position:sticky;top:0;z-index:20;display:flex;align-items:center;justify-content:space-between;padding:12px 16px;background:rgba(14,14,15,.92);backdrop-filter:blur(10px);border-bottom:1px solid var(--line)}
.logo{display:flex;align-items:center;gap:10px;font-weight:700;font-size:20px}.logo i{width:34px;height:34px;border-radius:10px;background:linear-gradient(135deg,var(--gold),#a2761f);display:grid;place-items:center;color:#1a1200;font-style:normal}
.pill{border:1px solid var(--line);background:var(--card);border-radius:14px;padding:7px 12px;font-weight:600}
.wrap{max-width:720px;margin:0 auto;padding:14px 14px 100px}
.card{background:var(--card);border:1px solid var(--line);border-radius:20px;padding:16px;margin-bottom:14px}
.row{display:flex;gap:10px;align-items:center;justify-content:space-between;flex-wrap:wrap}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.nav{position:fixed;left:0;right:0;bottom:0;z-index:20;display:flex;background:#121213;border-top:1px solid var(--line);padding:6px 6px calc(6px + env(safe-area-inset-bottom))}
.nav button{flex:1;background:none;border:0;color:var(--mut);padding:9px 2px;border-radius:12px;font-size:12px;cursor:pointer}.nav button.on{background:var(--card2);color:var(--txt)}
.nav button b{display:block;font-size:19px}
.gc{border:1px solid rgba(245,185,74,.55);border-radius:18px;padding:14px;margin-bottom:14px;background:linear-gradient(160deg,#1d1d1e,#111)}
.gc .name{font-family:"Space Grotesk";font-size:22px;font-weight:700;color:#e8d9b8;letter-spacing:.5px}
.gc .sub{font-size:12px;color:var(--mut);font-family:ui-monospace,monospace;margin-top:3px}
.big{font-size:30px;font-weight:700;color:var(--glory);font-family:"Space Grotesk"}
.st{display:inline-flex;gap:7px;align-items:center;border:1px solid var(--line);border-radius:999px;padding:5px 12px;font-size:12px;font-weight:700}
.st i{width:9px;height:9px;border-radius:50%;background:var(--red)}.st.on{color:#4ade80;border-color:#1f6b3a}.st.on i{background:#22c55e}
.kv{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin:12px 0}.kv div{background:#141415;border:1px solid var(--line);border-radius:12px;padding:8px 10px}
.kv small{display:block;color:var(--mut);font-size:11px;text-transform:uppercase}.kv b{font-size:14px;word-break:break-all}
.acts{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}.acts .btn{padding:9px 4px;font-size:13px}
.det{margin-top:10px;font-size:13px}.chips{display:flex;flex-wrap:wrap;gap:6px;margin-top:6px}.chip{border:1px solid var(--line);border-radius:10px;padding:5px 9px;background:#141415;font-size:12px}
.tabs{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:12px}.tabs button{border:1px solid var(--line);background:var(--card);color:var(--mut);border-radius:999px;padding:7px 14px;cursor:pointer}.tabs button.on{background:var(--gold);color:#1a1200;border-color:var(--gold)}
.opt{display:flex;justify-content:space-between;align-items:center;padding:12px;border:1px solid var(--line);border-radius:14px;margin-top:8px;cursor:pointer}.opt.on{border-color:var(--gold);background:#231d0e}
.toast{position:fixed;left:50%;bottom:90px;transform:translateX(-50%);background:#202021;border:1px solid var(--gold);border-radius:12px;padding:10px 16px;z-index:50;display:none;max-width:90vw}
table{width:100%%;border-collapse:collapse;font-size:13px}th{color:var(--mut);text-align:left;padding:6px;border-bottom:1px solid var(--line)}td{padding:8px 6px;border-bottom:1px solid #222;word-break:break-word}
.login{min-height:100vh;display:grid;place-items:center;padding:18px}.lc{width:100%;max-width:380px;border:1px solid rgba(245,185,74,.5);border-radius:22px;padding:26px 22px;background:linear-gradient(180deg,#1b1b1c,#0f0f10)}
.progress{height:6px;background:#242425;border-radius:6px;overflow:hidden;margin-top:8px}.progress i{display:block;height:100%;background:var(--gold);width:0;transition:width 1s linear}
</style></head><body>
<section class="login" id="loginView"><div class="lc">
 <div class="logo" style="justify-content:center"><i>⚡</i>Glory FF</div>
 <h2 id="authTitle" style="text-align:center;margin:18px 0 4px">Sign in</h2>
 <form id="loginForm"><label>Username</label><input id="lName" autocomplete="username" required><label>Password</label><input id="lPass" type="password" autocomplete="current-password" required>
 <button class="btn pri wide" id="lBtn">Sign in</button></form>
 <form id="regForm" class="hidden"><label>Username</label><input id="rName" required maxlength="30"><label>Email</label><input id="rEmail" type="email" required>
 <label>Password</label><input id="rPass" type="password" minlength="6" required><label>Confirm password</label><input id="rPass2" type="password" minlength="6" required>
 <button class="btn pri wide">Create account</button></form>
 <button class="btn wide" id="swap" type="button">Register</button>
</div></section>

<div id="appView" class="hidden">
<div class="top"><div class="logo"><i>⚡</i><span id="storeName">Glory FF</span></div><div class="row" style="gap:8px"><span class="pill" id="wallet">Rs 0</span><button class="pill" onclick="logout()" style="cursor:pointer;color:var(--mut)">Logout</button></div></div>
<div class="wrap">
 <section id="p-home"><div class="card"><div class="row"><h2 style="margin:0">My Active Groups <span id="cnt" class="mut"></span></h2><button class="btn" onclick="loadOrders(true)">Refresh</button></div><div class="mut" id="upd"></div></div><div id="groups"></div></section>
 <section id="p-buy" class="hidden"><div class="card"><h2 style="margin-top:0">Launch Glory</h2>
  <div id="regions" class="mut">Loading…</div><label>Guild ID (clan ID)</label><input id="clanId" inputmode="numeric" placeholder="e.g. 3108341330">
  <button class="btn pri wide" id="buyBtn" onclick="buy()">Buy &amp; Launch</button><div id="buyMsg" class="mut" style="margin-top:10px"></div><div class="progress hidden" id="prog"><i></i></div></div></section>
 <section id="p-find" class="hidden"><div class="card"><h2 style="margin-top:0">Find my guild</h2><input id="q" placeholder="Guild name or Guild ID" oninput="debFind()"><div class="mut" style="margin-top:6px">Searches your own groups only.</div></div><div id="found"></div></section>
 <section id="p-admin" class="hidden"><div class="tabs" id="aTabs"></div><div id="aBody"></div></section>
 <section id="p-acc" class="hidden"><div class="card"><h2 style="margin-top:0" id="accName"></h2><div class="mut" id="accInfo"></div><div class="mut" id="accPrice"></div></div>
  <div class="card"><h3 style="margin-top:0">Wallet history</h3><div id="wtx" class="mut"></div></div>
  <div class="card"><h3 style="margin-top:0">Change password</h3><label>Current</label><input id="cp1" type="password"><label>New (6+)</label><input id="cp2" type="password"><button class="btn pri wide" onclick="chPass()">Save</button></div></section>
</div>
<div class="nav" id="nav"></div></div>
<div class="toast" id="toast"></div>
<script>
const $=id=>document.getElementById(id);let tok=localStorage.gl_tok||'',S=null,orders=[],regions=[],selRegion='',OV=null,aTab='over',busy=false;
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let rs=n=>'Rs '+Number(n||0).toLocaleString('en-US',{maximumFractionDigits:2});
function toast(m){const t=$('toast');t.textContent=m;t.style.display='block';clearTimeout(t._h);t._h=setTimeout(()=>t.style.display='none',3000)}
async function api(p,b,m){const o={method:m||(b!==undefined?'POST':'GET'),headers:{'Content-Type':'application/json','X-Token':tok}};if(b!==undefined)o.body=JSON.stringify(b);
 try{const r=await fetch(p,o);let d={};try{d=await r.json()}catch(e){}if(r.status===401&&tok&&p!=='/api/login'){logout(true)}return{ok:r.ok,d}}catch(e){return{ok:false,d:{error:'Network error.'}}}}
function copy(t){(navigator.clipboard&&isSecureContext?navigator.clipboard.writeText(t):Promise.reject()).then(()=>toast('Copied.')).catch(()=>{const a=document.createElement('textarea');a.value=t;document.body.appendChild(a);a.select();document.execCommand('copy');a.remove();toast('Copied.')})}
/* auth */
let reg=false;$('swap').onclick=()=>{reg=!reg;$('loginForm').classList.toggle('hidden',reg);$('regForm').classList.toggle('hidden',!reg);$('authTitle').textContent=reg?'Register':'Sign in';$('swap').textContent=reg?'Back to sign in':'Register'};
$('loginForm').onsubmit=async e=>{e.preventDefault();$('lBtn').disabled=true;const r=await api('/api/login',{name:$('lName').value.trim(),pass:$('lPass').value});$('lBtn').disabled=false;
 if(!r.ok)return toast(r.d.error||'Login failed.');tok=r.d.token;localStorage.gl_tok=tok;$('lPass').value='';start()};
$('regForm').onsubmit=async e=>{e.preventDefault();if($('rPass').value!==$('rPass2').value)return toast('Passwords do not match.');
 const r=await api('/api/register',{name:$('rName').value.trim(),email:$('rEmail').value.trim(),pass:$('rPass').value});if(!r.ok)return toast(r.d.error||'Could not register.');
 toast('Account created. Sign in now.');$('lName').value=$('rName').value;$('swap').click()};
function logout(q){if(tok&&!q)api('/api/logout',{});tok='';localStorage.removeItem('gl_tok');S=null;$('appView').classList.add('hidden');$('loginView').classList.remove('hidden')}
async function start(){const r=await api('/api/state');if(!r.ok){logout(true);return}S=r.d;$('loginView').classList.add('hidden');$('appView').classList.remove('hidden');
 $('storeName').textContent=S.storeName;$('wallet').textContent=rs(S.balance);
 const tabs=[['home','⚡','Home'],['buy','🛒','Buy'],['find','🔍','Find']];if(S.role==='admin')tabs.push(['admin','🛠','Admin']);tabs.push(['acc','👤','Account']);
 $('nav').innerHTML=tabs.map(t=>`<button data-p="${t[0]}" onclick="go('${t[0]}')"><b>${t[1]}</b>${t[2]}</button>`).join('');
 $('accName').textContent=S.name+' · '+S.role.toUpperCase();$('accInfo').textContent=S.email||'';
 $('wtx').innerHTML=S.walletTx.length?'<table>'+S.walletTx.map(t=>`<tr><td>${esc(t.time)}</td><td>${esc(t.note)}</td><td style="color:${t.amount<0?'var(--red)':'#4ade80'}">${rs(t.amount)}</td></tr>`).join('')+'</table>':'No transactions yet.';
 go('home')}
let curP='home';
function go(p){curP=p;['home','buy','find','admin','acc'].forEach(x=>$('p-'+x).classList.toggle('hidden',x!==p));document.querySelectorAll('#nav button').forEach(b=>b.classList.toggle('on',b.dataset.p===p));
 if(p==='home')loadOrders();if(p==='buy')loadStore();if(p==='find')find();if(p==='admin')loadAdmin()}
/* groups */
const isOn=s=>/run|online|active|start/i.test(String(s||''));
function card(o,det){const on=isOn(o.status);const name=o.clan_name||'Guild '+o.clan_id;
 return `<div class="gc" data-gid="${esc(o.group_id)}"><div class="row"><div><div class="name">${esc(name)}</div><div class="sub">ID: ${esc(o.clan_id)} | ${esc(o.region_name)} | ${o.bots||4} bots</div></div><span class="st ${on?'on':''}"><i></i>${on?'RUNNING':esc(String(o.status||'offline').toUpperCase())}</span></div>
 <div class="kv"><div><small>Glory</small><b style="color:var(--glory)">${o.glory??'—'}</b></div><div><small>Group</small><b>${esc(o.group_id)}</b></div><div><small>Uptime</small><b>${esc(o.uptime??'—')}</b></div></div>
 ${S.role==='admin'?`<div class="mut">Owner: ${esc(o.user)} (${esc(o.role)})</div>`:''}
 <div class="acts"><button class="btn" onclick="act('${esc(o.group_id)}','restart')">Restart</button><button class="btn" onclick="act('${esc(o.group_id)}','stop')">Stop</button><button class="btn" onclick="toggleDet('${esc(o.group_id)}')">Details</button>
 <button class="btn" onclick="copy('Guild name: ${esc(name).replace(/'/g,"")}\\nGuild ID: ${esc(o.clan_id)}')">Copy</button><button class="btn" onclick="invoice('${esc(o.id)}')">Invoice</button>${S.role==='admin'?`<button class="btn dng" onclick="act('${esc(o.group_id)}','delete')">Delete</button>`:'<span></span>'}</div>
 <div class="det hidden" id="det-${esc(o.group_id)}"></div></div>`}
function paint(box,list){$(box).innerHTML=list.length?list.map(o=>card(o)).join(''):'<div class="card mut">No groups found.</div>'}
async function loadOrders(fresh){const r=await api('/api/orders'+(fresh?'?fresh=1':''));if(!r.ok)return toast(r.d.error||'Could not load.');orders=r.d.orders;
 const act=orders.filter(o=>o.status!=='deleted');$('cnt').textContent='('+act.length+')';paint('groups',act);$('upd').textContent='Updated '+new Date().toLocaleTimeString()}
async function toggleDet(g){const el=$('det-'+g);if(!el.classList.contains('hidden')){el.classList.add('hidden');return}el.classList.remove('hidden');el.textContent='Loading…';
 const r=await api('/api/group/'+encodeURIComponent(g)+'/details');if(!r.ok){el.textContent=r.d.error||'Failed.';return}const d=r.d;
 el.innerHTML=`<div class="grid2"><div>Clan glory<br><b>${d.clan_total??'—'}</b></div><div>Weekly<br><b>${d.weekly??'—'}</b></div><div>Members<br><b>${d.members??'—'}/${d.capacity??'—'}</b></div><div>Captain<br><b>${d.captain??'—'}</b></div></div>
 <div class="mut" style="margin-top:8px">Bot accounts (${d.accounts.length})</div><div class="chips">${d.accounts.map(a=>`<span class="chip">${esc(typeof a==='string'?a:(a.nickname||a.name||'')+' '+(a.account_id||a.id||''))}</span>`).join('')||'<span class="mut">None reported</span>'}</div>`}
async function act(g,a){if(!confirm(a.toUpperCase()+' this group?'))return;const r=await api('/api/group/'+encodeURIComponent(g)+'/action',{action:a});if(!r.ok)return toast(r.d.error||'Failed.');toast('Done: '+a);loadOrders(true)}
async function invoice(id){const r=await fetch('/api/invoice/'+encodeURIComponent(id),{headers:{'X-Token':tok}});if(!r.ok)return toast('Invoice failed.');const b=await r.blob(),a=document.createElement('a');a.href=URL.createObjectURL(b);
 const m=(r.headers.get('Content-Disposition')||'').match(/filename="([^"]+)"/);a.download=m?m[1]:'invoice.html';document.body.appendChild(a);a.click();a.remove()}
/* buy */
async function loadStore(){const r=await api('/api/store');if(!r.ok){$('regions').textContent=r.d.error||'Store unavailable.';return}regions=r.d.regions;
 if(!regions.some(x=>x.id===selRegion))selRegion=regions[0]?regions[0].id:'';drawRegions()}
function drawRegions(){$('regions').innerHTML=regions.map(x=>`<div class="opt ${x.id===selRegion?'on':''}" onclick="selRegion='${esc(x.id)}';drawRegions()"><div><b>${esc(x.region_name)}</b><div class="mut">${esc(x.tier)} · 4 bots</div></div><b style="color:var(--gold)">${S.role==='admin'?'Free':rs(x.price_rs)}</b></div>`).join('')||'No regions available.'}
async function buy(){if(busy)return;const clan=$('clanId').value.trim();if(!selRegion||!/^\d{4,20}$/.test(clan))return toast('Choose a region and enter a numeric Guild ID.');
 const x=regions.find(v=>v.id===selRegion);if(!confirm('Launch '+x.region_name+' for guild '+clan+'?'))return;busy=true;$('buyBtn').disabled=true;$('buyMsg').textContent='Launching…';
 const r=await api('/api/store/buy',{region:selRegion,clan_id:clan,request_id:crypto.randomUUID?crypto.randomUUID():Date.now()+''+Math.random()});busy=false;$('buyBtn').disabled=false;
 if(!r.ok){$('buyMsg').textContent=r.d.error||'Failed.';return}$('clanId').value='';$('buyMsg').innerHTML='Launched! Group '+esc(r.d.order.group_id)+'. Refreshing in 10 seconds…';
 const p=$('prog');p.classList.remove('hidden');const bar=p.firstElementChild;bar.style.transition='none';bar.style.width='0';setTimeout(()=>{bar.style.transition='width 10s linear';bar.style.width='100%'},30);
 const st=await api('/api/state');if(st.ok){S=st.d;$('wallet').textContent=rs(S.balance)}
 setTimeout(async()=>{p.classList.add('hidden');await loadOrders(true);$('buyMsg').innerHTML='Group is live. <a href="#" style="color:var(--gold)" onclick="go(\'home\');return false">View on Home</a> · <a href="#" style="color:var(--gold)" onclick="invoice(\''+esc(r.d.order.id)+'\');return false">Download invoice</a>'},10000)}
/* find */
let ft;function debFind(){clearTimeout(ft);ft=setTimeout(find,300)}
async function find(){const q=$('q').value.trim();const r=await api('/api/orders?q='+encodeURIComponent(q));if(!r.ok)return toast(r.d.error||'Failed.');paint('found',r.d.orders.filter(o=>o.status!=='deleted'))}
/* account */
async function chPass(){const r=await api('/api/password',{currentPass:$('cp1').value,newPass:$('cp2').value});if(!r.ok)return toast(r.d.error||'Failed.');$('cp1').value=$('cp2').value='';toast('Password changed.')}
/* admin */
const AT=[['over','Overview'],['price','Prices'],['users','Users'],['coup','Coupons'],['act','Activity'],['set','Settings']];
async function loadAdmin(){$('aTabs').innerHTML=AT.map(t=>`<button class="${aTab===t[0]?'on':''}" onclick="aTab='${t[0]}';loadAdmin()">${t[1]}</button>`).join('');
 $('aBody').innerHTML='<div class="card mut">Loading…</div>';const r=await api('/api/admin/overview');if(!r.ok){$('aBody').innerHTML='<div class="card">'+esc(r.d.error||'Failed')+'</div>';return}OV=r.d;drawAdmin()}
function drawAdmin(){const o=OV,a=o.account||{};let h='';
 if(aTab==='over')h=`<div class="card"><h3 style="margin-top:0">${esc(a.username||'FFGlory account')}</h3><div class="grid2"><div class="kv" style="grid-template-columns:1fr"><div><small>Basic credits</small><b>${a.basic_credits??'—'}</b></div></div><div class="kv" style="grid-template-columns:1fr"><div><small>Premium credits</small><b>${a.premium_credits??'—'}</b></div></div><div class="kv" style="grid-template-columns:1fr"><div><small>Max groups</small><b>${a.max_groups??'—'}</b></div></div><div class="kv" style="grid-template-columns:1fr"><div><small>Sales</small><b>${rs(o.revenue)} · ${o.orderCount}</b></div></div></div></div>
  <div class="card"><h3 style="margin-top:0">All groups on the FFGlory account (${o.groups.length})</h3>${o.groups.map(g=>`<div class="row" style="padding:8px 0;border-bottom:1px solid #222"><div><b>${esc(g.group_id)}</b><div class="mut">${esc(g.region||'')} · ${esc(g.status||'')} · glory ${esc(g.glory??'—')}</div></div><span class="st ${isOn(g.status)?'on':''}"><i></i>${isOn(g.status)?'ON':'OFF'}</span></div>`).join('')||'<div class="mut">None</div>'}</div>
  <div class="card"><h3 style="margin-top:0">All reseller/customer groups</h3><button class="btn" onclick="aTab='over';loadOrders(true).then(()=>{$('aOrders').innerHTML=orders.map(o=>card(o)).join('')})">Load all orders</button><div id="aOrders" style="margin-top:10px"></div></div>`;
 if(aTab==='price')h=`<div class="card"><h3 style="margin-top:0">Region prices (Rs)</h3><div class="mut">Reseller price and customer price per region.</div>${o.regions.map((r,i)=>`<div style="border-bottom:1px solid #222;padding:10px 0"><div class="row"><b>${esc(r.region_name)} <span class="mut">${esc(r.tier)}${r.upstream_enabled?'':' · disabled upstream'}</span></b></div>
  <div class="grid2"><div><label>Reseller Rs</label><input type="number" min="0" step="0.01" value="${r.price_rs}" onchange="OV.regions[${i}].price_rs=+this.value"></div><div><label>Customer Rs</label><input type="number" min="0" step="0.01" value="${r.customer_price_rs}" onchange="OV.regions[${i}].customer_price_rs=+this.value"></div></div></div>`).join('')}<button class="btn pri wide" onclick="savePrices()">Save prices</button></div>`;
 if(aTab==='users')h=`<div class="card"><h3 style="margin-top:0">Create login</h3><div class="grid2"><div><label>Username</label><input id="nuN"></div><div><label>Password</label><input id="nuP" type="password"></div></div><label>Role</label><select id="nuR"><option value="reseller">Reseller</option><option value="customer">Customer</option></select><button class="btn pri wide" onclick="mkUser()">Create</button></div>
  <div class="card"><h3 style="margin-top:0">Accounts</h3>${o.users.map(u=>`<div style="border-bottom:1px solid #222;padding:10px 0"><div class="row"><div><b>${esc(u.name)}</b> <span class="mut">${esc(u.role)} · ${esc(u.email||'')}</span></div><b>${rs(u.coins)}</b></div>
  ${u.role==='admin'?'':`<div class="row" style="margin-top:8px;gap:6px"><button class="btn" onclick="setRole('${esc(u.name)}','${u.role==='customer'?'reseller':'customer'}')">Make ${u.role==='customer'?'reseller':'customer'}</button><button class="btn" onclick="bal('${esc(u.name)}','add')">+ Balance</button><button class="btn dng" onclick="bal('${esc(u.name)}','remove')">− Balance</button></div>`}</div>`).join('')}</div>`;
 if(aTab==='coup')h=`<div class="card"><h3 style="margin-top:0">Create coupon</h3><div class="grid2"><div><label>Basic</label><input id="cB" type="number" value="1" min="0" max="100"></div><div><label>Premium</label><input id="cP" type="number" value="0" min="0" max="20"></div></div><button class="btn pri wide" onclick="mkCoupon()">Create (deducts credits)</button></div>
  <div class="card"><h3 style="margin-top:0">My coupons</h3>${o.coupons.map(c=>`<div class="row" style="padding:8px 0;border-bottom:1px solid #222"><div><b class="mono">${esc(c.code)}</b><div class="mut">Basic ${esc(c.basic_credits)} · Premium ${esc(c.premium_credits)} · ${esc(c.status)}</div></div><div style="display:flex;gap:6px"><button class="btn" onclick="copy('${esc(c.code)}')">Copy</button>${c.status==='active'?`<button class="btn dng" onclick="cancelCoupon('${esc(c.code)}')">Cancel</button>`:''}</div></div>`).join('')||'<div class="mut">None</div>'}</div>`;
 if(aTab==='act')h=`<div class="card"><h3 style="margin-top:0">Activity</h3>${o.activity.map(x=>`<div style="padding:8px 0;border-bottom:1px solid #222"><b>${esc(x.actor)}</b> · ${esc(x.action)} · ${esc(x.group_id)}<div class="mut">${esc(x.detail)} · ${esc(x.time)}</div></div>`).join('')||'<div class="mut">Nothing yet.</div>'}</div>`;
 if(aTab==='set')h=`<div class="card"><h3 style="margin-top:0">Store settings</h3><label>Store name (shown on invoices)</label><input id="sN" value="${esc(o.settings.storeName)}"><label>Dashboard link (printed on invoices)</label><input id="sL" value="${esc(o.settings.dashboardLink)}" placeholder="https://your-dashboard.com"><button class="btn pri wide" onclick="saveSet()">Save</button></div>`;
 $('aBody').innerHTML=h}
async function savePrices(){const r=await api('/api/admin/prices',{regions:OV.regions});toast(r.ok?'Prices saved.':(r.d.error||'Failed.'))}
async function mkUser(){const r=await api('/api/admin/users',{name:$('nuN').value.trim(),pass:$('nuP').value,role:$('nuR').value});if(!r.ok)return toast(r.d.error||'Failed.');toast('Created.');loadAdmin()}
async function setRole(n,role){if(!confirm('Change '+n+' to '+role+'? They will be signed out.'))return;const r=await api('/api/admin/role',{name:n,role});toast(r.ok?'Role changed.':(r.d.error||'Failed.'));loadAdmin()}
async function bal(n,mode){const v=prompt((mode==='add'?'Add':'Remove')+' how many Rs?');if(!v)return;const r=await api('/api/admin/balance',{name:n,mode,amount:+v,note:'Admin '+mode});toast(r.ok?'Done.':(r.d.error||'Failed.'));loadAdmin()}
async function mkCoupon(){const r=await api('/api/admin/coupons',{basic_credits:+$('cB').value||0,premium_credits:+$('cP').value||0});toast(r.ok?'Coupon created.':(r.d.error||'Failed.'));loadAdmin()}
async function cancelCoupon(c){if(!confirm('Cancel '+c+'?'))return;const r=await api('/api/admin/coupons/cancel',{code:c});toast(r.ok?'Cancelled.':(r.d.error||'Failed.'));loadAdmin()}
async function saveSet(){const r=await api('/api/admin/settings',{storeName:$('sN').value,dashboardLink:$('sL').value});toast(r.ok?'Saved.':(r.d.error||'Failed.'))}
/* auto refresh (no page reload) */
setInterval(()=>{if(!tok||!S||document.hidden||busy)return;if(curP==='home')loadOrders()},30000);
if(tok)start();
</script></body></html>
'''

import extras
extras.install(globals())
import more
more.install(globals())

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.environ.get('PORT', '5000')))
