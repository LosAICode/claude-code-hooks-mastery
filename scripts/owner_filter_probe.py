#!/usr/bin/env python3
"""Live 0-credit probes for the owner-filter map's GAP rows (Permissions P1, #1067).

    cd /opt/neurogenserver && scripts/vault_exec.sh venv/bin/python \
        /opt/claude-code-hooks-mastery/scripts/owner_filter_probe.py PLAN.json OUT.jsonl

PLAN.json: [{"name": ..., "as": 321, "method": "GET", "url": "/api/...", "body": null | {...},
             "expect_gap": "403", "expect_fixed": "404"}, ...]

Probe accounts only (318 free, 321 professional, 322 business; `*@neurogen.invalid`): the script refuses any
other user id. Every plan entry must be read-only, or a write that the code refuses before it writes (the
plan's author checks that by reading the route). Records status + body size per request, never the body.
No app factory: `channel_listeners_server.build_app()` only mints the session cookie. Secrets never printed.
"""
import json
import os
import sys
import urllib.error
import urllib.request

sys.path.insert(0, '/opt/neurogenserver/modules')
sys.path.insert(0, '/opt/neurogenserver/tests')
os.environ.setdefault('FLASK_ENV', 'production')
os.environ.setdefault('NEUROGEN_SKIP_EVENTLET_MONKEYPATCH', '1')

PROBE_USERS = {318, 321, 322}
BASE = os.environ.get('NEUROGEN_BASE', 'http://127.0.0.1:5025')
UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
      'Chrome/126.0.0.0 Safari/537.36')


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def http(method, path, cookie=None, csrf=None, body=None, accept='application/json'):
    hdrs = {'User-Agent': UA, 'Accept': accept}
    if cookie:
        hdrs['Cookie'] = cookie
    if csrf:
        hdrs['X-CSRFToken'] = csrf
    data = None
    if body is not None:
        data = json.dumps(body).encode('utf-8')
        hdrs['Content-Type'] = 'application/json'
    req = urllib.request.Request(BASE + path, method=method, headers=hdrs, data=data)
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=60) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


def main(plan_path, out_path):
    with open(plan_path, encoding='utf-8') as fh:
        plan = json.load(fh)
    for p in plan:
        if int(p['as']) not in PROBE_USERS:
            sys.exit(f"refused: {p['name']} runs as {p['as']}, not a probe account")
    from channel_listeners_server import build_app
    app = build_app()
    sessions = {}
    with app.app_context():
        from models.database import db
        from models.user import User
        from session_harness import mint_session_cookie, cookie_header
        for uid in sorted({int(p['as']) for p in plan}):
            user = db.session.get(User, uid)
            if user is None or not (user.email or '').endswith('@neurogen.invalid'):
                sys.exit(f'refused: user {uid} is not a probe account')
            name, value = mint_session_cookie(app, user)
            cookie = cookie_header(name, value)
            http('GET', '/dashboard', cookie, accept='text/html')
            st, raw, hd = http('GET', '/api/csrf-token', cookie)
            if hd.get('Set-Cookie'):
                cookie = cookie + '; ' + hd['Set-Cookie'].split(';')[0]
            try:
                csrf = json.loads(raw or b'{}').get('csrf_token')
            except ValueError:
                csrf = None
            sessions[uid] = (cookie, csrf)
        db.session.remove()
    with open(out_path, 'w', encoding='utf-8') as out:
        for p in plan:
            cookie, csrf = sessions[int(p['as'])]
            st, raw, _ = http(p['method'], p['url'], cookie, csrf if p['method'] != 'GET' else None,
                              p.get('body'))
            rec = {'name': p['name'], 'as': p['as'], 'method': p['method'], 'url': p['url'],
                   'status': st, 'bytes': len(raw or b''), 'expect_gap': p.get('expect_gap'),
                   'expect_fixed': p.get('expect_fixed')}
            out.write(json.dumps(rec) + '\n')
            print(f"{st} {len(raw or b''):>6}B  {p['name']}", flush=True)


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
