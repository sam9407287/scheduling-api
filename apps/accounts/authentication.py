"""
Firebase Authentication for Django REST Framework
"""
import os
import json
import firebase_admin
from firebase_admin import credentials, auth
from rest_framework import authentication, exceptions
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction

from . import identity
from .models import Role

User = get_user_model()

# Initialize Firebase Admin SDK
_firebase_app = None


def get_firebase_app():
    """Initialize and return Firebase app"""
    global _firebase_app
    if _firebase_app is None:
        creds_path = os.getenv('FIREBASE_CREDENTIALS_PATH')
        creds_json = os.getenv('FIREBASE_CREDENTIALS_JSON')
        
        if creds_path and os.path.exists(creds_path):
            cred = credentials.Certificate(creds_path)
        elif creds_json:
            cred_info = json.loads(creds_json)
            cred = credentials.Certificate(cred_info)
        else:
            # For development, use default credentials if available
            try:
                cred = credentials.ApplicationDefault()
            except Exception:
                raise ValueError(
                    "Firebase credentials not found. "
                    "Set FIREBASE_CREDENTIALS_PATH or FIREBASE_CREDENTIALS_JSON"
                )
        
        _firebase_app = firebase_admin.initialize_app(cred)
    
    return _firebase_app


class FirebaseAuthentication(authentication.BaseAuthentication):
    """Firebase JWT authentication with MVP self-service provisioning.

    Product decision (2026-09-17, MVP): every Google login IS a manager.
    Updated 2026-09-23: no auto-created Organization — the new manager
    lands with organization=None and creates their own org in-app
    (POST /api/organizations/organizations/ binds it to them).
    - Known firebase_uid → that user.
    - Google-verified email held by an existing account whose own email is
      verified (`User.email_verified`) and that has no uid yet → bind uid to
      it (keeps role/organization — email-registered accounts, pre-created
      admin accounts marked verified).
    - Otherwise → auto-provision a manager-role User with no organization.
      An unverified account holding that email (typed into the employee form
      by someone else) gives it up — see apps/accounts/identity.py.

    Error contract (per GOOGLE_LOGIN handoff §9):
      401 invalid_firebase_token / 403 email_not_verified / 403 account_inactive
    """

    def authenticate(self, request):
        auth_header = request.META.get('HTTP_AUTHORIZATION', '')

        if not auth_header:
            return None

        # Only handle the Bearer scheme. Other schemes (e.g. "Token <key>")
        # belong to other authentication classes — returning None lets DRF
        # fall through to them instead of failing the whole request here.
        parts = auth_header.split(' ')
        if len(parts) != 2 or parts[0].lower() != 'bearer':
            return None
        token = parts[1]

        try:
            get_firebase_app()
            decoded_token = auth.verify_id_token(token)
            firebase_uid = decoded_token['uid']
        except Exception as e:
            raise exceptions.AuthenticationFailed({
                'code': 'invalid_firebase_token',
                'message': f'Invalid token: {str(e)}',
            })

        user = User.objects.filter(firebase_uid=firebase_uid).first()
        if user is None:
            user = self._bind_or_provision(decoded_token, firebase_uid)

        if not user.is_active:
            raise exceptions.AuthenticationFailed({
                'code': 'account_inactive',
                'message': 'This account has been deactivated.',
            })

        return (user, None)

    def _bind_or_provision(self, decoded_token, firebase_uid):
        email = (decoded_token.get('email') or '').strip().lower()

        # 綁定/自動開通都以 email 為身分依據，必須是 Google 驗證過的 email
        if email and not decoded_token.get('email_verified', False):
            raise exceptions.AuthenticationFailed({
                'code': 'email_not_verified',
                'message': 'Google account email is not verified.',
            })

        # 既有帳號綁定：這個 Email 的持有者「驗證過」而且還沒綁 Google → 回填 uid，
        # 保留原本的角色／機構（Email 註冊的帳號、預先建好並標成已驗證的 admin/manager）。
        # 沒驗證過的持有者不綁：那個 Email 是別人在員工表單或帳號管理填的，
        # 綁上去等於讓填的人決定信箱主人會登入到誰的帳號（identity.py：驗證過的人優先）。
        holder = identity.email_holder(email) if email else None
        if holder is not None and holder.email_verified and not holder.firebase_uid:
            holder.firebase_uid = firebase_uid
            holder.save(update_fields=['firebase_uid'])
            return holder

        # 這個 Email 已經綁在另一個 Google 帳號上（少見：同一個 Email 的兩個 Firebase 身分）：
        # 照樣開通，但新帳號不帶 Email，維持「一個 Email 一個帳號」。
        own_email = '' if (holder is not None and holder.email_verified) else email

        # MVP 自助開通：全新 Google 帳號 → manager 角色、無機構。
        # 機構由使用者進系統後自行建立（POST organizations 會綁回自己），
        # 建好前 organization=None，各資源列表為空、前端導向建立機構頁。
        name = decoded_token.get('name', '')
        name_parts = name.split() if name else []

        try:
            with transaction.atomic():
                manager_role, _ = Role.objects.get_or_create(
                    name='manager', defaults={'description': '管理者', 'permissions': {}},
                )
                # Google 驗證過這個 Email：沒驗證過卻佔著它的帳號讓出來。
                identity.release_unverified_email(own_email)
                user = User.objects.create_user(
                    username=firebase_uid,
                    email=own_email,
                    email_verified=bool(own_email),
                    firebase_uid=firebase_uid,
                    first_name=name_parts[0] if name_parts else '',
                    last_name=' '.join(name_parts[1:]) if len(name_parts) > 1 else '',
                    role=manager_role,
                    organization=None,
                )
        except IntegrityError:
            # 並發：同一 firebase_uid 同時首登，取已建立者
            user = User.objects.filter(firebase_uid=firebase_uid).first()
            if user is None:
                raise exceptions.AuthenticationFailed({
                    'code': 'invalid_firebase_token',
                    'message': 'Unable to create or retrieve user.',
                })
        return user

        # MVP 自助開通：全新 Google 帳號 → manager 角色、無機構。
        # 機構由使用者進系統後自行建立（POST organizations 會綁回自己），
        # 建好前 organization=None，各資源列表為空、前端導向建立機構頁。
        name = decoded_token.get('name', '')
        name_parts = name.split() if name else []

        try:
            manager_role, _ = Role.objects.get_or_create(
                name='manager', defaults={'description': '管理者', 'permissions': {}},
            )
            user = User.objects.create_user(
                username=firebase_uid,
                email=email,
                firebase_uid=firebase_uid,
                first_name=name_parts[0] if name_parts else '',
                last_name=' '.join(name_parts[1:]) if len(name_parts) > 1 else '',
                role=manager_role,
                organization=None,
            )
        except IntegrityError:
            # 並發：同一 firebase_uid 同時首登，取已建立者
            user = User.objects.filter(firebase_uid=firebase_uid).first()
            if user is None:
                raise exceptions.AuthenticationFailed({
                    'code': 'invalid_firebase_token',
                    'message': 'Unable to create or retrieve user.',
                })
        return user
