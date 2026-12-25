"""
新增／編輯員工時，登入帳號、密碼、Email 都是選填（2026-12-25）。

起因：PM 在「PM Test」機構新增員工，帳號填 `1`，被別的機構已用掉的 `1` 擋下。
員工目前不登入系統，不該要管理者替他想一組全系統唯一的帳號、密碼和 Email。

同一次也把「自己改自己的 Email／帳號」關掉：Email 是登入識別，Google 登入會用它
自動綁定既有帳號，原本 `update_profile` 不檢查重複也不驗證。

計畫與前端交辦：docs/FRONTEND_TODO_2026-12-25_EMPLOYEE_ACCOUNT.md
"""
from datetime import date

import pytest
from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APIClient

from apps.employees.models import Employee
from apps.employees.serializers import GENERATED_USERNAME_PREFIX
from apps.organizations.models import Organization

User = get_user_model()
URL = '/api/employees/employees/'


def _payload(user=None, **overrides):
    payload = {
        'user': {'first_name': '俊彥', 'last_name': '黃'} if user is None else user,
        'employee_id': '1',
        'position': '洗車員',
        'contract_type': 'full_time',
        'pay_type': 'hourly',
        'agreed_hours_per_week': 40,
        'hire_date': '2008-01-01',
    }
    payload.update(overrides)
    return payload


def _legacy_employee(branch, **user_fields):
    """以前用帳號密碼建立的員工（和 manager fixture 同機構、同分店，管理者才看得到）。"""
    fields = {'username': 'legacy01', 'email': 'legacy@example.com', 'password': 'oldpass123',
              'first_name': '小明', 'last_name': '王',
              'organization': branch.organization, 'branch': branch}
    fields.update(user_fields)
    user = User.objects.create_user(**fields)
    return Employee.objects.create(
        user=user, employee_id='L1', organization=branch.organization, branch=branch,
        position='照服員', hire_date=date(2024, 1, 1),
    )


@pytest.mark.django_db
class TestCreateWithoutCredentials:
    def test_names_only(self, manager_api_client, organization, employee_role):
        resp = manager_api_client.post(URL, _payload(), format='json')

        assert resp.status_code == status.HTTP_201_CREATED, resp.data
        user = Employee.objects.get(employee_id='1').user
        assert user.username.startswith(GENERATED_USERNAME_PREFIX)
        assert resp.data['user']['username'] == user.username
        assert user.email == ''
        assert not user.has_usable_password()
        assert (user.last_name, user.first_name) == ('黃', '俊彥')
        assert user.organization_id == organization.pk
        assert user.role == employee_role

    def test_generated_username_has_no_digits(self, manager_api_client):
        """用員工編號（數字）搜尋時，不能誤中自動產生的內部識別。"""
        manager_api_client.post(URL, _payload(), format='json')
        suffix = Employee.objects.get(employee_id='1').user.username[len(GENERATED_USERNAME_PREFIX):]

        assert len(suffix) == 12
        assert suffix.isalpha() and suffix.islower()

    def test_search_ignores_generated_username(self, manager_api_client, branch):
        manager_api_client.post(URL, _payload(branch=branch.pk), format='json')
        user = Employee.objects.get(employee_id='1').user

        by_internal_id = manager_api_client.get(URL, {'search': user.username[4:10]})
        by_prefix = manager_api_client.get(URL, {'search': 'emp-'})
        by_name = manager_api_client.get(URL, {'search': '俊彥'})

        assert by_internal_id.data['count'] == 0
        assert by_prefix.data['count'] == 0
        assert by_name.data['count'] == 1

    def test_search_still_matches_typed_username(self, manager_api_client, branch):
        _legacy_employee(branch)

        resp = manager_api_client.get(URL, {'search': 'legacy0'})

        assert resp.data['count'] == 1

    def test_blank_strings_count_as_omitted(self, manager_api_client):
        resp = manager_api_client.post(URL, _payload(user={
            'first_name': '俊彥', 'last_name': '黃',
            'username': '  ', 'password': '', 'email': ' ',
        }), format='json')

        assert resp.status_code == status.HTTP_201_CREATED, resp.data
        user = Employee.objects.get(employee_id='1').user
        assert user.username.startswith(GENERATED_USERNAME_PREFIX)
        assert user.email == ''
        assert not user.has_usable_password()

    def test_several_employees_without_email(self, manager_api_client):
        first = manager_api_client.post(URL, _payload(), format='json')
        second = manager_api_client.post(URL, _payload(employee_id='2'), format='json')

        assert first.status_code == status.HTTP_201_CREATED, first.data
        assert second.status_code == status.HTTP_201_CREATED, second.data
        usernames = set(Employee.objects.values_list('user__username', flat=True))
        assert len(usernames) == 2

    def test_same_employee_number_in_two_organizations(
            self, manager_api_client, manager_role):
        """PM 遇到的情境：別的機構已經有員工 `1`，自己的機構也要能建 `1`。"""
        other_org = Organization.objects.create(name='別的機構', code='OTHER')
        other_manager = User.objects.create_user(
            username='other-manager', password='x', role=manager_role, organization=other_org)
        other_client = APIClient()
        other_client.force_authenticate(user=other_manager)

        mine = manager_api_client.post(URL, _payload(), format='json')
        theirs = other_client.post(URL, _payload(), format='json')

        assert mine.status_code == status.HTTP_201_CREATED, mine.data
        assert theirs.status_code == status.HTTP_201_CREATED, theirs.data

    def test_generated_account_cannot_log_in(self, manager_api_client, api_client):
        manager_api_client.post(
            URL, _payload(user={'first_name': '俊彥', 'last_name': '黃',
                                'email': 'washer@example.com'}), format='json')
        user = Employee.objects.get(employee_id='1').user

        anonymous = APIClient()
        for body in ({'username': user.username, 'password': ''},
                     {'username': user.username, 'password': user.username},
                     {'email': 'washer@example.com', 'password': 'washer@example.com'}):
            resp = anonymous.post('/api/auth/login/', body, format='json')
            assert resp.status_code in (status.HTTP_400_BAD_REQUEST,
                                        status.HTTP_401_UNAUTHORIZED), body


