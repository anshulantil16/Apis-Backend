"""NPD Master Tracker API.

    GET   /api/npd/products/                 every product, its history, and what the caller may do
    POST  /api/npd/products/                 add a product (HOD or super admin); brand, category and
                                             ownerId (who may update it) are required
    PATCH /api/npd/products/<id>/            set the designated employee (HOD or super admin)
    POST  /api/npd/products/<id>/updates/    a status update; {"note", "complete", "phase"}
    POST  /api/npd/products/<id>/stages/<n>/ stage details + status at stage n; {"note", "status", "packLevel", "decision"}
    POST  /api/npd/products/<id>/briefs/     brief details about the product; {"note"}
    POST  /api/npd/products/<id>/remove/     move a DONE product to the Done tab, or back; {"removed"} (HOD or super admin)
    POST  /api/npd/products/<id>/halt/       hold or drop a product mid-way, or resume it; {"halt", "reason"} (HOD or super admin)
    POST/DELETE /api/npd/products/<id>/access/  view / edit rights for one person; {"userId", "level", "stages"} (HOD or super admin)
    POST  /api/npd/products/<id>/stages/<n>/files/   attach a file at stage n (multipart "file"; jpg, png, pdf, pptx;
                                             optional "updateId" = an update at that stage it belongs to)
    GET/DELETE /api/npd/products/<id>/files/<fid>/    download / remove an attachment
    POST  /api/npd/reset/                    remove every product, update and right; {"confirm": "RESET"} (NPD HOD only)
    GET   /api/npd/employees/?search=     every employee from the punch-in API, for the Rights picker (HOD or super admin)
    GET   /api/npd/people/?search=           people the HOD or a super admin may designate
    POST/DELETE /api/npd/managers/           name or remove an NPD HOD; {"userId"} (super admin)

Adding products, choosing who updates each one and removing finished ones is
for super admins and the NPD HODs (NpdManager, named by a super admin).

Everything needs NPD Master Tracker granted from Admin Console. A product is
shown only to the HOD, super admins, its designated employee and people the
HOD gave View / Edit rights (NpdAccess). Writing needs the designated
employee, a super admin, or Edit rights -- whole product, or chosen stages. Who the
caller is comes from their session token only — nothing in a request body
names the actor.

An update always applies to the stage the product is at NOW, decided here.
The client sends the stage it was looking at (`phase`) only so that a form
left open while someone else moved the product is refused instead of
silently landing on the wrong stage.
"""
from datetime import date

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import status as http
from rest_framework.response import Response

from accounts.auth import PortalScopedAPIView, require_app
from accounts.models import AppKey, PortalUser
from accounts.moderation import log_activity

from . import employees, notify
from .models import (ATTACH_MAGIC, ATTACH_MAX_BYTES, ATTACH_STAGES, NpdAttachment, BRANDS, CATEGORIES, DECISIONS, LAST_PHASE, PACK_LEVEL_STAGE, PACK_LEVELS, PHASES,
                     PROOF_STAGE, PROOF_STATUSES, STAGE_STATUSES, NpdAccess, NpdManager, NpdProduct, NpdUpdate,
                     can_manage, is_hod)

MAX_NOTE = 4000


def _person(u):
    if not u:
        return None
    return {'id': u.id, 'name': u.name, 'designation': u.designation, 'department': u.department}


def _proofs(updates):
    """Where each accept/reject proof stands, worked out from its entries.

    A rejection opens a count; it runs until that proof is accepted. Days are
    calendar days between the first rejection of the open round and the
    acceptance -- or today, while it is still rejected."""
    today = timezone.localdate()
    out = []
    for name in PROOF_STATUSES:
        rows = sorted((u for u in updates if u.phase == PROOF_STAGE and u.status == name
                       and u.decision in DECISIONS), key=lambda u: (u.on_date, u.id))
        rejected_on = None      # first rejection not yet followed by an acceptance
        last = None
        rounds = 0              # rejections in all
        for u in rows:
            if u.decision == 'reject':
                rounds += 1
                if rejected_on is None:
                    rejected_on = u.on_date
                last = {'state': 'rejected', 'rejectedOn': rejected_on.isoformat(),
                        'acceptedOn': None, 'days': (today - rejected_on).days}
            else:
                last = {'state': 'accepted',
                        'rejectedOn': rejected_on.isoformat() if rejected_on else None,
                        'acceptedOn': u.on_date.isoformat(),
                        'days': (u.on_date - rejected_on).days if rejected_on else 0}
                rejected_on = None
        out.append({'status': name, 'rejections': rounds,
                    **(last or {'state': 'pending', 'rejectedOn': None, 'acceptedOn': None, 'days': 0})})
    return out


