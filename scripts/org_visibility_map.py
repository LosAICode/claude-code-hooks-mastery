#!/usr/bin/env python3
"""Org visibility map for NeuroGenServer (Org Roles P3 audit, prompt Organization/09, #674). Read-only, AST only.

One row per `org_or_user_filter(...)` / `org_or_user_get(...)` call outside tests: where it is, the module family,
the model it scopes and that model's owner columns, whether the model has a "created by" column at all, how the
call is used (list / read / count / write), the handler it sits in (route + methods, socket, task, helper), and
which Socket.IO handlers, Celery tasks and channel services name the same model (they read the same rows outside
the helper).

Nothing is imported from the app and nothing touches the database. Reuses `owner_filter_map.Index` (model scan,
route table).

    python3 scripts/org_visibility_map.py --root /opt/neurogenserver                 # TSV to stdout
    python3 scripts/org_visibility_map.py --root /opt/neurogenserver --summary       # per-family counts
    python3 scripts/org_visibility_map.py --root /opt/neurogenserver --out DIR       # calls.tsv, models.tsv, counts.md

Two runs on the same tree give byte-identical output (sorted; no timestamps).
"""
from __future__ import annotations

import argparse
import ast
import os
import re
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from owner_filter_map import Index, family_of, handler_entries, registrations, src, last  # noqa: E402

# primitive -> (defining module, how to find the model: ('arg', i) / ('kw_or_arg', name, i) / ('fixed', Model) / None)
PRIMITIVES = {
    'org_or_user_filter': ('blueprints.admin.org_utils', ('arg', 1)),
    'org_or_user_get': ('blueprints.admin.org_utils', ('arg', 0)),
    'owned_or_org_filter': ('org_scope', ('arg', 1)),
    'record_for_user': ('org_scope', ('arg', 0)),
    'funnel_access_filter': ('funnel_scope', ('fixed', 'Funnel')),
    'funnel_for_user': ('funnel_scope', ('fixed', 'Funnel')),
    'filter_query': ('services.crm_scope', ('kw_or_arg', 'model', 2)),
    'get': ('services.crm_scope', ('arg', 0)),
    'get_contact': ('services.crm_scope', ('fixed', 'Contact')),
    'entitled_org_id': ('blueprints.admin.org_utils', None),
    'caller_org_id': ('org_scope', None),
}
HELPERS = tuple(PRIMITIVES)
SCOPE_FILES = {os.path.join('blueprints', 'admin', 'org_utils.py'), 'org_scope.py', 'funnel_scope.py',
               os.path.join('services', 'crm_scope.py')}
MOD_ALIASES = {'org_utils': 'blueprints.admin.org_utils', 'org_scope': 'org_scope', 'funnel_scope': 'funnel_scope',
               'crm_scope': 'services.crm_scope'}
CREATOR_COLS = ('created_by', 'created_by_id', 'created_by_user_id', 'creator_id', 'author_id', 'owner_id',
                'owner_user_id', 'uploaded_by', 'added_by', 'assigned_to', 'assignee_id')
CHANNEL_RE = re.compile(r'(channel|_bot|bot_|telegram|whatsapp|discord|slack|messenger|instagram|webchat|chatwoot|'
                        r'twilio|sms|voice|line_|viber|teams|email_agent)', re.I)
LIST_T = {'all', 'paginate', 'limit', 'offset', 'yield_per'}
READ_T = {'first', 'one', 'one_or_none', 'first_or_404', 'get', 'get_or_404', 'scalar'}
WRITE_T = {'delete', 'update'}
WRITE_METHODS = {'POST', 'PUT', 'PATCH', 'DELETE'}
# product area by file path (first match wins): the "module family" the P3 plan phases by
AREAS = [
    ('Agents', r'agent_(?!.*email)|agents_|dashboard_routes'),
    ('Assistants', r'ai_assistant|assistant_widget|standalone_chat'),
    ('Social', r'social'),
    ('Funnels', r'funnel|webhook_hub'),
    ('CRM', r'crm|contact|twilio_dialer|lead_scoring|follow_up|autoresponder|comm_email|email_api|email_agent'),
    ('Magnus builds', r'magnus'),
    ('Files', r'file_processor|file_|my_files|storage'),
]
BACKGROUND_RE = re.compile(r'(scheduler|_worker|worker_|cron|_jobs|jobs_|background|_runner)', re.I)
RAW_ORG_RE = re.compile(r'\.organization_id\s*==|filter_by\([^)]*\borganization_id\s*=')


