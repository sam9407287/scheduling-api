"""
Replacement candidates (PM 2026-11-29「換班推薦人選」).

`GET /api/schedules/versions/{id}/replacement-candidates/` ranks who can take
one shift on one day. The labour-law verdict must match what check-compliance
says after the swap is actually made — that invariant is tested directly.
"""
from datetime import date, time, timedelta
from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.compliance.engine import check_schedule_violations
from apps.compliance.models import OrgComplianceSettings
from apps.employees.models import (
    Certification, Employee, EmployeeAvailability, EmployeeTimeSlot,
)
from apps.leaves.models import LeaveRequest
from apps.organizations.models import Branch, Organization
from apps.schedules.models import Schedule, ScheduleVersion, ScheduleVersionShiftPlan
from apps.shifts.models import ShiftEmployeePriority, ShiftTemplate

pytestmark = pytest.mark.django_db

MON = date(2026, 11, 2)          # two full ISO weeks: 11/02 – 11/15
SUN2 = date(2026, 11, 15)
WED = MON + timedelta(days=2)
THU = MON + timedelta(days=3)


def _client(user):
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def _url(version):
    return f'/api/schedules/versions/{version.pk}/replacement-candidates/'


def _employee(org, branch, role, code, **extra):
    user = User.objects.create_user(
        username=f'rc_{org.pk}_{code}', password='pw', role=role,
        organization=org, branch=branch, first_name=code)
    return Employee.objects.create(
        user=user, employee_id=code, organization=org, branch=branch,
        position='nurse', hire_date=date(2024, 1, 1), **extra)


def _shift(org, name, start, end, break_minutes=60):
    return ShiftTemplate.objects.create(
        organization=org, name=name, start_time=time(*start), end_time=time(*end),
        break_minutes=break_minutes)


def _assign(version, emp, shift, day, status='assigned'):
    return Schedule.objects.create(
        schedule_version=version, employee=emp, shift_template=shift,
        schedule_date=day, expected_hours=Decimal(str(round(shift.duration_hours, 2))),
        status=status)


def _by_code(response):
    return {c['employee']['employee_id']: c for c in response.data['candidates']}


def _codes(candidate, key):
    return [item['code'] for item in candidate[key]]


@pytest.fixture
def early(organization):
    return _shift(organization, '早班', (8, 0), (16, 0))


@pytest.fixture
def late(organization):
    return _shift(organization, '晚班', (16, 0), (0, 0))


@pytest.fixture
def version(organization, branch, manager_user):
    return ScheduleVersion.objects.create(
        organization=organization, branch=branch, version_label='2026 11月',
        version_type='actual', period_start=MON, period_end=SUN2, created_by=manager_user)


@pytest.fixture
def staff(organization, branch, employee_role):
    """Three ordinary employees: codes 1, 2, 10 (natural order matters)."""
    return {code: _employee(organization, branch, employee_role, code)
            for code in ('1', '2', '10')}


