"""NPD Master Tracker — new products and the stage each one has reached.

A product sits at one of six stages (`PHASES`). Its designated employee
(`owner`) updates it: a note on where it stands, and optionally "this stage
is complete", which moves it on to the next stage. Completing the last stage
marks it done. Every update is kept (`NpdUpdate`), append-only, so the card's
"latest update" and the whole history come from the same rows.
"""
from django.db import models

from accounts.models import PortalUser

# The eleven stages of the NPD Product Development Process Roadmap, in order.
# Must match PHASES in the frontend's npd/npdData.ts -- same order, same count.
# Stages can be worked and completed in any order (see mark_complete).
PHASES = [
    'Product Brief for Marketing',
    'Manufacturing Mode Division',
    'Feasibility Choice',
    'Recipe Finalization',
    'CLT (Central Location Test)',
    'Lab Test',
    'Packaging Development',
    'Artwork Development & Finalization',
    'Costing Finalization',
    'Launch Readiness',
    'Final Production',
]
LAST_PHASE = len(PHASES) - 1

# The dropdown on each stage's "Add" form: that stage's activities, as the
# roadmap lists them. One list per stage, same order as PHASES. The server
# accepts only what is listed here, and the frontend reads them from the
# list endpoint, so this is the one place to change them.
STAGE_STATUSES = [
    ['Product name', 'SKU', 'Benchmark', 'Price target', 'Initial quantity',
     'Channel - MT / GT', 'Timeline', 'Packaging type'],
    ['In-house', 'Third-party'],
    ['Machine availability', 'Availability of RM and ingredients', 'Packaging feasibility',
     'Tentative cost working for RM and PM'],
    ['Sample development', 'Internal sensory', 'Specification', 'Approval for recipe finalization'],
    ['External sensory', 'Changes as per CLT report'],
    ['N.I. testing', 'Shelf-life study'],
    # Packaging Development: the level (Primary / Secondary / Tertiary) is
    # asked first and stored apart (pack_level), so the same activities serve
    # all three; the form shows "Secondary packaging - Pack size" and so on.
    ['Packaging - Finalization of packaging material',
     'Packaging - Pack size', 'Packaging - Pack type',
     'Dummy sample for approval', 'Live trial and transit trial'],
    ['BOP and KLD submission', 'Artwork received', 'Legal and plant approval of artwork',
     'Final artwork submission to Purchase',
     'Soft copy of digital proof received - A/R',
     'Chromalin received - A/R', 'Final print proof received - A/R', 'Online proofing'],
    ['Circulate to concerned departments', 'Concept note circulation'],
    ['Complete BOM availability', 'PM specification handover', 'Product specification handover',
     'SOP handover'],
    ['Commercial run under NPD observation', 'Product handover to plant team'],
]
assert len(STAGE_STATUSES) == len(PHASES)

# Packaging Development asks one more thing first: which level of packaging
# the update is about. Only that stage; everywhere else it stays blank.
PACK_LEVEL_STAGE = PHASES.index('Packaging Development')
PACK_LEVELS = ['Primary', 'Secondary', 'Tertiary']

# Artwork Development & Finalization: these three proofs are accepted or
# rejected. A rejection starts a day count that runs until the same proof is
# accepted (see views._proofs).
PROOF_STAGE = PHASES.index('Artwork Development & Finalization')
PROOF_STATUSES = ['Soft copy of digital proof received - A/R',
                  'Chromalin received - A/R', 'Final print proof received - A/R']
assert all(x in STAGE_STATUSES[PROOF_STAGE] for x in PROOF_STATUSES)
DECISIONS = ['accept', 'reject']

# The Add-product form's two dropdowns. The server accepts only these, and the
# frontend reads them from the list endpoint, so this is the one place to
# change them. Categories are the product lines on the intranet's own
# product showcase (IntranetHomeShared.tsx).
BRANDS = ['Apis', 'Misk', 'Nutrasip']
CATEGORIES = ['Jam', 'Honey', 'Dates', 'Ginger Garlic Paste', 'Corn Flakes',
              'Vermicelli', 'Green Tea', 'Saffron', 'Mouth Freshener']


