"""
Employee serializers
"""
import datetime
import secrets

from django.contrib.auth import get_user_model
from django.db import transaction
from rest_framework import serializers
from .models import (
    Employee, Contract, Certification, EmployeeAvailability, EmployeeTimeSlot,
    EmployeeTag, EmployeeDataConsent,
)
from apps.accounts import identity
from apps.accounts.models import Role
from apps.accounts.serializers import UserSerializer

User = get_user_model()

# 早於這天的到職日一律視為輸入錯誤（多半是把民國年打進西元年欄位）。
MIN_HIRE_DATE = datetime.date(1950, 1, 1)

# 沒帶登入帳號時自動產生的內部識別（2026-12-25）。用戶端不該顯示、搜尋或解析它。
GENERATED_USERNAME_PREFIX = 'emp-'
# 只用子音：沒有數字，所以用員工編號搜尋時不會誤中；沒有母音，所以不會剛好拼出單字。
_GENERATED_USERNAME_ALPHABET = 'bcdfghjkmnpqrstvwxz'
_GENERATED_USERNAME_LENGTH = 12


def generate_internal_username() -> str:
    """員工不登入，管理者不用替他想帳號：產生一個全系統唯一的內部識別。"""
    while True:
        suffix = ''.join(
            secrets.choice(_GENERATED_USERNAME_ALPHABET)
            for _ in range(_GENERATED_USERNAME_LENGTH)
        )
        candidate = f'{GENERATED_USERNAME_PREFIX}{suffix}'
        if not User.objects.filter(username=candidate).exists():
            return candidate


def _clean_text(value) -> str:
    """`user` 是自由格式的 dict，欄位可能是 None／數字；一律轉成去頭尾空白的字串。"""
    return '' if value is None else str(value).strip()


class EmployeeDataConsentSerializer(serializers.ModelSerializer):
    """員工個資使用同意紀錄。

    revoked_at 為 None 表示授權中。`is_active` 是計算欄位，前端可直接判斷
    是否需要彈出同意書。POST 不接受 revoked_at（撤回走 DELETE）。
    """
    is_active = serializers.SerializerMethodField()

    class Meta:
        model = EmployeeDataConsent
        fields = [
            'id', 'employee', 'consented_at', 'revoked_at',
            'consent_version', 'notes', 'is_active',
        ]
        read_only_fields = ['id', 'employee', 'consented_at', 'revoked_at', 'is_active']

    def get_is_active(self, obj) -> bool:
        return obj.is_active()


class EmployeeTagSerializer(serializers.ModelSerializer):
    class Meta:
        model = EmployeeTag
        fields = ['id', 'organization', 'code', 'label', 'description', 'created_at']
        read_only_fields = ['id', 'created_at']


class CertificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Certification
        fields = ['id', 'name', 'code', 'description', 'is_required', 'created_at']
        read_only_fields = ['id', 'created_at']


class ContractSerializer(serializers.ModelSerializer):
    contract_type_display = serializers.CharField(source='get_contract_type_display', read_only=True)
    
    class Meta:
        model = Contract
        fields = [
            'id', 'employee', 'contract_type', 'contract_type_display',
            'start_date', 'end_date', 'base_salary', 'agreed_hours_per_week',
            'notes', 'created_at', 'updated_at'
        ]
        read_only_fields = ['id', 'created_at', 'updated_at']