def area_of(rel: str) -> str:
    for name, rx in AREAS:
        if re.search(rx, rel):
            return name
    return 'Other'


def model_columns(ix: Index) -> dict[str, list[str]]:
    """Model name -> every column name (incl. one level of inheritance), for every model in the owner index."""
    cols = {}
    raw = {}
    for path in ix.walk():
        rel = ix.rel(path)
        t = ix.tree(rel)
        if t is None:
            continue
        for node in t.body:
            if isinstance(node, ast.ClassDef):
                c = []
                for st in node.body:
                    tgt = val = None
                    if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
                        tgt, val = st.targets[0].id, st.value
                    elif isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name):
                        tgt, val = st.target.id, st.value
                    if tgt and isinstance(val, ast.Call) and last(src(val.func)) in ('Column', 'mapped_column'):
                        c.append(tgt)
                raw.setdefault(node.name, (c, [last(src(b)) for b in node.bases]))
    for name, (c, bases) in raw.items():
        allc = list(c)
        for b in bases:
            if b in raw and b != name:
                allc += raw[b][0]
        cols[name] = sorted(set(allc))
    return cols


def resolve_primitive(ix, rel, call):
    """The primitive this call invokes, or None. Bare names must be imported from the defining module; attribute
    calls must go through that module's alias (`crm_scope.get(...)`)."""
    f = call.func
    if isinstance(f, ast.Name):
        name = f.id
        spec = PRIMITIVES.get(name)
        if not spec:
            return None
        imp = ix.imports.get(rel, {}).get(name)
        if imp and imp[0].endswith(spec[0].split('.')[-1]) and imp[1] == name:
            return name
        if rel.replace(os.sep, '.')[:-3] == spec[0]:
            return name     # used inside its own module
        if name.startswith(('org_or_user_', 'entitled_org_id', 'owned_or_org', 'record_for_user', 'funnel_',
                            'caller_org_id')) and imp is None:
            return name     # imported some other way (star import / local alias): count it, the name is unique
        return None
    if isinstance(f, ast.Attribute):
        name = f.attr
        spec = PRIMITIVES.get(name)
        if not spec:
            return None
        base = last(src(f.value))
        target = MOD_ALIASES.get(base)
        imp = ix.imports.get(rel, {}).get(base)
        if target == spec[0] or (imp and (imp[0] + '.' + imp[1]).endswith(spec[0].split('.')[-1])):
            return name
    return None


def model_of(prim, call):
    spec = PRIMITIVES[prim][1]
    if spec is None:
        return '-'
    if spec[0] == 'fixed':
        return spec[1]
    node = None
    if spec[0] == 'arg':
        node = call.args[spec[1]] if len(call.args) > spec[1] else None
    else:
        node = next((k.value for k in call.keywords if k.arg == spec[1]), None)
        if node is None:
            node = call.args[spec[2]] if len(call.args) > spec[2] else None
        if node is None:
            return 'Contact'     # crm_scope.filter_query's default model
    return last(src(node)) if node is not None else '?'


