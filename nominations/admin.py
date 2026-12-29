"""Django admin for the nominations, read-mostly.

Here so somebody with database access can answer "did this person's
nomination actually save" on a server without opening a SQL client. The
snapshot columns are shown rather than the foreign keys, because they are
what the results and the Excel read.
"""
from django.contrib import admin

from .models import Cycle, Nomination, Resolution, ResolutionAward


@admin.register(Nomination)
class NominationAdmin(admin.ModelAdmin):
    list_display = ('month', 'nominator_name', 'nominator_code', 'nominee_name',
                    'nominee_code', 'nominee_department', 'reason', 'updated_at')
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


@admin.register(Resolution)
class ResolutionAdmin(admin.ModelAdmin):
    """One person's promise for the year, required alongside their send.

    Registered for the same reason as the nominations: somebody with database
    access has to be able to answer "did this save" on a server without a SQL
    client. It matters a little more here -- the surprise gift at the March
    town hall is decided from this list, and the only other way to read one is
    the .xlsx or the results screen, both behind the results grant.
    """
    list_display = ('month', 'user_name', 'user_code', 'user_department', 'joined', 'text', 'updated_at')
    list_filter = ('month', 'joined', 'user_department')
    search_fields = ('user_name', 'user_code', 'text')
    readonly_fields = ('created_at', 'updated_at')
    ordering = ('-month', 'user_name')


@admin.register(ResolutionAward)
class ResolutionAwardAdmin(admin.ModelAdmin):
    """The second step's winner, as recorded after the town hall.

    Read-only on purpose: `decided_by_name` is the point of the row and an
    edit here would leave it naming whoever recorded the original. Correct
    one from the tool's Setup screen, which rewrites that field and logs it.
    """
    list_display = ('month', 'user_name', 'user_code', 'resolution_text',
                    'note', 'decided_by_name', 'decided_at')
    list_filter = ('month',)
    search_fields = ('user_name', 'user_code', 'resolution_text', 'note')
    readonly_fields = ('decided_at',)
    ordering = ('-month', 'id')
