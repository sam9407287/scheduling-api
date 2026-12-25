"""
Email 身分：一個 Email 一個帳號，而且「驗證過的人優先」（2026-12-25，計畫的步驟 D）。

修正前：
- 管理者在員工表單（或帳號管理）填了別人的 Email，那個人之後用 Google 登入會被自動綁進
  管理者建的帳號——變成該機構的員工，而且無法改用 Email 註冊。
- 「一個 Email 一個帳號」只靠各入口自己檢查，資料庫沒有約束。

規則在 apps/accounts/identity.py；計畫在 docs/FRONTEND_TODO_2026-12-25_EMPLOYEE_ACCOUNT.md §7.2。
"""
import importlib
import io
from datetime import date

import pytest
from django.core import mail
from django.core.management import call_command
from django.db import IntegrityError, transaction
from rest_framework import status
from rest_framework.test import APIClient

from apps.accounts import identity
from apps.accounts.authentication import FirebaseAuthentication
from apps.accounts.models import User
from apps.employees.models import Employee

pytestmark = pytest.mark.django_db

VICTIM = 'victim@gmail.com'
EMPLOYEES = '/api/employees/employees/'
SEND = '/api/auth/register/send-code/'
REGISTER = '/api/auth/register/'
LOGIN = '/api/auth/login/'


def _google_login(monkeypatch, email=VICTIM, uid='google-victim'):
    monkeypatch.setattr('apps.accounts.authentication.get_firebase_app', lambda: None)
    monkeypatch.setattr(
        'apps.accounts.authentication.auth.verify_id_token',
        lambda token: {'uid': uid, 'email': email, 'email_verified': True, 'name': '林 本人'},
    )

    class Request:
        META = {'HTTP_AUTHORIZATION': 'Bearer faketoken'}

    user, _ = FirebaseAuthentication().authenticate(Request())
    return user


def _employee_with_email(branch, email=VICTIM, **user_fields):
    """管理者在員工表單填了某個 Email 建出來的員工（沒有人驗證過那個 Email）。"""
    fields = {'username': 'emp-squatter', 'email': email, 'password': 'oldpass123',
              'organization': branch.organization, 'branch': branch}
    fields.update(user_fields)
    user = User.objects.create_user(**fields)
    return Employee.objects.create(
        user=user, employee_id='S1', organization=branch.organization, branch=branch,
        position='照服員', hire_date=date(2024, 1, 1),
    )


def _register(client, email=VICTIM):
    assert client.post(SEND, {'email': email}, format='json').status_code == 200
    import re
    code = re.search(r'\b(\d{6})\b', mail.outbox[-1].body).group(1)
    return client.post(REGISTER, {'email': email, 'code': code,
                                  'password': 'Str0ng-Pass-2026'}, format='json')


class TestOneEmailOneAccount:
    def test_database_rejects_a_second_holder_whatever_the_case(self):
        User.objects.create_user(username='first', email='Same@Example.com', password='x')

        with pytest.raises(IntegrityError), transaction.atomic():
            User.objects.create_user(username='second', email='same@example.COM', password='x')

    def test_blank_emails_do_not_collide(self):
        User.objects.create_user(username='first', email='', password='x')
        User.objects.create_user(username='second', email='', password='x')

        assert User.objects.filter(email='').count() == 2