def _product(p, viewer, manage=None):
    updates = list(p.updates.all())
    if manage is None:
        manage = can_manage(viewer)
    # A held or dropped product takes no writing from anybody.
    edit = [] if p.halt else sorted(p.edit_stages(viewer))
    extra = {'access': [{**_person(a.user), 'level': a.level, 'stages': sorted(a.stages or [])}
                        for a in p.access.all()]} if manage else {}
    return {
        **extra,
        'editStages': edit,
        'id': p.id, 'sr': p.sr, 'startDate': p.start_date.isoformat(),
        'product': p.product, 'pmCategory': p.pm_category, 'sku': p.sku, 'details': p.details,
        'productType': p.product_type,
        'brand': p.brand, 'category': p.category, 'version': p.version,
        'phase': p.phase, 'done': p.done, 'completedStages': p.completed or [],
        'removed': p.removed_at is not None,
        'removedOn': timezone.localtime(p.removed_at).date().isoformat() if p.removed_at else None,
        'removedBy': p.removed_by,
        'halt': p.halt,
        'haltedOn': timezone.localtime(p.halted_at).date().isoformat() if p.halted_at else None,
        'haltedBy': p.halted_by, 'haltReason': p.halt_reason,
        'owner': _person(p.owner),
        'canUpdate': p.can_update(viewer) and not p.halt,   # a held or dropped product takes no updates
        'updates': [{
            'id': u.id, 'kind': u.kind, 'phase': u.phase, 'note': u.note, 'status': u.status,
            'packLevel': u.pack_level, 'decision': u.decision,
            'completedStage': u.completed_stage,
            'by': u.by_name, 'onDate': u.on_date.isoformat(),
        } for u in updates],
        'proofs': _proofs(updates),
        'attachStages': ATTACH_STAGES,
        'attachments': [{
            'id': a.id, 'phase': a.phase, 'updateId': a.update_id, 'name': a.name, 'size': a.size, 'by': a.by_name,
            'onDate': timezone.localtime(a.created_at).date().isoformat(),
            # The uploader, or anyone who runs the tracker, may remove one.
            'canDelete': not p.halt and not p.removed_at and (manage or (a.by_id == viewer.id
                                                                         and p.can_update_stage(viewer, a.phase))),
        } for a in p.attachments.all()],
    }


def _err(msg, code=http.HTTP_400_BAD_REQUEST):
    return Response({'error': msg}, status=code)


def _designatable(user_id):
    """An active person who can sign in and has the tracker granted, or an error."""
    try:
        u = PortalUser.objects.get(pk=int(user_id))
    except (TypeError, ValueError, PortalUser.DoesNotExist):
        return None, 'That person is not in the directory.'
    if not u.can_sign_in:
        return None, f'{u.name} cannot sign in to the intranet, so could not update anything.'
    if not u.can_open(AppKey.NPD_TRACKER):
        return None, (f'{u.name} does not have NPD Master Tracker. '
                      'Grant it in Admin Console first, then designate them.')
    return u, None


