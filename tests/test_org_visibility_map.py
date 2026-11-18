"""org_visibility_map.py (Org Roles P3 audit, Organization/09, #674): one row per scope-primitive call, on a tiny
fake tree. Pure: AST only, no app, no DB."""
import textwrap

import org_visibility_map as ovm

FILES = {
    'blueprints/admin/org_utils.py': '''
        def org_or_user_filter(query, model_class):
            return query
        def org_or_user_get(model_class, **filters):
            return org_or_user_filter(model_class.query.filter_by(**filters), model_class).first()
        def entitled_org_id():
            return None
    ''',
    'org_scope.py': '''
        def owned_or_org_filter(query, model, user_id, org_id=None):
            return query
        def record_for_user(model, record_id, user_id, org_id=None, **extra):
            return None
    ''',
    'funnel_scope.py': '''
        from org_scope import record_for_user
        def funnel_for_user(funnel_id, user_id, org_id=None, **extra):
            return record_for_user(Funnel, funnel_id, user_id, org_id)
    ''',
    'services/crm_scope.py': '''
        def get(model, record_id, scope, **extra):
            return None
        def filter_query(query, scope, model=None):
            return query
    ''',
    'models/widget.py': '''
        from .database import db
        class Widget(db.Model):
            __tablename__ = 'widgets'
            id = db.Column(db.Integer, primary_key=True)
            user_id = db.Column(db.Integer)
            organization_id = db.Column(db.String(36))
            created_by = db.Column(db.Integer)
        class Funnel(db.Model):
            __tablename__ = 'funnels'
            id = db.Column(db.Integer, primary_key=True)
            user_id = db.Column(db.Integer)
            organization_id = db.Column(db.String(36))
        class Contact(db.Model):
            __tablename__ = 'contacts'
            id = db.Column(db.Integer, primary_key=True)
            user_id = db.Column(db.Integer)
            organization_id = db.Column(db.String(36))
    ''',
    'blueprints/features/agents_api.py': '''
        from flask import Blueprint
        from blueprints.admin.org_utils import org_or_user_filter, org_or_user_get, entitled_org_id
        from models.widget import Widget
        agents_bp = Blueprint('agents', __name__, url_prefix='/api/agents')

        @agents_bp.route('/list')
        def list_widgets():
            return org_or_user_filter(Widget.query, Widget).order_by(Widget.id).all()

        @agents_bp.route('/<int:wid>')
        def read_widget(wid):
            return org_or_user_get(Widget, id=wid)

        @agents_bp.route('/<int:wid>', methods=['DELETE'])
        def delete_widget(wid):
            w = org_or_user_get(Widget, id=wid)
            return w

        @agents_bp.route('/count')
        def count_widgets():
            q = org_or_user_filter(Widget.query, Widget)
            return q.count()

        def _org():
            return entitled_org_id()
    ''',
    'services/funnel_service.py': '''
        from funnel_scope import funnel_for_user
        from services import crm_scope
        from models.widget import Contact
        from mylib.cache import get

        def cached(k):
            return get(k)           # a bare `get` imported from elsewhere: never counted

        def load(fid, uid):
            return funnel_for_user(fid, uid)

        def contacts(scope):
            return crm_scope.filter_query(Contact.query, scope).all()

        def unrelated(d):
            return d.get('x')       # a dict .get, not crm_scope.get: never counted
    ''',
    'tests/test_x.py': '''
        from blueprints.admin.org_utils import org_or_user_get
        org_or_user_get(object, id=1)
    ''',
    'app.py': '''
        from flask import Flask
        from blueprints.features.agents_api import agents_bp
        app = Flask(__name__)
        app.register_blueprint(agents_bp)
    ''',
}


def make_tree(root):
    mod = root / 'modules'
    for rel, body in FILES.items():
        p = mod / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(textwrap.dedent(body))
    return str(root)


def rows(tmp_path):
    calls, readers, cols, ix = ovm.run(make_tree(tmp_path))
    return calls


def test_every_primitive_call_outside_tests_and_definitions(tmp_path):
    calls = rows(tmp_path)
    got = sorted((c['file'], c['helper']) for c in calls)
    assert got == sorted([
        ('blueprints/features/agents_api.py', 'org_or_user_filter'),
        ('blueprints/features/agents_api.py', 'org_or_user_get'),
        ('blueprints/features/agents_api.py', 'org_or_user_get'),
        ('blueprints/features/agents_api.py', 'org_or_user_filter'),
        ('blueprints/features/agents_api.py', 'entitled_org_id'),
        ('services/funnel_service.py', 'funnel_for_user'),
        ('services/funnel_service.py', 'filter_query'),
    ])


def test_model_owner_columns_and_creator(tmp_path):
    by = {(c['func'], c['helper']): c for c in rows(tmp_path)}
    w = by[('read_widget', 'org_or_user_get')]
    assert w['model'] == 'Widget'
    assert w['owner_cols'] == 'user_id,created_by,organization_id'
    assert w['creator_cols'] == 'created_by'
    assert w['has_user_id'] == 'yes'
    assert by[('load', 'funnel_for_user')]['model'] == 'Funnel'
    assert by[('contacts', 'filter_query')]['model'] == 'Contact'
    assert by[('_org', 'entitled_org_id')]['model'] == '-'


def test_list_read_write_count(tmp_path):
    by = {(c['func'], c['helper']): c for c in rows(tmp_path)}
    assert by[('list_widgets', 'org_or_user_filter')]['op'] == 'list'
    assert by[('read_widget', 'org_or_user_get')]['op'] == 'read'
    assert by[('delete_widget', 'org_or_user_get')]['op'] == 'write'
    assert by[('count_widgets', 'org_or_user_filter')]['op'] == 'count'
    assert by[('_org', 'entitled_org_id')]['op'] == 'org-id'


def test_route_and_area(tmp_path):
    by = {(c['func'], c['helper']): c for c in rows(tmp_path)}
    r = by[('read_widget', 'org_or_user_get')]
    assert (r['kind'], r['url'], r['area']) == ('route', '/api/agents/<int:wid>', 'Agents')
    assert by[('delete_widget', 'org_or_user_get')]['methods'] == 'DELETE'
    assert by[('load', 'funnel_for_user')]['area'] == 'Funnels'
    assert by[('load', 'funnel_for_user')]['kind'] == 'helper'


def test_output_is_stable(tmp_path):
    a = ovm.tsv(rows(tmp_path))
    b = ovm.tsv(rows(tmp_path))
    assert a == b
    assert a.splitlines()[0].split('\t') == ovm.COLS
