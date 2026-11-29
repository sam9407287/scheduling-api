"""
Tenant-isolation audit (2026-11-30).

Any mailbox can self-register and becomes a `manager` with **no organization**.
Several list endpoints only filtered `if user.organization:` — so such an
account saw every organization's rows. This suite seeds one "victim"
organization with a marker string in every text field it can, then walks
**every GET route the URL resolver knows about** as (a) an organization-less
manager and (b) a manager of a different organization, and fails if the
victim's marker — or any row at all, for the organization-less caller — comes
back. New endpoints are picked up automatically.

Cross-organization *writes* are checked separately at the bottom.
"""
import json
from datetime import date, time
from decimal import Decimal

import pytest
from django.urls import get_resolver
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.attendance.models import AnomalyRecord, Attendance
from apps.audit.models import AuditLog
from apps.billing.models import record_usage
from apps.compliance.models import ComplianceCheck, Holiday, OrgComplianceSettings
from apps.employees.models import Contract, Employee
from apps.leaves.models import LeaveRequest
from apps.organizations.models import Branch, Organization
from apps.overtime.models import OvertimeRecord, OvertimeRule
from apps.schedules.models import Schedule, ScheduleVersion, ScheduleVersionShiftPlan
from apps.shifts.models import ShiftRule, ShiftTemplate, StaffingRequirement, TeamConstraint

pytestmark = pytest.mark.django_db

MARK = 'VICTIMZQ'            # appears in every text field of the victim org
DAY = date(2026, 11, 4)

# Shared catalogues that are deliberately not per-organization.
GLOBAL_ROUTES = {
    'api/auth/roles/',
    'api/employees/certifications/',
    'api/billing/rates/',
    'api/compliance/rules/',
    'api/compliance/holidays/calendar/',   # built-in national holidays
}
SKIP_ROUTES = {'api/schema/', 'api/docs/', 'api/redoc/'}


def _client(user):
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def _get_routes():
    """Every non-detail route under /api/ that answers GET."""
    def walk(patterns, prefix=''):
        for p in patterns:
            if hasattr(p, 'url_patterns'):
                yield from walk(p.url_patterns, prefix + str(p.pattern))
            else:
                yield prefix + str(p.pattern), p
    routes = set()
    for raw, pattern in walk(get_resolver().url_patterns):
        if not raw.startswith('api/') or '<' in raw:
            continue
        route = raw.replace('^', '').replace('$', '')
        if route in SKIP_ROUTES:
            continue
        actions = getattr(pattern.callback, 'actions', None)
        view_cls = getattr(pattern.callback, 'cls', None)
        if actions is not None:
            if 'get' not in actions:
                continue
        elif view_cls is None or not hasattr(view_cls, 'get'):
            continue
        routes.add(route)
    return sorted(routes)


@pytest.fixture
def victim(manager_role, employee_role):
    """One organization with a row in (nearly) every table."""
    org = Organization.objects.create(name=f'{MARK} 機構', code=f'{MARK}-ORG')
    branch = Branch.objects.create(organization=org, name=f'{MARK} 分店', code='VB1')
    boss = User.objects.create_user(
        username=f'{MARK}_boss', email=f'{MARK}_boss@example.com', password='x',
        first_name=MARK, role=manager_role, organization=org, branch=branch)
    emp_user = User.objects.create_user(
        username=f'{MARK}_emp', email=f'{MARK}_emp@example.com', password='x',
        first_name=MARK, role=employee_role, organization=org, branch=branch)
    emp = Employee.objects.create(
        user=emp_user, employee_id=f'{MARK}1', organization=org, branch=branch,
        position=f'{MARK} nurse', hire_date=date(2024, 1, 1))
    Contract.objects.create(employee=emp, contract_type='full_time',
                            start_date=date(2024, 1, 1), base_salary=Decimal('35000'))
    shift = ShiftTemplate.objects.create(
        organization=org, name=f'{MARK} 早班', start_time=time(8, 0), end_time=time(16, 0))
    ShiftRule.objects.create(organization=org, name=f'{MARK} rule',
                             rule_type='max_daily_hours', value={'max_hours': 10})
    TeamConstraint.objects.create(
        organization=org, condition_type='gender', condition_operator='eq',
        condition_value='male', quantifier='at_least', quantity=1, severity='hard')
    StaffingRequirement.objects.create(organization=org, min_staff=2)
    version = ScheduleVersion.objects.create(
        organization=org, branch=branch, version_label=f'{MARK} 班表', version_type='actual',
        period_start=date(2026, 11, 2), period_end=date(2026, 11, 15),
        status='approved', created_by=boss)
    schedule = Schedule.objects.create(
        schedule_version=version, employee=emp, shift_template=shift, schedule_date=DAY,
        expected_hours=Decimal('8'), status='assigned', notes=f'{MARK} note')
    ScheduleVersionShiftPlan.objects.create(
        schedule_version=version, date=DAY, shift_template=shift, min_staff=1)
    ComplianceCheck.objects.create(
        organization=org, check_type='schedule', check_period_start=DAY,
        check_period_end=DAY, status='pass', violations=[])
    OrgComplianceSettings.objects.create(organization=org)
    Holiday.objects.create(organization=org, date=DAY, name=f'{MARK} 假日')
    LeaveRequest.objects.create(
        organization=org, employee=emp, leave_type='annual', start_date=DAY,
        end_date=DAY, status='approved', reason=f'{MARK} reason')
    attendance = Attendance.objects.create(
        employee=emp, work_date=DAY, actual_hours=Decimal('9'), notes=f'{MARK} note')
    AnomalyRecord.objects.create(
        attendance=attendance, anomaly_type='late', description=f'{MARK} late')
    OvertimeRule.objects.create(organization=org, overtime_type='regular')
    OvertimeRecord.objects.create(
        employee=emp, attendance=attendance, overtime_date=DAY, overtime_type='regular',
        hours=Decimal('1'), notes=f'{MARK} ot')
    AuditLog.objects.create(user=boss, action='update', model_name='Employee',
                            record_id=str(emp.pk), changes={'name': MARK})
    record_usage(org, 'generate', 'success')
    return {'org': org, 'branch': branch, 'employee': emp, 'shift': shift,
            'version': version, 'schedule': schedule, 'boss': boss}