class NpdProduct(models.Model):
    sr = models.PositiveIntegerField(default=0)
    start_date = models.DateField()
    product = models.CharField(max_length=300)
    pm_category = models.CharField(max_length=200, blank=True)   # shown as "Packaging type"
    # An existing product being changed, or a new one. Blank on products
    # added before the question was asked -- not guessed for them.
    PRODUCT_TYPES = [('existing', 'Existing'), ('new', 'New')]
    product_type = models.CharField(max_length=10, choices=PRODUCT_TYPES, blank=True)
    sku = models.CharField(max_length=300, blank=True)
    # Brand and category from BRANDS / CATEGORIES, and a free-text version.
    # Blank on products added before the form asked for them.
    brand = models.CharField(max_length=30, blank=True)
    category = models.CharField(max_length=60, blank=True)
    version = models.CharField(max_length=50, blank=True)
    details = models.TextField(blank=True)
    # Stages can be completed in ANY order (stage 5 before stage 4). Which
    # ones are complete is `completed`; `phase` and `done` are derived from
    # it by mark_complete() and kept as columns only so lists can filter.
    phase = models.PositiveSmallIntegerField(default=0)     # first stage not complete
    done = models.BooleanField(default=False)               # every stage complete
    completed = models.JSONField(default=list, blank=True)  # sorted stage indexes
    # Removed from the tracker once done: kept, shown only in the Done tab.
    # Only a finished product can be removed, and it can be put back.
    removed_at = models.DateTimeField(null=True, blank=True)
    removed_by = models.CharField(max_length=200, blank=True)
    # Stopped mid-way by the HOD: 'hold' (paused, can be resumed) or 'dropped'
    # (abandoned, kept for the record and can be restored). Blank = running.
    # Only a product not yet done can be stopped; a stopped one takes no updates.
    halt = models.CharField(max_length=10, blank=True, choices=[('hold', 'On hold'), ('dropped', 'Dropped')])
    halted_at = models.DateTimeField(null=True, blank=True)
    halted_by = models.CharField(max_length=200, blank=True)
    halt_reason = models.CharField(max_length=500, blank=True)
    # The one employee who updates this product. A superadmin can too.
    owner = models.ForeignKey(PortalUser, null=True, blank=True, on_delete=models.SET_NULL,
                              related_name='npd_products')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['sr', 'id']

    def __str__(self):
        return f'{self.sr}. {self.product}'

    # -- who may do what --------------------------------------------------
    # Seeing a product: the NPD HOD and super admins, its assigned person
    # (owner), and anyone the HOD gave View or Edit rights (NpdAccess).
    # Writing: owner, NPD HOD, super admin, or Edit rights -- for the whole product, or
    # only the stages ticked on the grant. Brief details are about the whole
    # product, so they need whole-product rights (can_update).

    def _grant(self, user):
        return next((a for a in self.access.all() if a.user_id == user.id), None)

    def can_see(self, user):
        if not (user and user.is_active):
            return False
        return can_manage(user) or self.owner_id == user.id or self._grant(user) is not None

    def edit_stages(self, user):
        """The stages this person may write at (a set; empty = none)."""
        if not (user and user.is_active):
            return set()
        # The NPD HOD (and super admins) can edit every product, whoever it is assigned to.
        if self.owner_id == user.id or can_manage(user):
            return set(range(len(PHASES)))
        g = self._grant(user)
        if not g or g.level != 'edit':
            return set()
        return set(g.stages) if g.stages else set(range(len(PHASES)))

    def can_update(self, user):
        """Whole-product rights: every stage, and brief details."""
        return len(self.edit_stages(user)) == len(PHASES)

    def can_update_stage(self, user, stage):
        return stage in self.edit_stages(user)

    def mark_complete(self, stage):
        """Complete one stage, whatever its order, and re-derive where the
        product is: at the first stage not yet complete, done when none is
        left. The caller saves."""
        self.completed = sorted(set(self.completed or []) | {stage})
        left = [i for i in range(len(PHASES)) if i not in self.completed]
        self.done = not left
        self.phase = left[0] if left else LAST_PHASE


class NpdUpdate(models.Model):
    """One status update. Never edited or deleted.

    `kind` says which form wrote it:
      update -- the Update form: where the product stands now, and
                optionally "stage complete" (moves it on);
      stage  -- the Add form on a stage's popup: stage details plus a Status
                from that stage's dropdown (STAGE_STATUSES); moves nothing;
      brief  -- the Add form on View details: a brief note about the product
                as a whole, with no stage;
      progress -- the Update form: details against a stage picked from a
                dropdown, no activity. Shown in View details only, never in
                the stage popups; its tick box can complete the stage."""
    KINDS = [('update', 'Update'), ('stage', 'Stage details'), ('brief', 'Brief details'),
             ('progress', 'Update')]

    product = models.ForeignKey(NpdProduct, on_delete=models.CASCADE, related_name='updates')
    kind = models.CharField(max_length=10, choices=KINDS, default='update')
    status = models.CharField(max_length=100, blank=True)
    # Primary / Secondary / Tertiary -- Packaging Development only.
    pack_level = models.CharField(max_length=10, blank=True)
    # accept / reject -- the three proofs at Artwork Development only.
    decision = models.CharField(max_length=10, blank=True)
    # The stage the product was at when this was written. Null for the
    # history imported from the Excel tracker, which did not record it.
    phase = models.PositiveSmallIntegerField(null=True, blank=True)
    note = models.TextField()
    # True when this update completed the stage and moved the product on.
    completed_stage = models.BooleanField(default=False)
    by = models.ForeignKey(PortalUser, null=True, blank=True, on_delete=models.SET_NULL,
                           related_name='npd_updates')
    by_name = models.CharField(max_length=200, blank=True)
    # The review date the note is for (the Excel tracker's column dates),
    # or the day it was written.
    on_date = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['on_date', 'id']


