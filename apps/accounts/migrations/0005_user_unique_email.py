"""一個 Email 一個帳號（不分大小寫、空字串除外），2026-12-25。

既有資料若已有重複的 Email，資料庫的唯一索引建不起來。正式環境是「開機時先 migrate 再啟動服務」
（Dockerfile.production 的 CMD），migration 失敗等於服務起不來，所以這裡不讓它失敗：

- 沒有重複 → 建立唯一索引。
- 有重複 → **不建索引**，在部署紀錄印出是哪些帳號，migration 照樣標成完成。
  這時「一個 Email 一個帳號」暫時只靠各入口的程式檢查（和這次修正之前一樣）。
  把重複清掉之後執行 `manage.py ensure_email_unique` 補上索引。

`manage.py email_identity_report` 可以在部署前先看有沒有重複；該指令在索引缺少時也會提醒。
"""
import sys

import django.db.models.functions.text
from django.db import migrations, models

CONSTRAINT = models.UniqueConstraint(
    django.db.models.functions.text.Lower("email"),
    condition=models.Q(("email", ""), _negated=True),
    name="uniq_user_email_ci",
    violation_error_message="A user with this email already exists.",
)


def duplicate_emails(User):
    """{小寫 Email: [(pk, username), ...]}，只回有兩個以上帳號的。"""
    groups = {}
    for pk, username, email in User.objects.exclude(email='').values_list('pk', 'username', 'email'):
        groups.setdefault(email.strip().lower(), []).append((pk, username))
    return {email: holders for email, holders in groups.items() if len(holders) > 1}


def describe(duplicates) -> str:
    return '\n'.join(
        f'  {email}: ' + ', '.join(f'{username} (id={pk})' for pk, username in holders)
        for email, holders in sorted(duplicates.items())
    )


def add_constraint_unless_duplicates(apps, schema_editor):
    User = apps.get_model('accounts', 'User')
    duplicates = duplicate_emails(User)
    if duplicates:
        sys.stderr.write(
            '\nWARNING accounts.0005: unique email index NOT created — '
            'these emails are held by more than one account:\n'
            + describe(duplicates)
            + '\nClear the email on all but one account of each group, '
              'then run `manage.py ensure_email_unique`.\n\n'
        )
        return
    schema_editor.add_constraint(User, CONSTRAINT)


def drop_constraint_if_present(apps, schema_editor):
    User = apps.get_model('accounts', 'User')
    with schema_editor.connection.cursor() as cursor:
        existing = schema_editor.connection.introspection.get_constraints(cursor, User._meta.db_table)
    if CONSTRAINT.name in existing:
        schema_editor.remove_constraint(User, CONSTRAINT)


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0004_user_email_verified"),
    ]

    operations = [
        # 資料庫那一半視資料而定（見上），Django 的 model state 一律記成「有這個約束」。
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunPython(add_constraint_unless_duplicates, drop_constraint_if_present),
            ],
            state_operations=[
                migrations.AddConstraint(model_name="user", constraint=CONSTRAINT),
            ],
        ),
    ]