class TestBasics:
    def test_add_mode_lists_active_employees_in_natural_order(
            self, manager_user, version, early, staff, organization, branch, employee_role):
        _employee(organization, branch, employee_role, '3', is_active=False)

        r = _client(manager_user).get(_url(version), {'date': WED, 'shift_template': early.pk})

        assert r.status_code == 200, r.data
        assert r.data['mode'] == 'add'
        assert r.data['replacing'] is None
        assert [c['employee']['employee_id'] for c in r.data['candidates']] == ['1', '2', '10']
        assert {c['status'] for c in r.data['candidates']} == {'recommended'}
        assert r.data['summary'] == {'recommended': 3, 'warning': 0, 'blocked': 0, 'total': 3}
        assert r.data['shift'] == {
            'id': early.pk, 'name': '早班', 'start_time': '08:00', 'end_time': '16:00',
            'hours': 7.0, 'required_certifications': [],
        }

    def test_is_read_only_and_free(self, manager_user, version, early, staff):
        from apps.billing.models import UsageRecord
        _client(manager_user).get(_url(version), {'date': WED, 'shift_template': early.pk})
        assert Schedule.objects.count() == 0
        assert UsageRecord.objects.count() == 0

    def test_works_on_an_approved_version(self, manager_user, version, early, staff):
        ScheduleVersion.objects.filter(pk=version.pk).update(status='approved')
        r = _client(manager_user).get(_url(version), {'date': WED, 'shift_template': early.pk})
        assert r.status_code == 200
        assert r.data['version_status'] == 'approved'

    def test_week_hours_and_reason(self, manager_user, version, early, staff):
        _assign(version, staff['1'], early, MON)
        r = _client(manager_user).get(_url(version), {'date': WED, 'shift_template': early.pk})
        one = _by_code(r)['1']
        assert (one['week_hours_before'], one['week_hours_after']) == (7.0, 14.0)
        assert one['agreed_hours_per_week'] == 40.0
        assert any('14／40' in reason for reason in one['reasons'])

    def test_fewer_hours_ranks_first(self, manager_user, version, early, staff):
        # Employee 1 already has a nearly full week; 2 and 10 are empty.
        for offset in (0, 1, 3, 4):
            _assign(version, staff['1'], early, MON + timedelta(days=offset))
        staff['1'].agreed_hours_per_week = Decimal('30')
        staff['1'].save(update_fields=['agreed_hours_per_week'])

        r = _client(manager_user).get(_url(version), {'date': WED, 'shift_template': early.pk})

        order = [c['employee']['employee_id'] for c in r.data['candidates']]
        assert order == ['2', '10', '1']
        assert _codes(_by_code(r)['1'], 'warnings') == ['over_agreed_hours']

    def test_shift_priority_breaks_ties(self, manager_user, version, early, staff):
        ShiftEmployeePriority.objects.create(
            shift_template=early, employee=staff['10'], priority_rank=1)
        r = _client(manager_user).get(_url(version), {'date': WED, 'shift_template': early.pk})
        assert r.data['candidates'][0]['employee']['employee_id'] == '10'