class NpdProductListView(PortalScopedAPIView):
    def get(self, request):
        user, err = require_app(request, AppKey.NPD_TRACKER)
        if err:
            return err
        rows = NpdProduct.objects.select_related('owner').prefetch_related('updates', 'access__user', 'attachments')
        manage = can_manage(user)
        if not manage:
            # Only what this person was given: assigned to them, or View / Edit rights.
            rows = rows.filter(Q(owner=user) | Q(access__user=user)).distinct()
        return Response({
            'phases': PHASES,
            'stageStatuses': STAGE_STATUSES,
            'packLevelStage': PACK_LEVEL_STAGE, 'packLevels': PACK_LEVELS,
            'proofStage': PROOF_STAGE, 'proofStatuses': PROOF_STATUSES,
            'brands': BRANDS, 'categories': CATEGORIES,
            'canManage': can_manage(user),
            'canSetManagers': user.is_superadmin,
            'canReset': is_hod(user),
            'managers': [_person(m.user) for m in NpdManager.objects.select_related('user')],
            'products': [_product(p, user, manage) for p in rows],
        })

    def post(self, request):
        user, err = require_app(request, AppKey.NPD_TRACKER)
        if err:
            return err
        if not can_manage(user):
            return _err('Only the NPD HOD or a super admin can add a product.', http.HTTP_403_FORBIDDEN)
        d = request.data
        name = str(d.get('product') or '').strip()
        if not name:
            return _err('Give the product a name.')
        details = str(d.get('details') or '').strip()
        if not details:
            return _err('Write the details.')
        product_type = str(d.get('productType') or '')
        if product_type not in dict(NpdProduct.PRODUCT_TYPES):
            return _err('Choose the product type: Existing or New.')
        brand = str(d.get('brand') or '')
        if brand not in BRANDS:
            return _err('Choose the brand.')
        category = str(d.get('category') or '')
        if category not in CATEGORIES:
            return _err('Choose the category.')
        version = str(d.get('version') or '').strip()[:50]
        if not d.get('ownerId'):
            return _err('Choose who gets access to update this product.')
        try:
            start = date.fromisoformat(str(d.get('startDate') or '')) if d.get('startDate') \
                else timezone.localdate()
        except ValueError:
            return _err('The start date is not a valid date.')
        owner = None
        if d.get('ownerId'):
            owner, problem = _designatable(d.get('ownerId'))
            if problem:
                return _err(problem)
        last = NpdProduct.objects.order_by('-sr').values_list('sr', flat=True).first() or 0
        p = NpdProduct.objects.create(
            sr=last + 1, start_date=start, product=name[:300],
            pm_category=str(d.get('pmCategory') or '').strip()[:200],
            sku=str(d.get('sku') or '').strip()[:300],
            details=details[:MAX_NOTE], product_type=product_type,
            brand=brand, category=category, version=version,
            owner=owner)
        log_activity(user, 'created', p, summary=f'NPD product: {p.product}', request=request)
        return Response(_product(p, user), status=http.HTTP_201_CREATED)


class NpdProductDetailView(PortalScopedAPIView):
    def patch(self, request, pk):
        user, err = require_app(request, AppKey.NPD_TRACKER)
        if err:
            return err
        if not can_manage(user):
            return _err('Only the NPD HOD or a super admin can choose who updates a product.', http.HTTP_403_FORBIDDEN)
        p = NpdProduct.objects.filter(pk=pk).first()
        if not p:
            return _err('Product not found.', http.HTTP_404_NOT_FOUND)
        if 'ownerId' not in request.data:
            return _err('Nothing to change.')
        owner = None
        if request.data.get('ownerId'):
            owner, problem = _designatable(request.data.get('ownerId'))
            if problem:
                return _err(problem)
        p.owner = owner
        p.save(update_fields=['owner', 'updated_at'])
        log_activity(user, 'updated', p, summary=f'NPD product: {p.product}',
                     detail={'owner': owner.name if owner else ''}, request=request)
        return Response(_product(p, user))


class NpdUpdateView(PortalScopedAPIView):
    def post(self, request, pk):
        user, err = require_app(request, AppKey.NPD_TRACKER)
        if err:
            return err
        note = str(request.data.get('note') or '').strip()
        complete = request.data.get('complete') is True
        # The Update popup's text now goes in as Brief details, so completing
        # the stage may come with no note of its own. A bare "still pending"
        # would record nothing, so that still needs one.
        if not note and not complete:
            return _err('Write where the product stands, or mark the stage complete.')
        if len(note) > MAX_NOTE:
            return _err(f'Keep the update under {MAX_NOTE} characters.')

        with transaction.atomic():
            p = NpdProduct.objects.select_for_update().filter(pk=pk).first()
            if not p:
                return _err('Product not found.', http.HTTP_404_NOT_FOUND)
            if not p.can_update_stage(user, p.phase):
                return _err('You do not have edit rights at this stage of the product.',
                            http.HTTP_403_FORBIDDEN)
            if p.done:
                return _err('This product is already launched.')
            if p.removed_at:
                return _err('This product has been removed to the Done tab.')
            if p.halt:
                return _err(HALTED[p.halt])
            seen = request.data.get('phase')
            if seen is not None and seen != p.phase:
                return _err('Someone has moved this product since you opened the form. '
                            'Close it and open the stage again.', http.HTTP_409_CONFLICT)

            at = p.phase
            entry = NpdUpdate.objects.create(product=p, phase=at, note=note, completed_stage=complete,
                                     by=user, by_name=user.name or user.email or '',
                                     on_date=timezone.localdate())
            if complete:
                p.mark_complete(at)
            p.save()

        log_activity(user, 'updated', p, summary=f'NPD product: {p.product}',
                     detail={'stage': PHASES[at], 'completed': complete}, request=request)
        notify.product_updated(p, entry, user)
        p = NpdProduct.objects.select_related('owner').prefetch_related('updates', 'access__user', 'attachments').get(pk=p.pk)
        return Response(_product(p, user))


