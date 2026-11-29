"""
Replacement candidates for one roster cell (PM 2026-11-29「換班推薦人選」).

Question answered: "this shift on this day needs someone (else) — who can take
it?" Used both to replace the employee currently on a shift (`replacing`) and
to fill an understaffed shift (no `replacing`).

How a candidate is judged:

  * The labour-law verdict comes from the compliance engine itself: every
    candidate gets an unsaved hypothetical row for (day, shift) and the whole
    version is re-checked once. Violations that appear (or get worse) for that
    employee are attributed to the assignment. A recommendation therefore
    cannot disagree with the check-compliance result the user sees afterwards.
  * Things the compliance engine does not know about are checked here:
    certifications, approved leave, blocked time slots, time overlap with the
    employee's other shifts, shifts in other signed-off versions.

Pure read: nothing is written and no AI quota is consumed.

Not covered: team constraints (they only exist as CP-SAT clauses) and
EmployeeAvailability.special_rules (free text).
"""
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional, Tuple

from apps.compliance.engine import (
    DEFAULT_RULES, WEEKDAY_ZH, Violation, _employee_name, violations_for_schedules,
)
from apps.employees.models import Employee, scheduling_prefs_for
from apps.employees.ordering import natural_key
from apps.shifts.models import ShiftEmployeePriority, ShiftTemplate

from .models import Schedule, ScheduleVersion, ScheduleVersionShiftPlan

INACTIVE_STATUSES = ('cancelled', 'leave')

# Properties of the cell itself — every candidate would trigger them, so they
# are reported once (`cell_notes`) and never count against a candidate.
CELL_LEVEL_RULES = {'min_break_minutes', 'holiday_scheduling', 'org_closed_day'}

STATUS_ORDER = {'recommended': 0, 'warning': 1, 'blocked': 2}


class ReplacementError(ValueError):
    """Bad input; `field` names the offending query parameter."""

    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field
        self.message = message


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def _hm(value: time) -> str:
    return value.strftime('%H:%M')


def _hours(value: Decimal) -> float:
    return float(value.quantize(Decimal('0.01')))


def _shift_hours(shift: ShiftTemplate) -> Decimal:
    return Decimal(str(round(shift.duration_hours, 2)))


def _interval(day: date, start: time, end: time) -> Tuple[datetime, datetime]:
    """Wall-clock interval of something starting on `day`; end ≤ start ⇒ next day."""
    begin = datetime.combine(day, start)
    finish = datetime.combine(day, end)
    if finish <= begin:
        finish += timedelta(days=1)
    return begin, finish