class NpdManager(models.Model):
    """Someone who runs the tracker without being a super admin -- the HOD.
    They add products, choose who may update each one, and remove finished
    ones. Named by a super admin from the page; they still need NPD Master
    Tracker granted to open it at all. Updating a product stays with its
    designated person (and super admins)."""
    user = models.OneToOneField(PortalUser, on_delete=models.CASCADE, related_name='npd_manager')
    added_by = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['id']


class NpdAccess(models.Model):
    """Rights the NPD HOD gave one person on one product. View lets them see
    it; Edit lets them write -- at every stage when `stages` is empty, else
    only at the stages listed. Without a row (and not owner / HOD / super
    admin) the product is not shown to them at all."""
    LEVELS = [('view', 'View'), ('edit', 'Edit')]
    product = models.ForeignKey(NpdProduct, on_delete=models.CASCADE, related_name='access')
    user = models.ForeignKey(PortalUser, on_delete=models.CASCADE, related_name='npd_access')
    level = models.CharField(max_length=5, choices=LEVELS, default='view')
    stages = models.JSONField(default=list, blank=True)   # edit only; [] = the whole product
    granted_by = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['id']
        constraints = [models.UniqueConstraint(fields=['product', 'user'], name='npd_access_once')]


def is_hod(user):
    """An NPD HOD (not merely a super admin) who can still open the tracker."""
    if not (user and user.is_active):
        return False
    from accounts.models import AppKey
    return user.can_open(AppKey.NPD_TRACKER) and NpdManager.objects.filter(user=user).exists()


def can_manage(user):
    """Super admin, someone granted "NPD Tracker - full access" in the Admin
    Console, or an NPD HOD who can still open the tracker. All three see and
    edit every product and do what the HOD does; only the HOD may Reset."""
    if not (user and user.is_active):
        return False
    if user.is_superadmin:
        return True
    from accounts.models import AppKey
    if user.can_open(AppKey.NPD_FULL):
        return True
    return user.can_open(AppKey.NPD_TRACKER) and NpdManager.objects.filter(user=user).exists()


# Stages that take attachments (photos, PDFs, decks), by stage name so the
# list survives a reorder of PHASES.
ATTACH_STAGES = [PHASES.index(n) for n in (
    'Recipe Finalization', 'CLT (Central Location Test)', 'Lab Test',
    'Packaging Development', 'Artwork Development & Finalization', 'Costing Finalization',
)]
# Allowed extensions and the bytes each file must open with. pptx is a zip.
ATTACH_MAGIC = {
    'jpg': [b'\xff\xd8\xff'], 'jpeg': [b'\xff\xd8\xff'],
    'png': [b'\x89PNG\r\n\x1a\n'],
    'pdf': [b'%PDF'],
    'pptx': [b'PK\x03\x04'],
}
ATTACH_MAX_BYTES = 25 * 1024 * 1024


def _attach_path(instance, filename):
    # Never served from /media/ (config/urls.py blocks media/npd/); read
    # through NpdAttachmentFileView, which checks the caller may see the product.
    import uuid
    ext = filename.rsplit('.', 1)[-1].lower()
    return f'npd/{instance.product_id}/{uuid.uuid4().hex}.{ext}'


class NpdAttachment(models.Model):
    """A file attached to one stage of one product."""
    product = models.ForeignKey(NpdProduct, on_delete=models.CASCADE, related_name='attachments')
    phase = models.PositiveSmallIntegerField()
    # The stage update it was attached with; null for a file attached on its own.
    update = models.ForeignKey(NpdUpdate, null=True, blank=True, on_delete=models.CASCADE,
                               related_name='attachments')
    file = models.FileField(upload_to=_attach_path, max_length=255)
    name = models.CharField(max_length=255)          # the name it was uploaded with
    size = models.PositiveIntegerField(default=0)
    by = models.ForeignKey(PortalUser, null=True, blank=True, on_delete=models.SET_NULL,
                           related_name='npd_attachments')
    by_name = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'id']


def _drop_file(sender, instance, **kwargs):
    # A product removed (or a Reset) cascades here; take the file with the row.
    if instance.file:
        instance.file.delete(save=False)


models.signals.post_delete.connect(_drop_file, sender=NpdAttachment)