@pytest.mark.django_db
class TestOldClientsStillWork:
    """已安裝的 App 和還沒更新的網頁仍然會送帳號密碼。"""

    def test_username_and_password_are_kept(self, manager_api_client):
        resp = manager_api_client.post(URL, _payload(user={
            'first_name': '小明', 'last_name': '王',
            'username': 'pmtest01', 'email': 'pmtest01@example.com', 'password': 'testpass123',
        }), format='json')

        assert resp.status_code == status.HTTP_201_CREATED, resp.data
        user = User.objects.get(username='pmtest01')
        assert user.email == 'pmtest01@example.com'
        assert user.check_password('testpass123')

    def test_taken_username_is_still_rejected(self, manager_api_client):
        User.objects.create_user(username='1', password='x')

        resp = manager_api_client.post(URL, _payload(user={
            'first_name': '俊彥', 'last_name': '黃', 'username': '1', 'password': 'testpass123',
        }), format='json')

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert 'username' in resp.data['user']
        assert not Employee.objects.filter(employee_id='1').exists()

    def test_taken_email_is_rejected_whatever_the_case(self, manager_api_client):
        User.objects.create_user(username='owner', email='Owner@Example.com', password='x')

        resp = manager_api_client.post(URL, _payload(user={
            'first_name': '俊彥', 'last_name': '黃', 'email': 'owner@example.COM',
        }), format='json')

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert 'email' in resp.data['user']
        assert not Employee.objects.filter(employee_id='1').exists()