def names_reached(ix, rel, fn, model_names, depth=2, seen=None):
    """Model names a function body names, following same-file and imported calls `depth` levels."""
    seen = seen if seen is not None else set()
    key = (rel, fn.name, fn.lineno)
    if key in seen:
        return set()
    seen.add(key)
    out = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)} & model_names
    if depth <= 0:
        return out
    for node in ast.walk(fn):
        if not isinstance(node, ast.Call):
            continue
        callee = src(node.func)
        name = last(callee)
        tgt_rel, tgt = None, None
        if isinstance(node.func, ast.Name) and name in ix.funcs.get(rel, {}):
            tgt_rel, tgt = rel, ix.funcs[rel][name]
        else:
            head = callee.split('.')[0]
            imp = ix.imports.get(rel, {}).get(head if '.' in callee else name)
            if imp:
                modname = imp[0] if '.' not in callee else imp[0] + '.' + imp[1]
                mf = ix.module_file(modname)
                if mf and ix.tree(mf) is not None:
                    tgt_rel = mf
                    tgt = ix.funcs.get(mf, {}).get(name if '.' in callee else imp[1])
        if tgt is not None:
            out |= names_reached(ix, tgt_rel, tgt, model_names, depth - 1, seen)
    return out


def parents(t) -> dict:
    p = {}
    for node in ast.walk(t):
        for ch in ast.iter_child_nodes(node):
            p[ch] = node
    return p


def chain_methods(call, par) -> list[str]:
    """Method names applied to the result of `call`: org_or_user_filter(q, M).filter(...).order_by(...).all()."""
    out, cur = [], call
    while True:
        up = par.get(cur)
        if isinstance(up, ast.Attribute) and up.value is cur:
            out.append(up.attr)
            nxt = par.get(up)
            cur = nxt if isinstance(nxt, ast.Call) and nxt.func is up else up
            continue
        break
    return out


def assigned_name(call, par):
    """`x = org_or_user_filter(...)...` -> 'x' (the variable later used), else None."""
    cur = call
    while isinstance(par.get(cur), (ast.Attribute, ast.Call)):
        cur = par[cur]
    up = par.get(cur)
    if isinstance(up, ast.Assign) and len(up.targets) == 1 and isinstance(up.targets[0], ast.Name):
        return up.targets[0].id
    return None


def later_use(fn, var, after_line) -> set[str]:
    """Terminal methods called on `var` later in the same function (q = filter(...); q.all())."""
    used = set()
    if fn is None or not var:
        return used
    for node in ast.walk(fn):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == var and \
                getattr(node, 'lineno', 0) >= after_line:
            used.add(node.attr)
        if isinstance(node, ast.Call) and getattr(node, 'lineno', 0) >= after_line and \
                last(src(node.func)) in ('delete', 'merge') and any(
                    isinstance(a, ast.Name) and a.id == var for a in node.args):
            used.add('session.delete')
    return used


GET_PRIMS = {'org_or_user_get', 'record_for_user', 'funnel_for_user', 'get', 'get_contact'}
GROUP = {'org_or_user_filter': 'org_utils', 'org_or_user_get': 'org_utils', 'owned_or_org_filter': 'org_scope',
         'record_for_user': 'org_scope', 'funnel_access_filter': 'funnel_scope', 'funnel_for_user': 'funnel_scope',
         'filter_query': 'crm_scope', 'get': 'crm_scope', 'get_contact': 'crm_scope', 'entitled_org_id': 'org_id',
         'caller_org_id': 'org_id'}


def classify_use(helper, methods_used, fn, var, line, http_methods) -> str:
    if GROUP[helper] == 'org_id':
        return 'org-id'
    seen = set(methods_used) | later_use(fn, var, line)
    if helper in GET_PRIMS:
        op = 'read'
        if seen & {'session.delete'} or (http_methods and set(http_methods) <= WRITE_METHODS):
            op = 'write'
        return op
    if seen & WRITE_T or 'session.delete' in seen:
        return 'write'
    if 'count' in seen and not seen & (LIST_T | READ_T):
        return 'count'
    if seen & READ_T and not seen & LIST_T:
        return 'read' if not (http_methods and set(http_methods) <= WRITE_METHODS) else 'write'
    if seen & LIST_T or not seen:
        return 'list'
    if 'exists' in seen or 'count' in seen:
        return 'count'
    return 'list'


