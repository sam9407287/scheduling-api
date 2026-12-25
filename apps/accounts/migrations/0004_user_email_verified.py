"""User.email_verified（2026-12-25）＋既有帳號回填。

回填規則（只看有 Email 的帳號）——符合任一條就視為「本人證明過這個 Email」：

- 已綁 Google（`firebase_uid` 有值）：Google 驗證過。
- 帳號等於 Email、而且角色不是員工：Email 驗證碼自助註冊建的帳號。
  （員工表單也可能把帳號打成 Email，那個沒人驗證過，所以排除員工角色。）
- superuser：系統管理員自己建的帳號。

其餘一律 False。預先建好、還沒用 Google 登入過的管理者帳號會落在 False，
部署前用 `manage.py email_identity_report` 列出來，確認後到後台手動勾選。
"""
from django.db import migrations, models


def is_verified_by_history(user, role_name) -> bool:
    email = (user.email or '').strip().lower()
    if not email:
        return False
    if user.firebase_uid:
        return True
    if user.is_superuser:
        return True
    return (user.username or '').strip().lower() == email and role_name != 'employee'


def backfill(apps, schema_editor):
    User = apps.get_model('accounts', 'User')
    verified_ids = [
        user.pk
        for user in User.objects.exclude(email='').select_related('role').iterator()
        if is_verified_by_history(user, user.role.name if user.role_id else None)
    ]
    User.objects.filter(pk__in=verified_ids).update(email_verified=True)


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0003_emailverificationcode"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("organizations", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="user",
            name="email_verified",
            field=models.BooleanField(db_default=False, default=False, verbose_name="Email 已驗證"),
        ),
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
