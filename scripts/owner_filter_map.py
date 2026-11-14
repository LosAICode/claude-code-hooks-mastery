#!/usr/bin/env python3
"""Owner-filter coverage map for NeuroGenServer (Permissions P1, #1067). Read-only, AST only.

For every handler (HTTP route, Socket.IO event, Celery task) that loads a row of a model with an owner column
(`user_id`, `owner_id`, `created_by`, `organization_id`, ...), print one row: the route + methods, the model, how
the row is reached (id from the URL / body / query string, self-keyed, list), and the ownership guard it passes
through, then a class:

    OK                 guarded (names the guard)
    PUBLIC-BY-DESIGN   a public/token/signature route (names the check)
    ADMIN-ONLY         behind an admin gate (names it)
    INDIRECT           guarded upstream (names where)
    GAP                a known hole class (403-vs-404 oracle, get-or-create keyed on the user for an org-shared
                       parent, request path without is_within, unique user-chosen key with no owner)
    REVIEW             no guard found by the AST pass: a reviewer decides, in the overrides file

Nothing is imported from the app and nothing touches the database: `create_app()` boots production, and
`channel_listeners_server.build_app()` registers no blueprint, so the route table is rebuilt from the AST of
`lazy_blueprints.py` / `app.py` (`register_blueprint(..., url_prefix=...)` + each `Blueprint(...)`).
`--check-live URL` then asks the running server with OPTIONS (Flask answers it for any rule without running the
view; `scripts/check_frontend_routes.py` does the same) and records the `Allow` header.

A reviewer's verdict for a row goes in the overrides file (default: `owner_filter_map_overrides.json` next to this
script), keyed by the row id, `{"class": ..., "reason": ..., "severity": ..., "by": ...}`. The generator applies
it and reports overrides whose row no longer exists (stale).

    python3 scripts/owner_filter_map.py --root /opt/neurogenserver --out DIR       # rows.tsv, rows.jsonl, counts.md
    python3 scripts/owner_filter_map.py --root ... --out DIR --check-live http://127.0.0.1:5025
    python3 scripts/owner_filter_map.py --root ... --summary                       # counts only, to stdout

Two runs on the same tree give byte-identical output (sorted; no timestamps in rows.tsv).
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass

OWNER_COLS = ('user_id', 'owner_id', 'created_by', 'organization_id', 'org_id', 'owner_user_id',
              'created_by_id', 'creator_id', 'created_by_user_id')
SKIP_DIRS = {'venv', '.venv', 'node_modules', '__pycache__', 'tests', 'migrations', 'static', 'templates',
             'Documentation', 'Documentation-Archive', '.git', 'user_storage', 'logs'}
GUARD_FUNCS = {
    'org_or_user_get': 'org_or_user_get', 'org_or_user_filter': 'org_or_user_filter',
    'owned_or_org_filter': 'owned_or_org_filter', 'record_for_user': 'record_for_user',
    'owned_knowledge_base': 'kb_ownership', 'owns_knowledge_base': 'kb_ownership',
    'list_owned_knowledge_bases': 'kb_ownership', 'system_knowledge_base': 'kb_ownership',
}
PATH_GUARDS = {'is_within', 'session_path_in_type_dir', 'safe_join', 'secure_filename', 'resolve_user_path',
               'is_safe_path', '_safe_path', 'validate_path', '_is_within', 'path_within'}
LOGIN_DECOS = {'login_required', 'enhanced_login_required', 'login_required_or_beta', 'require_auth',
               'api_login_required', 'jwt_required', 'customer_required', 'require_api_key', 'uses_api_key',
               'api_key_required', 'require_api_key_or_login', 'token_required', 'auth_required'}
ADMIN_DECOS = {'master_admin_required', 'admin_required', 'superadmin_required', '_staff_only', 'staff_required',
               'require_admin', 'admin_only', 'require_master_admin', 'master_admin_only', '_admin_required',
               '_require_admin', 'require_superadmin'}
PUBLIC_DECOS = {'require_twilio_signature', 'require_signed_url', 'verify_webhook_signature',
                'require_webhook_signature', 'verify_signature'}
ROW_GUARD_DECOS = {'funnel_role_required': 'funnel_role_required (funnel member role)',
                   'org_role_required': 'org_role_required', 'org_permission_required': 'org_permission_required',
                   'client_access_required': 'client_access_required'}
TERMINALS = {'first', 'one', 'one_or_none', 'all', 'first_or_404', 'get', 'get_or_404', 'scalar', 'count',
             'delete', 'update', 'paginate', 'exists', 'scalars', 'limit', 'order_by'}
SELF_NAMES = {'current_user', 'g'}
REQ_BODY = ('request.json', 'request.get_json', 'request.form', 'request.values', 'request.data',
            'request.files', 'get_json(')
REQ_QUERY = ('request.args',)
TOKENISH = re.compile(r'token|secret|hash|code|slug|uuid|webhook|stripe_|_key$|^key$|nonce|signature|'
                      r'subdomain|domain|public_id|share_id|invite', re.I)
TASK_DECOS = {'task', 'shared_task', 'queued_task', 'periodic_task'}


def src(node) -> str:
    try:
        return ast.unparse(node)
    except Exception:  # pragma: no cover
        return ''


def deco_name(d) -> str:
    """`@a.b.c(...)` → 'a.b.c'."""
    if isinstance(d, ast.Call):
        d = d.func
    return src(d)


def last(name: str) -> str:
    return name.rsplit('.', 1)[-1]


@dataclass
class Model:
    name: str
    file: str
    owner_cols: list
    unique_cols: list
    tablename: str = ''


@dataclass
class Row:
    id: str
    kind: str                # route | socket | task
    family: str
    file: str
    line: int
    func: str
    url: str
    methods: str
    model: str
    owner_cols: str
    reach: str               # url:<param> | body | query | self | list | derived | helper
    access: str              # load expression, shortened
    guard: str
    gates: str
    flags: str
    cls: str
    reason: str = ''
    severity: str = ''
    by: str = 'ast'
    live: str = ''


# ---------------------------------------------------------------------------------------------------- index
class Index:
    def __init__(self, root: str):
        self.root = root
        self.mod = os.path.join(root, 'modules')
        self.trees: dict[str, ast.Module] = {}
        self.models: dict[str, Model] = {}
        self.funcs: dict[str, dict[str, ast.FunctionDef]] = {}     # relpath -> name -> def
        self.imports: dict[str, dict[str, tuple[str, str]]] = {}   # relpath -> alias -> (module, name)
        self.self_funcs: dict[tuple[str, str], bool] = {}

    def rel(self, path):
        return os.path.relpath(path, self.mod)

    def walk(self, sub=''):
        base = os.path.join(self.mod, sub)
        if os.path.isfile(base):
            yield base
            return
        for dp, dns, fns in os.walk(base):
            dns[:] = sorted(d for d in dns if d not in SKIP_DIRS and not d.startswith('.'))
            for fn in sorted(fns):
                if fn.endswith('.py'):
                    yield os.path.join(dp, fn)

    def tree(self, rel):
        if rel not in self.trees:
            path = os.path.join(self.mod, rel)
            try:
                with open(path, encoding='utf-8') as fh:
                    self.trees[rel] = ast.parse(fh.read(), filename=rel)
            except (OSError, SyntaxError, ValueError):
                self.trees[rel] = None
            t = self.trees[rel]
            fdefs, imps = {}, {}
            if t is not None:
                for node in ast.walk(t):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        fdefs.setdefault(node.name, node)
                    elif isinstance(node, ast.ImportFrom) and node.module:
                        modname = node.module
                        if node.level:
                            pkg = os.path.dirname(rel).replace(os.sep, '.')
                            for _ in range(node.level - 1):
                                pkg = pkg.rsplit('.', 1)[0] if '.' in pkg else ''
                            modname = f'{pkg}.{modname}' if pkg else modname
                        for a in node.names:
                            imps[a.asname or a.name] = (modname, a.name)
            self.funcs[rel] = fdefs
            self.imports[rel] = imps
        return self.trees[rel]

    def module_file(self, modname: str):
        p = modname.replace('.', os.sep)
        for cand in (p + '.py', os.path.join(p, '__init__.py')):
            if os.path.isfile(os.path.join(self.mod, cand)):
                return cand
        return None

    # ---- models
    def build_models(self):
        raw = {}
        for path in self.walk():
            rel = self.rel(path)
            t = self.tree(rel)
            if t is None:
                continue
            for node in t.body:
                if not isinstance(node, ast.ClassDef):
                    continue
                bases = [src(b) for b in node.bases]
                cols, uniq, table = [], [], ''
                is_model = any(b.endswith(('db.Model', 'Base', 'Model', 'TimestampMixin')) for b in bases)
                for st in node.body:
                    tgt = val = None
                    if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name):
                        tgt, val = st.targets[0].id, st.value
                    elif isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name):
                        tgt, val = st.target.id, st.value
                    if tgt is None:
                        continue
                    if tgt == '__tablename__':
                        table = src(val).strip('\'"')
                        is_model = True
                    if isinstance(val, ast.Call) and last(src(val.func)) in ('Column', 'mapped_column'):
                        cols.append(tgt)
                        for kw in val.keywords:
                            if kw.arg == 'unique' and src(kw.value) == 'True':
                                uniq.append(tgt)
                if is_model:
                    raw[node.name] = (rel, bases, cols, uniq, table)
        # inheritance (one model extends another)
        for name, (rel, bases, cols, uniq, table) in raw.items():
            allc, allu = list(cols), list(uniq)
            for b in bases:
                parent = raw.get(last(b))
                if parent and last(b) != name:
                    allc += parent[2]
                    allu += parent[3]
            owners = [c for c in OWNER_COLS if c in allc]
            if owners and name not in self.models:
                self.models[name] = Model(name, rel, owners, sorted(set(allu)), table)


# ---------------------------------------------------------------------------------------------------- routes
def blueprint_vars(t) -> dict[str, tuple[str, str]]:
    """var -> (blueprint name, url_prefix) for `X = Blueprint('name', __name__, url_prefix=...)`."""
    out = {}
    for node in ast.walk(t):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) \
                and last(src(node.value.func)) == 'Blueprint':
            name = src(node.value.args[0]).strip('\'"') if node.value.args else ''
            prefix = ''
            for kw in node.value.keywords:
                if kw.arg == 'url_prefix' and isinstance(kw.value, ast.Constant):
                    prefix = kw.value.value or ''
            for tg in node.targets:
                if isinstance(tg, ast.Name):
                    out[tg.id] = (name, prefix)
    return out


def registrations(ix: Index) -> dict[tuple[str, str], list[str]]:
    """(module relpath, var) -> [url_prefix used at registration] from every `register_blueprint` call."""
    out = defaultdict(list)
    for path in ix.walk():
        rel = ix.rel(path)
        t = ix.tree(rel)
        if t is None or 'register_blueprint' not in open(path, encoding='utf-8', errors='replace').read():
            continue
        # local imports inside functions count too
        local = {}
        for node in ast.walk(t):
            if isinstance(node, ast.ImportFrom) and node.module:
                for a in node.names:
                    local[a.asname or a.name] = (node.module, a.name)
        own_bps = blueprint_vars(t)
        # table-driven registration: ('blueprints.x.y', 'x_bp', 'label') + importlib + getattr
        for node in ast.walk(t):
            if isinstance(node, ast.Tuple) and node.elts and \
                    all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in node.elts):
                vals = [e.value for e in node.elts]
                for v in vals:
                    f = ix.module_file(v) if '.' in v else None
                    if not f or ix.tree(f) is None:
                        continue
                    fbps = blueprint_vars(ix.tree(f))
                    for w in vals:
                        if w in fbps and '\0' not in out[(f, w)]:
                            out[(f, w)].append('\0')
        for node in ast.walk(t):
            if not (isinstance(node, ast.Call) and last(src(node.func)) == 'register_blueprint' and node.args):
                continue
            arg = node.args[0]
            var = src(arg)
            prefix = None
            for kw in node.keywords:
                if kw.arg == 'url_prefix' and isinstance(kw.value, ast.Constant):
                    prefix = kw.value.value or ''
            parent = src(node.func.value) if isinstance(node.func, ast.Attribute) else 'app'
            if var in local:
                modname, name = local[var]
                f = ix.module_file(modname)
                if f:
                    out[(f, name)].append(prefix if prefix is not None else '\0')
                    if parent not in ('app', 'self.app', 'application', 'flask_app') and parent in own_bps:
                        out[(f, name)][-1] = ('\1' + rel + '\1' + parent + '\1' + (prefix or ''))
            elif var in own_bps:
                out[(rel, var)].append(prefix if prefix is not None else '\0')
    return out


def rule_params(rule: str) -> list[str]:
    return [m.split(':')[-1] for m in re.findall(r'<([^>]+)>', rule)]


def join_url(prefix: str, rule: str) -> str:
    if not prefix:
        return rule or '/'
    return prefix.rstrip('/') + '/' + (rule or '').lstrip('/') if rule else prefix


def family_of(rel: str) -> str:
    parts = rel.split(os.sep)
    if parts[0] == 'blueprints' and len(parts) > 2:
        return parts[1] + '/' + os.path.splitext(parts[2])[0].split('_')[0] if parts[1] == 'features' \
            else parts[1]
    if parts[0] == 'blueprints':
        return os.path.splitext(parts[1])[0]
    return parts[0] if len(parts) > 1 else os.path.splitext(parts[0])[0]


# ---------------------------------------------------------------------------------------------------- analysis
class FuncScan:
    """Loads + guards inside one function, following same-module and imported helpers (bounded depth)."""

    def __init__(self, ix: Index, rel: str, fn, params: list[str], depth=2):
        self.ix, self.rel, self.fn, self.params, self.depth = ix, rel, fn, sorted(set(params)), depth
        self.loads = []          # (line, model, reach, access, guard)
        self.guard_calls = []    # (guard, model or '')
        self.path_calls = []     # (line, expr)
        self.path_guard = False
        self.compares = []       # (line, var, status)
        self.tainted = {}        # local var -> source (url:x|body|query|self)
        self.helpers_seen = set()
        self.create_after_self = False
        self.var_model = {}      # local var -> model loaded into it
        self.guarded_calls = set()   # id(Call) of helpers that applied an owner guard
        self.guarded_vars = set()    # names bound to a guarded load / helper result, and the url params used for it
        self.assigns = []            # (Assign node, rel) of the top function, resolved after the walk
        self.scan(rel, fn, depth, top=True)

    def taint_of(self, node, rel) -> str:
        s = src(node)
        for p in self.params:
            if re.search(rf'\b{re.escape(p)}\b', s):
                return f'url:{p}'
        if any(k in s for k in REQ_QUERY):
            return 'query'
        if any(k in s for k in REQ_BODY):
            return 'body'
        if re.search(r'\bcurrent_user\b|\bg\.(org|user|org_id|user_id|current_user)\b|get_current_user_id\(|'
                     r'_current_user_id\(|caller_org_id\(|entitled_org_id\(', s):
            return 'self'
        for name in ast.walk(node) if isinstance(node, ast.AST) else []:
            if isinstance(name, ast.Name) and name.id in self.tainted:
                return self.tainted[name.id]
            if isinstance(name, ast.Call) and isinstance(name.func, ast.Name) and self.is_self_func(rel, name.func.id):
                return 'self'
        return ''

    def is_self_func(self, rel, name) -> bool:
        """A small local helper that returns the caller's id (`_uid()`, `_current_org_id()`)."""
        key = (rel, name)
        if key not in self.ix.self_funcs:
            self.ix.tree(rel)
            d = self.ix.funcs.get(rel, {}).get(name)
            ok = False
            if d is not None and (d.end_lineno or d.lineno) - d.lineno <= 25 and not d.args.args:
                ok = bool(re.search(r'current_user|g\.org|g\.user|caller_org_id|entitled_org_id', src(d)))
            self.ix.self_funcs[key] = ok
        return self.ix.self_funcs[key]

    def model_of(self, node) -> str:
        n = last(src(node))
        return n if n in self.ix.models else ''

    def owner_pred(self, call_chain: list[ast.Call], model: str) -> str:
        """Does the query chain carry an owner predicate on the caller?"""
        owners = set(self.ix.models[model].owner_cols) if model in self.ix.models else set(OWNER_COLS)
        for c in call_chain:
            meth = last(src(c.func))
            if meth == 'filter_by':
                for kw in c.keywords:
                    if kw.arg in owners and self.taint_of(kw.value, self.rel) == 'self':
                        return f'filter_by({kw.arg}=caller)'
            if meth in ('filter', 'where', 'join', 'outerjoin'):
                for a in c.args:
                    s = src(a)
                    for oc in owners:
                        if re.search(rf'\.{oc}\b', s) and (self.taint_of(a, self.rel) == 'self'):
                            return f'filter({oc}==caller)'
        return ''

    def chain(self, node):
        """For a Call node `A.query.filter_by(..).first()` return ([calls outer..inner], base expr)."""
        calls = []
        cur = node
        while True:
            if isinstance(cur, ast.Call):
                calls.append(cur)
                cur = cur.func
            elif isinstance(cur, ast.Attribute):
                cur = cur.value
            elif isinstance(cur, ast.Subscript):
                cur = cur.value
            else:
                break
        return calls, cur

    def scan(self, rel, fn, depth, top=False):
        key = (rel, fn.name, fn.lineno)
        if key in self.helpers_seen:
            return
        self.helpers_seen.add(key)
        handled = set()
        for node in ast.walk(fn):
            # taint assignments
            if isinstance(node, ast.Assign):
                t = self.taint_of(node.value, rel)
                for tg in node.targets:
                    for n in ast.walk(tg):
                        if isinstance(n, ast.Name) and t and n.id not in self.tainted:
                            self.tainted[n.id] = t
            if isinstance(node, ast.If):
                self.scan_compare(node)
            if not isinstance(node, ast.Call) or id(node) in handled:
                continue
            fname = src(node.func)
            lname = last(fname)
            # guard helpers
            if lname in GUARD_FUNCS:
                model = ''
                for a in node.args[:2]:
                    model = model or self.model_of(a)
                if lname in ('owned_knowledge_base', 'owns_knowledge_base', 'list_owned_knowledge_bases',
                             'system_knowledge_base'):
                    model = 'KnowledgeBase'
                self.guard_calls.append((GUARD_FUNCS[lname], model))
                if model:
                    reach = self.taint_of(node, rel) or 'derived'
                    self.loads.append((node.lineno, model, reach, src(node)[:120], GUARD_FUNCS[lname], rel))
                continue
            if lname in PATH_GUARDS:
                self.path_guard = True
            if lname == 'join' and fname.endswith('path.join') or lname in ('Path', 'send_file',
                                                                              'send_from_directory'):
                if any(self.taint_of(a, rel) in ('body', 'query') or self.taint_of(a, rel).startswith('url:')
                       for a in node.args[1:] if lname == 'join') or (
                        lname in ('send_file', 'Path') and node.args and
                        (self.taint_of(node.args[0], rel) in ('body', 'query') or
                         self.taint_of(node.args[0], rel).startswith('url:'))):
                    self.path_calls.append((node.lineno, src(node)[:120], rel))
            # model loads
            calls, base = self.chain(node)
            base_s = src(base)
            model = ''
            if lname in TERMINALS or lname in ('filter_by', 'filter', 'where', 'query', 'get', 'execute'):
                # Model.query....  / db.session.query(Model) / db.session.get(Model, x) / select(Model)
                if base_s in self.ix.models:
                    model = base_s
                else:
                    for c in reversed(calls):
                        cn = last(src(c.func))
                        if cn in ('query', 'get', 'select') and c.args and self.model_of(c.args[0]):
                            model = self.model_of(c.args[0])
                            break
            if not model:
                if isinstance(node.func, ast.Name) and depth > 0:
                    self.follow(rel, node, depth)
                elif isinstance(node.func, ast.Attribute) and depth > 0:
                    self.follow(rel, node, depth)
                continue
            for c in calls:
                handled.add(id(c))
            # outermost call only (avoid double rows for each link of the chain)
            guard = self.owner_pred(calls, model)
            reach = ''
            for c in calls:
                for a in list(c.args) + [k.value for k in c.keywords]:
                    if self.model_of(a):
                        continue
                    t = self.taint_of(a, rel)
                    if t and t != 'self':
                        reach = t
                        break
                if reach:
                    break
            if not reach:
                reach = 'self' if guard else 'list'
            self.loads.append((node.lineno, model, reach, src(node)[:120], guard, rel))
            # get-or-create keyed on the caller (M15-26)
        if top:
            self.scan_get_or_create(fn)
            guarded_lines = {(x[5], x[0]) for x in self.loads if x[4]}
            for x in self.loads:
                if x[4] and x[2].startswith('url:'):
                    self.guarded_vars.add(x[2][4:])
            for node in ast.walk(fn):
                if isinstance(node, ast.Assign):
                    hit = any((rel, c.lineno) in guarded_lines or id(c) in self.guarded_calls
                              for c in ast.walk(node.value) if isinstance(c, ast.Call))
                    if hit:
                        for tg in node.targets:
                            for n in ast.walk(tg):
                                if isinstance(n, ast.Name):
                                    self.guarded_vars.add(n.id)
                elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call) and \
                        id(node.value) in self.guarded_calls:
                    # `_require_owned(project_id)` as a statement: its url args are verified
                    for a in node.value.args:
                        for n in ast.walk(a):
                            if isinstance(n, ast.Name):
                                self.guarded_vars.add(n.id)

    def parent_scoped(self, access: str) -> str:
        """`filter_by(project_id=project.id)` / `project_id=project_id` where that parent was loaded guarded."""
        for g in sorted(self.guarded_vars):
            if re.search(rf'\w+_id\s*(=|==)\s*{re.escape(g)}(\.id)?\b', access) or \
                    re.search(rf'\b{re.escape(g)}\.id\b', access):
                return g
        return ''

    def follow(self, rel, call, depth):
        f = call.func
        if isinstance(f, ast.Name):
            name = f.id
            self.ix.tree(rel)
            local = self.ix.funcs.get(rel, {}).get(name)
            if local is not None and local is not self.fn:
                saved = dict(self.tainted)
                names = [x.arg for x in local.args.args]
                pairs = list(zip(names, call.args)) + [(k.arg, k.value) for k in call.keywords if k.arg]
                for pname, a in pairs:
                    t = self.taint_of(a, rel)
                    if t:
                        self.tainted[pname] = t
                n_before = sum(1 for x in self.loads if x[4])
                self.scan(rel, local, depth - 1)
                self.tainted = saved
                if sum(1 for x in self.loads if x[4]) > n_before:
                    self.guarded_calls.add(id(call))
                return
            imp = self.ix.imports.get(rel, {}).get(name)
        elif isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
            imp = self.ix.imports.get(rel, {}).get(f.value.id)
            if imp:   # `from services import x` then `x.func()`
                imp = (f'{imp[0]}.{imp[1]}', f.attr)
            name = f.attr
        else:
            return
        if not imp:
            return
        modname, fname = imp
        target = self.ix.module_file(modname)
        if not target or not (target.startswith(('services', 'blueprints', 'utils', 'org_scope'))
                              or target in ('org_scope.py',)):
            return
        if self.ix.tree(target) is None:
            return
        d = self.ix.funcs.get(target, {}).get(fname)
        if d is not None:
            # params of the helper that receive url params keep their taint
            saved = dict(self.tainted)
            names = [x.arg for x in d.args.args]
            if names and names[0] in ('self', 'cls'):
                names = names[1:]
            pairs = list(zip(names, call.args)) + [(k.arg, k.value) for k in call.keywords if k.arg]
            for pname, a in pairs:
                t = self.taint_of(a, rel)
                if t:
                    self.tainted[pname] = t
            n_before = sum(1 for x in self.loads if x[4])
            self.scan(target, d, depth - 1)
            self.tainted = saved
            if sum(1 for x in self.loads if x[4]) > n_before:
                self.guarded_calls.add(id(call))

    def scan_compare(self, node: ast.If):
        s = src(node.test)
        m = re.search(r'(\w+)\.(user_id|owner_id|created_by|organization_id|org_id)\s*(!=|==|is not|not in|in)',
                      s)
        m2 = re.search(r'(!=|==)\s*(\w+)\.(user_id|owner_id|created_by|organization_id|org_id)\b', s)
        if not (m or m2):
            return
        if not re.search(r'current_user|g\.org|user_id|uid|org_id', s):
            return
        var = (m.group(1) if m else m2.group(2))
        body = ' '.join(src(b) for b in node.body)
        status = '403' if re.search(r'\b403\b|Forbidden|forbidden', body) else \
            '404' if re.search(r'\b404\b|not found|NotFound', body, re.I) else '?'
        self.compares.append((node.lineno, var, status))

    def scan_get_or_create(self, fn):
        """filter_by(user_id=current_user.id).first() then `if not x: x = M(...)` on an org-shared model."""
        src_fn = src(fn)
        for model, mm in self.ix.models.items():
            if 'organization_id' not in mm.owner_cols or 'user_id' not in mm.owner_cols:
                continue
            if re.search(rf'\b{model}\.query\.filter_by\([^)]*user_id\s*=\s*current_user\.id', src_fn) and \
                    re.search(rf'\b{model}\s*\(', src_fn) and re.search(r'if not \w+', src_fn):
                self.create_after_self = model


