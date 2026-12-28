"""Pull the Daily News feeds, meant to run on a schedule.

A plain management command driven by cron, for the same reason sync_hrms is
one: Celery was tried on this project and abandoned after repeated broker
problems with gunicorn's forked workers, and running one job a day is not
worth bringing that back.

Usage, once each morning before people arrive:
    crontab -e
    30 7 * * *  cd /var/www/html/apis-qa/backend && ./venv/bin/python manage.py fetch_news >> /var/log/apis-news.log 2>&1

Exits 0 even when a feed fails. A publisher being down is not something to
page anyone about at 7:30am, and the run's own output says what happened; the
same detail is on each source row in Admin Console, which is where somebody
would actually look.
"""
from django.core.management.base import BaseCommand

from noticeboard.models import NewsSource
from noticeboard.newsfeed import fetch_all, purge_old


class Command(BaseCommand):
    help = 'Fetch the Daily News strip from its configured feeds.'

    def handle(self, *args, **opts):
        if not NewsSource.objects.filter(is_active=True).exists():
            # Still sweep. Turning every feed off is exactly when old stories
            # would otherwise sit on the dashboard forever, because the only
            # thing that ever deletes them used to run at the end of a fetch.
            gone = purge_old()
            self.stdout.write(self.style.WARNING(
                'No active news sources are set up - nothing to fetch. '
                'Add one in Admin Console > Dashboard Content > Daily News.'))
            if gone:
                self.stdout.write(f'{gone} old stor{"y" if gone == 1 else "ies"} removed.')
            return

        results = fetch_all()
        added = sum(r['added'] for r in results)
        failed = [r for r in results if r['error']]

        for r in results:
            if r['error']:
                self.stdout.write(self.style.WARNING(
                    f"  {r['source']}: {r['error']}"))
            else:
                self.stdout.write(
                    f"  {r['source']}: {r['found']} in feed, {r['added']} new")

        line = f'{added} new stor{"y" if added == 1 else "ies"} from {len(results)} source(s)'
        if failed:
            line += f', {len(failed)} source(s) failed'
        self.stdout.write(self.style.SUCCESS(line))

        # Say what actually happened. This line used to read "waiting for
        # approval unless the source publishes automatically", which after the
        # seeded feeds were switched to publish was the opposite of the truth
        # for every story it was printed about.
        live = sum(r['published'] for r in results)
        held = sum(r['waiting'] for r in results)
        if live:
            self.stdout.write(f'{live} went straight to the dashboard. '
                              f'Remove any you do not want in Admin Console '
                              f'> Dashboard Content > Daily News.')
        if held:
            self.stdout.write(f'{held} waiting for approval in Admin Console.')