@pytest.fixture
def orgless_manager(manager_role):
    """What POST /api/auth/register/ produces: a manager with no organization."""
    return User.objects.create_user(
        username='fresh', email='fresh@example.com', password='x', role=manager_role)


@pytest.fixture
def rival_manager(manager_role):
    org = Organization.objects.create(name='別家', code='RIVAL')
    return User.objects.create_user(
        username='rival', email='rival@example.com', password='x',
        role=manager_role, organization=org)


def _pointed_params(victim):
    """Query parameters that aim every filter the API has at the victim org."""
    return {
        'organization': victim['org'].pk, 'organization_id': victim['org'].pk,
        'branch': victim['branch'].pk, 'branch_id': victim['branch'].pk,
        'employee': victim['employee'].pk, 'employee_id': victim['employee'].pk,
        'version': victim['version'].pk, 'schedule_version': victim['version'].pk,
        'schedule': victim['schedule'].pk, 'shift_template': victim['shift'].pk,
        'date': DAY.isoformat(), 'start': '2026-11-01', 'end': '2026-11-30',
        'date_from': '2026-11-01', 'date_to': '2026-11-30',
        'period_start': '2026-11-01', 'period_end': '2026-11-30',
        'start_date': DAY.isoformat(), 'end_date': DAY.isoformat(),
        'year': 2026, 'month': '2026-11', 'include_archived': 'true',
    }


def _row_count(data):
    if isinstance(data, list):
        return len(data)
    if isinstance(data, dict) and 'results' in data and isinstance(data['results'], list):
        return len(data['results'])
    return None


def _body(response):
    try:
        return json.dumps(response.json(), ensure_ascii=False)
    except Exception:
        return getattr(response, 'content', b'').decode('utf-8', 'replace')


