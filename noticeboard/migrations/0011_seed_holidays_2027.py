"""The signed 2027 holiday circular, zone by zone.

Transcribed from the 2027 list exactly as HR issued it: the same ten
columns, thirteen days under each one, the same festival names and the
same dates. The column totals in the circular all read 13 and so does
every list below -- that is the check worth making on a hand transcription,
and it is asserted at the top of ``seed`` so a typo refuses to apply
rather than quietly shortening one state's year.

Two things changed shape since the 2026 list (migration 0002):

* **Head office is its own column now.** It was folded into the north
  zone, and the 2027 circular separates them -- 15 January and 6 March
  are head-office days that the northern states do not take, and 1 May is
  the other way round. So a new ``ho`` zone, rather than making one list
  wrong for both groups.
* **Bihar and Jharkhand share one column.** They stay two zones -- people
  pick their own state and 2026 is already filed that way -- and both are
  given that column's thirteen days.

The 2026 rows are left exactly where they are. A holiday list is a record
of the year it covers, and the dashboard reads by date.
"""
from django.db import migrations


ZONES = [
    ('ho', 'Head Office', 0),
    ('uttarakhand', 'Plant / Uttarakhand', 1),
    ('north', 'UP, MP, HP, J&K, Delhi & Orissa', 2),
    ('south', 'Andhra Pradesh / Telangana / Karnataka', 3),
    ('kerala', 'Kerala', 4),
    ('westzone', 'Gujarat / Rajasthan', 5),
    ('maharashtra', 'Maharashtra / Goa', 6),
    ('tamilnadu', 'Tamil Nadu', 7),
    ('eastzone', 'West Bengal / Assam / NER', 8),
    ('bihar', 'Bihar', 9),
    ('jharkhand', 'Jharkhand', 10),
]