# ---------------------------------------------------------------------------------------------------- main pass
def handler_entries(ix: Index, rel: str, t, regs) -> list[dict]:
    """Every route / socket / task handler in one module."""
    bps = blueprint_vars(t)
    out = []
    before = defaultdict(list)     # bp var -> before_request gate names
    for node in ast.walk(t):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for d in node.decorator_list:
                dn = deco_name(d)
                if dn.endswith('.before_request') and dn.split('.')[0] in bps:
                    body = src(node)
                    gates = [g for g in ADMIN_DECOS if re.search(rf'\b{g}\b', body)]
                    if re.search(r'is_master_admin|is_admin|is_superadmin|role\s*==\s*.admin', body):
                        gates.append('before_request admin check')
                    if re.search(r'is_authenticated', body):
                        gates.append('before_request login')
                    before[dn.split('.')[0]] += gates
    for node in ast.walk(t):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        decos = [deco_name(d) for d in node.decorator_list]
        routes, kind = [], ''
        for d in node.decorator_list:
            dn = deco_name(d)
            head, _, meth = dn.rpartition('.')
            if meth in ('route', 'get', 'post', 'put', 'delete', 'patch') and isinstance(d, ast.Call) and \
                    (head in bps or head in ('app', 'self.app', 'flask_app')):
                rule = d.args[0].value if d.args and isinstance(d.args[0], ast.Constant) else src(d.args[0]) \
                    if d.args else ''
                methods = [meth.upper()] if meth != 'route' else ['GET']
                for kw in d.keywords:
                    if kw.arg == 'methods':
                        try:
                            methods = [str(x).upper() for x in ast.literal_eval(kw.value)]
                        except Exception:
                            methods = [src(kw.value)]
                prefixes = ['']
                if head in bps:
                    bpname, bprefix = bps[head]
                    reg = regs.get((rel, head))
                    if reg is None:
                        prefixes = ['?unregistered?' + bprefix]
                    else:
                        prefixes = []
                        for p in reg:
                            if p == '\0':
                                prefixes.append(bprefix)
                            elif isinstance(p, str) and p.startswith('\1'):
                                _, prel, pvar, pp = p.split('\1')
                                pbp = blueprint_vars(ix.tree(prel)).get(pvar, ('', ''))
                                preg = regs.get((prel, pvar), ['\0'])
                                pbase = pbp[1] if preg[0] == '\0' else preg[0]
                                prefixes.append(join_url(pbase, pp or bprefix))
                            else:
                                prefixes.append(p)
                for p in sorted(set(prefixes)):
                    routes.append((join_url(p, rule), sorted(set(methods)), rule, head))
                kind = 'route'
            elif dn.endswith('socketio.on') or dn == 'socketio.on':
                ev = d.args[0].value if isinstance(d, ast.Call) and d.args and isinstance(d.args[0],
                                                                                          ast.Constant) else '?'
                routes.append((f'socket:{ev}', ['EMIT'], '', ''))
                kind = 'socket'
            elif last(dn) in TASK_DECOS and ('celery' in dn or dn in ('shared_task', 'queued_task', 'task')
                                             or dn.endswith('app.task')):
                routes.append((f'task:{node.name}', ['TASK'], '', ''))
                kind = 'task'
        if not routes:
            continue
        gates = []
        for dn in decos:
            ln = last(dn)
            if ln in LOGIN_DECOS:
                gates.append('login:' + ln)
            if ln in ADMIN_DECOS:
                gates.append('admin:' + ln)
            if ln in PUBLIC_DECOS:
                gates.append('public:' + ln)
            if ln in ROW_GUARD_DECOS:
                gates.append('row:' + ln)
            if ln == 'csrf_exempt':
                gates.append('csrf_exempt')
        heads = {r[3] for r in routes}
        for h in heads:
            gates += [('admin:' if 'login' not in g else 'login:') + g for g in before.get(h, [])]
        if inline_admin_gate(node):
            gates.append('admin:inline check')
        out.append({'node': node, 'routes': routes, 'gates': sorted(set(gates)), 'kind': kind})
    return out