class TestReadsNeverCrossOrganizations:
    def test_route_discovery_finds_the_api(self):
        routes = _get_routes()
        assert len(routes) >= 30
        for expected in ('api/employees/employees/', 'api/auth/users/',
                         'api/schedules/day-overview/', 'api/billing/usage/'):
            assert expected in routes

    @pytest.mark.parametrize('pointed', [False, True], ids=['plain', 'filters-aimed-at-victim'])
    def test_organization_less_manager_sees_nothing(self, victim, orgless_manager, pointed):
        client = _client(orgless_manager)
        params = _pointed_params(victim) if pointed else {}
        leaks = []
        for route in _get_routes():
            response = client.get('/' + route, params)
            body = _body(response)
            if MARK in body:
                leaks.append(f'{route} [{response.status_code}] returned victim data')
            elif (route not in GLOBAL_ROUTES and response.status_code == 200
                  and (_row_count(response.json()) or 0) > 0):
                leaks.append(f'{route} returned {_row_count(response.json())} rows')
        assert leaks == []

    @pytest.mark.parametrize('pointed', [False, True], ids=['plain', 'filters-aimed-at-victim'])
    def test_other_organizations_manager_sees_nothing_of_the_victim(
            self, victim, rival_manager, pointed):
        client = _client(rival_manager)
        params = _pointed_params(victim) if pointed else {}
        leaks = [
            f'{route} [{response.status_code}]'
            for route in _get_routes()
            for response in [client.get('/' + route, params)]
            if MARK in _body(response)
        ]
        assert leaks == []

    def test_the_victims_own_manager_still_sees_the_data(self, victim):
        """Guard against 'fixing' the leak by returning nothing to everyone."""
        client = _client(victim['boss'])
        for route in ('api/employees/employees/', 'api/employees/contracts/',
                      'api/shifts/templates/', 'api/shifts/rules/',
                      'api/shifts/team-constraints/', 'api/shifts/staffing-requirements/',
                      'api/auth/users/', 'api/compliance/checks/',
                      'api/schedules/versions/', 'api/schedules/schedules/',
                      'api/attendance/attendances/', 'api/leaves/requests/'):
            response = client.get('/' + route)
            assert response.status_code == 200, route
            assert _row_count(response.json()) >= 1, route

    @pytest.mark.parametrize('who', ['orgless_manager', 'rival_manager'])
    def test_detail_routes_are_404(self, victim, who, request):
        client = _client(request.getfixturevalue(who))
        targets = {
            f'/api/employees/employees/{victim["employee"].pk}/',
            f'/api/auth/users/{victim["boss"].pk}/',
            f'/api/shifts/templates/{victim["shift"].pk}/',
            f'/api/schedules/versions/{victim["version"].pk}/',
            f'/api/schedules/schedules/{victim["schedule"].pk}/',
            f'/api/organizations/organizations/{victim["org"].pk}/',
            f'/api/organizations/branches/{victim["branch"].pk}/',
            f'/api/schedules/versions/{victim["version"].pk}/shift-plan/',
            f'/api/schedules/versions/{victim["version"].pk}/replacement-candidates/'
            f'?schedule={victim["schedule"].pk}',
        }
        for url in sorted(targets):
            response = client.get(url)
            assert response.status_code == 404, f'{url} → {response.status_code}'
            assert MARK not in _body(response), url


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------

def _victim_snapshot(victim):
    """Row counts of everything that could be planted in the victim org."""
    org = victim['org']
    return {
        'users': User.objects.filter(organization=org).count(),
        'employees': Employee.objects.filter(organization=org).count(),
        'contracts': Contract.objects.filter(employee__organization=org).count(),
        'branches': Branch.objects.filter(organization=org).count(),
        'templates': ShiftTemplate.objects.filter(organization=org).count(),
        'rules': ShiftRule.objects.filter(organization=org).count(),
        'team_constraints': TeamConstraint.objects.filter(organization=org).count(),
        'staffing': StaffingRequirement.objects.filter(organization=org).count(),
        'versions': ScheduleVersion.objects.filter(organization=org).count(),
        'schedules': Schedule.objects.filter(schedule_version__organization=org).count(),
        'holidays': Holiday.objects.filter(organization=org).count(),
        'leaves': LeaveRequest.objects.filter(organization=org).count(),
        'usage': org.usage_records.count() if hasattr(org, 'usage_records') else 0,
    }


