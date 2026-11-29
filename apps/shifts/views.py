"""
Shift views
"""
from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from django.db import transaction
from django.db.models import Q
from .models import (
    ShiftTemplate, ShiftRule, ShiftEmployeePriority, TeamConstraint,
    StaffingRequirement,
)
from .serializers import (
    ShiftTemplateSerializer, ShiftRuleSerializer, ShiftEmployeePrioritySerializer,
    TeamConstraintSerializer, StaffingRequirementSerializer,
)
from apps.accounts.permissions import (
    IsManager, IsSupervisor, OwnOrgWriteMixin, check_same_org, scope_to_user_org,
)


class ShiftTemplateViewSet(OwnOrgWriteMixin, viewsets.ModelViewSet):
    """Shift template management"""
    queryset = ShiftTemplate.objects.select_related('organization').prefetch_related('required_certifications')
    serializer_class = ShiftTemplateSerializer
    permission_classes = [IsSupervisor]
    search_fields = ['name', 'organization__name']
    ordering_fields = ['name', 'start_time', 'created_at']
    
    def get_queryset(self):
        queryset = super().get_queryset()
        
        # Filter by organization
        org_id = self.request.query_params.get('organization')
        if org_id:
            queryset = queryset.filter(organization_id=org_id)
        
        # 資料隔離：只看得到自己機構的班別；還沒有機構的帳號什麼都看不到
        queryset = scope_to_user_org(queryset, self.request.user)

        # Filter by is_active
        is_active = self.request.query_params.get('is_active')
        if is_active is not None:
            queryset = queryset.filter(is_active=is_active.lower() == 'true')

        return queryset

    @action(detail=True, methods=['get', 'put'])
    def employee_priorities(self, request, pk=None):
        """
        取得或整批替換班別的員工優先順序清單。

        GET → 回傳排序清單
        PUT → 整批替換（先刪除舊的，再建立新的）
              傳入格式：[{"employee": <id>, "priority_rank": 1, "max_extra_shifts": null}, ...]
        """
        shift = self.get_object()

        if request.method == 'GET':
            priorities = shift.employee_priorities.select_related('employee__user').all()
            return Response(ShiftEmployeePrioritySerializer(priorities, many=True).data)

        # PUT — bulk replace
        serializer = ShiftEmployeePrioritySerializer(data=request.data, many=True)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        # 優先順序裡的員工必須跟班別同機構
        outsiders = [item['employee'].pk for item in serializer.validated_data
                     if item['employee'].organization_id != shift.organization_id]
        if outsiders:
            return Response({'employee': ['只能使用自己機構的資料。']},
                            status=status.HTTP_400_BAD_REQUEST)

        with transaction.atomic():
            shift.employee_priorities.all().delete()
            for item in serializer.validated_data:
                ShiftEmployeePriority.objects.create(shift_template=shift, **item)

        priorities = shift.employee_priorities.select_related('employee__user').all()
        return Response(ShiftEmployeePrioritySerializer(priorities, many=True).data)


class TeamConstraintViewSet(OwnOrgWriteMixin, viewsets.ModelViewSet):
    """
    Team-constraint CRUD (Notion-filter-style rules consumed by OR-Tools).

    Filtering:
      - `organization` query param
      - `shift_template` query param
      - `branch` query param ('null' string filters to org-wide rules)
      - `is_active` query param ('true' / 'false')
    """
    queryset = TeamConstraint.objects.select_related(
        'organization', 'branch', 'shift_template'
    ).all()
    serializer_class = TeamConstraintSerializer
    permission_classes = [IsManager]
    org_bound_fields = ('organization', 'branch', 'shift_template')
    ordering_fields = ['created_at', 'condition_type', 'severity']

    def get_queryset(self):
        qs = super().get_queryset()
        # 資料隔離：還沒有機構的帳號什麼都看不到
        qs = scope_to_user_org(qs, self.request.user)
        params = self.request.query_params
        if params.get('organization'):
            qs = qs.filter(organization_id=params['organization'])
        if params.get('shift_template'):
            qs = qs.filter(shift_template_id=params['shift_template'])
        if params.get('branch') == 'null':
            qs = qs.filter(branch__isnull=True)
        elif params.get('branch'):
            qs = qs.filter(branch_id=params['branch'])
        if params.get('is_active') is not None:
            qs = qs.filter(is_active=params['is_active'].lower() == 'true')
        return qs


class ShiftRuleViewSet(OwnOrgWriteMixin, viewsets.ModelViewSet):
    """Shift rule management"""
    queryset = ShiftRule.objects.select_related('organization').all()
    serializer_class = ShiftRuleSerializer
    permission_classes = [IsManager]
    search_fields = ['name', 'organization__name']
    ordering_fields = ['name', 'rule_type', 'created_at']
    
    def get_queryset(self):
        queryset = super().get_queryset()
        
        # Filter by organization
        org_id = self.request.query_params.get('organization')
        if org_id:
            queryset = queryset.filter(organization_id=org_id)
        
        # 資料隔離：只看得到自己機構的規則；還沒有機構的帳號什麼都看不到
        queryset = scope_to_user_org(queryset, self.request.user)

        # Filter by rule_type
        rule_type = self.request.query_params.get('rule_type')
        if rule_type:
            queryset = queryset.filter(rule_type=rule_type)
        
        # Filter by is_active
        is_active = self.request.query_params.get('is_active')
        if is_active is not None:
            queryset = queryset.filter(is_active=is_active.lower() == 'true')
        
        return queryset


class StaffingRequirementViewSet(OwnOrgWriteMixin, viewsets.ModelViewSet):
    """
    每日人力需求 CRUD（「每天需要幾個人」，PM 2026-10-13）。

    Filtering: `organization`, `branch` ('null' = org-wide only),
    `shift_template` ('null' = day-total rules only), `weekday`, `date`,
    `is_active`.
    """
    queryset = StaffingRequirement.objects.select_related(
        'organization', 'branch', 'shift_template',
    ).all()
    serializer_class = StaffingRequirementSerializer
    permission_classes = [IsManager]
    org_bound_fields = ('organization', 'branch', 'shift_template')
    ordering_fields = ['date', 'weekday', 'shift_template', 'created_at']

    def get_queryset(self):
        qs = super().get_queryset()
        # 資料隔離：還沒有機構的帳號什麼都看不到
        qs = scope_to_user_org(qs, self.request.user)
        params = self.request.query_params
        if params.get('organization'):
            qs = qs.filter(organization_id=params['organization'])
        if params.get('branch') == 'null':
            qs = qs.filter(branch__isnull=True)
        elif params.get('branch'):
            qs = qs.filter(branch_id=params['branch'])
        if params.get('shift_template') == 'null':
            qs = qs.filter(shift_template__isnull=True)
        elif params.get('shift_template'):
            qs = qs.filter(shift_template_id=params['shift_template'])
        if params.get('weekday') is not None and params.get('weekday') != '':
            qs = qs.filter(weekday=params['weekday'])
        if params.get('date'):
            qs = qs.filter(date=params['date'])
        if params.get('is_active') is not None:
            qs = qs.filter(is_active=params['is_active'].lower() == 'true')
        return qs