ADMIN_RE = re.compile(r'is_master_admin|\.is_admin\b|is_superadmin|is_platform_admin|_is_admin\(|'
                      r'is_staff|master_admin')


def inline_admin_gate(fn) -> bool:
    """`if not <admin test>: return/abort/raise` among the first statements, or `_require_*admin*()` as one."""
    for st in fn.body[:6]:
        if isinstance(st, ast.Expr) and isinstance(st.value, ast.Call) and \
                re.search(r'require.*admin|assert.*admin|admin.*required', last(src(st.value.func))):
            return True
        if isinstance(st, ast.If):
            t = st.test
            neg = isinstance(t, ast.UnaryOp) and isinstance(t.op, ast.Not) and ADMIN_RE.search(src(t.operand))
            neg = neg or (isinstance(t, ast.BoolOp) and isinstance(t.op, ast.Or) and
                          any(isinstance(v, ast.UnaryOp) and isinstance(v.op, ast.Not) and ADMIN_RE.search(src(v))
                              for v in t.values))
            if neg and any(isinstance(b, (ast.Return, ast.Raise)) or
                           (isinstance(b, ast.Expr) and 'abort' in src(b)) for b in st.body):
                return True
    return False


def classify(row: Row, scan: FuncScan, entry) -> tuple[str, str]:
    gates = entry['gates']
    admin = [g for g in gates if g.startswith('admin:')]
    login = [g for g in gates if g.startswith('login:')]
    public = [g for g in gates if g.startswith('public:')]
    rowg = [g for g in gates if g.startswith('row:')]
    if row.kind == 'task':
        return 'INDIRECT', 'Celery task: ids come from the server code that enqueues it (that route is the guard)'
    if row.url.startswith('?unregistered?'):
        return 'UNREACHABLE', 'blueprint never registered (no live rule)'
    if admin:
        return 'ADMIN-ONLY', admin[0].split(':', 1)[1]
    if 'GAP-oracle' in row.flags:
        return 'GAP', 'owner compare answers 403 (existence oracle, M15-15 class)'
    if 'GAP-get-or-create' in row.flags:
        return 'GAP', 'get-or-create keyed on current_user.id for an org-shared model (M15-26 class)'
    if 'GAP-path' in row.flags:
        return 'GAP', 'path built from a request value without is_within (path class)'
    if row.guard.startswith('INDIRECT:'):
        return 'INDIRECT', row.guard[len('INDIRECT: '):]
    if row.guard:
        return 'OK', row.guard
    if row.reach == 'self':
        return 'OK', 'keyed on the caller'
    if rowg and row.reach.startswith('url:'):
        return 'OK', rowg[0].split(':', 1)[1]
    if public and not login:
        return 'PUBLIC-BY-DESIGN', public[0].split(':', 1)[1]
    if 'GAP-unique-key' in row.flags:
        col = re.search(r'filter_by\((\w+)\s*=', row.access.split('] ', 1)[-1])
        col = col.group(1) if col else ''
        if TOKENISH.search(col):
            if not login:
                return 'PUBLIC-BY-DESIGN', f'secret/public key lookup `{col}` on a public route'
            return 'REVIEW', f'lookup by unique `{col}` behind login (token by design?)'
        return 'GAP', f'lookup by a user-chosen unique key `{col}` with no owner (M15-11 class)'
    return 'REVIEW', ''