class TestGoogleLoginOnlyBindsVerifiedAccounts:
    def test_email_typed_by_a_manager_does_not_capture_its_owner(
            self, monkeypatch, manager_api_client, branch, employee_role):
        """整條路：管理者用員工表單填了別人的 Gmail → 本人用 Google 登入。"""
        created = manager_api_client.post(EMPLOYEES, {
            'user': {'first_name': '俊彥', 'last_name': '黃', 'email': VICTIM},
            'employee_id': '1', 'position': '洗車員', 'contract_type': 'full_time',
            'pay_type': 'hourly', 'agreed_hours_per_week': 40, 'hire_date': '2008-01-01',
            'branch': branch.pk,
        }, format='json')
        assert created.status_code == status.HTTP_201_CREATED, created.data
        squatter = Employee.objects.get(employee_id='1').user
        assert squatter.email_verified is False

        owner = _google_login(monkeypatch)

        squatter.refresh_from_db()
        assert owner.pk != squatter.pk
        assert owner.organization is None and owner.role.name == 'manager'   # 自己的新帳號
        assert owner.email == VICTIM and owner.email_verified is True
        assert squatter.firebase_uid is None                                 # 沒有被綁
        assert squatter.email == ''                                          # 讓出 Email
        assert squatter.organization_id == branch.organization_id            # 其他都不動
        assert Employee.objects.filter(user=squatter).exists()

    def test_account_keeps_working_after_giving_up_the_email(self, monkeypatch, branch):
        employee = _employee_with_email(branch)

        _google_login(monkeypatch)

        employee.user.refresh_from_db()
        assert employee.user.username == 'emp-squatter'
        assert employee.user.check_password('oldpass123')
        by_username = APIClient().post(
            LOGIN, {'username': 'emp-squatter', 'password': 'oldpass123'}, format='json')
        assert by_username.status_code == status.HTTP_200_OK

    def test_verified_unbound_account_is_bound(self, monkeypatch, organization):
        registered = User.objects.create_user(
            username=VICTIM, email=VICTIM, password='x',
            organization=organization, email_verified=True)

        user = _google_login(monkeypatch)

        assert user.pk == registered.pk
        assert user.firebase_uid == 'google-victim'
        assert user.organization_id == organization.pk

    def test_new_google_account_is_verified(self, monkeypatch):
        user = _google_login(monkeypatch)

        assert user.email == VICTIM and user.email_verified is True

    def test_email_already_bound_to_another_google_identity(self, monkeypatch):
        first = _google_login(monkeypatch, uid='google-one')

        second = _google_login(monkeypatch, uid='google-two')

        first.refresh_from_db()
        assert second.pk != first.pk
        assert first.email == VICTIM and first.firebase_uid == 'google-one'   # 原主人不受影響
        assert second.email == '' and second.email_verified is False          # 一個 Email 一個帳號

    def test_second_login_returns_the_same_account(self, monkeypatch, branch):
        _employee_with_email(branch)

        first = _google_login(monkeypatch)
        again = _google_login(monkeypatch)

        assert first.pk == again.pk
        assert User.objects.filter(email__iexact=VICTIM).count() == 1


class TestRegistrationIsNotBlockedByUnverifiedHolders:
    def test_owner_can_register_and_the_squatter_gives_up_the_email(self, branch):
        employee = _employee_with_email(branch)

        resp = _register(APIClient())

        assert resp.status_code == status.HTTP_201_CREATED, resp.content
        owner = User.objects.get(email=VICTIM)
        employee.user.refresh_from_db()
        assert owner.pk != employee.user.pk
        assert owner.username == VICTIM and owner.email_verified is True
        assert owner.organization is None
        assert employee.user.email == ''
        assert employee.user.check_password('oldpass123')

    def test_wrong_code_leaves_the_squatter_untouched(self, branch):
        employee = _employee_with_email(branch)
        client = APIClient()
        assert client.post(SEND, {'email': VICTIM}, format='json').status_code == 200

        resp = client.post(REGISTER, {'email': VICTIM, 'code': '000000',
                                      'password': 'Str0ng-Pass-2026'}, format='json')

        employee.user.refresh_from_db()
        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert employee.user.email == VICTIM

    def test_verified_holder_still_blocks_registration(self):
        User.objects.create_user(username=VICTIM, email=VICTIM, password='x', email_verified=True)

        resp = APIClient().post(SEND, {'email': VICTIM}, format='json')

        assert resp.status_code == status.HTTP_409_CONFLICT
        assert resp.json()['code'] == 'email_already_registered'

    def test_registered_account_can_then_use_google(self, monkeypatch):
        assert _register(APIClient()).status_code == status.HTTP_201_CREATED

        user = _google_login(monkeypatch)

        assert user.username == VICTIM and user.firebase_uid == 'google-victim'
        assert User.objects.count() == 1


