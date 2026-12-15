from django.contrib import admin

from .models import ManpowerRow, ManpowerUpload


@admin.register(ManpowerUpload)
class ManpowerUploadAdmin(admin.ModelAdmin):
    list_display = ('original_name', 'unit', 'row_count', 'first_date', 'last_date',
                    'uploaded_by_name', 'created_at')
    search_fields = ('original_name', 'unit', 'uploaded_by_name')


@admin.register(ManpowerRow)
class ManpowerRowAdmin(admin.ModelAdmin):
    list_display = ('work_date', 'department', 'employee_name', 'employee_code',
                    'total_hours', 'extra_hours', 'is_week_off')
    list_filter = ('is_week_off', 'department')
    search_fields = ('employee_name', 'employee_code')