def run(root: str, overrides_path: str | None, check_live: str | None):
    ix = Index(root)
    ix.build_models()
    regs = registrations(ix)
    rows: list[Row] = []
    sources = list(ix.walk('blueprints')) + [os.path.join(ix.mod, f) for f in ('app.py',)]
    sources += [p for p in ix.walk('services') if 'task' in os.path.basename(p) or 'celery' in os.path.basename(p)]
    sources += [p for p in ix.walk() if os.path.basename(p) in ('celery_tasks.py', 'tasks.py', 'celery_app.py')]
    sources += [p for p in ix.walk('tasks')] if os.path.isdir(os.path.join(ix.mod, 'tasks')) else []
    seen_src = set()
    unregistered = set()
    for path in sources:
        rel = ix.rel(path)
        if rel in seen_src:
            continue
        seen_src.add(rel)
        t = ix.tree(rel)
        if t is None:
            continue
        for entry in handler_entries(ix, rel, t, regs):
            fn = entry['node']
            params = set()
            for url, _, rule, _ in entry['routes']:
                params |= set(rule_params(rule))
            params |= {a.arg for a in fn.args.args} - {'self'} if entry['kind'] == 'route' else set()
            if entry['kind'] in ('socket', 'task'):
                params |= {a.arg for a in fn.args.args} - {'self'}
            scan = FuncScan(ix, rel, fn, sorted(params))
            if any(u.startswith('?unregistered?') for u, *_ in entry['routes']):
                unregistered.add(rel)
            per_model = Counter()
            loads = scan.loads or []
            if not loads and scan.path_calls:
                loads = [(ln, '(path)', 'path', e, '', r) for ln, e, r in scan.path_calls]
            for (ln, model, reach, access, guard, lrel) in sorted(set(loads), key=lambda x: (x[0], x[1], x[3])):
                if model != '(path)' and model not in ix.models:
                    continue
                # a guard helper applied to this model anywhere in the handler guards the load
                g = guard
                if not g:
                    for gname, gm in scan.guard_calls:
                        if gm == model or (not gm and gname in ('org_or_user_filter', 'owned_or_org_filter')):
                            g = gname
                            break
                flags = []
                if model == '(path)':
                    if not scan.path_guard:
                        flags.append('GAP-path')
                    else:
                        g = g or 'path guard (is_within/secure_filename)'
                else:
                    cmps = [c for c in scan.compares]
                    if not g and cmps:
                        st = {c[2] for c in cmps}
                        if '403' in st and reach not in ('self', 'list'):
                            flags.append('GAP-oracle')
                        elif '404' in st:
                            g = 'owner compare → 404'
                        else:
                            g = 'owner compare (status ?)'
                    if scan.create_after_self == model:
                        flags.append('GAP-get-or-create')
                    mm = ix.models[model]
                    if not g and reach in ('body', 'query') or reach.startswith('url:'):
                        if mm.unique_cols and re.search(r'filter_by\((' + '|'.join(map(re.escape, mm.unique_cols))
                                                        + r')\s*=', access) and not g:
                            flags.append('GAP-unique-key')
                if not g and model != '(path)':
                    pv = scan.parent_scoped(access)
                    if pv:
                        g = f'INDIRECT: parent `{pv}` loaded through a guard'
                if lrel != rel:
                    access = f'[{lrel}] ' + access
                per_model[model] += 1
                for url, methods, _, _ in entry['routes']:
                    rid = f'{rel}::{fn.name}::{url}::{model}::{per_model[model]}'
                    r = Row(id=rid, kind=entry['kind'], family=family_of(rel), file=rel, line=ln if lrel == rel
                            else fn.lineno, func=fn.name, url=url, methods=','.join(methods), model=model,
                            owner_cols=','.join(ix.models[model].owner_cols) if model in ix.models else '',
                            reach=reach, access=access.replace('\t', ' ').replace('\n', ' '), guard=g,
                            gates=' '.join(entry['gates']), flags=' '.join(flags), cls='')
                    r.cls, r.reason = classify(r, scan, entry)
                    rows.append(r)
    rows.sort(key=lambda r: (r.family, r.file, r.line, r.url, r.model, r.id))
    stale = []
    if overrides_path and os.path.isfile(overrides_path):
        with open(overrides_path, encoding='utf-8') as fh:
            ov = json.load(fh)
        byid = {r.id: r for r in rows}
        for rid, o in sorted(ov.items()):
            r = byid.get(rid)
            if r is None:
                stale.append(rid)
                continue
            r.cls = o.get('class', r.cls)
            r.reason = o.get('reason', r.reason)
            r.severity = o.get('severity', '')
            r.by = o.get('by', 'review')
    if check_live:
        live_check(rows, check_live)
    return ix, rows, stale, sorted(unregistered)