class TestUnverifiedEditsDropVerification:
    @pytest.fixture
    def verified_employee(self, branch):
        return _employee_with_email(branch, email='own@example.com', email_verified=True)

    def test_employee_form_changing_the_email(self, manager_api_client, verified_employee):
        resp = manager_api_client.patch(
            f'{EMPLOYEES}{verified_employee.pk}/', {'user': {'email': VICTIM}}, format='json')

        verified_employee.user.refresh_from_db()
        assert resp.status_code == status.HTTP_200_OK, resp.data
        assert verified_employee.user.email == VICTIM
        assert verified_employee.user.email_verified is False

    def test_employee_form_resending_the_same_email(self, manager_api_client, verified_employee):
        resp = manager_api_client.patch(f'{EMPLOYEES}{verified_employee.pk}/', {
            'user': {'email': 'Own@Example.com', 'first_name': '大明'}}, format='json')

        verified_employee.user.refresh_from_db()
        assert resp.status_code == status.HTTP_200_OK, resp.data
        assert verified_employee.user.email_verified is True

    def test_employee_form_not_touching_the_email(self, manager_api_client, verified_employee):
        manager_api_client.patch(
            f'{EMPLOYEES}{verified_employee.pk}/', {'user': {'first_name': '大明'}}, format='json')

        verified_employee.user.refresh_from_db()
        assert verified_employee.user.email_verified is True

    def test_manager_changing_an_accounts_email(
            self, monkeypatch, manager_api_client, verified_employee):
        """`/api/auth/users/`：把機構內帳號的 Email 改成別人的信箱，也抓不到那個人。"""
        target = verified_employee.user

        resp = manager_api_client.patch(
            f'/api/auth/users/{target.pk}/', {'email': VICTIM}, format='json')
        owner = _google_login(monkeypatch)

        target.refresh_from_db()
        assert resp.status_code == status.HTTP_200_OK, resp.data
        assert owner.pk != target.pk
        assert target.firebase_uid is None and target.email == ''

    def test_email_verified_cannot_be_set_through_the_api(self, manager_api_client, branch):
        employee = _employee_with_email(branch)

        manager_api_client.patch(
            f'/api/auth/users/{employee.user.pk}/', {'email_verified': True}, format='json')
        manager_api_client.patch(f'{EMPLOYEES}{employee.pk}/', {
            'user': {'email_verified': True, 'first_name': '大明'}}, format='json')

        employee.user.refresh_from_db()
        assert employee.user.email_verified is False


class TestUsernamesCannotBeSomeonesEmail:
    """註冊的帳號就是 Email；別人把帳號取成某個 Email，那個信箱的主人會無法註冊。"""

    PAYLOAD = {
        'employee_id': 'U1', 'position': '照服員', 'contract_type': 'full_time',
        'pay_type': 'hourly', 'agreed_hours_per_week': 40, 'hire_date': '2020-01-01',
    }

    def test_employee_form_rejects_an_email_as_username(self, manager_api_client, branch, employee_role):
        resp = manager_api_client.post(EMPLOYEES, {
            **self.PAYLOAD, 'branch': branch.pk,
            'user': {'username': VICTIM, 'password': 'pass12345', 'first_name': '大明'},
        }, format='json')

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert 'email address' in str(resp.data['user']['username'])
        assert not User.objects.filter(username=VICTIM).exists()

    def test_owner_can_still_register_after_the_attempt(self, manager_api_client, branch, employee_role):
        manager_api_client.post(EMPLOYEES, {
            **self.PAYLOAD, 'branch': branch.pk,
            'user': {'username': VICTIM, 'password': 'pass12345', 'email': VICTIM},
        }, format='json')

        assert _register(APIClient()).status_code == status.HTTP_201_CREATED

    def test_renaming_an_employee_to_an_email_is_rejected(self, manager_api_client, branch):
        employee = _employee_with_email(branch, email='')

        resp = manager_api_client.patch(
            f'{EMPLOYEES}{employee.pk}/', {'user': {'username': VICTIM}}, format='json')

        employee.user.refresh_from_db()
        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert employee.user.username == 'emp-squatter'

    def test_user_management_rejects_it_too(self, manager_api_client, branch):
        employee = _employee_with_email(branch, email='')

        resp = manager_api_client.patch(
            f'/api/auth/users/{employee.user.pk}/', {'username': VICTIM}, format='json')

        employee.user.refresh_from_db()
        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert employee.user.username == 'emp-squatter'

    def test_legacy_email_username_can_still_save_other_fields(self, manager_api_client, branch):
        employee = _employee_with_email(branch, email='', username='old@example.com')

        via_form = manager_api_client.patch(f'{EMPLOYEES}{employee.pk}/', {
            'user': {'username': 'old@example.com', 'first_name': '大明'}}, format='json')
        via_users = manager_api_client.patch(
            f'/api/auth/users/{employee.user.pk}/',
            {'username': 'old@example.com', 'last_name': '王'}, format='json')

        employee.user.refresh_from_db()
        assert via_form.status_code == status.HTTP_200_OK, via_form.data
        assert via_users.status_code == status.HTTP_200_OK, via_users.data
        assert (employee.user.first_name, employee.user.last_name) == ('大明', '王')


