from django.urls import path
from .views import (
    PMSListView, PMSImportView, PMSEmployeeUpdateView, PMSTemplateView,
    PMSExportView, PMSSettingsView, OfferLetterTemplateView,
    OfferLetterUploadView, OfferLetterPDFView, OfferLetterBatchStatusView,
    OfferLetterHistoryView, OfferLetterDownloadAllView, PMSLoginView,
    WarningLetterTemplateView, WarningLetterUploadView, WarningLetterCreateView,
    WarningLetterPDFView, WarningLetterBatchStatusView, WarningLetterHistoryView,
    WarningLetterDownloadAllView,
    StarsTemplateView, StarsCreateView, StarsUploadView, StarsBatchStatusView,
    StarsPDFView, StarsPreviewView, StarsHistoryView, StarsDownloadAllView,
    ArrearsTemplateView, ArrearsUploadView, ArrearsBatchStatusView,
    ArrearsPDFView, ArrearsHistoryView, ArrearsDownloadAllView,
    WelcomeAboardPreviewView, WelcomeAboardCreateView, WelcomeAboardSendView,
    WelcomeAboardPDFView, WelcomeAboardHistoryView, WelcomeAboardRecipientsView,
    WelcomeAboardFromCtcView, WelcomeAboardOptionsView,
    FssaiStateView, FssaiUploadView, FssaiSettingsView, FssaiSendView, FssaiHistoryView,
    PoStateView, PoUploadView, PoSettingsView, PoSendView, PoHistoryView, PoDownloadView,
)

urlpatterns = [
    path('login/',                  PMSLoginView.as_view()),
    path('employees/',              PMSListView.as_view()),
    path('import/',                 PMSImportView.as_view()),
    path('employees/<int:emp_id>/', PMSEmployeeUpdateView.as_view()),
    path('template/',               PMSTemplateView.as_view()),
    path('export/',                 PMSExportView.as_view()),
    path('settings/',               PMSSettingsView.as_view()),
    path('offer-letter/template/',  OfferLetterTemplateView.as_view()),
    path('offer-letter/upload/',    OfferLetterUploadView.as_view()),
    path('offer-letter/batch/<str:batch_id>/', OfferLetterBatchStatusView.as_view()),
    path('offer-letter/<int:offer_letter_id>/pdf/', OfferLetterPDFView.as_view()),
    path('offer-letter/history/',   OfferLetterHistoryView.as_view()),
    path('offer-letter/download-all/', OfferLetterDownloadAllView.as_view()),

    # Arrears Compensation Structure - same flow, its own document.
    path('arrears/template/',                ArrearsTemplateView.as_view()),
    path('arrears/upload/',                  ArrearsUploadView.as_view()),
    path('arrears/batch/<str:batch_id>/',    ArrearsBatchStatusView.as_view()),
    path('arrears/<int:letter_id>/pdf/',     ArrearsPDFView.as_view()),
    path('arrears/history/',                 ArrearsHistoryView.as_view()),
    path('arrears/download-all/',            ArrearsDownloadAllView.as_view()),

    # Warning / disciplinary letters (Letters Generator component #2)
    path('warning-letter/template/',  WarningLetterTemplateView.as_view()),
    path('warning-letter/create/',    WarningLetterCreateView.as_view()),
    path('warning-letter/upload/',    WarningLetterUploadView.as_view()),
    path('warning-letter/batch/<str:batch_id>/', WarningLetterBatchStatusView.as_view()),
    path('warning-letter/history/',   WarningLetterHistoryView.as_view()),
    path('warning-letter/download-all/', WarningLetterDownloadAllView.as_view()),
    path('warning-letter/<int:warning_letter_id>/pdf/', WarningLetterPDFView.as_view()),

    # S.T.A.R.S Award certificates (Letters Generator component #4).
    # Every one of these is behind AppKey.OFFER_LETTERS - see the module
    # docstring; the other letters above check the session only.
    path('stars-certificate/template/',     StarsTemplateView.as_view()),
    path('stars-certificate/create/',       StarsCreateView.as_view()),
    path('stars-certificate/upload/',       StarsUploadView.as_view()),
    path('stars-certificate/preview/',      StarsPreviewView.as_view()),
    path('stars-certificate/batch/<str:batch_id>/', StarsBatchStatusView.as_view()),
    path('stars-certificate/history/',      StarsHistoryView.as_view()),
    path('stars-certificate/download-all/', StarsDownloadAllView.as_view()),
    path('stars-certificate/<int:certificate_id>/pdf/', StarsPDFView.as_view()),

    # Welcome Aboard — the new-joiner announcement circulated to the company.
    # No upload/batch pair here: joiners arrive one at a time and the poster
    # carries a photograph, which does not travel in a spreadsheet.
    path('welcome/preview/',              WelcomeAboardPreviewView.as_view()),
    path('welcome/',                      WelcomeAboardCreateView.as_view()),
    path('welcome/history/',              WelcomeAboardHistoryView.as_view()),
    path('welcome/recipients/',           WelcomeAboardRecipientsView.as_view()),
    # Prefill from a candidate already costed in the CTC Calculator — the two
    # tools describe the same joining, so the announcement should not be a
    # retype of the offer.
    path('welcome/from-ctc/',             WelcomeAboardFromCtcView.as_view()),
    path('welcome/options/',              WelcomeAboardOptionsView.as_view()),
    path('welcome/<int:welcome_id>/send/', WelcomeAboardSendView.as_view()),
    path('welcome/<int:welcome_id>/pdf/',  WelcomeAboardPDFView.as_view()),
    # FSSAI licence reminders (Letters Generator component #5)
    path('fssai/',           FssaiStateView.as_view()),
    path('fssai/upload/',    FssaiUploadView.as_view()),
    path('fssai/settings/',  FssaiSettingsView.as_view()),
    path('fssai/send/',      FssaiSendView.as_view()),
    path('fssai/history/',   FssaiHistoryView.as_view()),
    # PO receipt reminders (Letters Generator component #6)
    path('po/',              PoStateView.as_view()),
    path('po/upload/',       PoUploadView.as_view()),
    path('po/settings/',     PoSettingsView.as_view()),
    path('po/send/',         PoSendView.as_view()),
    path('po/history/',      PoHistoryView.as_view()),
    path('po/download/',     PoDownloadView.as_view()),
]
