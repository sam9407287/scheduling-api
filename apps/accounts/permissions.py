"""
Custom permissions for scheduling system
"""
from rest_framework import permissions

SUPERVISOR_ROLES = ('admin', 'manager', 'supervisor')


def is_supervisor_or_above(user) -> bool:
    """Superuser, or a role that manages other people's records."""
    if user.is_superuser:
        return True
    return bool(user.role and user.role.name in SUPERVISOR_ROLES)


def scope_to_user_org(queryset, user, lookup='organization'):
    """Data isolation: narrow `queryset` to the caller's organization.

    `lookup` is the path from the queryset's model to the organization
    (e.g. ``employee__organization``). Superusers see everything; an account
    with no organization sees nothing (never "no filter").
    """
    if user.is_superuser:
        return queryset
    if not user.organization_id:
        return queryset.none()
    return queryset.filter(**{f'{lookup}_id': user.organization_id})


def organization_id_of(obj):
    """Which organization does this object belong to? (None = cannot tell / none.)"""
    if obj is None:
        return None
    if obj._meta.label == 'organizations.Organization':
        return obj.pk
    if hasattr(obj, 'organization_id'):
        return obj.organization_id
    for parent in ('schedule_version', 'employee', 'attendance', 'schedule', 'shift_template'):
        if hasattr(obj, f'{parent}_id'):
            return organization_id_of(getattr(obj, parent))
    return None


def check_same_org(user, message='只能使用自己機構的資料。', **refs):
    """Write-side data isolation: every referenced object must live in the
    caller's organization, else 400 on that field.

    `refs` maps a request field name to the object (or list of objects) the
    client pointed it at. Superusers are exempt. An account with no
    organization can reference nothing — it has to create its organization
    first.
    """
    from rest_framework.exceptions import ValidationError
    if user.is_superuser:
        return
    for field, value in refs.items():
        if value is None:
            continue
        for obj in (value if isinstance(value, (list, tuple, set)) else [value]):
            if obj is None:
                continue
            if not user.organization_id or organization_id_of(obj) != user.organization_id:
                raise ValidationError({field: [message]})


class OwnOrgWriteMixin:
    """ModelViewSet mixin: on create/update, the foreign keys named in
    `org_bound_fields` must point inside the caller's organization.

    `get_queryset()` scoping already stops a caller from *touching* another
    organization's rows; this stops them from *creating* rows there or wiring
    their own rows to someone else's employees, branches, shifts or rosters.
    """
    org_bound_fields = ('organization',)

    def check_org_refs(self, serializer):
        data = serializer.validated_data
        check_same_org(self.request.user, **{
            field: data[field] for field in self.org_bound_fields if field in data
        })

    def perform_create(self, serializer):
        self.check_org_refs(serializer)
        serializer.save()

    def perform_update(self, serializer):
        self.check_org_refs(serializer)
        serializer.save()


class IsAdmin(permissions.BasePermission):
    """Only admin users can access"""
    
    def has_permission(self, request, view):
        return (
            request.user and
            request.user.is_authenticated and
            (request.user.is_superuser or
             (request.user.role and request.user.role.name == 'admin'))
        )


class IsManager(permissions.BasePermission):
    """Manager or admin can access"""
    
    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        
        if request.user.is_superuser:
            return True
        
        if request.user.role:
            return request.user.role.name in ['admin', 'manager']
        
        return False


class IsSupervisor(permissions.BasePermission):
    """Supervisor, manager or admin can access"""
    
    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        
        if request.user.is_superuser:
            return True
        
        if request.user.role:
            return request.user.role.name in ['admin', 'manager', 'supervisor']
        
        return False


class IsEmployeeOrAbove(permissions.BasePermission):
    """Any authenticated employee can access"""
    
    def has_permission(self, request, view):
        return request.user and request.user.is_authenticated


class IsOwnerOrManager(permissions.BasePermission):
    """Owner of the resource or manager/admin can access"""
    
    def has_object_permission(self, request, view, obj):
        # Admin/Manager can access all
        if request.user.is_superuser:
            return True
        
        if request.user.role and request.user.role.name in ['admin', 'manager']:
            return True
        
        # Check if user owns the resource
        if hasattr(obj, 'user'):
            return obj.user == request.user
        elif hasattr(obj, 'employee') and hasattr(obj.employee, 'user'):
            return obj.employee.user == request.user
        
        return False