class TestBlockers:
    def test_missing_certification(self, manager_user, version, early, staff):
        cert = Certification.objects.create(name='護理師證照', code='RN')
        early.required_certifications.add(cert)
        staff['2'].certifications.add(cert)

        r = _client(manager_user).get(_url(version), {'date': WED, 'shift_template': early.pk})

        got = _by_code(r)
        assert got['2']['status'] == 'recommended'
        assert '具備這個班要求的證照' in got['2']['reasons']
        assert got['1']['status'] == 'blocked'
        assert _codes(got['1'], 'blockers') == ['missing_certification']
        assert '護理師證照' in got['1']['blockers'][0]['message']
        assert r.data['candidates'][0]['employee']['employee_id'] == '2'

    def test_approved_leave_blocks_but_pending_does_not(
            self, manager_user, version, early, staff, organization):
        for code, state in (('1', 'approved'), ('2', 'pending')):
            LeaveRequest.objects.create(
                organization=organization, employee=staff[code], leave_type='annual',
                start_date=WED, end_date=WED, status=state)

        got = _by_code(_client(manager_user).get(
            _url(version), {'date': WED, 'shift_template': early.pk}))

        assert _codes(got['1'], 'blockers') == ['on_leave']
        assert got['2']['status'] == 'recommended'

    def test_time_range_leave_blocks_only_overlapping_shift(
            self, manager_user, version, early, late, staff, organization):
        LeaveRequest.objects.create(
            organization=organization, employee=staff['1'], leave_type='personal',
            start_date=WED, end_date=WED, status='approved', request_unit='time_range',
            start_time=time(9, 0), end_time=time(11, 0))
        client = _client(manager_user)

        morning = _by_code(client.get(_url(version), {'date': WED, 'shift_template': early.pk}))
        evening = _by_code(client.get(_url(version), {'date': WED, 'shift_template': late.pk}))

        assert _codes(morning['1'], 'blockers') == ['on_leave']
        assert evening['1']['status'] == 'recommended'

    def test_blocked_time_slot(self, manager_user, version, early, late, staff):
        avail = EmployeeAvailability.objects.create(employee=staff['1'])
        EmployeeTimeSlot.objects.create(
            availability=avail, slot_type='blocked', day_of_week=WED.weekday(),
            start_time=time(7, 0), end_time=time(9, 0), label='接送孩子')
        client = _client(manager_user)

        wed = _by_code(client.get(_url(version), {'date': WED, 'shift_template': early.pk}))
        thu = _by_code(client.get(_url(version), {'date': THU, 'shift_template': early.pk}))

        assert _codes(wed['1'], 'blockers') == ['blocked_time_slot']
        assert '接送孩子' in wed['1']['blockers'][0]['message']
        assert thu['1']['status'] == 'recommended'

    def test_already_on_shift_and_time_overlap(
            self, manager_user, version, early, staff, organization):
        long_day = _shift(organization, '白班', (10, 0), (18, 0))
        _assign(version, staff['1'], early, WED)
        _assign(version, staff['2'], long_day, WED)

        got = _by_code(_client(manager_user).get(
            _url(version), {'date': WED, 'shift_template': early.pk}))

        assert _codes(got['1'], 'blockers') == ['already_on_shift']
        assert got['1']['assignable'] is False      # saving would hit the unique rule
        assert 'time_overlap' in _codes(got['2'], 'blockers')
        assert got['2']['assignable'] is True       # blocked, but a manager may override
        assert got['2']['same_day_shifts'][0]['name'] == '白班'

    def test_rest_interval(self, manager_user, version, early, late, staff):
        _assign(version, staff['1'], late, WED)          # ends 00:00 Thursday

        got = _by_code(_client(manager_user).get(
            _url(version), {'date': THU, 'shift_template': early.pk}))

        assert _codes(got['1'], 'blockers') == ['min_rest_hours']
        assert got['1']['blockers'][0]['message'] == (
            '與 11/04 的前一班只間隔 8 小時，少於規定的 11 小時')
        assert got['1']['new_violations'][0]['rule'] == 'min_rest_hours'
        assert got['1']['reasons'] == []

    def test_rest_interval_against_the_following_shift_says_next(
            self, manager_user, version, early, late, staff):
        # Candidate would take Wednesday's late shift (ends 00:00) and already
        # has Thursday's early shift: the clash is with the *next* shift.
        _assign(version, staff['1'], early, THU)

        got = _by_code(_client(manager_user).get(
            _url(version), {'date': WED, 'shift_template': late.pk}))

        assert got['1']['blockers'][0]['message'] == (
            '與 11/05 的下一班只間隔 8 小時，少於規定的 11 小時')

    def test_org_soft_rule_downgrades_to_warning(
            self, manager_user, version, early, late, staff, organization):
        OrgComplianceSettings.objects.create(
            organization=organization, soft_rule_types=['min_rest_hours'])
        _assign(version, staff['1'], late, WED)

        got = _by_code(_client(manager_user).get(
            _url(version), {'date': THU, 'shift_template': early.pk}))

        assert got['1']['status'] == 'warning'
        assert _codes(got['1'], 'warnings') == ['min_rest_hours']
        assert got['1']['blockers'] == []

    def test_sixth_day_is_a_warning_that_mentions_consent(
            self, manager_user, version, staff, organization):
        short = _shift(organization, '短班', (9, 0), (15, 0), break_minutes=0)   # 6h
        for offset in range(5):                                # Mon–Fri = 30h
            _assign(version, staff['1'], short, MON + timedelta(days=offset))
        sat = MON + timedelta(days=5)

        got = _by_code(_client(manager_user).get(
            _url(version), {'date': sat, 'shift_template': short.pk}))

        assert got['1']['status'] == 'warning'
        assert _codes(got['1'], 'warnings') == ['weekly_rest_days']
        assert '尚未同意' in got['1']['warnings'][0]['message']

        EmployeeAvailability.objects.create(employee=staff['1'], rest_day_work_ok=True)
        got = _by_code(_client(manager_user).get(
            _url(version), {'date': sat, 'shift_template': short.pk}))
        assert '已同意' in got['1']['warnings'][0]['message']

    def test_weekly_hours(self, manager_user, version, early, staff, organization):
        full = _shift(organization, '全日', (8, 0), (17, 0))             # 8h
        for offset in range(5):                                # 40h
            _assign(version, staff['1'], full, MON + timedelta(days=offset))

        got = _by_code(_client(manager_user).get(
            _url(version), {'date': MON + timedelta(days=5), 'shift_template': early.pk}))

        assert 'max_weekly_hours' in _codes(got['1'], 'blockers')
        # the hard blocker already says it — no duplicate "over agreed hours"
        assert 'over_agreed_hours' not in _codes(got['1'], 'warnings')

    def test_holiday_refusal_and_cell_note(self, manager_user, organization, branch,
                                           early, staff):
        national_day = date(2026, 10, 10)
        version = ScheduleVersion.objects.create(
            organization=organization, branch=branch, version_label='十月',
            version_type='actual', period_start=date(2026, 10, 5),
            period_end=date(2026, 10, 18), created_by=manager_user)
        EmployeeAvailability.objects.create(employee=staff['1'], holiday_work='forbid')
        EmployeeAvailability.objects.create(employee=staff['2'], holiday_work='avoid')
        EmployeeAvailability.objects.create(employee=staff['10'], holiday_work='prefer')

        r = _client(manager_user).get(
            _url(version), {'date': national_day, 'shift_template': early.pk})

        got = _by_code(r)
        assert _codes(got['1'], 'blockers') == ['holiday_work_refused']
        assert _codes(got['2'], 'warnings') == ['holiday_avoid']
        assert got['10']['status'] == 'recommended'
        assert r.data['candidates'][0]['employee']['employee_id'] == '10'
        # "it's a holiday" is a fact about the day, reported once, not per person
        assert [n['code'] for n in r.data['cell_notes']] == ['holiday_scheduling']


