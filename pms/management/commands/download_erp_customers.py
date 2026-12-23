"""Download the ERP customer list as Excel with Selenium (see pms/erp_download.py).

    manage.py download_erp_customers                    # saves to erp_downloads/ (not served)
    manage.py download_erp_customers --out D:/exports   # somewhere else
    manage.py download_erp_customers --show             # watch the browser do it
    manage.py download_erp_customers --import           # and load it into the FSSAI reminder

Needs ERP_USERNAME and ERP_PASSWORD in .env, and Google Chrome installed.

--import does exactly what the FSSAI page's upload does: the customer table is
replaced whole by this file. If the file cannot be read, nothing is replaced.
Run it from cron before send_fssai_reminders to keep that list current.

A download that comes back far smaller than the last one is refused rather than
imported (see SHRINK_LIMIT): a half-finished export would otherwise replace the
whole list with a handful of customers and still look like a good run, dated
today and marked "ERP auto-download". Pass --allow-shrink when the list really
has shrunk that much.
"""
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from pms import erp_download

KEEP_DAYS = 30  # a daily run would otherwise keep every copy forever

# Refuse to replace the list when a download yields less than this share of the
# rows the last one did. A partial export is silent otherwise - the mail simply
# covers a few customers instead of all of them, and nothing looks wrong.
SHRINK_LIMIT = 0.5


class Command(BaseCommand):
    help = 'Sign in to the ERP, export the Customer List to Excel, optionally load it for FSSAI.'

    def add_arguments(self, parser):
        parser.add_argument('--out', help='Folder to save the .xlsx in (default erp_downloads/, beside manage.py).')
        parser.add_argument('--show', action='store_true', help='Show the browser instead of headless.')
        parser.add_argument('--import', dest='do_import', action='store_true',
                            help='Replace the FSSAI reminder customer list with the downloaded file.')
        parser.add_argument('--allow-shrink', dest='allow_shrink', action='store_true',
                            help='Import even if the download has far fewer customers than the last one.')

    def handle(self, *args, out=None, show=False, do_import=False, allow_shrink=False, **opts):
        # NOT under MEDIA_ROOT: everything there is served by URL (config/urls.py),
        # and these sheets carry every customer's phone, GST and PAN numbers.
        folder = Path(out) if out else Path(settings.BASE_DIR) / 'erp_downloads'
        try:
            path = erp_download.download_customer_list(folder, headless=not show,
                                                       log=self.stdout.write)
        except erp_download.ErpError as e:
            raise CommandError(str(e))

        # Keep a dated copy name so a later run does not overwrite it.
        stamped = path.with_name(f'customers_{timezone.localtime():%Y%m%d_%H%M%S}.xlsx')
        path.replace(stamped)
        self.stdout.write(self.style.SUCCESS(f'Downloaded {stamped}'))
        self._prune(folder)

        if do_import:
            self._import(stamped, allow_shrink=allow_shrink)

    def _prune(self, folder):
        """Delete this command's own files older than KEEP_DAYS - only the
        customers_*.xlsx and erp_error_*.png it names, never anything else."""
        import time
        cutoff = time.time() - KEEP_DAYS * 86400
        for pattern in ('customers_*.xlsx', 'erp_error_*.png'):
            for p in folder.glob(pattern):
                if p.stat().st_mtime < cutoff:
                    p.unlink(missing_ok=True)

    def _import(self, path, allow_shrink=False):
        from accounts.moderation import log_activity
        from pms import fssai
        from pms.models import FssaiCustomer, FssaiReminderConfig

        with open(path, 'rb') as f:
            try:
                rows, problems, blank = fssai.read_sheet(f)
            except ValueError as e:
                raise CommandError(f'Downloaded, but not loaded into FSSAI: {e}')
        if not rows:
            raise CommandError('Downloaded, but no customer in it has a readable FSSAI end date - '
                               'FSSAI list left as it was. Does the ERP view show the FSSAI columns?')

        cfg = FssaiReminderConfig.get()
        before = cfg.row_count or 0
        if before and len(rows) < before * SHRINK_LIMIT and not allow_shrink:
            raise CommandError(
                f'Downloaded, but it has only {len(rows)} customers with an FSSAI end date '
                f'against {before} last time - that looks like a part of the export, not all '
                f'of it, so the FSSAI list was left as it was. Check the ERP view, or pass '
                f'--allow-shrink if the list really is this much smaller now.')

        with transaction.atomic():
            FssaiCustomer.objects.all().delete()
            FssaiCustomer.objects.bulk_create([FssaiCustomer(**r) for r in rows], batch_size=1000)
            cfg.file_name = path.name[:255]
            cfg.uploaded_by = 'ERP auto-download'
            cfg.uploaded_at = timezone.now()
            cfg.row_count = len(rows)
            cfg.save()

        log_activity(None, 'created', summary=f'FSSAI customer list loaded from ERP ({len(rows)} rows)',
                     detail={'file': path.name, 'rows': len(rows), 'skipped': len(problems),
                             'no_end_date': blank},
                     object_type='fssai_customers')
        self.stdout.write(self.style.SUCCESS(
            f'Loaded {len(rows)} customers into the FSSAI reminder '
            f'({blank} with no end date, {len(problems)} skipped).'))