class TestIdentityHelpers:
    def test_release_only_touches_unverified_holders(self):
        verified = User.objects.create_user(
            username='owner', email=VICTIM, password='x', email_verified=True)

        assert identity.release_unverified_email(VICTIM) == 0
        verified.refresh_from_db()
        assert verified.email == VICTIM

    def test_blank_email_is_never_a_holder(self):
        User.objects.create_user(username='nobody', email='', password='x')

        assert identity.email_holder('') is None
        assert identity.release_unverified_email('') == 0


class TestDeployChecks:
    """Migration 0004 的回填規則、0005 的重複檢查，以及部署前的唯讀報告。"""

    backfill = importlib.import_module('apps.accounts.migrations.0004_user_email_verified')
    unique = importlib.import_module('apps.accounts.migrations.0005_user_unique_email')

    @pytest.mark.parametrize('username, email, firebase_uid, is_superuser, role, expected', [
        ('g-uid-1', 'a@x.com', 'g-uid-1', False, 'manager', True),    # 已綁 Google
        ('a@x.com', 'A@x.com', None, False, 'manager', True),         # Email 自助註冊
        ('admin', 'boss@x.com', None, True, 'admin', True),           # superuser
        ('a@x.com', 'a@x.com', None, False, 'employee', False),       # 員工表單把帳號打成 Email
        ('manager01', 'm@x.com', None, False, 'manager', False),      # 預建帳號：要人工確認
        ('pmtest01', 'p@x.com', None, False, 'employee', False),      # 員工表單
        ('g-uid-2', '', 'g-uid-2', False, 'manager', False),          # 沒有 Email
    ])
    def test_backfill_rule(self, username, email, firebase_uid, is_superuser, role, expected):
        from types import SimpleNamespace
        user = SimpleNamespace(username=username, email=email,
                               firebase_uid=firebase_uid, is_superuser=is_superuser)

        assert self.backfill.is_verified_by_history(user, role) is expected

    def _users(self, rows):
        class Query:
            def exclude(self, **kwargs):
                return self

            def values_list(self, *fields):
                return rows

        class FakeUser:
            objects = Query()

        return FakeUser

    def test_duplicates_are_grouped_case_insensitively(self):
        fake = self._users([(1, 'a', 'Dup@x.com'), (2, 'b', 'dup@X.com'), (3, 'c', 'solo@x.com')])

        assert self.unique.duplicate_emails(fake) == {'dup@x.com': [(1, 'a'), (2, 'b')]}

    def test_migration_skips_the_index_over_duplicates_instead_of_failing(self, capsys):
        """正式環境開機時先 migrate 再起服務：migration 失敗＝服務起不來，所以只警告、不建索引。"""
        fake = self._users([(1, 'a', 'dup@x.com'), (2, 'b', 'dup@x.com')])

        class Apps:
            def get_model(self, app, name):
                return fake

        class Editor:
            added = []

            def add_constraint(self, model, constraint):
                self.added.append(constraint.name)

        editor = Editor()
        self.unique.add_constraint_unless_duplicates(Apps(), editor)

        assert editor.added == []
        warning = capsys.readouterr().err
        assert 'dup@x.com: a (id=1), b (id=2)' in warning
        assert 'ensure_email_unique' in warning

    def test_migration_creates_the_index_when_data_is_clean(self):
        fake = self._users([(1, 'a', 'one@x.com'), (2, 'b', 'two@x.com')])

        class Apps:
            def get_model(self, app, name):
                return fake

        class Editor:
            added = []

            def add_constraint(self, model, constraint):
                self.added.append(constraint.name)

        editor = Editor()
        self.unique.add_constraint_unless_duplicates(Apps(), editor)

        assert editor.added == ['uniq_user_email_ci']

    def test_report_lists_accounts_needing_a_manual_look(self, manager_user, employee_user):
        User.objects.create_user(username='someone@else.com', email='', password='x')
        out = io.StringIO()

        call_command('email_identity_report', stdout=out)

        text = out.getvalue()
        assert '1. 重複的 Email：0 組' in text
        assert 'manager (id=' in text and 'manager@example.com' in text    # 預建的管理者
        assert 'employee1 (id=' not in text.split('3. ')[0].split('2. ')[1]  # 員工不列在第 2 項
        assert 'someone@else.com (id=' in text.split('3. ')[1]              # 帳號長得像 Email