def run(root: str):
    ix = Index(root)
    ix.build_models()
    cols = model_columns(ix)
    regs = registrations(ix)
    calls, readers = [], defaultdict(lambda: defaultdict(set))
    model_names = set(ix.models)
    for path in ix.walk():
        rel = ix.rel(path)
        t = ix.tree(rel)
        if t is None:
            continue
        par = parents(t)
        # handlers in this file (route / socket / task)
        entries = {}
        try:
            for e in handler_entries(ix, rel, t, regs):
                entries[e['node']] = e
        except Exception:     # a file the route scan cannot read still yields its calls
            pass
        # socket / task / channel readers of each model
        for node, e in entries.items():
            if e['kind'] in ('socket', 'task'):
                names = names_reached(ix, rel, node, model_names)
                for m in names:
                    readers[m][e['kind']].add(f'{rel}:{e["routes"][0][0]}')
        if CHANNEL_RE.search(os.path.basename(rel)) and rel.startswith(('services', 'channel_listeners_server')):
            names = {n.id for n in ast.walk(t) if isinstance(n, ast.Name)} & model_names
            for m in names:
                readers[m]['channel'].add(rel)
        if BACKGROUND_RE.search(os.path.basename(rel)) and rel.startswith(('services', 'tasks', 'app.py')):
            names = {n.id for n in ast.walk(t) if isinstance(n, ast.Name)} & model_names
            for m in names:
                readers[m]['background'].add(rel)
        for node in ast.walk(t):
            if not isinstance(node, ast.Call):
                continue
            fname = resolve_primitive(ix, rel, node)
            if fname is None:
                continue
            # enclosing function chain
            cur, encl = node, []
            while cur in par:
                cur = par[cur]
                if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    encl.append(cur)
            if rel in SCOPE_FILES:
                continue    # the primitives' own definitions and their internal use
            fn = encl[0] if encl else None
            handler = next((e for f in encl for e in [entries.get(f)] if e), None)
            model = model_of(fname, node)
            mc = cols.get(model, [])
            owner = ix.models[model].owner_cols if model in ix.models else []
            creator = [c for c in CREATOR_COLS if c in mc]
            if handler:
                kind = handler['kind']
                url, http = handler['routes'][0][0], handler['routes'][0][1]
                if kind == 'route' and len(handler['routes']) > 1:
                    url += f' (+{len(handler["routes"]) - 1})'
            else:
                kind, url, http = 'helper', '', []
            var = assigned_name(node, par)
            op = classify_use(fname, chain_methods(node, par), fn, var, node.lineno, http)
            calls.append({
                'area': area_of(rel), 'family': family_of(rel), 'file': rel, 'line': node.lineno, 'helper': fname,
                'func': fn.name if fn else '<module>', 'kind': kind, 'methods': ','.join(http), 'url': url,
                'model': model, 'owner_cols': ','.join(owner), 'creator_cols': ','.join(creator),
                'has_user_id': 'yes' if 'user_id' in mc else 'no', 'op': op,
            })
    calls.sort(key=lambda r: (r['area'], r['file'], r['line']))
    for r in calls:
        rd = readers.get(r['model'], {})
        r['sockets'] = str(len(rd.get('socket', ())))
        r['tasks'] = str(len(rd.get('task', ())))
        r['channels'] = str(len(rd.get('channel', ())))
        r['background'] = str(len(rd.get('background', ())))
    return calls, readers, cols, ix


COLS = ['area', 'family', 'file', 'line', 'helper', 'op', 'kind', 'methods', 'url', 'func', 'model', 'owner_cols',
        'has_user_id', 'creator_cols', 'sockets', 'tasks', 'background', 'channels']


def tsv(calls) -> str:
    out = ['\t'.join(COLS)]
    for r in calls:
        out.append('\t'.join(str(r[c]).replace('\t', ' ') for c in COLS))
    return '\n'.join(out) + '\n'


