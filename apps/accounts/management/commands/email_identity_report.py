"""
部署 Email 身分修正（migration accounts.0004／0005）之前先跑這個，只讀不寫：

    python manage.py email_identity_report

會列出三件要人看過的事：

1. 重複的 Email——有的話 0005 不會建唯一索引（migration 不會失敗，但資料庫就沒有這層保護）。
   先到後台把多的帳號的 Email 清掉再部署；已經部署了就清掉之後跑 `manage.py ensure_email_unique`。
2. 回填後會是「未驗證」、但角色不是員工的帳號——多半是預先建好的管理者帳號。
   未驗證的帳號之後不會被 Google 登入自動綁定；本人要用 Google 登入的，部署後到後台勾 email_verified。
3. 帳號（username）長得像 Email、卻不是自己驗證過的 Email——那個信箱的主人會無法用 Email 註冊。

只查明確列出的欄位，所以在 migration 還沒跑（資料庫還沒有 email_verified 欄位）的環境也能執行。
有第 1 項、或 0005 已經跑過但索引不在時，以狀態碼 1 結束。
"""
import importlib
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

_backfill = importlib.import_module('apps.accounts.migrations.0004_user_email_verified')
_unique = importlib.import_module('apps.accounts.migrations.0005_user_unique_email')


class Command(BaseCommand):
    help = '部署前檢查：重複的 Email、回填後未驗證的非員工帳號、長得像 Email 的帳號（唯讀）'

    def handle(self, *args, **options):
        User = get_user_model()
        rows = list(User.objects.values_list(
            'pk', 'username', 'email', 'firebase_uid', 'is_superuser', 'role__name',
        ))
        with_email = [r for r in rows if (r[2] or '').strip()]

        def would_be_verified(row):
            pk, username, email, firebase_uid, is_superuser, role_name = row
            return _backfill.is_verified_by_history(
                SimpleNamespace(username=username, email=email,
                                firebase_uid=firebase_uid, is_superuser=is_superuser),
                role_name,
            )

        verified = [r for r in with_email if would_be_verified(r)]
        unverified = [r for r in with_email if not would_be_verified(r)]
        unverified_staff = [r for r in unverified if r[5] != 'employee']

        self.stdout.write(
            f'帳號 {len(rows)} 個，其中有 Email 的 {len(with_email)} 個：'
            f'回填後已驗證 {len(verified)}、未驗證 {len(unverified)}'
            f'（員工 {len(unverified) - len(unverified_staff)}、其他 {len(unverified_staff)}）'
        )

        duplicates = _unique.duplicate_emails(User)
        self.stdout.write('')
        self.stdout.write(f'1. 重複的 Email：{len(duplicates)} 組' + ('（唯一索引建不起來）' if duplicates else ''))
        for email, holders in sorted(duplicates.items()):
            names = ', '.join(f'{username} (id={pk})' for pk, username in holders)
            self.stdout.write(f'   {email}: {names}')

        self.stdout.write('')
        self.stdout.write(f'2. 回填後未驗證、角色不是員工的帳號：{len(unverified_staff)} 個')
        for pk, username, email, _uid, _su, role_name in unverified_staff:
            self.stdout.write(f'   {username} (id={pk}) {email} 角色={role_name or "無"}')

        verified_pairs = {(r[1] or '').strip().lower() for r in verified
                          if (r[1] or '').strip().lower() == (r[2] or '').strip().lower()}
        email_like = [r for r in rows
                      if '@' in (r[1] or '') and (r[1] or '').strip().lower() not in verified_pairs]
        self.stdout.write('')
        self.stdout.write(f'3. 帳號長得像 Email、但不是自己驗證過的 Email：{len(email_like)} 個')
        for pk, username, email, _uid, _su, role_name in email_like:
            self.stdout.write(f'   {username} (id={pk}) email={email or "（空）"} 角色={role_name or "無"}')

        index_missing = self._index_missing_after_migration()
        if index_missing:
            self.stdout.write('')
            self.stdout.write('!! migration 0005 已經跑過，但唯一索引不在資料庫裡：'
                              '清掉重複的 Email 之後執行 `manage.py ensure_email_unique`。')

        if duplicates or index_missing:
            raise SystemExit(1)

    @staticmethod
    def _index_missing_after_migration() -> bool:
        from django.db import connection
        from django.db.migrations.recorder import MigrationRecorder
        from .ensure_email_unique import email_index_exists

        applied = MigrationRecorder(connection).migration_qs.filter(
            app='accounts', name='0005_user_unique_email').exists()
        return applied and not email_index_exists()