@pytest.mark.django_db(transaction=True)
class TestEnsureEmailUnique:
    """migration 0005 當時因為有重複而沒建索引 → 清掉重複後用指令補上。"""

    @pytest.fixture(autouse=True)
    def restore_index(self):
        """這裡的測試會真的把索引拿掉；結束時補回去，免得影響同一輪後面的測試。"""
        yield
        from apps.accounts.management.commands.ensure_email_unique import email_index_exists
        if not email_index_exists():
            User.objects.all().delete()
            call_command('ensure_email_unique', stdout=io.StringIO())

    def _drop_index(self):
        from django.db import connection
        with connection.cursor() as cursor:
            cursor.execute('DROP INDEX uniq_user_email_ci')

    def test_noop_when_the_index_is_there(self):
        out = io.StringIO()

        call_command('ensure_email_unique', stdout=out)

        assert '已經存在' in out.getvalue()

    def test_refuses_while_duplicates_remain_then_creates_it(self):
        from django.core.management.base import CommandError
        from apps.accounts.management.commands.ensure_email_unique import email_index_exists
        self._drop_index()
        User.objects.create_user(username='first', email='dup@example.com', password='x')
        second = User.objects.create_user(username='second', email='DUP@example.com', password='x')

        with pytest.raises(CommandError, match='first'):
            call_command('ensure_email_unique')
        assert not email_index_exists()
        with pytest.raises(SystemExit):                      # 報告也會提醒索引不在
            call_command('email_identity_report', stdout=io.StringIO())

        second.email = ''
        second.save()
        call_command('ensure_email_unique', stdout=io.StringIO())

        assert email_index_exists()
        with pytest.raises(IntegrityError):
            User.objects.create_user(username='third', email='dup@EXAMPLE.com', password='x')

    def test_verified_holder_wins_while_duplicates_exist(self, monkeypatch):
        """索引還沒補上的期間：Google 登入只綁驗證過的那個帳號。"""
        self._drop_index()
        squatter = User.objects.create_user(username='aaa-squatter', email=VICTIM, password='x')
        owner = User.objects.create_user(
            username='zzz-owner', email=VICTIM, password='x', email_verified=True)

        user = _google_login(monkeypatch)

        squatter.refresh_from_db()
        assert user.pk == owner.pk
        assert squatter.firebase_uid is None