class EmployeeSerializer(serializers.ModelSerializer):
    user = serializers.DictField(write_only=True, required=False)
    user_id = serializers.IntegerField(write_only=True, required=False)
    organization_name = serializers.CharField(source='organization.name', read_only=True)
    branch_name = serializers.CharField(source='branch.name', read_only=True)
    contract_type_display = serializers.CharField(source='get_contract_type_display', read_only=True)
    pay_type_display = serializers.CharField(source='get_pay_type_display', read_only=True)
    certifications = CertificationSerializer(many=True, read_only=True)
    certification_ids = serializers.PrimaryKeyRelatedField(
        many=True,
        queryset=Certification.objects.all(),
        source='certifications',
        write_only=True,
        required=False
    )
    contracts = ContractSerializer(many=True, read_only=True)
    scheduling_prefs = serializers.SerializerMethodField()

    class Meta:
        model = Employee
        fields = [
            'id', 'user', 'user_id', 'employee_id', 'organization', 'organization_name',
            'branch', 'branch_name', 'position', 'contract_type', 'contract_type_display',
            'pay_type', 'pay_type_display',
            'agreed_hours_per_week', 'certifications', 'certification_ids',
            'hire_date', 'is_active', 'contracts', 'scheduling_prefs',
            'created_at', 'updated_at'
        ]
        read_only_fields = ['id', 'created_at', 'updated_at']
        # 機構沒帶時用操作者的機構（見 validate()）；前端表單把機構標成選填。
        extra_kwargs = {'organization': {'required': False}}
        # 員工編號「機構內唯一」在 validate() 自己檢查（訊息掛在 employee_id 上），
        # 不用 DRF 自動產生的 UniqueTogetherValidator（訊息落在 non_field_errors）。
        validators = []

    def validate_hire_date(self, value):
        # 原生 date input 打民國年（110）會送出西元 0110 年；年資／特休都靠這個日期算。
        if value < MIN_HIRE_DATE:
            raise serializers.ValidationError(
                '到職日年份請輸入西元年（例如 2021），不是民國年。'
            )
        return value

    def get_scheduling_prefs(self, obj):
        # 唯讀摘要；要改請走 /availability/（rest_day_work_ok / holiday_work）
        from .models import scheduling_prefs_for
        return scheduling_prefs_for(obj)

    def validate(self, attrs):
        user_data = attrs.get('user')
        user_id = attrs.get('user_id')

        if not self.instance and not user_data and not user_id:
            raise serializers.ValidationError({
                'user': 'User data or user_id is required.'
            })

        if user_data:
            # 2026-12-25：帳號、密碼、Email 都是選填。員工目前不登入系統，
            # 不該逼管理者替他想一組全系統唯一的帳號、密碼和 Email。
            #   新增：沒帶帳號 ⇒ create() 產生內部識別；沒帶密碼 ⇒ 不可用密碼登入。
            #   編輯：沒帶（或空白）的帳號／密碼 ⇒ 不變；Email 有帶才改，空字串＝清掉。
            user_data = dict(user_data)
            current = self.instance.user if self.instance else None

            username = _clean_text(user_data.pop('username', None))
            if username:
                user_data['username'] = username
                if current is None or username != current.username:
                    if identity.username_looks_like_email(username):
                        raise serializers.ValidationError(
                            {'user': {'username': identity.USERNAME_IS_EMAIL_MESSAGE}})
                    if User.objects.filter(username=username).exists():
                        raise serializers.ValidationError(
                            {'user': {'username': 'A user with this username already exists.'}})

            if not user_data.get('password'):
                user_data.pop('password', None)

            if 'email' in user_data:
                email = _clean_text(user_data['email'])
                user_data['email'] = email
                # 沒有改動就不檢查，舊資料才不會因為既有的重複而整筆無法儲存。
                changed = current is None or email.lower() != (current.email or '').lower()
                if email and changed:
                    email_qs = User.objects.filter(email__iexact=email)
                    if current is not None:
                        email_qs = email_qs.exclude(pk=current.pk)
                    if email_qs.exists():
                        raise serializers.ValidationError(
                            {'user': {'email': 'A user with this email already exists.'}})

            attrs['user'] = user_data

        if not self.instance and not attrs.get('organization'):
            # 新增時沒指定機構 → 用操作者自己的機構（管理者只有一間機構）。
            request = self.context.get('request')
            caller_org = getattr(getattr(request, 'user', None), 'organization', None)
            if caller_org is None:
                raise serializers.ValidationError({'organization': '請選擇機構。'})
            attrs['organization'] = caller_org

        organization = attrs.get(
            'organization',
            self.instance.organization if self.instance else None,
        )
        branch = attrs.get(
            'branch',
            self.instance.branch if self.instance else None,
        )
        if organization and branch and branch.organization_id != organization.id:
            raise serializers.ValidationError({
                'branch': 'Branch must belong to the selected organization.'
            })

        employee_code = attrs.get(
            'employee_id',
            self.instance.employee_id if self.instance else None,
        )
        if organization and employee_code:
            code_qs = Employee.objects.filter(
                organization=organization, employee_id=employee_code,
            )
            if self.instance:
                code_qs = code_qs.exclude(pk=self.instance.pk)
            if code_qs.exists():
                raise serializers.ValidationError({
                    'employee_id': '這個員工編號在此機構已經存在。'
                })

        return attrs

    def create(self, validated_data):
        user_data = validated_data.pop('user', None)
        user_id = validated_data.pop('user_id', None)
        # M2M 不能進 objects.create()/setattr，取出後用 .set()
        certifications = validated_data.pop('certifications', None)

        with transaction.atomic():
            if user_id:
                user = User.objects.get(pk=user_id)
            else:
                password = user_data.pop('password', None)
                role = Role.objects.filter(name='employee').first()
                user = User(
                    username=user_data.get('username') or generate_internal_username(),
                    email=user_data.get('email', ''),
                    first_name=user_data.get('first_name', ''),
                    last_name=user_data.get('last_name', ''),
                    organization=validated_data.get('organization'),
                    branch=validated_data.get('branch'),
                    role=role,
                    is_active=True,
                )
                if password:
                    user.set_password(password)
                else:
                    user.set_unusable_password()
                user.save()

            employee = Employee.objects.create(user=user, **validated_data)
            if certifications is not None:
                employee.certifications.set(certifications)

        return employee

    def update(self, instance, validated_data):
        user_data = validated_data.pop('user', None)
        validated_data.pop('user_id', None)
        certifications = validated_data.pop('certifications', None)

        with transaction.atomic():
            if user_data:
                password = user_data.pop('password', None)
                # 員工表單填的 Email 沒有人驗證過：改了就不再算「本人證明過」（accounts/identity.py）。
                if 'email' in user_data and (
                        user_data['email'].lower() != (instance.user.email or '').lower()):
                    instance.user.email_verified = False
                for field in ('username', 'email', 'first_name', 'last_name'):
                    if field in user_data:
                        setattr(instance.user, field, user_data[field])
                if 'organization' in validated_data:
                    instance.user.organization = validated_data['organization']
                if 'branch' in validated_data:
                    instance.user.branch = validated_data['branch']
                if password:
                    instance.user.set_password(password)
                instance.user.save()

            if certifications is not None:
                instance.certifications.set(certifications)
            for attr, value in validated_data.items():
                setattr(instance, attr, value)
            instance.save()

        return instance

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data['user'] = UserSerializer(instance.user).data
        return data