@pytest.mark.django_db
class TestUpdateWithoutCredentials:
    def test_username_and_password_untouched_when_omitted(self, manager_api_client, branch):
        emp = _legacy_employee(branch)

        resp = manager_api_client.patch(f'{URL}{emp.pk}/', {
            'user': {'first_name': '大明', 'last_name': '王', 'email': 'legacy@example.com'},
            'position': '護理師',
        }, format='json')

        assert resp.status_code == status.HTTP_200_OK, resp.data
        emp.user.refresh_from_db()
        assert emp.user.username == 'legacy01'
        assert emp.user.check_password('oldpass123')
        assert emp.user.first_name == '大明'

    def test_full_put_without_username(self, manager_api_client, branch):
        emp = _legacy_employee(branch)

        resp = manager_api_client.put(f'{URL}{emp.pk}/', _payload(
            user={'first_name': '大明', 'last_name': '王', 'email': ''},
            employee_id='L1', organization=branch.organization_id, branch=branch.pk,
        ), format='json')

        assert resp.status_code == status.HTTP_200_OK, resp.data
        emp.user.refresh_from_db()
        assert emp.user.username == 'legacy01'

    def test_email_can_be_cleared(self, manager_api_client, branch):
        emp = _legacy_employee(branch)

        resp = manager_api_client.patch(
            f'{URL}{emp.pk}/', {'user': {'email': ''}}, format='json')

        assert resp.status_code == status.HTTP_200_OK, resp.data
        emp.user.refresh_from_db()
        assert emp.user.email == ''

    def test_email_untouched_when_not_sent(self, manager_api_client, branch):
        emp = _legacy_employee(branch)

        resp = manager_api_client.patch(
            f'{URL}{emp.pk}/', {'user': {'first_name': '大明'}}, format='json')

        assert resp.status_code == status.HTTP_200_OK, resp.data
        emp.user.refresh_from_db()
        assert emp.user.email == 'legacy@example.com'

    def test_cannot_take_someone_elses_email(self, manager_api_client, branch):
        emp = _legacy_employee(branch)
        User.objects.create_user(username='owner', email='owner@example.com', password='x')

        resp = manager_api_client.patch(
            f'{URL}{emp.pk}/', {'user': {'email': 'OWNER@example.com'}}, format='json')

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert 'email' in resp.data['user']
        emp.user.refresh_from_db()
        assert emp.user.email == 'legacy@example.com'

    def test_unchanged_email_saves_even_if_already_duplicated(
            self, manager_api_client, branch):
        """舊資料可能已有重複 Email；沒改 Email 的編輯不能因此存不了。"""
        emp = _legacy_employee(branch)
        User.objects.create_user(username='twin', email='legacy@example.com', password='x')

        resp = manager_api_client.patch(f'{URL}{emp.pk}/', {
            'user': {'first_name': '大明', 'last_name': '王', 'email': 'legacy@example.com'},
        }, format='json')

        assert resp.status_code == status.HTTP_200_OK, resp.data

    def test_explicit_username_change_still_checked(self, manager_api_client, branch):
        emp = _legacy_employee(branch)
        User.objects.create_user(username='taken', password='x')

        clash = manager_api_client.patch(
            f'{URL}{emp.pk}/', {'user': {'username': 'taken'}}, format='json')
        same = manager_api_client.patch(
            f'{URL}{emp.pk}/', {'user': {'username': 'legacy01'}}, format='json')
        renamed = manager_api_client.patch(
            f'{URL}{emp.pk}/', {'user': {'username': 'legacy02'}}, format='json')

        assert clash.status_code == status.HTTP_400_BAD_REQUEST
        assert 'username' in clash.data['user']
        assert same.status_code == status.HTTP_200_OK, same.data
        assert renamed.status_code == status.HTTP_200_OK, renamed.data
        emp.user.refresh_from_db()
        assert emp.user.username == 'legacy02'


@pytest.mark.django_db
class TestOwnProfileIdentityIsReadOnly:
    def test_cannot_change_own_email_or_username(self, manager_api_client, manager_user):
        resp = manager_api_client.patch('/api/auth/users/update_profile/', {
            'email': 'victim@gmail.com', 'username': 'someone-else', 'phone': '0912345678',
        }, format='json')

        assert resp.status_code == status.HTTP_200_OK, resp.data
        manager_user.refresh_from_db()
        assert manager_user.email == 'manager@example.com'
        assert manager_user.username == 'manager'
        assert manager_user.phone == '0912345678'  # 無害的欄位照常更新


@pytest.mark.django_db
class TestManagerEditingAccounts:
    """`/api/auth/users/`：管理者改自己機構的帳號時，Email 不能撞到別人。"""

    def test_duplicate_email_rejected(self, manager_api_client, employee_user):
        User.objects.create_user(username='owner', email='owner@example.com', password='x')

        resp = manager_api_client.patch(
            f'/api/auth/users/{employee_user.pk}/', {'email': 'Owner@Example.com'}, format='json')

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert 'email' in resp.data
        employee_user.refresh_from_db()
        assert employee_user.email == 'employee1@example.com'

    def test_other_fields_save_with_unchanged_email(self, manager_api_client, employee_user):
        resp = manager_api_client.patch(f'/api/auth/users/{employee_user.pk}/', {
            'email': 'employee1@example.com', 'phone': '0911222333',
        }, format='json')

        assert resp.status_code == status.HTTP_200_OK, resp.data
        employee_user.refresh_from_db()
        assert employee_user.phone == '0911222333'