class TestMatchesComplianceCheck:
    """A candidate the endpoint calls clean must stay clean once really assigned."""

    def _hard_rules_for(self, version, emp):
        return {v.rule for v in check_schedule_violations(version)
                if v.employee_pk == emp.pk and v.severity == 'hard'}

    def test_recommended_candidate_adds_no_hard_violation(
            self, manager_user, version, early, late, staff):
        _assign(version, staff['1'], late, WED)
        got = _by_code(_client(manager_user).get(
            _url(version), {'date': THU, 'shift_template': early.pk}))
        assert got['2']['status'] == 'recommended'
        assert got['1']['status'] == 'blocked'

        _assign(version, staff['2'], early, THU)
        assert self._hard_rules_for(version, staff['2']) == set()

        _assign(version, staff['1'], early, THU)
        assert self._hard_rules_for(version, staff['1']) == {'min_rest_hours'}


class TestReplaceMode:
    def test_replacing_employee_is_excluded_and_resolution_reported(
            self, manager_user, version, early, late, staff):
        _assign(version, staff['1'], late, WED)
        row = _assign(version, staff['1'], early, THU)          # violates rest interval

        r = _client(manager_user).get(_url(version), {'schedule': row.pk})

        assert r.status_code == 200, r.data
        assert r.data['mode'] == 'replace'
        assert r.data['date'] == THU.isoformat()
        assert '1' not in _by_code(r)
        replacing = r.data['replacing']
        assert replacing['employee']['employee_id'] == '1'
        assert replacing['schedule_id'] == row.pk
        assert [v['rule'] for v in replacing['resolves']] == ['min_rest_hours']
        assert replacing['resolves'][0]['message']
        assert replacing['remaining_count'] == 0
        assert r.data['coverage']['assigned'] == 1
        assert r.data['coverage']['assigned_after'] == 1

    def test_date_shift_employee_form_is_equivalent(
            self, manager_user, version, early, staff):
        row = _assign(version, staff['1'], early, WED)
        client = _client(manager_user)
        a = client.get(_url(version), {'schedule': row.pk})
        b = client.get(_url(version), {
            'date': WED, 'shift_template': early.pk, 'employee': staff['1'].pk})
        assert a.data == b.data

    def test_smaller_but_still_present_violation_is_not_called_resolved(
            self, manager_user, version, staff, organization):
        full = _shift(organization, '全日', (8, 0), (17, 0))             # 8h
        rows = [_assign(version, staff['1'], full, MON + timedelta(days=offset))
                for offset in range(7)]                        # 56h, 7 days

        r = _client(manager_user).get(_url(version), {'schedule': rows[6].pk})

        resolved = {v['rule'] for v in r.data['replacing']['resolves']}
        assert 'max_weekly_hours' not in resolved             # 48h is still > 40h
        assert r.data['replacing']['remaining_count'] >= 1

    def test_employee_not_on_the_shift_is_400(self, manager_user, version, early, staff):
        r = _client(manager_user).get(_url(version), {
            'date': WED, 'shift_template': early.pk, 'employee': staff['1'].pk})
        assert r.status_code == 400
        assert 'employee' in r.data

    def test_cell_marked_as_leave_becomes_add_mode(
            self, manager_user, version, early, staff):
        row = _assign(version, staff['1'], early, WED, status='leave')

        r = _client(manager_user).get(_url(version), {'schedule': row.pk})

        assert r.status_code == 200, r.data
        assert r.data['mode'] == 'add'
        assert _codes(_by_code(r)['1'], 'blockers') == ['on_leave']
        assert r.data['coverage']['assigned'] == 0


