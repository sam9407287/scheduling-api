"""
補上 Email 唯一索引（`uniq_user_email_ci`）。

migration accounts.0005 遇到重複的 Email 時不會建索引（避免開機時 migrate 失敗、服務起不來）。
把重複清掉之後執行這個指令：

    python manage.py ensure_email_unique

索引已經在 → 什麼都不做。還有重複 → 列出來，以狀態碼 1 結束，不改任何資料。
"""
import importlib

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

_unique = importlib.import_module('apps.accounts.migrations.0005_user_unique_email')


def email_index_exists() -> bool:
    User = get_user_model()
    with connection.cursor() as cursor:
        return _unique.CONSTRAINT.name in connection.introspection.get_constraints(
            cursor, User._meta.db_table)


class Command(BaseCommand):
    help = '重複的 Email 清掉之後，補上 migration 0005 當時沒建的唯一索引'

    def handle(self, *args, **options):
        User = get_user_model()
        if email_index_exists():
            self.stdout.write('唯一索引已經存在，不需要處理。')
            return
        duplicates = _unique.duplicate_emails(User)
        if duplicates:
            raise CommandError(
                '還有重複的 Email，索引建不起來：\n' + _unique.describe(duplicates))
        with connection.schema_editor() as editor:
            editor.add_constraint(User, _unique.CONSTRAINT)
        self.stdout.write(self.style.SUCCESS('已建立唯一索引 uniq_user_email_ci。'))
