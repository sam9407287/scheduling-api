"""
Email 身分規則（2026-12-25）。

Email 是登入識別：Email 登入靠它找帳號，Google 登入靠它綁定既有帳號。但系統裡有兩種 Email：

- 驗證過的（`User.email_verified=True`）：本人收過註冊驗證碼，或是 Google 驗證過的 Email。
- 沒驗證過的：管理者在員工表單、帳號管理填的，可能打錯，也可能是別人的信箱。

規則只有一條：**驗證過的人優先**。沒驗證過的帳號佔著某個 Email 時，不能拿它來綁定 Google 登入，
也不能擋住本人註冊；本人通過驗證的那一刻，佔位的帳號讓出這個 Email（清成空字串，帳號本身不動）。

同一個 Email 最多一個帳號持有，由資料庫約束 `uniq_user_email_ci` 保證（不分大小寫、空字串除外）。
舊資料有重複、索引還沒補上的期間（migration 0005 的說明），這裡的查詢一律先挑驗證過的那個帳號。
"""
import logging

from django.contrib.auth import get_user_model

logger = logging.getLogger(__name__)


# 自助註冊的帳號，username 就是本人驗證過的 Email。別人替帳號取名（員工表單、帳號管理）時
# 不能取成 Email 的樣子，否則那個信箱的主人註冊時會撞到帳號唯一而被擋下。
USERNAME_IS_EMAIL_MESSAGE = 'A username cannot be an email address.'


def username_looks_like_email(username) -> bool:
    return '@' in (username or '')


def normalize_email(email) -> str:
    return (email or '').strip().lower()


def email_holder(email):
    """目前持有這個 Email 的帳號（不分大小寫），沒有就回 None。"""
    email = normalize_email(email)
    if not email:
        return None
    return (get_user_model().objects.filter(email__iexact=email)
            .order_by('-email_verified', 'pk').first())


def verified_holder(email):
    """持有這個 Email 而且驗證過的帳號，沒有就回 None。"""
    holder = email_holder(email)
    return holder if holder is not None and holder.email_verified else None


def release_unverified_email(email) -> int:
    """本人剛通過驗證：把沒驗證過卻佔著這個 Email 的帳號清空 Email。回傳讓出的帳號數。

    只動 `email` 欄位——帳號、密碼、角色、機構都不變，原本用帳號登入的人不受影響。
    逐筆 `save()` 而不是 `update()`，操作日誌（post_save）才記得到。
    呼叫端要自己包在 transaction 裡，和「建立／綁定本人帳號」一起成功或一起失敗。
    """
    email = normalize_email(email)
    if not email:
        return 0
    released = 0
    for user in get_user_model().objects.filter(email__iexact=email, email_verified=False):
        user.email = ''
        user.save(update_fields=['email', 'updated_at'])
        released += 1
        logger.info('released unverified email from user %s (pk=%s)', user.username, user.pk)
    return released