def _cross_org_posts(victim, tag, admin_role):
    """(label, url, body) for every create endpoint, aimed at the victim org."""
    org, emp, shift, version = (victim['org'].pk, victim['employee'].pk,
                                victim['shift'].pk, victim['version'].pk)
    return [
        ('user', '/api/auth/users/', {
            'username': f'evil_{tag}', 'email': f'evil_{tag}@example.com',
            'organization': org, 'role_id': admin_role.pk, 'is_staff': True}),
        ('employee', '/api/employees/employees/', {
            'user': {'username': f'emp_{tag}', 'email': f'emp_{tag}@example.com',
                     'password': 'Passw0rd!x'},
            'employee_id': f'X{tag}', 'organization': org, 'position': 'x',
            'hire_date': '2024-01-01'}),
        ('employee from someone else\'s account', '/api/employees/employees/', {
            'user_id': victim['boss'].pk, 'employee_id': f'Y{tag}', 'position': 'x',
            'hire_date': '2024-01-01'}),
        ('contract', '/api/employees/contracts/', {
            'employee': emp, 'contract_type': 'full_time', 'start_date': '2025-01-01',
            'base_salary': '1'}),
        ('branch', '/api/organizations/branches/', {
            'organization': org, 'name': f'evil {tag}', 'code': f'E{tag}'}),
        ('shift template', '/api/shifts/templates/', {
            'organization': org, 'name': f'evil {tag}', 'start_time': '08:00',
            'end_time': '16:00'}),
        ('shift rule', '/api/shifts/rules/', {
            'organization': org, 'name': f'evil {tag}', 'rule_type': 'max_daily_hours',
            'value': {'max_hours': 1}}),
        ('team constraint', '/api/shifts/team-constraints/', {
            'organization': org, 'condition_type': 'gender', 'condition_operator': 'eq',
            'condition_value': 'female', 'quantifier': 'at_least', 'quantity': 1,
            'severity': 'hard'}),
        ('staffing requirement', '/api/shifts/staffing-requirements/', {
            'organization': org, 'min_staff': 9, 'weekday': 3}),
        ('schedule version', '/api/schedules/versions/', {
            'organization': org, 'version_label': f'evil {tag}', 'version_type': 'actual'}),
        ('schedule', '/api/schedules/schedules/', {
            'schedule_version': version, 'employee': emp, 'shift_template': shift,
            'schedule_date': f'2026-11-{10 + len(tag) % 5:02d}', 'expected_hours': '8',
            'status': 'assigned'}),
        ('schedule change', '/api/schedules/changes/', {
            'schedule': victim['schedule'].pk, 'change_type': 'modify', 'reason': 'evil'}),
        ('holiday', '/api/compliance/holidays/', {
            'organization': org, 'date': '2026-12-25', 'name': f'evil {tag}'}),
        ('leave', '/api/leaves/requests/', {
            'employee': emp, 'leave_type': 'sick', 'start_date': '2026-11-06',
            'end_date': '2026-11-06'}),
        ('AI generate', '/api/ai/schedule/generate/', {
            'organization_id': org, 'period_start': '2026-11-02',
            'period_end': '2026-11-08', 'consume_token': True}),
    ]


class TestWritesNeverCrossOrganizations:
    @pytest.mark.parametrize('who', ['orgless_manager', 'rival_manager'])
    def test_nothing_can_be_created_in_another_organization(
            self, victim, who, request, admin_role):
        attacker = request.getfixturevalue(who)
        client = _client(attacker)
        before = _victim_snapshot(victim)
        changes_before = victim['schedule'].changes.count()

        planted = []
        for label, url, body in _cross_org_posts(victim, who[:4], admin_role):
            response = client.post(url, body, format='json')
            # A 2xx is only acceptable when the server ignored the foreign
            # organization and filed the row under the caller's own (the
            # staffing-requirement serializer does that) — so judge by where
            # the row landed, not by the status code.
            if (_victim_snapshot(victim) != before
                    or victim['schedule'].changes.count() != changes_before):
                planted.append(f'{label} → {response.status_code}')
                break
            assert MARK not in _body(response), f'{label} echoed victim data'

        assert planted == []

    @pytest.mark.parametrize('who', ['orgless_manager', 'rival_manager'])
    def test_cannot_join_an_organization_by_editing_own_profile(self, victim, who, request):
        """Was: PATCH update_profile {organization} moved any account into any tenant."""
        attacker = request.getfixturevalue(who)
        original = attacker.organization_id
        client = _client(attacker)

        response = client.patch('/api/auth/users/update_profile/', {
            'organization': victim['org'].pk, 'branch': victim['branch'].pk,
            'first_name': 'Still Me'}, format='json')

        attacker.refresh_from_db()
        assert attacker.organization_id == original
        assert attacker.branch_id is None
        assert response.status_code == 200          # the harmless part still applies
        assert attacker.first_name == 'Still Me'
        assert MARK not in _body(client.get('/api/employees/employees/'))

    def test_cannot_deactivate_or_reactivate_self(self, rival_manager):
        _client(rival_manager).patch(
            '/api/auth/users/update_profile/', {'is_active': False}, format='json')
        rival_manager.refresh_from_db()
        assert rival_manager.is_active is True

    def test_manager_cannot_move_own_rows_into_another_organization(
            self, victim, rival_manager):
        own_org = rival_manager.organization
        template = ShiftTemplate.objects.create(
            organization=own_org, name='mine', start_time=time(8, 0), end_time=time(16, 0))
        client = _client(rival_manager)

        r1 = client.patch(f'/api/shifts/templates/{template.pk}/',
                          {'organization': victim['org'].pk}, format='json')
        r2 = client.patch(f'/api/auth/users/{rival_manager.pk}/',
                          {'organization': victim['org'].pk}, format='json')

        assert r1.status_code == 400 and 'organization' in r1.data
        assert r2.status_code == 400 and 'organization' in r2.data
        template.refresh_from_db(); rival_manager.refresh_from_db()
        assert template.organization_id == own_org.pk
        assert rival_manager.organization_id == own_org.pk

    def test_shift_priorities_reject_other_organizations_employees(
            self, victim, rival_manager):
        template = ShiftTemplate.objects.create(
            organization=rival_manager.organization, name='mine',
            start_time=time(8, 0), end_time=time(16, 0))
        response = _client(rival_manager).put(
            f'/api/shifts/templates/{template.pk}/employee_priorities/',
            [{'employee': victim['employee'].pk, 'priority_rank': 1}], format='json')
        assert response.status_code == 400
        assert template.employee_priorities.count() == 0
        assert MARK not in _body(response)