def models_tsv(calls, readers, cols) -> str:
    by = defaultdict(list)
    for r in calls:
        by[r['model']].append(r)
    out = ['model\tcalls\tfamilies\tops\thas_user_id\tcreator_cols\towner_cols\tsocket_readers\ttask_readers\t'
           'background_readers\tchannel_readers']
    for m in sorted(by):
        rs = by[m]
        rd = readers.get(m, {})
        ops = Counter(r['op'] for r in rs)
        out.append('\t'.join([
            m, str(len(rs)), ','.join(sorted({r['family'] for r in rs})),
            ','.join(f'{k}:{v}' for k, v in sorted(ops.items())), rs[0]['has_user_id'], rs[0]['creator_cols'],
            rs[0]['owner_cols'], ';'.join(sorted(rd.get('socket', ()))), ';'.join(sorted(rd.get('task', ()))),
            ';'.join(sorted(rd.get('background', ()))), ';'.join(sorted(rd.get('channel', ()))),
        ]))
    return '\n'.join(out) + '\n'


def counts_md(calls) -> str:
    fam = defaultdict(Counter)
    for r in calls:
        fam[r['area']][r['op']] += 1
        fam[r['area']]['_total'] += 1
    ops = ['list', 'read', 'count', 'write', 'org-id']
    groups = ['org_utils', 'org_scope', 'funnel_scope', 'crm_scope', 'org_id']
    for r in calls:
        fam[r['area']]['g:' + GROUP[r['helper']]] += 1
    byp = Counter(r['helper'] for r in calls)
    out = [f'calls: {len(calls)}; files: {len({r["file"] for r in calls})}; '
           f'models: {len({r["model"] for r in calls} - {"-"})}', '',
           'by primitive: ' + ', '.join(f'{k} {v}' for k, v in sorted(byp.items())), '',
           '| area | ' + ' | '.join(groups) + ' | ' + ' | '.join(ops) + ' | total |',
           '|---|' + '---|' * (len(ops) + len(groups) + 1)]
    for f in sorted(fam, key=lambda k: (-fam[k]['_total'], k)):
        c = fam[f]
        out.append(f'| {f} | ' + ' | '.join(str(c['g:' + g]) for g in groups) + ' | ' +
                   ' | '.join(str(c[o]) for o in ops) + f' | {c["_total"]} |')
    return '\n'.join(out) + '\n'


def raw_org_filters(ix) -> Counter:
    """Hand-rolled `.organization_id ==` / `filter_by(organization_id=...)` lines per area (scoping that bypasses
    every primitive; the P3 plan must reach these too)."""
    c = Counter()
    for path in ix.walk():
        rel = ix.rel(path)
        if rel in SCOPE_FILES or rel.startswith(('models', 'migrations')):
            continue
        try:
            text = open(path, encoding='utf-8', errors='replace').read()
        except OSError:
            continue
        n = len(RAW_ORG_RE.findall(text))
        if n:
            c[area_of(rel)] += n
    return c


def raw_md(c: Counter) -> str:
    out = ['', 'hand-rolled organization_id filters (lines, outside the primitives):', '', '| area | lines |', '|---|---|']
    for k in sorted(c, key=lambda k: (-c[k], k)):
        out.append(f'| {k} | {c[k]} |')
    return '\n'.join(out) + '\n'


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--root', default='/opt/neurogenserver')
    ap.add_argument('--out')
    ap.add_argument('--summary', action='store_true')
    a = ap.parse_args(argv)
    calls, readers, cols, ix = run(a.root)
    counts = counts_md(calls) + raw_md(raw_org_filters(ix))
    if a.out:
        os.makedirs(a.out, exist_ok=True)
        for name, body in (('calls.tsv', tsv(calls)), ('models.tsv', models_tsv(calls, readers, cols)),
                           ('counts.md', counts)):
            with open(os.path.join(a.out, name), 'w', encoding='utf-8') as fh:
                fh.write(body)
    if a.summary:
        sys.stdout.write(counts)
    elif not a.out:
        sys.stdout.write(tsv(calls))
    return 0


if __name__ == '__main__':
    sys.exit(main())