# zone key -> [(date, name, type), ...]  — 13 days each, as the circular totals
HOLIDAYS_2027 = {
    'ho': [
        ('2027-01-15', 'Makar Sankranti / Pongal', 'State'),
        ('2027-01-26', 'Republic Day', 'National'),
        ('2027-02-11', 'Basant Panchami', 'State'),
        ('2027-03-06', 'Maha Shivratri', 'State'),
        ('2027-03-10', 'Eid-ul-Fitr (Ramzan)', 'State'),
        ('2027-03-23', 'Holi', 'State'),
        ('2027-04-15', 'Ram Navami / Bengali New Year Day', 'State'),
        ('2027-08-15', 'Independence Day', 'National'),
        ('2027-08-17', 'Raksha Bandhan', 'State'),
        ('2027-08-25', 'Janmashtami', 'State'),
        ('2027-10-02', 'Mahatma Gandhi Jayanti', 'National'),
        ('2027-10-29', 'Deepawali', 'State'),
        ('2027-10-30', 'Govardhan Pooja', 'State'),
    ],
    'uttarakhand': [
        ('2027-01-26', 'Republic Day', 'National'),
        ('2027-03-06', 'Maha Shivratri', 'State'),
        ('2027-03-10', 'Eid-ul-Fitr (Ramzan)', 'State'),
        ('2027-03-23', 'Holi', 'State'),
        ('2027-07-30', 'Savan Shivratri', 'State'),
        ('2027-07-31', 'Savan Shivratri', 'State'),
        ('2027-08-15', 'Independence Day', 'National'),
        ('2027-08-17', 'Raksha Bandhan', 'State'),
        ('2027-08-25', 'Janmashtami', 'State'),
        ('2027-10-02', 'Mahatma Gandhi Jayanti', 'National'),
        ('2027-10-09', 'Dussehra / Vijayadashami', 'State'),
        ('2027-10-29', 'Deepawali', 'State'),
        ('2027-10-30', 'Govardhan Pooja', 'State'),
    ],
    'north': [
        ('2027-01-26', 'Republic Day', 'National'),
        ('2027-02-11', 'Basant Panchami', 'State'),
        ('2027-03-06', 'Maha Shivratri', 'State'),
        ('2027-03-10', 'Eid-ul-Fitr (Ramzan)', 'State'),
        ('2027-03-23', 'Holi', 'State'),
        ('2027-04-15', 'Ram Navami / Bengali New Year Day', 'State'),
        ('2027-05-01', 'Labour Day', 'State'),
        ('2027-08-15', 'Independence Day', 'National'),
        ('2027-08-17', 'Raksha Bandhan', 'State'),
        ('2027-08-25', 'Janmashtami', 'State'),
        ('2027-10-02', 'Mahatma Gandhi Jayanti', 'National'),
        ('2027-10-29', 'Deepawali', 'State'),
        ('2027-10-30', 'Govardhan Pooja', 'State'),
    ],
    'south': [
        ('2027-01-14', 'Bhogi', 'State'),
        ('2027-01-15', 'Makar Sankranti / Pongal', 'State'),
        ('2027-01-26', 'Republic Day', 'National'),
        ('2027-03-10', 'Eid-ul-Fitr (Ramzan)', 'State'),
        ('2027-03-23', 'Holi', 'State'),
        ('2027-04-07', 'Ugadi', 'State'),
        ('2027-05-01', 'Labour Day', 'State'),
        ('2027-08-15', 'Independence Day', 'National'),
        ('2027-09-04', 'Ganesh / Vinayaka Chaturthi', 'State'),
        ('2027-10-02', 'Mahatma Gandhi Jayanti', 'National'),
        ('2027-10-09', 'Dussehra / Vijayadashami', 'State'),
        ('2027-10-29', 'Deepawali', 'State'),
        ('2027-12-25', 'Christmas', 'State'),
    ],
    'kerala': [
        ('2027-01-15', 'Makar Sankranti / Pongal', 'State'),
        ('2027-01-26', 'Republic Day', 'National'),
        ('2027-03-10', 'Eid-ul-Fitr (Ramzan)', 'State'),
        ('2027-03-23', 'Holi', 'State'),
        ('2027-04-14', 'Bihu / Tamil New Year', 'State'),
        ('2027-05-01', 'Labour Day', 'State'),
        ('2027-08-15', 'Independence Day', 'National'),
        ('2027-09-04', 'Ganesh / Vinayaka Chaturthi', 'State'),
        ('2027-10-02', 'Mahatma Gandhi Jayanti', 'National'),
        ('2027-10-09', 'Dussehra / Vijayadashami', 'State'),
        ('2027-10-29', 'Deepawali', 'State'),
        ('2027-10-30', 'Govardhan Pooja', 'State'),
        ('2027-12-25', 'Christmas', 'State'),
    ],
    'westzone': [
        ('2027-01-15', 'Makar Sankranti / Pongal', 'State'),
        ('2027-01-26', 'Republic Day', 'National'),
        ('2027-03-10', 'Eid-ul-Fitr (Ramzan)', 'State'),
        ('2027-03-23', 'Holi', 'State'),
        ('2027-05-01', 'Labour Day', 'State'),
        ('2027-08-15', 'Independence Day', 'National'),
        ('2027-08-17', 'Raksha Bandhan', 'State'),
        ('2027-08-25', 'Janmashtami', 'State'),
        ('2027-10-02', 'Mahatma Gandhi Jayanti', 'National'),
        ('2027-10-09', 'Dussehra / Vijayadashami', 'State'),
        ('2027-10-29', 'Deepawali', 'State'),
        ('2027-10-30', 'Govardhan Pooja', 'State'),
        ('2027-12-25', 'Christmas', 'State'),
    ],
    'maharashtra': [
        ('2027-01-26', 'Republic Day', 'National'),
        ('2027-03-10', 'Eid-ul-Fitr (Ramzan)', 'State'),
        ('2027-03-23', 'Holi', 'State'),
        ('2027-05-01', 'Labour Day', 'State'),
        ('2027-08-15', 'Independence Day', 'National'),
        ('2027-08-17', 'Raksha Bandhan', 'State'),
        ('2027-08-25', 'Janmashtami', 'State'),
        ('2027-09-04', 'Ganesh / Vinayaka Chaturthi', 'State'),
        ('2027-09-14', 'Anant Chaturdashi', 'State'),
        ('2027-10-02', 'Mahatma Gandhi Jayanti', 'National'),
        ('2027-10-09', 'Dussehra / Vijayadashami', 'State'),
        ('2027-10-29', 'Deepawali', 'State'),
        ('2027-10-30', 'Govardhan Pooja', 'State'),
    ],
    'tamilnadu': [
        ('2027-01-15', 'Makar Sankranti / Pongal', 'State'),
        ('2027-01-16', 'Makar Sankranti / Pongal', 'State'),
        ('2027-01-26', 'Republic Day', 'National'),
        ('2027-02-06', 'Thai No Moon Day', 'State'),
        ('2027-04-14', 'Bihu / Tamil New Year', 'State'),
        ('2027-05-01', 'Labour Day', 'State'),
        ('2027-08-15', 'Independence Day', 'National'),
        ('2027-09-04', 'Ganesh / Vinayaka Chaturthi', 'State'),
        ('2027-10-02', 'Mahatma Gandhi Jayanti', 'National'),
        ('2027-10-08', 'Ayudha Pooja / Navami', 'State'),
        ('2027-10-09', 'Dussehra / Vijayadashami', 'State'),
        ('2027-10-29', 'Deepawali', 'State'),
        ('2027-10-30', 'Govardhan Pooja', 'State'),
    ],
    'eastzone': [
        ('2027-01-26', 'Republic Day', 'National'),
        ('2027-03-23', 'Holi', 'State'),
        ('2027-04-15', 'Ram Navami / Bengali New Year Day', 'State'),
        ('2027-05-01', 'Labour Day', 'State'),
        ('2027-08-15', 'Independence Day', 'National'),
        ('2027-10-02', 'Mahatma Gandhi Jayanti', 'National'),
        ('2027-10-06', 'Saptami', 'State'),
        ('2027-10-07', 'Durga Ashtami', 'State'),
        ('2027-10-08', 'Ayudha Pooja / Navami', 'State'),
        ('2027-10-09', 'Dussehra / Vijayadashami', 'State'),
        ('2027-10-13', 'Lakshmi Puja', 'State'),
        ('2027-10-29', 'Deepawali', 'State'),
        ('2027-12-25', 'Christmas', 'State'),
    ],
    'bihar': [
        ('2027-01-26', 'Republic Day', 'National'),
        ('2027-03-10', 'Eid-ul-Fitr (Ramzan)', 'State'),
        ('2027-03-23', 'Holi', 'State'),
        ('2027-04-15', 'Ram Navami / Bengali New Year Day', 'State'),
        ('2027-05-01', 'Labour Day', 'State'),
        ('2027-05-17', 'Eid-ul-Zuha (Bakrid)', 'State'),
        ('2027-08-15', 'Independence Day', 'National'),
        ('2027-08-25', 'Janmashtami', 'State'),
        ('2027-10-02', 'Mahatma Gandhi Jayanti', 'National'),
        ('2027-10-09', 'Dussehra / Vijayadashami', 'State'),
        ('2027-10-29', 'Deepawali', 'State'),
        ('2027-11-03', 'Chhath Puja', 'State'),
        ('2027-11-04', 'Chhath Puja', 'State'),
    ],
    'jharkhand': [
        ('2027-01-26', 'Republic Day', 'National'),
        ('2027-03-10', 'Eid-ul-Fitr (Ramzan)', 'State'),
        ('2027-03-23', 'Holi', 'State'),
        ('2027-04-15', 'Ram Navami / Bengali New Year Day', 'State'),
        ('2027-05-01', 'Labour Day', 'State'),
        ('2027-05-17', 'Eid-ul-Zuha (Bakrid)', 'State'),
        ('2027-08-15', 'Independence Day', 'National'),
        ('2027-08-25', 'Janmashtami', 'State'),
        ('2027-10-02', 'Mahatma Gandhi Jayanti', 'National'),
        ('2027-10-09', 'Dussehra / Vijayadashami', 'State'),
        ('2027-10-29', 'Deepawali', 'State'),
        ('2027-11-03', 'Chhath Puja', 'State'),
        ('2027-11-04', 'Chhath Puja', 'State'),
    ],
}