def _note(request, what):
    note = str(request.data.get('note') or '').strip()
    if not note:
        return None, _err(f'Write the {what}.')
    if len(note) > MAX_NOTE:
        return None, _err(f'Keep it under {MAX_NOTE} characters.')
    return note, None


def _updatable(pk, user):
    p = NpdProduct.objects.filter(pk=pk).first()
    if not p:
        return None, _err('Product not found.', http.HTTP_404_NOT_FOUND)
    if not p.can_update(user):
        return None, _err('Brief details need edit rights on the whole product.',
                          http.HTTP_403_FORBIDDEN)
    if p.removed_at:
        return None, _err('This product has been removed to the Done tab.')
    if p.halt:
        return None, _err(HALTED[p.halt])
    return p, None


def _fresh(p, user):
    p = NpdProduct.objects.select_related('owner').prefetch_related('updates', 'access__user', 'attachments').get(pk=p.pk)
    return Response(_product(p, user))


class NpdStageNoteView(PortalScopedAPIView):
    """The Add form on a stage's popup: details and a status at ANY stage,
    in any order. With "complete": true it also completes that stage --
    stage 5 can be completed straight after stage 3."""

    def post(self, request, pk, stage):
        user, err = require_app(request, AppKey.NPD_TRACKER)
        if err:
            return err
        if not 0 <= stage <= LAST_PHASE:
            return _err('No such stage.', http.HTTP_404_NOT_FOUND)
        note, err = _note(request, 'stage details')
        if err:
            return err
        # The Update form ("progress": true) names a stage and nothing else:
        # no activity, packaging level or decision. It is shown in View
        # details only. The stage popup's Add form must name an activity.
        progress = request.data.get('progress') is True
        status = '' if progress else str(request.data.get('status') or '').strip()
        if not progress and status not in STAGE_STATUSES[stage]:
            return _err('Choose a status from the list.')
        pack_level = ''
        if stage == PACK_LEVEL_STAGE and not progress:
            pack_level = str(request.data.get('packLevel') or '').strip()
            if pack_level not in PACK_LEVELS:
                return _err('Choose Primary, Secondary or Tertiary.')
        decision = ''
        if stage == PROOF_STAGE and status in PROOF_STATUSES:
            decision = str(request.data.get('decision') or '').strip()
            if decision not in DECISIONS:
                return _err('Choose Accept or Reject.')
        complete = request.data.get('complete') is True
        with transaction.atomic():
            p = NpdProduct.objects.select_for_update().filter(pk=pk).first()
            if not p:
                return _err('Product not found.', http.HTTP_404_NOT_FOUND)
            if not p.can_update_stage(user, stage):
                return _err('You do not have edit rights at this stage of the product.',
                            http.HTTP_403_FORBIDDEN)
            if p.removed_at:
                return _err('This product has been removed to the Done tab.')
            if p.halt:
                return _err(HALTED[p.halt])
            entry = NpdUpdate.objects.create(product=p, kind='progress' if progress else 'stage', phase=stage,
                                     note=note, status=status,
                                     pack_level=pack_level, decision=decision,
                                     completed_stage=complete,
                                     by=user, by_name=user.name or user.email or '',
                                     on_date=timezone.localdate())
            if complete:
                p.mark_complete(stage)
                p.save()
        log_activity(user, 'updated', p, summary=f'NPD product: {p.product}',
                     detail={'stage': PHASES[stage], 'status': status, 'packLevel': pack_level, 'decision': decision,
                             'completed': complete},
                     request=request)
        notify.product_updated(p, entry, user)
        return _fresh(p, user)