def live_check(rows, base):
    cache = {}
    for r in rows:
        if r.kind != 'route' or r.url.startswith('?'):
            continue
        url = re.sub(r'<int:[^>]+>', '1', r.url)
        url = re.sub(r'<(?:path:)?[^>]+>', 'x', url)
        if url not in cache:
            req = urllib.request.Request(base.rstrip('/') + url, method='OPTIONS')
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    cache[url] = 'allow=' + (resp.headers.get('Allow') or '?')
            except urllib.error.HTTPError as e:
                cache[url] = f'{e.code}' + (' allow=' + e.headers.get('Allow') if e.headers.get('Allow') else '')
            except Exception as e:  # noqa: BLE001
                cache[url] = 'err:' + type(e).__name__
        r.live = cache[url]


COLS = ['cls', 'severity', 'family', 'file', 'line', 'func', 'kind', 'methods', 'url', 'model', 'owner_cols',
        'reach', 'guard', 'gates', 'flags', 'reason', 'by', 'access', 'live', 'id']


def counts_md(ix, rows, stale, unregistered) -> str:
    classes = ['OK', 'PUBLIC-BY-DESIGN', 'ADMIN-ONLY', 'INDIRECT', 'UNREACHABLE', 'GAP', 'REVIEW']
    fam = defaultdict(Counter)
    for r in rows:
        fam[r.family][r.cls] += 1
    tot = Counter(r.cls for r in rows)
    handlers = len({(r.file, r.func) for r in rows})
    lines = [f'models with an owner column: {len(ix.models)}; rows: {len(rows)}; handlers: {handlers}', '',
             '| family | ' + ' | '.join(classes) + ' | total |', '|---|' + '---|' * (len(classes) + 1)]
    for f in sorted(fam):
        c = fam[f]
        lines.append(f'| {f} | ' + ' | '.join(str(c[k]) for k in classes) + f' | {sum(c.values())} |')
    lines.append('| **all** | ' + ' | '.join(f'**{tot[k]}**' for k in classes) + f' | **{len(rows)}** |')
    if stale:
        lines += ['', f'stale overrides (row gone): {len(stale)}'] + [f'- `{s}`' for s in stale]
    if unregistered:
        lines += ['', f'modules with routes on an unregistered blueprint: {len(unregistered)}'] + \
                 [f'- `{u}`' for u in unregistered]
    return '\n'.join(lines) + '\n'


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--root', default='/opt/neurogenserver')
    ap.add_argument('--out', help='directory for rows.tsv, rows.jsonl, models.tsv, counts.md')
    ap.add_argument('--overrides', default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                        'owner_filter_map_overrides.json'))
    ap.add_argument('--check-live', metavar='BASE', help='OPTIONS each URL on the running server (Allow header)')
    ap.add_argument('--summary', action='store_true', help='print the counts table only')
    ap.add_argument('--class', dest='only', help='print only rows of this class (TSV) to stdout')
    ap.add_argument('--family', help='restrict stdout rows to this family')
    a = ap.parse_args(argv)
    ix, rows, stale, unreg = run(a.root, a.overrides, a.check_live)
    if a.out:
        os.makedirs(a.out, exist_ok=True)
        with open(os.path.join(a.out, 'rows.tsv'), 'w', encoding='utf-8') as fh:
            fh.write('\t'.join(COLS) + '\n')
            for r in rows:
                d = asdict(r)
                fh.write('\t'.join(str(d[c]) for c in COLS) + '\n')
        with open(os.path.join(a.out, 'rows.jsonl'), 'w', encoding='utf-8') as fh:
            for r in rows:
                fh.write(json.dumps(asdict(r), sort_keys=True) + '\n')
        with open(os.path.join(a.out, 'models.tsv'), 'w', encoding='utf-8') as fh:
            fh.write('model\tfile\towner_cols\tunique_cols\ttable\n')
            for m in sorted(ix.models.values(), key=lambda m: m.name):
                fh.write(f'{m.name}\t{m.file}\t{",".join(m.owner_cols)}\t{",".join(m.unique_cols)}\t{m.tablename}\n')
        with open(os.path.join(a.out, 'counts.md'), 'w', encoding='utf-8') as fh:
            fh.write(counts_md(ix, rows, stale, unreg))
    if a.summary or not (a.out or a.only):
        sys.stdout.write(counts_md(ix, rows, stale, unreg))
    if a.only:
        sys.stdout.write('\t'.join(COLS) + '\n')
        for r in rows:
            if r.cls == a.only and (not a.family or r.family == a.family):
                d = asdict(r)
                sys.stdout.write('\t'.join(str(d[c]) for c in COLS) + '\n')
    return 0


if __name__ == '__main__':
    sys.exit(main())
