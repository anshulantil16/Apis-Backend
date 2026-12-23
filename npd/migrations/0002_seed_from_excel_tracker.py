"""Seed the tracker with the NPD team's Excel tracker, status as of 19-11-26.

The six update columns become dated history. The sheet never recorded which
stage each note was written at, so those rows carry no stage (phase=None).
Runs only on an empty table, so it never duplicates or overwrites anything.
"""
from datetime import date

from django.db import migrations

ROWS = [{'sr': 1,
  'start_date': '2025-01-02',
  'product': '250g, 500g & 1kg Honey PET bottle Development',
  'pm_category': 'PET Bottle with existing',
  'sku': '500g & 1kg Honey PET bottle development with existing 63mm & 83mm screw cap',
  'details': 'New bottle family to be developed same as organic honey bottle',
  'phase': 3,
  'done': False,
  'updates': [('2026-05-05',
               'Bottle samples are received and shared with Vikas Sir for design patent. Once documentation '
               'is done, we will proceed with mold development with marketing approval.'),
              ('2026-06-11',
               'Bottle samples are shared with Vikas Sir for design patent. Once documentation is done, we '
               'will proceed with mold development with marketing approval.'),
              ('2026-08-03',
               '500g and 1kg bottle samples have been shared with Vikas Sir for design registration. The '
               'registration process is currently in progress. Upon completion of the registration, mold '
               'development will commence after receiving approval from the Marketing team. 250g SKU has '
               'also been added to this category.'),
              ('2026-09-07',
               '250g, 500g and 1kg bottle samples have been shared with Vikas Sir for design registration. '
               'The registration process is currently in progress.'),
              ('2026-10-27',
               '250g, 500g and 1kg bottle samples have been shared with Vikas Sir for design registration. '
               'The registration process is currently in progress.'),
              ('2026-11-19',
               '250g, 500g and 1kg bottle samples have been shared with Vikas Sir for design registration. '
               'The registration process is currently in progress.')]},
 {'sr': 2,
  'start_date': '2025-12-23',
  'product': '500g & 250g Dates Pouch size optimization',
  'pm_category': 'Pouch',
  'sku': 'All',
  'details': 'To reduce cost',
  'phase': 3,
  'done': False,
  'updates': [('2026-05-05',
               '250g & 500g new pouches line trial is successful. KLD shared with marketing team on 10th '
               'April. Waiting for final artwork.'),
              ('2026-06-11',
               'Artwork for the 250g and 500g Royal Zahidi & Iraqi dates pouches has been prepared on the '
               'updated KLD. Digital proof has been approved, cylinder proof expected to receive by 15 June. '
               'Similarly, the artwork for the other dates SKUs is also under update.'),
              ('2026-08-03',
               '250g and 500g Royal Zahidi & 500g Iraqi dates pouches have been delivered at factory. '
               'Shahenshah 500g and Arabian Pearl dates 250g & 500g digital proof approved. Cylinder proof '
               'is expected to receive by 04-Aug.'),
              ('2026-09-07',
               'Royal Zahidi & Iraqi dates, Arabian Pearl is completed. Shahenshah Dates Pouch printing was '
               'scheduled at MSA on 1st September but was stopped due to an error in the cylinder. The new '
               'cylinder proof was received on 7th September and has been approved. Now proofing is '
               'scheduled for today.'),
              ('2026-10-27',
               'All dates pouches are implemented except Select date 500g. Artwork approved, digital proof '
               'is awaited.'),
              ('2026-11-19',
               'All dates pouches are implemented except Select date 500g. Artwork approved, digital proof '
               'is awaited.')]},
 {'sr': 3,
  'start_date': '2026-07-30',
  'product': 'Himalaya Honey 15g',
  'pm_category': 'All PM',
  'sku': '15g',
  'details': 'Cost optimization of 15g honey packaging material',
  'phase': 5,
  'done': True,
  'updates': [('2026-08-03',
               'For cost optimisation:\n'
               '- Working on Wad structure\n'
               '- Developing tray on different substrates\n'
               '- Developing 3 ply carton in revised specification and will conduct transit trial for '
               'results.'),
              ('2026-09-07',
               'For cost optimisation:\n'
               '- Wad trial passed - 0.1 paisa saving/bottle\n'
               '- Tray sample with shrink sleeve approved by marketing team - 0.014 paisa/bottle saving\n'
               '- Developed 3 ply carton in revised specification was failed in transit trial\n'
               '  1. Reached safely at Hyderabad location (FTL)\n'
               '  2. Reached safely at Bangalore location (PL)'),
              ('2026-10-27',
               'For cost optimisation:\n'
               '- Wad trial passed - 0.1 paisa saving/bottle\n'
               '- Tray sample with shrink sleeve approved by marketing team - 0.014 paisa/bottle saving\n'
               'Mail sent to purchase team for procurement of material as per their planning.'),
              ('2026-11-19', 'Done')]},
 {'sr': 4,
  'start_date': '2026-07-30',
  'product': 'Honey tray 15g, 20g & 50g - Staple pin removal',
  'pm_category': '15g, 20g & 50g Tray',
  'sku': '15g, 20g & 50g',
  'details': 'Staple pin removal from tray as per FSSAI directive',
  'phase': 5,
  'done': True,
  'updates': [('2026-08-03',
               'Developed 2 tray options to replace the existing tray. Tray samples were shared with the '
               'Production team for a line trial, and approval has been received from them.'),
              ('2026-09-07',
               'Tray samples were shared with the Production team for a line trial, and approval has been '
               'received from them. Revised costing of tray with increased height due to locking pattern '
               'inclusion, shared with marketing team for approval.'),
              ('2026-10-27',
               'Revised tray sample in 400 GSM grey back board is approved and marketing has given the '
               'approval on costing. Mail sent to purchase team for procurement of material as per their '
               'planning.'),
              ('2026-11-19', 'Done')]},
 {'sr': 5,
  'start_date': '2026-09-18',
  'product': '220g/225g squeezy honey - family extension',
  'pm_category': 'Squeezy PET bottle',
  'sku': '220/225g',
  'details': 'Extension in squeezy family - similar to existing 400g squeezy bottle',
  'phase': 3,
  'done': False,
  'updates': [('2026-09-07',
               'Cost saving of 8 paisa/bottle. Carton is under transit trial.\n'
               '- No damage in carton is observed at Hyderabad location.\n'
               '- Carton is now under transit to Bangalore location.'),
              ('2026-10-27',
               'The drawing has been prepared for a 220g/225g PET bottle, with a design similar to the '
               'existing 400 g bottle. The prototype has been developed and shared with the Marketing team '
               'for approval.'),
              ('2026-11-19',
               'The drawing has been prepared for a 220g/225g PET bottle, with a design similar to the '
               'existing 400 g bottle. The prototype has been developed and shared with the Marketing '
               'team.')]},
 {'sr': 6,
  'start_date': '2026-10-23',
  'product': 'Masala dates 40g - carton size reduction from 30 ladi to 18 ladi',
  'pm_category': 'Carton',
  'sku': '40g',
  'details': 'Carton size reduction from 30 ladi to 18 ladi',
  'phase': 3,
  'done': False,
  'updates': [('2026-10-27',
               'Carton sample is prepared for fitment check. After approval from factory QC team will '
               'implement the same.'),
              ('2026-11-19',
               'Carton fitment trial is done. Artwork is shared with purchase team. Carton will receive by '
               '26-11-26.')]},
 {'sr': 7,
  'start_date': '2026-10-28',
  'product': 'Apis Himalaya Honey 250g with Display Board',
  'pm_category': 'New SKU for single time',
  'sku': '250g',
  'details': 'New SKU for single time with display board.',
  'phase': 5,
  'done': False,
  'updates': [('2026-10-27', 'Working on carton development'), ('2026-11-19', 'Production is in process')]}]


def seed(apps, schema_editor):
    Product = apps.get_model('npd', 'NpdProduct')
    Update = apps.get_model('npd', 'NpdUpdate')
    if Product.objects.exists():
        return
    for r in ROWS:
        p = Product.objects.create(
            sr=r['sr'], start_date=date.fromisoformat(r['start_date']), product=r['product'],
            pm_category=r['pm_category'], sku=r['sku'], details=r['details'],
            phase=r['phase'], done=r['done'])
        for on, note in r['updates']:
            Update.objects.create(product=p, phase=None, note=note, by_name='NPD tracker (Excel)',
                                  on_date=date.fromisoformat(on))


class Migration(migrations.Migration):

    dependencies = [
        ('npd', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(seed, migrations.RunPython.noop),
    ]