class NpdBriefView(PortalScopedAPIView):
    """The Add form on View details: brief details about the product."""

    def post(self, request, pk):
        user, err = require_app(request, AppKey.NPD_TRACKER)
        if err:
            return err
        p, err = _updatable(pk, user)
        if err:
            return err
        note, err = _note(request, 'brief details')
        if err:
            return err
        entry = NpdUpdate.objects.create(product=p, kind='brief', phase=None, note=note,
                                 by=user, by_name=user.name or user.email or '',
                                 on_date=timezone.localdate())
        log_activity(user, 'updated', p, summary=f'NPD product: {p.product}',
                     detail={'brief': True}, request=request)
        notify.product_updated(p, entry, user)
        return _fresh(p, user)


class NpdRemoveView(PortalScopedAPIView):
    """Take a finished product off the tracker (it moves to the Done tab and
    is kept there), or put it back. Super admin only, and only when done."""

    def post(self, request, pk):
        user, err = require_app(request, AppKey.NPD_TRACKER)
        if err:
            return err
        if not can_manage(user):
            return _err('Only the NPD HOD or a super admin can remove a product.', http.HTTP_403_FORBIDDEN)
        removed = request.data.get('removed')
        if not isinstance(removed, bool):
            return _err('Say whether to remove it or put it back.')
        with transaction.atomic():
            p = NpdProduct.objects.select_for_update().filter(pk=pk).first()
            if not p:
                return _err('Product not found.', http.HTTP_404_NOT_FOUND)
            if removed and not p.done:
                return _err('Only a completed product can be removed.')
            p.removed_at = timezone.now() if removed else None
            p.removed_by = (user.name or user.email or '') if removed else ''
            p.save(update_fields=['removed_at', 'removed_by', 'updated_at'])
        log_activity(user, 'updated', p, summary=f'NPD product: {p.product}',
                     detail={'removed': removed}, request=request)
        return _fresh(p, user)


HALTED = {'hold': 'This product is on hold. The NPD HOD can resume it.',
          'dropped': 'This product has been dropped. The NPD HOD can restore it.'}


class NpdHaltView(PortalScopedAPIView):
    """Stop a product mid-way -- put it on hold or drop it -- or start it again.
    {"halt": "hold" | "dropped" | "", "reason"}. HOD or super admin, and only
    while the product is not done. Nothing is deleted: its stages and history stay."""

    def post(self, request, pk):
        user, err = require_app(request, AppKey.NPD_TRACKER)
        if err:
            return err
        if not can_manage(user):
            return _err('Only the NPD HOD or a super admin can hold or drop a product.',
                        http.HTTP_403_FORBIDDEN)
        halt = request.data.get('halt')
        if halt not in ('hold', 'dropped', ''):
            return _err('Say whether to hold it, drop it or resume it.')
        reason = str(request.data.get('reason') or '').strip()
        if len(reason) > 500:
            return _err('Keep the reason under 500 characters.')
        with transaction.atomic():
            p = NpdProduct.objects.select_for_update().filter(pk=pk).first()
            if not p:
                return _err('Product not found.', http.HTTP_404_NOT_FOUND)
            if halt and (p.done or p.removed_at):
                return _err('A completed product cannot be put on hold or dropped.')
            p.halt = halt
            p.halted_at = timezone.now() if halt else None
            p.halted_by = (user.name or user.email or '') if halt else ''
            p.halt_reason = reason if halt else ''
            p.save(update_fields=['halt', 'halted_at', 'halted_by', 'halt_reason', 'updated_at'])
        log_activity(user, 'updated', p, summary=f'NPD product: {p.product}',
                     detail={'halt': halt or 'resumed', 'reason': reason}, request=request)
        return _fresh(p, user)


