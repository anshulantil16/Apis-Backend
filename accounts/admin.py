from django.contrib import admin

from .models import BroadcastMailLog, TreeProfile


@admin.register(TreeProfile)
class TreeProfileAdmin(admin.ModelAdmin):
    """A dev/Super-Admin view of every APIS Tree card someone has edited —
    same purpose as wall.WallPhotoAdmin: a plain list of what exists,
    without needing to click through the whole org chart to find it."""
    list_display = ('person_id', 'name', 'role', 'department', 'is_new', 'is_hidden', 'parent_hod_id',
                    'updated_by_name', 'updated_at')
    list_filter = ('is_new', 'is_hidden')
    search_fields = ('person_id', 'name', 'role', 'department', 'updated_by_name', 'updated_by_email')
    readonly_fields = ('updated_by_name', 'updated_by_email', 'updated_at')


@admin.register(BroadcastMailLog)
class BroadcastMailLogAdmin(admin.ModelAdmin):
    """Who a company-wide mail reached, and who it did not.

    Read-only on purpose: the rows are what the resumable send reads to
    decide who still needs mailing, so editing one by hand either mails
    somebody twice or silently skips them. Deleting a failed row is the
    supported way to force a retry, which is why delete is left on.
    """
    list_display = ('campaign', 'name', 'employee_code', 'address', 'ok', 'error', 'sent_at')
    list_filter = ('campaign', 'ok')
    search_fields = ('address', 'name', 'employee_code', 'error')
    readonly_fields = ('campaign', 'address', 'employee_code', 'name', 'ok', 'error', 'sent_at')

    def has_add_permission(self, request):
        return False