def _overlaps(a: Tuple[datetime, datetime], b: Tuple[datetime, datetime]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def _week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _violation_key(v: Violation) -> Tuple:
    """Identity of a violation *including its numbers*, so a violation that
    merely gets worse (more weekly hours) also counts as caused by the change."""
    return (v.rule, v.schedule_date, v.shift_template_id,
            repr(sorted(v.detail.items(), key=lambda kv: kv[0])))


def _same_window(a: Violation, b: Violation) -> bool:
    """Same rule over overlapping days — i.e. the same problem, possibly with
    different numbers or a different trigger cell."""
    if a.rule != b.rule:
        return False
    return bool(({a.schedule_date} | set(a.related_dates))
                & ({b.schedule_date} | set(b.related_dates)))


def _fmt(number: Any) -> str:
    """12.0 → '12', 9.75 → '9.75'."""
    try:
        value = float(number)
    except (TypeError, ValueError):
        return str(number)
    return str(int(value)) if value == int(value) else f'{value:g}'


def _md(iso_date: str) -> str:
    """'2026-11-04' → '11/04'."""
    return iso_date[5:7] + '/' + iso_date[8:10]


def violation_message(
    v: Violation,
    rest_day_work_ok: Optional[bool] = None,
    cell: Optional[Tuple[str, int]] = None,
) -> str:
    """One Chinese sentence a manager can read without knowing the rule code.

    `cell` = (iso date, shift id) of the shift being asked about. The engine
    pins a rest-interval violation on the *later* of the two shifts, so when
    the shift in question is the earlier one the sentence has to say "next
    shift", not "previous shift".
    """
    d = v.detail
    if v.rule == 'min_rest_hours':
        numbers = (f'只間隔 {_fmt(d.get("rest_hours"))} 小時，'
                   f'少於規定的 {_fmt(d.get("required_hours"))} 小時')
        if cell is not None and (v.schedule_date, v.shift_template_id) != cell:
            return f'與 {_md(v.schedule_date)} 的下一班{numbers}'
        previous = v.related_dates[0] if v.related_dates else v.schedule_date
        return f'與 {_md(previous)} 的前一班{numbers}'
    if v.rule == 'max_weekly_hours':
        return (f'{_md(d.get("week_start"))} 那週工時會到 {_fmt(d.get("total_hours"))} 小時，'
                f'超過上限 {_fmt(d.get("max_hours"))} 小時')
    if v.rule == 'max_consecutive_days':
        return (f'會連續上班 {d.get("consecutive_days")} 天，'
                f'超過上限 {d.get("max_days")} 天')
    if v.rule == 'max_daily_hours':
        return (f'{_md(v.schedule_date)} 當天工時會到 {_fmt(d.get("total_hours"))} 小時，'
                f'超過正常工時 {_fmt(d.get("max_hours"))} 小時（超過的部分算加班）')
    if v.rule == 'max_daily_total_hours':
        return (f'{_md(v.schedule_date)} 當天工時會到 {_fmt(d.get("total_hours"))} 小時，'
                f'超過含加班的一日上限 {_fmt(d.get("max_hours"))} 小時')
    if v.rule == 'max_monthly_overtime_hours':
        return (f'{d.get("month")} 加班會到 {_fmt(d.get("overtime_hours"))} 小時，'
                f'超過上限 {_fmt(d.get("max_overtime_hours"))} 小時')
    if v.rule == 'weekly_rest_days':
        if d.get('regular_day_off_worked'):
            return f'{_md(d.get("week_start"))} 那週會連上 7 天，沒有例假'
        consent = ('員工已同意休息日出勤' if rest_day_work_ok
                   else '員工尚未同意休息日出勤，要先徵得同意')
        return f'{_md(d.get("week_start"))} 那週會上到第 6 天（休息日，需給加班費）；{consent}'
    if v.rule == 'holiday_work_refused':
        return f'當天是{d.get("holiday_name")}，員工設定不可排國定假日'
    if v.rule == 'holiday_scheduling':
        return f'當天是{d.get("holiday_name")}，出勤工資應加倍（或補休）'
    if v.rule == 'org_closed_day':
        return f'當天（{d.get("weekday_label")}）是機構公休日'
    if v.rule == 'min_break_minutes':
        return (f'這個班連續工作超過 4 小時，休息只設 {d.get("break_minutes")} 分鐘，'
                f'少於 {d.get("required_break_minutes")} 分鐘')
    return v.rule_label


def _employee_brief(emp: Employee) -> Dict[str, Any]:
    return {
        'id': emp.pk,
        'employee_id': emp.employee_id,
        'name': _employee_name(emp),
        'position': emp.position,
        'branch': emp.branch_id,
        'branch_name': emp.branch.name if emp.branch_id else None,
        'contract_type': emp.contract_type,
        'pay_type': emp.pay_type,
    }


def _blocked_slot_hit(emp: Employee, day: date, shift_iv: Tuple[datetime, datetime]) -> Optional[str]:
    """Label of the first blocked time slot the shift runs into, else None."""
    try:
        avail = emp.availability
    except Exception:  # RelatedObjectDoesNotExist — no availability configured
        return None
    if avail.effective_from and day < avail.effective_from:
        return None
    if avail.effective_to and day > avail.effective_to:
        return None
    # A night shift's tail lands on the next weekday, so test both days.
    for anchor in (day, day + timedelta(days=1)):
        for slot in avail.time_slots.all():
            if slot.slot_type != 'blocked':
                continue
            if slot.day_of_week is not None and slot.day_of_week != anchor.weekday():
                continue
            if _overlaps(shift_iv, _interval(anchor, slot.start_time, slot.end_time)):
                span = f'{_hm(slot.start_time)}–{_hm(slot.end_time)}'
                weekday = WEEKDAY_ZH[anchor.weekday()] if slot.day_of_week is not None else '每天'
                return f'{weekday} {span}' + (f'（{slot.label}）' if slot.label else '')
    return None


def _preferred_slot_hit(emp: Employee, day: date, shift_iv: Tuple[datetime, datetime]) -> bool:
    try:
        avail = emp.availability
    except Exception:
        return False
    for slot in avail.time_slots.all():
        if slot.slot_type != 'preferred':
            continue
        if slot.day_of_week is not None and slot.day_of_week != day.weekday():
            continue
        if _overlaps(shift_iv, _interval(day, slot.start_time, slot.end_time)):
            return True
    return False


def _leave_blocks(employee_ids: List[int], day: date, shift_iv, version: ScheduleVersion) -> Dict[int, str]:
    """{employee_pk: reason} for approved leave that covers the shift."""
    from apps.leaves.models import LeaveRequest

    out: Dict[int, str] = {}
    # A night shift runs into the next day, so leave on either day matters.
    last_day = shift_iv[1].date()
    leaves = LeaveRequest.objects.filter(
        employee_id__in=employee_ids, status='approved',
        start_date__lte=last_day, end_date__gte=day,
    )
    for leave in leaves:
        label = leave.get_leave_type_display()
        if leave.request_unit == 'time_range':
            if not (leave.start_time and leave.end_time):
                continue
            if _overlaps(shift_iv, _interval(leave.start_date, leave.start_time, leave.end_time)):
                out.setdefault(
                    leave.employee_id,
                    f'{leave.start_date} {_hm(leave.start_time)}–{_hm(leave.end_time)} 請{label}（已核准）',
                )
        elif leave.start_date <= day <= leave.end_date:
            out.setdefault(leave.employee_id, f'當天請{label}（已核准）')
    # Rows already flipped to status='leave' in this version (leave registered
    # on the roster itself).
    for emp_pk in Schedule.objects.filter(
        schedule_version=version, schedule_date=day, status='leave',
        employee_id__in=employee_ids,
    ).values_list('employee_id', flat=True):
        out.setdefault(emp_pk, '當天在這張班表上已標記請假')
    return out


def _other_version_hits(employee_ids: List[int], day: date, shift_iv, version: ScheduleVersion) -> Dict[int, str]:
    """Shifts the candidate already holds at the same time in *other* signed-off
    rosters of the same kind (e.g. another branch's approved roster)."""
    rows = (
        Schedule.objects
        .filter(
            employee_id__in=employee_ids,
            schedule_date__in=(day - timedelta(days=1), day, day + timedelta(days=1)),
            schedule_version__organization_id=version.organization_id,
            schedule_version__version_type=version.version_type,
            schedule_version__status__in=('published', 'approved'),
        )
        .exclude(schedule_version=version)
        .exclude(status__in=INACTIVE_STATUSES)
        .select_related('shift_template', 'schedule_version')
    )
    out: Dict[int, str] = {}
    for row in rows:
        st = row.shift_template
        if _overlaps(shift_iv, _interval(row.schedule_date, st.start_time, st.end_time)):
            out.setdefault(
                row.employee_id,
                f'在班表「{row.schedule_version.version_label}」同時段已有 {st.name}'
                f'（{_hm(st.start_time)}–{_hm(st.end_time)}）',
            )
    return out


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------

def replacement_candidates(
    version: ScheduleVersion,
    day: date,
    shift: ShiftTemplate,
    replacing: Optional[Employee] = None,
    include_other_branches: bool = False,
    rules: Optional[Dict[str, Any]] = None,
    soft_rule_types: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    """Rank the employees who could take `shift` on `day` in `version`.

    `replacing` — the employee currently on that shift who is being swapped
    out; their row is removed in the simulation and the violations that would
    disappear are reported back. Omit it to look for an *additional* person.
    """
    if shift.organization_id != version.organization_id:
        raise ReplacementError('shift_template', '班別不屬於這張班表的機構。')
    if replacing is not None and replacing.organization_id != version.organization_id:
        raise ReplacementError('employee', '員工不屬於這張班表的機構。')

    rules = dict(DEFAULT_RULES, **(rules or {}))
    soft = list(soft_rule_types or [])
    shift_iv = _interval(day, shift.start_time, shift.end_time)
    shift_hours = _shift_hours(shift)
    week = _week_start(day)
    cell = (day.isoformat(), shift.pk)

    # --- rows of this version --------------------------------------------
    rows: List[Schedule] = list(
        Schedule.objects
        .filter(schedule_version=version)
        .exclude(status__in=INACTIVE_STATUSES)
        .select_related('employee', 'employee__user', 'shift_template')
    )
    on_cell = [r for r in rows if r.schedule_date == day and r.shift_template_id == shift.pk]
    replaced_row = None
    if replacing is not None:
        replaced_row = next((r for r in on_cell if r.employee_id == replacing.pk), None)
        if replaced_row is None:
            raise ReplacementError('employee', '這位員工當天沒有排這個班。')

    rows_by_emp: Dict[int, List[Schedule]] = {}
    for r in rows:
        rows_by_emp.setdefault(r.employee_id, []).append(r)

    # --- candidate pool ----------------------------------------------------
    pool = (
        Employee.objects
        .filter(organization_id=version.organization_id, is_active=True)
        .select_related('user', 'branch', 'availability')
        .prefetch_related('certifications', 'availability__time_slots')
    )
    if version.branch_id and not include_other_branches:
        pool = pool.filter(branch_id=version.branch_id)
    if replacing is not None:
        pool = pool.exclude(pk=replacing.pk)
    candidates: List[Employee] = list(pool)
    candidate_ids = [e.pk for e in candidates]
    already_on_cell = {r.employee_id for r in on_cell}

    # --- one engine pass before, one after ---------------------------------
    period_start = min(version.period_start, day)
    period_end = max(version.period_end, day)
    before = violations_for_schedules(
        rows, version, rules, soft_rule_types=soft,
        period_start=period_start, period_end=period_end,
    )
    hypothetical = [
        Schedule(
            schedule_version=version, employee=emp, shift_template=shift,
            schedule_date=day, expected_hours=shift_hours, status='assigned',
        )
        for emp in candidates if emp.pk not in already_on_cell
    ]
    after = violations_for_schedules(
        [r for r in rows if r is not replaced_row] + hypothetical,
        version, rules, soft_rule_types=soft,
        period_start=period_start, period_end=period_end,
    )
    before_keys: Dict[int, set] = {}
    for v in before:
        before_keys.setdefault(v.employee_pk, set()).add(_violation_key(v))
    after_by_emp: Dict[int, List[Violation]] = {}
    for v in after:
        after_by_emp.setdefault(v.employee_pk, []).append(v)

    # --- facts the engine does not know ------------------------------------
    leave_block = _leave_blocks(candidate_ids, day, shift_iv, version)
    other_version = _other_version_hits(candidate_ids, day, shift_iv, version)
    required_certs = list(shift.required_certifications.all())
    priority_rank = dict(
        ShiftEmployeePriority.objects
        .filter(shift_template=shift, employee_id__in=candidate_ids)
        .values_list('employee_id', 'priority_rank')
    )
    from apps.compliance.tw_holidays import holiday_names
    holiday_name = holiday_names(version.organization, day, day).get(day)

    cell_notes: Dict[str, Dict[str, str]] = {}
    results: List[Dict[str, Any]] = []

    for emp in candidates:
        prefs = scheduling_prefs_for(emp)
        own_rows = rows_by_emp.get(emp.pk, [])
        blockers: List[Dict[str, str]] = []
        warnings: List[Dict[str, str]] = []
        reasons: List[str] = []

        # 1. already there / time clash with their own shifts
        if emp.pk in already_on_cell:
            blockers.append({'code': 'already_on_shift', 'message': '當天已經排在這個班'})
        else:
            for r in own_rows:
                if abs((r.schedule_date - day).days) > 1:
                    continue
                st = r.shift_template
                if _overlaps(shift_iv, _interval(r.schedule_date, st.start_time, st.end_time)):
                    blockers.append({
                        'code': 'time_overlap',
                        'message': f'與 {r.schedule_date.strftime("%m/%d")} 的 {st.name}'
                                   f'（{_hm(st.start_time)}–{_hm(st.end_time)}）時間重疊',
                    })
                    break

        # 2. certifications
        held = {c.pk for c in emp.certifications.all()}
        missing = [c.name for c in required_certs if c.pk not in held]
        if missing:
            blockers.append({
                'code': 'missing_certification',
                'message': '缺少這個班要求的證照：' + '、'.join(missing),
            })
        elif required_certs:
            reasons.append('具備這個班要求的證照')

        # 3. leave / blocked time slot
        if emp.pk in leave_block:
            blockers.append({'code': 'on_leave', 'message': leave_block[emp.pk]})
        slot = _blocked_slot_hit(emp, day, shift_iv)
        if slot:
            blockers.append({'code': 'blocked_time_slot', 'message': f'員工設定不可排班的時段：{slot}'})

        # 4. labour law — whatever the engine newly reports for this employee
        new_violations: List[Violation] = []
        if emp.pk not in already_on_cell:
            seen = before_keys.get(emp.pk, set())
            for v in after_by_emp.get(emp.pk, []):
                if v.rule in CELL_LEVEL_RULES:
                    if v.schedule_date == day.isoformat() and v.shift_template_id == shift.pk:
                        cell_notes.setdefault(v.rule, {
                            'code': v.rule, 'severity': v.severity,
                            'message': violation_message(v),
                        })
                    continue
                if _violation_key(v) in seen:
                    continue
                new_violations.append(v)
                entry = {
                    'code': v.rule,
                    'message': violation_message(v, prefs['rest_day_work_ok'], cell),
                }
                (blockers if v.severity == 'hard' else warnings).append(entry)

        # 5. softer signals
        if emp.pk in other_version:
            warnings.append({'code': 'other_version_shift', 'message': other_version[emp.pk]})
        if holiday_name and prefs['holiday_work'] == 'avoid':
            warnings.append({
                'code': 'holiday_avoid',
                'message': f'當天是{holiday_name}，員工設定國定假日「不優先」排班',
            })

        week_before = sum(
            (r.expected_hours for r in own_rows if _week_start(r.schedule_date) == week),
            Decimal('0'),
        )
        week_after = week_before if emp.pk in already_on_cell else week_before + shift_hours
        agreed = emp.agreed_hours_per_week
        if week_after > agreed and not any(b['code'] == 'max_weekly_hours' for b in blockers):
            warnings.append({
                'code': 'over_agreed_hours',
                'message': f'那週排班會到 {_fmt(week_after)} 小時，'
                           f'超過約定的每週 {_fmt(agreed)} 小時',
            })

        # 6. score — only orders people inside the same status tier
        score = 100
        shortfall = agreed - week_before
        if shortfall > 0:
            score += int(min(shortfall, shift_hours) * 2)
            if week_after <= agreed:
                reasons.append(f'那週目前 {_fmt(week_before)} 小時，'
                               f'排進去後 {_fmt(week_after)}／{_fmt(agreed)} 小時')
        same_branch = (not version.branch_id) or emp.branch_id == version.branch_id
        if same_branch:
            score += 8
        if _preferred_slot_hit(emp, day, shift_iv):
            score += 6
            reasons.append('這個時段是員工設定的優先時段')
        if emp.pk in priority_rank:
            score += max(0, 6 - int(priority_rank[emp.pk]))
            reasons.append(f'這個班別的第 {priority_rank[emp.pk]} 順位')
        if holiday_name and prefs['holiday_work'] == 'prefer':
            score += 4
            reasons.append('員工偏好排國定假日的班')
        same_day = [r for r in own_rows if r.schedule_date == day]
        if not same_day and not blockers:
            reasons.append('當天沒有其他班')
        score -= 10 * len(warnings)

        status = 'blocked' if blockers else ('warning' if warnings else 'recommended')
        results.append({
            'employee': _employee_brief(emp),
            'status': status,
            # False only when picking this person cannot be saved at all (they
            # already hold this exact shift — the roster's uniqueness rule).
            # Every other blocker is advice the manager may override.
            'assignable': emp.pk not in already_on_cell,
            'score': score,
            'same_branch': same_branch,
            'blockers': blockers,
            'warnings': warnings,
            'reasons': reasons if status != 'blocked' else [],
            'new_violations': [v.to_dict() for v in new_violations],
            'week_hours_before': _hours(week_before),
            'week_hours_after': _hours(week_after),
            'agreed_hours_per_week': _hours(agreed),
            'same_day_shifts': [
                {
                    'shift_template_id': r.shift_template_id,
                    'name': r.shift_template.name,
                    'start_time': _hm(r.shift_template.start_time),
                    'end_time': _hm(r.shift_template.end_time),
                }
                for r in sorted(same_day, key=lambda r: r.shift_template.start_time)
            ],
        })

    results.sort(key=lambda c: (
        STATUS_ORDER[c['status']], -c['score'],
        natural_key(c['employee']['employee_id']), c['employee']['id'],
    ))

    # --- the employee being swapped out -------------------------------------
    replacing_payload = None
    if replacing is not None:
        mine = [v for v in before if v.employee_pk == replacing.pk
                and v.rule not in CELL_LEVEL_RULES]
        left = [v for v in after_by_emp.get(replacing.pk, [])
                if v.rule not in CELL_LEVEL_RULES]
        # Resolved = the problem is gone, not merely smaller (48h → 44h in a
        # 40h week is still a violation of the same week).
        resolves = [v for v in mine if not any(_same_window(v, w) for w in left)]
        replacing_payload = {
            'employee': _employee_brief(
                Employee.objects.select_related('user', 'branch').get(pk=replacing.pk)),
            'schedule_id': replaced_row.pk,
            'resolves': [dict(v.to_dict(), message=violation_message(v, cell=cell))
                         for v in resolves],
            'remaining_count': len(left),
        }

    # --- staffing of the cell ------------------------------------------------
    plan_row = ScheduleVersionShiftPlan.objects.filter(
        schedule_version=version, date=day, shift_template=shift,
    ).first()
    has_plan = ScheduleVersionShiftPlan.objects.filter(schedule_version=version).exists()
    assigned = len(on_cell)
    coverage = {
        # None = this roster has no daily shift plan at all (legacy version)
        'planned': (plan_row is not None) if has_plan else None,
        'required_min': plan_row.min_staff if plan_row else None,
        'required_max': plan_row.max_staff if plan_row else None,
        'assigned': assigned,
        'assigned_after': assigned if replacing is not None else assigned + 1,
    }

    counts = {key: 0 for key in STATUS_ORDER}
    for c in results:
        counts[c['status']] += 1

    return {
        'schedule_version_id': version.pk,
        'version_status': version.status,
        'date': day.isoformat(),
        'weekday': day.weekday(),
        'mode': 'replace' if replacing is not None else 'add',
        'scope': ('branch' if version.branch_id and not include_other_branches
                  else 'organization'),
        # The roster's own branch (None = roster covers the whole organization)
        # and whether this answer was widened beyond it — lets a client keep a
        # two-way "also show other branches" toggle.
        'version_branch': version.branch_id,
        'include_other_branches': bool(version.branch_id and include_other_branches),
        'shift': {
            'id': shift.pk,
            'name': shift.name,
            'start_time': _hm(shift.start_time),
            'end_time': _hm(shift.end_time),
            'hours': _hours(shift_hours),
            'required_certifications': [{'id': c.pk, 'name': c.name} for c in required_certs],
        },
        'replacing': replacing_payload,
        'coverage': coverage,
        'cell_notes': list(cell_notes.values()),
        'summary': dict(counts, total=len(results)),
        'candidates': results,
    }