class NpdAccessView(PortalScopedAPIView):
    """View / edit rights on one product, given by the NPD HOD (or a super admin).

    POST {"userId", "level": "view" | "edit", "stages": [n, ...]} gives or
    changes one person's rights; stages only with edit, [] = whole product.
    DELETE ?userId= takes them away. Both answer with the product."""

    def _guard(self, request, pk):
        user, err = require_app(request, AppKey.NPD_TRACKER)
        if err:
            return None, None, err
        if not can_manage(user):
            return None, None, _err('Only the NPD HOD or a super admin can give rights.', http.HTTP_403_FORBIDDEN)
        p = NpdProduct.objects.filter(pk=pk).first()
        if not p:
            return None, None, _err('Product not found.', http.HTTP_404_NOT_FOUND)
        return user, p, None

    def post(self, request, pk):
        user, p, err = self._guard(request, pk)
        if err:
            return err
        # Picked from the punch-API roster by employee code (or, older
        # clients, by intranet user id).
        code = str(request.data.get('employeeCode') or '').strip()
        if code:
            who = employees.account_for(code)
            if not who:
                return _err(f'{code} has no intranet account yet, so could not sign in to see the product.')
            if not who.can_sign_in:
                return _err(f'{who.name} has no email address on the intranet, so cannot sign in.')
        else:
            try:
                who = PortalUser.objects.get(pk=int(request.data.get('userId')), is_active=True)
            except (TypeError, ValueError, PortalUser.DoesNotExist):
                return _err('Choose a person.')
            if not who.can_sign_in:
                return _err(f'{who.name} cannot sign in to the intranet.')
        level = request.data.get('level')
        if level not in ('view', 'edit'):
            return _err('Choose View or Edit.')
        stages = request.data.get('stages') or []
        if not isinstance(stages, list) or not all(isinstance(x, int) and 0 <= x <= LAST_PHASE for x in stages):
            return _err('Choose stages from the list.')
        stages = sorted(set(stages)) if level == 'edit' else []
        if len(stages) == len(PHASES):
            stages = []                       # every stage ticked = the whole product
        # Rights are no use without the tool: give them NPD Master Tracker too.
        if not who.can_open(AppKey.NPD_TRACKER):
            who.app_access = [*(who.app_access or []), AppKey.NPD_TRACKER]
            who.save(update_fields=['app_access'])
            log_activity(user, 'updated', who, summary=f'NPD Master Tracker granted to {who.name} (product rights)',
                         request=request)
        NpdAccess.objects.update_or_create(product=p, user=who, defaults={
            'level': level, 'stages': stages, 'granted_by': user.name or user.email or ''})
        log_activity(user, 'updated', p, summary=f'NPD product: {p.product}',
                     detail={'rights': who.name, 'level': level, 'stages': [PHASES[x] for x in stages]},
                     request=request)
        return _fresh(p, user)

    def delete(self, request, pk):
        user, p, err = self._guard(request, pk)
        if err:
            return err
        gone = NpdAccess.objects.filter(product=p, user_id=request.query_params.get('userId') or 0) \
            .select_related('user').first()
        if not gone:
            return _err('That person has no rights on this product.')
        gone.delete()
        log_activity(user, 'updated', p, summary=f'NPD product: {p.product}',
                     detail={'rightsRemoved': gone.user.name}, request=request)
        return _fresh(p, user)


RESET_WORD = 'RESET'


class NpdResetView(PortalScopedAPIView):
    """Wipe the tracker: every product, with all its updates and rights.
    NPD HOD only, and only with {"confirm": "RESET"}. The HOD list is kept.
    Cannot be undone; the count is written to the activity log."""

    def post(self, request):
        user, err = require_app(request, AppKey.NPD_TRACKER)
        if err:
            return err
        if not is_hod(user):
            return _err('Only the NPD HOD can reset the tracker.', http.HTTP_403_FORBIDDEN)
        if str(request.data.get('confirm') or '').strip().upper() != RESET_WORD:
            return _err(f'Type {RESET_WORD} to confirm.')
        with transaction.atomic():
            products = NpdProduct.objects.count()
            updates = NpdUpdate.objects.count()
            NpdProduct.objects.all().delete()     # updates and rights go with them
        log_activity(user, 'deleted', user, summary=f'NPD Master Tracker reset: {products} products, {updates} updates removed',
                     detail={'products': products, 'updates': updates}, request=request)
        return Response({'removed': {'products': products, 'updates': updates}})