class TestPrivilegeLimitsInsideAnOrganization:
    def test_manager_cannot_grant_admin_role_or_staff_flag(
            self, rival_manager, admin_role, employee_role):
        client = _client(rival_manager)
        base = {'username': 'newbie', 'email': 'newbie@example.com'}

        as_admin = client.post('/api/auth/users/', dict(base, role_id=admin_role.pk), format='json')
        as_staff = client.post('/api/auth/users/', dict(base, is_staff=True), format='json')
        ok = client.post('/api/auth/users/', dict(base, role_id=employee_role.pk), format='json')

        assert as_admin.status_code == 400 and 'role_id' in as_admin.data
        assert as_staff.status_code == 400 and 'is_staff' in as_staff.data
        assert ok.status_code == 201, ok.data
        created = User.objects.get(username='newbie')
        assert created.organization_id == rival_manager.organization_id   # defaulted
        assert created.is_staff is False

    def test_organization_less_manager_cannot_create_accounts(self, orgless_manager):
        response = _client(orgless_manager).post(
            '/api/auth/users/', {'username': 'x', 'email': 'x@example.com'}, format='json')
        assert response.status_code == 400
        assert not User.objects.filter(username='x').exists()

    def test_branch_writes_need_a_manager(self, victim, employee_role):
        staff = User.objects.create_user(
            username='staff', email='staff@example.com', password='x',
            role=employee_role, organization=victim['org'])
        client = _client(staff)
        assert client.get('/api/organizations/branches/').status_code == 200
        response = client.post('/api/organizations/branches/', {
            'organization': victim['org'].pk, 'name': 'x', 'code': 'X1'}, format='json')
        assert response.status_code == 403


class TestOwnOrganizationStillWorks:
    """The same requests, aimed at the caller's own organization, must succeed."""

    def test_victims_manager_can_do_everything_the_attackers_could_not(self, victim, admin_role):
        ScheduleVersion.objects.filter(pk=victim['version'].pk).update(status='draft')
        client = _client(victim['boss'])
        skip = {'user',                                  # asks for the admin role
                "employee from someone else's account",  # boss is already... not an employee
                'schedule change', 'leave', 'AI generate'}
        failures = []
        for label, url, body in _cross_org_posts(victim, 'own', admin_role):
            if label in skip:
                continue
            response = client.post(url, body, format='json')
            if response.status_code != 201:
                failures.append(f'{label} → {response.status_code} {_body(response)[:160]}')
        assert failures == []

    def test_fresh_account_can_still_create_its_organization_and_start_working(
            self, orgless_manager):
        client = _client(orgless_manager)
        created = client.post('/api/organizations/organizations/', {'name': '新機構'}, format='json')
        assert created.status_code == 201, created.data
        org_id = created.data['id']
        branch = client.post('/api/organizations/branches/', {
            'organization': org_id, 'name': '總店', 'code': 'HQ'}, format='json')
        template = client.post('/api/shifts/templates/', {
            'organization': org_id, 'name': '早班', 'start_time': '08:00',
            'end_time': '16:00'}, format='json')
        employee = client.post('/api/employees/employees/', {
            'user': {'username': 'first_emp', 'email': 'first_emp@example.com',
                     'password': 'Passw0rd!x'},
            'employee_id': '1', 'position': '護理師', 'hire_date': '2024-01-01'}, format='json')
        version = client.post('/api/schedules/versions/', {
            'organization': org_id, 'version_label': '第一張', 'version_type': 'actual'},
            format='json')
        for response in (branch, template, employee, version):
            assert response.status_code == 201, response.data
        assert client.get('/api/employees/employees/').json()['count'] == 1