def seed(apps, schema_editor):
    """Add 2027 and bring the zone list up to the new circular.

    Idempotent on purpose: it is ``get_or_create`` on the same three fields the
    model's unique constraint uses, so re-running it -- or applying it on an
    install where somebody already typed a day in by hand -- adds nothing twice.
    """
    for key, days in HOLIDAYS_2027.items():
        assert len(days) == 13, f'{key} has {len(days)} days, the circular says 13'

    Zone = apps.get_model('noticeboard', 'HolidayZone')
    Holiday = apps.get_model('noticeboard', 'Holiday')

    for key, label, order in ZONES:
        zone, created = Zone.objects.get_or_create(
            key=key, defaults={'label': label, 'sort_order': order})
        if not created:
            # The 2027 circular renames two of them and reorders the list.
            zone.label = label
            zone.sort_order = order
            zone.save(update_fields=['label', 'sort_order'])
        for date, name, kind in HOLIDAYS_2027.get(key, []):
            Holiday.objects.get_or_create(
                zone=zone, date=date, name=name, defaults={'type': kind})


def unseed(apps, schema_editor):
    """Take 2027 back out and leave 2026 alone.

    The zones themselves are not deleted -- ``ho`` aside, every one of them
    carries 2026 rows, and dropping a zone cascades to them.
    """
    Holiday = apps.get_model('noticeboard', 'Holiday')
    Holiday.objects.filter(date__year=2027).delete()
    apps.get_model('noticeboard', 'HolidayZone').objects.filter(
        key='ho', holidays__isnull=True).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('noticeboard', '0010_clean_echoed_summaries'),
    ]

    operations = [migrations.RunPython(seed, unseed)]
