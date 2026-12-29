"""Django admin for the nominations, read-mostly.

Here so somebody with database access can answer "did this person's
nomination actually save" on a server without opening a SQL client. The
snapshot columns are shown rather than the foreign keys, because they are
what the results and the Excel read.
"""
from django.contrib import admin

from .models import Cycle, Nomination


@admin.register(Nomination)
class NominationAdmin(admin.ModelAdmin):
    list_display = ('month', 'nominator_name', 'nominator_code', 'nominee_name',
                    'nominee_code', 'nominee_department', 'updated_at')
    list_filter = ('month', 'nominee_department')
    search_fields = ('nominator_name', 'nominator_code', 'nominee_name', 'nominee_code')
    readonly_fields = ('created_at', 'updated_at')
    ordering = ('-month', 'nominee_name')


@admin.register(Cycle)
class CycleAdmin(admin.ModelAdmin):
    """The window and the announcement are normally set from the tool's own
    Setup screen, which logs who changed what. This is here for the case the
    screen cannot be reached."""
    list_display = ('month', 'title', 'opens_on', 'closes_on', 'announced_at', 'announced_by_name')
    list_filter = ('announced_at',)
    ordering = ('-month',)