def mail_preview(request):
    """GET /api/npd/mail-preview/[?id=<update id>][&format=text] -- the HOD mail
    as it would be sent, for the latest update (or the one named). Only where
    DEBUG is on (a developer's machine): 404 on QA and Live, so no product
    data is ever served here without a sign-in."""
    from django.conf import settings as dj
    from django.http import Http404, HttpResponse
    if not dj.DEBUG:
        raise Http404
    qs = NpdUpdate.objects.select_related('product', 'by').order_by('-id')
    u = qs.filter(pk=request.GET.get('id')).first() if request.GET.get('id') else qs.first()
    if u is None:
        # Nothing written yet: show it with a made-up update.
        prod = NpdProduct(sr=1, product='Honey 500g (sample)', brand='Apis', category='Honey', version='V2')
        u = NpdUpdate(product=prod, kind='progress', phase=4, status='Shelf-life study', completed_stage=True,
                      note='Shelf-life study done at 40 C for 90 days.\nNo change in colour or taste.',
                      on_date=timezone.localdate())
    who = u.by_name or (u.by.name if u.by_id else '') or 'Someone'
    subject, text, html = notify.build(u.product, u, who, 'NPD HOD')
    if request.GET.get('format') == 'text':
        return HttpResponse(f'Subject: {subject}\n\n{text}', content_type='text/plain; charset=utf-8')
    return HttpResponse(html.replace('<body ', f'<body data-subject="{subject}" ', 1))


class NpdEmployeesView(PortalScopedAPIView):
    """Every employee, from the punch-in API, for the Rights picker. HOD or super admin.

    Each row says whether the person has an intranet account (`id`) and can
    sign in -- only they can be given rights -- and whether they already
    have the tool (giving rights grants it)."""

    def get(self, request):
        user, err = require_app(request, AppKey.NPD_TRACKER)
        if err:
            return err
        if not can_manage(user):
            return _err('Only the NPD HOD or a super admin can give rights.', http.HTTP_403_FORBIDDEN)
        q = str(request.query_params.get('search') or '').strip().lower()
        rows, source = employees.roster()
        if len(q) >= 2:
            rows = [r for r in rows if q in r['name'].lower() or q == r['code'].lower()
                    or q in r['designation'].lower()]
        else:
            rows = []
        rows = rows[:20]
        accounts = {u.employee_code.upper(): u for u in PortalUser.objects.filter(
            is_active=True, employee_code__in=[r['code'] for r in rows]) if u.employee_code}
        out = []
        for r in rows:
            u = accounts.get(r['code'].upper())
            out.append({**r, 'id': u.id if u else None,
                        'canSignIn': bool(u and u.can_sign_in),
                        'hasAccess': bool(u and u.can_open(AppKey.NPD_TRACKER))})
        return Response({'source': source, 'employees': out})


class NpdPeopleView(PortalScopedAPIView):
    """Directory search for the designate picker. Super admin only."""

    def get(self, request):
        user, err = require_app(request, AppKey.NPD_TRACKER)
        if err:
            return err
        if not can_manage(user):
            return _err('Only the NPD HOD or a super admin can choose who updates a product.', http.HTTP_403_FORBIDDEN)
        q = str(request.query_params.get('search') or '').strip()
        if len(q) < 2:
            return Response([])
        rows = (PortalUser.objects.filter(is_active=True, email__isnull=False)
                .exclude(email='')
                .filter(Q(name__icontains=q) | Q(department__icontains=q) | Q(employee_code__iexact=q))
                [:10])
        return Response([{**_person(u), 'hasAccess': u.can_open(AppKey.NPD_TRACKER)} for u in rows])


class NpdManagersView(PortalScopedAPIView):
    """Who the NPD HODs are. Super admin only: an HOD cannot name another."""

    def _guard(self, request):
        user, err = require_app(request, AppKey.NPD_TRACKER)
        if err:
            return None, err
        if not user.is_superadmin:
            return None, _err('Only a super admin can choose the NPD HOD.', http.HTTP_403_FORBIDDEN)
        return user, None

    def _list(self):
        return Response([_person(m.user) for m in NpdManager.objects.select_related('user')])

    def post(self, request):
        user, err = self._guard(request)
        if err:
            return err
        person, problem = _designatable(request.data.get('userId'))
        if problem:
            return _err(problem)
        NpdManager.objects.get_or_create(user=person, defaults={'added_by': user.name or user.email or ''})
        log_activity(user, 'updated', person, summary=f'NPD HOD added: {person.name}', request=request)
        return self._list()

    def delete(self, request):
        user, err = self._guard(request)
        if err:
            return err
        try:
            uid = int(request.query_params.get('userId') or request.data.get('userId'))
        except (TypeError, ValueError):
            return _err('Say who to remove.')
        gone = NpdManager.objects.filter(user_id=uid).select_related('user').first()
        if gone:
            gone.delete()
            log_activity(user, 'updated', gone.user, summary=f'NPD HOD removed: {gone.user.name}', request=request)
        return self._list()


