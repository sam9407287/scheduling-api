from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from .models import User, Role, EmailVerificationCode


@admin.register(Role)
class RoleAdmin(admin.ModelAdmin):
    list_display = ['name', 'description', 'created_at']
    search_fields = ['name']


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    list_display = ['username', 'email', 'email_verified', 'firebase_uid', 'role', 'organization', 'is_active', 'created_at']
    list_filter = ['role', 'organization', 'email_verified', 'is_active', 'is_staff', 'is_superuser']
    search_fields = ['username', 'email', 'firebase_uid']
    
    fieldsets = BaseUserAdmin.fieldsets + (
        ('Firebase', {'fields': ('firebase_uid',)}),
        # 預先建好的管理者帳號要讓本人之後用 Google 登入綁回來，就在這裡勾 email_verified。
        ('Email 身分', {'fields': ('email_verified',)}),
        ('Organization', {'fields': ('organization', 'branch', 'role')}),
        ('Additional', {'fields': ('phone',)}),
    )
    
    add_fieldsets = BaseUserAdmin.add_fieldsets + (
        ('Firebase', {'fields': ('firebase_uid',)}),
        ('Organization', {'fields': ('organization', 'branch', 'role')}),
    )


@admin.register(EmailVerificationCode)
class EmailVerificationCodeAdmin(admin.ModelAdmin):
    list_display = ['email', 'purpose', 'attempts', 'ip_address', 'created_at', 'expires_at', 'consumed_at']
    list_filter = ['purpose']
    search_fields = ['email', 'ip_address']
    readonly_fields = ['code_hash']