class TestScopeAndCoverage:
    def test_branch_scope_by_default_and_opt_in_for_other_branches(
            self, manager_user, version, early, staff, organization, employee_role):
        other_branch = Branch.objects.create(organization=organization, name='二店', code='BR02')
        _employee(organization, other_branch, employee_role, '5')
        client = _client(manager_user)

        default = client.get(_url(version), {'date': WED, 'shift_template': early.pk})
        wide = client.get(_url(version), {
            'date': WED, 'shift_template': early.pk, 'include_other_branches': 'true'})

        assert default.data['scope'] == 'branch'
        assert default.data['version_branch'] == version.branch_id
        assert default.data['include_other_branches'] is False
        assert wide.data['version_branch'] == version.branch_id
        assert wide.data['include_other_branches'] is True
        assert '5' not in _by_code(default)
        assert wide.data['scope'] == 'organization'
        five = _by_code(wide)['5']
        assert five['same_branch'] is False
        assert five['employee']['branch_name'] == '二店'
        # own-branch people come first when otherwise equal
        assert wide.data['candidates'][-1]['employee']['employee_id'] == '5'

    def test_shift_in_another_signed_off_version_is_a_warning(
            self, manager_user, version, early, staff, organization, branch):
        other = ScheduleVersion.objects.create(
            organization=organization, branch=branch, version_label='支援班表',
            version_type='actual', period_start=MON, period_end=SUN2,
            status='approved', created_by=manager_user)
        _assign(other, staff['1'], early, WED)

        got = _by_code(_client(manager_user).get(
            _url(version), {'date': WED, 'shift_template': early.pk}))

        assert _codes(got['1'], 'warnings') == ['other_version_shift']
        assert '支援班表' in got['1']['warnings'][0]['message']

    def test_coverage_from_the_daily_shift_plan(self, manager_user, version, early, late, staff):
        ScheduleVersionShiftPlan.objects.create(
            schedule_version=version, date=WED, shift_template=early, min_staff=2, max_staff=3)
        _assign(version, staff['1'], early, WED)
        client = _client(manager_user)

        planned = client.get(_url(version), {'date': WED, 'shift_template': early.pk})
        unplanned = client.get(_url(version), {'date': WED, 'shift_template': late.pk})

        assert planned.data['coverage'] == {
            'planned': True, 'required_min': 2, 'required_max': 3,
            'assigned': 1, 'assigned_after': 2,
        }
        assert unplanned.data['coverage']['planned'] is False

    def test_version_without_a_plan_reports_planned_none(
            self, manager_user, version, early, staff):
        r = _client(manager_user).get(_url(version), {'date': WED, 'shift_template': early.pk})
        assert r.data['coverage']['planned'] is None


class TestValidationAndIsolation:
    def test_missing_or_bad_parameters(self, manager_user, version, early, staff):
        client = _client(manager_user)
        assert 'date' in client.get(_url(version), {'shift_template': early.pk}).data
        assert 'shift_template' in client.get(_url(version), {'date': WED}).data
        assert 'schedule' in client.get(_url(version), {'schedule': 'abc'}).data
        assert 'schedule' in client.get(_url(version), {'schedule': 999999}).data
        for query in ({'shift_template': early.pk}, {'date': WED}, {'schedule': 'abc'}):
            assert client.get(_url(version), query).status_code == 400

    def test_other_organizations_version_is_404(self, manager_user, early, staff):
        other_org = Organization.objects.create(name='別家', code='OTHER')
        foreign = ScheduleVersion.objects.create(
            organization=other_org, version_label='X', version_type='actual',
            period_start=MON, period_end=SUN2)
        r = _client(manager_user).get(_url(foreign), {'date': WED, 'shift_template': early.pk})
        assert r.status_code == 404

    def test_other_organizations_shift_or_employee_is_400(
            self, manager_user, version, early, staff, employee_role):
        other_org = Organization.objects.create(name='別家', code='OTHER')
        foreign_shift = _shift(other_org, '外班', (8, 0), (16, 0))
        foreign_emp = _employee(other_org, None, employee_role, '1')
        client = _client(manager_user)

        r1 = client.get(_url(version), {'date': WED, 'shift_template': foreign_shift.pk})
        r2 = client.get(_url(version), {
            'date': WED, 'shift_template': early.pk, 'employee': foreign_emp.pk})

        assert r1.status_code == 400 and 'shift_template' in r1.data
        assert r2.status_code == 400 and 'employee' in r2.data

    def test_employee_role_is_forbidden(self, employee_user, version, early):
        r = _client(employee_user).get(_url(version), {'date': WED, 'shift_template': early.pk})
        assert r.status_code == 403