class NpdAttachmentUploadView(PortalScopedAPIView):
    """Attach one file at a stage that takes attachments (ATTACH_STAGES).
    Needs edit rights at that stage. Checked by extension AND opening bytes,
    because the file is handed back to other people's browsers."""

    def post(self, request, pk, stage):
        user, err = require_app(request, AppKey.NPD_TRACKER)
        if err:
            return err
        if stage not in ATTACH_STAGES:
            return _err('This stage does not take attachments.', http.HTTP_404_NOT_FOUND)
        f = request.FILES.get('file')
        if not f:
            return _err('Choose a file to attach.')
        ext = f.name.rsplit('.', 1)[-1].lower() if '.' in f.name else ''
        if ext not in ATTACH_MAGIC:
            return _err('Only .jpg, .png, .pdf and .pptx files can be attached.')
        if f.size > ATTACH_MAX_BYTES:
            return _err(f'Keep the file under {ATTACH_MAX_BYTES // (1024 * 1024)} MB.')
        head = f.read(8)
        f.seek(0)
        if not any(head.startswith(m) for m in ATTACH_MAGIC[ext]):
            return _err(f'That file is not a real .{ext} file.')
        p = NpdProduct.objects.filter(pk=pk).first()
        if not p:
            return _err('Product not found.', http.HTTP_404_NOT_FOUND)
        if not p.can_update_stage(user, stage):
            return _err('You do not have edit rights at this stage of the product.', http.HTTP_403_FORBIDDEN)
        if p.removed_at:
            return _err('This product has been removed to the Done tab.')
        if p.halt:
            return _err(HALTED[p.halt])
        update = None
        if request.data.get('updateId'):
            # Attached with an update: it must be an update at this stage of this product.
            try:
                update = NpdUpdate.objects.get(pk=int(request.data['updateId']), product=p, phase=stage)
            except (TypeError, ValueError, NpdUpdate.DoesNotExist):
                return _err('That update is not at this stage of the product.')
        name = f.name.replace('\\', '/').rsplit('/', 1)[-1][:255]
        a = NpdAttachment.objects.create(product=p, phase=stage, update=update, file=f, name=name, size=f.size,
                                         by=user, by_name=user.name or user.email or '')
        log_activity(user, 'created', p, summary=f'NPD product: {p.product}',
                     detail={'stage': PHASES[stage], 'attachment': a.name}, request=request)
        return _fresh(p, user)


class NpdAttachmentFileView(PortalScopedAPIView):
    """GET: the file, to anyone who can see the product. DELETE: the uploader
    (still with edit rights at that stage) or anyone who runs the tracker."""

    def _get(self, request, pk, fid):
        user, err = require_app(request, AppKey.NPD_TRACKER)
        if err:
            return None, None, err
        a = NpdAttachment.objects.select_related('product').filter(pk=fid, product_id=pk).first()
        if not a or not a.product.can_see(user):
            return None, None, _err('Attachment not found.', http.HTTP_404_NOT_FOUND)
        return user, a, None

    def get(self, request, pk, fid):
        from django.http import FileResponse
        import mimetypes
        user, a, err = self._get(request, pk, fid)
        if err:
            return err
        try:
            fh = a.file.open('rb')
        except (FileNotFoundError, OSError):
            return _err('The file is missing on the server.', http.HTTP_404_NOT_FOUND)
        kind = mimetypes.guess_type(a.name)[0] or 'application/octet-stream'
        resp = FileResponse(fh, content_type=kind, as_attachment=True, filename=a.name)
        resp['X-Content-Type-Options'] = 'nosniff'
        return resp

    def delete(self, request, pk, fid):
        user, a, err = self._get(request, pk, fid)
        if err:
            return err
        p = a.product
        mine = a.by_id == user.id and p.can_update_stage(user, a.phase)
        if not (can_manage(user) or mine):
            return _err('Only the person who attached it, or the NPD HOD, can remove it.', http.HTTP_403_FORBIDDEN)
        if p.removed_at or p.halt:
            return _err('This product takes no changes now.')
        name = a.name
        a.delete()
        log_activity(user, 'deleted', p, summary=f'NPD product: {p.product}',
                     detail={'stage': PHASES[a.phase], 'attachment': name}, request=request)
        return _fresh(p, user)