class EmployeeTimeSlotSerializer(serializers.ModelSerializer):
    slot_type_display = serializers.CharField(source='get_slot_type_display', read_only=True)
    day_of_week_display = serializers.SerializerMethodField()

    class Meta:
        model = EmployeeTimeSlot
        fields = [
            'id', 'slot_type', 'slot_type_display',
            'day_of_week', 'day_of_week_display',
            'start_time', 'end_time', 'label', 'created_at',
        ]
        read_only_fields = ['id', 'created_at']

    def get_day_of_week_display(self, obj):
        if obj.day_of_week is None:
            return '每天'
        return obj.get_day_of_week_display()


class EmployeeAvailabilitySerializer(serializers.ModelSerializer):
    """
    員工可用性序列化器（含嵌套 time_slots）。

    PUT /employees/{id}/availability/ 時，time_slots 整筆替換：
    先刪除舊的，再批量建立新的。這樣前端只需維護一份完整清單。
    """
    time_slots = EmployeeTimeSlotSerializer(many=True, required=False)
    holiday_work_display = serializers.CharField(
        source='get_holiday_work_display', read_only=True)

    class Meta:
        model = EmployeeAvailability
        fields = [
            'id', 'employee',
            'required_hours_per_week',
            'special_rules',
            # 2026-10-31：一例一休休息日意願 + 國定假日排班意願
            'rest_day_work_ok',
            'holiday_work', 'holiday_work_display',
            'effective_from', 'effective_to',
            'time_slots',
            'created_at', 'updated_at',
        ]
        read_only_fields = ['id', 'employee', 'created_at', 'updated_at']

    def create(self, validated_data):
        slots_data = validated_data.pop('time_slots', [])
        availability = EmployeeAvailability.objects.create(**validated_data)
        for slot in slots_data:
            EmployeeTimeSlot.objects.create(availability=availability, **slot)
        return availability

    def update(self, instance, validated_data):
        slots_data = validated_data.pop('time_slots', None)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        if slots_data is not None:
            # 整批替換：刪除舊的，建立新的
            instance.time_slots.all().delete()
            for slot in slots_data:
                EmployeeTimeSlot.objects.create(availability=instance, **slot)
        return instance


class EmployeeListSerializer(serializers.ModelSerializer):
    """Simplified serializer for list view"""
    user = UserSerializer(read_only=True)
    user_name = serializers.CharField(source='user.get_full_name', read_only=True)
    user_email = serializers.CharField(source='user.email', read_only=True)
    organization_name = serializers.CharField(source='organization.name', read_only=True)
    branch_name = serializers.CharField(source='branch.name', read_only=True)
    certification_count = serializers.IntegerField(source='certifications.count', read_only=True)
    scheduling_prefs = serializers.SerializerMethodField()

    class Meta:
        model = Employee
        fields = [
            'id', 'employee_id', 'user', 'user_name', 'user_email',
            'organization', 'branch',
            'organization_name', 'branch_name', 'position',
            'contract_type', 'pay_type', 'is_active', 'certification_count', 'hire_date',
            'scheduling_prefs',
        ]

    def get_scheduling_prefs(self, obj):
        from .models import scheduling_prefs_for
        return scheduling_prefs_for(obj)
